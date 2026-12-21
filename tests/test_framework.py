"""framework: the process seam. No test reaches real poetry, docker or claude."""

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from delta_console import framework
from delta_console.framework import (
    SCRIPTS,
    SHELL_GUARD_VAR,
    FrameworkUnavailable,
    _factory_env,
    _framework_env,
    _stream,
    agent_env,
    compose_up,
    host_direct,
    host_install,
    is_claude_session_var,
    preflight,
    preflight_flag,
    resolve_script,
    run_script,
    script_build_flag,
    venv_install,
)

_REAL_EXEC = asyncio.create_subprocess_exec
_REAL_RUN = subprocess.run


@pytest.fixture(autouse=True)
def _no_boundary(monkeypatch):
    """A stray poetry/docker call fails at once; tests that need one install their own stub."""

    async def guarded_exec(*argv, **kwargs):
        if Path(argv[0]).name in ("poetry", "docker", "claude"):
            raise AssertionError(f"boundary reached: {argv}")
        return await _REAL_EXEC(*argv, **kwargs)

    def guarded_run(argv, *args, **kwargs):
        if Path(argv[0]).name in ("poetry", "docker", "claude"):
            raise AssertionError(f"boundary reached: {argv}")
        return _REAL_RUN(argv, *args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", guarded_exec)
    monkeypatch.setattr(subprocess, "run", guarded_run)


def _make_root(tmp_path: Path, key: str = "foreman") -> Path:
    root = tmp_path / "fw-root"
    script = root / SCRIPTS[key]
    script.parent.mkdir(parents=True)
    script.write_text("")
    return root


def _collect():
    lines: list[str] = []
    return lines, lines.append


def _run_stream(argv, **kwargs):
    lines, on_line = _collect()
    code = asyncio.run(_stream(argv, Path.cwd(), dict(os.environ), on_line, **kwargs))
    return code, lines


# ---------------------------------------------------------------- constants and environment


def test_scripts_registry_and_constants():
    assert SCRIPTS == {
        "init": "modules/orchestrator/scripts/init.py",
        "plan": "modules/orchestrator/scripts/plan.py",
        "foreman": "modules/orchestrator/scripts/foreman.py",
        "check_carry": "modules/orchestrator/scripts/check_carry.py",
    }
    assert SHELL_GUARD_VAR == "DELTA_SHELL_GUARD"
    assert issubclass(FrameworkUnavailable, RuntimeError)


def test_is_claude_session_var():
    for name in ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_"):
        assert is_claude_session_var(name)
    for name in ("CLAUDE_API_KEY", "CLAUDE_CONFIG_DIR", "PATH", "XCLAUDECODE"):
        assert not is_claude_session_var(name)


def test_framework_env_drops_session_and_venv_vars_keeps_others(monkeypatch):
    for name, value in {
        "VIRTUAL_ENV": "/venv-x",
        "POETRY_ACTIVE": "1",
        "DELTA_SHELL_GUARD": "on",
        "CLAUDECODE": "1",
        "CLAUDE_PID": "7",
        "CLAUDE_EFFORT": "high",
        "CLAUDE_CODE_ENTRYPOINT": "cli",
        "CLAUDE_API_KEY": "key-x",
        "CLAUDE_CONFIG_DIR": "/cfg-x",
        "OTHER_VAR_X": "kept",
    }.items():
        monkeypatch.setenv(name, value)
    env = _framework_env()
    for gone in ("VIRTUAL_ENV", "POETRY_ACTIVE", "DELTA_SHELL_GUARD", "CLAUDECODE", "CLAUDE_PID",
                 "CLAUDE_EFFORT", "CLAUDE_CODE_ENTRYPOINT"):
        assert gone not in env
    assert env["CLAUDE_API_KEY"] == "key-x"
    assert env["CLAUDE_CONFIG_DIR"] == "/cfg-x"
    assert env["OTHER_VAR_X"] == "kept"
    # agent_env keeps the venv markers; only _framework_env drops them
    assert agent_env()["VIRTUAL_ENV"] == "/venv-x"
    assert agent_env() is not os.environ


def test_factory_env_resolved_root_beats_ambient(monkeypatch, tmp_path):
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "/decoy-root-a")
    assert _factory_env(tmp_path)["DELTA_FRAMEWORK_ROOT"] == str(tmp_path.resolve())


