"""Operator gate runs (DeltaConsoleCore §4.6 REQUIRED 1–44).

No test here reaches `docker`, `claude` or `poetry`: `PATH` holds `git` alone, and every daemon
answer comes from a fake `run` that answers by argv. Gate scripts that run for real are tiny
Python children run with `sys.executable`; git calls run the real `git` in a temporary repository.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from delta_console import gate
from delta_console.cli import main, parse_arguments
from delta_console.commands import core
from delta_console.gate import (
    ARCHIVE_DIR,
    RUNS_DIR,
    ContainerMount,
    GateScript,
    PreflightCheck,
    acquire_run_lock,
    apply_cleanup,
    archive_subjects,
    check_build_venv,
    check_network_headroom,
    check_runtime_container,
    cmd_gate_cleanup,
    cmd_gate_preflight,
    cmd_gate_run,
    cmd_gate_status,
    discover_gate_scripts,
    docker_container_mounts,
    plan_cleanup,
    release_run_lock,
    run_gate_script,
    select_gate_scripts,
    snake_case,
    staged_inputs,
    stripped_calling_session,
    subject_projects,
)
from tests.gitrepo import git, init_repo

NAME = "b1"
REAL_RUN = subprocess.run
GIT_BIN = shutil.which("git")
FIXED = datetime(2026, 11, 30, 18, 0, 0, tzinfo=timezone.utc)
STAMP = "20261130T180000Z"
DECOY_SECRET = "sk-decoy-value-7f3e91"


# --------------------------------------------------------------------------------------------
# Isolation
# --------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def only_git_on_path(tmp_path_factory, monkeypatch):
    """`PATH` holds `git` alone: a stray `docker`, `claude` or `poetry` call cannot start."""
    bin_dir = tmp_path_factory.mktemp("only-git-bin")
    (bin_dir / "git").symlink_to(GIT_BIN)
    monkeypatch.setenv("PATH", str(bin_dir))


@pytest.fixture(autouse=True)
def no_calling_session(monkeypatch):
    """No Claude session, shell guard or pyenv variable of the shell running the suite leaks in."""
    for name in list(os.environ):
        if name == "DELTA_SHELL_GUARD" or name.startswith("CLAUDE") or name.startswith("PYENV"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("HOST_PROJECT_ROOT", raising=False)


@pytest.fixture(autouse=True)
def no_layout_check(monkeypatch):
    """M8's layout check (tested in `test_layout.py`) answers `nothing checked` for these builds."""
    from delta_console.layout import LayoutResult

    def nothing(build_dir, framework_root):
        return LayoutResult(source="no directives", directives=[], owned=0, violations=[])

    monkeypatch.setitem(gate.cmd_gate_run.__kwdefaults__, "layout", nothing)


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "gate test")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "gate@test.invalid")


# --------------------------------------------------------------------------------------------
# Fixtures and fakes
# --------------------------------------------------------------------------------------------


def make_root(tmp_path: Path, name: str = NAME) -> tuple[Path, Path]:
    root = (tmp_path / "fw-root").resolve()
    build = root / "data" / name
    (build / "scripts").mkdir(parents=True)
    return root, build


def write_script(build: Path, name: str, body: str) -> Path:
    path = build / "scripts" / name
    path.write_text(body)
    return path


def ok(stdout: str = "", rc: int = 0, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], rc, stdout, stderr)


class Daemon:
    """A fake `run` answering docker, poetry and (through the real git) git calls by argv."""

    def __init__(self, containers=(), *, venv: str | None = None):
        self.containers: list[ContainerMount] = list(containers)
        self.networks: dict[str, str] = {}
        self.network_users: dict[str, list[str]] = {}
        self.images: dict[str, list[str]] = {}
        self.probes: set[str] = set()
        self.venv = venv
        self.calls: list[tuple[list[str], dict]] = []
        self.fail: list = []

    def add_network(self, name: str, project: str, users=()):
        self.networks[name] = project
        self.network_users[name] = list(users)

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        self.calls.append((argv, kwargs))
        for hook in self.fail:
            answer = hook(argv)
            if isinstance(answer, BaseException):
                raise answer
            if answer is not None:
                return answer
        if argv[0] == "git":
            return REAL_RUN(argv, **kwargs)
        if argv[:4] == ["poetry", "env", "info", "-p"]:
            return ok(f"{self.venv}\n") if self.venv else ok(rc=1, stderr="no env")
        assert argv[0] == "docker", argv
        return self._docker(argv[1:])

    def _docker(self, args):
        names = [c.name for c in self.containers]
        if args == ["ps", "-aq"]:
            return ok("".join(f"{n}\n" for n in names))
        if args[:2] == ["inspect", "--format"]:
            lines = []
            for ident in args[3:]:
                c = next(c for c in self.containers if c.name == ident)
                lines.append(f"/{c.name}\t{c.state}\t{c.modules_source}\t{c.project}\n")
            return ok("".join(lines))
        if args[:3] == ["network", "ls", "--filter"]:
            project = args[3].rsplit("=", 1)[1]
            return ok("".join(f"{n}\n" for n, p in self.networks.items() if p == project))
        if args[:3] == ["ps", "-a", "--filter"] and args[3].startswith("network="):
            return ok("".join(f"{u}\n" for u in self.network_users[args[3].split("=", 1)[1]]))
        if args[:3] == ["ps", "-a", "--filter"] and args[3].startswith("ancestor="):
            return ok("".join(f"{u}\n" for u in self.images.get(args[3].split("=", 1)[1], [])))
        if args[:3] == ["image", "ls", "-q"]:
            return ok("sha256:abc\n" if args[3] in self.images else "")
        if args[:2] == ["rm", "-f"]:
            self.containers = [c for c in self.containers if c.name != args[2]]
            return ok(args[2] + "\n")
        if args[:2] == ["network", "create"]:
            self.probes.add(args[-1])
            return ok("id\n")
        if args[:2] == ["network", "rm"]:
            for name in args[2:]:
                self.probes.discard(name)
                self.networks.pop(name, None)
            return ok()
        if args[:2] == ["image", "rm"]:
            self.images.pop(args[2], None)
            return ok()
        raise AssertionError(f"unexpected docker call: {args}")

    def docker_calls(self) -> list[list[str]]:
        return [argv for argv, _ in self.calls if argv[0] == "docker"]


def fail_on(prefix, answer):
    """A `Daemon.fail` hook answering `answer` for an argv starting with `prefix`."""
    prefix = list(prefix)

    def hook(argv):
        return answer if argv[: len(prefix)] == prefix else None

    return hook


def all_tools(name):
    return f"/fake/bin/{name}"


# --------------------------------------------------------------------------------------------
# 1–2: discovery and selection
# --------------------------------------------------------------------------------------------


def test_01_discovery_orders_and_ignores(tmp_path):
    _, build = make_root(tmp_path)
    for name in (
        "verify_sd10_last.py",
        "verify_sd03b_two.py",
        "verify_sd01_first.py",
        "verify_sd03a_one.py",
        "verify_sd02_second.py",
        "verify.py",
        "verify_template.py",
        "verify_sd04_notes.txt",
    ):
        write_script(build, name, "")
    found = discover_gate_scripts(build)
    assert [s.path.name for s in found] == [
        "verify_sd01_first.py",
        "verify_sd02_second.py",
        "verify_sd03a_one.py",
        "verify_sd03b_two.py",
        "verify_sd10_last.py",
    ]
    assert [s.sd_id for s in found] == ["SD01", "SD02", "SD03a", "SD03b", "SD10"]
    assert found[2].report_name == "GATE_SD03a_OPERATOR_PASS.md"


def test_02_every_spelling_selects_one_script(tmp_path):
    _, build = make_root(tmp_path)
    for name in ("verify_sd01_a.py", "verify_sd03a_b.py", "verify_sd03b_c.py"):
        write_script(build, name, "")
    scripts = discover_gate_scripts(build)
    for spelling in ("sd03a", "SD-03a", "SD_03A", "03a", "3a", "SD3a"):
        assert [s.path.name for s in select_gate_scripts(scripts, [spelling])] == [
            "verify_sd03a_b.py"
        ]
    picked = select_gate_scripts(scripts, ["3b", "sd01", "SD03B"])
    assert [s.path.name for s in picked] == ["verify_sd03b_c.py", "verify_sd01_a.py"]
    assert select_gate_scripts(scripts, None) == scripts
    with pytest.raises(ValueError) as exc:
        select_gate_scripts(scripts, ["sd99"])
    assert "SD01, SD03a, SD03b" in str(exc.value)


# --------------------------------------------------------------------------------------------
# 3: archiving
# --------------------------------------------------------------------------------------------


def test_03_archive_moves_subjects_and_refuses(tmp_path):
    _, build = make_root(tmp_path)
    data = build / "data"
    (data / "subj1" / "modules").mkdir(parents=True)
    (data / "subj2").mkdir()
    (data / "threads.db").write_text("db")
    (data / ARCHIVE_DIR / "old_run" / "kept").mkdir(parents=True)

    with pytest.raises(RuntimeError, match="subj2-delta-1"):
        archive_subjects(build, "L1", running=lambda: ["other", "subj2-delta-1"])
    assert (data / "subj1").is_dir() and (data / "subj2").is_dir()
    assert not (data / ARCHIVE_DIR / "L1").exists()

    (data / ARCHIVE_DIR / "taken" / "x").mkdir(parents=True)
    (data / ARCHIVE_DIR / "taken" / "x" / "f").write_text("keep")
    with pytest.raises(RuntimeError, match="taken"):
        archive_subjects(build, "taken", running=lambda: [])
    assert (data / "subj1").is_dir() and (data / "subj2").is_dir()
    assert sorted(p.name for p in (data / ARCHIVE_DIR / "taken").iterdir()) == ["x"]
    assert (data / ARCHIVE_DIR / "taken" / "x" / "f").read_text() == "keep"

    target = archive_subjects(build, "L2", running=lambda: [])
    assert target == data / ARCHIVE_DIR / "L2"
    assert sorted(p.name for p in target.iterdir()) == ["subj1", "subj2"]
    assert (data / "threads.db").read_text() == "db"
    assert (data / ARCHIVE_DIR / "old_run" / "kept").is_dir()
    assert sorted(p.name for p in data.iterdir()) == [ARCHIVE_DIR, "threads.db"]
    assert archive_subjects(build, "L3", running=lambda: []) is None


