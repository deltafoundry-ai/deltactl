"""The framework seam: the one place the console shells into the factory and the host runtime.

No factory Python is imported here (`app.*`, `delta.*`, `modules/*`): every call is a child process.
"""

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
    """The factory's runtime cannot be reached; `main` maps it to exit code 3."""


SHELL_GUARD_VAR = "DELTA_SHELL_GUARD"

_OPTION_ROW = r"^  (?:-\w, )?{flag}(?![\w-])"

_STDERR_TAIL = 500


def is_claude_session_var(name: str) -> bool:
    """True for the variables a running Claude Code session exports about itself."""
    return name in ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT") or name.startswith("CLAUDE_CODE_")


def agent_env() -> dict[str, str]:
    """A copy of the environment without the shell guard and the Claude Code session variables."""
    return {
        name: value
        for name, value in os.environ.items()
        if name != SHELL_GUARD_VAR and not is_claude_session_var(name)
    }


def _framework_env() -> dict[str, str]:
    """`agent_env()` without the console's own venv markers."""
    env = agent_env()
    env.pop("VIRTUAL_ENV", None)
    env.pop("POETRY_ACTIVE", None)
    return env


def _factory_env(root: Path) -> dict[str, str]:
    """The factory child's environment: the resolved root always wins over the shell's value."""
    return {**_framework_env(), "DELTA_FRAMEWORK_ROOT": str(root.resolve())}


def resolve_script(root: Path, key: str) -> Path:
    script = root / SCRIPTS[key]
    if not script.is_file():
        raise FrameworkUnavailable(f"framework script not found: {root / SCRIPTS[key]}")
    return script


def script_build_flag(help_text: str, script_name: str) -> str:
    """`--build` or `--project`, whichever an argparse option row declares; never a substring match."""
    for flag in ("--build", "--project"):
        if re.search(_OPTION_ROW.format(flag=re.escape(flag)), help_text, re.MULTILINE):
            return flag
    raise FrameworkUnavailable(
        f"{script_name} takes its build by neither --build nor --project (read from its --help)"
    )


def _probe(root: Path, key: str) -> tuple[Path, str]:
    """Run the script's `--help` once; return the script and its decoded stdout."""
    script = resolve_script(root, key)
    try:
        result = subprocess.run(
            ["poetry", "run", "python", str(script), "--help"],
            cwd=root,
            env=_factory_env(root),
            timeout=120,
            capture_output=True,
        )
    except FileNotFoundError:
        raise FrameworkUnavailable("poetry not found on PATH") from None
    except subprocess.TimeoutExpired:
        raise FrameworkUnavailable("framework environment unresponsive — try `poetry install`") from None
    if result.returncode != 0:
        tail = result.stderr.decode("utf-8", errors="replace").strip()[-_STDERR_TAIL:]
        raise FrameworkUnavailable(
            f"{script.name} --help exited {result.returncode} — try `poetry install`: {tail}"
        )
    return script, result.stdout.decode("utf-8", errors="replace")


def preflight(root: Path, key: str) -> Path:
    return _probe(root, key)[0]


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
    """Run `argv`, feed each merged stdout/stderr line to `on_line`, return the exit code.

    Lines are split here on `\\n`, so one past 64 KiB is still one line. A child still running when
    the stream ends early (cancellation, `on_line` raising) is killed and reaped.
    """
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL if devnull_stdin else None,
    )
    try:
        buffer = b""
        while True:
            chunk = await process.stdout.read(65536)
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
        return await process.wait()
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()


async def run_script(root: Path, key: str, script_args: list[str], on_line: Callable[[str], None]) -> int:
    script = resolve_script(root, key)
    return await _stream(
        ["poetry", "run", "python", str(script), *script_args],
        cwd=root,
        env=_factory_env(root),
        on_line=on_line,
    )


async def compose_up(target_dir: Path, on_line: Callable[[str], None]) -> int:
    """Bring the target's runtime up; `HOST_PROJECT_ROOT` is overridden because Compose reads the
    process environment before the target's `.env`."""
    try:
        return await _stream(
            ["docker", "compose", "up", "-d", "--build"],
            cwd=target_dir,
            env={**_framework_env(), "HOST_PROJECT_ROOT": str(target_dir.resolve())},
            on_line=on_line,
        )
    except FileNotFoundError:
        raise FrameworkUnavailable("docker not found on PATH — cannot start the target runtime") from None


async def host_install(target_dir: Path, on_line: Callable[[str], None]) -> int:
    try:
        return await _stream(
            ["poetry", "install", "--no-interaction"],
            cwd=target_dir,
            env=_framework_env(),
            on_line=on_line,
            devnull_stdin=True,
        )
    except FileNotFoundError:
        raise FrameworkUnavailable(
            "poetry not found on PATH — cannot install the target's host environment"
        ) from None


def host_direct(target_dir: Path) -> bool:
    return not (target_dir / "docker-compose.yml").is_file()


async def venv_install(target_dir: Path, on_line: Callable[[str], None]) -> int:
    code = await _stream(
        [sys.executable, "-m", "venv", ".venv"],
        cwd=target_dir,
        env=_framework_env(),
        on_line=on_line,
        devnull_stdin=True,
    )
    if code != 0:
        return code
    return await _stream(
        [str(target_dir / ".venv" / "bin" / "pip"), "install", "-e", ".[dev]"],
        cwd=target_dir,
        env=_framework_env(),
        on_line=on_line,
        devnull_stdin=True,
    )