# ---------------------------------------------------------------- resolve_script, probe, preflight


def test_resolve_script_returns_path(tmp_path):
    root = _make_root(tmp_path)
    assert resolve_script(root, "foreman") == root / "modules/orchestrator/scripts/foreman.py"


def test_resolve_script_missing_message_by_value(tmp_path):
    root = tmp_path / "fw-root-m"  # tmp_path may itself hold the word "factory"
    with pytest.raises(FrameworkUnavailable) as err:
        resolve_script(root, "foreman")
    assert str(err.value) == f"framework script not found: {root}/modules/orchestrator/scripts/foreman.py"
    assert "factory" not in str(err.value).replace(str(root), "")


def test_resolve_script_directory_is_not_a_script(tmp_path):
    (tmp_path / SCRIPTS["foreman"]).mkdir(parents=True)
    with pytest.raises(FrameworkUnavailable):
        resolve_script(tmp_path, "foreman")


def _stub_run(monkeypatch, *, returncode=0, stdout=b"", stderr=b"", raises=None):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        if raises:
            raise raises
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def test_preflight_runs_help_with_factory_env_and_bytes(monkeypatch, tmp_path):
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "/decoy-root-b")
    root = _make_root(tmp_path)
    calls = _stub_run(monkeypatch, stdout=b"usage")
    script = preflight(root, "foreman")
    assert script == root / SCRIPTS["foreman"]
    argv, kwargs = calls[0]
    assert argv == ["poetry", "run", "python", str(script), "--help"]
    assert kwargs["cwd"] == root
    assert kwargs["timeout"] == 120
    assert kwargs["capture_output"] is True
    assert not kwargs.get("text")
    assert kwargs["env"]["DELTA_FRAMEWORK_ROOT"] == str(root.resolve())


def test_preflight_non_utf8_stderr_names_remedy_and_replacement_char(monkeypatch, tmp_path):
    root = _make_root(tmp_path)
    _stub_run(monkeypatch, returncode=1, stderr=b"boom \xff end")
    with pytest.raises(FrameworkUnavailable) as err:
        preflight(root, "foreman")
    assert "poetry install" in str(err.value)
    assert "\ufffd" in str(err.value)


def test_preflight_missing_poetry(monkeypatch, tmp_path):
    root = _make_root(tmp_path)
    _stub_run(monkeypatch, raises=FileNotFoundError("poetry"))
    with pytest.raises(FrameworkUnavailable, match="poetry not found on PATH"):
        preflight(root, "foreman")


def test_preflight_timeout_message_by_value(monkeypatch, tmp_path):
    root = _make_root(tmp_path)
    _stub_run(monkeypatch, raises=subprocess.TimeoutExpired("poetry", 120))
    with pytest.raises(FrameworkUnavailable) as err:
        preflight(root, "foreman")
    assert str(err.value) == "framework environment unresponsive — try `poetry install`"
    assert "factory" not in str(err.value)


# ---------------------------------------------------------------- script_build_flag / preflight_flag


OLD_HELP = "usage: init.py [-h] --project PROJECT\n\noptions:\n  -h, --help  show\n  --project PROJECT  the build\n"
NEW_HELP = "usage: foreman.py [-h] --build BUILD\n\noptions:\n  -h, --help  show\n  --build BUILD  the build\n"


def test_flag_project_only():
    assert script_build_flag(OLD_HELP, "init.py") == "--project"


def test_flag_build_only():
    assert script_build_flag(NEW_HELP, "foreman.py") == "--build"


def test_flag_both_gives_build():
    both = OLD_HELP + "  --build BUILD  also\n"
    assert script_build_flag(both, "x.py") == "--build"
    assert script_build_flag("  --project P\n  --build B\n", "x.py") == "--build"


