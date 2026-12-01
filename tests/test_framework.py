"""The framework boundary (DeltaConsoleCore §4.2, §5.4): §7.1 [Framework] 1–12, [The installers] 1–6."""

import asyncio
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from delta_console import framework
from delta_console.framework import (
    SCRIPTS,
    FrameworkUnavailable,
    _framework_env,
    _stream,
    compose_up,
    host_direct,
    host_install,
    preflight,
    preflight_flag,
    resolve_script,
    run_script,
    script_build_flag,
    venv_install,
)

SESSION_VARS = {
    "CLAUDECODE": "1",
    "CLAUDE_PID": "4242",
    "CLAUDE_EFFORT": "high",
    "CLAUDE_CODE_ENTRYPOINT": "cli",
    "CLAUDE_CODE_SSE_PORT": "1234",
}


# --------------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------------


def _factory_root(tmp_path: Path, key: str = "plan") -> Path:
    root = tmp_path / "factory-root"
    script = root / SCRIPTS[key]
    script.parent.mkdir(parents=True)
    script.write_text("# a factory script\n")
    return root


def _set_session_env(monkeypatch):
    for name, value in SESSION_VARS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("VIRTUAL_ENV", "/console-venv-decoy")
    monkeypatch.setenv("POETRY_ACTIVE", "1")
    monkeypatch.setenv(framework.SHELL_GUARD_VAR, "off")


class _FakeProcess:
    """A stand-in for an asyncio subprocess: fixed output, fixed exit code."""

    def __init__(self, output: bytes, returncode: int):
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(output)
        self.stdout.feed_eof()
        self._code = returncode
        self.returncode = None

    async def wait(self):
        self.returncode = self._code
        return self._code

    def kill(self):
        self.returncode = -9


class _SpawnRecorder:
    """A stubbed `asyncio.create_subprocess_exec` recording every spawn."""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls: list[dict] = []

    async def __call__(self, *argv, **kwargs):
        self.calls.append({"argv": list(argv), **kwargs})
        output, code = self.outputs.pop(0)
        return _FakeProcess(output, code)


def _stub_spawn(monkeypatch, *outputs) -> _SpawnRecorder:
    recorder = _SpawnRecorder(outputs)
    monkeypatch.setattr(framework.asyncio, "create_subprocess_exec", recorder)
    return recorder


