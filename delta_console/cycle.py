"""The build cycle: where one build stands and whose step is next, read from artifacts alone.

Everything here is read-only. A stage is `done`, `todo` or `skipped`; the next step is the first
stage that has one. A satellite build (Core's `satellite_root`) reads its reviews, brief, warnings
record, gate reports, anchors records and trailers from the satellite, never the framework root.
"""

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from delta_console.anchors import record_path
from delta_console.build_records import (  # noqa: F401
    CLOSE_PACKET_TRAILER,
    SUPERSEDED_BY_TRAILER,
    accepted_fail,
    console_root,
    gate_result,
    planned_stems,
    satellite_gate_report,
    satellite_root,
)
from delta_console.gate import operator_run_ended
from delta_console.promote_build import PROMOTED_BUILD_TRAILER
from delta_console.satellite import PROMOTION_COMMIT_TRAILER, load_satellite_manifest

OPERATOR = "Operator"
ARCHITECT = "Framework Architect"
REVIEWER = "Adversarial Reviewer"
INTEGRATION = "Integration Engineer"
PROJECT_ARCHITECT = "Project Architect"

_GIT_TIMEOUT_SECONDS = 10
SCOPE_FILE = ".ai/SCOPE.json"
HAND_RUN_MARK = "(the Operator, by hand)"

_RERUN_MARK = " (rerun: §7.2 changed)"
_MILESTONE_RE = re.compile(r"^MILESTONE_(\d+)\.md$")
_THREAD_LOG_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.jsonl$", re.IGNORECASE
)
_SD_RE = re.compile(r"^SD_(\d+[a-z]?)_")
_CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")

_NEXT_TAG = "<tag>"


# ---------------------------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Stage:
    name: str
    status: str
    evidence: str


@dataclass(frozen=True)
class NextStep:
    owner: str
    action: str
    command: str | None
    stage: str = ""
    handback: str | None = None


@dataclass(frozen=True)
class Cycle:
    build: str
    stages: tuple[Stage, ...]
    next: NextStep
    started: bool = False


# ---------------------------------------------------------------------------------------------
# Git inspection (read-only, local, bounded)
# ---------------------------------------------------------------------------------------------


