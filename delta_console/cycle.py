"""The build cycle: `deltactl next` (DeltaConsoleCycle §4.1).

Every stage of a build leaves an artifact on disk, so the cycle is read from those artifacts and
nothing else: this module writes nothing and keeps no state. `build_cycle` reads the eight stages in
order (plus `superseded`, `promoted`, `released` and `published` when found), and names the first
step not yet taken: whose it is, what it is, and its command. Core's `plan` and `run` reach it only
through `workflows.NEXT_REPORT`, which `commands/cycle.py` sets to `next_report`.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from delta_console.anchors import record_path
from delta_console.build_records import (  # noqa: F401 (console_root: Core's, re-exported)
    CLOSE_PACKET_TRAILER,
    SUPERSEDED_BY_TRAILER,
    accepted_fail,
    console_root,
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

_GIT_TIMEOUT_SECONDS = 10
HAND_RUN_MARK = "(the Operator, by hand)"
SCOPE_FILE = ".ai/SCOPE.json"

_MILESTONE_RE = re.compile(r"^MILESTONE_(\d+)\.md$")
_SD_STEM_RE = re.compile(r"^SD_(\d+[a-z]?)_")
_UUID_JSONL_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\.jsonl$"
)
_CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")
_SEPARATOR_CELL_RE = re.compile(r"^:?-+:?$")
_NO_REASON = frozenset({"", "-", "—"})

_MODE1 = "AR_MODE1_PREREVIEW"
_MODE2 = "AR_MODE2_BUILDREVIEW"
_RERUN_MARK = " (rerun: §7.2 changed)"
_FACTORY_GATE_SPAN = "the §7.2 gate span (preflight, every directive's gate, cleanup)"


# --------------------------------------------------------------------------------------------
# Data models
# --------------------------------------------------------------------------------------------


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
    stage: str = ""


@dataclass(frozen=True)
class Cycle:
    build: str
    stages: tuple[Stage, ...]
    next: NextStep
    started: bool = False


# --------------------------------------------------------------------------------------------
# Git
# --------------------------------------------------------------------------------------------


def _git_lines(repo: Path, args: list[str], run=subprocess.run) -> list[str]:
    """`git -C <repo> <args>`'s stdout lines; no lines without a `.git` or on any failure."""
    repo = Path(repo)
    if not (repo / ".git").exists():
        return []
    try:
        result = run(
            ["git", "-C", str(repo), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    return (result.stdout or "").splitlines()


def _values(text: str) -> list[str]:
    return [value.strip() for value in text.split(",") if value.strip()]


def promoted_by(repo: Path, build: str, run=subprocess.run) -> str | None:
    """The newest commit on `repo`'s HEAD whose `Promoted-Build` values include `build` exactly."""
    fmt = f"--format=%H%x09%(trailers:key={PROMOTED_BUILD_TRAILER},valueonly,separator=%x2C)"
    for line in _git_lines(repo, ["log", fmt], run):
        sha, _, values = line.partition("\t")
        if build in _values(values):
            return sha.strip()
    return None


def promotes_in_place(framework_root: Path, run=subprocess.run) -> bool:
    """True when a commit on the root's first-parent `main` carries a `Promoted-Build` trailer."""
    fmt = f"--format=%(trailers:key={PROMOTED_BUILD_TRAILER},valueonly)"
    lines = _git_lines(framework_root, ["log", "--first-parent", "main", fmt], run)
    return any(line.strip() for line in lines)


def released_by(repo: Path, promotion: str, run=subprocess.run) -> str | None:
    """The newest commit on any ref whose `Promotion-Commit` values include `promotion` exactly."""
    fmt = f"--format=%H%x09%(trailers:key={PROMOTION_COMMIT_TRAILER},valueonly,separator=%x2C)"
    for line in _git_lines(repo, ["log", "--all", fmt], run):
        sha, _, values = line.partition("\t")
        if promotion in _values(values):
            return sha.strip()
    return None


def published_ref(repo: Path, release: str, run=subprocess.run) -> tuple[str, str] | None:
    """The first remote's published branch at `release` or after it, from local refs only."""
    try:
        branch = load_satellite_manifest(Path(repo)).published_branch
    except (OSError, ValueError):
        return None
    remotes = [line.strip() for line in _git_lines(repo, ["remote"], run) if line.strip()]
    wanted = {f"refs/remotes/{remote}/{branch}" for remote in remotes}
    lines = _git_lines(
        repo,
        ["for-each-ref", "--contains", release, "--format=%(refname)%09%(objectname)", "refs/remotes"],
        run,
    )
    for line in lines:
        ref, _, sha = line.partition("\t")
        if ref in wanted:
            return ref, sha.strip()
    return None


def _tags_at(repo: Path, sha: str, run=subprocess.run) -> list[str]:
    return [line.strip() for line in _git_lines(repo, ["tag", "--points-at", sha], run) if line.strip()]


def plan_edit_times(project_dir: Path, stems: list[str], run=subprocess.run) -> list[int]:
    """The committer times of the target's `plan: ` commits that plan no stem: its hand-edits."""
    planned = {f"plan: {stem}" for stem in stems}
    times: list[int] = []
    for line in _git_lines(project_dir, ["log", "--format=%ct%x09%s"], run):
        stamp, _, subject = line.partition("\t")
        if not subject.startswith("plan: ") or subject in planned:
            continue
        try:
            times.append(int(stamp.strip()))
        except ValueError:
            continue
    return times


def close_packet_committed(framework_root: Path, build: str, run=subprocess.run) -> bool:
    """True when a commit's `Close-Packet` trailer value equals `build` exactly."""
    fmt = f"--format=%(trailers:key={CLOSE_PACKET_TRAILER},valueonly,separator=%x0A)"
    return any(line.strip() == build for line in _git_lines(framework_root, ["log", fmt], run))


def superseded_by(framework_root: Path, build: str, run=subprocess.run) -> str | None:
    """The first `Superseded-By` of the newest commit closing `build` that carries one."""
    fmt = (
        f"--format=%(trailers:key={CLOSE_PACKET_TRAILER},valueonly,separator=%x2C)%x09"
        f"%(trailers:key={SUPERSEDED_BY_TRAILER},valueonly,separator=%x2C)"
    )
    for line in _git_lines(framework_root, ["log", fmt], run):
        closes, _, superseding = line.partition("\t")
        if build not in _values(closes):
            continue
        new = _values(superseding)
        if new:
            return new[0]
    return None


# --------------------------------------------------------------------------------------------
# The records
# --------------------------------------------------------------------------------------------


def gate_report_id(stem: str) -> str:
    """`SD_03a_Planning_Engine` → `SD03a`; any other stem is its own id."""
    match = _SD_STEM_RE.match(stem)
    return f"SD{match.group(1)}" if match else stem


def _table_rows(report: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in report.splitlines():
        text = line.strip()
        if not text.startswith("|"):
            continue
        cells = [cell.strip() for cell in _CELL_SPLIT_RE.split(text)]
        if cells and cells[0] == "":
            cells = cells[1:]
        if cells and cells[-1] == "" and text.endswith("|") and not text.endswith("\\|"):
            cells = cells[:-1]
        if not cells or all(_SEPARATOR_CELL_RE.match(cell) for cell in cells):
            continue
        rows.append(cells)
    return rows


def _pending_rows(report: str) -> list[list[str]]:
    pending = []
    for cells in _table_rows(report):
        last = cells[-1]
        if last == "OPERATOR":
            pending.append(cells)
        elif last == "DECLINED" and (len(cells) < 2 or cells[-2] in _NO_REASON):
            pending.append(cells)
    return pending


def _hand_run(cells: list[str]) -> str | None:
    for cell in cells[:-1]:
        if HAND_RUN_MARK not in cell:
            continue
        for part in cell.split(";"):
            if HAND_RUN_MARK in part:
                command = part.replace("`", "").replace(HAND_RUN_MARK, "")
                return " ".join(command.split())
    return None


def pending_operator_steps(report: str) -> list[str]:
    """The first cell of each table row left to the Operator (`OPERATOR`, or reasonless `DECLINED`)."""
    return [cells[0] for cells in _pending_rows(report)]


def hand_run_commands(report: str) -> list[str]:
    """The command of each pending row the Operator runs by hand, in report order."""
    commands = []
    for cells in _pending_rows(report):
        command = _hand_run(cells)
        if command is not None:
            commands.append(command)
    return commands


def review_reports(reports_dir: Path, prefix: str, build: str) -> list[Path]:
    """The `<prefix>_<build>[_<round>].md` reports, sorted; a longer build name never matches."""
    reports_dir = Path(reports_dir)
    if not reports_dir.is_dir():
        return []
    pattern = re.compile(rf"^{re.escape(prefix)}_{re.escape(build)}(?:_\w+)?\.md$")
    return sorted(p for p in reports_dir.iterdir() if p.is_file() and pattern.match(p.name))


def preconditions_path(framework_root: Path, build: str) -> Path:
    return Path(framework_root) / ".ai" / "reports" / f"PRECONDITIONS_{build}.md"


def missing_review_givens(framework_root: Path, build: str) -> list[str]:
    """One line per absent given of a factory build's Mode-2 review."""
    framework_root = Path(framework_root)
    missing: list[str] = []
    path = preconditions_path(framework_root, build)
    if not path.is_file():
        missing.append(f"{path} (the Framework Architect's precondition record)")
    directives = framework_root / ".ai" / "_directives"
    goldens = sorted(directives.glob("*.golden.md")) if directives.is_dir() else []
    for golden in goldens:
        stem = golden.name[: -len(".golden.md")]
        if not record_path(framework_root, build, stem).is_file():
            missing.append(
                f"anchors for {stem} (deltactl eval anchors --directive {stem} --build {build})"
            )
    return missing


def _brief_path(satellite: Path, build: str) -> Path:
    return Path(satellite) / ".ai" / "reports" / f"REVIEW_BRIEF_{build}.md"


def missing_satellite_givens(build: str, satellite: Path, stems: list[str]) -> list[str]:
    """One line per absent given of a satellite build's Mode-2 review: the brief, its planned anchors."""
    satellite = Path(satellite)
    missing: list[str] = []
    brief = _brief_path(satellite, build)
    if not brief.is_file():
        missing.append(f"{brief} (the Project Architect's review brief)")
    directives = satellite / ".ai" / "_directives"
    for stem in stems:
        if not (directives / f"{stem}.golden.md").is_file():
            continue
        if not record_path(satellite, build, stem).is_file():
            missing.append(
                f"anchors for {stem} (deltactl eval anchors --directive {stem} --build {build} "
                f"--directives-dir {directives})"
            )
    return missing


def rerun_stems(project_dir: Path) -> list[str]:
    """`.ai/SCOPE.json`'s `gates_rerun` list; `[]` when the file is absent."""
    path = Path(project_dir) / SCOPE_FILE
    if not path.exists():
        return []

    def ill_formed(why: str) -> ValueError:
        return ValueError(f".ai/SCOPE.json ill-formed: {why}")

    try:
        text = path.read_bytes().decode("utf-8")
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
    return list(stems)


def build_names(framework_root: Path) -> list[str]:
    """The sorted names of the directories under `<root>/data/` that hold a `.git`."""
    data = Path(framework_root) / "data"
    if not data.is_dir():
        return []
    return sorted(p.name for p in data.iterdir() if p.is_dir() and (p / ".git").exists())


def _read(path: Path) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _milestone_numbers(milestones: Path) -> list[int]:
    if not milestones.is_dir():
        return []
    numbers = []
    for path in milestones.iterdir():
        match = _MILESTONE_RE.match(path.name)
        if match and path.is_file():
            numbers.append(int(match.group(1)))
    return sorted(numbers)


def _foreman_state(project: Path) -> dict | None:
    path = project / ".ai" / "foreman_state.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _thread_logged(project: Path) -> bool:
    claude = project / ".claude"
    if not claude.is_dir():
        return False
    return any(p.is_file() and _UUID_JSONL_RE.match(p.name) for p in claude.iterdir())


# --------------------------------------------------------------------------------------------
# The cycle
# --------------------------------------------------------------------------------------------


def _gate_entry(stem_id: str, path: Path) -> tuple[str, bool, str | None]:
    """`(entry, passed, text)`: a report reading PASS, or FAIL with an accepted reason, passes."""
    text = _read(path) if path.is_file() else None
    if text is None:
        return (f"{stem_id} UNREADABLE" if path.exists() else f"{stem_id} missing"), False, None
    result = gate_result(text)
    if result == "PASS":
        return f"{stem_id} PASS", True, text
    if result == "FAIL" and accepted_fail(text) is not None:
        return f"{stem_id} FAIL (accepted)", True, text
    return f"{stem_id} {result}", False, text


def _gates(
    build: str,
    project: Path,
    stems: list[str],
    satellite: Path | None,
    architect: str,
) -> tuple[Stage, NextStep]:
    """The gates stage and the step it names while not done."""
    if satellite is None:
        span = NextStep(
            INTEGRATION, _FACTORY_GATE_SPAN, f"deltactl session integration --build {build}", "gates"
        )
    else:
        span = NextStep(
            architect,
            "the §7.2 gate span on the host (preflight, each directive's gate scripts through "
            "`deltactl gate run`, cleanup), one report per directive at "
            f"{satellite}/.ai/reports/GATE_<directive>_{build}.md",
            f"deltactl session architect --build {build}",
            "gates",
        )
    if not stems:
        return Stage("gates", "todo", "no directives"), span
    try:
        reruns = rerun_stems(project)
    except ValueError as exc:
        return Stage("gates", "todo", str(exc)), span
    gated = list(stems)
    marked: set[str] = set()
    for stem in reruns:
        if stem not in gated:
            gated.append(stem)
            marked.add(stem)

    entries: list[str] = []
    passed_all = True
    pending: list[tuple[str, list[list[str]]]] = []
    for stem in gated:
        if satellite is None:
            ident = gate_report_id(stem)
            path = project / ".ai" / "reports" / f"GATE_{ident}_OPERATOR_PASS.md"
        else:
            ident = stem
            path = satellite_gate_report(satellite, stem, build)
        entry, passed, text = _gate_entry(ident, path)
        passed_all = passed_all and passed
        if satellite is not None and text is not None:
            rows = _pending_rows(text)
            if rows:
                entry += f" ({len(rows)} Operator step(s) pending)"
                pending.append((stem, rows))
        if stem in marked:
            entry += _RERUN_MARK
        entries.append(entry)
    evidence = " · ".join(entries)
    if not passed_all:
        return Stage("gates", "todo", evidence), span
    if not pending:
        return Stage("gates", "done", evidence), span

    scripted = [(stem, [r for r in rows if _hand_run(r) is None]) for stem, rows in pending]
    scripted = [(stem, rows) for stem, rows in scripted if rows]
    if scripted:
        total = sum(len(rows) for _, rows in scripted)
        counts = ", ".join(f"{stem} {len(rows)}" for stem, rows in scripted)
        step = NextStep(
            OPERATOR,
            f"the gate span's {total} pending Operator step(s) ({counts}): approve them as one "
            "block and run them, then the Project Architect records each in its report; or "
            "decline each with a reason in its report",
            f"DELTA_GATE_OPERATOR=1 deltactl gate run --build {build} --directive "
            + " ".join(stem for stem, _ in scripted),
            "gates",
        )
    else:
        total = sum(len(rows) for _, rows in pending)
        counts = ", ".join(f"{stem} {len(rows)}" for stem, rows in pending)
        commands = [_hand_run(row) for _, rows in pending for row in rows]
        step = NextStep(
            OPERATOR,
            f"the gate span's {total} pending Operator step(s) run by hand ({counts}): run each, "
            "then the Project Architect records each in its report; or decline each with a "
            "reason in its report",
            "; ".join(c for c in commands if c),
            "gates",
        )
    return Stage("gates", "todo", evidence), step


def build_cycle(framework_root: Path, build: str, run=subprocess.run) -> Cycle:
    """The build's stages, each read from its artifact, and the first step not yet taken."""
    framework_root = Path(framework_root)
    project = framework_root / "data" / build
    reports = framework_root / ".ai" / "reports"
    milestones = project / ".ai" / "milestones"
    satellite = satellite_root(project)
    records = reports if satellite is None else Path(satellite) / ".ai" / "reports"
    repo = framework_root if satellite is None else Path(satellite)
    architect = ARCHITECT if satellite is None else PROJECT_ARCHITECT
    architect_cmd = f"deltactl session architect --build {build}"

    stages: list[Stage] = []
    steps: list[NextStep | None] = []

    def add(stage: Stage, step: NextStep | None) -> None:
        stages.append(stage)
        steps.append(step)

    # 1. scaffold
    scaffolded = (project / ".git").exists()
    add(
        Stage("scaffold", "done" if scaffolded else "todo",
              f"data/{build}/.git" if scaffolded else f"no data/{build}/.git"),
        None if scaffolded else NextStep(OPERATOR, "scaffold the build", f"deltactl init {build}", "scaffold"),
    )

    # 2. plan
    numbers = _milestone_numbers(milestones)
    stems = planned_stems(project)
    if numbers:
        add(
            Stage("plan", "done",
                  f"{len(numbers)} milestone(s); planned: {', '.join(stems) or 'none'}"),
            None,
        )
    else:
        add(
            Stage("plan", "todo", "no MILESTONE_<n>.md"),
            NextStep(
                OPERATOR,
                "plan the build from its directives",
                f"deltactl plan --directive <directive> ... --build {build}",
                "plan",
            ),
        )

    # 4's reading, needed by 3
    state = _foreman_state(project)
    started = state is not None or _thread_logged(project)

    # 3. plan review
    edits = plan_edit_times(project, stems, run)
    mode1 = review_reports(records, _MODE1, build)
    warnings = records / f"PLAN_WARNINGS_{build}.md"
    brief = _brief_path(satellite, build) if satellite is not None else None
    mode1_target = records / f"{_MODE1}_{build}.md"
    if mode1:
        newest = max(p.stat().st_mtime for p in mode1)
        step = None
        if not started and not any(t > newest for t in edits):
            step = NextStep(
                architect,
                f"disposition the plan review's findings ({mode1[-1]}); when none needs an "
                f"edit, deltactl run --build {build}",
                architect_cmd,
                "plan review",
            )
        add(Stage("plan review", "done", ", ".join(p.name for p in mode1)), step)
    elif started:
        add(Stage("plan review", "skipped", "not run before the build started"), None)
    else:
        record_exists = warnings.is_file()
        dispositioned = (bool(edits) or record_exists) and (satellite is None or brief.is_file())
        evidence = f"no {_MODE1}_{build}.md"
        if record_exists:
            evidence += f"; warnings record {warnings}"
        if dispositioned:
            action = "the plan review (Mode 1)" + (" of the edited plan" if edits else "")
            if satellite is not None:
                action += f": read the brief {brief}, then write {mode1_target}"
            step = NextStep(REVIEWER, action, f"deltactl session reviewer --plan {build}", "plan review")
        else:
            action = (
                "disposition deltactl plan's detector warnings (a plan: hand-edit commit, or a "
                f"false positive recorded in {warnings})"
            )
            if satellite is not None:
                action += f", and write the review brief {brief}"
            action += ", then the plan review"
            step = NextStep(architect, action, architect_cmd, "plan review")
        add(Stage("plan review", "todo", evidence), step)

    # 4. build
    last = max(numbers) if numbers else 0
    review = state.get("operator_review") if state else None
    processed = state.get("last_processed_milestone") if state else None
    processed = processed if isinstance(processed, int) and not isinstance(processed, bool) else 0
    if review:
        milestone = review.get("milestone") if isinstance(review, dict) else None
        summary = review.get("summary") if isinstance(review, dict) else None
        add(
            Stage("build", "todo", f"operator review at milestone {milestone}"),
            NextStep(
                architect,
                f"the operator-review pause at milestone {milestone}: {summary}; record the "
                f"disposition, then deltactl run --build {build} resumes the build",
                architect_cmd,
                "build",
            ),
        )
    elif started and numbers and processed >= last:
        add(Stage("build", "done", f"milestone {processed} of {last}"), None)
    else:
        evidence = f"milestone {processed} of {last}" if started else "not started"
        action = "resume the build" if started else "run the build"
        add(Stage("build", "todo", evidence), NextStep(OPERATOR, action, f"deltactl run --build {build}", "build"))

    # 5. gates
    gate_stage, gate_step = _gates(build, project, stems, satellite, architect)
    add(gate_stage, None if gate_stage.status == "done" else gate_step)

    # 6. givens
    if satellite is None:
        missing = missing_review_givens(framework_root, build)
    else:
        missing = missing_satellite_givens(build, satellite, stems)
    if missing:
        add(
            Stage("givens", "todo", f"{len(missing)} missing"),
            NextStep(architect, "the build review's givens: " + "; ".join(missing), architect_cmd, "givens"),
        )
    else:
        add(Stage("givens", "done", "every given present"), None)

    # 7. build review
    mode2 = review_reports(records, _MODE2, build)
    if mode2:
        add(Stage("build review", "done", ", ".join(p.name for p in mode2)), None)
    else:
        action = "the build review (Mode 2)"
        if satellite is not None:
            action += f": read the brief {brief}, then write {records / f'{_MODE2}_{build}.md'}"
        add(
            Stage("build review", "todo", f"no {_MODE2}_{build}.md"),
            NextStep(REVIEWER, action, f"deltactl session reviewer --build {build}", "build review"),
        )

    # 8. close packet
    if close_packet_committed(repo, build, run):
        add(Stage("close packet", "done", f"{CLOSE_PACKET_TRAILER}: {build}"), None)
    else:
        add(
            Stage("close packet", "todo", f"no commit in {repo} carrying {CLOSE_PACKET_TRAILER}: {build}"),
            NextStep(
                architect,
                f"the close packet, whose last commit in {repo} carries {CLOSE_PACKET_TRAILER}: {build}",
                architect_cmd,
                "close packet",
            ),
        )

    # Supersession ends the cycle whatever the other stages read.
    new = superseded_by(repo, build, run)
    if new is not None:
        stages = [
            Stage(s.name, "skipped", s.evidence) if s.status == "todo" else s for s in stages
        ]
        stages.append(Stage("superseded", "done", f"{SUPERSEDED_BY_TRAILER}: {new}"))
        step = NextStep(
            OPERATOR,
            f"none: the cycle ended, {build} was superseded by {new}",
            f"deltactl next --build {new}",
            "superseded",
        )
        return Cycle(build, tuple(stages), step, started)

    pending = next((step for step in steps if step is not None), None)
    if pending is not None or any(s.status == "todo" for s in stages):
        if pending is None:  # pragma: no cover - every todo stage names a step
            pending = NextStep(OPERATOR, "inspect the build", None, "")
        return Cycle(build, tuple(stages), pending, started)

    # The closed step, then promotion, release and publication when found.
    if satellite is not None:
        step = NextStep(
            PROJECT_ARCHITECT,
            f"the cycle is closed: promote the build into the satellite {satellite} (its dry run, "
            "then without --dry-run), or plan the next build",
            f"deltactl promote satellite --build {build} --repo {satellite} --dry-run",
            "closed",
        )
    elif promotes_in_place(framework_root, run):
        step = NextStep(
            OPERATOR,
            f"the cycle is closed: promote the build into the framework repository {framework_root} "
            "(its dry run, then without --dry-run), or plan the next build",
            f"deltactl promote framework --build {build} --dry-run",
            "closed",
        )
    else:
        step = NextStep(
            OPERATOR,
            "the cycle is closed: promote the build into a new framework root, or plan the next build",
            f"deltactl promote build --from data/{build} --to <new framework root>",
            "closed",
        )

    promotion = promoted_by(repo, build, run)
    if promotion is not None:
        stages.append(Stage("promoted", "done", f"{PROMOTED_BUILD_TRAILER}: {build} ({promotion[:12]})"))
        step = NextStep(
            architect,
            f"{build} is promoted ({promotion[:12]}): the repository's own check on the promoted "
            "tree, then release it (its dry run first), or plan the next build",
            f"deltactl promote release --tag <tag> --repo {repo} --dry-run",
            "promoted",
        )
        release = released_by(repo, promotion, run)
        if release is not None:
            tags = _tags_at(repo, release, run)
            stages.append(Stage("released", "done", f"{release[:12]} {', '.join(tags) or 'untagged'}"))
            tag = tags[0] if len(tags) == 1 else "<tag>"
            step = NextStep(
                OPERATOR,
                f"{build} is released ({release[:12]}): publish it to the release remote (its dry "
                "run first), or plan the next build (a publish made from another clone shows here "
                "after `git fetch`)",
                f"deltactl promote publish --tag {tag} --remote <release remote> --repo {repo} --dry-run",
                "released",
            )
            published = published_ref(repo, release, run)
            if published is not None:
                ref, sha = published
                stages.append(Stage("published", "done", f"{ref} ({sha[:12]})"))
                step = NextStep(
                    OPERATOR,
                    f"{build} is published ({ref}): the cycle is complete, plan the next build",
                    None,
                    "published",
                )
    return Cycle(build, tuple(stages), step, started)


# --------------------------------------------------------------------------------------------
# Display and the command
# --------------------------------------------------------------------------------------------


def render(cycle: Cycle) -> list[str]:
    lines = [f"=== deltactl next — {cycle.build}"]
    lines += [f"  [{s.status}] {s.name}  {s.evidence}" for s in cycle.stages]
    lines.append(f"Next — {cycle.next.owner}: {cycle.next.action}")
    if cycle.next.command:
        lines.append(f"  {cycle.next.command}")
    return lines


def cmd_next(framework_root: Path, build: str, out=None, run=subprocess.run) -> int:
    """Print the build's cycle; a name with no `data/<build>/` directory is refused, no cycle."""
    framework_root = Path(framework_root)
    if not (framework_root / "data" / build).is_dir():
        names = build_names(framework_root)
        raise FileNotFoundError(
            f"no build data/{build} under {framework_root}. "
            f"Builds here: {', '.join(names) or 'none'}. "
            f"To scaffold it: deltactl init {build}"
        )
    stream = out if out is not None else sys.stdout
    for line in render(build_cycle(framework_root, build, run)):
        print(line, file=stream, flush=True)
    return 0


def next_report(framework_root: Path, build: str) -> list[str]:
    """Core's `workflows.NEXT_REPORT`: the rendered cycle of `build`."""
    return render(build_cycle(framework_root, build))
