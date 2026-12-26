"""The operator gate harness: `deltactl gate run | status | preflight | cleanup`.

Everything here shells out (`git`, `docker`, `poetry`, the gate scripts themselves) and imports no
factory Python. A gate script is run from the build root; each run is logged, indexed in `RUNS.md`
and, for a factory build, preceded by moving the previous run's subject directories into
`data/.gate-archive/`.
"""

import hashlib
import math
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from delta_console.build_records import (
    planned_stems,
    satellite_gate_report,
    satellite_root,
)
from delta_console.framework import (
    SHELL_GUARD_VAR,
    _framework_env,
    host_direct,
    is_claude_session_var,
)
from delta_console.layout import check_layout
from delta_console.seed import check_carried

GATE_SCRIPT_RE = re.compile(r"^verify_sd(?P<num>\d+)(?P<suffix>[a-z]?)_[a-z0-9_]+\.py$")
RUNS_DIR = Path(".ai") / "reports" / "gate_runs"
RUNS_INDEX = "RUNS.md"
RUN_LOCK = "RUNNING"
ARCHIVE_DIR = ".gate-archive"
GATE_STRIPPED_VARS = ("PYENV_VERSION", "PYENV_DIR")
OPERATOR_RUN_VAR = "DELTA_GATE_OPERATOR"
_LATER_COLUMNS = ("script sha256", "mode")
PREFLIGHT_ENV_KEYS = ("GOOGLE_API_KEY", "HOST_PROJECT_ROOT")
PREFLIGHT_TOOLS = ("claude", "poetry", "git", "docker")
HOST_DIRECT_TOOLS = ("claude", "git")
GATE_NETWORK_HEADROOM = 8
_COMPOSE_NAME_RE = re.compile(r"""^name:\s*["']?([^"'\s#]+)""", re.MULTILINE)

_CLEANUP_RECORD = "CLEANUP.md"
_INSPECT_FORMAT = (
    "{{.Name}}\t{{.State.Status}}\t"
    '{{range .Mounts}}{{if eq .Destination "/app/modules"}}{{.Source}}{{end}}{{end}}\t'
    '{{index .Config.Labels "com.docker.compose.project"}}'
)
_FOREIGN_MODULES_RE = re.compile(r"/data/[^/]+/data/[^/]+/modules$")
_RUNS_HEADER = (
    "| started (UTC) | script | attempt | outcome | duration | log | archive "
    "| script sha256 | mode |"
)
_RUNS_RULE = "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"


# ---------------------------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class GateScript:
    path: Path
    num: int
    suffix: str
    stem: str = ""

    @property
    def sd_id(self) -> str:
        return self.stem if self.stem else f"SD{self.num:02d}{self.suffix}"

    @property
    def report_name(self) -> str:
        return f"GATE_{self.sd_id}_OPERATOR_PASS.md"


@dataclass(frozen=True)
class ContainerMount:
    name: str
    state: str
    modules_source: str
    project: str = ""


@dataclass(frozen=True)
class PreflightCheck:
    name: str
    status: str
    detail: str
    remedy: str = ""


@dataclass(frozen=True)
class CleanupAction:
    kind: str
    target: str
    argv: tuple[str, ...] = ()
    path: Path | None = None


# ---------------------------------------------------------------------------------------------
# Discovery, selection, satellite routing
# ---------------------------------------------------------------------------------------------


def satellite_of(build_dir: Path) -> Path | None:
    return satellite_root(build_dir)