# --------------------------------------------------------------------------------------------
# 4: one real child
# --------------------------------------------------------------------------------------------

PROBE = """\
import os, sys
print("cwd=" + os.getcwd())
print("HPR=" + os.environ.get("HOST_PROJECT_ROOT", "<unset>"))
print("DFR=" + os.environ.get("DELTA_FRAMEWORK_ROOT", "<unset>"))
print("VENV=" + os.environ.get("VIRTUAL_ENV", "<unset>"))
print("UNBUF=" + os.environ.get("PYTHONUNBUFFERED", "<unset>"))
print("PYENV=" + os.environ.get("PYENV_VERSION", "<unset>") + "," + os.environ.get("PYENV_DIR", "<unset>"))
print("CFG=" + os.environ.get("CLAUDE_CONFIG_DIR", "<unset>"))
print("STDIN=" + repr(sys.stdin.read()))
sys.exit(3)
"""


def _values(text: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def test_04_real_child_env_cwd_and_tee(tmp_path, monkeypatch):
    root, build = make_root(tmp_path)
    script_path = write_script(build, "verify_sd01_probe.py", PROBE)
    monkeypatch.setenv("HOST_PROJECT_ROOT", "/decoy-host-root")
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "/decoy-framework-root")
    monkeypatch.setenv("VIRTUAL_ENV", "/decoy-venv")
    monkeypatch.setenv("PYENV_VERSION", "3.9.decoy")
    monkeypatch.setenv("PYENV_DIR", "/decoy-pyenv-dir")
    out = io.StringIO()
    log = build / RUNS_DIR / "probe.log"
    script = GateScript(path=script_path, num=1, suffix="")
    rc = run_gate_script(script, build, log, out=out)
    assert rc == 3
    assert out.getvalue() == log.read_text()
    seen = _values(out.getvalue())
    assert seen["cwd"] == str(build.resolve())
    assert seen["HPR"] == str(build.resolve())
    assert seen["DFR"] == str(build.resolve())
    assert seen["VENV"] == "<unset>"
    assert seen["UNBUF"] == "1"
    assert seen["PYENV"] == "<unset>,<unset>"
    assert seen["STDIN"] == "''"

    # Through cmd_gate_run, which passes the framework root: a factory script keeps the build's.
    out2 = io.StringIO()
    assert cmd_gate_run(root, NAME, out=out2, running=lambda: [], clock=lambda: FIXED) == 1
    assert _values(out2.getvalue())["DFR"] == str(build.resolve())


def test_04_non_utf8_byte_is_replaced(tmp_path):
    _, build = make_root(tmp_path)
    path = write_script(
        build,
        "verify_sd01_bytes.py",
        "import sys\nsys.stdout.buffer.write(b'bad \\xff byte\\n')\nsys.exit(5)\n",
    )
    out = io.StringIO()
    log = build / RUNS_DIR / "bytes.log"
    assert run_gate_script(GateScript(path, 1, ""), build, log, out=out) == 5
    assert "bad � byte\n" in out.getvalue()
    assert "bad � byte\n" in log.read_text(encoding="utf-8")


class FakeProc:
    def __init__(self, chunks=(b"line\n",), rc=0, interrupt=False, hang=False):
        self._chunks = list(chunks)
        self._rc = rc
        self._interrupt = interrupt
        self._hang = hang
        self.returncode = None
        self.waits: list = []
        self.killed = False
        proc = self

        class Stdout:
            def __iter__(self):
                yield from proc._chunks
                if proc._interrupt:
                    raise KeyboardInterrupt

            def close(self):
                pass

        self.stdout = Stdout()

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self._hang and timeout is not None and not self.killed:
            raise subprocess.TimeoutExpired("child", timeout)
        self.returncode = -9 if self.killed else self._rc
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True


class PopenSpy:
    def __init__(self, **proc_kwargs):
        self.calls: list[tuple[list, dict]] = []
        self.procs: list[FakeProc] = []
        self.proc_kwargs = proc_kwargs

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        proc = FakeProc(**self.proc_kwargs)
        self.procs.append(proc)
        return proc


def test_04_popen_spy_streams_and_default_interpreter(tmp_path, monkeypatch):
    _, build = make_root(tmp_path)
    path = write_script(build, "verify_sd01_x.py", "")
    monkeypatch.setenv("PYENV_VERSION", "3.9.decoy")
    monkeypatch.setenv("PYENV_DIR", "/decoy-pyenv-dir")
    spy = PopenSpy()
    monkeypatch.setattr(subprocess, "Popen", spy)
    run_gate_script(GateScript(path, 1, ""), build, build / RUNS_DIR / "x.log", out=io.StringIO())
    argv, kwargs = spy.calls[0]
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.PIPE
    assert kwargs["stderr"] is subprocess.STDOUT
    assert "text" not in kwargs and "universal_newlines" not in kwargs
    assert argv[0] == sys.executable and os.path.isabs(argv[0])
    assert "PYENV_VERSION" not in kwargs["env"] and "PYENV_DIR" not in kwargs["env"]


def test_04_python_flag_parses_against_cwd(tmp_path, monkeypatch):
    unrelated = tmp_path / "unrelated"
    (unrelated / "venv" / "bin").mkdir(parents=True)
    link = unrelated / "venv" / "bin" / "python"
    link.symlink_to(sys.executable)
    monkeypatch.chdir(unrelated)
    args = parse_arguments(["gate", "run", "--build", NAME, "--python", "venv/bin/python"])
    assert args.python == os.path.join(os.getcwd(), "venv", "bin", "python")
    assert args.python != os.path.realpath(args.python)

    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    args = parse_arguments(["gate", "run", "--build", NAME, "--python", "~/venv/bin/python"])
    assert args.python == str(home / "venv" / "bin" / "python")

    args = parse_arguments(["gate", "run", "--build", NAME, "--python", "python3.12"])
    assert args.python == "python3.12"
    assert parse_arguments(["gate", "run", "--build", NAME]).python is None


# --------------------------------------------------------------------------------------------
# 5–7: gate run sequences
# --------------------------------------------------------------------------------------------

CREATE_DUMMY = "import os\nos.makedirs('data/dummy-target', exist_ok=True)\nprint('made')\n"
REPORT_DUMMY = (
    "import os, sys\nexists = os.path.isdir('data/dummy-target')\n"
    "print('dummy-target exists:', exists)\nsys.exit(0 if exists else 1)\n"
)


def _rows(build: Path) -> list[str]:
    index = build / RUNS_DIR / "RUNS.md"
    return [
        line
        for line in index.read_text().splitlines()
        if line.startswith("| ") and not line.startswith("| started")
    ]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ticking_clock():
    seconds = iter(range(0, 10_000))
    return lambda: datetime(2026, 11, 30, 18, 0, next(seconds) % 60, tzinfo=timezone.utc)


def test_05_archives_between_scripts_and_records_rows(tmp_path):
    root, build = make_root(tmp_path)
    first = write_script(build, "verify_sd01_make.py", CREATE_DUMMY)
    second = write_script(build, "verify_sd02_check.py", REPORT_DUMMY)
    out = io.StringIO()
    rc = cmd_gate_run(root, NAME, out=out, running=lambda: [], clock=ticking_clock())
    assert rc == 1
    assert "dummy-target exists: False" in out.getvalue()
    rows = _rows(build)
    assert len(rows) == 2
    assert "`verify_sd01_make.py` | 1 | exit 0 |" in rows[0]
    assert "`verify_sd02_check.py` | 1 | exit 1 |" in rows[1]
    assert rows[0].endswith(f"`{_sha(first)}` |")
    assert rows[1].endswith(f"`{_sha(second)}` |")
    assert "_verify_sd02_check`" in rows[1]  # the dummy target was archived before it

    first.write_text(CREATE_DUMMY + "print('edited')\n")
    assert cmd_gate_run(root, NAME, ["sd01"], out=io.StringIO(), running=lambda: [],
                        clock=ticking_clock()) == 0
    rows = _rows(build)
    assert len(rows) == 3
    assert "`verify_sd01_make.py` | 2 | exit 0 |" in rows[2]
    assert rows[2].endswith(f"`{_sha(first)}` |")
    assert _sha(first) not in rows[0]


def test_05_same_second_runs_never_share_a_log_or_archive(tmp_path):
    root, build = make_root(tmp_path)
    write_script(build, "verify_sd01_x.py", "print('run')\n")
    stem = "verify_sd01_x"
    runs = build / RUNS_DIR
    archive = build / "data" / ARCHIVE_DIR
    for subject in ("subjA", "subjB"):
        (build / "data" / subject).mkdir(parents=True)
        assert cmd_gate_run(root, NAME, out=io.StringIO(), running=lambda: [],
                            clock=lambda: FIXED) == 0
    assert (runs / f"{stem}_{STAMP}.log").is_file()
    assert (runs / f"{stem}_{STAMP}-2.log").is_file()
    assert (archive / f"{STAMP}_{stem}" / "subjA").is_dir()
    assert (archive / f"{STAMP}-2_{stem}" / "subjB").is_dir()
    rows = _rows(build)
    assert f"`{stem}_{STAMP}.log`" in rows[0] and f"`{STAMP}_{stem}`" in rows[0]
    assert f"`{stem}_{STAMP}-2.log`" in rows[1] and f"`{STAMP}-2_{stem}`" in rows[1]

    (archive / f"{STAMP}-3_{stem}").mkdir()
    (build / "data" / "subjC").mkdir()
    assert cmd_gate_run(root, NAME, out=io.StringIO(), running=lambda: [],
                        clock=lambda: FIXED) == 0
    assert not (runs / f"{stem}_{STAMP}-3.log").exists()
    assert list((archive / f"{STAMP}-3_{stem}").iterdir()) == []
    assert (runs / f"{stem}_{STAMP}-4.log").is_file()
    assert (archive / f"{STAMP}-4_{stem}" / "subjC").is_dir()


