"""The build cycle: where a build stands, and who does what next.

Every stage is derived from the artifacts on disk and in git. Nothing here writes or bills.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TextIO

from delta_console import anchors
from delta_console.build_records import (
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

HAND_RUN_MARK = "(the Operator, by hand)"
SCOPE_FILE = ".ai/SCOPE.json"
_GIT_TIMEOUT_SECONDS = 10
_CLIPBOARD_TIMEOUT_SECONDS = 5

_MILESTONE_RE = re.compile(r"^MILESTONE_(\d+)\.md$")
_THREAD_LOG_RE = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\.jsonl$", re.IGNORECASE)
_SD_STEM_RE = re.compile(r"^SD_(\d+[a-z]?)_")
_CELL_BREAK_RE = re.compile(r"(?<!\\)\|")
_PLAN_REVIEW = "AR_MODE1_PREREVIEW"
_BUILD_REVIEW = "AR_MODE2_BUILDREVIEW"
_NOT_CODE = (".", ":(exclude).ai")


@dataclass(frozen=True)
class Stage:
    name: str
    status: str  # "done", "todo", or "skipped"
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


# --- Git -----------------------------------------------------------------------------------------


def _git(repo: Path, args: list[str], run) -> subprocess.CompletedProcess:
    return run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_GIT_TIMEOUT_SECONDS,
    )


def _git_lines(repo: Path, args: list[str], run) -> list[str]:
    """The non-empty lines of one git call; none for no repository or a failed call."""
    if not (repo / ".git").exists():
        return []
    result = _git(repo, args, run)
    if result.returncode != 0:
        return []
    return [line for line in result.stdout.split("\n") if line]


def _trailer(key: str) -> str:
    return f"%(trailers:key={key},valueonly,separator=%x2C)"


def _values(cell: str) -> list[str]:
    return [value.strip() for value in cell.split(",") if value.strip()]


def _commit_with_trailer(repo: Path, key: str, value: str, run, *revs: str) -> str | None:
    """The newest commit of `revs` whose `key` trailer includes `value` exactly."""
    for line in _git_lines(repo, ["log", *revs, f"--format=%H%x09{_trailer(key)}"], run):
        sha, _, cell = line.partition("\t")
        if value in _values(cell):
            return sha
    return None


def promoted_by(repo: Path, build: str, run=subprocess.run) -> str | None:
    return _commit_with_trailer(repo, PROMOTED_BUILD_TRAILER, build, run)


def promotes_in_place(framework_root: Path, run=subprocess.run) -> bool:
    """Whether a promotion was ever committed on the root's first-parent `main`."""
    args = [
        "log",
        "--first-parent",
        f"--format=%(trailers:key={PROMOTED_BUILD_TRAILER},valueonly)",
        "main",
        "--",
    ]
    try:
        lines = _git_lines(framework_root, args, run)
    except (OSError, subprocess.SubprocessError):
        return False
    return any(line.strip() for line in lines)


def released_by(repo: Path, promotion: str, run=subprocess.run) -> str | None:
    return _commit_with_trailer(repo, PROMOTION_COMMIT_TRAILER, promotion, run, "--all")


def published_ref(repo: Path, release: str, run=subprocess.run) -> tuple[str, str] | None:
    """A remote's published branch at `release` or after it, from the local refs alone."""
    try:
        branch = load_satellite_manifest(repo).published_branch
    except (OSError, ValueError):
        return None
    wanted = {f"refs/remotes/{remote}/{branch}" for remote in _git_lines(repo, ["remote"], run)}
    listing = [
        "for-each-ref",
        "--contains",
        release,
        "--format=%(refname)%09%(objectname)",
        "refs/remotes",
    ]
    for line in _git_lines(repo, listing, run):
        ref, _, sha = line.partition("\t")
        if ref in wanted:
            return ref, sha
    return None


def plan_edit_times(project_dir: Path, stems: list[str], run=subprocess.run) -> list[int]:
    """The committer times of the hand-edits: `plan: ` commits the planner did not make."""
    planned = {f"plan: {stem}" for stem in stems}
    times = []
    for line in _git_lines(project_dir, ["log", "--format=%ct%x09%s"], run):
        when, _, subject = line.partition("\t")
        if subject.startswith("plan: ") and subject not in planned:
            times.append(int(when))
    return times