def snake_case(stem: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", stem).lower()


def host_direct_satellite(build_dir: Path) -> bool:
    return satellite_of(build_dir) is not None and host_direct(build_dir)


def _subject_dirs(data: Path) -> list[Path]:
    if not data.is_dir():
        return []
    return sorted(p for p in data.iterdir() if p.is_dir() and p.name != ARCHIVE_DIR)


def _archived_subject_dirs(data: Path) -> list[Path]:
    archive = data / ARCHIVE_DIR
    if not archive.is_dir():
        return []
    found: list[Path] = []
    for run in sorted(p for p in archive.iterdir() if p.is_dir()):
        found.extend(sorted(p for p in run.iterdir() if p.is_dir()))
    return found


def uses_docker(build_dir: Path) -> bool:
    if not host_direct_satellite(build_dir):
        return True
    data = build_dir / "data"
    candidates = _subject_dirs(data) + _archived_subject_dirs(data)
    return any((d / "docker-compose.yml").exists() for d in candidates)


def discover_gate_scripts(build_dir: Path) -> list[GateScript]:
    scripts_dir = build_dir / "scripts"
    found: list[GateScript] = []
    if satellite_of(build_dir) is not None:
        for stem in planned_stems(build_dir):
            path = scripts_dir / f"verify_{snake_case(stem)}.py"
            if path.exists():
                found.append(GateScript(path=path, num=0, suffix="", stem=stem))
        return found
    if not scripts_dir.is_dir():
        return []
    for path in scripts_dir.iterdir():
        match = GATE_SCRIPT_RE.match(path.name)
        if match and path.is_file():
            found.append(
                GateScript(path=path, num=int(match.group("num")), suffix=match.group("suffix"))
            )
    return sorted(found, key=lambda s: (s.num, s.suffix))


def select_gate_scripts(
    scripts: list[GateScript], directives: list[str] | None
) -> list[GateScript]:
    if not directives:
        return scripts
    chosen: list[GateScript] = []
    if any(s.stem for s in scripts):
        for argument in directives:
            wanted = argument.lower()
            match = next(
                (
                    s
                    for s in scripts
                    if s.stem.lower() == wanted or snake_case(s.stem) == wanted
                ),
                None,
            )
            if match is None:
                available = ", ".join(s.stem for s in scripts)
                raise ValueError(f"unknown gate directive {argument!r}: available: {available}")
            if match not in chosen:
                chosen.append(match)
        return chosen
    for argument in directives:
        normal = re.sub(r"[^a-z0-9]", "", argument.lower())
        parsed = re.match(r"^(?:sd)?0*(\d+)([a-z]?)$", normal)
        match = None
        if parsed:
            key = (int(parsed.group(1)), parsed.group(2))
            match = next((s for s in scripts if (s.num, s.suffix) == key), None)
        if match is None:
            available = ", ".join(s.sd_id for s in scripts)
            raise ValueError(f"unknown gate directive {argument!r}: available: {available}")
        if match not in chosen:
            chosen.append(match)
    return chosen


def _no_scripts_pattern(build_dir: Path) -> str:
    if satellite_of(build_dir) is None:
        return "scripts/verify_sd*.py"
    stems = planned_stems(build_dir)
    if not stems:
        return "scripts/verify_<snake_case stem>.py"
    return ", ".join(f"scripts/verify_{snake_case(stem)}.py" for stem in stems)


# ---------------------------------------------------------------------------------------------
# Calling-session scrubbing and script execution
# ---------------------------------------------------------------------------------------------


def stripped_calling_session(environ: Mapping[str, str] | None = None) -> list[str]:
    source = os.environ if environ is None else environ
    return sorted(
        name for name in source if name == SHELL_GUARD_VAR or is_claude_session_var(name)
    )


def run_gate_script(
    script: GateScript,
    build_dir: Path,
    log_path: Path,
    *,
    python: str | None = None,
    out=None,
    framework_root: Path | None = None,
) -> int | None:
    out = sys.stdout if out is None else out
    root = str(build_dir.resolve())
    env = {k: v for k, v in _framework_env().items() if k not in GATE_STRIPPED_VARS}
    env["PYTHONUNBUFFERED"] = "1"
    env["HOST_PROJECT_ROOT"] = root
    env["DELTA_FRAMEWORK_ROOT"] = (
        str(framework_root.resolve()) if (script.stem and framework_root) else root
    )
    names = stripped_calling_session()
    header = (
        "[deltactl gate] calling-session variables stripped: "
        f"{', '.join(names) if names else 'none'}\n"
    )
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "ab") as log:

        def emit(text: str) -> None:
            out.write(text)
            if hasattr(out, "flush"):
                out.flush()
            log.write(text.encode("utf-8"))
            log.flush()

        emit(header)
        proc = subprocess.Popen(
            [python or sys.executable, str(script.path.relative_to(build_dir))],
            cwd=build_dir,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
        )
        finished = False
        try:
            try:
                for raw in iter(proc.stdout.readline, b""):
                    emit(raw.decode("utf-8", errors="replace"))
                code = proc.wait()
                finished = True
                return code
            except KeyboardInterrupt:
                try:
                    proc.wait(timeout=30)
                except (subprocess.TimeoutExpired, KeyboardInterrupt):
                    # Out of time, or a second Ctrl-C: the run is still interrupted, and recorded.
                    proc.kill()
                    proc.wait()
                finished = True
                message = f"\n[deltactl gate] interrupted: {script.path.name} did not finish\n"
                log.write(message.encode("utf-8"))
                log.flush()
                out.write(message)
                return None
        finally:
            if not finished:
                try:
                    proc.kill()
                except OSError:
                    pass
                proc.wait()
            if proc.stdout is not None:
                proc.stdout.close()


# ---------------------------------------------------------------------------------------------
# Subject archiving and the run lock
# ---------------------------------------------------------------------------------------------