def _missing_binary(monkeypatch):
    async def raise_missing(*argv, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    monkeypatch.setattr(framework.asyncio, "create_subprocess_exec", raise_missing)


def _write_fake_poetry(bin_dir: Path, body: str) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    poetry = bin_dir / "poetry"
    poetry.write_text("#!/bin/sh\n" + body)
    poetry.chmod(poetry.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


OLD_HELP = """usage: plan.py [-h] [--project PROJECT]

Plan a build.

options:
  -h, --help         show this help message and exit
  --project PROJECT  the build to plan
"""

NEW_HELP = """usage: plan.py [-h] [--build BUILD]

Plan a build.

options:
  -h, --help     show this help message and exit
  --build BUILD  the build to plan
"""


# --------------------------------------------------------------------------------------------
# §7.1 [Framework] 1: the framework environment
# --------------------------------------------------------------------------------------------


def test_framework_env_drops_session_and_venv_vars_keeps_claude_config(monkeypatch):
    _set_session_env(monkeypatch)
    monkeypatch.setenv("CLAUDE_API_KEY", "key-kept")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/claude-config-kept")
    monkeypatch.setenv("UNRELATED_KEPT_VAR", "kept")

    env = _framework_env()

    for name in [*SESSION_VARS, "VIRTUAL_ENV", "POETRY_ACTIVE", "DELTA_SHELL_GUARD"]:
        assert name not in env, name
    assert env["CLAUDE_API_KEY"] == "key-kept"
    assert env["CLAUDE_CONFIG_DIR"] == "/claude-config-kept"
    assert env["UNRELATED_KEPT_VAR"] == "kept"


def test_agent_env_keeps_venv_but_drops_guard_and_session_vars(monkeypatch):
    _set_session_env(monkeypatch)
    env = framework.agent_env()
    assert env["VIRTUAL_ENV"] == "/console-venv-decoy"
    assert framework.SHELL_GUARD_VAR not in env
    for name in SESSION_VARS:
        assert name not in env


def test_is_claude_session_var():
    for name in ["CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_CODE_ANYTHING"]:
        assert framework.is_claude_session_var(name)
    for name in ["CLAUDE_API_KEY", "CLAUDE_CONFIG_DIR", "PATH", "CLAUDE"]:
        assert not framework.is_claude_session_var(name)


# --------------------------------------------------------------------------------------------
# §7.1 [Framework] 2: the factory root reaches the child, never the ambient one
# --------------------------------------------------------------------------------------------


def test_preflight_child_carries_resolved_framework_root_not_ambient(tmp_path, monkeypatch):
    root = _factory_root(tmp_path)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "/decoy-framework-root")
    calls = []

    def fake_run(argv, **kwargs):
        calls.append({"argv": argv, **kwargs})
        return subprocess.CompletedProcess(argv, 0, stdout=NEW_HELP.encode(), stderr=b"")

    monkeypatch.setattr(framework.subprocess, "run", fake_run)

    script = preflight(root, "plan")

    assert script == root / SCRIPTS["plan"]
    assert len(calls) == 1
    call = calls[0]
    assert call["argv"] == ["poetry", "run", "python", str(script), "--help"]
    assert call["cwd"] == root
    assert call["timeout"] == 120
    assert "text" not in call or not call["text"]
    assert call["env"]["DELTA_FRAMEWORK_ROOT"] == str(root.resolve())


async def test_run_script_child_carries_resolved_framework_root_not_ambient(tmp_path, monkeypatch):
    root = _factory_root(tmp_path)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "/decoy-framework-root")
    spawn = _stub_spawn(monkeypatch, (b"", 0))

    await run_script(root, "plan", ["--build", "b"], lambda line: None)

    assert spawn.calls[0]["env"]["DELTA_FRAMEWORK_ROOT"] == str(root.resolve())


# --------------------------------------------------------------------------------------------
# §7.1 [Framework] 3: a non-UTF-8 stderr tail
# --------------------------------------------------------------------------------------------


def test_preflight_nonzero_with_non_utf8_stderr_raises_with_remedy(tmp_path, monkeypatch):
    root = _factory_root(tmp_path)

    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv, 1, stdout=b"", stderr=b"Traceback\nModuleNotFoundError: bad byte \xff here\n"
        )

    monkeypatch.setattr(framework.subprocess, "run", fake_run)

    with pytest.raises(FrameworkUnavailable) as excinfo:
        preflight(root, "plan")
    message = str(excinfo.value)
    assert "poetry install" in message
    assert "�" in message
    assert "ModuleNotFoundError" in message