def test_06_interrupted_run_returns_130_and_stops(tmp_path, monkeypatch):
    root, build = make_root(tmp_path)
    write_script(build, "verify_sd01_a.py", "")
    write_script(build, "verify_sd02_b.py", "")
    started = []

    def fake_run(script, build_dir, log_path, **kwargs):
        started.append(script.path.name)
        Path(log_path).write_text("x\n")
        raise KeyboardInterrupt

    monkeypatch.setattr(gate, "run_gate_script", fake_run)
    out = io.StringIO()
    assert cmd_gate_run(root, NAME, out=out, running=lambda: [], clock=ticking_clock()) == 130
    assert started == ["verify_sd01_a.py"]
    rows = _rows(build)
    assert len(rows) == 1 and "| interrupted |" in rows[0]
    assert "verify_sd02_b.py: not run" in out.getvalue()


def test_06_run_gate_script_interrupt_returns_none(tmp_path, monkeypatch):
    _, build = make_root(tmp_path)
    path = write_script(build, "verify_sd01_x.py", "")
    spy = PopenSpy(interrupt=True, hang=True)
    monkeypatch.setattr(subprocess, "Popen", spy)
    log = build / RUNS_DIR / "x.log"
    assert run_gate_script(GateScript(path, 1, ""), build, log, out=io.StringIO()) is None
    proc = spy.procs[0]
    assert 30 in proc.waits and proc.killed
    assert "interrupted" in log.read_text()


def test_07_green_and_no_archive(tmp_path):
    root, build = make_root(tmp_path)
    write_script(build, "verify_sd01_a.py", "print('ok')\n")
    (build / "data" / "subj").mkdir(parents=True)
    assert cmd_gate_run(root, NAME, archive=False, out=io.StringIO(), running=lambda: [],
                        clock=ticking_clock()) == 0
    assert (build / "data" / "subj").is_dir()
    assert _rows(build)[0].split("|")[7].strip() == "—"

    shutil.rmtree(build / "data" / "subj")
    (build / "data" / "threads.db").write_text("db")
    assert cmd_gate_run(root, NAME, out=io.StringIO(), running=lambda: [],
                        clock=ticking_clock()) == 0
    assert _rows(build)[1].split("|")[7].strip() == "—"
    assert not (build / "data" / ARCHIVE_DIR).exists()


# --------------------------------------------------------------------------------------------
# 8–10: gate status and the index
# --------------------------------------------------------------------------------------------


def test_08_status_shows_runs_outcome_and_report(tmp_path):
    root, build = make_root(tmp_path)
    write_script(build, "verify_sd01_a.py", "import sys\nsys.exit(4)\n")
    write_script(build, "verify_sd02_b.py", "")
    cmd_gate_run(root, NAME, ["sd01"], out=io.StringIO(), running=lambda: [], clock=ticking_clock())
    cmd_gate_run(root, NAME, ["sd01"], out=io.StringIO(), running=lambda: [], clock=ticking_clock())
    out = io.StringIO()
    assert cmd_gate_status(root, NAME, out=out) == 0
    lines = out.getvalue().splitlines()
    sd01 = next(line for line in lines if "verify_sd01_a.py" in line)
    sd02 = next(line for line in lines if "verify_sd02_b.py" in line)
    assert "runs: 2" in sd01 and "attempt 2: exit 4" in sd01 and "report: MISSING" in sd01
    assert "runs: 0" in sd02 and "never run" in sd02

    reports = build / ".ai" / "reports"
    (reports / "GATE_SD01_OPERATOR_PASS.md").write_text("pass")
    out = io.StringIO()
    cmd_gate_status(root, NAME, out=out)
    assert "report: yes" in next(l for l in out.getvalue().splitlines() if "sd01" in l)

    _, empty = make_root(tmp_path / "other")
    out = io.StringIO()
    assert cmd_gate_status(tmp_path / "other" / "fw-root", NAME, out=out) == 0
    assert out.getvalue() == f"no gate scripts (scripts/verify_sd*.py) in {NAME}\n"


def test_09_status_missing_build_exits_2(tmp_path, capsys):
    root, _ = make_root(tmp_path)
    assert main(["gate", "status", "--framework-root", str(root), "--build", "nosuch-build"]) == 2
    assert "nosuch-build" in capsys.readouterr().err


def test_10_legacy_index_gains_sha_column(tmp_path):
    root, build = make_root(tmp_path)
    write_script(build, "verify_sd01_a.py", "")
    index = build / RUNS_DIR / "RUNS.md"
    index.parent.mkdir(parents=True)
    old_rows = [
        "| 2026-01-01 00:00:00 | `verify_sd01_a.py` | 1 | exit 1 | 1.0s | `a.log` | — |",
        "| 2026-01-02 00:00:00 | `verify_sd01_a.py` | 2 | exit 0 | 2.0s | `b.log` | — |",
    ]
    index.write_text(
        "# Gate runs\n\n"
        "| started (UTC) | script | attempt | outcome | duration | log | archive |\n"
        "|---|---|---|---|---|---|---|\n" + "\n".join(old_rows) + "\n"
    )
    cmd_gate_run(root, NAME, out=io.StringIO(), running=lambda: [], clock=lambda: FIXED)
    lines = index.read_text().splitlines()
    header = next(l for l in lines if l.startswith("| started"))
    assert header.rstrip().endswith("| script sha256 |")
    assert lines[lines.index(header) + 1].count("---") == 8
    assert lines[lines.index(header) + 2 : lines.index(header) + 4] == old_rows
    assert "| `verify_sd01_a.py` | 3 | exit 0 |" in lines[-1]


# --------------------------------------------------------------------------------------------
# 11–21: preflight
# --------------------------------------------------------------------------------------------


def ready_build(tmp_path) -> tuple[Path, Path, Daemon, Path]:
    root, build = make_root(tmp_path)
    (build / "modules").mkdir()
    (build / ".env").write_text(
        f"GOOGLE_API_KEY={DECOY_SECRET}\nHOST_PROJECT_ROOT={build.resolve()}\n"
    )
    venv = tmp_path / "poetry-venv"
    venv.mkdir()
    daemon = Daemon(
        [ContainerMount(f"{NAME}-delta-1", "running", str(build.resolve() / "modules"), NAME)],
        venv=str(venv),
    )
    tmp_root = tmp_path / "tmp-root"
    tmp_root.mkdir()
    return root, build, daemon, tmp_root


def preflight(root, daemon, tmp_root, *, environ=None, which=all_tools):
    out = io.StringIO()
    rc = cmd_gate_preflight(
        root, NAME, out=out, environ={} if environ is None else environ, which=which,
        run=daemon, tmp_root=tmp_root,
    )
    return rc, out.getvalue()


def check_line(text: str, name: str) -> str:
    return next(l for l in text.splitlines() if re.match(rf"\[\w+\] {re.escape(name)} ", l))


def test_11_ready_build_passes_nine_checks(tmp_path):
    root, _, daemon, tmp_root = ready_build(tmp_path)
    rc, text = preflight(root, daemon, tmp_root)
    assert rc == 0, text
    assert [l.split("] ")[0] for l in text.splitlines() if l.startswith("[")] == ["[PASS"] * 9
    assert [l.split("] ", 1)[1].split(" ")[0] for l in text.splitlines() if l.startswith("[")][
        :4
    ] == [".env", "shell", "tools", "host"]
    assert daemon.probes == set()
    assert any(a[:3] == ["docker", "network", "create"] for a in daemon.docker_calls())
    assert DECOY_SECRET not in text


@pytest.mark.parametrize(
    "env_text",
    [
        None,
        f"GOOGLE_API_KEY={DECOY_SECRET}\n",
        "GOOGLE_API_KEY=\nHOST_PROJECT_ROOT={root}\n",
        f"GOOGLE_API_KEY={DECOY_SECRET}\nHOST_PROJECT_ROOT=/some/other-tree\n",
    ],
    ids=["missing-file", "no-host-root", "empty-key", "other-tree"],
)
def test_12_env_file_stops(tmp_path, env_text):
    root, build, daemon, tmp_root = ready_build(tmp_path)
    if env_text is None:
        (build / ".env").unlink()
    else:
        (build / ".env").write_text(env_text.replace("{root}", str(build.resolve())))
    rc, text = preflight(root, daemon, tmp_root)
    assert rc == 1
    assert check_line(text, ".env").startswith("[STOP] .env")
    assert DECOY_SECRET not in text


def test_12_quoted_env_values_pass(tmp_path):
    root, build, daemon, tmp_root = ready_build(tmp_path)
    (build / ".env").write_text(
        f"# comment\n\nGOOGLE_API_KEY=\"{DECOY_SECRET}\"\nHOST_PROJECT_ROOT='{build.resolve()}'\n"
    )
    rc, text = preflight(root, daemon, tmp_root)
    assert check_line(text, ".env").startswith("[PASS]")
    assert rc == 0
    assert DECOY_SECRET not in text


@pytest.mark.parametrize(
    "value, status",
    [(None, "PASS"), ("{root}", "PASS"), ("/another/tree-root", "FAIL"), ("", "FAIL")],
    ids=["unset", "equal", "other-tree", "empty"],
)
def test_13_shell(tmp_path, value, status):
    root, build, daemon, tmp_root = ready_build(tmp_path)
    environ = {} if value is None else {"HOST_PROJECT_ROOT": value.replace("{root}", str(build.resolve()))}
    rc, text = preflight(root, daemon, tmp_root, environ=environ)
    assert check_line(text, "shell").startswith(f"[{status}] shell")
    assert rc == (0 if status == "PASS" else 1)


