"""The framework boundary (DeltaConsoleCore §4.2, §5.4).

The console's single seam into the factory: it imports no factory Python and reaches the factory
only by shelling its scripts through `poetry run`. Every spawn streams through one `_stream`
helper, which never orphans a child.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable

SCRIPTS: dict[str, str] = {
    "init": "modules/orchestrator/scripts/init.py",
    "plan": "modules/orchestrator/scripts/plan.py",
    "foreman": "modules/orchestrator/scripts/foreman.py",
    "check_carry": "modules/orchestrator/scripts/check_carry.py",
}


class FrameworkUnavailable(RuntimeError):
    """The factory or a host tool cannot be reached; `cli.main` maps it to exit code 3."""


SHELL_GUARD_VAR = "DELTA_SHELL_GUARD"

_CLAUDE_SESSION_VARS = frozenset({"CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT"})
_CLAUDE_SESSION_PREFIX = "CLAUDE_CODE_"

_PREFLIGHT_TIMEOUT = 120
_STDERR_TAIL_LINES = 20
_READ_CHUNK = 65536

_OPTION_ROW = r"^  (?:-\w, )?{flag}(?![\w-])"


# --------------------------------------------------------------------------------------------
# Environments (§5.4)
# --------------------------------------------------------------------------------------------


def is_claude_session_var(name: str) -> bool:
    """True for a Claude Code session variable: never one a child session should inherit."""
    return name in _CLAUDE_SESSION_VARS or name.startswith(_CLAUDE_SESSION_PREFIX)


def agent_env() -> dict:
    """`os.environ` without the shell guard and the Claude Code session variables."""
    return {
        name: value
        for name, value in os.environ.items()
        if name != SHELL_GUARD_VAR and not is_claude_session_var(name)
    }


def _framework_env() -> dict:
    """`agent_env()` without the console's own virtualenv, so nested `poetry run` resolves by cwd."""
    env = agent_env()
    env.pop("VIRTUAL_ENV", None)
    env.pop("POETRY_ACTIVE", None)
    return env


def _factory_env(root: Path) -> dict:
    """`_framework_env()` naming `root` as the factory root; the shell's ambient value never wins."""
    return {**_framework_env(), "DELTA_FRAMEWORK_ROOT": str(Path(root).resolve())}


# --------------------------------------------------------------------------------------------
# Script resolution and preflight
# --------------------------------------------------------------------------------------------


def resolve_script(root: Path, key: str) -> Path:
    """The factory script `key` names under `root`; FrameworkUnavailable when it is missing."""
    script = Path(root) / SCRIPTS[key]
    if not script.is_file():
        raise FrameworkUnavailable(f"factory script not found: {script}")
    return script


def _tail(data: bytes) -> str:
    lines = data.decode("utf-8", errors="replace").rstrip().splitlines()
    return "\n".join(lines[-_STDERR_TAIL_LINES:])