def docker_container_names(run=subprocess.run) -> list[str]:
    try:
        result = run(
            ["docker", "ps", "--format", "{{.Names}}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except FileNotFoundError:
        return []
    if result.returncode != 0:
        raise RuntimeError(f"docker ps failed: {(result.stderr or '').strip()}")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def archive_subjects(
    build_dir: Path, label: str, running=docker_container_names
) -> Path | None:
    data = build_dir / "data"
    archive_dir = data / ARCHIVE_DIR / label
    subjects = _subject_dirs(data)
    if not subjects:
        return None
    if uses_docker(build_dir):
        names = set(running())
        for subject in subjects:
            container = f"{subject.name}-delta-1"
            if container in names:
                raise RuntimeError(
                    f"subject container {container} is running: nothing archived "
                    "(stop it, or run deltactl gate cleanup)"
                )
    if archive_dir.exists():
        raise RuntimeError(f"archive directory {archive_dir} already exists: not overwriting")
    archive_dir.mkdir(parents=True)
    for subject in subjects:
        shutil.move(str(subject), str(archive_dir / subject.name))
    return archive_dir


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OverflowError, ValueError, OSError):
        return False
    return True


def acquire_run_lock(build_dir: Path, *, alive=None, out=None) -> Path:
    out = sys.stdout if out is None else out
    alive = _pid_alive if alive is None else alive
    lock = build_dir / RUNS_DIR / RUN_LOCK
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            held = lock.read_text(encoding="utf-8", errors="replace").strip()
        except FileNotFoundError:
            held = ""
        pid = int(held) if held.isdigit() and int(held) > 0 else None
        if pid is not None and alive(pid):
            raise RuntimeError(f"a gate run of this build is live (pid {pid}, {lock})")
        who = f"pid {pid} not running" if pid is not None else "no pid held"
        out.write(f"[deltactl gate] stale lock {lock} ({who}): taken over\n")
        lock.write_text(f"{os.getpid()}\n", encoding="utf-8")
        return lock
    try:
        os.write(fd, f"{os.getpid()}\n".encode())
    finally:
        os.close(fd)
    return lock


def release_run_lock(lock: Path) -> None:
    try:
        if lock.exists() and lock.read_text(encoding="utf-8") == f"{os.getpid()}\n":
            lock.unlink()
    except OSError:
        pass
    directory = lock.parent
    for _ in range(3):  # gate_runs, reports, .ai: the directories a first lock creates
        try:
            if directory.is_dir() and not any(directory.iterdir()):
                directory.rmdir()
            else:
                break
        except OSError:
            break
        directory = directory.parent


# ---------------------------------------------------------------------------------------------
# The index: RUNS.md
# ---------------------------------------------------------------------------------------------


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_row(line: str) -> bool:
    stripped = line.strip()
    if not stripped.startswith("|"):
        return False
    cells = _cells(stripped)
    if cells and cells[0].lower().startswith("started"):
        return False
    return not all(set(c) <= set("-: ") for c in cells)


def _index_rows(build_dir: Path) -> list[list[str]]:
    index = build_dir / RUNS_DIR / RUNS_INDEX
    if not index.is_file():
        return []
    rows = []
    for line in index.read_text(encoding="utf-8", errors="replace").splitlines():
        if _is_row(line):
            rows.append(_cells(line))
    return rows


def _row_script(row: list[str]) -> str:
    return row[1].strip("`") if len(row) > 1 else ""


def _ensure_index(build_dir: Path) -> Path:
    index = build_dir / RUNS_DIR / RUNS_INDEX
    index.parent.mkdir(parents=True, exist_ok=True)
    if not index.exists():
        index.write_text(f"# Gate runs\n\n{_RUNS_HEADER}\n{_RUNS_RULE}\n", encoding="utf-8")
        return index
    lines = index.read_text(encoding="utf-8").splitlines(keepends=True)
    for i, line in enumerate(lines):
        cells = _cells(line)
        if line.strip().startswith("|") and cells and cells[0].lower().startswith("started"):
            missing = [c for c in _LATER_COLUMNS if c not in cells]
            if missing:
                lines[i] = line.rstrip("\r\n") + "".join(f" {c} |" for c in missing) + "\n"
                if i + 1 < len(lines) and lines[i + 1].strip().startswith("|"):
                    lines[i + 1] = lines[i + 1].rstrip("\r\n") + " --- |" * len(missing) + "\n"
                index.write_text("".join(lines), encoding="utf-8")
            break
    return index


def _append_row(index: Path, row: str) -> None:
    text = index.read_text(encoding="utf-8")
    prefix = "" if text.endswith("\n") or not text else "\n"
    with open(index, "a", encoding="utf-8") as handle:
        handle.write(f"{prefix}{row}\n")


def _parse_start(text: str) -> datetime | None:
    value = text.strip()
    if value.endswith(" UTC"):
        value = value[:-4].strip()
    for fmt in ("%Y%m%dT%H%M%SZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(
        timezone.utc
    )


def _parse_seconds(text: str) -> float | None:
    value = text.strip()
    if value.endswith("s"):
        value = value[:-1].strip()
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) else None


def operator_run_ended(build_dir: Path, stem: str) -> datetime | None:
    wanted = f"verify_{snake_case(stem)}.py"
    newest: tuple[datetime, float] | None = None
    for row in _index_rows(build_dir):
        if _row_script(row) != wanted or len(row) < 9 or row[8] != "operator":
            continue
        start = _parse_start(row[0])
        seconds = _parse_seconds(row[4]) if len(row) > 4 else None
        if start is None or seconds is None:
            continue
        try:
            start + timedelta(seconds=seconds)
        except OverflowError:
            continue
        if newest is None or start > newest[0]:
            newest = (start, seconds)
    if newest is None:
        return None
    return newest[0] + timedelta(seconds=newest[1])


# ---------------------------------------------------------------------------------------------
# gate run
# ---------------------------------------------------------------------------------------------


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _unique_label(build_dir: Path, stem: str, stamp: str) -> str:
    runs = build_dir / RUNS_DIR
    archive = build_dir / "data" / ARCHIVE_DIR
    label, n = stamp, 1
    while (runs / f"{stem}_{label}.log").exists() or (archive / f"{label}_{stem}").exists():
        n += 1
        label = f"{stamp}-{n}"
    return label


