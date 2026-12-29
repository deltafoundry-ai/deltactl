"""The Operator's gate: run the gate scripts, report on them, audit the host and clean up after.

`cli.main` reports the `RuntimeError`, `ValueError` and `FileNotFoundError` raised here.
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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TextIO

from delta_console.build_records import planned_stems, satellite_gate_report, satellite_root
from delta_console.framework import SHELL_GUARD_VAR, _framework_env, is_claude_session_var
from delta_console.layout import LayoutResult, check_layout
from delta_console.seed import check_carried

GATE_SCRIPT_RE = re.compile(r"^verify_sd(?P<num>\d+)(?P<suffix>[a-z]?)_[a-z0-9_]+\.py$")
RUNS_DIR = Path(".ai") / "reports" / "gate_runs"
RUNS_INDEX = "RUNS.md"
RUN_LOCK = "RUNNING"
ARCHIVE_DIR = ".gate-archive"
GATE_STRIPPED_VARS = ("PYENV_VERSION", "PYENV_DIR")
OPERATOR_RUN_VAR = "DELTA_GATE_OPERATOR"
PREFLIGHT_ENV_KEYS = ("GOOGLE_API_KEY", "HOST_PROJECT_ROOT")
PREFLIGHT_TOOLS = ("claude", "poetry", "git", "docker")
HOST_DIRECT_TOOLS = ("claude", "git")
GATE_NETWORK_HEADROOM = 8
_COMPOSE_NAME_RE = re.compile(r"""^name:\s*["']?([^"'\s#]+)""", re.MULTILINE)
_LATER_COLUMNS = ("script sha256", "mode")

_RUNS_HEADER = (
    "| started (UTC) | script | attempt | outcome | duration | log | archive | script sha256 "
    "| mode |\n|---|---|---|---|---|---|---|---|---|\n"
)
_STARTED_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_FOREIGN_MOUNT_RE = re.compile(r"/data/[^/]+/data/[^/]+/modules$")
_INSPECT_FORMAT = "\t".join(
    (
        "{{.Name}}",
        "{{.State.Status}}",
        '{{range .Mounts}}{{if eq .Destination "/app/modules"}}{{.Source}}{{end}}{{end}}',
        '{{index .Config.Labels "com.docker.compose.project"}}',
    )
)


@dataclass(frozen=True)
class GateScript:
    path: Path
    num: int
    suffix: str
    stem: str = ""  # the planned stem of a satellite's script; empty for a factory script

    @property
    def sd_id(self) -> str:
        return self.stem or f"SD{self.num:02d}{self.suffix}"

    @property
    def report_name(self) -> str:
        return f"GATE_{self.sd_id}_OPERATOR_PASS.md"


@dataclass(frozen=True)
class PreflightCheck:
    name: str
    status: str  # "PASS", "FAIL" or "STOP"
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


# --- Discovery and selection ---------------------------------------------------------------------


def snake_case(stem: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", stem).lower()


def satellite_of(build_dir: Path) -> Path | None:
    return satellite_root(build_dir)


def host_direct_satellite(build_dir: Path) -> bool:
    return satellite_of(build_dir) is not None and not (build_dir / "docker-compose.yml").exists()


def _subdirectories(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(path for path in directory.iterdir() if path.is_dir())


def _subject_dirs(build_dir: Path) -> list[Path]:
    return [path for path in _subdirectories(build_dir / "data") if path.name != ARCHIVE_DIR]


def _compose_files(build_dir: Path) -> list[Path]:
    """The compose file of each gate subject, in `data/` and in every archived run."""
    subjects = _subject_dirs(build_dir)
    for run_dir in _subdirectories(build_dir / "data" / ARCHIVE_DIR):
        subjects += _subdirectories(run_dir)
    files = (subject / "docker-compose.yml" for subject in subjects)
    return [path for path in files if path.is_file()]


def uses_docker(build_dir: Path) -> bool:
    return not host_direct_satellite(build_dir) or bool(_compose_files(build_dir))


def discover_gate_scripts(build_dir: Path) -> list[GateScript]:
    scripts = build_dir / "scripts"
    if satellite_of(build_dir) is not None:
        found = []
        for stem in planned_stems(build_dir):
            path = scripts / f"verify_{snake_case(stem)}.py"
            if path.is_file():
                found.append(GateScript(path=path, num=0, suffix="", stem=stem))
        return found
    if not scripts.is_dir():
        return []
    found = []
    for path in scripts.iterdir():
        match = GATE_SCRIPT_RE.match(path.name)
        if match and path.is_file():
            found.append(GateScript(path=path, num=int(match["num"]), suffix=match["suffix"]))
    return sorted(found, key=lambda s: (s.num, s.suffix, s.path.name))


def select_gate_scripts(
    scripts: list[GateScript], directives: list[str] | None
) -> list[GateScript]:
    if not directives:
        return scripts
    satellite = any(script.stem for script in scripts)
    selected: list[GateScript] = []
    for directive in directives:
        if satellite:
            wanted = directive.lower()
            matches = [
                s for s in scripts if wanted in (s.stem.lower(), snake_case(s.stem).lower())
            ]
        else:
            spelled = re.sub(r"[^a-z0-9]", "", directive.lower())
            match = re.match(r"^(?:sd)?0*(\d+)([a-z]?)$", spelled)
            matches = [
                s for s in scripts if match and (s.num, s.suffix) == (int(match[1]), match[2])
            ]
        if not matches:
            available = ", ".join(s.sd_id for s in scripts) or "none"
            raise ValueError(f"no gate script for {directive!r} (available: {available})")
        selected += [s for s in matches if s not in selected]
    return selected


def _script_pattern(build_dir: Path) -> str:
    if satellite_of(build_dir) is not None:
        return "scripts/verify_<snake_case stem>.py"
    return "scripts/verify_sd*.py"


def stripped_calling_session(environ: Mapping[str, str] | None = None) -> list[str]:
    """The names, never the values, of the calling session's variables a gate child does not get."""
    environ = os.environ if environ is None else environ
    return sorted(
        name for name in environ if name == SHELL_GUARD_VAR or is_claude_session_var(name)
    )


# --- Archiving and the run lock ------------------------------------------------------------------


def docker_container_names() -> list[str]:
    try:
        result = subprocess.run(
            ["docker", "ps", "--format", "{{.Names}}"],
            stdin=subprocess.DEVNULL,
            timeout=30,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        return []
    if result.returncode != 0:
        raise RuntimeError(f"docker ps failed: {result.stderr.strip()}")
    return result.stdout.split()


def archive_subjects(
    build_dir: Path, label: str, running: Callable[[], list[str]] = docker_container_names
) -> Path | None:
    """Move every subject directory of `data/` into the archive `label`; files stay."""
    subjects = _subject_dirs(build_dir)
    if not subjects:
        return None  # before the daemon is asked: a gate with nothing to move needs none
    if uses_docker(build_dir):
        names = set(running())
        for subject in subjects:
            if f"{subject.name}-delta-1" in names:
                raise RuntimeError(
                    f"subject container {subject.name}-delta-1 is running: nothing archived "
                    "(stop it, or run deltactl gate cleanup)"
                )
    destination = build_dir / "data" / ARCHIVE_DIR / label
    if destination.exists():
        raise RuntimeError(f"archive {destination} already exists: nothing archived")
    destination.mkdir(parents=True)
    for subject in subjects:
        subject.rename(destination / subject.name)
    return destination


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (ProcessLookupError, OverflowError):
        return False
    return True


def acquire_run_lock(
    build_dir: Path,
    *,
    alive: Callable[[int], bool] | None = None,
    out: TextIO | None = None,
) -> Path:
    """Take the build's one gate-run lock, or raise `RuntimeError` while a live run holds it."""
    alive = alive or _pid_alive
    out = out or sys.stdout
    lock = build_dir / RUNS_DIR / RUN_LOCK
    lock.parent.mkdir(parents=True, exist_ok=True)
    mine = f"{os.getpid()}\n"
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        pass
    else:
        with os.fdopen(descriptor, "w") as handle:
            handle.write(mine)
        return lock

    held = lock.read_text(errors="replace").strip()
    pid = int(held) if held.isascii() and held.isdigit() else 0
    if pid:
        if alive(pid):
            raise RuntimeError(f"a gate run of this build is live (pid {pid}, {lock})")
        reason = f"pid {pid} not running"
    else:
        reason = "no pid held"
    print(f"[deltactl gate] stale lock {lock} ({reason}): taken over", file=out)
    lock.write_text(mine)
    return lock


def release_run_lock(lock: Path) -> None:
    """Remove the lock if this process holds it, and the directories it leaves empty."""
    try:
        if lock.read_text(errors="replace").strip() != str(os.getpid()):
            return
        lock.unlink()
    except FileNotFoundError:
        return
    directory = lock.parent
    for _ in RUNS_DIR.parts:
        try:
            directory.rmdir()
        except OSError:  # not empty
            return
        directory = directory.parent


# --- Running a gate script -----------------------------------------------------------------------


def run_gate_script(
    script: GateScript,
    build_dir: Path,
    log_path: Path,
    *,
    python: str | None = None,
    out: TextIO | None = None,
    framework_root: Path | None = None,
) -> int | None:
    """Run one gate script, teeing its output; its exit code, or None when interrupted."""
    out = out or sys.stdout
    env = {k: v for k, v in _framework_env().items() if k not in GATE_STRIPPED_VARS}
    env["PYTHONUNBUFFERED"] = "1"
    env["HOST_PROJECT_ROOT"] = str(build_dir.resolve())
    # A satellite's script drives the factory; a factory's script drives its own build.
    env["DELTA_FRAMEWORK_ROOT"] = str((framework_root if script.stem else build_dir).resolve())
    argv = [python or sys.executable, str(script.path.relative_to(build_dir))]

    log_path.parent.mkdir(parents=True, exist_ok=True)
    # "x": a log is never overwritten. newline="": the child's line endings are kept.
    with log_path.open("x", encoding="utf-8", newline="") as log:

        def tee(text: str) -> None:
            for stream in (out, log):
                stream.write(text)
                stream.flush()

        stripped = ", ".join(stripped_calling_session()) or "none"
        tee(f"[deltactl gate] calling-session variables stripped: {stripped}\n")
        process = subprocess.Popen(
            argv,
            cwd=build_dir,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        try:
            for raw in process.stdout:
                tee(raw.decode(errors="replace"))
            return process.wait()
        except KeyboardInterrupt:
            # The child got the same SIGINT: give it time to clean up, then kill it.
            try:
                process.wait(timeout=30)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                process.kill()
                process.wait()
            tee(f"\n[deltactl gate] interrupted: {script.path.name} did not finish\n")
            return None
        finally:
            if process.returncode is None:
                process.kill()
                process.wait()
            process.stdout.close()


# --- The run index -------------------------------------------------------------------------------


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().removeprefix("|").removesuffix("|").split("|")]


def _run_rows(build_dir: Path) -> list[list[str]]:
    """The cells of each row of `RUNS.md`, in file order; older rows hold fewer cells."""
    index = build_dir / RUNS_DIR / RUNS_INDEX
    if not index.is_file():
        return []
    lines = index.read_text(encoding="utf-8", errors="replace").split("\n")
    rows = (_cells(line) for line in lines if line.startswith("|"))
    return [cells for cells in rows if len(cells) >= 7 and cells[1].startswith("`")]


def _rows_of(rows: list[list[str]], script: GateScript) -> list[list[str]]:
    return [cells for cells in rows if cells[1] == f"`{script.path.name}`"]


def _with_header(text: str) -> str:
    """`text` under a header naming every column. No row is changed."""
    lines = text.split("\n")
    for number, line in enumerate(lines):
        if line.startswith("|") and _cells(line)[0] == "started (UTC)":
            break
    else:
        return _RUNS_HEADER + text
    missing = [column for column in _LATER_COLUMNS if column not in _cells(lines[number])]
    if not missing:
        return text
    lines[number] = lines[number].rstrip() + "".join(f" {column} |" for column in missing)
    if number + 1 < len(lines) and lines[number + 1].startswith("|-"):
        lines[number + 1] = lines[number + 1].rstrip() + "---|" * len(missing)
    return "\n".join(lines)


def _append_run_row(build_dir: Path, row: str) -> None:
    index = build_dir / RUNS_DIR / RUNS_INDEX
    index.parent.mkdir(parents=True, exist_ok=True)
    # Bytes, not text mode: the rows already there must survive byte for byte.
    old = index.read_bytes().decode("utf-8", "surrogateescape") if index.exists() else ""
    new = _with_header(old)
    if new != old:
        index.write_bytes(new.encode("utf-8", "surrogateescape"))
    with index.open("ab") as handle:
        handle.write((("" if new.endswith("\n") else "\n") + row).encode("utf-8"))


def operator_run_ended(build_dir: Path, stem: str) -> datetime | None:
    """When the newest `operator` run of the stem's script ended, or None."""
    name = f"`verify_{snake_case(stem)}.py`"
    newest: tuple[datetime, datetime] | None = None
    for cells in _run_rows(build_dir):
        if len(cells) < 9 or cells[1] != name or cells[8] != "operator":
            continue
        duration = cells[4]
        if not duration.endswith("s"):
            continue
        try:
            start = datetime.strptime(cells[0], _STARTED_FORMAT).replace(tzinfo=timezone.utc)
            end = start + timedelta(seconds=float(duration[:-1]))
        except (ValueError, OverflowError):
            continue
        if newest is None or start > newest[0]:
            newest = (start, end)
    return None if newest is None else newest[1]


# --- `gate run` and `gate status` ----------------------------------------------------------------


def _build_dir(framework_root: Path, project: str) -> Path:
    build_dir = framework_root.resolve() / "data" / project
    if not build_dir.is_dir():
        raise FileNotFoundError(f"no build {project}: {build_dir} is not a directory")
    return build_dir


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
    out = out or sys.stdout
    print(f"=== deltactl gate run: {project}", file=out)
    framework_root = framework_root.resolve()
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
            )
        elif checked.violations:
            for violation in checked.violations:
                print(f"[deltactl gate] layout: {violation}", file=out)
            print(
                f"[deltactl gate] FAILED layout check: {len(checked.violations)} violation(s); "
                "no gate script run",
                file=out,
            )
            return 1
        else:
            print(
                f"[deltactl gate] layout: {len(checked.directives)} directive(s), "
                f"{checked.owned} owned path(s) from {checked.source}: clean",
                file=out,
            )
        total, changes = carried(build_dir)
        if total == 0:
            print("[deltactl gate] carried: not a seeded build; nothing checked", file=out)
        elif not changes:
            print(
                f"[deltactl gate] carried: {total} carried path(s) unchanged since the seed",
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
        runs_dir = build_dir / RUNS_DIR
        summary: list[str] = []
        codes: list[int | None] = []
        for script in selected:
            now = clock()
            base = stamp = now.strftime("%Y%m%dT%H%M%SZ")
            suffix = 1
            while (runs_dir / f"{script.path.stem}_{stamp}.log").exists() or (
                build_dir / "data" / ARCHIVE_DIR / f"{stamp}_{script.path.stem}"
            ).exists():
                suffix += 1
                stamp = f"{base}-{suffix}"
            log_path = runs_dir / f"{script.path.stem}_{stamp}.log"
            attempt = len(_rows_of(_run_rows(build_dir), script)) + 1
            archived = None
            if archive:
                label = f"{stamp}_{script.path.stem}"
                archived = archive_subjects(build_dir, label, running=running)
            digest = hashlib.sha256(script.path.read_bytes()).hexdigest()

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
            duration = f"{time.monotonic() - began:.1f}s"

            outcome = "interrupted" if code is None else f"exit {code}"
            archive_cell = "—" if archived is None else f"`{archived.name}`"
            mode = "operator" if os.environ.get(OPERATOR_RUN_VAR) == "1" else "—"
            _append_run_row(
                build_dir,
                f"| {now.strftime(_STARTED_FORMAT)} | `{script.path.name}` | {attempt} "
                f"| {outcome} | {duration} | `{log_path.name}` | {archive_cell} "
                f"| `{digest}` | {mode} |\n",
            )
            summary.append(f"{script.path.name}: attempt {attempt}, {outcome}, {duration}")
            codes.append(code)
            if code is None:
                break

        for line in summary:
            print(line, file=out)
        for script in selected[len(codes) :]:
            print(f"{script.path.name}: not run", file=out)
        if None in codes:
            return 130
        return 0 if all(code == 0 for code in codes) else 1
    finally:
        release_run_lock(lock)


def cmd_gate_status(framework_root: Path, project: str, *, out: TextIO | None = None) -> int:
    out = out or sys.stdout
    print(f"=== deltactl gate status: {project}", file=out)
    build_dir = _build_dir(framework_root, project)
    satellite = satellite_of(build_dir)
    scripts = discover_gate_scripts(build_dir)
    if not scripts:
        print(f"no gate scripts ({_script_pattern(build_dir)}) in {project}", file=out)
        return 0
    rows = _run_rows(build_dir)
    for script in scripts:
        runs = _rows_of(rows, script)
        last = f"{runs[-1][0]} attempt {runs[-1][2]} {runs[-1][3]}" if runs else "never run"
        if satellite is None:
            report = build_dir / ".ai" / "reports" / script.report_name
        else:
            report = satellite_gate_report(satellite, script.stem, project)
        print(
            f"{script.sd_id} {script.path.name}: runs: {len(runs)}, last: {last}, "
            f"report: {'yes' if report.is_file() else 'MISSING'}",
            file=out,
        )
    return 0


# --- Docker listings -----------------------------------------------------------------------------


def _docker(
    run: Callable[..., subprocess.CompletedProcess], argv: list[str], timeout: int
) -> subprocess.CompletedProcess:
    return run(
        argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout
    )


def _docker_lines(run: Callable[..., subprocess.CompletedProcess], *args: str) -> list[str]:
    """The non-blank lines of one docker listing; a failed listing is never read as empty."""
    result = _docker(run, ["docker", *args], 30)
    if result.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args)} failed: {result.stderr.strip()}")
    return [line for line in result.stdout.split("\n") if line.strip()]


def docker_container_mounts(
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> list[ContainerMount]:
    """Every container, running or not, with its `/app/modules` source and compose project."""
    ids = _docker_lines(run, "ps", "-aq")
    if not ids:
        return []
    result = _docker(run, ["docker", "inspect", "--format", _INSPECT_FORMAT, *ids], 60)
    if result.returncode != 0:
        raise RuntimeError(f"docker inspect failed: {result.stderr.strip()}")
    mounts = []
    for line in result.stdout.split("\n"):
        if not line:
            continue
        # On tabs only: an empty mount source is a field.
        name, state, source, project = line.split("\t")
        mounts.append(ContainerMount(name.removeprefix("/"), state, source, project))
    return mounts


def own_subject_containers(
    build_dir: Path, containers: list[ContainerMount]
) -> list[ContainerMount]:
    prefix = str(build_dir.resolve() / "data") + "/"
    return [c for c in containers if c.modules_source.startswith(prefix)]


# --- `gate preflight` ----------------------------------------------------------------------------


def read_env_file(path: Path) -> dict[str, str]:
    """The `KEY=value` lines of a `.env`: quotes removed, the last of a repeated key kept."""
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        value = value.strip()
        quoted = re.match(r"""^(["'])(.*?)\1""", value)
        values[key.strip()] = quoted[2] if quoted else re.split(r"\s+#", value)[0]
    return values


def _check_env_file(build_dir: Path) -> PreflightCheck:
    """Names keys only: no value of the file, and no other tree's path, is ever reported."""

    def stop(detail: str) -> PreflightCheck:
        remedy = f"the operator sets {' and '.join(PREFLIGHT_ENV_KEYS)} in {build_dir / '.env'}"
        return PreflightCheck(".env", "STOP", detail, remedy)

    path = build_dir / ".env"
    if not path.is_file():
        return stop("missing")
    try:
        values = read_env_file(path)
    except OSError:
        return stop("cannot be read")
    unset = [key for key in PREFLIGHT_ENV_KEYS if not values.get(key)]
    if unset:
        return stop(f"unset or empty: {', '.join(unset)}")
    if values["HOST_PROJECT_ROOT"] != str(build_dir.resolve()):
        return stop("HOST_PROJECT_ROOT is not this build's root")
    return PreflightCheck(".env", "PASS", f"{', '.join(PREFLIGHT_ENV_KEYS)} set")


def _check_shell(build_dir: Path, environ: Mapping[str, str]) -> PreflightCheck:
    exported = environ.get("HOST_PROJECT_ROOT")
    if exported is not None and exported != str(build_dir.resolve()):
        return PreflightCheck(
            "shell",
            "FAIL",
            "HOST_PROJECT_ROOT is exported and is not this build's root",
            "unset HOST_PROJECT_ROOT",
        )
    return PreflightCheck("shell", "PASS", "HOST_PROJECT_ROOT names no other tree")


def _check_tools(build_dir: Path, which: Callable[[str], str | None]) -> PreflightCheck:
    tools = HOST_DIRECT_TOOLS if host_direct_satellite(build_dir) else PREFLIGHT_TOOLS
    missing = [tool for tool in tools if which(tool) is None]
    if missing:
        return PreflightCheck(
            "tools",
            "STOP",
            f"not on PATH: {', '.join(missing)}",
            "the operator installs them",
        )
    return PreflightCheck("tools", "PASS", ", ".join(tools))


def _check_venv_files(build_dir: Path) -> PreflightCheck:
    programs = [build_dir / ".venv" / "bin" / name for name in ("python", "pytest")]
    if all(path.is_file() and os.access(path, os.X_OK) for path in programs):
        return PreflightCheck("host venv", "PASS", ".venv")
    return PreflightCheck(
        "host venv",
        "FAIL",
        ".venv/bin/python and .venv/bin/pytest are not both executable",
        "python3 -m venv .venv && .venv/bin/pip install -e '.[dev]' (from the build root)",
    )


def _check_poetry_env(
    build_dir: Path, run: Callable[..., subprocess.CompletedProcess]
) -> PreflightCheck:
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
    except (OSError, subprocess.SubprocessError) as exc:
        problem = str(exc)
    else:
        path = result.stdout.strip()
        if result.returncode != 0:
            problem = f"poetry env info -p exited {result.returncode}"
        elif not path or not Path(path).is_dir():  # Path("") is the cwd
            problem = "poetry env info -p names no environment"
        else:
            return PreflightCheck("host venv", "PASS", path)
    return PreflightCheck("host venv", "FAIL", problem, "poetry install (from the build root)")


def _check_runtime(
    build_dir: Path, project: str, containers: list[ContainerMount]
) -> PreflightCheck:
    name = f"{project}-delta-1"
    modules = str(build_dir.resolve() / "modules")
    found = next((c for c in containers if c.name == name), None)
    if found is None:
        problem = f"{name} does not exist"
    elif found.state != "running":
        problem = f"{name} is {found.state}"
    elif found.modules_source != modules:
        problem = f"{name} does not mount {modules} at /app/modules"
    else:
        return PreflightCheck("runtime", "PASS", f"{name} is running")
    return PreflightCheck(
        "runtime", "FAIL", problem, "docker compose up -d --build (from the build root)"
    )


def _check_own_subjects(
    build_dir: Path, project: str, containers: list[ContainerMount]
) -> PreflightCheck:
    own = own_subject_containers(build_dir, containers)
    if not own:
        return PreflightCheck("own subjects", "PASS", "none")
    return PreflightCheck(
        "own subjects",
        "FAIL",
        ", ".join(c.name for c in own),
        f"deltactl gate cleanup --build {project}",
    )


def _check_foreign_subjects(build_dir: Path, containers: list[ContainerMount]) -> PreflightCheck:
    own = own_subject_containers(build_dir, containers)
    foreign = [
        c for c in containers if c not in own and _FOREIGN_MOUNT_RE.search(c.modules_source)
    ]
    if not foreign:
        return PreflightCheck("foreign subjects", "PASS", "none")
    return PreflightCheck(
        "foreign subjects",
        "STOP",
        ", ".join(c.name for c in foreign),
        "the operator cleans them up from their own build "
        "(deltactl gate cleanup --build <that build>)",
    )


def check_network_headroom(
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    *,
    needed: int = GATE_NETWORK_HEADROOM,
    tag: str | None = None,
) -> PreflightCheck:
    """Create `needed` probe networks and remove every one created."""
    tag = tag or f"delta-preflight-{os.getpid()}"
    created: list[str] = []
    refused = ""
    unfinished = None
    unremoved = ""
    try:
        for i in range(needed):
            name = f"{tag}-{i}"
            try:
                result = _docker(
                    run, ["docker", "network", "create", "--driver", "bridge", name], 30
                )
            except subprocess.TimeoutExpired as exc:
                unfinished = (name, exc)
                break
            except OSError as exc:
                refused = str(exc)
                break
            if result.returncode != 0:
                refused = result.stderr.strip()
                break
            created.append(name)
    finally:
        if created:
            try:
                result = _docker(run, ["docker", "network", "rm", *created], 60)
            except (OSError, subprocess.TimeoutExpired) as exc:
                unremoved = str(exc)
            else:
                if result.returncode != 0:
                    unremoved = result.stderr.strip() or f"exit {result.returncode}"

    if unremoved:
        names = " ".join(created)
        return PreflightCheck(
            "networks",
            "STOP",
            f"probe networks may remain: {names} ({unremoved})",
            f"docker network rm {names}",
        )
    if unfinished:
        name, timeout = unfinished
        return PreflightCheck(
            "networks",
            "STOP",
            f"probe network {name} may remain: its create did not finish ({timeout})",
            f"docker network rm {name}",
        )
    if len(created) < needed:
        return PreflightCheck(
            "networks",
            "STOP",
            f"{len(created)}/{needed} probe networks created: {refused}",
            "the operator runs deltactl reap, then deltactl reap --yes",
        )
    return PreflightCheck("networks", "PASS", f"{needed}/{needed} probe networks created")


def _check_stubs(project: str, tmp_root: Path) -> PreflightCheck:
    stubs = sorted(tmp_root.glob("gate-stub*"))
    if not stubs:
        return PreflightCheck("stubs", "PASS", "none")
    return PreflightCheck(
        "stubs",
        "FAIL",
        ", ".join(str(path) for path in stubs),
        f"deltactl gate cleanup --build {project}",
    )


def _docker_checks(
    build_dir: Path,
    project: str,
    which: Callable[[str], str | None],
    run: Callable[..., subprocess.CompletedProcess],
) -> list[PreflightCheck]:
    """The four daemon checks, or the one `docker` STOP that replaces them."""

    def stop(detail: str) -> list[PreflightCheck]:
        return [PreflightCheck("docker", "STOP", detail, "the operator starts or installs docker")]

    if which("docker") is None:
        return stop("not on PATH")
    try:
        containers = docker_container_mounts(run)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        return stop(str(exc))
    return [
        _check_runtime(build_dir, project, containers),
        _check_own_subjects(build_dir, project, containers),
        _check_foreign_subjects(build_dir, containers),
        check_network_headroom(run),
    ]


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
    """Audit what a gate run needs. Names each remedy and applies none."""
    out = out or sys.stdout
    print(f"=== deltactl gate preflight: {project}", file=out)
    build_dir = _build_dir(framework_root, project)
    environ = os.environ if environ is None else environ
    counts = {"PASS": 0, "FAIL": 0, "STOP": 0}

    def report(check: PreflightCheck) -> None:
        counts[check.status] += 1
        print(f"[{check.status}] {check.name} {check.detail}", file=out)
        if check.status != "PASS":
            print(f"    remedy: {check.remedy}", file=out)

    satellite = satellite_of(build_dir) is not None
    report(_check_env_file(build_dir))
    report(_check_shell(build_dir, environ))
    report(_check_tools(build_dir, which))
    if satellite:
        report(_check_venv_files(build_dir))
    else:
        report(_check_poetry_env(build_dir, run))
        for check in _docker_checks(build_dir, project, which, run):
            report(check)
    report(_check_stubs(project, tmp_root))

    print(f"=== preflight: {counts['FAIL']} FAIL, {counts['STOP']} STOP", file=out)
    return 0 if counts["FAIL"] == counts["STOP"] == 0 else 1


# --- `gate cleanup` ------------------------------------------------------------------------------


def subject_projects(build_dir: Path) -> list[str]:
    """The compose project of every gate subject, archived ones included."""
    names = set()
    for compose in _compose_files(build_dir):
        match = _COMPOSE_NAME_RE.search(compose.read_text(encoding="utf-8", errors="replace"))
        if match:
            names.add(match[1])
    return sorted(names)


def _git(
    build_dir: Path, run: Callable[..., subprocess.CompletedProcess], *args: str
) -> subprocess.CompletedProcess:
    return run(
        ["git", "-C", str(build_dir), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="surrogateescape",  # a file name need not be UTF-8
        timeout=30,
    )


def staged_inputs(
    build_dir: Path, run: Callable[..., subprocess.CompletedProcess] = subprocess.run
) -> list[Path]:
    """The untracked, non-empty files of `data/` that copy a tracked file."""
    result = _git(build_dir, run, "ls-files", "-z")
    if result.returncode != 0:
        raise RuntimeError(f"git ls-files failed in {build_dir}: {result.stderr.strip()}")
    tracked = {name for name in result.stdout.split("\0") if name}
    data = build_dir / "data"
    if not data.is_dir():
        return []
    originals = [path for path in (build_dir / name for name in sorted(tracked)) if path.is_file()]
    staged = []
    for path in sorted(data.iterdir()):
        if path.name == "threads.db" or path.is_symlink() or not path.is_file():
            continue
        size = path.stat().st_size
        if size == 0 or f"data/{path.name}" in tracked:
            continue
        content = path.read_bytes()
        if any(o.stat().st_size == size and o.read_bytes() == content for o in originals):
            staged.append(path)
    return staged


def plan_cleanup(
    build_dir: Path,
    containers: list[ContainerMount],
    run: Callable[..., subprocess.CompletedProcess],
    tmp_root: Path,
) -> list[CleanupAction]:
    """What a cleanup would remove, in the order it removes it. Removes nothing."""
    own = own_subject_containers(build_dir, containers)
    own_names = {c.name for c in own}

    def only_own_use(filter_: str) -> bool:
        users = _docker_lines(run, "ps", "-a", "--filter", filter_, "--format", "{{.Names}}")
        return all(user in own_names for user in users)

    actions = [CleanupAction("container", c.name, ("docker", "rm", "-f", c.name)) for c in own]
    for project in sorted({*subject_projects(build_dir), *(c.project for c in own if c.project)}):
        label = f"label=com.docker.compose.project={project}"
        for network in _docker_lines(
            run, "network", "ls", "--filter", label, "--format", "{{.Name}}"
        ):
            if only_own_use(f"network={network}"):
                argv = ("docker", "network", "rm", network)
                actions.append(CleanupAction("network", network, argv))
        image = f"{project}-delta"
        if _docker_lines(run, "image", "ls", "-q", image) and only_own_use(f"ancestor={image}"):
            actions.append(CleanupAction("image", image, ("docker", "image", "rm", image)))
    for stub in sorted(tmp_root.glob("gate-stub*")):
        actions.append(CleanupAction("stub", str(stub), path=stub))
    for path in staged_inputs(build_dir, run):
        actions.append(CleanupAction("staged input", str(path), path=path))
    return actions


def apply_cleanup(
    actions: list[CleanupAction], run: Callable[..., subprocess.CompletedProcess] = subprocess.run
) -> list[tuple[CleanupAction, str]]:
    """Run every action, past any failure; return `(action, error)` for each that failed."""
    failures = []
    for action in actions:
        try:
            if action.argv:
                result = _docker(run, list(action.argv), 60)
                if result.returncode != 0:
                    error = result.stderr.strip() or f"exit {result.returncode}"
                    failures.append((action, error))
            elif action.path.is_dir() and not action.path.is_symlink():
                shutil.rmtree(action.path)
            else:
                action.path.unlink()
        except subprocess.TimeoutExpired:
            failures.append((action, "timed out after 60 s"))
        except OSError as exc:
            failures.append((action, str(exc)))
    return failures


def _git_status(
    build_dir: Path, run: Callable[..., subprocess.CompletedProcess]
) -> tuple[bool, str]:
    """Whether the tree is clean, and why that could not be told."""
    try:
        result = _git(build_dir, run, "status", "--short")
    except subprocess.TimeoutExpired:
        return False, "git status timed out after 30 s"
    except OSError as exc:
        return False, f"git status failed: {exc}"
    if result.returncode != 0:
        return False, f"git status failed: {result.stderr.strip()}"
    return not result.stdout.strip(), ""


def _commit_record(
    build_dir: Path,
    section: str,
    code: int,
    run: Callable[..., subprocess.CompletedProcess],
) -> str:
    """Append `section` to `CLEANUP.md` and commit that file alone; return the error, or ""."""
    relative = RUNS_DIR / "CLEANUP.md"
    record = build_dir / relative
    try:
        record.parent.mkdir(parents=True, exist_ok=True)
        header = "" if record.exists() else "# Gate cleanups\n"
        with record.open("a", encoding="utf-8") as handle:
            handle.write(header + section)
    except OSError as exc:
        return str(exc)
    message = f"gate: cleanup record (exit {code})"
    steps = (
        ("add", "--", str(relative)),
        ("commit", "-q", "-m", message, "--", str(relative)),
    )
    for args in steps:
        try:
            result = _git(build_dir, run, *args)
        except subprocess.TimeoutExpired:
            return f"git {args[0]} timed out after 30 s"
        except OSError as exc:
            return f"git {args[0]} failed: {exc}"
        if result.returncode != 0:
            reason = result.stderr.strip() or result.stdout.strip()
            return f"git {args[0]} failed: {reason}"
    return ""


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
    """Remove what this build's gates left behind, and commit a record of it."""
    out = out or sys.stdout
    print(f"=== deltactl gate cleanup: {project}{' (dry run)' if dry_run else ''}", file=out)
    build_dir = _build_dir(framework_root, project)
    docker = uses_docker(build_dir)
    if not docker:
        print("no docker-compose.yml: a host-direct build, no docker command run", file=out)

    containers = docker_container_mounts(run) if docker else []
    actions = plan_cleanup(build_dir, containers, run, tmp_root)
    verb = "would remove" if dry_run else "remove"
    for action in actions:
        print(f"[{verb}] {action.kind} {action.target}", file=out)
    if not actions:
        print("nothing to remove", file=out)
    if dry_run:
        return 0

    failures = apply_cleanup(actions, run)
    for action, error in failures:
        print(f"[FAILED] {action.kind} {action.target}: {error}", file=out)
    remaining = []
    if docker:
        after = docker_container_mounts(run)
        remaining = [c.name for c in own_subject_containers(build_dir, after)]
    if remaining:
        print(f"[FAILED] subject containers remain: {', '.join(remaining)}", file=out)

    clean, why = _git_status(build_dir, run)
    status = f"git status: {'clean' if clean else 'not clean'}"
    print(status, file=out)

    failed = [action for action, _ in failures]
    removed = [action for action in actions if action not in failed]
    code = 0 if clean and not failures and not remaining else 1
    counts = f"{len(removed)} removed, {len(failures)} failed"
    left = (", ".join(remaining) or "none") if docker else "not listed (a host-direct build)"
    lines = [
        counts + (" — not clean" if code else ""),
        *(f"removed {a.kind} `{a.target}`" for a in removed),
        # One line each: docker's stderr may hold several.
        *(f"FAILED {a.kind} `{a.target}`: {' '.join(e.split())}" for a, e in failures),
        f"subject containers remaining: {left}",
        f"{status} ({' '.join(why.split())})" if why else status,
    ]
    stamp = clock().strftime("%Y-%m-%d %H:%M:%S")
    section = f"\n## {stamp} UTC — exit {code}\n\n" + "".join(f"- {line}\n" for line in lines)
    error = _commit_record(build_dir, section, code, run)

    # The summary is printed last so that a record left uncommitted marks it too.
    final = 1 if error else code
    print(f"=== cleanup: {counts}{' — not clean' if final else ''}", file=out)
    if error:
        record = build_dir / RUNS_DIR / "CLEANUP.md"
        print(f"[FAILED] cleanup record {record} not committed: {error}", file=out)
    return final