def test_flag_build_only_in_prose_wrapped_or_usage_gives_project():
    prose = (
        "usage: x.py [-h] [--build BUILD] --project P\n\n"
        "A description that names --build in prose.\n\n"
        "options:\n"
        "  --project P  the build, wrapped\n"
        "                 not --build here\n"
        "  --other O    pass --build instead\n"
    )
    assert script_build_flag(prose, "x.py") == "--project"


def test_flag_short_and_long_row_gives_build():
    assert script_build_flag("options:\n  -b, --build BUILD  the build\n", "x.py") == "--build"


def test_flag_build_dir_row_does_not_match_build():
    assert script_build_flag("  --build-dir D  dir\n  --project P  p\n", "x.py") == "--project"


def test_flag_neither_raises_naming_script():
    with pytest.raises(FrameworkUnavailable) as err:
        script_build_flag("  --other X  nothing\n", "plan.py")
    assert str(err.value) == "plan.py takes its build by neither --build nor --project (read from its --help)"


@pytest.mark.parametrize("help_text,expected", [(OLD_HELP, "--project"), (NEW_HELP, "--build")])
def test_preflight_flag_runs_help_once(monkeypatch, tmp_path, help_text, expected):
    root = _make_root(tmp_path)
    calls = _stub_run(monkeypatch, stdout=help_text.encode())
    assert preflight_flag(root, "foreman") == expected
    assert len(calls) == 1


def test_preflight_flag_without_poetry(monkeypatch, tmp_path):
    root = _make_root(tmp_path)
    _stub_run(monkeypatch, raises=FileNotFoundError("poetry"))
    with pytest.raises(FrameworkUnavailable, match="poetry not found on PATH"):
        preflight_flag(root, "foreman")


def test_preflight_flag_non_zero_raises_even_over_a_readable_help(monkeypatch, tmp_path):
    root = _make_root(tmp_path)
    _stub_run(monkeypatch, returncode=1, stdout=NEW_HELP.encode(), stderr=b"boom\n")
    with pytest.raises(FrameworkUnavailable) as err:
        preflight_flag(root, "foreman")
    assert "boom" in str(err.value) and "poetry install" in str(err.value)


def test_preflight_flag_timeout_raises_the_unresponsive_message(monkeypatch, tmp_path):
    root = _make_root(tmp_path)
    _stub_run(monkeypatch, raises=subprocess.TimeoutExpired(["poetry"], 120))
    with pytest.raises(FrameworkUnavailable) as err:
        preflight_flag(root, "foreman")
    assert str(err.value) == "framework environment unresponsive — try `poetry install`"


# ---------------------------------------------------------------- _stream and run_script


def _redirect_poetry(monkeypatch, record):
    """Run `poetry run python <script> <args>` as `sys.executable <script> <args>`."""

    async def fake_exec(*argv, **kwargs):
        record.append((argv, kwargs))
        assert argv[:3] == ("poetry", "run", "python")
        return await _REAL_EXEC(sys.executable, *argv[3:], **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)


def test_run_script_streams_lines_and_returns_exit_code(monkeypatch, tmp_path):
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "/decoy-root-c")
    root = _make_root(tmp_path)
    (root / SCRIPTS["foreman"]).write_text(
        "import os, sys\n"
        "print('one'); print('two', file=sys.stderr)\n"
        "print('root=' + os.environ['DELTA_FRAMEWORK_ROOT'])\n"
        "print('args=' + ','.join(sys.argv[1:]))\n"
        "sys.exit(5)\n"
    )
    record = []
    _redirect_poetry(monkeypatch, record)
    lines, on_line = _collect()
    code = asyncio.run(run_script(root, "foreman", ["--build", "b-1"], on_line))
    assert code == 5
    assert {"one", "two"} <= set(lines)  # separate pipes' buffers: order between them is not fixed
    assert f"root={root.resolve()}" in lines
    assert "args=--build,b-1" in lines
    assert record[0][1]["cwd"] == root
    assert record[0][1]["env"]["DELTA_FRAMEWORK_ROOT"] == str(root.resolve())
    assert record[0][1]["stderr"] == asyncio.subprocess.STDOUT