def _probe(root: Path, key: str) -> tuple[Path, str]:
    """Run `<script> --help` once in the factory env; return the script and its decoded stdout."""
    script = resolve_script(root, key)
    try:
        result = subprocess.run(
            ["poetry", "run", "python", str(script), "--help"],
            cwd=root,
            env=_factory_env(root),
            capture_output=True,
            timeout=_PREFLIGHT_TIMEOUT,
        )
    except FileNotFoundError as exc:
        raise FrameworkUnavailable("poetry not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise FrameworkUnavailable("factory env unresponsive — try `poetry install`") from exc
    if result.returncode != 0:
        raise FrameworkUnavailable(
            f"{script.name} --help exited {result.returncode} — try `poetry install`\n"
            f"{_tail(result.stderr or b'')}"
        )
    return script, (result.stdout or b"").decode("utf-8", errors="replace")


def preflight(root: Path, key: str) -> Path:
    """The factory script `key` names, once its `--help` runs in the factory env."""
    return _probe(root, key)[0]


def script_build_flag(help_text: str, script_name: str) -> str:
    """The flag a script takes its build by, read from its `--help` option rows."""
    for flag in ("--build", "--project"):
        if re.search(_OPTION_ROW.format(flag=re.escape(flag)), help_text, re.MULTILINE):
            return flag
    raise FrameworkUnavailable(
        f"{script_name} takes its build by neither --build nor --project (read from its --help)"
    )


def preflight_flag(root: Path, key: str) -> str:
    """The preflight and the script's build flag, from one `--help` run."""
    script, help_text = _probe(root, key)
    return script_build_flag(help_text, script.name)


# --------------------------------------------------------------------------------------------
# Streaming
# --------------------------------------------------------------------------------------------


async def _stream(
    argv: list[str],
    cwd: Path,
    env: dict,
    on_line: Callable[[str], None],
    *,
    devnull_stdin: bool = False,
) -> int:
    """Spawn `argv`, feed each output line (stderr merged) to `on_line`, return its exit code.

    Lines are split on `\\n` here, never by `StreamReader.readline`, so a line past the reader's
    64 KiB limit is still one line. A child still running when the stream ends early is killed
    and reaped.
    """
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL if devnull_stdin else None,
    )
    try:
        pending = b""
        while True:
            chunk = await process.stdout.read(_READ_CHUNK)
            if not chunk:
                break
            pending += chunk
            if b"\n" not in chunk:
                continue
            *lines, pending = pending.split(b"\n")
            for line in lines:
                on_line(line.decode("utf-8", errors="replace"))
        if pending:
            on_line(pending.decode("utf-8", errors="replace"))
        return await process.wait()
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()


# --------------------------------------------------------------------------------------------
# Execution wrappers
# --------------------------------------------------------------------------------------------


async def run_script(
    root: Path, key: str, script_args: list[str], on_line: Callable[[str], None]
) -> int:
    """Run a factory script through `poetry run` in the factory env; return its exit code."""
    script = resolve_script(root, key)
    return await _stream(
        ["poetry", "run", "python", str(script), *script_args],
        root,
        _factory_env(root),
        on_line,
    )


async def compose_up(target_dir: Path, on_line: Callable[[str], None]) -> int:
    """`docker compose up -d --build` in `target_dir`, its `HOST_PROJECT_ROOT` pinned to it."""
    env = {**_framework_env(), "HOST_PROJECT_ROOT": str(Path(target_dir).resolve())}
    try:
        return await _stream(["docker", "compose", "up", "-d", "--build"], target_dir, env, on_line)
    except FileNotFoundError as exc:
        raise FrameworkUnavailable("docker not found on PATH — cannot start the target runtime") from exc


async def host_install(target_dir: Path, on_line: Callable[[str], None]) -> int:
    """`poetry install --no-interaction` in `target_dir`, never in the console's virtualenv."""
    try:
        return await _stream(
            ["poetry", "install", "--no-interaction"],
            target_dir,
            _framework_env(),
            on_line,
            devnull_stdin=True,
        )
    except FileNotFoundError as exc:
        raise FrameworkUnavailable(
            "poetry not found on PATH — cannot install the target's host environment"
        ) from exc


def host_direct(target_dir: Path) -> bool:
    """True for a target with no `docker-compose.yml`: it runs on the host."""
    return not (Path(target_dir) / "docker-compose.yml").exists()


async def venv_install(target_dir: Path, on_line: Callable[[str], None]) -> int:
    """Create `target_dir/.venv` and install the target editable with its dev extras."""
    steps = [
        [sys.executable, "-m", "venv", ".venv"],
        [str(Path(target_dir) / ".venv" / "bin" / "pip"), "install", "-e", ".[dev]"],
    ]
    for argv in steps:
        code = await _stream(argv, target_dir, _framework_env(), on_line, devnull_stdin=True)
        if code != 0:
            return code
    return 0