def close_packet_committed(framework_root: Path, build: str, run=subprocess.run) -> bool:
    # One value a line, compared whole: a comma inside one is part of it.
    form = f"--format=%(trailers:key={CLOSE_PACKET_TRAILER},valueonly,separator=%x0A)"
    return build in _git_lines(framework_root, ["log", form], run)


def superseded_by(framework_root: Path, build: str, run=subprocess.run) -> str | None:
    form = f"--format={_trailer(CLOSE_PACKET_TRAILER)}%x09{_trailer(SUPERSEDED_BY_TRAILER)}"
    for line in _git_lines(framework_root, ["log", form], run):
        closed, _, successors = line.partition("\t")
        if build in _values(closed) and _values(successors):
            return _values(successors)[0]
    return None


def uncommitted_records(repo: Path, paths: list[Path], run=subprocess.run) -> list[Path]:
    """Those of `paths` that exist and are untracked, ignored, staged or edited."""
    if not (repo / ".git").exists():
        return []
    existing = [path for path in paths if path.exists()]
    if not existing:
        return []
    names = [path.relative_to(repo).as_posix() for path in existing]
    args = [
        "--no-optional-locks",  # a plain `status` rewrites the index
        "--literal-pathspecs",
        "status",
        "--porcelain",
        "-z",
        "--no-renames",
        "--untracked-files=all",
        "--ignored",
        "--",
        *names,
    ]
    try:
        result = _git(repo, args, run)
    except (OSError, subprocess.SubprocessError):
        return existing
    if result.returncode != 0:
        return existing
    dirty = [entry[3:] for entry in result.stdout.split("\0") if entry]
    return [
        path
        for path, name in zip(existing, names)
        if any(name == entry or (entry.endswith("/") and name.startswith(entry)) for entry in dirty)
    ]


# --- The records ---------------------------------------------------------------------------------


def gate_report_id(stem: str) -> str:
    match = _SD_STEM_RE.match(stem)
    return f"SD{match.group(1)}" if match else stem


def _table_rows(report: str) -> list[list[str]]:
    rows = []
    for line in report.split("\n"):
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = _CELL_BREAK_RE.split(line[1:])
        if len(cells) > 1 and not cells[-1].strip():
            cells.pop()
        rows.append([cell.strip().replace("\\|", "|") for cell in cells])
    return rows


def _pending_rows(report: str) -> list[list[str]]:
    return [
        cells
        for cells in _table_rows(report)
        if cells[-1] == "OPERATOR"
        or (cells[-1] == "DECLINED" and len(cells) > 1 and cells[-2] in ("", "-", "—"))
    ]


def _by_hand(cells: list[str]) -> bool:
    return any(HAND_RUN_MARK in cell for cell in cells)


def pending_operator_steps(report: str) -> list[str]:
    return [cells[0] for cells in _pending_rows(report)]


def hand_run_commands(report: str) -> list[str]:
    """The command of each pending row the Operator runs by hand."""
    commands = []
    for cells in filter(_by_hand, _pending_rows(report)):
        cell = next(cell for cell in cells if HAND_RUN_MARK in cell)
        segment = next(part for part in cell.split(";") if HAND_RUN_MARK in part)
        commands.append(" ".join(segment.replace("`", "").replace(HAND_RUN_MARK, "").split()))
    return commands


def review_reports(reports_dir: Path, prefix: str, build: str) -> list[Path]:
    if not reports_dir.is_dir():
        return []
    name = re.compile(rf"^{re.escape(prefix)}_{re.escape(build)}(?:_\w+)?\.md$")
    return sorted(
        (path for path in reports_dir.iterdir() if name.match(path.name) and path.is_file()),
        key=lambda path: path.name,
    )


def preconditions_path(framework_root: Path, build: str) -> Path:
    return framework_root / ".ai" / "reports" / f"PRECONDITIONS_{build}.md"