def test_14_missing_tool_and_no_docker(tmp_path):
    root, _, daemon, tmp_root = ready_build(tmp_path)
    rc, text = preflight(root, daemon, tmp_root, which=lambda t: None if t == "claude" else "/x")
    assert rc == 1 and check_line(text, "tools").startswith("[STOP] tools")
    assert "claude" in check_line(text, "tools")

    (tmp_root / "gate-stub-old").mkdir()
    daemon.calls.clear()
    rc, text = preflight(root, daemon, tmp_root, which=lambda t: None if t == "docker" else "/x")
    assert rc == 1
    assert daemon.docker_calls() == []
    statuses = [l for l in text.splitlines() if l.startswith("[")]
    assert len([l for l in statuses if l.startswith("[STOP] docker")]) == 1
    for name in ("runtime", "own subjects", "foreign subjects", "networks"):
        assert not any(f"] {name} " in l for l in statuses)
    assert check_line(text, "stubs").startswith("[FAIL] stubs")
    assert (tmp_root / "gate-stub-old").is_dir()


def test_15_host_venv(tmp_path, monkeypatch):
    root, build, daemon, tmp_root = ready_build(tmp_path)
    monkeypatch.setenv("VIRTUAL_ENV", "/decoy-console-venv")
    preflight(root, daemon, tmp_root)
    argv, kwargs = next((a, k) for a, k in daemon.calls if a[0] == "poetry")
    assert argv == ["poetry", "env", "info", "-p"]
    assert Path(kwargs["cwd"]) == build
    assert "VIRTUAL_ENV" not in kwargs["env"]
    assert kwargs["stdin"] is subprocess.DEVNULL

    cases = [
        lambda d: setattr(d, "venv", str(tmp_path / "no-such-venv")),
        lambda d: d.fail.append(fail_on(["poetry"], ok(rc=1, stderr="boom"))),
        lambda d: d.fail.append(fail_on(["poetry"], FileNotFoundError("poetry"))),
    ]
    for arrange in cases:
        root, _, daemon, tmp_root = ready_build(tmp_path / f"c{cases.index(arrange)}")
        arrange(daemon)
        rc, text = preflight(root, daemon, tmp_root)
        assert rc == 1
        line = check_line(text, "host venv")
        assert line.startswith("[FAIL] host venv")
        assert "remedy: poetry install (from the build root)" in text
        assert "error:" not in text


def test_16_runtime(tmp_path):
    _, build = make_root(tmp_path)
    modules = str(build.resolve() / "modules")
    good = ContainerMount(f"{NAME}-delta-1", "running", modules, NAME)
    assert check_runtime_container(build, NAME, [good]).status == "PASS"
    for containers in (
        [],
        [ContainerMount(f"{NAME}-delta-1", "exited", modules, NAME)],
        [ContainerMount(f"{NAME}-delta-1", "running", "/other/tree/modules", NAME)],
    ):
        check = check_runtime_container(build, NAME, containers)
        assert check.status == "FAIL"
        assert check.remedy == "docker compose up -d --build (from the build root)"


def test_17_subjects_classified_by_mount(tmp_path):
    root, build, daemon, tmp_root = ready_build(tmp_path)
    daemon.containers += [
        ContainerMount("own-subj-1", "running", str(build.resolve() / "data" / "s1" / "modules")),
        ContainerMount("foreign-run", "running", str(root / "data" / "b2" / "data" / "x" / "modules")),
        ContainerMount("foreign-exit", "exited", str(root / "data" / "b2" / "data" / "y" / "modules")),
        ContainerMount("prefix-build", "running", str(root / "data" / "b10" / "data" / "z" / "modules")),
        ContainerMount("framework", "running", str(root / "modules")),
        ContainerMount("mountless", "running", ""),
        ContainerMount("data-old", "running", str(build.resolve() / "data-old" / "x" / "modules")),
    ]
    rc, text = preflight(root, daemon, tmp_root)
    assert rc == 1
    own = check_line(text, "own subjects")
    foreign = check_line(text, "foreign subjects")
    assert own.startswith("[FAIL]") and "own-subj-1" in own
    assert f"remedy: deltactl gate cleanup --build {NAME}" in text
    assert foreign.startswith("[STOP]")
    for name in ("foreign-run", "foreign-exit", "prefix-build"):
        assert name in foreign and name not in own
    assert "own-subj-1" not in foreign
    for name in ("framework", "mountless", "data-old"):
        assert name not in own and name not in foreign


def test_18_network_probe_leaves_nothing(tmp_path):
    daemon = Daemon()
    check = check_network_headroom(daemon, needed=4, tag="probe")
    assert check.status == "PASS" and daemon.probes == set()

    created_before_refusal = []

    def refuse_fourth(argv):
        if argv[:3] == ["docker", "network", "create"]:
            if argv[-1] == "probe-3":
                return ok(rc=1, stderr="could not find an available address pool")
            created_before_refusal.append(argv[-1])
        return None

    daemon = Daemon()
    daemon.fail.append(refuse_fourth)
    check = check_network_headroom(daemon, needed=8, tag="probe")
    assert check.status == "STOP"
    assert "3" in check.detail and "address pool" in check.detail
    assert created_before_refusal == ["probe-0", "probe-1", "probe-2"]
    assert daemon.probes == set()
    rm = [a for a in daemon.docker_calls() if a[:3] == ["docker", "network", "rm"]]
    assert rm == [["docker", "network", "rm", "probe-0", "probe-1", "probe-2"]]

    daemon = Daemon()
    daemon.fail.append(fail_on(["docker", "network", "create", "--driver", "bridge", "probe-2"],
                               subprocess.TimeoutExpired("docker", 30)))
    check = check_network_headroom(daemon, needed=8, tag="probe")
    assert check.status == "STOP"
    assert "probe-2" in check.detail and check.remedy == "docker network rm probe-2"
    assert daemon.probes == set()

    daemon = Daemon()
    check_network_headroom(daemon, needed=2)
    creates = [a[-1] for a in daemon.docker_calls() if a[:3] == ["docker", "network", "create"]]
    assert creates == [f"delta-preflight-{os.getpid()}-0", f"delta-preflight-{os.getpid()}-1"]

    for answer in (ok(rc=1, stderr="network in use"), subprocess.TimeoutExpired("docker", 60)):
        daemon = Daemon()
        daemon.fail.append(fail_on(["docker", "network", "rm"], answer))
        check = check_network_headroom(daemon, needed=3, tag="probe")
        assert check.status == "STOP"
        assert "probe-0 probe-1 probe-2" in check.detail
        assert check.remedy == "docker network rm probe-0 probe-1 probe-2"


def test_19_stale_stubs_fail_sorted(tmp_path):
    root, _, daemon, tmp_root = ready_build(tmp_path)
    (tmp_root / "gate-stub-zz").mkdir()
    (tmp_root / "gate-stub-aa").write_text("x")
    (tmp_root / "unrelated").mkdir()
    rc, text = preflight(root, daemon, tmp_root)
    line = check_line(text, "stubs")
    assert rc == 1 and line.startswith("[FAIL] stubs")
    assert line.index("gate-stub-aa") < line.index("gate-stub-zz")
    assert "unrelated" not in line
    assert f"remedy: deltactl gate cleanup --build {NAME}" in text


def test_20_own_subject_and_stub(tmp_path):
    root, build, daemon, tmp_root = ready_build(tmp_path)
    daemon.containers.append(
        ContainerMount("subj-1", "running", str(build.resolve() / "data" / "s" / "modules"))
    )
    (tmp_root / "gate-stub-1").mkdir()
    rc, text = preflight(root, daemon, tmp_root)
    assert rc == 1
    assert "2 FAIL, 0 STOP" in text
    assert text.count(f"remedy: deltactl gate cleanup --build {NAME}") == 2
    assert (tmp_root / "gate-stub-1").is_dir()
    kinds = {tuple(a[:3]) if a[1] == "network" else tuple(a[:2]) for a, _ in daemon.calls}
    assert kinds <= {
        ("docker", "ps"),
        ("docker", "inspect"),
        ("docker", "network", "create"),
        ("docker", "network", "rm"),
        ("poetry", "env"),
    }


def test_21_preflight_dispatch_and_missing_build(tmp_path, monkeypatch, capsys):
    root, _ = make_root(tmp_path)
    seen = []
    monkeypatch.setattr(core, "cmd_gate_preflight", lambda r, b, **k: seen.append((r, b)) or 0)
    assert main(["gate", "preflight", "--framework-root", str(root), "--build", NAME]) == 0
    assert seen == [(root, NAME)]
    monkeypatch.undo()
    assert main(["gate", "preflight", "--framework-root", str(root), "--build", "gone-build"]) == 2
    assert "gone-build" in capsys.readouterr().err


# --------------------------------------------------------------------------------------------
# 22–33: cleanup
# --------------------------------------------------------------------------------------------


def write_compose(subject: Path, name_line: str) -> None:
    subject.mkdir(parents=True, exist_ok=True)
    (subject / "docker-compose.yml").write_text(f"{name_line}\nservices:\n  delta: {{}}\n")


def git_build(tmp_path) -> tuple[Path, Path]:
    """A build that is a real git repository whose `data/` is ignored."""
    root, build = make_root(tmp_path)
    init_repo(build)
    (build / ".gitignore").write_text("data/\n")
    git(build, "add", "-A")
    git(build, "commit", "-m", "ignore data")
    (build / "data").mkdir(exist_ok=True)
    return root, build


