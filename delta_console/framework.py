"""The boundary with the Directive Loop root. No factory Python is imported here."""

import asyncio
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

SCRIPTS: dict[str, str] = {
    "init": "modules/orchestrator/scripts/init.py",
    "plan": "modules/orchestrator/scripts/plan.py",
    "foreman": "modules/orchestrator/scripts/foreman.py",
    "check_carry": "modules/orchestrator/scripts/check_carry.py",
}


class FrameworkUnavailable(RuntimeError):
    """The framework could not be reached; `cli.main` exits 3 on it."""


SHELL_GUARD_VAR = "DELTA_SHELL_GUARD"
CLAUDE_LOGIN_VARS: tuple[str, ...] = ("CLAUDE_CODE_OAUTH_TOKEN",)

_OPTION_ROW = r"^  (?:-\w, )?{flag}(?![\w-])"
_PROBE_TIMEOUT = 120
_TAIL_CHARS = 2000
_CHUNK = 65536


def is_claude_session_var(name: str) -> bool:
    """Whether `name` belongs to a running Claude Code session; the user's login does not."""
    if name in CLAUDE_LOGIN_VARS:
        return False
    return name in ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT") or name.startswith("CLAUDE_CODE_")


def agent_env() -> dict[str, str]:
    """The environment without the shell guard and the Claude Code session variables."""
    return {
        name: value
        for name, value in os.environ.items()
        if name != SHELL_GUARD_VAR and not is_claude_session_var(name)
    }


def _framework_env() -> dict[str, str]:
    # The console's own virtualenv must not be the one a child Poetry or pip picks up.
    env = agent_env()
    env.pop("VIRTUAL_ENV", None)
    env.pop("POETRY_ACTIVE", None)
    return env


def _factory_env(root: Path) -> dict[str, str]:
    # The factory's scripts read this variable first: the shell's value must never reach them.
    return {**_framework_env(), "DELTA_FRAMEWORK_ROOT": str(root.resolve())}


def resolve_script(root: Path, key: str) -> Path:
    script = root / SCRIPTS[key]
    if not script.exists():
        raise FrameworkUnavailable(f"framework script not found: {script}")
    return script


def _probe(root: Path, key: str) -> tuple[Path, str]:
    """Run the script's `--help` once; return the script and the help it printed."""
    script = resolve_script(root, key)
    try:
        result = subprocess.run(
            ["poetry", "run", "python", str(script), "--help"],
            cwd=root,
            env=_factory_env(root),
            timeout=_PROBE_TIMEOUT,
            capture_output=True,  # bytes: a byte that is not UTF-8 must not raise here
        )
    except FileNotFoundError:
        raise FrameworkUnavailable("poetry not found on PATH") from None
    except subprocess.TimeoutExpired:
        raise FrameworkUnavailable(
            "framework environment unresponsive — try `poetry install`"
        ) from None
    if result.returncode != 0:
        tail = result.stderr.decode(errors="replace").strip()[-_TAIL_CHARS:]
        raise FrameworkUnavailable(
            f"{script.name} --help exited {result.returncode} — try `poetry install`:\n{tail}"
        )
    return script, result.stdout.decode(errors="replace")


def preflight(root: Path, key: str) -> Path:
    return _probe(root, key)[0]


def script_build_flag(help_text: str, script_name: str) -> str:
    """The option `help_text` declares for naming a build: `--build`, else `--project`."""
    for flag in ("--build", "--project"):
        if re.search(_OPTION_ROW.format(flag=re.escape(flag)), help_text, re.MULTILINE):
            return flag
    raise FrameworkUnavailable(
        f"{script_name} takes its build by neither --build nor --project (read from its --help)"
    )


def preflight_flag(root: Path, key: str) -> str:
    script, help_text = _probe(root, key)
    return script_build_flag(help_text, script.name)


async def _stream(
    argv: list[str],
    cwd: Path,
    env: dict[str, str],
    on_line: Callable[[str], None],
    *,
    devnull_stdin: bool = False,
) -> int:
    """Run `argv`, pass each `\\n`-ended line of stdout and stderr to `on_line`, return the code."""
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.DEVNULL if devnull_stdin else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        # Split here: the StreamReader's line reading raises on a line past its 64 KiB limit.
        pending = bytearray()
        while chunk := await process.stdout.read(_CHUNK):
            first, *rest = chunk.split(b"\n")
            pending += first
            for part in rest:
                # A newline byte is never inside a UTF-8 sequence, so a whole line decodes alone.
                on_line(pending.decode(errors="replace"))
                pending = bytearray(part)
        if pending:
            on_line(pending.decode(errors="replace"))
        return await process.wait()
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass  # it ended on its own; wait() still reaps it
            await process.wait()


async def run_script(
    root: Path, key: str, script_args: list[str], on_line: Callable[[str], None]
) -> int:
    script = resolve_script(root, key)
    return await _stream(
        ["poetry", "run", "python", str(script), *script_args],
        root,
        _factory_env(root),
        on_line,
        devnull_stdin=False,
    )


async def compose_up(target_dir: Path, on_line: Callable[[str], None]) -> int:
    """Bring the target's runtime up; a runtime already up is exit 0."""
    # Compose reads the process environment before the target's .env: the override is what
    # keeps an ambient HOST_PROJECT_ROOT from mounting another tree.
    env = {**_framework_env(), "HOST_PROJECT_ROOT": str(target_dir.resolve())}
    try:
        return await _stream(
            ["docker", "compose", "up", "-d", "--build"],
            target_dir,
            env,
            on_line,
            devnull_stdin=False,
        )
    except FileNotFoundError:
        raise FrameworkUnavailable(
            "docker not found on PATH — cannot start the target runtime"
        ) from None


async def host_install(target_dir: Path, on_line: Callable[[str], None]) -> int:
    try:
        return await _stream(
            ["poetry", "install", "--no-interaction"],
            target_dir,
            _framework_env(),
            on_line,
            devnull_stdin=True,
        )
    except FileNotFoundError:
        raise FrameworkUnavailable(
            "poetry not found on PATH — cannot install the target's host environment"
        ) from None


def host_direct(target_dir: Path) -> bool:
    """Whether the target runs on the host: it has no compose file."""
    return not (target_dir / "docker-compose.yml").exists()


async def venv_install(target_dir: Path, on_line: Callable[[str], None]) -> int:
    """Create `.venv` in the target and install it editable; stop at the first failure."""
    code = await _stream(
        [sys.executable, "-m", "venv", ".venv"],
        target_dir,
        _framework_env(),
        on_line,
        devnull_stdin=True,
    )
    if code != 0:
        return code
    return await _stream(
        [str(target_dir / ".venv" / "bin" / "pip"), "install", "-e", ".[dev]"],
        target_dir,
        _framework_env(),
        on_line,
        devnull_stdin=True,
    )