def _golden_stems(framework_root: Path) -> list[str]:
    directives = framework_root / ".ai" / "_directives"
    return sorted(path.name.removesuffix(".golden.md") for path in directives.glob("*.golden.md"))


def _brief_path(satellite: Path, build: str) -> Path:
    return satellite / ".ai" / "reports" / f"REVIEW_BRIEF_{build}.md"


def _satellite_golden_stems(satellite: Path, stems: list[str]) -> list[str]:
    directives = satellite / ".ai" / "_directives"
    return [stem for stem in stems if (directives / f"{stem}.golden.md").is_file()]


def missing_review_givens(framework_root: Path, build: str) -> list[str]:
    missing = []
    preconditions = preconditions_path(framework_root, build)
    if not preconditions.is_file():
        missing.append(f"{preconditions} (the Framework Architect's precondition record)")
    for stem in _golden_stems(framework_root):
        if not anchors.record_path(framework_root, build, stem).is_file():
            missing.append(
                f"anchors for {stem} (deltactl eval anchors --directive {stem} --build {build})"
            )
    return missing


def missing_satellite_givens(build: str, satellite: Path, stems: list[str]) -> list[str]:
    missing = []
    brief = _brief_path(satellite, build)
    if not brief.is_file():
        missing.append(f"{brief} (the Project Architect's review brief)")
    for stem in _satellite_golden_stems(satellite, stems):
        if not anchors.record_path(satellite, build, stem).is_file():
            missing.append(
                f"anchors for {stem} (deltactl eval anchors --directive {stem} --build {build} "
                f"--directives-dir {satellite}/.ai/_directives)"
            )
    return missing


def uncommitted_givens(
    framework_root: Path,
    build: str,
    satellite: Path | None,
    stems: list[str],
    run=subprocess.run,
) -> list[Path]:
    if satellite is None:
        repo, first = framework_root, preconditions_path(framework_root, build)
        golden = _golden_stems(framework_root)
    else:
        repo, first = satellite, _brief_path(satellite, build)
        golden = _satellite_golden_stems(satellite, stems)
    records = [anchors.record_path(repo, build, stem) for stem in golden]
    return uncommitted_records(repo, [first, *records], run)


def rerun_stems(project_dir: Path) -> list[str]:
    """The gates a scoped build runs again; `ValueError` for an ill-formed `.ai/SCOPE.json`."""

    def ill_formed(why: str) -> ValueError:
        return ValueError(f"{SCOPE_FILE} ill-formed: {why}")

    try:
        text = (project_dir / SCOPE_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError):
        raise ill_formed("unreadable") from None
    try:
        record = json.loads(text)
    except ValueError:
        raise ill_formed("not JSON") from None
    if not isinstance(record, dict):
        raise ill_formed("not an object")
    stems = record.get("gates_rerun")
    if not isinstance(stems, list):
        raise ill_formed("no gates_rerun list")
    if not all(isinstance(stem, str) and stem for stem in stems):
        raise ill_formed("a gates_rerun entry is not a stem")
    return stems


def build_names(framework_root: Path) -> list[str]:
    data = framework_root / "data"
    if not data.is_dir():
        return []
    return sorted(path.name for path in data.iterdir() if (path / ".git").is_dir())


# --- The stages ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Build:
    """What every stage reads about one build."""

    root: Path
    name: str
    satellite: Path | None
    run: object

    @property
    def project(self) -> Path:
        return self.root / "data" / self.name

    @property
    def records(self) -> Path:
        """The repository of the build's reviews, records and trailers."""
        return self.root if self.satellite is None else self.satellite

    @property
    def reports(self) -> Path:
        return self.records / ".ai" / "reports"

    @property
    def architect(self) -> str:
        return ARCHITECT if self.satellite is None else PROJECT_ARCHITECT

    def architect_step(self, stage: str, action: str) -> NextStep:
        return NextStep(
            self.architect, action, f"deltactl session architect --build {self.name}", stage
        )

    def reviewer_step(self, stage: str, what: str, flag: str, report: str) -> NextStep:
        action = what
        if self.satellite is not None:
            action += (
                f", with the brief {_brief_path(self.satellite, self.name)}, "
                f"writing {self.reports / f'{report}_{self.name}.md'}"
            )
        return NextStep(REVIEWER, action, f"deltactl session reviewer {flag} {self.name}", stage)

    def gate_span_step(self, action: str | None = None) -> NextStep:
        if self.satellite is None:
            return NextStep(
                INTEGRATION,
                action or "the §7.2 gate span (preflight, every directive's gate, cleanup)",
                f"deltactl session integration --build {self.name}",
                "gates",
            )
        return self.architect_step(
            "gates",
            action
            or "the §7.2 gate span on the host (preflight, each directive's gate scripts through "
            "`deltactl gate run`, cleanup), one report per directive at "
            f"{self.satellite}/.ai/reports/GATE_<directive>_{self.name}.md",
        )