def test_22_subject_projects(tmp_path):
    _, build = git_build(tmp_path)
    data = build / "data"
    write_compose(data / "s1", "name: plain-proj")
    write_compose(data / "s2", 'name: "double-proj"')
    (data / "s3").mkdir()
    write_compose(data / ARCHIVE_DIR / "run1" / "s4", "name: 'single-proj'")
    write_compose(data / "s5", "name: noted-proj  # a note")
    assert subject_projects(build) == ["double-proj", "noted-proj", "plain-proj", "single-proj"]


def cleanup_world(tmp_path):
    """A build with one own subject (project `subj1`), its runtime, and another build's subject."""
    root, build = git_build(tmp_path)
    data = build / "data"
    write_compose(data / "s1", "name: subj1")
    write_compose(data / "s0", "name: alpha")
    (data / ARCHIVE_DIR / "old").mkdir(parents=True)
    (data / "threads.db").write_text("db")
    own_src = str(build.resolve() / "data" / "s1" / "modules")
    foreign_src = str(root / "data" / "b2" / "data" / "x" / "modules")
    daemon = Daemon(
        [
            ContainerMount("subj1-delta-1", "running", own_src, "subj1"),
            ContainerMount(f"{NAME}-delta-1", "running", str(build.resolve() / "modules"), NAME),
            ContainerMount("subj2-delta-1", "running", foreign_src, "subj2"),
        ]
    )
    daemon.add_network("subj1_default", "subj1", ["subj1-delta-1"])
    daemon.add_network("alpha_default", "alpha", [])
    daemon.add_network(f"{NAME}_default", NAME, [f"{NAME}-delta-1"])
    daemon.add_network("subj2_default", "subj2", ["subj2-delta-1"])
    daemon.images = {
        "subj1-delta": ["subj1-delta-1"],
        "alpha-delta": [],
        f"{NAME}-delta": [f"{NAME}-delta-1"],
        "subj2-delta": ["subj2-delta-1"],
    }
    tmp_root = tmp_path / "tmp-root"
    tmp_root.mkdir()
    return root, build, daemon, tmp_root


def plan_of(build, daemon, tmp_root):
    containers = docker_container_mounts(daemon)
    return [(a.kind, a.target) for a in plan_cleanup(build, containers, run=daemon, tmp_root=tmp_root)]


def test_23_plan_holds_only_this_builds_resources(tmp_path):
    _, build, daemon, tmp_root = cleanup_world(tmp_path)
    assert plan_of(build, daemon, tmp_root) == [
        ("container", "subj1-delta-1"),
        ("network", "alpha_default"),
        ("image", "alpha-delta"),
        ("network", "subj1_default"),
        ("image", "subj1-delta"),
    ]


def test_24_shared_resources_and_label_projects(tmp_path):
    _, build, daemon, tmp_root = cleanup_world(tmp_path)
    daemon.network_users["subj1_default"].append("subj2-delta-1")
    daemon.images["subj1-delta"].append("subj2-delta-1")
    daemon.containers.append(
        ContainerMount("lbl-delta-1", "exited", str(build.resolve() / "data" / "gone" / "modules"), "lbl")
    )
    daemon.add_network("lbl_default", "lbl", ["lbl-delta-1"])
    plan = plan_of(build, daemon, tmp_root)
    assert ("network", "subj1_default") not in plan
    assert ("image", "subj1-delta") not in plan
    assert ("network", "lbl_default") in plan
    assert ("container", "lbl-delta-1") in plan


def test_25_stubs_and_staged_inputs(tmp_path):
    _, build, daemon, tmp_root = cleanup_world(tmp_path)
    (tmp_root / "gate-stub-b").mkdir()
    (tmp_root / "gate-stub-a").write_text("x")
    content = '{"fixture": 1}\n'
    (build / "fixtures").mkdir()
    (build / "fixtures" / "input.json").write_text(content)
    (build / "fixtures" / "empty").write_text("")
    (build / "data" / "tracked.json").write_text(content)
    git(build, "add", "-f", "fixtures", "data/tracked.json")
    git(build, "commit", "-m", "fixtures")
    data = build / "data"
    (data / "copy.json").write_text(content)
    (data / "edited.json").write_text(content + "edited\n")
    (data / "threads.db").write_text(content)
    (data / "empty").write_text("")
    plan = plan_of(build, daemon, tmp_root)
    assert plan[-3:] == [
        ("stub", str(tmp_root / "gate-stub-a")),
        ("stub", str(tmp_root / "gate-stub-b")),
        ("staged input", "data/copy.json"),
    ]
    assert staged_inputs(build, daemon) == [data / "copy.json"]


def test_26_dry_run_removes_nothing(tmp_path):
    root, build, daemon, tmp_root = cleanup_world(tmp_path)
    (tmp_root / "gate-stub-a").mkdir()
    (build / "fixtures.txt").write_text("same\n")
    git(build, "add", "fixtures.txt")
    git(build, "commit", "-m", "fixture")
    (build / "data" / "staged.txt").write_text("same\n")
    out = io.StringIO()
    assert cmd_gate_cleanup(root, NAME, dry_run=True, out=out, run=daemon, tmp_root=tmp_root) == 0
    text = out.getvalue()
    assert "(dry run)" in text
    assert "[would remove] container subj1-delta-1" in text
    assert "[would remove] staged input data/staged.txt" in text
    removals = [a for a in daemon.docker_calls() if a[1] == "rm" or a[2:3] == ["rm"]]
    assert removals == []
    assert (tmp_root / "gate-stub-a").is_dir() and (build / "data" / "staged.txt").is_file()
    assert not (build / RUNS_DIR / "CLEANUP.md").exists()


def test_27_run_removes_in_plan_order(tmp_path):
    root, build, daemon, tmp_root = cleanup_world(tmp_path)
    out = io.StringIO()
    rc = cmd_gate_cleanup(root, NAME, out=out, run=daemon, tmp_root=tmp_root)
    assert rc == 0, out.getvalue()
    removals = [
        a for a in daemon.docker_calls()
        if a[1:3] == ["rm", "-f"] or a[1:3] in (["network", "rm"], ["image", "rm"])
    ]
    assert removals == [
        ["docker", "rm", "-f", "subj1-delta-1"],
        ["docker", "network", "rm", "alpha_default"],
        ["docker", "image", "rm", "alpha-delta"],
        ["docker", "network", "rm", "subj1_default"],
        ["docker", "image", "rm", "subj1-delta"],
    ]
    assert "git status: clean" in out.getvalue()
    assert (build / "data" / "s1").is_dir() and (build / "data" / ARCHIVE_DIR / "old").is_dir()
    assert (build / "data" / "threads.db").read_text() == "db"
    names = {c.name for c in daemon.containers}
    assert {f"{NAME}-delta-1", "subj2-delta-1"} <= names
    assert {f"{NAME}_default", "subj2_default"} <= set(daemon.networks)
    assert {f"{NAME}-delta", "subj2-delta"} <= set(daemon.images)


def test_28_failures_and_dirty_tree(tmp_path):
    root, build, daemon, tmp_root = cleanup_world(tmp_path)
    daemon.fail.append(fail_on(["docker", "rm", "-f"], ok(rc=1, stderr="cannot remove")))
    out = io.StringIO()
    assert cmd_gate_cleanup(root, NAME, out=out, run=daemon, tmp_root=tmp_root) == 1
    assert "[FAILED] container subj1-delta-1: cannot remove" in out.getvalue()
    assert "[FAILED] subject containers remain: subj1-delta-1" in out.getvalue()

    root, build, daemon, tmp_root = cleanup_world(tmp_path / "dirty")
    (build / "stray.txt").write_text("dirty")
    out = io.StringIO()
    assert cmd_gate_cleanup(root, NAME, out=out, run=daemon, tmp_root=tmp_root) == 1
    assert "[FAILED]" not in out.getvalue()
    assert "git status: not clean" in out.getvalue()
    assert "— not clean" in out.getvalue()

    root, build, daemon, tmp_root = cleanup_world(tmp_path / "image")
    daemon.fail.append(fail_on(["docker", "image", "rm", "subj1-delta"], ok(rc=1, stderr="in use")))
    out = io.StringIO()
    assert cmd_gate_cleanup(root, NAME, out=out, run=daemon, tmp_root=tmp_root) == 1
    assert "git status: clean" in out.getvalue()
    assert "[FAILED] image subj1-delta: in use" in out.getvalue()


def test_29_cleanup_dispatch_and_missing_build(tmp_path, monkeypatch, capsys):
    root, _ = make_root(tmp_path)
    seen = []
    monkeypatch.setattr(
        core, "cmd_gate_cleanup", lambda r, b, **k: seen.append((r, b, k)) or 0
    )
    assert main(["gate", "cleanup", "--dry-run", "--framework-root", str(root), "--build", NAME]) == 0
    assert seen == [(root, NAME, {"dry_run": True})]
    monkeypatch.undo()
    assert main(["gate", "cleanup", "--framework-root", str(root), "--build", "absent-build"]) == 2
    assert "absent-build" in capsys.readouterr().err


def _after_layout(text: str) -> list[str]:
    """The run's output lines after M8's `layout` and M9's `carried` lines, before any script's."""
    return [
        line
        for line in text.splitlines()
        if not line.startswith(("[deltactl gate] layout: ", "[deltactl gate] carried: "))
    ]


