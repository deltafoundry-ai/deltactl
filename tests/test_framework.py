import asyncio
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from delta_console import framework
from delta_console.framework import (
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

SESSION_VARS = {
    "DELTA_SHELL_GUARD": "1",
    "CLAUDECODE": "1",
    "CLAUDE_PID": "123",
    "CLAUDE_EFFORT": "high",
    "CLAUDE_CODE_ENTRYPOINT": "cli",
    "CLAUDE_CODE_SSE_PORT": "9",
    "CLAUDE_CODE_EXECPATH": "/x",
}
KEPT_VARS = {
    "CLAUDE_API_KEY": "key-1",
    "CLAUDE_CONFIG_DIR": "/cfg",
    "CLAUDE_CODE_OAUTH_TOKEN": "tok-1",
}


@pytest.fixture(autouse=True)
def _no_boundary(monkeypatch):
    """A stray docker/poetry/claude call fails at once, not after running."""
    real_exec = asyncio.create_subprocess_exec
    real_run = subprocess.run

    def is_live(name):
        # A stub placed in a test's own `fakebin` is not the live tool.
        found = shutil.which(str(name))
        return str(name) in ("docker", "poetry", "claude") and (
            found is not None and "fakebin" not in found
        )

    async def guarded_exec(*argv, **kwargs):
        if is_live(argv[0]):
            raise AssertionError(f"test reached a live boundary: {argv}")
        return await real_exec(*argv, **kwargs)

    def guarded_run(argv, *args, **kwargs):
        if is_live(argv[0]):
            raise AssertionError(f"test reached a live boundary: {argv}")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", guarded_exec)
    monkeypatch.setattr(subprocess, "run", guarded_run)


def make_root(tmp_path, key="foreman"):
    root = tmp_path / "factory-root"
    script = root / framework.SCRIPTS[key]
    script.parent.mkdir(parents=True)
    script.write_text("# stub\n")
    return root


def fake_poetry(tmp_path, monkeypatch, body: str) -> Path:
    """A stub `poetry` first on PATH; `body` is POSIX shell."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir(exist_ok=True)
    exe = bin_dir / "poetry"
    exe.write_text("#!/bin/sh\n" + body + "\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return exe


def collect(coro_fn, *args, **kwargs):
    lines: list[str] = []
    code = asyncio.run(coro_fn(*args, lines.append, **kwargs))
    return code, lines


def child(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def run_stream(argv, **kwargs):
    lines: list[str] = []
    code = asyncio.run(_stream(argv, Path.cwd(), dict(os.environ), lines.append, **kwargs))
    return code, lines


class SpyExec:
    """Stub `create_subprocess_exec` recording each call."""

    def __init__(self, returncodes=(0,), missing=False):
        self.calls: list[tuple[tuple, dict]] = []
        self.returncodes = list(returncodes)
        self.missing = missing

    async def __call__(self, *argv, **kwargs):
        self.calls.append((argv, kwargs))
        if self.missing:
            raise FileNotFoundError(argv[0])
        spy = self

        class Stdout:
            async def read(self, n):
                return b""

        class Proc:
            stdout = Stdout()
            returncode = None

            async def wait(self):
                self.returncode = spy.returncodes.pop(0) if spy.returncodes else 0
                return self.returncode

            def kill(self):
                pass

        return Proc()


@pytest.fixture
def spy(monkeypatch):
    s = SpyExec()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", s)
    return s


# --- Framework 1, 15: environments ---------------------------------------------------------


def test_framework_env_drops_venv_and_session_vars_keeps_login(monkeypatch):
    for k, v in {**SESSION_VARS, **KEPT_VARS}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("VIRTUAL_ENV", "/console/.venv")
    monkeypatch.setenv("POETRY_ACTIVE", "1")
    env = _framework_env()
    for gone in [*SESSION_VARS, "VIRTUAL_ENV", "POETRY_ACTIVE"]:
        assert gone not in env
    for k, v in KEPT_VARS.items():
        assert env[k] == v


@pytest.mark.parametrize(
    "builder", [agent_env, _framework_env, lambda: _factory_env(Path("/x"))], ids=["agent", "framework", "factory"]
)
def test_login_reaches_every_child(builder, monkeypatch):
    for k, v in {**SESSION_VARS, **KEPT_VARS}.items():
        monkeypatch.setenv(k, v)
    env = builder()
    for gone in SESSION_VARS:
        assert gone not in env
    for k, v in KEPT_VARS.items():
        assert env[k] == v


def test_is_claude_session_var_exact_login_name_only():
    assert is_claude_session_var("CLAUDE_CODE_OAUTH_TOKEN") is False
    assert is_claude_session_var("CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR") is True
    assert is_claude_session_var("CLAUDECODE") and is_claude_session_var("CLAUDE_PID")
    assert is_claude_session_var("CLAUDE_EFFORT") and is_claude_session_var("CLAUDE_CODE_X")
    assert not is_claude_session_var("CLAUDE_API_KEY")
    assert not is_claude_session_var("CLAUDE_CONFIG_DIR")


# --- Framework 4, 14: resolve_script ---------------------------------------------------------


def test_resolve_script_missing_raises_exact_message(tmp_path):
    with pytest.raises(FrameworkUnavailable) as exc:
        resolve_script(tmp_path, "foreman")
    assert str(exc.value) == f"framework script not found: {tmp_path}/modules/orchestrator/scripts/foreman.py"


def test_resolve_script_present_returns_path(tmp_path):
    root = make_root(tmp_path)
    assert resolve_script(root, "foreman") == root / "modules/orchestrator/scripts/foreman.py"


def test_scripts_registry():
    assert framework.SCRIPTS["check_carry"] == "modules/orchestrator/scripts/check_carry.py"
    assert set(framework.SCRIPTS) >= {"init", "plan", "foreman", "check_carry"}


# --- Framework 2, 3, 12, 14: preflight -------------------------------------------------------


def test_preflight_child_carries_resolved_root_not_decoy(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "/decoy-root")
    seen = tmp_path / "seen"
    fake_poetry(tmp_path, monkeypatch, f'echo "$DELTA_FRAMEWORK_ROOT" > {seen}; echo "$@" >> {seen}; echo help')
    script = preflight(root, "foreman")
    lines = seen.read_text().splitlines()
    assert lines[0] == str(root.resolve())
    assert lines[1] == f"run python {script} --help"


def test_run_script_child_carries_resolved_root_not_decoy(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "/decoy-root")
    fake_poetry(tmp_path, monkeypatch, 'echo "root=$DELTA_FRAMEWORK_ROOT"; echo "cwd=$(pwd -P)"')
    code, lines = collect(run_script, root, "foreman", [])
    assert code == 0
    assert lines[0] == f"root={root.resolve()}"
    assert lines[1] == f"cwd={root.resolve()}"


def test_preflight_nonzero_with_non_utf8_stderr(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    fake_poetry(tmp_path, monkeypatch, "printf 'bad\\377tail' >&2; exit 2")
    with pytest.raises(FrameworkUnavailable) as exc:
        preflight(root, "foreman")
    assert "poetry install" in str(exc.value)
    assert "bad\ufffdtail" in str(exc.value)


def test_preflight_timeout_message_by_value(tmp_path, monkeypatch):
    root = make_root(tmp_path)

    def boom(*a, **k):
        raise subprocess.TimeoutExpired(cmd="poetry", timeout=120)

    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(FrameworkUnavailable) as exc:
        preflight(root, "foreman")
    assert str(exc.value) == "framework environment unresponsive — try `poetry install`"


def test_probe_passes_timeout_cwd_and_bytes(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout=b"ok", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    preflight(root, "foreman")
    argv, kwargs = calls[0]
    assert argv[:3] == ["poetry", "run", "python"] and argv[-1] == "--help"
    assert kwargs["timeout"] == 120 and kwargs["cwd"] == root
    assert not kwargs.get("text") and not kwargs.get("universal_newlines")
    assert kwargs["env"]["DELTA_FRAMEWORK_ROOT"] == str(root.resolve())


# --- Framework 5: run_script -----------------------------------------------------------------


def test_run_script_streams_lines_and_returns_exit_code(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    fake_poetry(tmp_path, monkeypatch, 'echo "args: $@"; echo oops >&2; exit 7')
    code, lines = collect(run_script, root, "foreman", ["--build", "b1"])
    script = root / framework.SCRIPTS["foreman"]
    assert code == 7
    assert lines == [f"args: run python {script} --build b1", "oops"]


def test_run_script_missing_script_raises(tmp_path):
    with pytest.raises(FrameworkUnavailable):
        asyncio.run(run_script(tmp_path, "plan", [], lambda line: None))


# --- Framework 6, 7, 13, 16: _stream ---------------------------------------------------------


def test_stream_reaps_child_when_on_line_raises(tmp_path):
    pids = []

    def on_line(line):
        pids.append(int(line))
        raise ValueError("stop")

    code = "import os,sys,time\nprint(os.getpid(),flush=True)\ntime.sleep(60)"
    with pytest.raises(ValueError):
        asyncio.run(_stream(child(code), tmp_path, dict(os.environ), on_line))
    with pytest.raises(ProcessLookupError):
        os.kill(pids[0], 0)


def test_stream_handles_oversized_line_then_more(tmp_path):
    code = (
        "import sys\n"
        "sys.stdout.buffer.write(b'x'*200000+b'\\nafter\\nlast')\n"
        "sys.stdout.buffer.flush()"
    )
    lines: list[str] = []
    rc = asyncio.run(_stream(child(code), tmp_path, dict(os.environ), lines.append))
    assert rc == 0
    assert lines == ["x" * 200000, "after", "last"]


def test_stream_merges_stderr_with_replacement_char(tmp_path):
    code = "import sys\nsys.stderr.buffer.write(b'e\\xff\\n')\nsys.stderr.buffer.flush()"
    lines: list[str] = []
    asyncio.run(_stream(child(code), tmp_path, dict(os.environ), lines.append))
    assert lines == ["e\ufffd"]


def test_stream_splits_on_newline_alone_keeps_cr(tmp_path):
    code = "import sys\nsys.stdout.buffer.write(b'10%\\r90%\\r\\nend\\r')\nsys.stdout.buffer.flush()"
    lines: list[str] = []
    asyncio.run(_stream(child(code), tmp_path, dict(os.environ), lines.append))
    assert lines == ["10%\r90%\r", "end\r"]


def test_stream_returns_child_exit_code(tmp_path):
    lines: list[str] = []
    rc = asyncio.run(_stream(child("import sys; sys.exit(5)"), tmp_path, dict(os.environ), lines.append))
    assert rc == 5 and lines == []


def test_stream_stdin_devnull_only_when_asked(tmp_path):
    code = "import sys; print(repr(sys.stdin.read()))"
    _, lines = run_stream(child(code), devnull_stdin=True)
    assert lines == ["''"]


# --- Framework 8, 9: compose_up --------------------------------------------------------------


def test_compose_up_argv_cwd_and_exit_code(tmp_path, monkeypatch):
    s = SpyExec(returncodes=[3])
    monkeypatch.setattr(asyncio, "create_subprocess_exec", s)
    code, _ = collect(compose_up, tmp_path)
    argv, kwargs = s.calls[0]
    assert code == 3
    assert argv == ("docker", "compose", "up", "-d", "--build")
    assert Path(kwargs["cwd"]) == tmp_path
    assert kwargs["stderr"] == asyncio.subprocess.STDOUT


def test_compose_up_missing_docker_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(asyncio, "create_subprocess_exec", SpyExec(missing=True))
    with pytest.raises(FrameworkUnavailable, match="docker not found on PATH"):
        asyncio.run(compose_up(tmp_path, lambda line: None))


def test_compose_up_host_project_root_overrides_ambient(tmp_path, spy, monkeypatch):
    monkeypatch.setenv("HOST_PROJECT_ROOT", "/decoy-mount")
    monkeypatch.setenv("VIRTUAL_ENV", "/console/.venv")
    collect(compose_up, tmp_path)
    env = spy.calls[0][1]["env"]
    assert env["HOST_PROJECT_ROOT"] == str(tmp_path.resolve())
    assert "VIRTUAL_ENV" not in env


# --- Framework 10, 11: script_build_flag -----------------------------------------------------

USAGE = "usage: plan.py [-h] [--build BUILD]\n\noptions:\n"


def test_flag_project_only():
    assert script_build_flag(USAGE + "  -h, --help  show\n  --project PROJECT  the project\n", "x.py") == "--project"


def test_flag_build_only_and_both():
    assert script_build_flag(USAGE + "  --build BUILD  the build\n", "x.py") == "--build"
    both = USAGE + "  --project PROJECT  old\n  --build BUILD  new\n"
    assert script_build_flag(both, "x.py") == "--build"


def test_flag_build_in_prose_usage_or_wrap_is_no_row():
    text = (
        "usage: plan.py [-h] [--build BUILD] [--project P]\n\n"
        "options:\n"
        "  --project PROJECT  the project; pass\n"
        "                     --build instead on new scripts\n"
        "  --other X  uses --build for something --build\n"
    )
    assert script_build_flag(text, "x.py") == "--project"


def test_flag_short_alias_row():
    assert script_build_flag("options:\n  -b, --build BUILD  the build\n", "x.py") == "--build"


def test_flag_build_dir_is_not_build():
    text = "options:\n  --build-dir DIR  where\n  --project PROJECT  p\n"
    assert script_build_flag(text, "x.py") == "--project"


def test_flag_neither_raises_naming_script():
    with pytest.raises(FrameworkUnavailable) as exc:
        script_build_flag("options:\n  --build-dir DIR  d\n", "foreman.py")
    assert "foreman.py" in str(exc.value)
    assert "neither --build nor --project" in str(exc.value)


# --- Framework 12: preflight_flag ------------------------------------------------------------


@pytest.mark.parametrize("flag", ["--project", "--build"])
def test_preflight_flag_runs_help_once(flag, tmp_path, monkeypatch):
    root = make_root(tmp_path)
    counter = tmp_path / "count"
    fake_poetry(
        tmp_path, monkeypatch, f'echo x >> {counter}; printf "options:\\n  {flag} V  v\\n"'
    )
    assert preflight_flag(root, "foreman") == flag
    assert counter.read_text().splitlines() == ["x"]


def test_preflight_flag_no_poetry(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    empty = tmp_path / "emptybin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    with pytest.raises(FrameworkUnavailable, match="poetry not found on PATH"):
        preflight_flag(root, "foreman")


def test_preflight_flag_nonzero_never_returns_flag(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    fake_poetry(tmp_path, monkeypatch, 'printf "options:\\n  --build B  b\\n"; echo boom >&2; exit 1')
    with pytest.raises(FrameworkUnavailable) as exc:
        preflight_flag(root, "foreman")
    assert "boom" in str(exc.value) and "poetry install" in str(exc.value)


def test_preflight_flag_timeout(tmp_path, monkeypatch):
    root = make_root(tmp_path)

    def boom(*a, **k):
        raise subprocess.TimeoutExpired(cmd="poetry", timeout=120)

    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(FrameworkUnavailable) as exc:
        preflight_flag(root, "foreman")
    assert str(exc.value) == "framework environment unresponsive — try `poetry install`"


# --- Installers 1–6 --------------------------------------------------------------------------


def test_h1_host_install_shape_and_env(tmp_path, spy, monkeypatch):
    monkeypatch.setenv("VIRTUAL_ENV", "/console/.venv")
    monkeypatch.setenv("POETRY_ACTIVE", "1")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    collect(host_install, tmp_path)
    argv, kwargs = spy.calls[0]
    assert argv == ("poetry", "install", "--no-interaction")
    assert Path(kwargs["cwd"]) == tmp_path
    assert kwargs["stdin"] == asyncio.subprocess.DEVNULL
    for gone in ("VIRTUAL_ENV", "POETRY_ACTIVE", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
        assert gone not in kwargs["env"]


def test_h2_host_install_returns_nonzero_exit(tmp_path, monkeypatch):
    monkeypatch.setattr(asyncio, "create_subprocess_exec", SpyExec(returncodes=[9]))
    code, _ = collect(host_install, tmp_path)
    assert code == 9


def test_h3_host_install_without_poetry_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(asyncio, "create_subprocess_exec", SpyExec(missing=True))
    with pytest.raises(FrameworkUnavailable, match="poetry not found on PATH"):
        asyncio.run(host_install(tmp_path, lambda line: None))


def test_h4_venv_install_runs_venv_then_editable_install(tmp_path, spy, monkeypatch):
    monkeypatch.setenv("VIRTUAL_ENV", "/console/.venv")
    code, _ = collect(venv_install, tmp_path)
    assert code == 0
    assert [c[0] for c in spy.calls] == [
        (sys.executable, "-m", "venv", ".venv"),
        (str(tmp_path / ".venv" / "bin" / "pip"), "install", "-e", ".[dev]"),
    ]
    for _, kwargs in spy.calls:
        assert Path(kwargs["cwd"]) == tmp_path
        assert "VIRTUAL_ENV" not in kwargs["env"]


def test_h5_venv_install_stops_at_first_failure(tmp_path, monkeypatch):
    s = SpyExec(returncodes=[4, 0])
    monkeypatch.setattr(asyncio, "create_subprocess_exec", s)
    code, _ = collect(venv_install, tmp_path)
    assert code == 4
    assert len(s.calls) == 1


def test_h5_second_step_failure_code_returned(tmp_path, monkeypatch):
    s = SpyExec(returncodes=[0, 6])
    monkeypatch.setattr(asyncio, "create_subprocess_exec", s)
    code, _ = collect(venv_install, tmp_path)
    assert code == 6 and len(s.calls) == 2


def test_h6_host_direct_false_once_compose_file_exists(tmp_path):
    assert host_direct(tmp_path) is True
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    assert host_direct(tmp_path) is False