_Evaluated = tuple[Stage, NextStep | None]


def _stage(name: str, done: bool, evidence: str, step: NextStep | None) -> _Evaluated:
    return Stage(name, "done" if done else "todo", evidence), None if done else step


def _milestone_numbers(project: Path) -> list[int]:
    milestones = project / ".ai" / "milestones"
    if not milestones.is_dir():
        return []
    matches = (_MILESTONE_RE.match(path.name) for path in milestones.iterdir())
    return sorted(int(match.group(1)) for match in matches if match)


def _started(project: Path) -> bool:
    if (project / ".ai" / "foreman_state.json").exists():
        return True
    logs = project / ".claude"
    return logs.is_dir() and any(_THREAD_LOG_RE.match(path.name) for path in logs.iterdir())


def _scaffold(build: _Build) -> _Evaluated:
    done = (build.project / ".git").exists()
    step = NextStep(OPERATOR, "scaffold the build", f"deltactl init {build.name}", "scaffold")
    evidence = f"data/{build.name}/.git" if done else f"no data/{build.name}/.git"
    return _stage("scaffold", done, evidence, step)


def _plan(build: _Build, numbers: list[int]) -> _Evaluated:
    step = NextStep(
        OPERATOR,
        "plan the build",
        f"deltactl plan --directive <directive> ... --build {build.name}",
        "plan",
    )
    evidence = f"{len(numbers)} milestone(s)" if numbers else "no milestones"
    return _stage("plan", bool(numbers), evidence, step)


def _plan_review(build: _Build, stems: list[str], started: bool) -> _Evaluated:
    name = "plan review"
    reviews = review_reports(build.reports, _PLAN_REVIEW, build.name)
    if reviews:
        stage = Stage(name, "done", ", ".join(path.name for path in reviews))
        if started:
            return stage, None
        newest = max(path.stat().st_mtime for path in reviews)
        if any(when > newest for when in plan_edit_times(build.project, stems, build.run)):
            return stage, None
        listed = ", ".join(str(p) if build.satellite else p.name for p in reviews)
        return stage, build.architect_step(
            name,
            f"disposition the Mode-1 review's findings ({listed}); the run is then the Operator's "
            f"(`deltactl run --build {build.name}`)",
        )
    if started:
        return Stage(name, "skipped", "not run before the build started"), None

    record = build.reports / f"PLAN_WARNINGS_{build.name}.md"
    brief = None if build.satellite is None else _brief_path(build.satellite, build.name)
    edited = bool(plan_edit_times(build.project, stems, build.run))
    evidence = f"no {_PLAN_REVIEW} report"
    if record.is_file():
        evidence += f"; warnings record {record.name}"

    if (edited or record.is_file()) and (brief is None or brief.is_file()):
        wanted = [path for path in (brief, record) if path is not None]
        pending = uncommitted_records(build.records, wanted, build.run)
        if pending:
            evidence += f"; not committed: {', '.join(path.name for path in pending)}"
            step = build.architect_step(
                name, f"commit {', '.join(map(str, pending))}, then the plan review"
            )
        else:
            what = "the Mode-1 plan review" + (" of the edited plan" if edited else "")
            step = build.reviewer_step(name, what, "--plan", _PLAN_REVIEW)
    else:
        also = "" if brief is None else f", with the review brief {brief} written"
        step = build.architect_step(
            name,
            "disposition the plan's detector warnings (a hand-edit commit, or each false positive "
            f"recorded in {record}){also}, then the plan review",
        )
    return Stage(name, "todo", evidence), step