def test_30_stripped_names_line(tmp_path, monkeypatch):
    root, build = make_root(tmp_path)
    write_script(build, "verify_sd01_probe.py", PROBE)
    out = io.StringIO()
    cmd_gate_run(root, NAME, out=out, running=lambda: [], clock=lambda: FIXED)
    first = "[deltactl gate] calling-session variables stripped: none"
    assert _after_layout(out.getvalue())[0] == first
    log = build / RUNS_DIR / f"verify_sd01_probe_{STAMP}.log"
    assert log.read_text().splitlines()[0] == first

    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "secret-entry-value")
    monkeypatch.setenv("DELTA_SHELL_GUARD", "off")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/kept-config-dir")
    assert stripped_calling_session() == ["CLAUDE_CODE_ENTRYPOINT", "DELTA_SHELL_GUARD"]
    out = io.StringIO()
    cmd_gate_run(root, NAME, out=out, running=lambda: [], clock=lambda: FIXED)
    line = _after_layout(out.getvalue())[0]
    assert line == (
        "[deltactl gate] calling-session variables stripped: CLAUDE_CODE_ENTRYPOINT, DELTA_SHELL_GUARD"
    )
    assert "secret-entry-value" not in out.getvalue()
    assert _values(out.getvalue())["CFG"] == "/kept-config-dir"


def git_spy(daemon: Daemon) -> list[tuple[list[str], dict]]:
    return [(a, k) for a, k in daemon.calls if a[0] == "git"]


def test_31_cleanup_commits_record_alone(tmp_path):
    root, build, daemon, tmp_root = cleanup_world(tmp_path)
    (build / "seed.txt").write_text("same\n")
    git(build, "add", "seed.txt")
    git(build, "commit", "-m", "seed")
    (build / "data" / "copy.txt").write_text("same\n")
    out = io.StringIO()
    assert cmd_gate_cleanup(root, NAME, out=out, run=daemon, tmp_root=tmp_root,
                            clock=lambda: FIXED) == 0, out.getvalue()
    assert git(build, "log", "-1", "--format=%s").stdout.strip() == "gate: cleanup record (exit 0)"
    files = git(build, "show", "--name-only", "--format=", "HEAD").stdout.split()
    assert files == [".ai/reports/gate_runs/CLEANUP.md"]
    assert git(build, "status", "--short").stdout == ""
    record = (build / RUNS_DIR / "CLEANUP.md").read_text()
    assert record.startswith("# Gate cleanups\n")
    assert "## 2026-11-30 18:00:00 UTC — exit 0" in record
    assert "- 6 removed, 0 failed" in record
    assert "- removed container `subj1-delta-1`" in record
    assert "- removed staged input `data/copy.txt`" in record
    assert "- git status: clean" in record

    steps = {a[3] for a, _ in git_spy(daemon)}
    assert {"ls-files", "status", "add", "commit"} <= steps
    for argv, kwargs in git_spy(daemon):
        assert kwargs["stdin"] is subprocess.DEVNULL and kwargs["timeout"] == 30
    assert ["git", "-C", str(build), "ls-files", "-z"] in [a for a, _ in git_spy(daemon)]
    assert ["git", "-C", str(build), "status", "--short"] in [a for a, _ in git_spy(daemon)]

    assert cmd_gate_cleanup(root, NAME, out=io.StringIO(), run=daemon, tmp_root=tmp_root) == 0
    assert (build / RUNS_DIR / "CLEANUP.md").read_text().count("\n## ") == 2


def record_of(build: Path) -> str:
    return (build / RUNS_DIR / "CLEANUP.md").read_text()


def test_32_failed_cleanup_record(tmp_path):
    root, build, daemon, tmp_root = cleanup_world(tmp_path)
    daemon.fail.append(fail_on(["docker", "rm", "-f"], ok(rc=1, stderr="cannot remove")))
    (build / "stray.txt").write_text("dirty")
    assert cmd_gate_cleanup(root, NAME, out=io.StringIO(), run=daemon, tmp_root=tmp_root) == 1
    record = record_of(build)
    assert "UTC — exit 1" in record
    assert "- FAILED container `subj1-delta-1`: cannot remove" in record
    assert "subject containers remain: `subj1-delta-1`" in record
    assert "- git status: not clean" in record
    assert git(build, "show", "--name-only", "--format=", "HEAD").stdout.split() == [
        ".ai/reports/gate_runs/CLEANUP.md"
    ]
    assert "?? stray.txt" in git(build, "status", "--short").stdout


@pytest.mark.parametrize(
    "answer, recorded",
    [
        (ok(rc=128, stderr="fatal: status boom"), "git status: not clean (git status failed: fatal: status boom)"),
        (subprocess.TimeoutExpired("git", 30), "git status: not clean (git status timed out after 30 s)"),
        (OSError("cannot start git"), "git status: not clean (git status failed: cannot start git)"),
    ],
    ids=["nonzero", "timeout", "oserror"],
)
def test_32_status_failures_are_not_clean(tmp_path, answer, recorded):
    root, build, daemon, tmp_root = cleanup_world(tmp_path)
    daemon.fail.append(fail_on(["git", "-C", str(build), "status"], answer))
    out = io.StringIO()
    assert cmd_gate_cleanup(root, NAME, out=out, run=daemon, tmp_root=tmp_root) == 1
    assert "git status: not clean" in out.getvalue()
    assert f"- {recorded}" in record_of(build)
    assert git(build, "log", "-1", "--format=%s").stdout.strip() == "gate: cleanup record (exit 1)"


def test_32_add_failure(tmp_path):
    root, build, daemon, tmp_root = cleanup_world(tmp_path)
    daemon.fail.append(fail_on(["git", "-C", str(build), "add"], ok(rc=1, stderr="add refused")))
    out = io.StringIO()
    assert cmd_gate_cleanup(root, NAME, out=out, run=daemon, tmp_root=tmp_root) == 1
    assert "[FAILED] cleanup record" in out.getvalue() and "add refused" in out.getvalue()


@pytest.mark.parametrize(
    "step, answer, expect",
    [
        ("commit", ok(rc=1, stderr="commit refused"), "commit refused"),
        ("add", subprocess.TimeoutExpired("git", 30), "git add timed out after 30 s"),
        ("commit", subprocess.TimeoutExpired("git", 30), "git commit timed out after 30 s"),
        ("add", OSError("no git binary"), "git add failed: no git binary"),
        ("commit", OSError("no git binary"), "git commit failed: no git binary"),
    ],
    ids=["commit-fails", "add-timeout", "commit-timeout", "add-oserror", "commit-oserror"],
)
def test_33_record_commit_failures(tmp_path, step, answer, expect):
    root, build, daemon, tmp_root = cleanup_world(tmp_path)
    daemon.fail.append(fail_on(["git", "-C", str(build), step], answer))
    out = io.StringIO()
    assert cmd_gate_cleanup(root, NAME, out=out, run=daemon, tmp_root=tmp_root) == 1
    line = next(l for l in out.getvalue().splitlines() if l.startswith("[FAILED] cleanup record"))
    assert str(build / RUNS_DIR / "CLEANUP.md") in line and expect in line


def test_33_removal_timeout_is_recorded_and_later_ones_run(tmp_path):
    root, build, daemon, tmp_root = cleanup_world(tmp_path)
    daemon.fail.append(fail_on(["docker", "rm", "-f"], subprocess.TimeoutExpired("docker", 60)))
    out = io.StringIO()
    assert cmd_gate_cleanup(root, NAME, out=out, run=daemon, tmp_root=tmp_root) == 1
    assert ["docker", "image", "rm", "subj1-delta"] in daemon.docker_calls()
    assert "- FAILED container `subj1-delta-1`: timed out after 60 s" in record_of(build)
    assert git(build, "log", "-1", "--format=%s").stdout.strip() == "gate: cleanup record (exit 1)"


def test_33_apply_cleanup_returns_failures_only(tmp_path):
    daemon = Daemon([ContainerMount("a", "running", "")])
    daemon.fail.append(fail_on(["docker", "rm", "-f", "b"], ok(rc=1, stderr="nope")))
    actions = [
        gate.CleanupAction("container", "a", ("docker", "rm", "-f", "a")),
        gate.CleanupAction("container", "b", ("docker", "rm", "-f", "b")),
    ]
    failures = apply_cleanup(actions, daemon)
    assert failures == [(actions[1], "nope")]


# --------------------------------------------------------------------------------------------
# 34–37: failed listings
# --------------------------------------------------------------------------------------------


def test_34_docker_ps_failure_is_one_stop(tmp_path):
    daemon = Daemon()
    daemon.fail.append(fail_on(["docker", "ps", "-aq"], ok(rc=1, stderr="daemon down")))
    with pytest.raises(RuntimeError):
        docker_container_mounts(daemon)
    root, _, daemon, tmp_root = ready_build(tmp_path)
    daemon.fail.append(fail_on(["docker", "ps", "-aq"], ok(rc=1, stderr="daemon down")))
    rc, text = preflight(root, daemon, tmp_root)
    assert rc == 1
    lines = [l for l in text.splitlines() if l.startswith("[")]
    assert len([l for l in lines if l.startswith("[STOP] docker ")]) == 1
    assert not any("] runtime " in l or "] networks " in l for l in lines)


def test_35_preflight_subprocess_kwargs_and_inspect_format(tmp_path):
    root, _, daemon, tmp_root = ready_build(tmp_path)
    preflight(root, daemon, tmp_root)
    assert daemon.calls
    for argv, kwargs in daemon.calls:
        assert kwargs["stdin"] is subprocess.DEVNULL, argv
        assert kwargs["capture_output"] is True and kwargs["text"] is True, argv
        assert isinstance(kwargs["timeout"], (int, float)), argv
    inspect = next(a for a, _ in daemon.calls if a[:2] == ["docker", "inspect"])
    fmt = inspect[3]
    assert inspect[2] == "--format" and "\t" in fmt
    assert fmt[0] not in "'\"" and fmt[-1] not in "'\""
    assert fmt.count("\t") == 3

    def inspect_answer(argv):
        if argv[:2] == ["docker", "inspect"]:
            return ok("/c\trunning\t\tproj\n")
        if argv[:3] == ["docker", "ps", "-aq"]:
            return ok("c\n")
        return None

    fake = Daemon()
    fake.fail.append(inspect_answer)
    assert docker_container_mounts(fake) == [ContainerMount("c", "running", "", "proj")]


