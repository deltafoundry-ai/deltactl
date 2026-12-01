"""Operator gate runs (DeltaConsoleCore §4.6).

`gate run` runs a build's gate scripts one at a time under a run lock, archiving the build's
subjects before each and recording one `RUNS.md` row per run; `gate status` reads those rows;
`gate preflight` names what the host lacks without changing it; `gate cleanup` removes what gate
runs left behind and commits a record of it.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, TextIO

from delta_console import build_records
from delta_console.framework import SHELL_GUARD_VAR, _framework_env, is_claude_session_var
from delta_console.layout import LayoutResult, check_layout
from delta_console.seed import check_carried

GATE_SCRIPT_RE = re.compile(r"^verify_sd(?P<num>\d+)(?P<suffix>[a-z]?)_[a-z0-9_]+\.py$")
RUNS_DIR = Path(".ai") / "reports" / "gate_runs"
RUNS_INDEX = "RUNS.md"
RUN_LOCK = "RUNNING"
ARCHIVE_DIR = ".gate-archive"
GATE_STRIPPED_VARS = ("PYENV_VERSION", "PYENV_DIR")
PREFLIGHT_ENV_KEYS = ("GOOGLE_API_KEY", "HOST_PROJECT_ROOT")
PREFLIGHT_TOOLS = ("claude", "poetry", "git", "docker")
GATE_NETWORK_HEADROOM = 8
_COMPOSE_NAME_RE = re.compile(r"""^name:\s*["']?([^"'\s#]+)""", re.MULTILINE)

CLEANUP_RECORD = "CLEANUP.md"

_FACTORY_PATTERN = "scripts/verify_sd*.py"
_SATELLITE_PATTERN = "scripts/verify_<snake_case stem>.py"
_ID_RE = re.compile(r"^(?:sd)?0*(\d+)([a-z]?)$")
_STAMP_FORMAT = "%Y%m%dT%H%M%SZ"
_STARTED_FORMAT = "%Y-%m-%d %H:%M:%S"
_INTERRUPT_WAIT = 30
_FOREIGN_SUBJECT_RE = re.compile(r"/data/[^/]+/data/[^/]+/modules$")
_INSPECT_FORMAT = (
    "{{.Name}}\t{{.State.Status}}\t"
    '{{range .Mounts}}{{if eq .Destination "/app/modules"}}{{.Source}}{{end}}{{end}}\t'
    '{{index .Config.Labels "com.docker.compose.project"}}'
)
_LIST_TIMEOUT = 30
_INSPECT_TIMEOUT = 60
_REMOVE_TIMEOUT = 60
_GIT_TIMEOUT = 30
_VENV_TIMEOUT = 60

_RUNS_TITLE = "# Gate runs"
_RUNS_COLUMNS = (
    "started (UTC)",
    "script",
    "attempt",
    "outcome",
    "duration",
    "log",
    "archive",
    "script sha256",
)
_SHA_COLUMN = "script sha256"


# --------------------------------------------------------------------------------------------
# Data structures
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class GateScript:
    path: Path
    num: int
    suffix: str
    stem: str = ""

    @property
    def sd_id(self) -> str:
        if self.stem:
            return self.stem
        return f"SD{self.num:02d}{self.suffix}"

    @property
    def report_name(self) -> str:
        return f"GATE_{self.sd_id}_OPERATOR_PASS.md"


@dataclass(frozen=True)
class PreflightCheck:
    name: str
    status: str
    detail: str
    remedy: str = ""


@dataclass(frozen=True)
class ContainerMount:
    name: str
    state: str
    modules_source: str
    project: str = ""


@dataclass(frozen=True)
class CleanupAction:
    kind: str
    target: str
    argv: tuple[str, ...] = ()
    path: Path | None = None


# --------------------------------------------------------------------------------------------
# Discovery and selection
# --------------------------------------------------------------------------------------------


def snake_case(stem: str) -> str:
    """`DeltaConsoleCore` → `delta_console_core`: camel case split, then lowered."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", stem).lower()


def satellite_of(build_dir: Path) -> Path | None:
    """The satellite checkout a build was made from, or None for a factory build."""
    return build_records.satellite_root(build_dir)


def _script_pattern(build_dir: Path) -> str:
    return _SATELLITE_PATTERN if satellite_of(build_dir) is not None else _FACTORY_PATTERN


def discover_gate_scripts(build_dir: Path) -> list[GateScript]:
    """A build's gate scripts: the planned stems' for a satellite build, else `verify_sd*`."""
    build_dir = Path(build_dir)
    scripts_dir = build_dir / "scripts"
    if satellite_of(build_dir) is not None:
        found = []
        for stem in build_records.planned_stems(build_dir):
            path = scripts_dir / f"verify_{snake_case(stem)}.py"
            if path.is_file():
                found.append(GateScript(path=path, num=0, suffix="", stem=stem))
        return found
    if not scripts_dir.is_dir():
        return []
    found = []
    for path in scripts_dir.iterdir():
        match = GATE_SCRIPT_RE.match(path.name)
        if match and path.is_file():
            found.append(GateScript(path=path, num=int(match["num"]), suffix=match["suffix"]))
    return sorted(found, key=lambda script: (script.num, script.suffix))


def select_gate_scripts(
    scripts: list[GateScript], directives: list[str] | None = None
) -> list[GateScript]:
    """The scripts `directives` name, in the order named, each once; all of them when none is."""
    if not directives:
        return list(scripts)
    satellite = any(script.stem for script in scripts)
    selected: list[GateScript] = []
    for arg in directives:
        if satellite:
            wanted = arg.lower()
            match = next(
                (s for s in scripts if wanted in (s.stem.lower(), snake_case(s.stem))), None
            )
            if match is None:
                available = ", ".join(s.stem for s in scripts) or "none"
                raise ValueError(f"no gate script for {arg!r}; available: {available}")
        else:
            normal = re.sub(r"[^a-z0-9]", "", arg.lower())
            parsed = _ID_RE.match(normal)
            match = None
            if parsed:
                key = (int(parsed.group(1)), parsed.group(2))
                match = next((s for s in scripts if (s.num, s.suffix) == key), None)
            if match is None:
                available = ", ".join(s.sd_id for s in scripts) or "none"
                raise ValueError(f"no gate script for directive {arg!r}; available: {available}")
        if match not in selected:
            selected.append(match)
    return selected


# --------------------------------------------------------------------------------------------
# Running one script
# --------------------------------------------------------------------------------------------


def stripped_calling_session(environ: Mapping[str, str] | None = None) -> list[str]:
    """The calling-session variable names `_framework_env()` drops, sorted; never a value."""
    environ = os.environ if environ is None else environ
    return sorted(
        name for name in environ if name == SHELL_GUARD_VAR or is_claude_session_var(name)
    )


def _gate_env(build_dir: Path, framework_root: Path | None, satellite: bool) -> dict:
    root_str = str(Path(build_dir).resolve())
    if satellite and framework_root is not None:
        fw_root_str = str(Path(framework_root).resolve())
    else:
        fw_root_str = root_str
    env = {k: v for k, v in _framework_env().items() if k not in GATE_STRIPPED_VARS}
    return {
        **env,
        "PYTHONUNBUFFERED": "1",
        "HOST_PROJECT_ROOT": root_str,
        "DELTA_FRAMEWORK_ROOT": fw_root_str,
    }


def run_gate_script(
    script: GateScript,
    build_dir: Path,
    log_path: Path,
    *,
    python: str | None = None,
    out: TextIO | None = None,
    framework_root: Path | None = None,
) -> int | None:
    """Run one gate script from the build root, teeing its output; its exit code, None if interrupted."""
    out = sys.stdout if out is None else out
    build_dir = Path(build_dir)
    python_bin = python or sys.executable
    env = _gate_env(build_dir, framework_root, bool(script.stem))
    names = stripped_calling_session()
    header = f"[deltactl gate] calling-session variables stripped: {', '.join(names) or 'none'}\n"
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as log:

        def emit(text: str) -> None:
            out.write(text)
            out.flush()
            log.write(text)
            log.flush()

        emit(header)
        process = subprocess.Popen(
            [python_bin, str(Path(script.path).relative_to(build_dir))],
            cwd=build_dir,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        try:
            try:
                for raw in process.stdout:
                    emit(raw.decode("utf-8", errors="replace"))
                return process.wait()
            except KeyboardInterrupt:
                try:
                    process.wait(timeout=_INTERRUPT_WAIT)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                emit(f"\n[deltactl gate] interrupted: {script.path.name} did not finish\n")
                return None
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            if process.stdout is not None:
                process.stdout.close()


# --------------------------------------------------------------------------------------------
# The run lock
# --------------------------------------------------------------------------------------------


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def acquire_run_lock(
    build_dir: Path,
    *,
    alive: Callable[[int], bool] | None = None,
    out: TextIO | None = None,
) -> Path:
    """Take `.ai/reports/gate_runs/RUNNING` for this process; RuntimeError while a live run holds it."""
    out = sys.stdout if out is None else out
    alive = _pid_alive if alive is None else alive
    lock = Path(build_dir) / RUNS_DIR / RUN_LOCK
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        text = lock.read_text(encoding="utf-8", errors="replace").strip()
        pid = int(text) if text.isdigit() else None
        if pid is not None and alive(pid):
            raise RuntimeError(f"a gate run of this build is live (pid {pid}, {lock})") from None
        held = f"pid {pid} not running" if pid is not None else "no pid"
        print(f"[deltactl gate] stale lock {lock} ({held}): taken over", file=out, flush=True)
        lock.write_text(f"{os.getpid()}\n", encoding="utf-8")
        return lock
    try:
        os.write(fd, f"{os.getpid()}\n".encode())
    finally:
        os.close(fd)
    return lock


def release_run_lock(lock: Path) -> None:
    """Remove the lock if this process holds it, and its directory if nothing else is there."""
    lock = Path(lock)
    try:
        held = lock.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return
    if held != str(os.getpid()):
        return
    lock.unlink()
    try:
        lock.parent.rmdir()
    except OSError:
        pass


# --------------------------------------------------------------------------------------------
# Subject archiving
# --------------------------------------------------------------------------------------------


def docker_container_names(
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> list[str]:
    """The running containers' names; none without `docker` on PATH."""
    if shutil.which("docker") is None:
        return []
    try:
        result = run(
            ["docker", "ps", "--format", "{{.Names}}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_LIST_TIMEOUT,
        )
    except FileNotFoundError:
        return []
    if result.returncode != 0:
        raise RuntimeError(
            f"docker ps exited {result.returncode}: {(result.stderr or '').strip()}"
        )
    return [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]


def archive_subjects(
    build_dir: Path,
    label: str,
    running: Callable[[], list[str]] = docker_container_names,
) -> Path | None:
    """Move every directory in `<build>/data/` to `data/.gate-archive/<label>/`; None if none."""
    data = Path(build_dir) / "data"
    if not data.is_dir():
        return None
    subjects = sorted(p for p in data.iterdir() if p.is_dir() and p.name != ARCHIVE_DIR)
    if not subjects:
        return None
    live = set(running())
    for subject in subjects:
        container = f"{subject.name}-delta-1"
        if container in live:
            raise RuntimeError(
                f"subject container {container} is running: nothing archived "
                f"(stop it, or run deltactl gate cleanup)"
            )
    target = data / ARCHIVE_DIR / label
    if target.exists():
        raise RuntimeError(f"archive {target} already exists: nothing archived")
    target.mkdir(parents=True)
    for subject in subjects:
        subject.rename(target / subject.name)
    return target


# --------------------------------------------------------------------------------------------
# The run index
# --------------------------------------------------------------------------------------------


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_header(line: str) -> bool:
    cells = _cells(line)
    return line.lstrip().startswith("|") and len(cells) > 1 and cells[0] == _RUNS_COLUMNS[0]


def _is_separator(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("|") and set(stripped) <= set("|-: ")


def _index_rows(index: Path) -> list[list[str]]:
    """Each data row of `RUNS.md`, as its cells."""
    if not index.is_file():
        return []
    rows = []
    for line in index.read_text(encoding="utf-8").splitlines():
        if not line.lstrip().startswith("|") or _is_header(line) or _is_separator(line):
            continue
        rows.append(_cells(line))
    return rows


def _script_rows(index: Path, script: GateScript) -> list[list[str]]:
    name = f"`{script.path.name}`"
    return [row for row in _index_rows(index) if len(row) > 1 and row[1] == name]


def _header_lines() -> list[str]:
    return [
        "| " + " | ".join(_RUNS_COLUMNS) + " |",
        "|" + "|".join("---" for _ in _RUNS_COLUMNS) + "|",
    ]


def _append_row(index: Path, row: str) -> None:
    """Append one row, writing the header first, or adding the sha256 column to an old header."""
    index.parent.mkdir(parents=True, exist_ok=True)
    if not index.is_file():
        index.write_text(
            "\n".join([_RUNS_TITLE, "", *_header_lines(), row]) + "\n", encoding="utf-8"
        )
        return
    text = index.read_text(encoding="utf-8")
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if _is_header(line):
            if _SHA_COLUMN not in _cells(line):
                lines[i] = line.rstrip().rstrip("|").rstrip() + f" | {_SHA_COLUMN} |"
                if i + 1 < len(lines) and _is_separator(lines[i + 1]):
                    lines[i + 1] = lines[i + 1].rstrip() + "---|"
                text = "\n".join(lines)
            break
    if text and not text.endswith("\n"):
        text += "\n"
    index.write_text(text + row + "\n", encoding="utf-8")


# --------------------------------------------------------------------------------------------
# gate run
# --------------------------------------------------------------------------------------------


def _build_dir(framework_root: Path, project: str) -> Path:
    build_dir = Path(framework_root) / "data" / project
    if not build_dir.is_dir():
        raise FileNotFoundError(f"no build {project} under {Path(framework_root) / 'data'}")
    return build_dir


def _free_stamp(build_dir: Path, script: GateScript, now: datetime) -> str:
    """The run's stamp: `<stamp>`, else `<stamp>-2`, `-3`, … until neither its log nor archive exists."""
    base = now.strftime(_STAMP_FORMAT)
    stem = script.path.stem
    runs_dir = build_dir / RUNS_DIR
    archive_root = build_dir / "data" / ARCHIVE_DIR
    stamp, n = base, 1
    while (runs_dir / f"{stem}_{stamp}.log").exists() or (archive_root / f"{stamp}_{stem}").exists():
        n += 1
        stamp = f"{base}-{n}"
    return stamp


def _sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def cmd_gate_run(
    framework_root: Path,
    project: str,
    directives: list[str] | None = None,
    *,
    python: str | None = None,
    archive: bool = True,
    out: TextIO | None = None,
    running: Callable[[], list[str]] = docker_container_names,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    alive: Callable[[int], bool] | None = None,
    layout: Callable[[Path, Path], LayoutResult] = check_layout,
    carried: Callable[[Path], tuple[int, list[str]]] = check_carried,
) -> int:
    """Run a build's gate scripts in order under the run lock; 0 iff all pass, 130 if interrupted."""
    out = sys.stdout if out is None else out
    build_dir = _build_dir(framework_root, project)
    scripts = discover_gate_scripts(build_dir)
    if not scripts:
        raise FileNotFoundError(f"no gate scripts ({_script_pattern(build_dir)}) in {project}")
    selected = select_gate_scripts(scripts, directives)

    lock = acquire_run_lock(build_dir, alive=alive, out=out)
    try:
        checked = layout(build_dir, framework_root)
        if not checked.directives:
            print(
                f"[deltactl gate] layout: no directive in {checked.source} declares §8.1 owned "
                "files; nothing checked",
                file=out,
                flush=True,
            )
        elif not checked.violations:
            print(
                f"[deltactl gate] layout: {len(checked.directives)} directive(s), "
                f"{checked.owned} owned path(s) from {checked.source}: clean",
                file=out,
                flush=True,
            )
        else:
            for violation in checked.violations:
                print(f"[deltactl gate] layout: {violation}", file=out)
            print(
                f"[deltactl gate] FAILED layout check: {len(checked.violations)} violation(s); "
                "no gate script run",
                file=out,
                flush=True,
            )
            return 1

        count, changes = carried(build_dir)
        if count == 0:
            print("[deltactl gate] carried: not a seeded build; nothing checked", file=out, flush=True)
        elif not changes:
            print(
                f"[deltactl gate] carried: {count} carried path(s) unchanged since the seed",
                file=out,
                flush=True,
            )
        else:
            for change in changes:
                print(f"[deltactl gate] carried: {change}", file=out)
            print(
                f"[deltactl gate] FAILED carried check: {len(changes)} path(s) changed; "
                "no gate script run",
                file=out,
                flush=True,
            )
            return 1

        index = build_dir / RUNS_DIR / RUNS_INDEX
        results: list[tuple[GateScript, int, str, float]] = []
        interrupted = False
        for script in selected:
            now = clock()
            stamp = _free_stamp(build_dir, script, now)
            label = f"{stamp}_{script.path.stem}"
            log_path = build_dir / RUNS_DIR / f"{script.path.stem}_{stamp}.log"
            attempt = len(_script_rows(index, script)) + 1
            moved = archive_subjects(build_dir, label, running=running) if archive else None
            archive_cell = f"`{label}`" if moved is not None else "—"
            sha = _sha256(script.path)
            started = time.monotonic()
            try:
                rc = run_gate_script(
                    script,
                    build_dir,
                    log_path,
                    python=python,
                    out=out,
                    framework_root=framework_root,
                )
            except KeyboardInterrupt:
                rc = None
            seconds = time.monotonic() - started
            outcome = "interrupted" if rc is None else f"exit {rc}"
            _append_row(
                index,
                f"| {now.strftime(_STARTED_FORMAT)} | `{script.path.name}` | {attempt} | "
                f"{outcome} | {seconds:.1f}s | `{log_path.name}` | {archive_cell} | `{sha}` |",
            )
            results.append((script, attempt, outcome, seconds))
            if rc is None:
                interrupted = True
                break

        print(f"=== deltactl gate run: {project}", file=out)
        for script, attempt, outcome, seconds in results:
            print(f"{script.path.name}: attempt {attempt}, {outcome}, {seconds:.1f}s", file=out)
        for script in selected[len(results) :]:
            print(f"{script.path.name}: not run", file=out)
        out.flush()
        if interrupted:
            return 130
        return 0 if all(outcome == "exit 0" for _, _, outcome, _ in results) else 1
    finally:
        release_run_lock(lock)


# --------------------------------------------------------------------------------------------
# gate status
# --------------------------------------------------------------------------------------------


def _report_exists(build_dir: Path, project: str, script: GateScript) -> bool:
    if script.stem:
        satellite = satellite_of(build_dir)
        if satellite is None:
            return False
        return build_records.satellite_gate_report(satellite, script.stem, project).is_file()
    return (build_dir / ".ai" / "reports" / script.report_name).is_file()


def cmd_gate_status(framework_root: Path, project: str, *, out: TextIO | None = None) -> int:
    """Per gate script: the runs recorded, the last outcome and whether its report exists."""
    out = sys.stdout if out is None else out
    build_dir = _build_dir(framework_root, project)
    scripts = discover_gate_scripts(build_dir)
    if not scripts:
        print(f"no gate scripts ({_script_pattern(build_dir)}) in {project}", file=out, flush=True)
        return 0
    index = build_dir / RUNS_DIR / RUNS_INDEX
    print(f"=== deltactl gate status: {project}", file=out)
    for script in scripts:
        rows = _script_rows(index, script)
        if rows:
            last = rows[-1] + [""] * 4
            last_text = f"last {last[0]} attempt {last[2]}: {last[3]}"
        else:
            last_text = "never run"
        report = "yes" if _report_exists(build_dir, project, script) else "MISSING"
        print(
            f"{script.sd_id}  {script.path.name}  runs: {len(rows)}  {last_text}  report: {report}",
            file=out,
        )
    out.flush()
    return 0


# --------------------------------------------------------------------------------------------
# Preflight
# --------------------------------------------------------------------------------------------


def read_env_file(path: Path) -> dict[str, str]:
    """`KEY=VALUE` pairs of a `.env` file; blank and `#` lines skipped, surrounding quotes stripped."""
    values: dict[str, str] = {}
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export ") :].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key] = value
    return values


def docker_container_mounts(
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> list[ContainerMount]:
    """Every container (running or not) with its `/app/modules` mount source and compose project."""
    listed = run(
        ["docker", "ps", "-aq"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_LIST_TIMEOUT,
    )
    if listed.returncode != 0:
        raise RuntimeError(
            f"docker ps -aq exited {listed.returncode}: {(listed.stderr or '').strip()}"
        )
    ids = [line.strip() for line in (listed.stdout or "").splitlines() if line.strip()]
    if not ids:
        return []
    inspected = run(
        ["docker", "inspect", "--format", _INSPECT_FORMAT, *ids],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_INSPECT_TIMEOUT,
    )
    if inspected.returncode != 0:
        raise RuntimeError(
            f"docker inspect exited {inspected.returncode}: {(inspected.stderr or '').strip()}"
        )
    containers = []
    for line in (inspected.stdout or "").split("\n"):
        line = line.rstrip("\r")
        if not line:
            continue
        fields = line.split("\t") + ["", "", "", ""]
        name = fields[0][1:] if fields[0].startswith("/") else fields[0]
        containers.append(
            ContainerMount(name=name, state=fields[1], modules_source=fields[2], project=fields[3])
        )
    return containers


def own_subject_containers(
    build_dir: Path, containers: list[ContainerMount]
) -> list[ContainerMount]:
    """The containers mounting a subject under this build's `data/` at `/app/modules`."""
    prefix = str(Path(build_dir).resolve() / "data") + "/"
    return [c for c in containers if c.modules_source.startswith(prefix)]


def _foreign_subject_containers(
    build_dir: Path, containers: list[ContainerMount]
) -> list[ContainerMount]:
    own = {c.name for c in own_subject_containers(build_dir, containers)}
    return [
        c
        for c in containers
        if c.name not in own and _FOREIGN_SUBJECT_RE.search(c.modules_source)
    ]


def check_runtime_container(
    build_dir: Path, project: str, containers: list[ContainerMount]
) -> PreflightCheck:
    """PASS for a running `<project>-delta-1` mounting this build's `modules/` at `/app/modules`."""
    name = f"{project}-delta-1"
    remedy = "docker compose up -d --build (from the build root)"
    modules = str(Path(build_dir).resolve() / "modules")
    container = next((c for c in containers if c.name == name), None)
    if container is None:
        return PreflightCheck("runtime", "FAIL", f"{name} absent", remedy)
    if container.state != "running":
        return PreflightCheck("runtime", "FAIL", f"{name} is {container.state}", remedy)
    if container.modules_source != modules:
        return PreflightCheck(
            "runtime",
            "FAIL",
            f"{name} mounts {container.modules_source or 'nothing'} at /app/modules, not {modules}",
            remedy,
        )
    return PreflightCheck("runtime", "PASS", f"{name} running with {modules}")


def check_network_headroom(
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    needed: int = GATE_NETWORK_HEADROOM,
    tag: str | None = None,
) -> PreflightCheck:
    """Create up to `needed` bridge networks and remove every one created; PASS iff all were."""
    tag = f"delta-preflight-{os.getpid()}" if tag is None else tag
    created: list[str] = []
    unfinished: str | None = None
    create_error = ""
    remove_error: str | None = None
    try:
        for i in range(needed):
            name = f"{tag}-{i}"
            try:
                result = run(
                    ["docker", "network", "create", "--driver", "bridge", name],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=_LIST_TIMEOUT,
                )
            except subprocess.TimeoutExpired:
                unfinished = name
                create_error = f"timed out after {_LIST_TIMEOUT} s"
                break
            except OSError as exc:
                create_error = str(exc)
                break
            if result.returncode != 0:
                create_error = (result.stderr or result.stdout or "").strip() or (
                    f"exit {result.returncode}"
                )
                break
            created.append(name)
    finally:
        if created:
            try:
                removed = run(
                    ["docker", "network", "rm", *created],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=_REMOVE_TIMEOUT,
                )
                if removed.returncode != 0:
                    remove_error = (removed.stderr or removed.stdout or "").strip() or (
                        f"exit {removed.returncode}"
                    )
            except subprocess.TimeoutExpired:
                remove_error = f"timed out after {_REMOVE_TIMEOUT} s"
            except OSError as exc:
                remove_error = str(exc)

    if remove_error is not None:
        names = " ".join(created + ([unfinished] if unfinished else []))
        return PreflightCheck(
            "networks",
            "STOP",
            f"probe networks may remain: {names} ({remove_error})",
            f"docker network rm {names}",
        )
    if unfinished is not None:
        return PreflightCheck(
            "networks",
            "STOP",
            f"probe network {unfinished} may remain: its create did not finish ({create_error})",
            f"docker network rm {unfinished}",
        )
    if len(created) < needed:
        return PreflightCheck(
            "networks",
            "STOP",
            f"only {len(created)} of {needed} bridge networks could be created: {create_error}",
            "the operator runs deltactl reap, then deltactl reap --yes",
        )
    return PreflightCheck("networks", "PASS", f"{needed} bridge networks created and removed")


def check_build_venv(build_dir: Path) -> PreflightCheck:
    """PASS when the build's `.venv/bin/python` and `.venv/bin/pytest` are executable."""
    remedy = "python3 -m venv .venv && .venv/bin/pip install -e '.[dev]' (from the build root)"
    bad = []
    for name in ("python", "pytest"):
        path = Path(build_dir) / ".venv" / "bin" / name
        if not path.is_file():
            bad.append(f".venv/bin/{name} missing")
        elif not os.access(path, os.X_OK):
            bad.append(f".venv/bin/{name} not executable")
    if bad:
        return PreflightCheck("host venv", "FAIL", "; ".join(bad), remedy)
    return PreflightCheck("host venv", "PASS", ".venv/bin/python and .venv/bin/pytest executable")


def _check_env_file(build_dir: Path, project: str) -> PreflightCheck:
    path = Path(build_dir) / ".env"
    root = str(Path(build_dir).resolve())
    remedy = f"the operator writes {path} with GOOGLE_API_KEY and HOST_PROJECT_ROOT={root}"
    if not path.is_file():
        return PreflightCheck(".env", "STOP", f"{path} missing", remedy)
    values = read_env_file(path)
    unset = [key for key in PREFLIGHT_ENV_KEYS if not values.get(key)]
    if unset:
        return PreflightCheck(".env", "STOP", f"unset or empty: {', '.join(unset)}", remedy)
    if values["HOST_PROJECT_ROOT"] != root:
        return PreflightCheck(
            ".env", "STOP", f"HOST_PROJECT_ROOT names another tree, not {root}", remedy
        )
    return PreflightCheck(".env", "PASS", f"{', '.join(PREFLIGHT_ENV_KEYS)} set for this build")


def _check_shell(build_dir: Path, environ: Mapping[str, str]) -> PreflightCheck:
    root = str(Path(build_dir).resolve())
    if "HOST_PROJECT_ROOT" not in environ:
        return PreflightCheck("shell", "PASS", "HOST_PROJECT_ROOT not exported")
    value = environ["HOST_PROJECT_ROOT"]
    if value == root:
        return PreflightCheck("shell", "PASS", "HOST_PROJECT_ROOT exported as this build's root")
    shown = "empty" if value == "" else f"as {value}"
    return PreflightCheck(
        "shell",
        "FAIL",
        f"HOST_PROJECT_ROOT exported {shown}, not {root}",
        "unset HOST_PROJECT_ROOT in the shell",
    )


def _check_tools(which: Callable[[str], str | None]) -> PreflightCheck:
    missing = [tool for tool in PREFLIGHT_TOOLS if which(tool) is None]
    if missing:
        return PreflightCheck(
            "tools",
            "STOP",
            f"not on PATH: {', '.join(missing)}",
            f"the operator installs {', '.join(missing)}",
        )
    return PreflightCheck("tools", "PASS", f"{', '.join(PREFLIGHT_TOOLS)} on PATH")


def _check_poetry_venv(
    build_dir: Path, run: Callable[..., subprocess.CompletedProcess]
) -> PreflightCheck:
    remedy = "poetry install (from the build root)"
    try:
        result = run(
            ["poetry", "env", "info", "-p"],
            cwd=build_dir,
            env=_framework_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_VENV_TIMEOUT,
        )
    except FileNotFoundError:
        return PreflightCheck("host venv", "FAIL", "poetry not found", remedy)
    except subprocess.TimeoutExpired:
        return PreflightCheck(
            "host venv", "FAIL", f"poetry env info timed out after {_VENV_TIMEOUT} s", remedy
        )
    except OSError as exc:
        return PreflightCheck("host venv", "FAIL", f"poetry env info failed: {exc}", remedy)
    if result.returncode != 0:
        return PreflightCheck(
            "host venv", "FAIL", f"poetry env info -p exited {result.returncode}", remedy
        )
    venv = (result.stdout or "").strip()
    if not venv:
        return PreflightCheck("host venv", "FAIL", "poetry names no environment", remedy)
    if not Path(venv).is_dir():
        return PreflightCheck("host venv", "FAIL", f"{venv} is not a directory", remedy)
    return PreflightCheck("host venv", "PASS", venv)


def _stubs(tmp_root: Path) -> list[Path]:
    tmp_root = Path(tmp_root)
    if not tmp_root.is_dir():
        return []
    return sorted(tmp_root.glob("gate-stub*"))


def _check_stubs(tmp_root: Path, project: str) -> PreflightCheck:
    stubs = _stubs(tmp_root)
    if stubs:
        return PreflightCheck(
            "stubs",
            "FAIL",
            f"stale: {', '.join(str(p) for p in stubs)}",
            f"deltactl gate cleanup --build {project}",
        )
    return PreflightCheck("stubs", "PASS", f"no gate-stub* in {tmp_root}")


def cmd_gate_preflight(
    framework_root: Path,
    project: str,
    *,
    out: TextIO | None = None,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    tmp_root: Path = Path("/tmp"),
) -> int:
    """Name what the host lacks for a gate run, and its remedy; change nothing. 0 iff all PASS."""
    out = sys.stdout if out is None else out
    environ = os.environ if environ is None else environ
    build_dir = _build_dir(framework_root, project)
    print(f"=== deltactl gate preflight: {project}", file=out)

    checks = [_check_env_file(build_dir, project), _check_shell(build_dir, environ), _check_tools(which)]
    satellite = satellite_of(build_dir) is not None
    checks.append(check_build_venv(build_dir) if satellite else _check_poetry_venv(build_dir, run))
    if not satellite:
        containers: list[ContainerMount] | None = None
        docker_detail = ""
        if which("docker") is None:
            docker_detail = "docker not on PATH: runtime, subjects and networks not checked"
        else:
            try:
                containers = docker_container_mounts(run)
            except (RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
                docker_detail = (
                    f"docker unavailable ({exc}): runtime, subjects and networks not checked"
                )
        if containers is None:
            checks.append(
                PreflightCheck(
                    "docker", "STOP", docker_detail, "the operator installs or starts docker"
                )
            )
        else:
            checks.append(check_runtime_container(build_dir, project, containers))
            own = own_subject_containers(build_dir, containers)
            if own:
                checks.append(
                    PreflightCheck(
                        "own subjects",
                        "FAIL",
                        f"this build's subject containers: {', '.join(c.name for c in own)}",
                        f"deltactl gate cleanup --build {project}",
                    )
                )
            else:
                checks.append(PreflightCheck("own subjects", "PASS", "none"))
            foreign = _foreign_subject_containers(build_dir, containers)
            if foreign:
                checks.append(
                    PreflightCheck(
                        "foreign subjects",
                        "STOP",
                        f"another build's subject containers: {', '.join(c.name for c in foreign)}",
                        "the operator cleans them up from their own build "
                        "(deltactl gate cleanup --build <that build>)",
                    )
                )
            else:
                checks.append(PreflightCheck("foreign subjects", "PASS", "none"))
            checks.append(check_network_headroom(run))
    checks.append(_check_stubs(tmp_root, project))

    for check in checks:
        print(f"[{check.status}] {check.name} {check.detail}", file=out)
        if check.status != "PASS":
            print(f"    remedy: {check.remedy}", file=out)
    fails = sum(1 for c in checks if c.status == "FAIL")
    stops = sum(1 for c in checks if c.status == "STOP")
    verdict = "ready" if fails == stops == 0 else "not ready"
    print(f"=== preflight: {fails} FAIL, {stops} STOP — {verdict}", file=out, flush=True)
    return 0 if fails == stops == 0 else 1


# --------------------------------------------------------------------------------------------
# Cleanup
# --------------------------------------------------------------------------------------------


def _docker_lines(run: Callable[..., subprocess.CompletedProcess], *args: str) -> list[str]:
    """The non-empty lines a `docker` listing prints; RuntimeError on a non-zero exit."""
    result = run(
        ["docker", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_LIST_TIMEOUT,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"docker {' '.join(args)} exited {result.returncode}: {(result.stderr or '').strip()}"
        )
    return [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]


def subject_projects(build_dir: Path) -> list[str]:
    """The compose `name:` of every subject in `data/` and in each `data/.gate-archive/<run>/`."""
    data = Path(build_dir) / "data"
    if not data.is_dir():
        return []
    subjects = [p for p in data.iterdir() if p.is_dir() and p.name != ARCHIVE_DIR]
    archive = data / ARCHIVE_DIR
    if archive.is_dir():
        for run_dir in archive.iterdir():
            if run_dir.is_dir():
                subjects.extend(p for p in run_dir.iterdir() if p.is_dir())
    names = set()
    for subject in subjects:
        compose = subject / "docker-compose.yml"
        if not compose.is_file():
            continue
        match = _COMPOSE_NAME_RE.search(compose.read_text(encoding="utf-8", errors="replace"))
        if match:
            names.add(match.group(1))
    return sorted(names)


def staged_inputs(
    build_dir: Path, run: Callable[..., subprocess.CompletedProcess] = subprocess.run
) -> list[Path]:
    """Top-level, untracked, non-empty `data/` files byte-identical to a tracked file."""
    build_dir = Path(build_dir)
    data = build_dir / "data"
    if not data.is_dir():
        return []
    candidates = sorted(
        p
        for p in data.iterdir()
        if p.is_file() and p.name != "threads.db" and p.stat().st_size > 0
    )
    if not candidates:
        return []
    result = run(
        ["git", "-C", str(build_dir), "ls-files", "-z"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git ls-files -z exited {result.returncode} in {build_dir}: "
            f"{(result.stderr or '').strip()}"
        )
    tracked = [name for name in (result.stdout or "").split("\0") if name]
    tracked_set = set(tracked)
    by_size: dict[int, list[Path]] = {}
    for name in tracked:
        path = build_dir / name
        if path.is_file():
            by_size.setdefault(path.stat().st_size, []).append(path)
    staged = []
    for candidate in candidates:
        if candidate.relative_to(build_dir).as_posix() in tracked_set:
            continue
        same_size = by_size.get(candidate.stat().st_size, [])
        if not same_size:
            continue
        content = candidate.read_bytes()
        if any(path.read_bytes() == content for path in same_size):
            staged.append(candidate)
    return staged


def plan_cleanup(
    build_dir: Path,
    containers: list[ContainerMount],
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    tmp_root: Path = Path("/tmp"),
) -> list[CleanupAction]:
    """What a cleanup removes, in order: own subject containers, their networks and images, stubs, staged inputs."""
    build_dir = Path(build_dir)
    own = own_subject_containers(build_dir, containers)
    own_names = {c.name for c in own}
    actions = [CleanupAction("container", c.name, ("docker", "rm", "-f", c.name)) for c in own]
    projects = sorted(set(subject_projects(build_dir)) | {c.project for c in own if c.project})
    for project in projects:
        networks = _docker_lines(
            run,
            "network",
            "ls",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--format",
            "{{.Name}}",
        )
        for network in networks:
            users = _docker_lines(
                run, "ps", "-a", "--filter", f"network={network}", "--format", "{{.Names}}"
            )
            if all(user in own_names for user in users):
                actions.append(
                    CleanupAction("network", network, ("docker", "network", "rm", network))
                )
        image = f"{project}-delta"
        if _docker_lines(run, "image", "ls", "-q", image):
            users = _docker_lines(
                run, "ps", "-a", "--filter", f"ancestor={image}", "--format", "{{.Names}}"
            )
            if all(user in own_names for user in users):
                actions.append(CleanupAction("image", image, ("docker", "image", "rm", image)))
    for stub in _stubs(tmp_root):
        actions.append(CleanupAction("stub", str(stub), path=stub))
    for staged in staged_inputs(build_dir, run):
        actions.append(
            CleanupAction("staged input", staged.relative_to(build_dir).as_posix(), path=staged)
        )
    return actions


def apply_cleanup(
    actions: list[CleanupAction],
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> list[tuple[CleanupAction, str]]:
    """Apply each action in order; the failures only, one `(action, error)` pair each."""
    failures: list[tuple[CleanupAction, str]] = []
    for action in actions:
        if action.argv:
            try:
                result = run(
                    list(action.argv),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=_REMOVE_TIMEOUT,
                )
            except subprocess.TimeoutExpired:
                failures.append((action, f"timed out after {_REMOVE_TIMEOUT} s"))
                continue
            except OSError as exc:
                failures.append((action, str(exc)))
                continue
            if result.returncode != 0:
                error = (result.stderr or result.stdout or "").strip()
                failures.append((action, error or f"exit {result.returncode}"))
        elif action.path is not None:
            try:
                if action.path.is_dir() and not action.path.is_symlink():
                    shutil.rmtree(action.path)
                else:
                    action.path.unlink()
            except OSError as exc:
                failures.append((action, str(exc)))
    return failures


def _git(
    run: Callable[..., subprocess.CompletedProcess], build_dir: Path, step: str, *args: str
) -> subprocess.CompletedProcess:
    """One git call in the build; RuntimeError naming `step` on a failure, a timeout or no start."""
    try:
        result = run(
            ["git", "-C", str(build_dir), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"git {step} timed out after {_GIT_TIMEOUT} s") from None
    except OSError as exc:
        raise RuntimeError(f"git {step} failed: {exc}") from None
    if result.returncode != 0:
        error = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"git {step} exited {result.returncode}: {error}")
    return result


def write_cleanup_record(
    build_dir: Path,
    lines: list[str],
    rc: int,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    now: datetime | None = None,
) -> None:
    """Append a `## <stamp> UTC — exit <rc>` section to CLEANUP.md and commit that file alone."""
    build_dir = Path(build_dir)
    now = datetime.now(timezone.utc) if now is None else now
    record = build_dir / RUNS_DIR / CLEANUP_RECORD
    record.parent.mkdir(parents=True, exist_ok=True)
    text = record.read_text(encoding="utf-8") if record.is_file() else "# Gate cleanups\n"
    if not text.endswith("\n"):
        text += "\n"
    section = [f"## {now.strftime('%Y-%m-%d %H:%M:%S')} UTC — exit {rc}", ""]
    section += [f"- {line}" for line in lines]
    record.write_text(text + "\n" + "\n".join(section) + "\n", encoding="utf-8")
    rel = record.relative_to(build_dir).as_posix()
    _git(run, build_dir, "add", "add", "--", rel)
    _git(run, build_dir, "commit", "commit", "-q", "-m", f"gate: cleanup record (exit {rc})", "--", rel)


def _git_status(
    build_dir: Path, run: Callable[..., subprocess.CompletedProcess]
) -> tuple[bool, str]:
    """Whether the build's tree is clean, and its `git status: …` line."""
    try:
        result = run(
            ["git", "-C", str(build_dir), "status", "--short"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return False, f"git status: not clean (git status timed out after {_GIT_TIMEOUT} s)"
    except OSError as exc:
        return False, f"git status: not clean (git status failed: {exc})"
    if result.returncode != 0:
        return False, f"git status: not clean (git status failed: {(result.stderr or '').strip()})"
    if (result.stdout or "").strip():
        return False, "git status: not clean"
    return True, "git status: clean"


def cmd_gate_cleanup(
    framework_root: Path,
    project: str,
    *,
    dry_run: bool = False,
    out: TextIO | None = None,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    tmp_root: Path = Path("/tmp"),
    clock: Callable[[], datetime] | None = None,
) -> int:
    """Remove what gate runs left behind and commit a record; 0 only when all of it is gone and clean."""
    out = sys.stdout if out is None else out
    build_dir = _build_dir(framework_root, project)
    containers = docker_container_mounts(run)
    actions = plan_cleanup(build_dir, containers, run=run, tmp_root=tmp_root)

    print(f"=== deltactl gate cleanup: {project}{' (dry run)' if dry_run else ''}", file=out)
    verb = "would remove" if dry_run else "remove"
    for action in actions:
        print(f"[{verb}] {action.kind} {action.target}", file=out)
    if not actions:
        print("nothing to remove", file=out)
    if dry_run:
        out.flush()
        return 0

    failures = apply_cleanup(actions, run)
    failed = {id(action) for action, _ in failures}
    for action, error in failures:
        print(f"[FAILED] {action.kind} {action.target}: {error}", file=out)
    remaining = [c.name for c in own_subject_containers(build_dir, docker_container_mounts(run))]
    if remaining:
        print(f"[FAILED] subject containers remain: {', '.join(remaining)}", file=out)
    clean, status_line = _git_status(build_dir, run)
    print(status_line, file=out)
    removed = len(actions) - len(failures)
    rc = 0 if not failures and not remaining and clean else 1
    print(
        f"=== cleanup: {removed} removed, {len(failures)} failed{'' if rc == 0 else ' — not clean'}",
        file=out,
    )

    lines = [f"{removed} removed, {len(failures)} failed"]
    lines += [
        f"removed {action.kind} `{action.target}`" for action in actions if id(action) not in failed
    ]
    lines += [f"FAILED {action.kind} `{action.target}`: {error}" for action, error in failures]
    if remaining:
        lines.append(f"subject containers remain: {', '.join(f'`{n}`' for n in remaining)}")
    lines.append(status_line)
    record = build_dir / RUNS_DIR / CLEANUP_RECORD
    try:
        write_cleanup_record(
            build_dir, lines, rc, run=run, now=clock() if clock is not None else None
        )
    except (RuntimeError, OSError) as exc:
        print(f"[FAILED] cleanup record {record} not committed: {exc}", file=out, flush=True)
        return 1
    out.flush()
    return rc