def _foreman_state(project: Path) -> dict:
    try:
        state = json.loads((project / ".ai" / "foreman_state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _build_run(build: _Build, numbers: list[int], started: bool) -> _Evaluated:
    state = _foreman_state(build.project)
    last = state.get("last_processed_milestone")
    last = last if isinstance(last, int) else 0
    pause = state.get("operator_review")
    paused = isinstance(pause, dict) and {"milestone", "summary"} <= pause.keys()
    done = bool(numbers) and last >= numbers[-1] and not paused

    run_command = f"deltactl run --build {build.name}"
    if paused:
        evidence = f"paused for operator review at milestone {pause['milestone']}"
        step = build.architect_step(
            "build",
            f"disposition the operator-review pause at milestone {pause['milestone']}: "
            f"{pause['summary']} — resuming is then the Operator's (`{run_command}`)",
        )
    elif started:
        evidence = f"milestone {last} of {numbers[-1] if numbers else 0}"
        step = NextStep(OPERATOR, "resume the run", run_command, "build")
    else:
        evidence = "not started"
        step = NextStep(OPERATOR, "run the build", run_command, "build")
    return _stage("build", done, evidence, step)


@dataclass(frozen=True)
class _GateReport:
    stem: str
    path: Path
    result: str  # the report's word, "missing" or "UNREADABLE"
    accepted: bool
    text: str

    @property
    def passed(self) -> bool:
        return self.result == "PASS" or self.accepted


def _read_gate_report(build: _Build, stem: str) -> _GateReport:
    if build.satellite is None:
        name = f"GATE_{gate_report_id(stem)}_OPERATOR_PASS.md"
        path = build.project / ".ai" / "reports" / name
    else:
        path = satellite_gate_report(build.satellite, stem, build.name)
    if not path.exists():
        return _GateReport(stem, path, "missing", False, "")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return _GateReport(stem, path, "UNREADABLE", False, "")
    result = gate_result(text)
    accepted = result == "FAIL" and accepted_fail(text) is not None
    return _GateReport(stem, path, result, accepted, text)


def _fixed_since(build: _Build, report: Path) -> bool:
    """Whether a commit changing the build's code came after this report."""
    repo = build.project if build.satellite is None else build.satellite
    last: list[str] = []
    if not uncommitted_records(repo, [report], build.run):
        name = report.relative_to(repo).as_posix()
        last = _git_lines(repo, ["log", "-1", "--format=%H %ct", "--", name], build.run)

    if last and build.satellite is None:
        # By ancestry: a fix committed in the report's own second still follows it.
        sha = last[0].split()[0]
        args = ["log", "-1", "--format=%H", f"{sha}..HEAD", "--", *_NOT_CODE]
        return bool(_git_lines(build.project, args, build.run))

    reported = int(last[0].split()[1]) if last else report.stat().st_mtime
    code = _git_lines(
        build.project, ["log", "-1", "--format=%ct", "--", *_NOT_CODE], build.run
    )
    return bool(code) and int(code[0]) > reported


def _stopped_span(build: _Build, failing: list[_GateReport]) -> NextStep:
    unfixed = [report for report in failing if not _fixed_since(build, report.path)]
    if unfixed:
        return build.architect_step(
            "gates",
            f"fix the defect recorded in {', '.join(str(r.path) for r in unfixed)}, or accept the "
            "FAIL (the line `**Accepted by the Operator:** <reason>` in its report); a commit that "
            "changes the build's code then resumes the gate span",
        )
    # A factory build runs in a container; a satellite's build only if it has a compose file.
    container = build.satellite is None or (build.project / "docker-compose.yml").exists()
    rebuild = "rebuild the build's container, " if container else ""
    return build.gate_span_step(
        f"resume the §7.2 gate span after the fix: {rebuild}re-run the gate of "
        f"{', '.join(r.stem for r in failing)} as its next attempt, then the gates not yet run, "
        "then cleanup"
    )


def _recording(rows: list[tuple[_GateReport, list[list[str]]]]) -> str:
    listed = "; ".join(
        f"{report.path} (step(s) {', '.join(cells[0] for cells in found)})"
        for report, found in rows
    )
    return (
        f"record the Operator's results in {listed}: ask the Operator for each, and keep the row "
        "of one not done OPERATOR, with why in its evidence"
    )


def _pending_step(build: _Build, reports: list[_GateReport]) -> NextStep:
    """Whose move the pending Operator rows of a satellite build's gate reports are."""
    scripted, by_hand = [], []
    for report in reports:
        rows = _pending_rows(report.text)
        if found := [cells for cells in rows if not _by_hand(cells)]:
            scripted.append((report, found))
        if found := [cells for cells in rows if _by_hand(cells)]:
            by_hand.append((report, found))

    def has_run(report: _GateReport) -> bool:
        ended: datetime | None = operator_run_ended(build.project, report.stem)
        return ended is not None and ended.timestamp() > report.path.stat().st_mtime

    unrun = [(report, found) for report, found in scripted if not has_run(report)]
    if scripted and not unrun:
        return build.architect_step("gates", _recording(scripted))

    rows = unrun or by_hand
    total = sum(len(found) for _, found in rows)
    counts = ", ".join(f"{report.stem} {len(found)}" for report, found in rows)
    head = f"the gate span's {total} pending Operator step(s)"
    if unrun:
        stems = " ".join(report.stem for report, _ in unrun)
        return NextStep(
            OPERATOR,
            f"{head} ({counts}): approve them as one block and run them, then the Project "
            "Architect records each in its report; or decline each with a reason in its report",
            f"DELTA_GATE_OPERATOR=1 deltactl gate run --build {build.name} --directive {stems}",
            "gates",
        )
    return NextStep(
        OPERATOR,
        f"{head} run by hand ({counts}): run each, then the Project Architect "
        f"(`deltactl session architect --build {build.name}`) records each in its report; or "
        "decline each with a reason in its report",
        "; ".join(cmd for report, _ in by_hand for cmd in hand_run_commands(report.text)),
        "gates",
        _recording(by_hand),
    )


def _gates(build: _Build, stems: list[str]) -> _Evaluated:
    if not stems:
        return _stage("gates", False, "no directives", build.gate_span_step())
    try:
        rerun = rerun_stems(build.project)
    except ValueError as exc:
        return _stage("gates", False, str(exc), build.gate_span_step())

    added = [stem for stem in dict.fromkeys(rerun) if stem not in stems]
    reports = [_read_gate_report(build, stem) for stem in [*stems, *added]]
    passed = all(report.passed for report in reports)
    entries, pending = [], False
    for report in reports:
        result = "FAIL (accepted)" if report.accepted else report.result
        entry = f"{gate_report_id(report.stem)} {result}"
        # A factory report's rows are never read.
        if passed and build.satellite is not None:
            if count := len(_pending_rows(report.text)):
                entry += f" ({count} Operator step(s) pending)"
                pending = True
        if report.stem in added:
            entry += " (rerun: §7.2 changed)"
        entries.append(entry)

    failing = [r for r in reports if r.result == "FAIL" and not r.accepted]
    if failing:
        step = _stopped_span(build, failing)
    elif not passed:
        step = build.gate_span_step()
    else:
        step = _pending_step(build, reports) if pending else None
    return _stage("gates", step is None, " · ".join(entries), step)


def _givens(build: _Build, stems: list[str]) -> _Evaluated:
    if build.satellite is None:
        missing = missing_review_givens(build.root, build.name)
    else:
        missing = missing_satellite_givens(build.name, build.satellite, stems)
    uncommitted = uncommitted_givens(build.root, build.name, build.satellite, stems, build.run)
    evidence = f"{len(missing)} missing"
    if uncommitted:
        evidence += f", {len(uncommitted)} not committed"

    paths = ", ".join(map(str, uncommitted))
    if missing:
        action = f"write the givens the build review needs: {'; '.join(missing)}"
        if uncommitted:
            action += f"; and commit {paths}"
    else:
        action = f"commit {paths}, then the build review"
    done = not missing and not uncommitted
    return _stage("givens", done, evidence, build.architect_step("givens", action))


def _build_review(build: _Build) -> _Evaluated:
    reviews = review_reports(build.reports, _BUILD_REVIEW, build.name)
    evidence = ", ".join(path.name for path in reviews) or f"no {_BUILD_REVIEW} report"
    step = build.reviewer_step("build review", "the Mode-2 build review", "--build", _BUILD_REVIEW)
    return _stage("build review", bool(reviews), evidence, step)


def _close_packet(build: _Build) -> _Evaluated:
    done = close_packet_committed(build.records, build.name, build.run)
    trailer = f"{CLOSE_PACKET_TRAILER}: {build.name}"
    evidence = trailer if done else f"no commit with {trailer}"
    step = build.architect_step(
        "close packet", f"write the close packet and commit it in {build.records} with `{trailer}`"
    )
    return _stage("close packet", done, evidence, step)


def _closed_step(build: _Build) -> NextStep:
    name = build.name
    if build.satellite is not None:
        return NextStep(
            PROJECT_ARCHITECT,
            f"the cycle is closed: promote the build into the satellite {build.satellite} "
            "(its dry run, then without --dry-run), or plan the next build",
            f"deltactl promote satellite --build {name} --repo {build.satellite} --dry-run",
            "closed",
        )
    if promotes_in_place(build.root, build.run):
        return NextStep(
            OPERATOR,
            f"the cycle is closed: promote the build into the framework repository {build.root} "
            "(its dry run, then without --dry-run), or plan the next build",
            f"deltactl promote framework --build {name} --dry-run",
            "closed",
        )
    return NextStep(
        OPERATOR,
        "the cycle is closed: promote the build into a new framework root, or plan the next build",
        f"deltactl promote build --from data/{name} --to <new framework root>",
        "closed",
    )


def _after_close(build: _Build) -> tuple[list[Stage], NextStep]:
    """The stages a closed build has gone on through, and the step that follows the last."""
    repo, name = build.records, build.name
    promotion = promoted_by(repo, name, build.run)
    if promotion is None:
        return [], _closed_step(build)
    stages = [Stage("promoted", "done", f"{PROMOTED_BUILD_TRAILER}: {name} ({promotion[:12]})")]

    release = released_by(repo, promotion, build.run)
    if release is None:
        return stages, NextStep(
            build.architect,
            f"{name} is promoted ({promotion[:12]}): the repository's own check on the promoted "
            "tree, then release it (its dry run first), or plan the next build",
            f"deltactl promote release --tag <tag> --repo {repo} --dry-run",
            "promoted",
        )
    tags = _git_lines(repo, ["tag", "--points-at", release], build.run)
    stages.append(Stage("released", "done", f"{release[:12]} {', '.join(tags) or 'untagged'}"))

    published = published_ref(repo, release, build.run)
    if published is None:
        tag = tags[0] if len(tags) == 1 else "<tag>"
        # `<release remote>` is printed as it stands: the Operator names the remote.
        return stages, NextStep(
            OPERATOR,
            f"{name} is released ({release[:12]}): publish it to the release remote (its dry run "
            "first), or plan the next build (a publish made from another clone shows here after "
            "`git fetch`)",
            f"deltactl promote publish --tag {tag} --remote <release remote> --repo {repo} "
            "--dry-run",
            "released",
        )
    ref, sha = published
    stages.append(Stage("published", "done", f"{ref} ({sha[:12]})"))
    return stages, NextStep(
        OPERATOR,
        f"{name} is published ({ref}): the cycle is complete, plan the next build",
        None,
        "published",
    )


def build_cycle(framework_root: Path, build: str, run=subprocess.run) -> Cycle:
    project = framework_root / "data" / build
    facts = _Build(framework_root, build, satellite_root(project), run)
    numbers = _milestone_numbers(project)
    stems = planned_stems(project)
    started = _started(project)

    evaluated = [
        _scaffold(facts),
        _plan(facts, numbers),
        _plan_review(facts, stems, started),
        _build_run(facts, numbers, started),
        _gates(facts, stems),
        _givens(facts, stems),
        _build_review(facts),
        _close_packet(facts),
    ]
    stages = [stage for stage, _ in evaluated]

    successor = superseded_by(facts.records, build, run)
    if successor is not None:
        stages = [replace(s, status="skipped") if s.status == "todo" else s for s in stages]
        stages.append(Stage("superseded", "done", f"{SUPERSEDED_BY_TRAILER}: {successor}"))
        step = NextStep(
            OPERATOR,
            f"none: the cycle ended, {build} was superseded by {successor}",
            f"deltactl next --build {successor}",
            "superseded",
        )
    else:
        step = next((pending for _, pending in evaluated if pending is not None), None)
        if step is None:
            later, step = _after_close(facts)
            stages += later
    return Cycle(build, tuple(stages), step, started)


# --- Rendering and the command -------------------------------------------------------------------


def render(cycle: Cycle) -> list[str]:
    lines = [f"=== deltactl next — {cycle.build}"]
    lines += [f"  [{stage.status}] {stage.name}  {stage.evidence}" for stage in cycle.stages]
    lines.append(f"Next — {cycle.next.owner}: {cycle.next.action}")
    if cycle.next.command is not None:
        lines.append(f"  {cycle.next.command}")
    return lines


def copy_to_clipboard(
    text: str, *, run=subprocess.run, which=shutil.which, platform: str | None = None
) -> None:
    """Put `text` on the clipboard; `RuntimeError` when no tool does."""
    if (platform or sys.platform) == "darwin":
        tools = [["pbcopy"]]
    else:
        tools = [["wl-copy"], ["xclip", "-selection", "clipboard"]]
    found = [argv for argv in tools if which(argv[0])]
    if not found:
        names = " or ".join(argv[0] for argv in tools)
        raise RuntimeError(f"nothing copied: no clipboard tool on PATH ({names})")

    failures = []
    for argv in found:
        try:
            # DEVNULL, never a pipe: the tool may leave a child holding the clipboard.
            result = run(
                argv,
                input=text.encode("utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_CLIPBOARD_TIMEOUT_SECONDS,
                env={**os.environ, "LC_ALL": "en_US.UTF-8"},
            )
        except subprocess.TimeoutExpired:
            failures.append(f"{argv[0]} timed out after {_CLIPBOARD_TIMEOUT_SECONDS} s")
        except OSError as exc:
            failures.append(f"{argv[0]}: {exc}")
        else:
            if result.returncode == 0:
                return
            failures.append(f"{argv[0]} exited {result.returncode}")
    raise RuntimeError(f"nothing copied: {'; '.join(failures)}")


def cmd_next(
    framework_root: Path,
    build: str,
    out: TextIO | None = None,
    run=subprocess.run,
    *,
    copy: bool = False,
    command_only: bool = False,
    err: TextIO | None = None,
) -> int:
    out = out or sys.stdout
    if not (framework_root / "data" / build).is_dir():
        raise FileNotFoundError(
            f"no build data/{build} under {framework_root}. "
            f"Builds here: {', '.join(build_names(framework_root)) or 'none'}. "
            f"Start one with `deltactl init {build}`."
        )
    cycle = build_cycle(framework_root, build, run)
    command = cycle.next.command
    no_command = f"the next step on {build} has no command: {cycle.next.action}"
    if command_only:
        if command is None:
            raise RuntimeError(no_command)
        print(command, file=out)
        return 0

    for line in render(cycle):
        print(line, file=out)
    if copy:
        if command is None:
            raise RuntimeError(f"nothing copied: {no_command}")
        copy_to_clipboard(command)
        print(f"copied: {command}", file=err or sys.stderr)
    return 0


def next_report(framework_root: Path, build: str) -> list[str]:
    """`next`'s lines, for the end of `plan` and `run`: a slow git costs neither its exit code."""
    try:
        return render(build_cycle(framework_root, build))
    except subprocess.TimeoutExpired as exc:
        return [f"next step not read: {exc}", f"  deltactl next --build {build}"]
