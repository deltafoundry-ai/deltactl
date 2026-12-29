"""The framework seam. No test reaches a real `poetry`, `docker` or `claude`.

`PATH` holds only a directory of this module's own: the three boundaries are refusing stubs there
until a test puts a fake in their place. Real children are `sys.executable`.
"""

import asyncio
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from delta_console import framework
from delta_console.framework import (
    CLAUDE_LOGIN_VARS,
    SCRIPTS,
    SHELL_GUARD_VAR,
    FrameworkUnavailable,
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

OLD_HELP = "usage: plan.py [-h] --project PROJECT\n\noptions:\n  --project PROJECT  the build\n"
NEW_HELP = "usage: plan.py [-h] --build BUILD\n\noptions:\n  --build BUILD  the build\n"
TIMEOUT_MESSAGE = "framework environment unresponsive — try `poetry install`"


def _executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture(autouse=True)
def bin_dir(tmp_path, monkeypatch):
    path = tmp_path / "bin"
    path.mkdir()
    for name in ("poetry", "docker", "claude"):
        _executable(path / name, "#!/bin/sh\necho unstubbed boundary >&2\nexit 97\n")
    monkeypatch.setenv("PATH", str(path))
    return path


@pytest.fixture
def fake_poetry(bin_dir):
    """A `poetry` whose `run python <script> ...` runs the script with this interpreter."""
    _executable(
        bin_dir / "poetry",
        '#!/bin/sh\n[ "$1 $2" = "run python" ] || exit 98\nshift 2\n'
        f'exec {shlex.quote(sys.executable)} "$@"\n',
    )


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "root"
    (path / "modules" / "orchestrator" / "scripts").mkdir(parents=True)
    return path


def _script(root: Path, key: str, body: str) -> Path:
    path = root / SCRIPTS[key]
    path.write_text(body, encoding="utf-8")
    return path


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


async def _lines_of(code: str, cwd: Path) -> tuple[int, list[str]]:
    lines: list[str] = []
    result = await framework._stream(_python(code), cwd, dict(os.environ), lines.append)
    return result, lines


class _FakeProcess:
    def __init__(self, output: bytes, code: int):
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(output)
        self.stdout.feed_eof()
        self.returncode = None
        self._code = code

    async def wait(self):
        self.returncode = self._code
        return self._code

    def kill(self):
        pass


class _Spawner:
    """Stands in for `create_subprocess_exec`: records each call and ends with the next code."""

    def __init__(self):
        self.calls: list[tuple[list[str], dict]] = []
        self.codes: list[int] = []
        self.output = b""

    async def __call__(self, *argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        return _FakeProcess(self.output, self.codes.pop(0) if self.codes else 0)


@pytest.fixture
def spawned(monkeypatch):
    spawner = _Spawner()
    monkeypatch.setattr(framework.asyncio, "create_subprocess_exec", spawner)
    return spawner


def test_script_registry():
    assert SCRIPTS.items() >= {
        "init": "modules/orchestrator/scripts/init.py",
        "plan": "modules/orchestrator/scripts/plan.py",
        "foreman": "modules/orchestrator/scripts/foreman.py",
        "check_carry": "modules/orchestrator/scripts/check_carry.py",
    }.items()
    assert issubclass(FrameworkUnavailable, RuntimeError)
    assert SHELL_GUARD_VAR == "DELTA_SHELL_GUARD"
    assert CLAUDE_LOGIN_VARS == ("CLAUDE_CODE_OAUTH_TOKEN",)


# Framework 1


def test_framework_env_drops_session_and_virtualenv_variables(monkeypatch):
    dropped = [
        "VIRTUAL_ENV",
        "POETRY_ACTIVE",
        "DELTA_SHELL_GUARD",
        "CLAUDECODE",
        "CLAUDE_PID",
        "CLAUDE_EFFORT",
        "CLAUDE_CODE_ENTRYPOINT",
    ]
    kept = ["CLAUDE_API_KEY", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN"]
    for name in dropped + kept:
        monkeypatch.setenv(name, f"value-of-{name}")

    env = framework._framework_env()

    assert not set(dropped) & env.keys()
    assert {name: env[name] for name in kept} == {name: f"value-of-{name}" for name in kept}


# Framework 2

_DUMP_ROOT_VAR = (
    "import os, pathlib\n"
    "pathlib.Path('seen_root').write_text(os.environ['DELTA_FRAMEWORK_ROOT'])\n"
)


@pytest.fixture
def linked_root(root, tmp_path, monkeypatch, fake_poetry):
    """An unresolved path to the root, with a decoy exported."""
    link = tmp_path / "linked-root"
    link.symlink_to(root)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(tmp_path / "decoy-root"))
    _script(root, "plan", _DUMP_ROOT_VAR)
    return link


def test_preflight_child_carries_the_resolved_root(root, linked_root):
    assert preflight(linked_root, "plan") == linked_root / SCRIPTS["plan"]
    assert (root / "seen_root").read_text() == str(root.resolve())


async def test_run_script_child_carries_the_resolved_root(root, linked_root):
    assert await run_script(linked_root, "plan", [], lambda line: None) == 0
    assert (root / "seen_root").read_text() == str(root.resolve())


# Framework 3


def test_preflight_failure_with_a_non_utf8_stderr_byte(root, fake_poetry):
    _script(root, "plan", "import sys\nsys.stderr.buffer.write(b'bad \\xff byte\\n')\nsys.exit(1)\n")

    with pytest.raises(FrameworkUnavailable) as caught:
        preflight(root, "plan")

    assert "bad \ufffd byte" in str(caught.value)
    assert "poetry install" in str(caught.value)


# Framework 4


def test_resolve_script_refuses_a_missing_script(root):
    with pytest.raises(FrameworkUnavailable):
        resolve_script(root, "plan")

    path = _script(root, "plan", "")
    assert resolve_script(root, "plan") == path


# Framework 5


async def test_run_script_streams_lines_and_returns_the_exit_code(root, fake_poetry):
    script = _script(
        root,
        "foreman",
        "import os, sys\n"
        "print(sys.argv[0]); print(os.getcwd()); print(sys.argv[1:], flush=True)\n"
        "print('to stderr', file=sys.stderr)\n"
        "sys.exit(7)\n",
    )
    lines: list[str] = []

    code = await run_script(root, "foreman", ["--thread", "t 1"], lines.append)

    assert code == 7
    assert lines == [str(script), str(root.resolve()), "['--thread', 't 1']", "to stderr"]


async def test_run_script_inherits_stdin(root, spawned):
    script = _script(root, "foreman", "")

    await run_script(root, "foreman", ["--x"], lambda line: None)

    ((argv, kwargs),) = spawned.calls
    assert argv == ["poetry", "run", "python", str(script), "--x"]
    assert kwargs["cwd"] == root
    assert kwargs["stdin"] is None


# Framework 6

_PID_THEN_SLEEP = "import os, time\nprint(os.getpid(), flush=True)\ntime.sleep(60)\n"


def _assert_gone(pid: int) -> None:
    # A zombie still answers signal 0, so this also shows the child was reaped.
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_a_raising_on_line_kills_and_reaps_the_child(tmp_path):
    pids: list[int] = []

    def on_line(line):
        pids.append(int(line))
        raise KeyError("stop here")

    with pytest.raises(KeyError):
        await framework._stream(_python(_PID_THEN_SLEEP), tmp_path, dict(os.environ), on_line)

    _assert_gone(pids[0])


async def test_a_cancelled_stream_kills_and_reaps_the_child(tmp_path):
    pids: list[int] = []
    started = asyncio.Event()

    def on_line(line):
        pids.append(int(line))
        started.set()

    task = asyncio.create_task(
        framework._stream(_python(_PID_THEN_SLEEP), tmp_path, dict(os.environ), on_line)
    )
    await asyncio.wait_for(started.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    _assert_gone(pids[0])


# Framework 7


async def test_a_line_past_64_kib_is_one_line(tmp_path):
    code, lines = await _lines_of(
        "import sys\nsys.stdout.write('x' * 200000 + '\\n' + 'after\\n' + 'last')\n", tmp_path
    )

    assert code == 0
    assert lines == ["x" * 200000, "after", "last"]


# Framework 8


async def test_compose_up_runs_docker_in_the_target(tmp_path, bin_dir):
    _executable(bin_dir / "docker", '#!/bin/sh\necho "$@"\npwd -P\necho warned >&2\nexit 3\n')
    target = tmp_path / "target"
    target.mkdir()
    lines: list[str] = []

    code = await compose_up(target, lines.append)

    assert code == 3
    assert lines == ["compose up -d --build", str(target.resolve()), "warned"]


async def test_compose_up_passes_its_argv_cwd_and_stdin(tmp_path, spawned):
    await compose_up(tmp_path, lambda line: None)

    ((argv, kwargs),) = spawned.calls
    assert argv == ["docker", "compose", "up", "-d", "--build"]
    assert kwargs["cwd"] == tmp_path
    assert kwargs["stdin"] is None


async def test_compose_up_without_docker(tmp_path, bin_dir):
    (bin_dir / "docker").unlink()

    with pytest.raises(FrameworkUnavailable) as caught:
        await compose_up(tmp_path, lambda line: None)

    assert str(caught.value) == "docker not found on PATH — cannot start the target runtime"


# Framework 9


async def test_compose_up_overrides_an_ambient_host_project_root(tmp_path, monkeypatch, spawned):
    monkeypatch.setenv("HOST_PROJECT_ROOT", str(tmp_path / "decoy-root"))
    monkeypatch.setenv("VIRTUAL_ENV", "/console-venv")
    target = tmp_path / "sub" / ".." / "target"

    await compose_up(target, lambda line: None)

    env = spawned.calls[0][1]["env"]
    assert env["HOST_PROJECT_ROOT"] == str(target.resolve())
    assert "VIRTUAL_ENV" not in env


# Framework 10


@pytest.mark.parametrize(
    ("help_text", "flag"),
    [
        pytest.param(OLD_HELP, "--project", id="only-project"),
        pytest.param(NEW_HELP, "--build", id="build"),
        pytest.param("  --project P  x\n  --build BUILD  y\n", "--build", id="both"),
        pytest.param(
            "usage: plan.py [-h] [--build BUILD]\n"
            "               --build BUILD\n\n"
            "Prefer --build over the old flag.\n"
            "  Name it with --build.\n\n"
            "options:\n"
            "  --project PROJECT  replaces\n"
            "                        --build of old\n",
            "--project",
            id="build-only-in-prose",
        ),
        pytest.param("options:\n  -b, --build BUILD  x\n", "--build", id="short-and-long"),
        pytest.param(
            "  --build-dir DIR  x\n  --project PROJECT  y\n", "--project", id="longer-option"
        ),
    ],
)
def test_script_build_flag_reads_the_option_rows(help_text, flag):
    assert script_build_flag(help_text, "plan.py") == flag


# Framework 11


def test_script_build_flag_with_neither_row():
    with pytest.raises(FrameworkUnavailable) as caught:
        script_build_flag("usage: plan.py --build B --project P\n  --thread T\n", "plan.py")

    assert str(caught.value).startswith("plan.py ")
    assert "neither --build nor --project" in str(caught.value)


# Framework 12


@pytest.mark.parametrize(
    ("help_text", "flag"), [(OLD_HELP, "--project"), (NEW_HELP, "--build")], ids=["old", "new"]
)
def test_preflight_flag_runs_help_once(root, fake_poetry, help_text, flag):
    _script(
        root,
        "plan",
        "import sys\n"
        "with open('calls', 'a') as log:\n"
        "    log.write(repr(sys.argv[1:]) + '\\n')\n"
        f"sys.stdout.write({help_text!r})\n",
    )

    assert preflight_flag(root, "plan") == flag
    assert (root / "calls").read_text() == "['--help']\n"


def test_preflight_flag_without_poetry(root, bin_dir):
    _script(root, "plan", "")
    (bin_dir / "poetry").unlink()

    with pytest.raises(FrameworkUnavailable, match="poetry not found on PATH"):
        preflight_flag(root, "plan")


def test_preflight_flag_with_a_failing_help(root, fake_poetry):
    _script(
        root,
        "plan",
        f"import sys\nsys.stdout.write({NEW_HELP!r})\nsys.stderr.write('boom\\n')\nsys.exit(1)\n",
    )

    with pytest.raises(FrameworkUnavailable) as caught:
        preflight_flag(root, "plan")

    assert "boom" in str(caught.value)
    assert "poetry install" in str(caught.value)


def _time_out(monkeypatch) -> list[dict]:
    calls: list[dict] = []

    def run(argv, **kwargs):
        calls.append({"argv": argv, **kwargs})
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(framework.subprocess, "run", run)
    return calls


def test_preflight_flag_that_times_out(root, monkeypatch):
    _script(root, "plan", "")
    _time_out(monkeypatch)

    with pytest.raises(FrameworkUnavailable) as caught:
        preflight_flag(root, "plan")

    assert str(caught.value) == TIMEOUT_MESSAGE


# Framework 13


async def test_stderr_is_merged_and_a_bad_byte_is_replaced(tmp_path):
    code, lines = await _lines_of("import os\nos.write(2, b'e\\xff\\n')\n", tmp_path)

    assert code == 0
    assert lines == ["e\ufffd"]


# Framework 14


def test_the_missing_script_message(root):
    with pytest.raises(FrameworkUnavailable) as caught:
        resolve_script(root, "foreman")

    assert str(caught.value) == (
        f"framework script not found: {root}/modules/orchestrator/scripts/foreman.py"
    )


def test_the_timeout_message(root, monkeypatch):
    script = _script(root, "plan", "")
    calls = _time_out(monkeypatch)

    with pytest.raises(FrameworkUnavailable) as caught:
        preflight(root, "plan")

    assert str(caught.value) == TIMEOUT_MESSAGE
    (call,) = calls
    assert call["argv"] == ["poetry", "run", "python", str(script), "--help"]
    assert call["cwd"] == root
    assert call["timeout"] == 120
    assert call["capture_output"] is True
    assert not call.get("text")


# Framework 15

_DROPPED_SESSION = (
    "DELTA_SHELL_GUARD",
    "CLAUDECODE",
    "CLAUDE_PID",
    "CLAUDE_EFFORT",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR",
)
_KEPT_LOGIN = ("CLAUDE_API_KEY", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN")


@pytest.fixture
def claude_session(monkeypatch):
    for name in _DROPPED_SESSION + _KEPT_LOGIN:
        monkeypatch.setenv(name, f"value-of-{name}")


def _assert_login_only(env: dict[str, str]) -> None:
    assert not set(_DROPPED_SESSION) & env.keys()
    for name in _KEPT_LOGIN:
        assert env[name] == f"value-of-{name}"
    assert env["PATH"] == os.environ["PATH"]


def test_agent_env_keeps_the_login(claude_session, monkeypatch):
    monkeypatch.setenv("VIRTUAL_ENV", "/console-venv")

    env = agent_env()

    _assert_login_only(env)
    assert env["VIRTUAL_ENV"] == "/console-venv"


def test_framework_env_keeps_the_login(claude_session):
    _assert_login_only(framework._framework_env())


def test_factory_env_keeps_the_login(claude_session, tmp_path):
    env = framework._factory_env(tmp_path)

    _assert_login_only(env)
    assert env["DELTA_FRAMEWORK_ROOT"] == str(tmp_path.resolve())


def test_only_the_exact_login_name_is_exempt():
    assert is_claude_session_var("CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR") is True
    assert is_claude_session_var("CLAUDE_CODE_OAUTH_TOKEN") is False


# Framework 16


async def test_stream_splits_on_newline_alone(tmp_path):
    code, lines = await _lines_of("import os\nos.write(1, b'10%\\r90%\\r\\nend\\r')\n", tmp_path)

    assert code == 0
    assert lines == ["10%\r90%\r", "end\r"]


# Installers 1-6


def test_host_install_spawn(tmp_path, monkeypatch, spawned):
    for name in ("VIRTUAL_ENV", "POETRY_ACTIVE", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
        monkeypatch.setenv(name, "ambient")

    asyncio.run(host_install(tmp_path, lambda line: None))

    ((argv, kwargs),) = spawned.calls
    assert argv == ["poetry", "install", "--no-interaction"]
    assert kwargs["cwd"] == tmp_path
    assert kwargs["stdin"] == asyncio.subprocess.DEVNULL
    assert not {"VIRTUAL_ENV", "POETRY_ACTIVE", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"} & set(
        kwargs["env"]
    )


@pytest.mark.parametrize("status", [0, 5])
async def test_host_install_returns_the_exit_code(tmp_path, bin_dir, status):
    _executable(bin_dir / "poetry", f"#!/bin/sh\necho installing\nexit {status}\n")
    lines: list[str] = []

    assert await host_install(tmp_path, lines.append) == status
    assert lines == ["installing"]


async def test_host_install_without_poetry(tmp_path, bin_dir):
    (bin_dir / "poetry").unlink()

    with pytest.raises(FrameworkUnavailable) as caught:
        await host_install(tmp_path, lambda line: None)

    assert str(caught.value) == (
        "poetry not found on PATH — cannot install the target's host environment"
    )


async def test_venv_install_runs_the_venv_then_the_editable_install(
    tmp_path, monkeypatch, spawned
):
    monkeypatch.setenv("VIRTUAL_ENV", "/console-venv")

    assert await venv_install(tmp_path, lambda line: None) == 0

    assert [argv for argv, _ in spawned.calls] == [
        [sys.executable, "-m", "venv", ".venv"],
        [str(tmp_path / ".venv" / "bin" / "pip"), "install", "-e", ".[dev]"],
    ]
    for _, kwargs in spawned.calls:
        assert kwargs["cwd"] == tmp_path
        assert kwargs["stdin"] == asyncio.subprocess.DEVNULL
        assert "VIRTUAL_ENV" not in kwargs["env"]


@pytest.mark.parametrize(
    ("codes", "result", "steps"),
    [([4, 0], 4, 1), ([0, 6], 6, 2)],
    ids=["venv-fails", "pip-fails"],
)
async def test_venv_install_stops_at_the_first_failure(tmp_path, spawned, codes, result, steps):
    spawned.codes = list(codes)

    assert await venv_install(tmp_path, lambda line: None) == result
    assert len(spawned.calls) == steps


def test_host_direct_is_false_once_a_compose_file_exists(tmp_path):
    assert host_direct(tmp_path) is True

    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")

    assert host_direct(tmp_path) is False