def cmd_gate_run(
    framework_root: Path,
    project: str,
    directives: list[str] | None = None,
    *,
    python: str | None = None,
    archive: bool = True,
    out=None,
    running=docker_container_names,
    clock=None,
    alive=None,
    layout=check_layout,
    carried=check_carried,
) -> int:
    out = sys.stdout if out is None else out
    build_dir = framework_root / "data" / project
    if not build_dir.exists():
        raise FileNotFoundError(f"build directory not found: {build_dir}")
    out.write(f"=== deltactl gate run: {project}\n")
    scripts = discover_gate_scripts(build_dir)
    if not scripts:
        raise FileNotFoundError(f"no gate scripts ({_no_scripts_pattern(build_dir)}) in {build_dir}")
    selected = select_gate_scripts(scripts, directives)
    clock = clock if clock is not None else (lambda: datetime.now(timezone.utc))
    lock = acquire_run_lock(build_dir, alive=alive, out=out)
    results: list[tuple[GateScript, int, str, float]] = []
    interrupted = False
    try:
        checked = layout(build_dir, framework_root)
        if not checked.directives:
            out.write(
                f"[deltactl gate] layout: no directive in {checked.source} declares §8.1 "
                "owned files; nothing checked\n"
            )
        elif not checked.violations:
            out.write(
                f"[deltactl gate] layout: {len(checked.directives)} directive(s), "
                f"{checked.owned} owned path(s) from {checked.source}: clean\n"
            )
        else:
            for violation in checked.violations:
                out.write(f"[deltactl gate] layout: {violation}\n")
            out.write(
                f"[deltactl gate] FAILED layout check: {len(checked.violations)} "
                "violation(s); no gate script run\n"
            )
            return 1
        count, changes = carried(build_dir)
        if count == 0:
            out.write("[deltactl gate] carried: not a seeded build; nothing checked\n")
        elif not changes:
            out.write(
                f"[deltactl gate] carried: {count} carried path(s) unchanged since the seed\n"
            )
        else:
            for item in changes:
                out.write(f"[deltactl gate] carried: {item}\n")
            out.write(
                f"[deltactl gate] FAILED carried check: {len(changes)} path(s) changed; "
                "no gate script run\n"
            )
            return 1
        for position, script in enumerate(selected):
            started = _utc(clock())
            stamp = started.strftime("%Y%m%dT%H%M%SZ")
            script_stem = script.path.stem
            label = _unique_label(build_dir, script_stem, stamp)
            archived = None
            if archive:
                archived = archive_subjects(build_dir, f"{label}_{script_stem}", running=running)
            sha = hashlib.sha256(script.path.read_bytes()).hexdigest()
            attempt = (
                sum(1 for row in _index_rows(build_dir) if _row_script(row) == script.path.name)
                + 1
            )
            log_path = build_dir / RUNS_DIR / f"{script_stem}_{label}.log"
            began = time.monotonic()
            try:
                code = run_gate_script(
                    script,
                    build_dir,
                    log_path,
                    python=python,
                    out=out,
                    framework_root=framework_root,
                )
            except KeyboardInterrupt:
                code = None
            seconds = time.monotonic() - began
            outcome = "interrupted" if code is None else f"exit {code}"
            mode = "operator" if os.environ.get(OPERATOR_RUN_VAR) == "1" else "—"
            index = _ensure_index(build_dir)
            archive_cell = f"`{archived.relative_to(build_dir)}`" if archived else "—"
            _append_row(
                index,
                f"| {started.strftime('%Y-%m-%dT%H:%M:%SZ')} | `{script.path.name}` | {attempt} "
                f"| {outcome} | {seconds:.1f}s | `{log_path.relative_to(build_dir)}` "
                f"| {archive_cell} | `{sha}` | {mode} |",
            )
            results.append((script, attempt, outcome, seconds))
            if code is None:
                interrupted = True
                remaining = selected[position + 1 :]
                break
        else:
            remaining = []
    finally:
        release_run_lock(lock)
    out.write("--- gate run summary\n")
    for script, attempt, outcome, seconds in results:
        out.write(f"{script.path.name}: attempt {attempt}, {outcome}, {seconds:.1f}s\n")
    for script in remaining:
        out.write(f"{script.path.name}: not run\n")
    if interrupted:
        return 130
    return 0 if all(outcome == "exit 0" for _, _, outcome, _ in results) else 1


# ---------------------------------------------------------------------------------------------
# gate status
# ---------------------------------------------------------------------------------------------


def cmd_gate_status(framework_root: Path, project: str, *, out=None) -> int:
    out = sys.stdout if out is None else out
    build_dir = framework_root / "data" / project
    if not build_dir.exists():
        raise FileNotFoundError(f"build directory not found: {build_dir}")
    out.write(f"=== deltactl gate status: {project}\n")
    scripts = discover_gate_scripts(build_dir)
    if not scripts:
        out.write(f"no gate scripts ({_no_scripts_pattern(build_dir)}) in {build_dir}\n")
        return 0
    satellite = satellite_of(build_dir)
    rows = _index_rows(build_dir)
    for script in scripts:
        mine = [row for row in rows if _row_script(row) == script.path.name]
        last = "never run"
        if mine and len(mine[-1]) > 3:
            started, _, attempt, outcome = mine[-1][:4]
            last = f"{started} attempt {attempt} {outcome}"
        if script.stem and satellite is not None:
            report = satellite_gate_report(satellite, script.stem, project)
        else:
            report = build_dir / ".ai" / "reports" / script.report_name
        out.write(
            f"{script.sd_id} {script.path.name}: runs: {len(mine)}, last: {last}, "
            f"report: {'yes' if report.exists() else 'MISSING'}\n"
        )
    return 0


