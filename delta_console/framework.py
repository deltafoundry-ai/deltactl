"""The framework boundary: how `deltactl` reaches the Directive Loop checkout.

This is the single seam that shells into the factory. It imports no factory Python: every call is a
subprocess, and every child gets an environment built here.
"""

import asyncio
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path


class FrameworkUnavailable(RuntimeError):
    """The framework checkout cannot be reached; `main` maps it to exit 3."""


SHELL_GUARD_VAR = "DELTA_SHELL_GUARD"

SCRIPTS: dict[str, str] = {
    "init": "modules/orchestrator/scripts/init.py",
    "plan": "modules/orchestrator/scripts/plan.py",
    "foreman": "modules/orchestrator/scripts/foreman.py",
    "check_carry": "modules/orchestrator/scripts/check_carry.py",
}

CLAUDE_LOGIN_VARS: tuple[str, ...] = ("CLAUDE_CODE_OAUTH_TOKEN",)

_OPTION_ROW = r"^  (?:-\w, )?{flag}(?![\w-])"

_UNRESPONSIVE = "framework environment unresponsive — try `poetry install`"


def is_claude_session_var(name: str) -> bool:
    """True for a variable that marks the console's own Claude Code session."""
    if name in CLAUDE_LOGIN_VARS:
        return False
    return name in ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT") or name.startswith("CLAUDE_CODE_")


def agent_env() -> dict[str, str]:
    """`os.environ` without the shell guard and the Claude Code session variables."""
    return {
        key: value
        for key, value in os.environ.items()
        if key != SHELL_GUARD_VAR and not is_claude_session_var(key)
    }


def _framework_env() -> dict[str, str]:
    env = agent_env()
    env.pop("VIRTUAL_ENV", None)
    env.pop("POETRY_ACTIVE", None)
    return env


def _factory_env(root: Path) -> dict[str, str]:
    return {**_framework_env(), "DELTA_FRAMEWORK_ROOT": str(root.resolve())}


def resolve_script(root: Path, key: str) -> Path:
    script = root / SCRIPTS[key]
    if not script.exists():
        raise FrameworkUnavailable(f"framework script not found: {root / SCRIPTS[key]}")
    return script


def _probe(root: Path, key: str) -> tuple[Path, str]:
    """Run `<script> --help` once; return the script and its help text."""
    script = resolve_script(root, key)
    try:
        result = subprocess.run(
            ["poetry", "run", "python", str(script), "--help"],
            cwd=root,
            env=_factory_env(root),
            capture_output=True,
            timeout=120,
        )
    except FileNotFoundError:
        raise FrameworkUnavailable("poetry not found on PATH") from None
    except subprocess.TimeoutExpired:
        raise FrameworkUnavailable(_UNRESPONSIVE) from None
    if result.returncode != 0:
        tail = (result.stderr or b"").decode("utf-8", errors="replace").strip()[-500:]
        raise FrameworkUnavailable(
            f"framework script {script.name} failed its --help probe "
            f"(exit {result.returncode}): {tail} — try `poetry install`"
        )
    return script, (result.stdout or b"").decode("utf-8", errors="replace")


def preflight(root: Path, key: str) -> Path:
    script, _ = _probe(root, key)
    return script


def script_build_flag(help_text: str, script_name: str) -> str:
    """The flag a script takes its build by, read from its argparse option rows."""
    for flag in ("--build", "--project"):
        pattern = _OPTION_ROW.format(flag=re.escape(flag))
        if re.search(pattern, help_text, re.MULTILINE):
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
    """Spawn `argv`, stderr merged into stdout, and hand each `\\n`-ended line to `on_line`.

    Lines are split here on `\\n` alone, so a line past the StreamReader's limit is still one line.
    A child still running when the stream ends early is killed and reaped.
    """
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        env=env,
        stdin=asyncio.subprocess.DEVNULL if devnull_stdin else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        buffer = b""
        while True:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                break
            buffer += chunk
            while True:
                index = buffer.find(b"\n")
                if index < 0:
                    break
                line, buffer = buffer[:index], buffer[index + 1 :]
                on_line(line.decode("utf-8", errors="replace"))
        if buffer:
            on_line(buffer.decode("utf-8", errors="replace"))
        return await proc.wait()
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


async def run_script(
    root: Path, key: str, script_args: list[str], on_line: Callable[[str], None]
) -> int:
    script = resolve_script(root, key)
    return await _stream(
        ["poetry", "run", "python", str(script), *script_args],
        root,
        _factory_env(root),
        on_line,
    )


async def compose_up(target_dir: Path, on_line: Callable[[str], None]) -> int:
    env = {**_framework_env(), "HOST_PROJECT_ROOT": str(target_dir.resolve())}
    try:
        return await _stream(["docker", "compose", "up", "-d", "--build"], target_dir, env, on_line)
    except FileNotFoundError:
        raise FrameworkUnavailable("docker not found on PATH — cannot start the target runtime") from None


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
    """True for a build that runs on the host: it has no `docker-compose.yml`."""
    return not (target_dir / "docker-compose.yml").exists()


async def venv_install(target_dir: Path, on_line: Callable[[str], None]) -> int:
    steps = [
        [sys.executable, "-m", "venv", ".venv"],
        [str(target_dir / ".venv" / "bin" / "pip"), "install", "-e", ".[dev]"],
    ]
    for argv in steps:
        code = await _stream(argv, target_dir, _framework_env(), on_line, devnull_stdin=True)
        if code != 0:
            return code
    return 0
