"""Operator gates: discover and run a build's verify scripts, check the host, clean up after them.

Every subprocess here is a child process (`docker`, `git`, `poetry`, the gate script itself): no
factory Python is imported.
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO

from delta_console.build_records import planned_stems, satellite_gate_report, satellite_root
from delta_console.framework import SHELL_GUARD_VAR, _framework_env, is_claude_session_var
from delta_console.layout import check_layout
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
_FOREIGN_SUBJECT_RE = re.compile(r"/data/[^/]+/data/[^/]+/modules$")
_STAMP_FORMAT = "%Y%m%dT%H%M%SZ"
_RUNS_HEADER = (
    "| started (UTC) | script | attempt | outcome | duration | log | archive | script sha256 |"
)
_RUNS_SEPARATOR = "|---|---|---|---|---|---|---|---|"
_SHA_COLUMN = "script sha256"
_INTERRUPT_WAIT_S = 30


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


# ---- discovery and selection ---------------------------------------------------------------


def satellite_of(build_dir: Path) -> Path | None:
    return satellite_root(build_dir)


def snake_case(stem: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", stem).lower()


def _no_scripts_pattern(build_dir: Path) -> str:
    if satellite_of(build_dir) is not None:
        return "scripts/verify_<snake_case stem>.py"
    return "scripts/verify_sd*.py"


def discover_gate_scripts(build_dir: Path) -> list[GateScript]:
    scripts_dir = build_dir / "scripts"
    if satellite_of(build_dir) is not None:
        found = []
        for stem in planned_stems(build_dir):
            script_path = scripts_dir / f"verify_{snake_case(stem)}.py"
            if script_path.exists():
                found.append(GateScript(path=script_path, num=0, suffix="", stem=stem))
        return found
    if not scripts_dir.is_dir():
        return []
    found = []
    for path in scripts_dir.iterdir():
        match = GATE_SCRIPT_RE.match(path.name)
        if match and path.is_file():
            found.append(GateScript(path=path, num=int(match["num"]), suffix=match["suffix"]))
    return sorted(found, key=lambda script: (script.num, script.suffix))


def select_gate_scripts(scripts: list[GateScript], directives: list[str] | None) -> list[GateScript]:
    if not directives:
        return scripts
    selected: list[GateScript] = []
    for argument in directives:
        match = _match_directive(scripts, argument)
        if match is None:
            available = ", ".join(script.sd_id for script in scripts)
            raise ValueError(f"unknown gate directive {argument!r}: available: {available}")
        if match not in selected:
            selected.append(match)
    return selected


def _match_directive(scripts: list[GateScript], argument: str) -> GateScript | None:
    wanted = argument.lower()
    for script in scripts:
        if script.stem and wanted in (script.stem.lower(), snake_case(script.stem)):
            return script
    squashed = re.sub(r"[^a-z0-9]", "", wanted)
    match = re.match(r"^(?:sd)?0*(\d+)([a-z]?)$", squashed)
    if match is None:
        return None
    key = (int(match.group(1)), match.group(2))
    for script in scripts:
        if not script.stem and (script.num, script.suffix) == key:
            return script
    return None


# ---- subject archiving ---------------------------------------------------------------------


def docker_container_names() -> list[str]:
    try:
        result = subprocess.run(
            ["docker", "ps", "--format", "{{.Names}}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except FileNotFoundError:
        return []
    if result.returncode != 0:
        raise RuntimeError(f"docker ps failed: {result.stderr.strip()}")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def archive_subjects(
    build_dir: Path,
    label: str,
    running: Callable[[], list[str]] = docker_container_names,
) -> Path | None:
    data = build_dir / "data"
    if not data.is_dir():
        return None
    subjects = sorted(
        path for path in data.iterdir() if path.is_dir() and path.name != ARCHIVE_DIR
    )
    if subjects:
        names = set(running())
        for subject in subjects:
            if f"{subject.name}-delta-1" in names:
                raise RuntimeError(
                    f"subject container {subject.name}-delta-1 is running: nothing archived "
                    "(stop it, or run deltactl gate cleanup)"
                )
    destination = data / ARCHIVE_DIR / label
    if destination.exists():
        raise RuntimeError(f"gate archive {destination} already exists: nothing archived")
    if not subjects:
        return None
    destination.mkdir(parents=True)
    for subject in subjects:
        shutil.move(str(subject), str(destination / subject.name))
    return destination


# ---- running one script --------------------------------------------------------------------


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
    out: TextIO | None = None,
    framework_root: Path | None = None,
) -> int | None:
    out = sys.stdout if out is None else out
    root = str(build_dir.resolve())
    env = _framework_env()
    for name in GATE_STRIPPED_VARS:
        env.pop(name, None)
    env["PYTHONUNBUFFERED"] = "1"
    env["HOST_PROJECT_ROOT"] = root
    env["DELTA_FRAMEWORK_ROOT"] = (
        str(framework_root.resolve()) if script.stem and framework_root is not None else root
    )
    stripped = stripped_calling_session()
    first = "[deltactl gate] calling-session variables stripped: " + (", ".join(stripped) or "none")

    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8", newline="") as log:

        def emit(text: str) -> None:
            out.write(text)
            out.flush()
            log.write(text)
            log.flush()

        emit(first + "\n")
        process = subprocess.Popen(
            [python or sys.executable, str(script.path.relative_to(build_dir))],
            cwd=build_dir,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        try:
            for raw in process.stdout:
                emit(raw.decode("utf-8", errors="replace"))
            return process.wait()
        except KeyboardInterrupt:
            try:
                process.wait(timeout=_INTERRUPT_WAIT_S)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                pass
            emit(f"\n[deltactl gate] interrupted: {script.path.name} did not finish\n")
            return None
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            if process.stdout is not None:
                process.stdout.close()


# ---- the run lock --------------------------------------------------------------------------


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def acquire_run_lock(
    build_dir: Path,
    *,
    alive: Callable[[int], bool] | None = None,
    out: TextIO | None = None,
) -> Path:
    out = sys.stdout if out is None else out
    check_alive = alive if alive is not None else _pid_alive
    directory = build_dir / RUNS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    lock = directory / RUN_LOCK
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        pass
    else:
        with os.fdopen(descriptor, "w") as handle:
            handle.write(f"{os.getpid()}\n")
        return lock

    pid: int | None
    try:
        pid = int(lock.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        pid = None
    if pid is not None and check_alive(pid):
        raise RuntimeError(f"a gate run of this build is live (pid {pid}, {lock})")
    shown = "no pid" if pid is None else str(pid)
    print(f"[deltactl gate] stale lock {lock} (pid {shown} not running): taken over", file=out)
    staging = directory / f"{RUN_LOCK}.{os.getpid()}.tmp"
    staging.write_text(f"{os.getpid()}\n", encoding="utf-8")
    os.replace(staging, lock)
    return lock


def release_run_lock(lock: Path) -> None:
    try:
        if lock.read_text(encoding="utf-8").strip() == str(os.getpid()):
            lock.unlink()
    except OSError:
        pass
    try:
        lock.parent.rmdir()
    except OSError:
        pass


# ---- the run index ------------------------------------------------------------------------


def _index_cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _script_key(cell: str) -> str:
    cell = cell.strip().strip("`")
    return cell[:-3] if cell.endswith(".py") else cell


def _index_rows(build_dir: Path) -> list[list[str]]:
    index = build_dir / RUNS_DIR / RUNS_INDEX
    if not index.is_file():
        return []
    rows = []
    for line in index.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|"):
            continue
        cells = _index_cells(line)
        if len(cells) < 4 or cells[0].startswith("started") or set(cells[0]) <= {"-", ":"}:
            continue
        rows.append(cells)
    return rows


def _rows_for(rows: list[list[str]], script: GateScript) -> list[list[str]]:
    return [row for row in rows if _script_key(row[1]) == script.path.stem]


def _append_index_row(build_dir: Path, row: str) -> None:
    index = build_dir / RUNS_DIR / RUNS_INDEX
    index.parent.mkdir(parents=True, exist_ok=True)
    if not index.is_file():
        index.write_text(f"{_RUNS_HEADER}\n{_RUNS_SEPARATOR}\n", encoding="utf-8")
    else:
        _add_sha_column(index)
    with open(index, "a", encoding="utf-8", newline="") as handle:
        if index.stat().st_size and not _ends_with_newline(index):
            handle.write("\n")
        handle.write(row + "\n")


def _ends_with_newline(path: Path) -> bool:
    with open(path, "rb") as handle:
        handle.seek(-1, os.SEEK_END)
        return handle.read(1) == b"\n"


def _add_sha_column(index: Path) -> None:
    lines = index.read_text(encoding="utf-8").splitlines(keepends=True)
    for position, line in enumerate(lines):
        if line.startswith("|") and _index_cells(line)[0].startswith("started"):
            if _SHA_COLUMN in line:
                return
            lines[position] = _with_column(line, f" {_SHA_COLUMN} |")
            if position + 1 < len(lines) and lines[position + 1].startswith("|"):
                lines[position + 1] = _with_column(lines[position + 1], "---|")
            index.write_text("".join(lines), encoding="utf-8")
            return


def _with_column(line: str, addition: str) -> str:
    body = line.rstrip("\r\n").rstrip()
    ending = line[len(line.rstrip("\r\n")) :]
    return body + addition + ending


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc) if moment.tzinfo is not None else moment


def _free_stamp(build_dir: Path, script_stem: str, moment: datetime) -> str:
    base = _utc(moment).strftime(_STAMP_FORMAT)
    stamp = base
    counter = 1
    while (build_dir / RUNS_DIR / f"{script_stem}_{stamp}.log").exists() or (
        build_dir / "data" / ARCHIVE_DIR / f"{stamp}_{script_stem}"
    ).exists():
        counter += 1
        stamp = f"{base}-{counter}"
    return stamp


def _resolve_build(framework_root: Path, project: str) -> Path:
    build_dir = framework_root / "data" / project
    if not build_dir.is_dir():
        raise FileNotFoundError(f"no such build: {project} ({build_dir})")
    return build_dir


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---- gate run ------------------------------------------------------------------------------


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
    layout=check_layout,
    carried=check_carried,
) -> int:
    out = sys.stdout if out is None else out
    build_dir = _resolve_build(framework_root, project)
    scripts = discover_gate_scripts(build_dir)
    if not scripts:
        raise FileNotFoundError(f"no gate scripts ({_no_scripts_pattern(build_dir)}) in {project}")
    selected = select_gate_scripts(scripts, directives)

    print(f"=== deltactl gate run: {project}", file=out)
    lock = acquire_run_lock(build_dir, alive=alive, out=out)
    results: dict[str, tuple[int, str, float]] = {}
    interrupted = False
    try:
        checked = layout(build_dir, framework_root)
        if not checked.directives:
            print(
                f"[deltactl gate] layout: no directive in {checked.source} declares §8.1 owned "
                "files; nothing checked",
                file=out,
            )
        elif not checked.violations:
            print(
                f"[deltactl gate] layout: {len(checked.directives)} directive(s), "
                f"{checked.owned} owned path(s) from {checked.source}: clean",
                file=out,
            )
        else:
            for violation in checked.violations:
                print(f"[deltactl gate] layout: {violation}", file=out)
            print(
                f"[deltactl gate] FAILED layout check: {len(checked.violations)} violation(s); "
                "no gate script run",
                file=out,
            )
            return 1
        count, changes = carried(build_dir)
        if count == 0:
            print("[deltactl gate] carried: not a seeded build; nothing checked", file=out)
        elif not changes:
            print(
                f"[deltactl gate] carried: {count} carried path(s) unchanged since the seed",
                file=out,
            )
        else:
            for change in changes:
                print(f"[deltactl gate] carried: {change}", file=out)
            print(
                f"[deltactl gate] FAILED carried check: {len(changes)} path(s) changed; "
                "no gate script run",
                file=out,
            )
            return 1
        for script in selected:
            started = clock()
            stem = script.path.stem
            stamp = _free_stamp(build_dir, stem, started)
            attempt = len(_rows_for(_index_rows(build_dir), script)) + 1
            label = f"{stamp}_{stem}"
            moved = archive_subjects(build_dir, label, running=running) if archive else None
            digest = _sha256(script.path)
            log_path = build_dir / RUNS_DIR / f"{stem}_{stamp}.log"
            begun = time.monotonic()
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
            elapsed = time.monotonic() - begun
            outcome = "interrupted" if code is None else f"exit {code}"
            archive_cell = f"`{moved.relative_to(build_dir)}`" if moved is not None else "—"
            _append_index_row(
                build_dir,
                f"| {_utc(started).strftime('%Y-%m-%dT%H:%M:%SZ')} | `{script.path.name}` | {attempt} "
                f"| {outcome} | {elapsed:.1f}s | `{log_path.relative_to(build_dir)}` "
                f"| {archive_cell} | `{digest}` |",
            )
            results[stem] = (attempt, outcome, elapsed)
            if code is None:
                interrupted = True
                break
    finally:
        release_run_lock(lock)

    print(f"=== gate run summary: {project}", file=out)
    for script in selected:
        stem = script.path.stem
        if stem in results:
            attempt, outcome, elapsed = results[stem]
            print(f"  {stem}  attempt {attempt}  {outcome}  {elapsed:.1f}s", file=out)
        else:
            print(f"  {script.path.name}: not run", file=out)
    if interrupted:
        return 130
    return 0 if all(outcome == "exit 0" for _, outcome, _ in results.values()) else 1


# ---- gate status ---------------------------------------------------------------------------


def cmd_gate_status(framework_root: Path, project: str, *, out: TextIO | None = None) -> int:
    out = sys.stdout if out is None else out
    build_dir = _resolve_build(framework_root, project)
    print(f"=== deltactl gate status: {project}", file=out)
    scripts = discover_gate_scripts(build_dir)
    if not scripts:
        print(f"no gate scripts ({_no_scripts_pattern(build_dir)}) in {project}", file=out)
        return 0
    satellite = satellite_of(build_dir)
    rows = _index_rows(build_dir)
    for script in scripts:
        mine = _rows_for(rows, script)
        if mine:
            last = mine[-1]
            latest = f"{last[0]} {last[1].strip('`')} attempt {last[2]} {last[3]}"
        else:
            latest = "never run"
        if script.stem:
            report = (
                satellite_gate_report(satellite, script.stem, project)
                if satellite is not None
                else None
            )
        else:
            report = build_dir / ".ai" / "reports" / script.report_name
        present = "yes" if report is not None and report.exists() else "MISSING"
        print(f"{script.sd_id}: {len(mine)} runs, last: {latest}, report: {present}", file=out)
    return 0


# ---- preflight -----------------------------------------------------------------------------


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


_INSPECT_FORMAT = (
    "{{.Name}}\t{{.State.Status}}\t"
    '{{range .Mounts}}{{if eq .Destination "/app/modules"}}{{.Source}}{{end}}{{end}}\t'
    '{{index .Config.Labels "com.docker.compose.project"}}'
)


def docker_container_mounts(run: Callable[..., subprocess.CompletedProcess]) -> list[ContainerMount]:
    listing = run(
        ["docker", "ps", "-aq"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if listing.returncode != 0:
        raise RuntimeError(f"docker ps -aq failed: {(listing.stderr or '').strip()}")
    ids = listing.stdout.split()
    if not ids:
        return []
    result = run(
        ["docker", "inspect", "--format", _INSPECT_FORMAT, *ids],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError(f"docker inspect failed: {(result.stderr or '').strip()}")
    containers = []
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        fields = line.split("\t")
        fields += [""] * (4 - len(fields))
        name = fields[0][1:] if fields[0].startswith("/") else fields[0]
        containers.append(
            ContainerMount(name=name, state=fields[1], modules_source=fields[2], project=fields[3])
        )
    return containers


def own_subject_containers(build_dir: Path, containers: list[ContainerMount]) -> list[ContainerMount]:
    prefix = str(build_dir.resolve() / "data") + "/"
    return [c for c in containers if c.modules_source.startswith(prefix)]


def check_runtime_container(
    build_dir: Path, project: str, containers: list[ContainerMount]
) -> PreflightCheck:
    name = f"{project}-delta-1"
    modules = str(build_dir.resolve() / "modules")
    remedy = "docker compose up -d --build"
    found = [c for c in containers if c.name == name]
    if not found:
        return PreflightCheck("runtime", "FAIL", f"container {name} not found", remedy)
    container = found[0]
    if container.state != "running":
        return PreflightCheck("runtime", "FAIL", f"container {name} is {container.state}", remedy)
    if container.modules_source != modules:
        return PreflightCheck(
            "runtime", "FAIL", f"container {name} does not mount this build's modules/", remedy
        )
    return PreflightCheck("runtime", "PASS", f"{name} running with this build's modules/")


def check_network_headroom(
    run: Callable[..., subprocess.CompletedProcess],
    needed: int = GATE_NETWORK_HEADROOM,
    tag: str | None = None,
) -> PreflightCheck:
    tag = tag if tag is not None else f"delta-preflight-{os.getpid()}"
    created: list[str] = []
    unfinished: str | None = None
    refusal = ""
    kept: list[str] = []
    removal_error = ""
    try:
        for index in range(needed):
            name = f"{tag}-{index}"
            try:
                result = run(
                    ["docker", "network", "create", "--driver", "bridge", name],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            except subprocess.TimeoutExpired:
                unfinished = name
                break
            if result.returncode != 0:
                refusal = (result.stderr or "").strip()
                break
            created.append(name)
    finally:
        for name in created:
            try:
                result = run(
                    ["docker", "network", "rm", name],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            except subprocess.TimeoutExpired:
                kept.append(name)
                removal_error = removal_error or "timed out after 60 s"
                continue
            except OSError as exc:
                kept.append(name)
                removal_error = removal_error or str(exc)
                continue
            if result.returncode != 0:
                kept.append(name)
                removal_error = removal_error or (result.stderr or "").strip()
    if kept:
        names = kept + ([unfinished] if unfinished else [])
        return PreflightCheck(
            "networks",
            "STOP",
            f"probe networks may remain: {', '.join(names)} ({removal_error})",
            f"docker network rm {' '.join(names)}",
        )
    if unfinished:
        return PreflightCheck(
            "networks",
            "STOP",
            f"probe network {unfinished} may remain: its create did not finish (timed out after 30 s)",
            f"docker network rm {unfinished}",
        )
    if len(created) < needed:
        return PreflightCheck(
            "networks",
            "STOP",
            f"only {len(created)} of {needed} probe networks could be created ({refusal})",
            "the operator runs deltactl reap, then deltactl reap --yes",
        )
    return PreflightCheck("networks", "PASS", f"{needed} probe networks created and removed")


def check_build_venv(build_dir: Path) -> PreflightCheck:
    missing = [
        name
        for name in ("python", "pytest")
        if not os.access(build_dir / ".venv" / "bin" / name, os.X_OK)
    ]
    if missing:
        return PreflightCheck(
            "host venv",
            "FAIL",
            f".venv/bin/{' and .venv/bin/'.join(missing)} not executable",
            "python3 -m venv .venv && .venv/bin/pip install -e '.[dev]' (from the build root)",
        )
    return PreflightCheck("host venv", "PASS", ".venv/bin/python and .venv/bin/pytest executable")


def _check_env(build_dir: Path) -> PreflightCheck:
    env_file = build_dir / ".env"
    if not env_file.is_file():
        return PreflightCheck(
            ".env", "STOP", ".env not found", "the operator writes the build's .env (keys only named here)"
        )
    values = read_env_file(env_file)
    unset = [key for key in PREFLIGHT_ENV_KEYS if not values.get(key)]
    if unset:
        return PreflightCheck(
            ".env", "STOP", f"unset or empty: {', '.join(unset)}", "the operator sets them in .env"
        )
    if values["HOST_PROJECT_ROOT"] != str(build_dir.resolve()):
        return PreflightCheck(
            ".env",
            "STOP",
            "HOST_PROJECT_ROOT does not name this build's root",
            "the operator sets HOST_PROJECT_ROOT in .env to this build's root",
        )
    return PreflightCheck(".env", "PASS", f"{', '.join(PREFLIGHT_ENV_KEYS)} set")


def _check_shell(build_dir: Path, environ: Mapping[str, str]) -> PreflightCheck:
    if "HOST_PROJECT_ROOT" in environ and environ["HOST_PROJECT_ROOT"] != str(build_dir.resolve()):
        return PreflightCheck(
            "shell",
            "FAIL",
            "HOST_PROJECT_ROOT is exported and does not name this build's root",
            "unset HOST_PROJECT_ROOT",
        )
    return PreflightCheck("shell", "PASS", "HOST_PROJECT_ROOT is not exported for another tree")


def _check_tools(which: Callable[[str], str | None]) -> PreflightCheck:
    missing = [tool for tool in PREFLIGHT_TOOLS if which(tool) is None]
    if missing:
        return PreflightCheck(
            "tools", "STOP", f"not on PATH: {', '.join(missing)}", "the operator installs them"
        )
    return PreflightCheck("tools", "PASS", ", ".join(PREFLIGHT_TOOLS))


def _check_poetry_venv(build_dir: Path, run: Callable[..., subprocess.CompletedProcess]) -> PreflightCheck:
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
    except subprocess.TimeoutExpired:
        return PreflightCheck("host venv", "FAIL", "poetry env info timed out after 60 s", remedy)
    except OSError as exc:
        return PreflightCheck("host venv", "FAIL", f"poetry could not run: {exc}", remedy)
    if result.returncode != 0:
        return PreflightCheck("host venv", "FAIL", f"poetry env info exited {result.returncode}", remedy)
    path = (result.stdout or "").strip()
    if not path:
        return PreflightCheck("host venv", "FAIL", "poetry reports no environment", remedy)
    if not Path(path).is_dir():
        return PreflightCheck("host venv", "FAIL", f"environment {path} is not a directory", remedy)
    return PreflightCheck("host venv", "PASS", path)


def _check_stubs(build_dir: Path, project: str, tmp_root: Path) -> PreflightCheck:
    stubs = sorted(str(path) for path in tmp_root.glob("gate-stub*"))
    if stubs:
        return PreflightCheck(
            "stubs",
            "FAIL",
            f"stale gate stubs: {', '.join(stubs)}",
            f"deltactl gate cleanup --build {project}",
        )
    return PreflightCheck("stubs", "PASS", "no gate-stub* left")


def _docker_checks(
    build_dir: Path,
    project: str,
    which: Callable[[str], str | None],
    run: Callable[..., subprocess.CompletedProcess],
) -> list[PreflightCheck]:
    remedy = "the operator starts docker"
    if which("docker") is None:
        return [PreflightCheck("docker", "STOP", "docker is not on PATH: no docker command run", remedy)]
    try:
        containers = docker_container_mounts(run)
    except RuntimeError as exc:
        return [PreflightCheck("docker", "STOP", f"docker cannot be listed: {exc}", remedy)]
    except subprocess.TimeoutExpired:
        return [PreflightCheck("docker", "STOP", "docker listing timed out", remedy)]
    except OSError as exc:
        return [PreflightCheck("docker", "STOP", f"docker could not run: {exc}", remedy)]

    checks = [check_runtime_container(build_dir, project, containers)]
    own = own_subject_containers(build_dir, containers)
    if own:
        checks.append(
            PreflightCheck(
                "own subjects",
                "FAIL",
                f"subject containers of this build: {', '.join(c.name for c in own)}",
                f"deltactl gate cleanup --build {project}",
            )
        )
    else:
        checks.append(PreflightCheck("own subjects", "PASS", "no subject container of this build"))
    own_names = {c.name for c in own}
    foreign = [
        c
        for c in containers
        if c.name not in own_names and _FOREIGN_SUBJECT_RE.search(c.modules_source)
    ]
    if foreign:
        checks.append(
            PreflightCheck(
                "foreign subjects",
                "STOP",
                f"subject containers of other builds: {', '.join(c.name for c in foreign)}",
                "the operator cleans them up from their own build "
                "(deltactl gate cleanup --build <that build>)",
            )
        )
    else:
        checks.append(PreflightCheck("foreign subjects", "PASS", "no subject container of another build"))
    checks.append(check_network_headroom(run))
    return checks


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
    out = sys.stdout if out is None else out
    environ = os.environ if environ is None else environ
    build_dir = _resolve_build(framework_root, project)
    print(f"=== deltactl gate preflight: {project}", file=out)

    satellite = satellite_of(build_dir) is not None
    checks = [_check_env(build_dir), _check_shell(build_dir, environ), _check_tools(which)]
    checks.append(check_build_venv(build_dir) if satellite else _check_poetry_venv(build_dir, run))
    if not satellite:
        checks.extend(_docker_checks(build_dir, project, which, run))
    checks.append(_check_stubs(build_dir, project, tmp_root))

    for check in checks:
        print(f"[{check.status}] {check.name} {check.detail}", file=out)
        if check.status in ("FAIL", "STOP"):
            print(f"  remedy: {check.remedy}", file=out)
    failed = sum(1 for check in checks if check.status == "FAIL")
    stopped = sum(1 for check in checks if check.status == "STOP")
    verdict = "ready" if not failed and not stopped else "not ready"
    print(f"=== preflight: {failed} FAIL, {stopped} STOP — {verdict}", file=out)
    return 0 if not failed and not stopped else 1


# ---- cleanup -------------------------------------------------------------------------------


def _docker_lines(run: Callable[..., subprocess.CompletedProcess], *args: str) -> list[str]:
    result = run(
        ["docker", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args[:2])} failed: {(result.stderr or '').strip()}")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def subject_projects(build_dir: Path) -> list[str]:
    data = build_dir / "data"
    compose_files = sorted(data.glob("*/docker-compose.yml")) + sorted(
        data.glob(f"{ARCHIVE_DIR}/*/*/docker-compose.yml")
    )
    names = set()
    for compose in compose_files:
        try:
            match = _COMPOSE_NAME_RE.search(compose.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if match:
            names.add(match.group(1))
    return sorted(names)


def staged_inputs(build_dir: Path, run: Callable[..., subprocess.CompletedProcess]) -> list[Path]:
    result = run(
        ["git", "-C", str(build_dir), "ls-files", "-z"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git ls-files failed: {(result.stderr or '').strip()}")
    tracked = [name for name in result.stdout.split("\0") if name]
    tracked_set = set(tracked)
    data = build_dir / "data"
    if not data.is_dir():
        return []
    by_size: dict[int, list[Path]] = {}
    for name in tracked:
        path = build_dir / name
        try:
            if path.is_file():
                by_size.setdefault(path.stat().st_size, []).append(path)
        except OSError:
            continue
    staged = []
    for path in sorted(data.iterdir()):
        if (
            not path.is_file()
            or path.name == "threads.db"
            or f"data/{path.name}" in tracked_set
        ):
            continue
        try:
            size = path.stat().st_size
            if size == 0 or size not in by_size:
                continue
            content = path.read_bytes()
            if any(other.read_bytes() == content for other in by_size[size]):
                staged.append(path)
        except OSError:
            continue
    return staged


def plan_cleanup(
    build_dir: Path,
    containers: list[ContainerMount],
    run: Callable[..., subprocess.CompletedProcess],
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
        for network in networks:
            users = _docker_lines(
                run, "ps", "-a", "--filter", f"network={network}", "--format", "{{.Names}}"
            )
            if all(user in own_names for user in users):
                actions.append(
                    CleanupAction("network", network, argv=("docker", "network", "rm", network))
                )
        image = f"{project}-delta"
        if _docker_lines(run, "image", "ls", "-q", image):
            users = _docker_lines(
                run, "ps", "-a", "--filter", f"ancestor={image}", "--format", "{{.Names}}"
            )
            if all(user in own_names for user in users):
                actions.append(CleanupAction("image", image, argv=("docker", "image", "rm", image)))
    for stub in sorted(tmp_root.glob("gate-stub*")):
        actions.append(CleanupAction("stub", str(stub), path=stub))
    for staged in staged_inputs(build_dir, run):
        actions.append(CleanupAction("staged input", str(staged), path=staged))
    return actions


def apply_cleanup(
    actions: list[CleanupAction], run: Callable[..., subprocess.CompletedProcess]
) -> list[tuple[CleanupAction, str]]:
    failures: list[tuple[CleanupAction, str]] = []
    for action in actions:
        try:
            if action.argv:
                result = run(
                    list(action.argv),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                if result.returncode != 0:
                    error = (result.stderr or result.stdout or "").strip()
                    failures.append((action, error or f"exit {result.returncode}"))
            elif action.path is not None:
                if action.path.is_dir() and not action.path.is_symlink():
                    shutil.rmtree(action.path)
                else:
                    action.path.unlink()
        except subprocess.TimeoutExpired:
            failures.append((action, "timed out after 60 s"))
        except OSError as exc:
            failures.append((action, str(exc)))
    return failures


def _git_step(
    run: Callable[..., subprocess.CompletedProcess], build_dir: Path, step: str, *args: str
) -> None:
    try:
        result = run(
            ["git", "-C", str(build_dir), step, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"git {step} timed out after 30 s") from None
    except OSError as exc:
        raise RuntimeError(f"git {step} failed: {exc}") from None
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"git {step} failed: {detail}")


def write_cleanup_record(
    build_dir: Path,
    lines: list[str],
    rc: int,
    run: Callable[..., subprocess.CompletedProcess],
    now: datetime,
) -> None:
    record = build_dir / RUNS_DIR / "CLEANUP.md"
    record.parent.mkdir(parents=True, exist_ok=True)
    if not record.is_file():
        record.write_text("# Gate cleanups\n\n", encoding="utf-8")
    header = f"## {_utc(now).strftime('%Y-%m-%d %H:%M:%S')} UTC — exit {rc}"
    with open(record, "a", encoding="utf-8", newline="") as handle:
        handle.write(f"{header}\n\n" + "\n".join(lines) + "\n\n")
    _git_step(run, build_dir, "add", "--", str(record))
    _git_step(run, build_dir, "commit", "-q", "-m", f"gate: cleanup record (exit {rc})", "--", str(record))


def _git_status(build_dir: Path, run: Callable[..., subprocess.CompletedProcess]) -> str:
    try:
        result = run(
            ["git", "-C", str(build_dir), "status", "--short"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return "not clean (git status timed out after 30 s)"
    except OSError as exc:
        return f"not clean (git status failed: {exc})"
    if result.returncode != 0:
        return f"not clean (git status failed: {(result.stderr or '').strip()})"
    return "not clean" if (result.stdout or "").strip() else "clean"


def cmd_gate_cleanup(
    framework_root: Path,
    project: str,
    *,
    dry_run: bool = False,
    out: TextIO | None = None,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    tmp_root: Path = Path("/tmp"),
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> int:
    out = sys.stdout if out is None else out
    build_dir = _resolve_build(framework_root, project)
    containers = docker_container_mounts(run)
    actions = plan_cleanup(build_dir, containers, run, tmp_root)

    print(f"=== deltactl gate cleanup: {project}" + (" (dry run)" if dry_run else ""), file=out)
    if not actions:
        print("nothing to remove", file=out)
    for action in actions:
        marker = "[would remove]" if dry_run else "[remove]"
        print(f"{marker} {action.kind} {action.target}", file=out)
    if dry_run:
        return 0

    failures = apply_cleanup(actions, run)
    for action, error in failures:
        print(f"[FAILED] {action.kind} {action.target}: {error}", file=out)
    remaining = [c.name for c in own_subject_containers(build_dir, docker_container_mounts(run))]
    if remaining:
        print(f"[FAILED] subject containers remain: {', '.join(remaining)}", file=out)
    status = _git_status(build_dir, run)
    print(f"git status: {status}", file=out)

    failed_actions = {id(action) for action, _ in failures}
    removed = [action for action in actions if id(action) not in failed_actions]
    rc = 0 if not failures and not remaining and status == "clean" else 1
    print(
        f"=== cleanup: {len(removed)} removed, {len(failures)} failed" + (" — not clean" if rc else ""),
        file=out,
    )

    lines = [f"- {len(removed)} removed, {len(failures)} failed"]
    lines += [f"- removed {action.kind} `{action.target}`" for action in removed]
    lines += [f"- FAILED {action.kind} `{action.target}`: {error}" for action, error in failures]
    lines.append(f"- subject containers remaining: {', '.join(remaining) or 'none'}")
    lines.append(f"- git status: {status}")
    try:
        write_cleanup_record(build_dir, lines, rc, run, clock())
    except RuntimeError as exc:
        record = build_dir / RUNS_DIR / "CLEANUP.md"
        print(f"[FAILED] cleanup record {record} not committed: {exc}", file=out)
        return 1
    return rc