# ---------------------------------------------------------------------------------------------
# gate preflight
# ---------------------------------------------------------------------------------------------


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        if text.startswith("export "):
            text = text[len("export ") :].lstrip()
        key, _, value = text.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def docker_container_mounts(run=subprocess.run) -> list[ContainerMount]:
    listing = run(
        ["docker", "ps", "-aq"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if listing.returncode != 0:
        raise RuntimeError(f"docker ps -aq failed: {(listing.stderr or '').strip()}")
    ids = [line.strip() for line in listing.stdout.splitlines() if line.strip()]
    if not ids:
        return []
    inspected = run(
        ["docker", "inspect", "--format", _INSPECT_FORMAT, *ids],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if inspected.returncode != 0:
        raise RuntimeError(f"docker inspect failed: {(inspected.stderr or '').strip()}")
    containers = []
    for line in inspected.stdout.split("\n"):
        line = line.rstrip("\r")
        if not line.strip():
            continue
        parts = line.split("\t")
        parts += [""] * (4 - len(parts))
        containers.append(
            ContainerMount(
                name=parts[0][1:] if parts[0].startswith("/") else parts[0],
                state=parts[1],
                modules_source=parts[2],
                project=parts[3],
            )
        )
    return containers


def own_subject_containers(
    build_dir: Path, containers: list[ContainerMount]
) -> list[ContainerMount]:
    prefix = f"{str(build_dir.resolve() / 'data')}/"
    return [c for c in containers if c.modules_source.startswith(prefix)]


def check_network_headroom(
    run=subprocess.run, needed: int = GATE_NETWORK_HEADROOM, tag: str | None = None
) -> PreflightCheck:
    tag = tag if tag is not None else f"delta-preflight-{os.getpid()}"
    created: list[str] = []
    unfinished: str | None = None
    unfinished_error = ""
    daemon_error = ""
    removal_failure: str | None = None
    try:
        for i in range(needed):
            name = f"{tag}-{i}"
            try:
                result = run(
                    ["docker", "network", "create", "--driver", "bridge", name],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            except subprocess.TimeoutExpired as exc:
                unfinished, unfinished_error = name, str(exc)
                break
            except OSError as exc:
                daemon_error = str(exc)
                break
            if result.returncode != 0:
                daemon_error = (result.stderr or "").strip() or f"exit {result.returncode}"
                break
            created.append(name)
    finally:
        if created:
            try:
                removal = run(
                    ["docker", "network", "rm", *created],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                if removal.returncode != 0:
                    removal_failure = (removal.stderr or "").strip() or f"exit {removal.returncode}"
            except subprocess.TimeoutExpired:
                removal_failure = "removal timed out after 60 s"
            except OSError as exc:
                removal_failure = str(exc)
    if removal_failure is not None:
        names = " ".join(created)
        return PreflightCheck(
            "networks",
            "STOP",
            f"probe networks may remain: {names} ({removal_failure})",
            remedy=f"docker network rm {names}",
        )
    if unfinished is not None:
        return PreflightCheck(
            "networks",
            "STOP",
            f"probe network {unfinished} may remain: its create did not finish ({unfinished_error})",
            remedy=f"docker network rm {unfinished}",
        )
    if len(created) < needed:
        return PreflightCheck(
            "networks",
            "STOP",
            f"shortfall: {len(created)}/{needed} ({daemon_error})",
            remedy="the operator runs deltactl reap, then deltactl reap --yes",
        )
    return PreflightCheck("networks", "PASS", f"{needed} networks available")


def check_build_venv(build_dir: Path) -> PreflightCheck:
    needed = [build_dir / ".venv" / "bin" / "python", build_dir / ".venv" / "bin" / "pytest"]
    if all(p.is_file() and os.access(p, os.X_OK) for p in needed):
        return PreflightCheck("host venv", "PASS", "python and pytest executable")
    return PreflightCheck(
        "host venv",
        "FAIL",
        "missing or non-executable .venv",
        remedy="python3 -m venv .venv && .venv/bin/pip install -e '.[dev]' (from the build root)",
    )


def _check_env(build_dir: Path) -> PreflightCheck:
    env_path = build_dir / ".env"
    root = str(build_dir.resolve())
    if not env_path.is_file():
        return PreflightCheck(
            ".env",
            "STOP",
            "no .env in the build",
            remedy=f"create {env_path} with {', '.join(PREFLIGHT_ENV_KEYS)}",
        )
    values = read_env_file(env_path)
    missing = [key for key in PREFLIGHT_ENV_KEYS if not values.get(key)]
    if missing:
        return PreflightCheck(
            ".env",
            "STOP",
            f"unset or empty: {', '.join(missing)}",
            remedy=f"set {', '.join(missing)} in {env_path}",
        )
    if values["HOST_PROJECT_ROOT"] != root:
        return PreflightCheck(
            ".env",
            "STOP",
            "HOST_PROJECT_ROOT does not name this build's root",
            remedy=f"set HOST_PROJECT_ROOT to {root} in {env_path}",
        )
    return PreflightCheck(".env", "PASS", f"{', '.join(PREFLIGHT_ENV_KEYS)} set")


def _check_shell(build_dir: Path, environ: Mapping[str, str]) -> PreflightCheck:
    root = str(build_dir.resolve())
    if "HOST_PROJECT_ROOT" in environ and environ["HOST_PROJECT_ROOT"] != root:
        return PreflightCheck(
            "shell",
            "FAIL",
            "HOST_PROJECT_ROOT is exported and does not name this build's root",
            remedy="unset HOST_PROJECT_ROOT in the shell",
        )
    return PreflightCheck("shell", "PASS", "HOST_PROJECT_ROOT unset or this build's root")


def _check_tools(names: tuple[str, ...], which) -> PreflightCheck:
    missing = [t for t in names if which(t) is None]
    if missing:
        return PreflightCheck(
            "tools",
            "STOP",
            f"not on PATH: {', '.join(missing)}",
            remedy=f"install {', '.join(missing)} and put it on PATH",
        )
    return PreflightCheck("tools", "PASS", ", ".join(names))


def _check_poetry_venv(build_dir: Path, run) -> PreflightCheck:
    remedy = "poetry install (from the build root)"
    try:
        result = run(
            ["poetry", "env", "info", "-p"],
            cwd=build_dir,
            env=_framework_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except FileNotFoundError:
        return PreflightCheck("host venv", "FAIL", "poetry not found", remedy=remedy)
    except subprocess.TimeoutExpired:
        return PreflightCheck(
            "host venv", "FAIL", "poetry env info timed out after 60 s", remedy=remedy
        )
    path = (result.stdout or "").strip()
    if result.returncode != 0:
        return PreflightCheck(
            "host venv", "FAIL", f"poetry env info -p exited {result.returncode}", remedy=remedy
        )
    if not path:
        return PreflightCheck("host venv", "FAIL", "poetry reported no environment", remedy=remedy)
    if not Path(path).is_dir():
        return PreflightCheck(
            "host venv", "FAIL", "the poetry environment does not exist", remedy=remedy
        )
    return PreflightCheck("host venv", "PASS", f"poetry environment {path}")


def _check_stubs(project: str, tmp_root: Path) -> PreflightCheck:
    stubs = sorted(p.name for p in tmp_root.glob("gate-stub*")) if tmp_root.is_dir() else []
    if stubs:
        return PreflightCheck(
            "stubs",
            "FAIL",
            f"stale gate stubs in {tmp_root}: {', '.join(stubs)}",
            remedy=f"deltactl gate cleanup --build {project}",
        )
    return PreflightCheck("stubs", "PASS", "no gate-stub* left")


def _daemon_checks(
    build_dir: Path, project: str, which, run
) -> list[PreflightCheck]:
    try:
        if which("docker") is None:
            raise RuntimeError("docker is not on PATH")
        containers = docker_container_mounts(run)
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
        detail = (
            "docker timed out" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
        )
        return [
            PreflightCheck(
                "docker",
                "STOP",
                f"cannot list containers: {detail}",
                remedy="start docker and put it on PATH",
            )
        ]
    checks: list[PreflightCheck] = []
    runtime_name = f"{project}-delta-1"
    runtime = next((c for c in containers if c.name == runtime_name), None)
    expected = str(build_dir.resolve() / "modules")
    if runtime is None:
        checks.append(
            PreflightCheck(
                "runtime", "FAIL", f"{runtime_name} does not exist", remedy="docker compose up -d --build"
            )
        )
    elif runtime.state != "running":
        checks.append(
            PreflightCheck(
                "runtime",
                "FAIL",
                f"{runtime_name} is {runtime.state}, not running",
                remedy="docker compose up -d --build",
            )
        )
    elif runtime.modules_source != expected:
        checks.append(
            PreflightCheck(
                "runtime",
                "FAIL",
                f"{runtime_name} does not mount this build's modules/",
                remedy="docker compose up -d --build",
            )
        )
    else:
        checks.append(PreflightCheck("runtime", "PASS", f"{runtime_name} running"))
    own = own_subject_containers(build_dir, containers)
    own_names = {c.name for c in own}
    if own:
        checks.append(
            PreflightCheck(
                "own subjects",
                "FAIL",
                f"gate subjects of this build: {', '.join(c.name for c in own)}",
                remedy=f"deltactl gate cleanup --build {project}",
            )
        )
    else:
        checks.append(PreflightCheck("own subjects", "PASS", "none"))
    foreign = [
        c
        for c in containers
        if c.name not in own_names and _FOREIGN_MODULES_RE.search(c.modules_source)
    ]
    if foreign:
        checks.append(
            PreflightCheck(
                "foreign subjects",
                "STOP",
                f"gate subjects of another build: {', '.join(c.name for c in foreign)}",
                remedy="the operator cleans them up from their own build "
                "(deltactl gate cleanup --build <that build>)",
            )
        )
    else:
        checks.append(PreflightCheck("foreign subjects", "PASS", "none"))
    checks.append(check_network_headroom(run))
    return checks


def cmd_gate_preflight(
    framework_root: Path,
    project: str,
    *,
    out=None,
    environ=None,
    which=shutil.which,
    run=subprocess.run,
    tmp_root: Path = Path("/tmp"),
) -> int:
    out = sys.stdout if out is None else out
    environ = os.environ if environ is None else environ
    build_dir = framework_root / "data" / project
    if not build_dir.exists():
        raise FileNotFoundError(f"build directory not found: {build_dir}")
    out.write(f"=== deltactl gate preflight: {project}\n")
    checks: list[PreflightCheck] = [_check_env(build_dir), _check_shell(build_dir, environ)]
    if satellite_of(build_dir) is not None:
        tools = HOST_DIRECT_TOOLS if host_direct_satellite(build_dir) else PREFLIGHT_TOOLS
        checks.append(_check_tools(tools, which))
        checks.append(check_build_venv(build_dir))
    else:
        checks.append(_check_tools(PREFLIGHT_TOOLS, which))
        checks.append(_check_poetry_venv(build_dir, run))
        checks.extend(_daemon_checks(build_dir, project, which, run))
    checks.append(_check_stubs(project, tmp_root))
    for check in checks:
        out.write(f"[{check.status}] {check.name} {check.detail}\n")
        if check.status in ("FAIL", "STOP") and check.remedy:
            out.write(f"  remedy: {check.remedy}\n")
    fails = sum(1 for c in checks if c.status == "FAIL")
    stops = sum(1 for c in checks if c.status == "STOP")
    passed = sum(1 for c in checks if c.status == "PASS")
    out.write(f"=== preflight: {fails} FAIL, {stops} STOP ({passed} passed)\n")
    return 0 if fails == 0 and stops == 0 else 1


# ---------------------------------------------------------------------------------------------
# gate cleanup
# ---------------------------------------------------------------------------------------------


def _docker_lines(run, *args: str) -> list[str]:
    result = run(
        ["docker", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args)} failed: {(result.stderr or '').strip()}")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def subject_projects(build_dir: Path) -> list[str]:
    data = build_dir / "data"
    names: set[str] = set()
    for subject in _subject_dirs(data) + _archived_subject_dirs(data):
        compose = subject / "docker-compose.yml"
        if not compose.is_file():
            continue
        match = _COMPOSE_NAME_RE.search(compose.read_text(encoding="utf-8", errors="replace"))
        if match:
            names.add(match.group(1))
    return sorted(names)


def staged_inputs(build_dir: Path, run=subprocess.run) -> list[Path]:
    data = build_dir / "data"
    if not data.is_dir():
        return []
    candidates = [
        p
        for p in sorted(data.iterdir())
        if p.is_file() and p.name != "threads.db" and p.stat().st_size > 0
    ]
    if not candidates:
        return []
    result = run(
        ["git", "-C", str(build_dir), "ls-files", "-z"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git ls-files failed: {(result.stderr or '').strip()}")
    tracked = [t for t in result.stdout.split("\0") if t]
    tracked_set = set(tracked)
    tracked_files = [build_dir / t for t in tracked if (build_dir / t).is_file()]
    staged = []
    for candidate in candidates:
        if str(candidate.relative_to(build_dir)) in tracked_set:
            continue
        content = candidate.read_bytes()
        if any(
            t.stat().st_size == len(content) and t.read_bytes() == content for t in tracked_files
        ):
            staged.append(candidate)
    return staged


def _plan_local(build_dir: Path, run, tmp_root: Path) -> list[CleanupAction]:
    actions = []
    stubs = sorted(tmp_root.glob("gate-stub*")) if tmp_root.is_dir() else []
    actions.extend(CleanupAction("stub", str(p), path=p) for p in stubs)
    actions.extend(
        CleanupAction("staged input", str(p), path=p) for p in staged_inputs(build_dir, run)
    )
    return actions


def plan_cleanup(
    build_dir: Path,
    containers: list[ContainerMount],
    run=subprocess.run,
    tmp_root: Path = Path("/tmp"),
) -> list[CleanupAction]:
    own = own_subject_containers(build_dir, containers)
    own_names = {c.name for c in own}
    actions = [
        CleanupAction("container", c.name, argv=("docker", "rm", "-f", c.name)) for c in own
    ]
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
        for net in networks:
            users = _docker_lines(
                run, "ps", "-a", "--filter", f"network={net}", "--format", "{{.Names}}"
            )
            if all(u in own_names for u in users):
                actions.append(
                    CleanupAction("network", net, argv=("docker", "network", "rm", net))
                )
        image = f"{project}-delta"
        if _docker_lines(run, "image", "ls", "-q", image):
            users = _docker_lines(
                run, "ps", "-a", "--filter", f"ancestor={image}", "--format", "{{.Names}}"
            )
            if all(u in own_names for u in users):
                actions.append(CleanupAction("image", image, argv=("docker", "image", "rm", image)))
    actions.extend(_plan_local(build_dir, run, tmp_root))
    return actions


def apply_cleanup(
    actions: list[CleanupAction], run=subprocess.run
) -> list[tuple[CleanupAction, str]]:
    failures: list[tuple[CleanupAction, str]] = []
    for action in actions:
        if action.argv:
            try:
                result = run(
                    list(action.argv),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            except subprocess.TimeoutExpired:
                failures.append((action, "timed out after 60 s"))
                continue
            except OSError as exc:
                failures.append((action, str(exc)))
                continue
            if result.returncode != 0:
                error = (
                    (result.stderr or "").strip()
                    or (result.stdout or "").strip()
                    or f"exit {result.returncode}"
                )
                failures.append((action, error))
        elif action.path is not None:
            try:
                if action.path.is_dir() and not action.path.is_symlink():
                    shutil.rmtree(action.path)
                else:
                    action.path.unlink()
            except OSError as exc:
                failures.append((action, str(exc)))
    return failures


def _git_status(build_dir: Path, run) -> tuple[bool, str]:
    """`(clean, reason)`: `reason` explains a status that could not be read."""
    try:
        result = run(
            ["git", "-C", str(build_dir), "status", "--short"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return False, "git status timed out after 30 s"
    except OSError as exc:
        return False, f"git status failed: {exc}"
    if result.returncode != 0:
        return False, f"git status failed: {(result.stderr or '').strip()}"
    return (not (result.stdout or "").strip()), ""


def _commit_record(build_dir: Path, record: Path, rc: int, run) -> str | None:
    """Commit `record` alone; the git error, or `None` when it is committed."""
    rel = str(record.relative_to(build_dir))
    steps = [
        ("add", ["git", "-C", str(build_dir), "add", "--", rel]),
        (
            "commit",
            [
                "git",
                "-C",
                str(build_dir),
                "commit",
                "-q",
                "-m",
                f"gate: cleanup record (exit {rc})",
                "--",
                rel,
            ],
        ),
    ]
    for step, argv in steps:
        try:
            result = run(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except subprocess.TimeoutExpired:
            return f"git {step} timed out after 30 s"
        except OSError as exc:
            return f"git {step} failed: {exc}"
        if result.returncode != 0:
            return (
                (result.stderr or "").strip()
                or (result.stdout or "").strip()
                or f"git {step} exited {result.returncode}"
            )
    return None


def cmd_gate_cleanup(
    framework_root: Path,
    project: str,
    *,
    dry_run: bool = False,
    out=None,
    run=subprocess.run,
    tmp_root: Path = Path("/tmp"),
    clock=None,
) -> int:
    out = sys.stdout if out is None else out
    build_dir = framework_root / "data" / project
    if not build_dir.exists():
        raise FileNotFoundError(f"build directory not found: {build_dir}")
    clock = clock if clock is not None else (lambda: datetime.now(timezone.utc))
    out.write(f"=== deltactl gate cleanup: {project}{' (dry run)' if dry_run else ''}\n")
    docker = uses_docker(build_dir)
    if docker:
        containers = docker_container_mounts(run)
        actions = plan_cleanup(build_dir, containers, run, tmp_root)
    else:
        out.write("no docker-compose.yml: a host-direct build, no docker command run\n")
        actions = _plan_local(build_dir, run, tmp_root)
    verb = "would remove" if dry_run else "remove"
    for action in actions:
        out.write(f"[{verb}] {action.kind} {action.target}\n")
    if not actions:
        out.write("nothing to remove\n")
    if dry_run:
        return 0

    failures = apply_cleanup(actions, run)
    for action, error in failures:
        out.write(f"[FAILED] {action.kind} {action.target}: {error}\n")
    remaining: list[str] = []
    if docker:
        after = docker_container_mounts(run)
        remaining = [c.name for c in own_subject_containers(build_dir, after)]
        if remaining:
            out.write(f"[FAILED] subject containers remain: {', '.join(remaining)}\n")
    clean, reason = _git_status(build_dir, run)
    out.write(f"git status: {'clean' if clean else 'not clean'}\n")

    failed = {id(a) for a, _ in failures}
    removed = [a for a in actions if id(a) not in failed]
    ok = not failures and not remaining and clean
    rc = 0 if ok else 1
    summary = (
        f"{len(removed)} removed, {len(failures)} failed{'' if ok else ' — not clean'}"
    )
    out.write(f"=== cleanup: {summary}\n")

    stamp = _utc(clock()).strftime("%Y-%m-%d %H:%M:%S")
    lines = [f"- {summary}"]
    lines += [f"- removed {a.kind} `{a.target}`" for a in removed]
    lines += [f"- FAILED {a.kind} `{a.target}`: {error}" for a, error in failures]
    if docker:
        lines.append(f"- subject containers remaining: {', '.join(remaining) or 'none'}")
    else:
        lines.append("- subject containers remaining: not listed (a host-direct build)")
    if clean:
        lines.append("- git status: clean")
    else:
        lines.append(f"- git status: not clean{f' ({reason})' if reason else ''}")
    record = build_dir / RUNS_DIR / _CLEANUP_RECORD
    record.parent.mkdir(parents=True, exist_ok=True)
    if not record.exists():
        record.write_text("# Gate cleanups\n", encoding="utf-8")
    with open(record, "a", encoding="utf-8") as handle:
        handle.write(f"\n## {stamp} UTC — exit {rc}\n\n" + "\n".join(lines) + "\n")
    error = _commit_record(build_dir, record, rc, run)
    if error is not None:
        out.write(f"[FAILED] cleanup record {record} not committed: {error}\n")
        return 1
    return rc