def _git_lines(repo: Path, args: list[str], run=subprocess.run) -> list[str]:
    """The lines `git -C <repo> <args>` prints; none without a repository or on any failure."""
    repo = Path(repo)
    if not (repo / ".git").exists():
        return []
    try:
        done = run(
            ["git", "-C", str(repo), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode != 0:
        return []
    return done.stdout.splitlines()


def _trailer_rows(lines: list[str]) -> list[tuple[str, list[str]]]:
    """`<sha>\\t<v1>,<v2>` lines as `(sha, [v1, v2])`."""
    rows = []
    for line in lines:
        sha, _, values = line.partition("\t")
        rows.append((sha.strip(), [v.strip() for v in values.split(",") if v.strip()]))
    return rows


def promoted_by(repo: Path, build: str, run=subprocess.run) -> str | None:
    lines = _git_lines(
        repo,
        ["log", f"--format=%H%x09%(trailers:key={PROMOTED_BUILD_TRAILER},valueonly,separator=%x2C)"],
        run,
    )
    for sha, values in _trailer_rows(lines):
        if build in values:
            return sha
    return None


def promotes_in_place(framework_root: Path, run=subprocess.run) -> bool:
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
    lines = _git_lines(
        repo,
        [
            "log",
            "--all",
            f"--format=%H%x09%(trailers:key={PROMOTION_COMMIT_TRAILER},valueonly,separator=%x2C)",
        ],
        run,
    )
    for sha, values in _trailer_rows(lines):
        if promotion in values:
            return sha
    return None


def published_ref(repo: Path, release: str, run=subprocess.run) -> tuple[str, str] | None:
    try:
        manifest = load_satellite_manifest(repo)
    except (OSError, ValueError):
        return None
    branch = manifest.published_branch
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
        refname, _, objectname = line.partition("\t")
        if refname in wanted:
            return refname, objectname.strip()
    return None


def close_packet_committed(framework_root: Path, build: str, run=subprocess.run) -> bool:
    lines = _git_lines(
        framework_root,
        ["log", f"--format=%(trailers:key={CLOSE_PACKET_TRAILER},valueonly,separator=%x0A)"],
        run,
    )
    return any(line == build for line in lines)


def superseded_by(framework_root: Path, build: str, run=subprocess.run) -> str | None:
    lines = _git_lines(
        framework_root,
        [
            "log",
            f"--format=%(trailers:key={CLOSE_PACKET_TRAILER},valueonly,separator=%x2C)"
            f"%x09%(trailers:key={SUPERSEDED_BY_TRAILER},valueonly,separator=%x2C)",
        ],
        run,
    )
    for line in lines:
        closes, _, supersedes = line.partition("\t")
        if build not in [v.strip() for v in closes.split(",")]:
            continue
        values = [v.strip() for v in supersedes.split(",") if v.strip()]
        if values:
            return values[0]
    return None


def plan_edit_times(project_dir: Path, stems: list[str], run=subprocess.run) -> list[int]:
    """Commit times of the project's hand-edits: `plan: ` commits that are no planned stem's."""
    planned = {f"plan: {stem}" for stem in stems}
    times = []
    for line in _git_lines(project_dir, ["log", "--format=%ct%x09%s"], run):
        stamp, _, subject = line.partition("\t")
        if not subject.startswith("plan: ") or subject in planned:
            continue
        try:
            times.append(int(stamp))
        except ValueError:
            continue
    return times


# ---------------------------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------------------------


def gate_report_id(stem: str) -> str:
    match = _SD_RE.match(stem)
    return f"SD{match.group(1)}" if match else stem


def _row_cells(line: str) -> list[str] | None:
    text = line.strip()
    if not text.startswith("|"):
        return None
    cells = _CELL_SPLIT_RE.split(text)
    # The text opens with a delimiter: the first piece is empty, and a closing one adds another.
    cells = cells[1:]
    if text.endswith("|") and not text.endswith("\\|") and cells:
        cells = cells[:-1]
    return [cell.strip() for cell in cells]


def _hand_command(cells: list[str]) -> str | None:
    for cell in cells:
        if HAND_RUN_MARK not in cell:
            continue
        segment = next(part for part in cell.split(";") if HAND_RUN_MARK in part)
        command = segment.replace("`", "").replace(HAND_RUN_MARK, "")
        return " ".join(command.split())
    return None


def _pending_rows(report: str) -> list[tuple[str, str | None]]:
    """Each pending Operator row as `(first cell, hand-run command or None)`, in document order."""
    rows = []
    for line in report.splitlines():
        cells = _row_cells(line)
        if not cells:
            continue
        result = cells[-1]
        if result == "OPERATOR":
            pending = True
        elif result == "DECLINED":
            reason = cells[-2] if len(cells) >= 2 else ""
            pending = reason in ("", "-", "—")
        else:
            pending = False
        if pending:
            rows.append((cells[0], _hand_command(cells[:-1])))
    return rows


def pending_operator_steps(report: str) -> list[str]:
    return [first for first, _ in _pending_rows(report)]


def hand_run_commands(report: str) -> list[str]:
    return [command for _, command in _pending_rows(report) if command is not None]


def review_reports(reports_dir: Path, prefix: str, build: str) -> list[Path]:
    reports_dir = Path(reports_dir)
    if not reports_dir.is_dir():
        return []
    pattern = re.compile(rf"^{re.escape(prefix)}_{re.escape(build)}(?:_\w+)?\.md$")
    return sorted(p for p in reports_dir.iterdir() if p.is_file() and pattern.match(p.name))


def preconditions_path(framework_root: Path, build: str) -> Path:
    return Path(framework_root) / ".ai" / "reports" / f"PRECONDITIONS_{build}.md"


def missing_review_givens(framework_root: Path, build: str) -> list[str]:
    missing = []
    precondition = preconditions_path(framework_root, build)
    if not precondition.exists():
        missing.append(f"{precondition} (the Framework Architect's precondition record)")
    directives = Path(framework_root) / ".ai" / "_directives"
    suffix = ".golden.md"
    stems = (
        sorted(p.name[: -len(suffix)] for p in directives.glob(f"*{suffix}") if p.is_file())
        if directives.is_dir()
        else []
    )
    for stem in stems:
        if not record_path(framework_root, build, stem).exists():
            missing.append(f"anchors for {stem} (deltactl eval anchors --directive {stem} --build {build})")
    return missing


def missing_satellite_givens(build: str, satellite: Path, stems: list[str]) -> list[str]:
    missing = []
    brief = satellite / ".ai" / "reports" / f"REVIEW_BRIEF_{build}.md"
    if not brief.exists():
        missing.append(f"{satellite}/.ai/reports/REVIEW_BRIEF_{build}.md (the Project Architect's review brief)")
    for stem in stems:
        golden = satellite / ".ai" / "_directives" / f"{stem}.golden.md"
        if golden.exists() and not record_path(satellite, build, stem).exists():
            missing.append(
                f"anchors for {stem} (deltactl eval anchors --directive {stem} --build {build} "
                f"--directives-dir {satellite}/.ai/_directives)"
            )
    return missing


def rerun_stems(project_dir: Path) -> list[str]:
    path = Path(project_dir) / SCOPE_FILE
    if not path.exists():
        return []

    def ill(why: str) -> ValueError:
        return ValueError(f"{SCOPE_FILE} ill-formed: {why}")

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise ill("unreadable") from None
    try:
        data = json.loads(text)
    except ValueError:
        raise ill("not JSON") from None
    if not isinstance(data, dict):
        raise ill("not an object")
    entries = data.get("gates_rerun")
    if not isinstance(entries, list):
        raise ill("no gates_rerun list")
    if not all(isinstance(e, str) and e for e in entries):
        raise ill("a gates_rerun entry is not a stem")
    return list(entries)


def build_names(framework_root: Path) -> list[str]:
    data = Path(framework_root) / "data"
    if not data.is_dir():
        return []
    return sorted(p.name for p in data.iterdir() if p.is_dir() and (p / ".git").exists())


# ---------------------------------------------------------------------------------------------
# Stage evaluation
# ---------------------------------------------------------------------------------------------


@dataclass
class _Ctx:
    framework_root: Path
    build: str
    run: object
    project: Path
    sat: Path | None
    milestones: Path
    effective_root: Path
    effective_reports: Path

    @property
    def architect(self) -> str:
        return PROJECT_ARCHITECT if self.sat is not None else ARCHITECT

    @property
    def architect_command(self) -> str:
        return f"deltactl session architect --build {self.build}"

    def reports_label(self, path: Path) -> str:
        """A report's file name (factory) or its path (satellite)."""
        return str(path) if self.sat is not None else path.name


_Result = tuple[Stage, NextStep | None]


def _milestone_numbers(milestones: Path) -> list[int]:
    if not milestones.is_dir():
        return []
    numbers = []
    for path in milestones.iterdir():
        match = _MILESTONE_RE.match(path.name)
        if match and path.is_file():
            numbers.append(int(match.group(1)))
    return sorted(numbers)


def _scaffold(ctx: _Ctx) -> _Result:
    if (ctx.project / ".git").exists():
        return Stage("scaffold", "done", ".git present"), None
    step = NextStep(
        OPERATOR,
        "create the build",
        f"deltactl init {ctx.build}",
        stage="scaffold",
    )
    return Stage("scaffold", "todo", "no .git"), step


def _plan(ctx: _Ctx) -> _Result:
    numbers = _milestone_numbers(ctx.milestones)
    if numbers:
        stems = planned_stems(ctx.project)
        return Stage("plan", "done", f"{len(numbers)} milestone(s), {len(stems)} directive(s)"), None
    step = NextStep(
        OPERATOR,
        "plan the directives into milestones",
        f"deltactl plan --directive <directive> ... --build {ctx.build}",
        stage="plan",
    )
    return Stage("plan", "todo", f"no MILESTONE_<n>.md under {ctx.milestones}"), step


def _thread_logs(project: Path) -> bool:
    claude = project / ".claude"
    if not claude.is_dir():
        return False
    return any(p.is_file() and _THREAD_LOG_RE.match(p.name) for p in claude.iterdir())


def _read_state(project: Path) -> dict | None:
    path = project / ".ai" / "foreman_state.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _build_started(project: Path) -> bool:
    return (project / ".ai" / "foreman_state.json").exists() or _thread_logs(project)


def _plan_review(ctx: _Ctx, started: bool) -> _Result:
    reports = review_reports(ctx.effective_reports, "AR_MODE1_PREREVIEW", ctx.build)
    stems = planned_stems(ctx.project)
    sat = ctx.sat
    if reports:
        names = ", ".join(p.name for p in reports)
        stage = Stage("plan review", "done", names)
        if started:
            return stage, None
        edits = plan_edit_times(ctx.project, stems, ctx.run)
        newest = max(p.stat().st_mtime for p in reports)
        if edits and max(edits) > newest:
            return stage, None
        listed = ", ".join(ctx.reports_label(p) for p in reports)
        step = NextStep(
            ctx.architect,
            f"disposition the Mode-1 review's findings ({listed}); the run is then the "
            f"Operator's (`deltactl run --build {ctx.build}`)",
            ctx.architect_command,
            stage="plan review",
        )
        return stage, step
    if started:
        return Stage("plan review", "skipped", "not run before the build started"), None

    edited = bool(plan_edit_times(ctx.project, stems, ctx.run))
    record = ctx.effective_reports / f"PLAN_WARNINGS_{ctx.build}.md"
    brief = ctx.effective_reports / f"REVIEW_BRIEF_{ctx.build}.md"
    dispositioned = (edited or record.exists()) and (sat is None or brief.exists())
    parts = ["no Mode-1 review report"]
    if edited:
        parts.append("plan hand-edited")
    if record.exists():
        parts.append(f"warnings record {record.name}")
    evidence = "; ".join(parts)
    if dispositioned:
        what = "the edited plan" if edited else "the plan"
        if sat is not None:
            action = (
                f"the Mode-1 review of {what}, from the brief {brief}: write the report "
                f"{ctx.effective_reports / f'AR_MODE1_PREREVIEW_{ctx.build}.md'}"
            )
        else:
            action = (
                f"the Mode-1 review of {what}: write the report "
                f"AR_MODE1_PREREVIEW_{ctx.build}.md"
            )
        step = NextStep(
            REVIEWER,
            action,
            f"deltactl session reviewer --plan {ctx.build}",
            stage="plan review",
        )
        return Stage("plan review", "todo", evidence), step
    if sat is not None:
        action = (
            f"disposition the plan's warnings: write the review brief {brief} and the "
            f"warnings record {record}, then the plan review"
        )
    else:
        action = (
            f"disposition the plan's warnings: write the warnings record {record.name} "
            f"(or hand-edit the plan), then the plan review"
        )
    step = NextStep(ctx.architect, action, ctx.architect_command, stage="plan review")
    return Stage("plan review", "todo", evidence), step


def _build_stage(ctx: _Ctx) -> tuple[Stage, NextStep | None, bool]:
    started = _build_started(ctx.project)
    numbers = _milestone_numbers(ctx.milestones)
    last = max(numbers) if numbers else 0
    state = _read_state(ctx.project) if started else None
    review = state.get("operator_review") if state is not None else None
    if state is not None and review is not None:
        if isinstance(review, dict):
            milestone, summary = review.get("milestone"), review.get("summary")
        else:
            milestone, summary = "?", review
        step = NextStep(
            ctx.architect,
            f"disposition the operator-review pause at milestone {milestone}: {summary} — "
            f"resuming is then the Operator's (`deltactl run --build {ctx.build}`)",
            ctx.architect_command,
            stage="build",
        )
        return Stage("build", "todo", f"operator-review pause at milestone {milestone}"), step, started
    processed = 0
    if state is not None:
        value = state.get("last_processed_milestone")
        processed = value if isinstance(value, int) and not isinstance(value, bool) else 0
    if numbers and state is not None and processed >= last:
        return Stage("build", "done", f"milestone {processed} of {last}"), None, started
    evidence = f"milestone {processed} of {last}" if started else "not started"
    action = "continue the build (the Foreman)" if started else "run the build (the Foreman)"
    step = NextStep(OPERATOR, action, f"deltactl run --build {ctx.build}", stage="build")
    return Stage("build", "todo", evidence), step, started


@dataclass
class _Entry:
    stem: str
    label: str
    rerun: bool
    result: str  # PASS, FAIL, UNREADABLE or missing
    accepted: bool
    report: Path
    text: str


def _read_report(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _gate_entries(ctx: _Ctx, stems: list[str], reruns: list[str]) -> list[_Entry]:
    entries = []
    seen = set()
    for stem, rerun in [(s, False) for s in stems] + [(s, True) for s in reruns]:
        if stem in seen:
            continue
        seen.add(stem)
        if ctx.sat is not None:
            report = satellite_gate_report(ctx.sat, stem, ctx.build)
        else:
            report = ctx.project / ".ai" / "reports" / f"GATE_{gate_report_id(stem)}_OPERATOR_PASS.md"
        text = _read_report(report) if report.is_file() else None
        if text is None:
            result, accepted = "missing", False
            text = ""
        else:
            result = gate_result(text)
            accepted = result == "FAIL" and accepted_fail(text) is not None
        entries.append(_Entry(stem, gate_report_id(stem), rerun, result, accepted, report, text))
    return entries


def _entry_ok(entry: _Entry) -> bool:
    return entry.result == "PASS" or entry.accepted


def _entry_text(entry: _Entry, pending: int = 0) -> str:
    if entry.result == "FAIL" and entry.accepted:
        text = f"{entry.label} FAIL (accepted)"
    else:
        text = f"{entry.label} {entry.result}"
    if pending:
        text += f" ({pending} Operator step(s) pending)"
    if entry.rerun:
        text += _RERUN_MARK
    return text


def _gate_span_step(ctx: _Ctx) -> NextStep:
    if ctx.sat is not None:
        action = (
            "the §7.2 gate span on the host (preflight, each directive's gate scripts through "
            "`deltactl gate run`, cleanup), one report per directive at "
            f"{ctx.sat}/.ai/reports/GATE_<directive>_{ctx.build}.md"
        )
        return NextStep(PROJECT_ARCHITECT, action, ctx.architect_command, stage="gates")
    return NextStep(
        INTEGRATION,
        "the §7.2 gate span (preflight, every directive's gate, cleanup)",
        f"deltactl session integration --build {ctx.build}",
        stage="gates",
    )


def _ran_after_report(ctx: _Ctx, entry: _Entry) -> bool:
    ended = operator_run_ended(ctx.project, entry.stem)
    if ended is None:
        return False
    try:
        modified = datetime.fromtimestamp(entry.report.stat().st_mtime, tz=timezone.utc)
    except OSError:
        return False
    return ended > modified


def _counts(pairs: list[tuple[str, int]]) -> str:
    return ", ".join(f"{stem} {n}" for stem, n in pairs)


def _recording_text(groups: list[tuple[Path, list[str]]]) -> str:
    named = "; ".join(f"{report} (step(s) {', '.join(rows)})" for report, rows in groups)
    return (
        f"record the Operator's results in {named}: ask the Operator for each, and keep the row "
        "of one not done OPERATOR, with why in its evidence"
    )


def _pending_step(ctx: _Ctx, entries: list[_Entry]) -> tuple[list[str], NextStep | None]:
    """Each entry's evidence text, and the Operator-step state's step when rows are pending."""
    scripted: list[tuple[_Entry, list[str]]] = []
    hand: list[tuple[_Entry, list[tuple[str, str]]]] = []
    texts = []
    for entry in entries:
        rows = _pending_rows(entry.text)
        texts.append(_entry_text(entry, len(rows)))
        mine = [first for first, command in rows if command is None]
        theirs = [(first, command) for first, command in rows if command is not None]
        if mine:
            scripted.append((entry, mine))
        if theirs:
            hand.append((entry, theirs))
    if not scripted and not hand:
        return texts, None

    unrun = [(e, rows) for e, rows in scripted if not _ran_after_report(ctx, e)]
    if unrun:
        pairs = [(e.stem, len(rows)) for e, rows in unrun]
        total = sum(n for _, n in pairs)
        stems = " ".join(e.stem for e, _ in unrun)
        action = (
            f"the gate span's {total} pending Operator step(s) ({_counts(pairs)}): approve them "
            "as one block and run them, then the Project Architect records each in its report; "
            "or decline each with a reason in its report"
        )
        command = f"DELTA_GATE_OPERATOR=1 deltactl gate run --build {ctx.build} --directive {stems}"
        return texts, NextStep(OPERATOR, action, command, stage="gates")
    if scripted:
        groups = [(e.report, rows) for e, rows in scripted]
        return texts, NextStep(
            PROJECT_ARCHITECT, _recording_text(groups), ctx.architect_command, stage="gates"
        )
    pairs = [(e.stem, len(rows)) for e, rows in hand]
    total = sum(n for _, n in pairs)
    action = (
        f"the gate span's {total} pending Operator step(s) run by hand ({_counts(pairs)}): run "
        f"each, then the Project Architect (`deltactl session architect --build {ctx.build}`) "
        "records each in its report; or decline each with a reason in its report"
    )
    command = "; ".join(command for _, rows in hand for _, command in rows)
    handback = _recording_text([(e.report, [first for first, _ in rows]) for e, rows in hand])
    return texts, NextStep(OPERATOR, action, command, stage="gates", handback=handback)


def _gates(ctx: _Ctx) -> _Result:
    stems = planned_stems(ctx.project)
    if not stems:
        return Stage("gates", "todo", "no directives"), _gate_span_step(ctx)
    try:
        reruns = rerun_stems(ctx.project)
    except ValueError as exc:
        return Stage("gates", "todo", str(exc)), _gate_span_step(ctx)
    entries = _gate_entries(ctx, stems, reruns)
    if not all(_entry_ok(e) for e in entries):
        evidence = " · ".join(_entry_text(e) for e in entries)
        return Stage("gates", "todo", evidence), _gate_span_step(ctx)
    if ctx.sat is None:
        return Stage("gates", "done", " · ".join(_entry_text(e) for e in entries)), None
    texts, step = _pending_step(ctx, entries)
    evidence = " · ".join(texts)
    if step is None:
        return Stage("gates", "done", evidence), None
    return Stage("gates", "todo", evidence), step


def _givens(ctx: _Ctx) -> _Result:
    if ctx.sat is not None:
        missing = missing_satellite_givens(ctx.build, ctx.sat, planned_stems(ctx.project))
    else:
        missing = missing_review_givens(ctx.framework_root, ctx.build)
    if not missing:
        return Stage("givens", "done", "0 missing"), None
    step = NextStep(
        ctx.architect,
        "write the givens the build review needs: " + "; ".join(missing),
        ctx.architect_command,
        stage="givens",
    )
    return Stage("givens", "todo", f"{len(missing)} missing"), step


def _build_review(ctx: _Ctx) -> _Result:
    reports = review_reports(ctx.effective_reports, "AR_MODE2_BUILDREVIEW", ctx.build)
    if reports:
        return Stage("build review", "done", ", ".join(p.name for p in reports)), None
    report = f"AR_MODE2_BUILDREVIEW_{ctx.build}.md"
    if ctx.sat is not None:
        brief = ctx.effective_reports / f"REVIEW_BRIEF_{ctx.build}.md"
        action = (
            f"the Mode-2 review of the build, from the brief {brief}: write the report "
            f"{ctx.effective_reports / report}"
        )
    else:
        action = f"the Mode-2 review of the build: write the report {report}"
    step = NextStep(
        REVIEWER, action, f"deltactl session reviewer --build {ctx.build}", stage="build review"
    )
    return Stage("build review", "todo", "no Mode-2 review report"), step


def _close_packet(ctx: _Ctx) -> _Result:
    trailer = f"{CLOSE_PACKET_TRAILER}: {ctx.build}"
    if close_packet_committed(ctx.effective_root, ctx.build, ctx.run):
        return Stage("close packet", "done", f"commit carrying {trailer}"), None
    where = f" in the satellite {ctx.sat}" if ctx.sat is not None else ""
    step = NextStep(
        ctx.architect,
        f"write the close packet and commit it{where} with the trailer {trailer}",
        ctx.architect_command,
        stage="close packet",
    )
    return Stage("close packet", "todo", f"no commit carrying {trailer}"), step


# ---------------------------------------------------------------------------------------------
# The cycle
# ---------------------------------------------------------------------------------------------


def _closed_step(ctx: _Ctx) -> NextStep:
    if ctx.sat is not None:
        return NextStep(
            PROJECT_ARCHITECT,
            f"the cycle is closed: promote the build into the satellite {ctx.sat} (its dry run, "
            "then without --dry-run), or plan the next build",
            f"deltactl promote satellite --build {ctx.build} --repo {ctx.sat} --dry-run",
            stage="closed",
        )
    if promotes_in_place(ctx.framework_root, ctx.run):
        return NextStep(
            OPERATOR,
            f"the cycle is closed: promote the build into the framework repository "
            f"{ctx.framework_root} (its dry run, then without --dry-run), or plan the next build",
            f"deltactl promote framework --build {ctx.build} --dry-run",
            stage="closed",
        )
    return NextStep(
        OPERATOR,
        "the cycle is closed: promote the build into a new framework root, or plan the next build",
        f"deltactl promote build --from data/{ctx.build} --to <new framework root>",
        stage="closed",
    )


def _release_tags(repo: Path, release: str, run) -> list[str]:
    lines = _git_lines(repo, ["tag", "--points-at", release], run)
    return sorted(line.strip() for line in lines if line.strip())


def _post_cycle(ctx: _Ctx, stages: list[Stage]) -> NextStep:
    repo = ctx.effective_root
    build = ctx.build
    step = _closed_step(ctx)
    promotion = promoted_by(repo, build, ctx.run)
    if promotion is None:
        return step
    stages.append(Stage("promoted", "done", f"Promoted-Build: {build} ({promotion[:12]})"))
    step = NextStep(
        ctx.architect,
        f"{build} is promoted ({promotion[:12]}): the repository's own check on the promoted tree, "
        "then release it (its dry run first), or plan the next build",
        f"deltactl promote release --tag <tag> --repo {repo} --dry-run",
        stage="promoted",
    )
    release = released_by(repo, promotion, ctx.run)
    if release is None:
        return step
    tags = _release_tags(repo, release, ctx.run)
    stages.append(Stage("released", "done", f"{release[:12]} {', '.join(tags) if tags else 'untagged'}"))
    tag = tags[0] if len(tags) == 1 else _NEXT_TAG
    publish_note = " (a publish made from another clone shows here after `git fetch`)"
    step = NextStep(
        OPERATOR,
        f"{build} is released ({release[:12]}): publish it to the release remote (its dry run "
        f"first), or plan the next build{publish_note}",
        f"deltactl promote publish --tag {tag} --remote <release remote> --repo {repo} --dry-run",
        stage="released",
    )
    published = published_ref(repo, release, ctx.run)
    if published is None:
        return step
    ref, ref_sha = published
    stages.append(Stage("published", "done", f"{ref} ({ref_sha[:12]})"))
    return NextStep(
        OPERATOR,
        f"{build} is published ({ref}): the cycle is complete, plan the next build",
        None,
        stage="published",
    )


def build_cycle(framework_root: Path, build: str, run=subprocess.run) -> Cycle:
    framework_root = Path(framework_root)
    project = framework_root / "data" / build
    sat = satellite_root(project)
    effective_root = sat if sat is not None else framework_root
    ctx = _Ctx(
        framework_root=framework_root,
        build=build,
        run=run,
        project=project,
        sat=sat,
        milestones=project / ".ai" / "milestones",
        effective_root=effective_root,
        effective_reports=effective_root / ".ai" / "reports",
    )

    build_stage, build_step, started = _build_stage(ctx)
    results: list[_Result] = [
        _scaffold(ctx),
        _plan(ctx),
        _plan_review(ctx, started),
        (build_stage, build_step),
        _gates(ctx),
        _givens(ctx),
        _build_review(ctx),
        _close_packet(ctx),
    ]
    stages = [stage for stage, _ in results]
    step = next((s for _, s in results if s is not None), None)

    successor = superseded_by(effective_root, build, run)
    if successor is not None:
        stages = [
            Stage(s.name, "skipped", s.evidence) if s.status == "todo" else s for s in stages
        ]
        stages.append(Stage("superseded", "done", f"Superseded-By: {successor}"))
        step = NextStep(
            OPERATOR,
            f"none: the cycle ended, {build} was superseded by {successor}",
            f"deltactl next --build {successor}",
            stage="superseded",
        )
    elif step is None:
        step = _post_cycle(ctx, stages)
    return Cycle(build=build, stages=tuple(stages), next=step, started=started)


# ---------------------------------------------------------------------------------------------
# Rendering and dispatch
# ---------------------------------------------------------------------------------------------


def render(cycle: Cycle) -> list[str]:
    lines = [f"=== deltactl next — {cycle.build}"]
    for stage in cycle.stages:
        lines.append(f"  [{stage.status}] {stage.name}  {stage.evidence}")
    lines.append(f"Next — {cycle.next.owner}: {cycle.next.action}")
    if cycle.next.command:
        lines.append(f"  {cycle.next.command}")
    return lines


def cmd_next(framework_root: Path, build: str, out=None, run=subprocess.run) -> int:
    framework_root = Path(framework_root)
    if not (framework_root / "data" / build).is_dir():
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