def test_preflight_missing_poetry_and_timeout(tmp_path, monkeypatch):
    root = _factory_root(tmp_path)

    def missing(argv, **kwargs):
        raise FileNotFoundError(2, "No such file", "poetry")

    monkeypatch.setattr(framework.subprocess, "run", missing)
    with pytest.raises(FrameworkUnavailable, match="poetry not found on PATH"):
        preflight(root, "plan")

    def hang(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(framework.subprocess, "run", hang)
    with pytest.raises(FrameworkUnavailable, match="factory env unresponsive — try `poetry install`"):
        preflight(root, "plan")


# --------------------------------------------------------------------------------------------
# §7.1 [Framework] 4: a missing script
# --------------------------------------------------------------------------------------------


def test_resolve_script_missing_raises(tmp_path):
    root = tmp_path / "factory-root"
    root.mkdir()
    with pytest.raises(FrameworkUnavailable):
        resolve_script(root, "foreman")


def test_resolve_script_present_returns_path(tmp_path):
    root = _factory_root(tmp_path, "foreman")
    assert resolve_script(root, "foreman") == root / "modules/orchestrator/scripts/foreman.py"


def test_scripts_registry():
    assert SCRIPTS["init"] == "modules/orchestrator/scripts/init.py"
    assert SCRIPTS["plan"] == "modules/orchestrator/scripts/plan.py"
    assert SCRIPTS["foreman"] == "modules/orchestrator/scripts/foreman.py"
    assert SCRIPTS["check_carry"] == "modules/orchestrator/scripts/check_carry.py"


# --------------------------------------------------------------------------------------------
# §7.1 [Framework] 5: run_script streams lines and returns the exit code
# --------------------------------------------------------------------------------------------


async def test_run_script_streams_lines_and_returns_exit_code(tmp_path, monkeypatch):
    root = _factory_root(tmp_path)
    spawn = _stub_spawn(monkeypatch, (b"first line\nsecond line\n", 7))
    lines: list[str] = []

    code = await run_script(root, "plan", ["--build", "b1"], lines.append)

    assert code == 7
    assert lines == ["first line", "second line"]
    call = spawn.calls[0]
    assert call["argv"] == ["poetry", "run", "python", str(root / SCRIPTS["plan"]), "--build", "b1"]
    assert Path(call["cwd"]) == root
    assert call["stderr"] == asyncio.subprocess.STDOUT
    assert call["stdout"] == asyncio.subprocess.PIPE


# --------------------------------------------------------------------------------------------
# §7.1 [Framework] 6: on_line raising kills and reaps a real child
# --------------------------------------------------------------------------------------------


async def test_stream_kills_and_reaps_child_when_on_line_raises(tmp_path, monkeypatch):
    real_spawn = asyncio.create_subprocess_exec
    spawned = []

    async def spy(*argv, **kwargs):
        process = await real_spawn(*argv, **kwargs)
        spawned.append(process)
        return process

    monkeypatch.setattr(framework.asyncio, "create_subprocess_exec", spy)

    def on_line(line):
        raise RuntimeError(f"operator handler failed on {line!r}")

    child = "import time; print('first', flush=True); time.sleep(60)"
    with pytest.raises(RuntimeError, match="first"):
        await _stream([sys.executable, "-c", child], tmp_path, dict(os.environ), on_line)

    process = spawned[0]
    assert process.returncode is not None
    with pytest.raises(ProcessLookupError):
        os.kill(process.pid, 0)


# --------------------------------------------------------------------------------------------
# §7.1 [Framework] 7: a line past 64 KiB is one line
# --------------------------------------------------------------------------------------------


async def test_stream_long_line_then_unterminated_last(tmp_path):
    child = (
        "import sys; "
        "sys.stdout.write('x' * 200000 + '\\n'); "
        "sys.stdout.write('after\\n'); "
        "sys.stdout.write('last'); sys.stdout.flush()"
    )
    lines: list[str] = []

    code = await _stream([sys.executable, "-c", child], tmp_path, dict(os.environ), lines.append)

    assert code == 0
    assert lines == ["x" * 200000, "after", "last"]


async def test_stream_devnull_stdin_and_inherited_stdin(tmp_path, monkeypatch):
    spawn = _stub_spawn(monkeypatch, (b"", 0), (b"", 0))
    await _stream(["a"], tmp_path, {}, lambda line: None, devnull_stdin=True)
    await _stream(["b"], tmp_path, {}, lambda line: None)
    assert spawn.calls[0]["stdin"] == asyncio.subprocess.DEVNULL
    assert spawn.calls[1]["stdin"] is None


# --------------------------------------------------------------------------------------------
# §7.1 [Framework] 8–9: compose_up
# --------------------------------------------------------------------------------------------


async def test_compose_up_runs_compose_streams_and_returns_code(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    spawn = _stub_spawn(monkeypatch, (b"Container up\nStarted\n", 5))
    lines: list[str] = []

    code = await compose_up(target, lines.append)

    assert code == 5
    assert lines == ["Container up", "Started"]
    call = spawn.calls[0]
    assert call["argv"] == ["docker", "compose", "up", "-d", "--build"]
    assert Path(call["cwd"]) == target


async def test_compose_up_without_docker_raises(tmp_path, monkeypatch):
    _missing_binary(monkeypatch)
    with pytest.raises(FrameworkUnavailable, match="docker not found on PATH"):
        await compose_up(tmp_path, lambda line: None)


async def test_compose_up_pins_host_project_root_over_ambient(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    monkeypatch.setenv("HOST_PROJECT_ROOT", "/decoy-host-project-root")
    spawn = _stub_spawn(monkeypatch, (b"", 0))

    await compose_up(target, lambda line: None)

    assert spawn.calls[0]["env"]["HOST_PROJECT_ROOT"] == str(target.resolve())


# --------------------------------------------------------------------------------------------
# §7.1 [Framework] 10–11: script_build_flag reads option rows
# --------------------------------------------------------------------------------------------


def test_build_flag_project_only():
    assert script_build_flag(OLD_HELP, "plan.py") == "--project"


def test_build_flag_build_only():
    assert script_build_flag(NEW_HELP, "plan.py") == "--build"


def test_build_flag_both_gives_build():
    help_text = """usage: plan.py [-h] [--project PROJECT] [--build BUILD]

options:
  -h, --help         show this help message and exit
  --project PROJECT  the build (retired)
  --build BUILD      the build to plan
"""
    assert script_build_flag(help_text, "plan.py") == "--build"


def test_build_flag_build_in_prose_wrap_and_usage_gives_project():
    help_text = """usage: plan.py [-h] [--project PROJECT]
               [--build BUILD-NAME-IN-WRAPPED-USAGE]

Plan a build. A later release takes --build instead.

options:
  -h, --help         show this help message and exit
  --project PROJECT  the build to plan; a later release names it
                     --build instead
"""
    assert "--build" in help_text
    assert script_build_flag(help_text, "plan.py") == "--project"


def test_build_flag_short_form_row_gives_build():
    help_text = """usage: plan.py [-h] [-b] [--project PROJECT]

options:
  -h, --help         show this help message and exit
  -b, --build        plan by build
  --project PROJECT  the build to plan
"""
    assert script_build_flag(help_text, "plan.py") == "--build"


def test_build_flag_build_dir_row_gives_project():
    help_text = """usage: plan.py [-h] [--build-dir DIR] [--project PROJECT]

options:
  -h, --help         show this help message and exit
  --build-dir DIR    where to write
  --project PROJECT  the build to plan
"""
    assert script_build_flag(help_text, "plan.py") == "--project"


def test_build_flag_neither_raises_naming_script():
    help_text = """usage: foreman.py [-h] [--name NAME]

options:
  -h, --help   show this help message and exit
  --name NAME  something else
"""
    with pytest.raises(FrameworkUnavailable) as excinfo:
        script_build_flag(help_text, "foreman.py")
    assert "foreman.py" in str(excinfo.value)
    assert "neither --build nor --project" in str(excinfo.value)


# --------------------------------------------------------------------------------------------
# §7.1 [Framework] 12: preflight_flag runs --help once (a fake poetry on PATH)
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("help_text, expected", [(OLD_HELP, "--project"), (NEW_HELP, "--build")])
def test_preflight_flag_runs_help_once(tmp_path, monkeypatch, help_text, expected):
    root = _factory_root(tmp_path)
    bin_dir = tmp_path / "bin"
    help_file = tmp_path / "help.txt"
    help_file.write_text(help_text)
    count_file = tmp_path / "count.txt"
    _write_fake_poetry(
        bin_dir,
        'echo "$*" >> "$FAKE_POETRY_COUNT"\n'
        'while IFS= read -r line || [ -n "$line" ]; do printf "%s\\n" "$line"; done '
        '< "$FAKE_POETRY_HELP"\n',
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.defpath}")
    monkeypatch.setenv("FAKE_POETRY_HELP", str(help_file))
    monkeypatch.setenv("FAKE_POETRY_COUNT", str(count_file))

    assert preflight_flag(root, "plan") == expected

    runs = count_file.read_text().splitlines()
    assert runs == [f"run python {root / SCRIPTS['plan']} --help"]


def test_preflight_flag_without_poetry_raises(tmp_path, monkeypatch):
    root = _factory_root(tmp_path)
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))
    with pytest.raises(FrameworkUnavailable, match="poetry not found on PATH"):
        preflight_flag(root, "plan")


# --------------------------------------------------------------------------------------------
# §7.1 [The installers] 1–6
# --------------------------------------------------------------------------------------------


async def test_h1_host_install_spawns_poetry_install_with_clean_env(tmp_path, monkeypatch):
    _set_session_env(monkeypatch)
    target = tmp_path / "target"
    target.mkdir()
    spawn = _stub_spawn(monkeypatch, (b"Installing\n", 0))

    await host_install(target, lambda line: None)

    call = spawn.calls[0]
    assert call["argv"] == ["poetry", "install", "--no-interaction"]
    assert Path(call["cwd"]) == target
    assert call["stdin"] == asyncio.subprocess.DEVNULL
    env = call["env"]
    assert "VIRTUAL_ENV" not in env
    assert "POETRY_ACTIVE" not in env
    assert not [name for name in env if framework.is_claude_session_var(name)]


async def test_h2_host_install_returns_nonzero_exit_code(tmp_path, monkeypatch):
    _stub_spawn(monkeypatch, (b"resolver failed\n", 3))
    lines: list[str] = []
    assert await host_install(tmp_path, lines.append) == 3
    assert lines == ["resolver failed"]


async def test_h3_host_install_without_poetry_raises(tmp_path, monkeypatch):
    _missing_binary(monkeypatch)
    with pytest.raises(FrameworkUnavailable, match="poetry not found on PATH"):
        await host_install(tmp_path, lambda line: None)


async def test_h4_venv_install_runs_venv_then_editable_install(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRTUAL_ENV", "/console-venv-decoy")
    target = tmp_path / "target"
    target.mkdir()
    spawn = _stub_spawn(monkeypatch, (b"", 0), (b"", 0))

    assert await venv_install(target, lambda line: None) == 0

    assert [call["argv"] for call in spawn.calls] == [
        [sys.executable, "-m", "venv", ".venv"],
        [str(target / ".venv" / "bin" / "pip"), "install", "-e", ".[dev]"],
    ]
    for call in spawn.calls:
        assert Path(call["cwd"]) == target
        assert "VIRTUAL_ENV" not in call["env"]
        assert call["stdin"] == asyncio.subprocess.DEVNULL


async def test_h5_venv_install_stops_at_first_failure(tmp_path, monkeypatch):
    spawn = _stub_spawn(monkeypatch, (b"venv failed\n", 4), (b"", 0))
    assert await venv_install(tmp_path, lambda line: None) == 4
    assert len(spawn.calls) == 1


async def test_h5_venv_install_returns_second_step_failure(tmp_path, monkeypatch):
    spawn = _stub_spawn(monkeypatch, (b"", 0), (b"pip failed\n", 6))
    assert await venv_install(tmp_path, lambda line: None) == 6
    assert len(spawn.calls) == 2


def test_h6_host_direct_false_once_compose_file_exists(tmp_path):
    assert host_direct(tmp_path) is True
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    assert host_direct(tmp_path) is False


# --------------------------------------------------------------------------------------------
# No factory Python is imported
# --------------------------------------------------------------------------------------------


def test_framework_imports_no_factory_python():
    import ast

    tree = ast.parse(Path(framework.__file__).read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not imported & {"app", "delta", "modules"}