def _relist_fails():
    count = {"n": 0}

    def hook(argv):
        if argv[:3] == ["docker", "ps", "-aq"]:
            count["n"] += 1
            if count["n"] == 2:
                return ok(rc=1, stderr="daemon gone")
        return None

    return hook


@pytest.mark.parametrize(
    "hook",
    [
        lambda b: fail_on(["docker", "ps", "-aq"], ok(rc=1, stderr="daemon down")),
        lambda b: _relist_fails(),
        lambda b: fail_on(["docker", "ps", "-a", "--filter", "network=subj1_default"], ok(rc=1)),
        lambda b: fail_on(["docker", "ps", "-a", "--filter", "ancestor=subj1-delta"], ok(rc=1)),
        lambda b: fail_on(["docker", "network", "ls", "--filter", "label=com.docker.compose.project=subj1"], ok(rc=1)),
    ],
    ids=["first-list", "relist", "network-users", "image-users", "project-networks"],
)
def test_36_failed_listing_raises_and_writes_no_record(tmp_path, hook, request):
    root, build, daemon, tmp_root = cleanup_world(tmp_path)
    (tmp_root / "gate-stub-x").mkdir()
    daemon.fail.append(hook(build))
    with pytest.raises(RuntimeError):
        cmd_gate_cleanup(root, NAME, out=io.StringIO(), run=daemon, tmp_root=tmp_root)
    assert not (build / RUNS_DIR / "CLEANUP.md").exists()
    assert (build / "data" / "s1").is_dir()
    removals = [a for a in daemon.docker_calls() if a[1:3] == ["rm", "-f"] or a[2:3] == ["rm"]]
    if request.node.callspec.id == "relist":
        assert removals  # the removals ran; only the re-list after them failed
    else:
        assert removals == []
        assert (tmp_root / "gate-stub-x").is_dir()


def test_36_main_exits_2_on_failed_listing(tmp_path, monkeypatch, capsys):
    root, build, daemon, tmp_root = cleanup_world(tmp_path)
    daemon.fail.append(fail_on(["docker", "ps", "-aq"], ok(rc=1, stderr="daemon down")))
    real = gate.cmd_gate_cleanup
    monkeypatch.setattr(core, "cmd_gate_cleanup",
                        lambda r, b, **k: real(r, b, run=daemon, tmp_root=tmp_root, **k))
    assert main(["gate", "cleanup", "--framework-root", str(root), "--build", NAME]) == 2
    assert "daemon down" in capsys.readouterr().err


def test_36_listing_and_removal_timeouts_by_value(tmp_path):
    root, build, daemon, tmp_root = cleanup_world(tmp_path)
    assert cmd_gate_cleanup(root, NAME, out=io.StringIO(), run=daemon, tmp_root=tmp_root) == 0
    for argv, kwargs in daemon.calls:
        if argv[0] != "docker":
            continue
        if argv[1:3] == ["rm", "-f"] or argv[2:3] == ["rm"]:
            assert kwargs["timeout"] == 60, argv
        elif argv[1] != "inspect":
            assert kwargs["timeout"] == 30, argv
        if argv[1:4] == ["ps", "-a", "--filter"]:
            assert argv[-2:] == ["--format", "{{.Names}}"]


def test_37_ls_files_failure(tmp_path):
    root, build, daemon, tmp_root = cleanup_world(tmp_path)
    (build / "seed.txt").write_text("same\n")
    git(build, "add", "seed.txt")
    git(build, "commit", "-m", "seed")
    (build / "data" / "copy.txt").write_text("same\n")
    (tmp_root / "gate-stub-x").mkdir()
    daemon.fail.append(
        fail_on(["git", "-C", str(build), "ls-files"], ok(rc=128, stderr="fatal: index file corrupt"))
    )
    with pytest.raises(RuntimeError, match="ls-files"):
        staged_inputs(build, daemon)
    with pytest.raises(RuntimeError, match="ls-files"):
        cmd_gate_cleanup(root, NAME, out=io.StringIO(), run=daemon, tmp_root=tmp_root)
    assert (build / "data" / "copy.txt").is_file()
    assert (tmp_root / "gate-stub-x").is_dir()
    assert (build / "data" / "s1").is_dir()
    assert not any(a[1:3] == ["rm", "-f"] for a in daemon.docker_calls())
    assert not (build / RUNS_DIR / "CLEANUP.md").exists()


# --------------------------------------------------------------------------------------------
# 38–40: satellite builds
# --------------------------------------------------------------------------------------------


def satellite_build(tmp_path, stems=("DeltaConsoleCore", "DeltaConsoleCycle")):
    root, build = make_root(tmp_path)
    satellite = tmp_path / "satellite-checkout"
    satellite.mkdir()
    (build / ".ai" / "milestones").mkdir(parents=True)
    (build / ".ai" / "source_root").write_text(f"{satellite}\n")
    for stem in stems:
        (build / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md").write_text("plan")
    return root, build, satellite


def test_38_satellite_discovery_and_selection(tmp_path):
    root, build, _ = satellite_build(tmp_path)
    write_script(build, "verify_delta_console_core.py", "")
    write_script(build, "verify_sd01_factory.py", "")
    write_script(build, "verify_deltaconsolecore.py", "")
    scripts = discover_gate_scripts(build)
    assert [s.path.name for s in scripts] == ["verify_delta_console_core.py"]
    assert scripts[0].sd_id == "DeltaConsoleCore" and scripts[0].stem == "DeltaConsoleCore"
    for spelling in ("DeltaConsoleCore", "deltaconsolecore", "DELTACONSOLECORE", "delta_console_core"):
        assert select_gate_scripts(scripts, [spelling]) == scripts
    with pytest.raises(ValueError, match="DeltaConsoleCore"):
        select_gate_scripts(scripts, ["DeltaConsoleCycle"])
    assert snake_case("DeltaConsoleCycle") == "delta_console_cycle"
    assert snake_case("DeltaConsoleCore") == "delta_console_core"


def test_38_satellite_without_scripts(tmp_path):
    root, build, _ = satellite_build(tmp_path)
    write_script(build, "verify_sd01_factory.py", "")
    out = io.StringIO()
    assert cmd_gate_status(root, NAME, out=out) == 0
    assert out.getvalue() == f"no gate scripts (scripts/verify_<snake_case stem>.py) in {NAME}\n"
    with pytest.raises(FileNotFoundError) as exc:
        cmd_gate_run(root, NAME, out=io.StringIO(), running=lambda: [])
    assert "scripts/verify_<snake_case stem>.py" in str(exc.value)
    assert "verify_sd" not in str(exc.value)


def test_39_satellite_framework_root_and_report(tmp_path, monkeypatch):
    root, build, satellite = satellite_build(tmp_path)
    path = write_script(build, "verify_delta_console_core.py", PROBE)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "/decoy-framework-root")
    out = io.StringIO()
    script = discover_gate_scripts(build)[0]
    run_gate_script(script, build, build / RUNS_DIR / "s.log", out=out, framework_root=root)
    assert _values(out.getvalue())["DFR"] == str(root)
    assert _values(out.getvalue())["HPR"] == str(build.resolve())

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    relative = Path(os.path.relpath(root, elsewhere))
    out = io.StringIO()
    cmd_gate_run(relative, NAME, out=out, running=lambda: [], clock=lambda: FIXED)
    assert _values(out.getvalue())["DFR"] == str(root)

    out = io.StringIO()
    cmd_gate_status(root, NAME, out=out)
    assert "report: MISSING" in out.getvalue()
    report = satellite / ".ai" / "reports" / f"GATE_DeltaConsoleCore_{NAME}.md"
    report.parent.mkdir(parents=True)
    report.write_text("pass")
    out = io.StringIO()
    cmd_gate_status(root, NAME, out=out)
    assert "report: yes" in out.getvalue()
    assert path.is_file()


def test_40_satellite_preflight(tmp_path):
    root, build, _ = satellite_build(tmp_path)
    (build / ".env").write_text(f"GOOGLE_API_KEY=k\nHOST_PROJECT_ROOT={build.resolve()}\n")
    tmp_root = tmp_path / "tmp-root"
    tmp_root.mkdir()
    daemon = Daemon()

    check = check_build_venv(build)
    assert check.status == "FAIL"
    assert check.remedy == (
        "python3 -m venv .venv && .venv/bin/pip install -e '.[dev]' (from the build root)"
    )
    bin_dir = build / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("python", "pytest"):
        (bin_dir / name).write_text("#!/bin/sh\n")
        (bin_dir / name).chmod(0o644)
    assert check_build_venv(build).status == "FAIL"
    for name in ("python", "pytest"):
        (bin_dir / name).chmod(0o755)
    assert check_build_venv(build).status == "PASS"

    rc, text = preflight(root, daemon, tmp_root)
    assert rc == 0, text
    assert len([l for l in text.splitlines() if l.startswith("[PASS]")]) == 5
    assert daemon.calls == []

    rc, text = preflight(root, daemon, tmp_root, which=lambda t: None if t == "docker" else "/x")
    assert rc == 1
    line = check_line(text, "tools")
    assert line.startswith("[STOP] tools") and "docker" in line
    assert daemon.calls == []


# --------------------------------------------------------------------------------------------
# 41–44: the run lock, sequencing, argv and the stripped line
# --------------------------------------------------------------------------------------------

LOCK_PROBE = (
    "from pathlib import Path\n"
    "Path('data/ran.marker').parent.mkdir(exist_ok=True)\n"
    "print('lock=' + Path('.ai/reports/gate_runs/RUNNING').read_text().strip())\n"
)


