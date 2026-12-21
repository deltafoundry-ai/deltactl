"""The build cycle: what a build's artifacts say is done, and whose step is next.

Everything here reads: no file is written, and git is asked about local refs only.
"""

import json
import re
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from delta_console.anchors import record_path
from delta_console.build_records import (
    CLOSE_PACKET_TRAILER,
    SUPERSEDED_BY_TRAILER,
    accepted_fail,
    console_root,  # noqa: F401
    gate_result,
    planned_stems,
    satellite_gate_report,
    satellite_root,
)
from delta_console.promote_build import PROMOTED_BUILD_TRAILER
from delta_console.satellite import PROMOTION_COMMIT_TRAILER, load_satellite_manifest

OPERATOR = "Operator"
ARCHITECT = "Framework Architect"
REVIEWER = "Adversarial Reviewer"
INTEGRATION = "Integration Engineer"
PROJECT_ARCHITECT = "Project Architect"
HAND_RUN_MARK = "(the Operator, by hand)"
SCOPE_FILE = ".ai/SCOPE.json"
_GIT_TIMEOUT_SECONDS = 10

_MODE1_PREFIX = "AR_MODE1_PREREVIEW"
_MODE2_PREFIX = "AR_MODE2_BUILDREVIEW"
_RERUN_MARK = " (rerun: §7.2 changed)"
_PLAN_PREFIX = "plan: "
_SD_STEM_RE = re.compile(r"^SD_(\d+[a-z]?)_")
_MILESTONE_RE = re.compile(r"MILESTONE_(\d+)\.md")
_THREAD_LOG_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\.jsonl"
)
_CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")


@dataclass(frozen=True)
class Stage:
    name: str
    status: str  # "done", "todo" or "skipped"
    evidence: str


@dataclass(frozen=True)
class NextStep:
    owner: str
    action: str
    command: str | None
    stage: str = ""  # the stage that named the step; "closed" after the last stage


@dataclass(frozen=True)
class Cycle:
    build: str
    stages: tuple[Stage, ...]
    next: NextStep
    started: bool = False


# ---- git ----------------------------------------------------------------------------------------