def test_run_script_missing_script_raises(tmp_path):
    with pytest.raises(FrameworkUnavailable):
        asyncio.run(run_script(tmp_path, "foreman", [], lambda line: None))


def test_stream_line_longer_than_64k_then_unterminated_tail():
    code_text = (
        "import sys; sys.stdout.write('a' * 200000 + '\\n' + 'after\\n' + 'last'); sys.stdout.flush()"
    )
    code, lines = _run_stream([sys.executable, "-c", code_text])
    assert code == 0
    assert lines == ["a" * 200000, "after", "last"]


def test_stream_non_utf8_stderr_byte_becomes_replacement_char():
    code_text = "import sys; sys.stderr.buffer.write(b'e\\xff\\n'); sys.stderr.flush()"
    code, lines = _run_stream([sys.executable, "-c", code_text])
    assert code == 0
    assert lines == ["e\ufffd"]


def test_stream_kills_and_reaps_child_when_on_line_raises(tmp_path):
    pidfile = tmp_path / "pid"
    code_text = (
        f"import os, time; open({str(pidfile)!r}, 'w').write(str(os.getpid())); "
        "print('first', flush=True); time.sleep(60)"
    )

    def boom(line):
        raise RuntimeError("callback failed")

    start = time.monotonic()
    with pytest.raises(RuntimeError, match="callback failed"):
        asyncio.run(_stream([sys.executable, "-c", code_text], Path.cwd(), dict(os.environ), boom))
    assert time.monotonic() - start < 15
    pid = int(pidfile.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_stream_passes_spawn_arguments(monkeypatch, tmp_path):
    seen = {}

    async def fake_exec(*argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        return await _REAL_EXEC(sys.executable, "-c", "pass", **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    asyncio.run(_stream(["tool", "a"], tmp_path, {"K": "v"}, lambda line: None, devnull_stdin=True))
    assert seen["argv"] == ("tool", "a")
    assert seen["kwargs"]["stdin"] == asyncio.subprocess.DEVNULL
    assert seen["kwargs"]["stdout"] == asyncio.subprocess.PIPE
    assert seen["kwargs"]["cwd"] == tmp_path
    assert seen["kwargs"]["env"] == {"K": "v"}


# ---------------------------------------------------------------- compose_up


class _FakeProcess:
    def __init__(self, output: bytes, code: int):
        self._chunks = [output] if output else []
        self.returncode = None
        self._code = code
        self.stdout = self

    async def read(self, n):
        return self._chunks.pop(0) if self._chunks else b""

    async def wait(self):
        self.returncode = self._code
        return self._code

    def kill(self):
        self.returncode = -9


def _stub_exec(monkeypatch, process=None, raises=None):
    seen = []

    async def fake_exec(*argv, **kwargs):
        seen.append((argv, kwargs))
        if raises:
            raise raises
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    return seen


def test_compose_up_invocation_streams_and_returns_code(monkeypatch, tmp_path):
    seen = _stub_exec(monkeypatch, _FakeProcess(b"building\nup\n", 0))
    lines, on_line = _collect()
    assert asyncio.run(compose_up(tmp_path, on_line)) == 0
    argv, kwargs = seen[0]
    assert argv == ("docker", "compose", "up", "-d", "--build")
    assert kwargs["cwd"] == tmp_path
    assert lines == ["building", "up"]


def test_compose_up_returns_non_zero_exit_code(monkeypatch, tmp_path):
    _stub_exec(monkeypatch, _FakeProcess(b"", 17))
    assert asyncio.run(compose_up(tmp_path, lambda line: None)) == 17


def test_compose_up_overrides_ambient_host_project_root(monkeypatch, tmp_path):
    monkeypatch.setenv("HOST_PROJECT_ROOT", "/decoy-root-d")
    monkeypatch.setenv("VIRTUAL_ENV", "/venv-y")
    seen = _stub_exec(monkeypatch, _FakeProcess(b"", 0))
    asyncio.run(compose_up(tmp_path, lambda line: None))
    env = seen[0][1]["env"]
    assert env["HOST_PROJECT_ROOT"] == str(tmp_path.resolve())
    assert "VIRTUAL_ENV" not in env


def test_compose_up_without_docker_raises(monkeypatch, tmp_path):
    _stub_exec(monkeypatch, raises=FileNotFoundError("docker"))
    with pytest.raises(FrameworkUnavailable, match="docker not found on PATH"):
        asyncio.run(compose_up(tmp_path, lambda line: None))


# ---------------------------------------------------------------- the installers


def test_host_install_spawn_arguments_and_clean_env(monkeypatch, tmp_path):
    for name, value in {"VIRTUAL_ENV": "/venv-z", "POETRY_ACTIVE": "1", "CLAUDECODE": "1",
                        "CLAUDE_CODE_ENTRYPOINT": "cli", "DELTA_SHELL_GUARD": "on"}.items():
        monkeypatch.setenv(name, value)
    seen = _stub_exec(monkeypatch, _FakeProcess(b"installing\n", 0))
    lines, on_line = _collect()
    assert asyncio.run(host_install(tmp_path, on_line)) == 0
    argv, kwargs = seen[0]
    assert argv == ("poetry", "install", "--no-interaction")
    assert kwargs["cwd"] == tmp_path
    assert kwargs["stdin"] == asyncio.subprocess.DEVNULL
    for name in ("VIRTUAL_ENV", "POETRY_ACTIVE", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "DELTA_SHELL_GUARD"):
        assert name not in kwargs["env"]
    assert lines == ["installing"]


def test_host_install_forwards_non_zero_exit_code(monkeypatch, tmp_path):
    _stub_exec(monkeypatch, _FakeProcess(b"", 9))
    assert asyncio.run(host_install(tmp_path, lambda line: None)) == 9


def test_host_install_without_poetry_raises(monkeypatch, tmp_path):
    _stub_exec(monkeypatch, raises=FileNotFoundError("poetry"))
    with pytest.raises(FrameworkUnavailable, match="poetry not found on PATH"):
        asyncio.run(host_install(tmp_path, lambda line: None))


def test_venv_install_runs_venv_then_editable_install(monkeypatch, tmp_path):
    monkeypatch.setenv("VIRTUAL_ENV", "/venv-w")
    seen = []

    async def fake_exec(*argv, **kwargs):
        seen.append((argv, kwargs))
        return _FakeProcess(b"", 0)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    assert asyncio.run(venv_install(tmp_path, lambda line: None)) == 0
    assert [argv for argv, _ in seen] == [
        (sys.executable, "-m", "venv", ".venv"),
        (str(tmp_path / ".venv" / "bin" / "pip"), "install", "-e", ".[dev]"),
    ]
    for _, kwargs in seen:
        assert kwargs["cwd"] == tmp_path
        assert "VIRTUAL_ENV" not in kwargs["env"]
        assert kwargs["stdin"] == asyncio.subprocess.DEVNULL


def test_venv_install_stops_at_first_failure(monkeypatch, tmp_path):
    seen = []

    async def fake_exec(*argv, **kwargs):
        seen.append(argv)
        return _FakeProcess(b"", 4)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    assert asyncio.run(venv_install(tmp_path, lambda line: None)) == 4
    assert len(seen) == 1


def test_venv_install_returns_second_step_failure(monkeypatch, tmp_path):
    codes = iter([0, 6])

    async def fake_exec(*argv, **kwargs):
        return _FakeProcess(b"", next(codes))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    assert asyncio.run(venv_install(tmp_path, lambda line: None)) == 6


def test_host_direct_false_once_compose_file_exists(tmp_path):
    assert host_direct(tmp_path) is True
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    assert host_direct(tmp_path) is False