def test_41a_live_lock_refuses(tmp_path):
    root, build = make_root(tmp_path)
    write_script(build, "verify_sd01_a.py", "open('ran.marker', 'w').close()\n")
    (build / "data" / "subj").mkdir(parents=True)
    lock = build / RUNS_DIR / "RUNNING"
    lock.parent.mkdir(parents=True)
    lock.write_text("4242\n")
    with pytest.raises(RuntimeError, match="pid 4242"):
        cmd_gate_run(root, NAME, out=io.StringIO(), running=lambda: [], alive=lambda pid: True)
    assert not (build / "ran.marker").exists()
    assert (build / "data" / "subj").is_dir() and not (build / "data" / ARCHIVE_DIR).exists()
    assert not (build / RUNS_DIR / "RUNS.md").exists()
    assert lock.read_text() == "4242\n"


def test_41b_live_lock_through_main(tmp_path, capsys):
    root, build = make_root(tmp_path)
    write_script(build, "verify_sd01_a.py", "")
    lock = build / RUNS_DIR / "RUNNING"
    lock.parent.mkdir(parents=True)
    lock.write_text(f"{os.getpid()}\n")
    assert main(["gate", "run", "--framework-root", str(root), "--build", NAME]) == 2
    assert f"pid {os.getpid()}" in capsys.readouterr().err
    assert lock.read_text() == f"{os.getpid()}\n"


@pytest.mark.parametrize("content, pid", [("999999\n", 999999), ("not-a-pid\n", None), ("", None)])
def test_41c_stale_lock_taken_over(tmp_path, content, pid):
    root, build = make_root(tmp_path)
    write_script(build, "verify_sd01_a.py", "")
    lock = build / RUNS_DIR / "RUNNING"
    lock.parent.mkdir(parents=True)
    lock.write_text(content)
    consulted = []
    out = io.StringIO()

    def alive(p):
        consulted.append(p)
        return False

    assert cmd_gate_run(root, NAME, out=out, running=lambda: [], alive=alive, clock=lambda: FIXED) == 0
    assert consulted == ([pid] if pid is not None else [])
    held = f"pid {pid} not running" if pid is not None else "no pid"
    assert f"[deltactl gate] stale lock {lock} ({held}): taken over" in out.getvalue()
    assert len(_rows(build)) == 1
    assert not lock.exists()


def test_41d_lock_holds_run_pid_while_running(tmp_path):
    root, build = make_root(tmp_path)
    write_script(build, "verify_sd01_a.py", LOCK_PROBE)
    out = io.StringIO()
    assert cmd_gate_run(root, NAME, out=out, running=lambda: [], clock=lambda: FIXED) == 0
    assert _values(out.getvalue())["lock"] == str(os.getpid())
    assert not (build / RUNS_DIR / "RUNNING").exists()


def test_41e_run_that_raises_removes_its_lock(tmp_path):
    root, build = make_root(tmp_path)
    write_script(build, "verify_sd01_a.py", "")
    (build / "data" / "subj").mkdir(parents=True)

    def running():
        raise RuntimeError("docker ps exited 1: boom")

    with pytest.raises(RuntimeError, match="boom"):
        cmd_gate_run(root, NAME, out=io.StringIO(), running=running, clock=lambda: FIXED)
    assert not (build / RUNS_DIR / "RUNNING").exists()


def test_41_lock_helpers(tmp_path):
    lock = acquire_run_lock(tmp_path, out=io.StringIO())
    assert lock.read_text() == f"{os.getpid()}\n"
    release_run_lock(lock)
    assert not lock.exists()
    lock = acquire_run_lock(tmp_path, out=io.StringIO())
    lock.write_text("1\n")  # another process's pid: never removed by this one
    release_run_lock(lock)
    assert lock.read_text() == "1\n"


def test_42_failure_continues_interrupt_stops(tmp_path, monkeypatch):
    root, build = make_root(tmp_path)
    write_script(build, "verify_sd01_a.py", "import sys\nsys.exit(1)\n")
    write_script(build, "verify_sd02_b.py", "print('second ran')\n")
    out = io.StringIO()
    assert cmd_gate_run(root, NAME, out=out, running=lambda: [], clock=ticking_clock()) == 1
    assert "second ran" in out.getvalue()
    rows = _rows(build)
    assert len(rows) == 2 and "| exit 1 |" in rows[0] and "| exit 0 |" in rows[1]

    real = gate.run_gate_script
    started = []

    def interrupt_first(script, *args, **kwargs):
        started.append(script.path.name)
        if script.num == 1:
            return None
        return real(script, *args, **kwargs)

    monkeypatch.setattr(gate, "run_gate_script", interrupt_first)
    out = io.StringIO()
    assert cmd_gate_run(root, NAME, out=out, running=lambda: [], clock=ticking_clock()) == 130
    assert started == ["verify_sd01_a.py"]
    assert "verify_sd02_b.py: not run" in out.getvalue()
    assert "| interrupted |" in _rows(build)[-1]


def test_43_child_argv_is_relative(tmp_path, monkeypatch):
    _, build = make_root(tmp_path)
    path = write_script(build, "verify_sd01_x.py", "")
    spy = PopenSpy()
    monkeypatch.setattr(subprocess, "Popen", spy)
    run_gate_script(GateScript(path, 1, ""), build, build / RUNS_DIR / "x.log",
                    python="/opt/py/bin/python", out=io.StringIO())
    argv, kwargs = spy.calls[0]
    assert argv == ["/opt/py/bin/python", "scripts/verify_sd01_x.py"]
    assert kwargs["cwd"] == build


def test_44_stripped_session_line(tmp_path, monkeypatch):
    _, build = make_root(tmp_path)
    path = write_script(build, "verify_sd01_x.py", "print('body')\n")
    monkeypatch.setenv("CLAUDE_PID", "123")
    monkeypatch.setenv("CLAUDECODE", "1")
    out = io.StringIO()
    log = build / RUNS_DIR / "x.log"
    run_gate_script(GateScript(path, 1, ""), build, log, out=out)
    expected = "[deltactl gate] calling-session variables stripped: CLAUDECODE, CLAUDE_PID"
    assert out.getvalue().splitlines()[0] == expected
    assert log.read_text().splitlines()[0] == expected


# --------------------------------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("leaf", ["run", "status", "preflight", "cleanup"])
def test_gate_leaves_require_build(tmp_path, leaf, capsys):
    root, _ = make_root(tmp_path)
    assert main(["gate", leaf, "--framework-root", str(root)]) == 2
    assert "--build <name> is required" in capsys.readouterr().err


def test_gate_run_dispatch(tmp_path, monkeypatch):
    root, _ = make_root(tmp_path)
    seen = []
    monkeypatch.setattr(core, "cmd_gate_run", lambda r, b, d, **k: seen.append((r, b, d, k)) or 0)
    argv = ["gate", "run", "--framework-root", str(root), "--build", NAME,
            "--directive", "sd01", "3a", "--no-archive"]
    assert main(argv) == 0
    assert seen == [(root, NAME, ["sd01", "3a"], {"python": None, "archive": False})]


def test_preflight_check_shape():
    check = PreflightCheck("x", "PASS", "fine")
    assert check.remedy == ""


# --------------------------------------------------------------------------------------------
# Mode 2 (console-54-1): the rename's printed commands and headings, by value
# --------------------------------------------------------------------------------------------


def test_rename_a_running_subject_names_deltactl_gate_cleanup(tmp_path):
    _, build = make_root(tmp_path)
    (build / "data" / "subj2").mkdir(parents=True)
    with pytest.raises(RuntimeError) as exc:
        archive_subjects(build, "L1", running=lambda: ["subj2-delta-1"])
    assert str(exc.value) == (
        "subject container subj2-delta-1 is running: nothing archived "
        "(stop it, or run deltactl gate cleanup)"
    )


def test_rename_the_interrupted_line(tmp_path, monkeypatch):
    _, build = make_root(tmp_path)
    path = write_script(build, "verify_sd01_x.py", "")
    monkeypatch.setattr(subprocess, "Popen", PopenSpy(interrupt=True, hang=True))
    out = io.StringIO()
    run_gate_script(GateScript(path, 1, ""), build, build / RUNS_DIR / "x.log", out=out)
    assert "\n[deltactl gate] interrupted: verify_sd01_x.py did not finish\n" in out.getvalue()


def test_rename_the_run_and_status_headings(tmp_path):
    root, build = make_root(tmp_path)
    write_script(build, "verify_sd01_a.py", "")
    out = io.StringIO()
    cmd_gate_run(root, NAME, archive=False, out=out, running=lambda: [], clock=ticking_clock())
    assert f"=== deltactl gate run: {NAME}" in out.getvalue().splitlines()
    out = io.StringIO()
    cmd_gate_status(root, NAME, out=out)
    assert out.getvalue().splitlines()[0] == f"=== deltactl gate status: {NAME}"


def test_rename_the_preflight_heading_and_its_remedies(tmp_path):
    root, build, daemon, tmp_root = ready_build(tmp_path)
    daemon.containers.append(
        ContainerMount("foreign-run", "running", str(root / "data" / "b2" / "data" / "x" / "modules"))
    )
    _, text = preflight(root, daemon, tmp_root)
    assert text.splitlines()[0] == f"=== deltactl gate preflight: {NAME}"
    assert "the operator cleans them up from their own build (deltactl gate cleanup --build <that build>)" in text

    def refuse_second(argv):
        if argv[:3] == ["docker", "network", "create"] and argv[-1] == "probe-1":
            return ok(rc=1, stderr="could not find an available address pool")
        return None

    daemon = Daemon()
    daemon.fail.append(refuse_second)
    check = check_network_headroom(daemon, needed=4, tag="probe")
    assert check.remedy == "the operator runs deltactl reap, then deltactl reap --yes"


def test_rename_the_cleanup_heading(tmp_path):
    root, build, daemon, tmp_root = cleanup_world(tmp_path)
    out = io.StringIO()
    cmd_gate_cleanup(root, NAME, dry_run=True, out=out, run=daemon, tmp_root=tmp_root)
    assert out.getvalue().splitlines()[0] == f"=== deltactl gate cleanup: {NAME} (dry run)"