def _git_lines(repo: Path, args: list[str], run) -> list[str]:
    """The output lines of `git -C <repo> <args>`; none when `repo` is no repository or git fails."""
    # `.git` is checked first: `git -C` on a plain directory would answer for a repository above it.
    if not (Path(repo) / ".git").exists():
        return []
    try:
        result = run(
            ["git", "-C", str(repo), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    return result.stdout.split("\n")


def _values(joined: str) -> list[str]:
    """The trailer values git joined with a comma."""
    return [value.strip() for value in joined.split(",") if value.strip()]


def _newest_carrying(repo: Path, revs: list[str], trailer: str, value: str, run) -> str | None:
    fmt = f"--format=%H%x09%(trailers:key={trailer},valueonly,separator=%x2C)"
    for line in _git_lines(repo, ["log", *revs, fmt], run):
        sha, _, joined = line.partition("\t")
        if value in _values(joined):
            return sha
    return None


def promoted_by(repo: Path, build: str, run=subprocess.run) -> str | None:
    """The newest commit on `HEAD` whose `Promoted-Build` values include `build`."""
    return _newest_carrying(repo, [], PROMOTED_BUILD_TRAILER, build, run)


def promotes_in_place(framework_root: Path, run=subprocess.run) -> bool:
    """True when `main`'s first-parent line holds a `Promoted-Build` commit."""
    lines = _git_lines(
        framework_root,
        [
            "log",
            "--first-parent",
            "main",
            f"--format=%(trailers:key={PROMOTED_BUILD_TRAILER},valueonly)",
        ],
        run,
    )
    return any(line.strip() for line in lines)


def released_by(repo: Path, promotion: str, run=subprocess.run) -> str | None:
    """The newest commit on any ref whose `Promotion-Commit` values include `promotion`."""
    return _newest_carrying(repo, ["--all"], PROMOTION_COMMIT_TRAILER, promotion, run)


def published_ref(repo: Path, release: str, run=subprocess.run) -> tuple[str, str] | None:
    """`(ref, sha)` of a remote's published branch at `release` or after it, from local refs."""
    try:
        branch = load_satellite_manifest(repo).published_branch
    except (OSError, ValueError):
        return None
    remotes = [line.strip() for line in _git_lines(repo, ["remote"], run) if line.strip()]
    wanted = {f"refs/remotes/{remote}/{branch}" for remote in remotes}
    lines = _git_lines(
        repo,
        [
            "for-each-ref",
            "--contains",
            release,
            "--format=%(refname)%09%(objectname)",
            "refs/remotes",
        ],
        run,
    )
    for line in lines:
        ref, _, sha = line.partition("\t")
        if ref in wanted:
            return ref, sha
    return None


def plan_edit_times(project_dir: Path, stems: list[str], run=subprocess.run) -> list[int]:
    """The committer times of the `plan:` hand-edits: every `plan: ` subject but `plan: <stem>`."""
    synthesized = {f"{_PLAN_PREFIX}{stem}" for stem in stems}
    times = []
    for line in _git_lines(project_dir, ["log", "--format=%ct%x09%s"], run):
        stamp, _, subject = line.partition("\t")
        if subject.startswith(_PLAN_PREFIX) and subject not in synthesized:
            times.append(int(stamp))
    return times


def close_packet_committed(framework_root: Path, build: str, run=subprocess.run) -> bool:
    fmt = f"--format=%(trailers:key={CLOSE_PACKET_TRAILER},valueonly,separator=%x0A)"
    return any(line.strip() == build for line in _git_lines(framework_root, ["log", fmt], run))


def superseded_by(framework_root: Path, build: str, run=subprocess.run) -> str | None:
    """The `Superseded-By` of the newest commit that closes `build` and names one."""
    fmt = (
        f"--format=%(trailers:key={CLOSE_PACKET_TRAILER},valueonly,separator=%x2C)%x09"
        f"%(trailers:key={SUPERSEDED_BY_TRAILER},valueonly,separator=%x2C)"
    )
    for line in _git_lines(framework_root, ["log", fmt], run):
        closed, _, successors = line.partition("\t")
        if build in _values(closed) and _values(successors):
            return _values(successors)[0]
    return None


# ---- the records on disk ------------------------------------------------------------------------


def gate_report_id(stem: str) -> str:
    match = _SD_STEM_RE.match(stem)
    return f"SD{match.group(1)}" if match else stem


def _table_rows(report: str) -> list[list[str]]:
    rows = []
    for line in report.split("\n"):
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = _CELL_SPLIT_RE.split(line)[1:]
        # The piece after a closing pipe is not a cell.
        if cells and cells[-1] == "":
            cells.pop()
        if cells:
            rows.append([cell.strip().replace("\\|", "|") for cell in cells])
    return rows


def _pending_rows(report: str) -> list[list[str]]:
    pending = []
    for cells in _table_rows(report):
        if cells[-1] == "OPERATOR" or (
            cells[-1] == "DECLINED" and len(cells) > 1 and cells[-2] in ("", "-", "—")
        ):
            pending.append(cells)
    return pending


def pending_operator_steps(report: str) -> list[str]:
    """The first cell of each row that still waits on the Operator."""
    return [cells[0] for cells in _pending_rows(report)]


def hand_run_commands(report: str) -> list[str]:
    """The command of each pending row the Operator runs by hand, in report order."""
    commands = []
    for cells in _pending_rows(report):
        marked = next((cell for cell in cells[:-1] if HAND_RUN_MARK in cell), None)
        if marked is None:
            continue
        part = next(part for part in marked.split(";") if HAND_RUN_MARK in part)
        part = part.replace(f"`{HAND_RUN_MARK}`", "").replace(HAND_RUN_MARK, "")
        commands.append(" ".join(part.strip().strip("`").split()))
    return commands


def review_reports(reports_dir: Path, prefix: str, build: str) -> list[Path]:
    if not reports_dir.is_dir():
        return []
    name = re.compile(rf"^{re.escape(prefix)}_{re.escape(build)}(?:_\w+)?\.md$")
    return sorted(
        path for path in reports_dir.iterdir() if name.match(path.name) and path.is_file()
    )


def preconditions_path(framework_root: Path, build: str) -> Path:
    return Path(framework_root) / ".ai" / "reports" / f"PRECONDITIONS_{build}.md"


def missing_review_givens(framework_root: Path, build: str) -> list[str]:
    """What a factory build's Mode-2 review still lacks."""
    missing = []
    preconditions = preconditions_path(framework_root, build)
    if not preconditions.is_file():
        missing.append(f"{preconditions} (the Framework Architect's precondition record)")
    goldens = Path(framework_root) / ".ai" / "_directives"
    for golden in sorted(goldens.glob("*.golden.md")):
        stem = golden.name.removesuffix(".golden.md")
        if not record_path(framework_root, build, stem).is_file():
            missing.append(f"anchors for {stem} (deltactl eval anchors --directive {stem} --build {build})")
    return missing


def missing_satellite_givens(build: str, satellite: Path, stems: list[str]) -> list[str]:
    """What a satellite build's Mode-2 review still lacks; `stems` are the build's planned ones."""
    missing = []
    brief = _brief_path(satellite, build)
    if not brief.is_file():
        missing.append(f"{brief} (the Project Architect's review brief)")
    directives = Path(satellite) / ".ai" / "_directives"
    for stem in stems:
        if not (directives / f"{stem}.golden.md").is_file():
            continue
        if not record_path(satellite, build, stem).is_file():
            missing.append(
                f"anchors for {stem} (deltactl eval anchors --directive {stem} --build {build} "
                f"--directives-dir {directives})"
            )
    return missing


def _brief_path(satellite: Path, build: str) -> Path:
    return Path(satellite) / ".ai" / "reports" / f"REVIEW_BRIEF_{build}.md"


def rerun_stems(project_dir: Path) -> list[str]:
    """The `gates_rerun` list of a scoped build's `.ai/SCOPE.json`; `ValueError` when ill-formed."""

    def ill_formed(why: str) -> ValueError:
        return ValueError(f"{SCOPE_FILE} ill-formed: {why}")

    try:
        text = (Path(project_dir) / SCOPE_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError):
        raise ill_formed("unreadable") from None
    try:
        data = json.loads(text)
    except ValueError:
        raise ill_formed("not JSON") from None
    if not isinstance(data, dict):
        raise ill_formed("not an object")
    stems = data.get("gates_rerun")
    if not isinstance(stems, list):
        raise ill_formed("no gates_rerun list")
    if not all(isinstance(stem, str) and stem for stem in stems):
        raise ill_formed("a gates_rerun entry is not a stem")
    return stems


def build_names(framework_root: Path) -> list[str]:
    data = Path(framework_root) / "data"
    if not data.is_dir():
        return []
    # The directive says "hold a `.git`" (the specification says directory): as the scaffold stage.
    return sorted(path.name for path in data.iterdir() if (path / ".git").exists())


def _milestone_numbers(project: Path) -> list[int]:
    milestones = project / ".ai" / "milestones"
    if not milestones.is_dir():
        return []
    matches = (_MILESTONE_RE.fullmatch(path.name) for path in milestones.iterdir())
    return sorted(int(match.group(1)) for match in matches if match)


def _read_report(path: Path) -> str | None:
    """A gate report's text; None when missing, empty (so `UNREADABLE`) when it cannot be read."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        return ""


# ---- the stages ---------------------------------------------------------------------------------

# Each returns its stage and the step it names, or None when it asks for nothing.
_Evaluated = tuple[Stage, NextStep | None]


def _done(name: str, evidence: str) -> _Evaluated:
    return Stage(name, "done", evidence), None


def _todo(name: str, evidence: str, owner: str, action: str, command: str) -> _Evaluated:
    return Stage(name, "todo", evidence), NextStep(owner, action, command, name)


def _architect_command(build: str) -> str:
    return f"deltactl session architect --build {build}"


def _scaffold_stage(project: Path, build: str) -> _Evaluated:
    if (project / ".git").exists():
        return _done("scaffold", f"data/{build}/.git")
    return _todo(
        "scaffold", f"no data/{build}/.git", OPERATOR, "scaffold the build", f"deltactl init {build}"
    )


def _plan_stage(build: str, numbers: list[int], stems: list[str]) -> _Evaluated:
    if numbers:
        planned = ", ".join(stems) or "no directives"
        return _done("plan", f"{len(numbers)} milestone(s): {planned}")
    return _todo(
        "plan",
        "no MILESTONE_<n>.md",
        OPERATOR,
        "plan the build's directives",
        f"deltactl plan --directive <directive> ... --build {build}",
    )


def _plan_review_stage(
    project: Path,
    build: str,
    records: Path,
    satellite: Path | None,
    stems: list[str],
    started: bool,
    run,
) -> _Evaluated:
    name = "plan review"
    architect = ARCHITECT if satellite is None else PROJECT_ARCHITECT
    reports = records / ".ai" / "reports"
    reviews = review_reports(reports, _MODE1_PREFIX, build)
    target = reports / f"{_MODE1_PREFIX}_{build}.md"
    edits = plan_edit_times(project, stems, run)

    if reviews:
        found = ", ".join(path.name for path in reviews)
        stage = Stage(name, "done", found)
        newest = max(path.stat().st_mtime for path in reviews)
        if started or any(edited > newest for edited in edits):
            return stage, None
        where = found if satellite is None else ", ".join(str(path) for path in reviews)
        action = (
            f"disposition the Mode-1 review's findings ({where}), then "
            f"`deltactl run --build {build}`"
        )
        return stage, NextStep(architect, action, _architect_command(build), name)

    if started:
        return Stage(name, "skipped", "not run before the build started"), None

    warnings = reports / f"PLAN_WARNINGS_{build}.md"
    brief = None if satellite is None else _brief_path(satellite, build)
    dispositions = [warnings.name] if warnings.is_file() else []
    if edits:
        dispositions.append(f"{len(edits)} plan: hand-edit(s)")
    evidence = f"no {_MODE1_PREFIX} report"
    if dispositions:
        evidence += f"; warnings dispositioned: {', '.join(dispositions)}"

    if dispositions and (brief is None or brief.is_file()):
        action = "the Mode-1 plan review"
        if edits:
            action += " of the edited plan"
        if brief is not None:
            action += f": read the brief {brief}, write {target}"
        return _todo(name, evidence, REVIEWER, action, f"deltactl session reviewer --plan {build}")

    shown = f".ai/reports/{warnings.name}" if satellite is None else str(warnings)
    action = (
        f"disposition the detector warnings before the plan review: {shown}, or a `plan:` "
        f"hand-edit commit in data/{build}"
    )
    if brief is not None:
        action += f"; the review needs the brief {brief}"
    return _todo(name, evidence, architect, action, _architect_command(build))


def _build_stage(
    project: Path, build: str, numbers: list[int], architect: str
) -> tuple[Stage, NextStep | None, bool]:
    """Stage 4, and whether the build started."""
    name = "build"
    state_file = project / ".ai" / "foreman_state.json"
    claude = project / ".claude"
    has_state = state_file.exists()
    started = has_state or (
        claude.is_dir()
        and any(_THREAD_LOG_RE.fullmatch(path.name) and path.is_file() for path in claude.iterdir())
    )
    state: dict = {}
    if has_state:
        try:
            loaded = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            loaded = None
        if isinstance(loaded, dict):
            state = loaded
    last = state.get("last_processed_milestone")
    if not isinstance(last, int):
        last = 0
    highest = max(numbers, default=0)

    if "operator_review" in state:
        review = state["operator_review"] if isinstance(state["operator_review"], dict) else {}
        milestone = review.get("milestone", last)
        summary = " ".join(str(review.get("summary", "no summary")).split())
        action = (
            f"disposition the operator-review pause at milestone {milestone}: {summary} — "
            f"then resume with `deltactl run --build {build}`"
        )
        stage, step = _todo(
            name, f"paused at milestone {milestone}", architect, action, _architect_command(build)
        )
        return stage, step, started

    if state and numbers and last >= highest:
        stage, step = _done(name, f"milestone {last} of {highest}")
        return stage, step, started

    if not started:
        evidence = "not started"
    elif state:
        evidence = f"milestone {last} of {highest}"
    else:
        evidence = "started; no milestone recorded"
    stage, step = _todo(
        name, evidence, OPERATOR, "run the build's milestones", f"deltactl run --build {build}"
    )
    return stage, step, started


@dataclass(frozen=True)
class _Gate:
    """One gated stem: its evidence entry and, when it passes, its pending Operator rows."""

    stem: str
    entry: str
    passed: bool
    mark: str
    pending: int = 0
    hand: tuple[str, ...] = ()


def _read_gate(path: Path, stem: str, label: str, mark: str) -> _Gate:
    report = _read_report(path)
    if report is None:
        return _Gate(stem, f"{label} missing", False, mark)
    result = gate_result(report)
    if result == "PASS":
        entry, passed = f"{label} PASS", True
    elif result == "FAIL" and accepted_fail(report) is not None:
        entry, passed = f"{label} FAIL (accepted)", True
    else:
        entry, passed = f"{label} {result}", False
    return _Gate(
        stem,
        entry,
        passed,
        mark,
        pending=len(pending_operator_steps(report)),
        hand=tuple(hand_run_commands(report)),
    )


def _gates_evidence(gates: list[_Gate], *, counted: bool) -> str:
    entries = []
    for gate in gates:
        entry = gate.entry
        if counted and gate.pending:
            entry += f" ({gate.pending} Operator step(s) pending)"
        entries.append(entry + gate.mark)
    return " · ".join(entries)


def _operator_gate_step(gates: list[_Gate], build: str, evidence: str) -> _Evaluated:
    """The step over the pending rows: the scripted rerun first, then the hand-run commands."""
    scripted = [(gate.stem, gate.pending - len(gate.hand)) for gate in gates]
    scripted = [(stem, count) for stem, count in scripted if count]
    counts = scripted or [(gate.stem, len(gate.hand)) for gate in gates if gate.hand]
    total = sum(count for _, count in counts)
    listed = ", ".join(f"{stem} {count}" for stem, count in counts)
    head = f"the gate span's {total} pending Operator step(s)"
    if scripted:
        action = (
            f"{head} ({listed}): approve them as one block and run them, then the Project "
            "Architect records each in its report; or decline each with a reason in its report"
        )
        command = (
            f"DELTA_GATE_OPERATOR=1 deltactl gate run --build {build} --directive "
            f"{' '.join(stem for stem, _ in scripted)}"
        )
    else:
        action = (
            f"{head} run by hand ({listed}): run each, then the Project Architect records each "
            "in its report; or decline each with a reason in its report"
        )
        command = "; ".join(command for gate in gates for command in gate.hand)
    return _todo("gates", evidence, OPERATOR, action, command)


def _gates_stage(
    project: Path, build: str, satellite: Path | None, stems: list[str], run
) -> _Evaluated:
    name = "gates"

    def span(evidence: str) -> _Evaluated:
        if satellite is None:
            action = "the §7.2 gate span (preflight, every directive's gate, cleanup)"
            command = f"deltactl session integration --build {build}"
            return _todo(name, evidence, INTEGRATION, action, command)
        action = (
            "the §7.2 gate span on the host (preflight, each directive's gate scripts through "
            "`deltactl gate run`, cleanup), one report per directive at "
            f"{satellite}/.ai/reports/GATE_<directive>_{build}.md"
        )
        return _todo(name, evidence, PROJECT_ARCHITECT, action, _architect_command(build))

    try:
        reruns = rerun_stems(project)
    except ValueError as exc:
        return span(str(exc))
    if not stems:
        return span("no directives")

    gated = [(stem, "") for stem in stems]
    gated += [(stem, _RERUN_MARK) for stem in dict.fromkeys(reruns) if stem not in stems]
    gates = []
    for stem, mark in gated:
        if satellite is None:
            label = gate_report_id(stem)
            path = project / ".ai" / "reports" / f"GATE_{label}_OPERATOR_PASS.md"
        else:
            label = stem
            path = satellite_gate_report(satellite, stem, build)
        gate = _read_gate(path, stem, label, mark)
        # A factory report's rows are not read: only a satellite's gates wait on the Operator.
        gates.append(gate if satellite is not None else replace(gate, pending=0, hand=()))

    if not all(gate.passed for gate in gates):
        return span(_gates_evidence(gates, counted=False))
    evidence = _gates_evidence(gates, counted=True)
    if any(gate.pending for gate in gates):
        return _operator_gate_step(gates, build, evidence)
    return _done(name, evidence)


def _givens_stage(
    framework_root: Path, build: str, satellite: Path | None, stems: list[str]
) -> _Evaluated:
    if satellite is None:
        architect = ARCHITECT
        missing = missing_review_givens(framework_root, build)
    else:
        architect = PROJECT_ARCHITECT
        missing = missing_satellite_givens(build, satellite, stems)
    if not missing:
        return _done("givens", "all present")
    action = f"write the build review's givens: {'; '.join(missing)}"
    return _todo("givens", f"{len(missing)} missing", architect, action, _architect_command(build))


def _build_review_stage(build: str, records: Path, satellite: Path | None) -> _Evaluated:
    name = "build review"
    reports = records / ".ai" / "reports"
    reviews = review_reports(reports, _MODE2_PREFIX, build)
    if reviews:
        return _done(name, ", ".join(path.name for path in reviews))
    action = "the Mode-2 build review"
    if satellite is not None:
        action += (
            f": read the brief {_brief_path(satellite, build)}, write "
            f"{reports / f'{_MODE2_PREFIX}_{build}.md'}"
        )
    return _todo(
        name,
        f"no {_MODE2_PREFIX} report",
        REVIEWER,
        action,
        f"deltactl session reviewer --build {build}",
    )


def _close_stage(build: str, records: Path, architect: str, run) -> _Evaluated:
    name = "close packet"
    trailer = f"{CLOSE_PACKET_TRAILER}: {build}"
    if close_packet_committed(records, build, run):
        return _done(name, trailer)
    action = f"write the close packet and commit it with the trailer `{trailer}`"
    return _todo(
        name, f"no {CLOSE_PACKET_TRAILER} commit", architect, action, _architect_command(build)
    )


def _closed_step(framework_root: Path, build: str, satellite: Path | None, run) -> NextStep:
    if satellite is not None:
        action = (
            f"the cycle is closed: promote the build into the satellite {satellite} "
            "(its dry run, then without --dry-run), or plan the next build"
        )
        command = f"deltactl promote satellite --build {build} --repo {satellite} --dry-run"
    elif promotes_in_place(framework_root, run):
        action = (
            f"the cycle is closed: promote the build into the framework repository "
            f"{framework_root} (its dry run, then without --dry-run), or plan the next build"
        )
        command = f"deltactl promote framework --build {build} --dry-run"
    else:
        action = (
            "the cycle is closed: promote the build into a new framework root, or plan the next build"
        )
        command = f"deltactl promote build --from data/{build} --to <new framework root>"
    owner = OPERATOR if satellite is None else PROJECT_ARCHITECT
    return NextStep(owner, action, command, "closed")


def _after_close(
    framework_root: Path, build: str, satellite: Path | None, run
) -> tuple[list[Stage], NextStep]:
    """The stages found after the close packet, and the step that follows the last of them."""
    repo = framework_root if satellite is None else satellite
    promotion = promoted_by(repo, build, run)
    if promotion is None:
        return [], _closed_step(framework_root, build, satellite, run)
    stages = [Stage("promoted", "done", f"{PROMOTED_BUILD_TRAILER}: {build} ({promotion[:12]})")]

    release = released_by(repo, promotion, run)
    if release is None:
        action = (
            f"{build} is promoted ({promotion[:12]}): the repository's own check on the promoted "
            "tree, then release it (its dry run first), or plan the next build"
        )
        command = f"deltactl promote release --tag <tag> --repo {repo} --dry-run"
        architect = ARCHITECT if satellite is None else PROJECT_ARCHITECT
        return stages, NextStep(architect, action, command, "promoted")
    tags = [line for line in _git_lines(repo, ["tag", "--points-at", release], run) if line]
    stages.append(Stage("released", "done", f"{release[:12]} {', '.join(tags) or 'untagged'}"))

    published = published_ref(repo, release, run)
    if published is None:
        action = (
            f"{build} is released ({release[:12]}): publish it to the release remote (its dry run "
            "first), or plan the next build (a publish made from another clone shows here after "
            "`git fetch`)"
        )
        tag = tags[0] if len(tags) == 1 else "<tag>"
        # `<release remote>` stays a placeholder: only the tag is prescribed to be filled in.
        command = (
            f"deltactl promote publish --tag {tag} --remote <release remote> --repo {repo} --dry-run"
        )
        return stages, NextStep(OPERATOR, action, command, "released")
    ref, sha = published
    stages.append(Stage("published", "done", f"{ref} ({sha[:12]})"))
    action = f"{build} is published ({ref}): the cycle is complete, plan the next build"
    return stages, NextStep(OPERATOR, action, None, "published")


# ---- the cycle ----------------------------------------------------------------------------------


def build_cycle(framework_root: Path, build: str, run=subprocess.run) -> Cycle:
    framework_root = Path(framework_root)
    project = framework_root / "data" / build
    satellite = satellite_root(project)
    records = framework_root if satellite is None else satellite
    architect = ARCHITECT if satellite is None else PROJECT_ARCHITECT

    numbers = _milestone_numbers(project)
    stems = planned_stems(project)
    built, build_step, started = _build_stage(project, build, numbers, architect)
    evaluated = [
        _scaffold_stage(project, build),
        _plan_stage(build, numbers, stems),
        _plan_review_stage(project, build, records, satellite, stems, started, run),
        (built, build_step),
        _gates_stage(project, build, satellite, stems, run),
        _givens_stage(framework_root, build, satellite, stems),
        _build_review_stage(build, records, satellite),
        _close_stage(build, records, architect, run),
    ]
    stages = [stage for stage, _ in evaluated]
    step = next((step for _, step in evaluated if step is not None), None)

    successor = superseded_by(records, build, run)
    if successor is not None:
        stages = [
            replace(stage, status="skipped") if stage.status == "todo" else stage
            for stage in stages
        ]
        stages.append(Stage("superseded", "done", f"{SUPERSEDED_BY_TRAILER}: {successor}"))
        step = NextStep(
            OPERATOR,
            f"none: the cycle ended, {build} was superseded by {successor}",
            f"deltactl next --build {successor}",
            "superseded",
        )
    elif step is None:
        found, step = _after_close(framework_root, build, satellite, run)
        stages += found
    return Cycle(build, tuple(stages), step, started)


def render(cycle: Cycle) -> list[str]:
    lines = [f"=== deltactl next — {cycle.build}"]
    lines += [f"  [{stage.status}] {stage.name}  {stage.evidence}" for stage in cycle.stages]
    lines.append(f"Next — {cycle.next.owner}: {cycle.next.action}")
    if cycle.next.command is not None:
        lines.append(f"  {cycle.next.command}")
    return lines


def cmd_next(framework_root: Path, build: str, out=None, run=subprocess.run) -> int:
    if not (Path(framework_root) / "data" / build).is_dir():
        raise FileNotFoundError(
            f"no build directory data/{build} under {framework_root}. "
            f"Builds here: {', '.join(build_names(framework_root)) or 'none'}. "
            f"To create it: deltactl init {build}"
        )
    out = sys.stdout if out is None else out
    for line in render(build_cycle(framework_root, build, run)):
        print(line, file=out)
    return 0


def next_report(framework_root: Path, build: str) -> list[str]:
    return render(build_cycle(framework_root, build))
