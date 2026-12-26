"""`deltactl gate`: discovery, runs, the index, preflight and cleanup.

No test reaches a real docker daemon, poetry or claude: every boundary is a fake `run`, and every
real child is a tiny Python script run under `sys.executable` inside `tmp_path`.
"""

import io
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from delta_console import cli, gate
from delta_console.gate import ContainerMount, GateScript
from tests.gitrepo import git, init_repo, status

NOW = datetime(2026, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
STAMP = "20260304T050607Z"


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path_factory):
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))
    for name in ("DELTA_GATE_OPERATOR", "DELTA_SHELL_GUARD", "PYENV_VERSION", "PYENV_DIR",
                 "VIRTUAL_ENV", "CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT",
                 "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR", "HOST_PROJECT_ROOT"):
        monkeypatch.delenv(name, raising=False)
    for name in list(os.environ):
        if name.startswith("CLAUDE_CODE_") and name != "CLAUDE_CODE_OAUTH_TOKEN":
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_AUTHOR_NAME", "T")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@example.invalid")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "T")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@example.invalid")


@pytest.fixture(autouse=True)
def _layout_not_under_test(monkeypatch):
    # M8's layout check reads git contracts these synthetic builds do not have; the default is
    # swapped for a no-directive result here, and tests/test_layout.py holds the real default.
    monkeypatch.setitem(
        gate.cmd_gate_run.__kwdefaults__,
        "layout",
        lambda build_dir, framework_root: SimpleNamespace(
            source="S", directives=[], owned=0, violations=[]
        ),
    )


def clock_fixed():
    return NOW


def make_build(tmp_path, name="b1", *, satellite=None, stems=(), compose=False):
    root = tmp_path / "root"
    build = root / "data" / name
    (build / "scripts").mkdir(parents=True)
    (build / "data").mkdir()
    if satellite is not None:
        (build / ".ai" / "milestones").mkdir(parents=True)
        (build / ".ai" / "source_root").write_text(str(satellite))
        for stem in stems:
            (build / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md").write_text("plan\n")
    if compose:
        (build / "docker-compose.yml").write_text("services: {}\n")
    return root, build


def script(build, name, body="print('hi')\n"):
    path = build / "scripts" / name
    path.write_text(body)
    return path


def lines(text):
    return text.splitlines()


# --- 1, 2: discovery and selection -----------------------------------------------------------


def test_1_discovery_orders_and_excludes(tmp_path):
    _, build = make_build(tmp_path)
    for name in ("verify_sd10_j.py", "verify_sd03b_x.py", "verify_sd01_a.py", "verify_sd03a_x.py",
                 "verify_sd02_b.py", "verify.py", "verify_template.py", "verify_sd04_z.txt"):
        script(build, name)
    found = gate.discover_gate_scripts(build)
    assert [s.sd_id for s in found] == ["SD01", "SD02", "SD03a", "SD03b", "SD10"]
    assert found[0].report_name == "GATE_SD01_OPERATOR_PASS.md"
    assert gate.discover_gate_scripts(tmp_path / "nowhere") == []


def test_2_selection_by_any_spelling(tmp_path):
    _, build = make_build(tmp_path)
    for name in ("verify_sd01_a.py", "verify_sd03a_x.py", "verify_sd03b_x.py"):
        script(build, name)
    scripts = gate.discover_gate_scripts(build)
    for spelling in ("SD03a", "sd03a", "sd_03a", "SD-03A", "3a", "003a"):
        assert [s.sd_id for s in gate.select_gate_scripts(scripts, [spelling])] == ["SD03a"]
    assert gate.select_gate_scripts(scripts, None) == scripts
    assert gate.select_gate_scripts(scripts, []) == scripts
    chosen = gate.select_gate_scripts(scripts, ["sd03b", "1", "SD01"])
    assert [s.sd_id for s in chosen] == ["SD03b", "SD01"]
    with pytest.raises(ValueError, match="SD01, SD03a, SD03b"):
        gate.select_gate_scripts(scripts, ["sd09"])


# --- 3: archiving ---------------------------------------------------------------------------


def test_3_archive_moves_directories_only(tmp_path):
    _, build = make_build(tmp_path)
    (build / "data" / "subj-a").mkdir()
    (build / "data" / "subj-a" / "f.txt").write_text("x")
    (build / "data" / "threads.db").write_text("db")
    (build / "data" / ".gate-archive" / "old").mkdir(parents=True)
    target = gate.archive_subjects(build, "L1", running=lambda: [])
    assert target == build / "data" / ".gate-archive" / "L1"
    assert (target / "subj-a" / "f.txt").read_text() == "x"
    assert not (build / "data" / "subj-a").exists()
    assert (build / "data" / "threads.db").exists()
    assert (build / "data" / ".gate-archive" / "old").is_dir()
    assert not (target / ".gate-archive").exists()


def test_3_archive_refuses_running_subject_and_existing_archive(tmp_path):
    _, build = make_build(tmp_path)
    (build / "data" / "subj2").mkdir()
    with pytest.raises(RuntimeError) as err:
        gate.archive_subjects(build, "L", running=lambda: ["subj2-delta-1"])
    assert str(err.value) == (
        "subject container subj2-delta-1 is running: nothing archived "
        "(stop it, or run deltactl gate cleanup)"
    )
    assert (build / "data" / "subj2").is_dir()
    existing = build / "data" / ".gate-archive" / "L"
    existing.mkdir(parents=True)
    (existing / "keep").write_text("k")
    with pytest.raises(RuntimeError, match="already exists"):
        gate.archive_subjects(build, "L", running=lambda: [])
    assert (build / "data" / "subj2").is_dir()
    assert (existing / "keep").read_text() == "k"


def test_3_no_subject_directory_archives_nothing(tmp_path):
    _, build = make_build(tmp_path)
    assert gate.archive_subjects(build, "L", running=lambda: pytest.fail("listed")) is None


def test_docker_container_names(tmp_path):
    seen = {}

    def run(argv, **kw):
        seen.update(argv=argv, **kw)
        return subprocess.CompletedProcess(argv, 0, "a\n\n b \n", "")

    assert gate.docker_container_names(run) == ["a", "b"]
    assert seen["argv"] == ["docker", "ps", "--format", "{{.Names}}"]
    assert seen["stdin"] is subprocess.DEVNULL and seen["timeout"] == 30

    def missing(argv, **kw):
        raise FileNotFoundError("docker")

    assert gate.docker_container_names(missing) == []
    with pytest.raises(RuntimeError):
        gate.docker_container_names(lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", "x"))


# --- 4: run_gate_script ------------------------------------------------------------------------

PROBE = (
    "import os, sys\n"
    "print('cwd', os.getcwd())\n"
    "for k in ('HOST_PROJECT_ROOT', 'DELTA_FRAMEWORK_ROOT', 'VIRTUAL_ENV', 'PYTHONUNBUFFERED',\n"
    "          'PYENV_VERSION', 'PYENV_DIR', 'CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_OAUTH_TOKEN'):\n"
    "    print(k, os.environ.get(k))\n"
    "print('stdin', repr(sys.stdin.read()))\n"
    "sys.exit(3)\n"
)


def probe_values(text):
    return {
        line.split(" ", 1)[0]: line.split(" ", 1)[1] for line in lines(text) if " " in line
    }


def test_4_real_child_environment_and_tee(tmp_path, monkeypatch):
    _, build = make_build(tmp_path)
    path = script(build, "verify_sd01_x.py", PROBE)
    monkeypatch.setenv("HOST_PROJECT_ROOT", "/decoy-host")
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "/decoy-fw")
    monkeypatch.setenv("VIRTUAL_ENV", "/decoy-venv")
    monkeypatch.setenv("PYENV_VERSION", "3.1")
    monkeypatch.setenv("PYENV_DIR", "/decoy-pyenv")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/cfg")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok")
    out, log = io.StringIO(), build / "x.log"
    gs = GateScript(path, 1, "")
    assert gate.run_gate_script(gs, build, log, out=out) == 3
    assert out.getvalue() == log.read_text()
    values = probe_values(out.getvalue())
    root = str(build.resolve())
    assert values["cwd"] == root
    assert values["HOST_PROJECT_ROOT"] == root
    assert values["DELTA_FRAMEWORK_ROOT"] == root
    assert values["VIRTUAL_ENV"] == "None"
    assert values["PYTHONUNBUFFERED"] == "1"
    assert values["PYENV_VERSION"] == "None" and values["PYENV_DIR"] == "None"
    assert values["CLAUDE_CONFIG_DIR"] == "/cfg"
    assert values["CLAUDE_CODE_OAUTH_TOKEN"] == "tok"
    assert values["stdin"] == "''"


def test_4_non_utf8_line_is_replaced(tmp_path):
    _, build = make_build(tmp_path)
    path = script(
        build, "verify_sd01_x.py",
        "import sys\nsys.stdout.buffer.write(b'bad \\xff byte\\n')\nsys.stdout.flush()\nsys.exit(4)\n",
    )
    out, log = io.StringIO(), build / "x.log"
    assert gate.run_gate_script(GateScript(path, 1, ""), build, log, out=out) == 4
    assert "bad \ufffd byte\n" in out.getvalue()
    assert "bad \ufffd byte\n" in log.read_text(encoding="utf-8")


def test_4_popen_invariants_and_relative_argv(tmp_path, monkeypatch):
    _, build = make_build(tmp_path)
    path = script(build, "verify_sd01_x.py", "print('x')\n")
    seen = {}
    real = subprocess.Popen

    def spy(argv, **kw):
        seen["argv"], seen["kw"] = argv, kw
        return real(argv, **kw)

    monkeypatch.setattr(subprocess, "Popen", spy)
    gate.run_gate_script(GateScript(path, 1, ""), build, build / "l.log", out=io.StringIO())
    assert seen["kw"]["stdin"] is subprocess.DEVNULL
    assert seen["kw"]["stdout"] is subprocess.PIPE
    assert seen["kw"]["stderr"] is subprocess.STDOUT
    assert seen["kw"]["cwd"] == build
    assert seen["argv"] == [sys.executable, "scripts/verify_sd01_x.py"]
    assert os.path.isabs(seen["argv"][0])


def test_4_python_argument_is_used(tmp_path, monkeypatch):
    _, build = make_build(tmp_path)
    path = script(build, "verify_sd01_x.py")
    seen = {}

    class Dead:
        stdout = io.BytesIO(b"")

        def wait(self, timeout=None):
            return 0

    def fake(argv, **kw):
        seen["argv"] = argv
        return Dead()

    monkeypatch.setattr(subprocess, "Popen", fake)
    gate.run_gate_script(GateScript(path, 1, ""), build, build / "l.log", python="py-x",
                         out=io.StringIO())
    assert seen["argv"][0] == "py-x"


def test_4_python_option_resolution(tmp_path, monkeypatch):
    from delta_console.commands import core

    root, build = make_build(tmp_path)
    cwd = tmp_path / "elsewhere"
    (cwd / "venv" / "bin").mkdir(parents=True)
    target = tmp_path / "real-python"
    target.write_text("")
    (cwd / "venv" / "bin" / "python").symlink_to(target)
    monkeypatch.chdir(cwd)
    seen = []
    monkeypatch.setattr(core, "cmd_gate_run", lambda *a, **kw: seen.append((a, kw)) or 0)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    for given, want in (
        ("venv/bin/python", str(cwd.resolve() / "venv" / "bin" / "python")),
        ("~/venv/bin/python", str(home / "venv" / "bin" / "python")),
        ("python3.12", "python3.12"),
    ):
        argv = ["--framework-root", str(root), "gate", "run", "--build", "b1", "--python", given]
        assert cli.main(argv) == 0
        assert seen[-1][1]["python"] == want
    assert "real-python" not in seen[0][1]["python"]
    assert seen[0][1]["archive"] is True and seen[0][0][2] is None


def test_4_framework_root_passes_through_cmd_gate_run_for_factory_scripts(tmp_path):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_x.py", "import os\nprint('FW', os.environ['DELTA_FRAMEWORK_ROOT'])\n")
    out = io.StringIO()
    assert gate.cmd_gate_run(root, "b1", out=out, running=lambda: [], clock=clock_fixed) == 0
    assert f"FW {build.resolve()}" in out.getvalue()


# --- 5, 6, 7, 10, 42, 47: runs and the index --------------------------------------------------


def rows(build):
    text = (build / ".ai/reports/gate_runs/RUNS.md").read_text()
    return [l for l in lines(text) if l.startswith("| 2")]


def test_5_sequence_isolation_rows_and_sha(tmp_path):
    import hashlib

    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py",
           "import os\nos.makedirs('data/dummy-target')\n")
    script(build, "verify_sd02_b.py",
           "import os, sys\nsys.exit(1 if os.path.exists('data/dummy-target') else 0)\n")
    out = io.StringIO()
    assert gate.cmd_gate_run(root, "b1", out=out, running=lambda: [], clock=clock_fixed) == 0
    first, second = rows(build)
    assert "| 1 | exit 0 |" in first and "| 1 | exit 0 |" in second  # the second sees it absent
    sha = hashlib.sha256((build / "scripts/verify_sd01_a.py").read_bytes()).hexdigest()
    assert first.endswith(f"| `{sha}` | — |")
    assert "`verify_sd01_a.py`" in first and "`verify_sd02_b.py`" in second
    assert (build / "data/.gate-archive" / f"{STAMP}_verify_sd02_b" / "dummy-target").is_dir()
    # an edit between runs is attempt 2 with the new bytes
    (build / "scripts/verify_sd01_a.py").write_text("print('edited')\n")
    later = lambda: NOW + timedelta(minutes=5)
    gate.cmd_gate_run(root, "b1", ["sd01"], out=io.StringIO(), running=lambda: [], clock=later)
    last = rows(build)[-1]
    assert "| 2 | exit 0 |" in last
    new_sha = hashlib.sha256(b"print('edited')\n").hexdigest()
    assert last.endswith(f"| `{new_sha}` | — |")
    assert "started (UTC)" in (build / ".ai/reports/gate_runs/RUNS.md").read_text()


def test_5_second_script_sees_first_subject_archived(tmp_path):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py", "import os\nos.makedirs('data/dummy-target')\n")
    script(build, "verify_sd02_b.py",
           "import os, sys\nprint('seen' if os.path.exists('data/dummy-target') else 'absent')\n"
           "sys.exit(1 if os.path.exists('data/dummy-target') else 0)\n")
    out = io.StringIO()
    assert gate.cmd_gate_run(root, "b1", out=out, running=lambda: [], clock=clock_fixed) == 0
    assert "absent" in out.getvalue() and "seen" not in out.getvalue()
    first, second = rows(build)
    assert "data/.gate-archive/" in second or "—" in second
    assert (build / "data/.gate-archive" / f"{STAMP}_verify_sd02_b" / "dummy-target").exists()


def test_5_same_second_runs_keep_two_logs_and_archives(tmp_path):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py", "import os\nos.makedirs('data/subj', exist_ok=True)\n")
    (build / "data" / "subj").mkdir()
    for _ in range(2):
        gate.cmd_gate_run(root, "b1", out=io.StringIO(), running=lambda: [], clock=clock_fixed)
        (build / "data" / "subj").mkdir(exist_ok=True)
    runs = build / ".ai/reports/gate_runs"
    assert (runs / f"verify_sd01_a_{STAMP}.log").exists()
    assert (runs / f"verify_sd01_a_{STAMP}-2.log").exists()
    archive = build / "data/.gate-archive"
    assert (archive / f"{STAMP}_verify_sd01_a" / "subj").is_dir()
    assert (archive / f"{STAMP}-2_verify_sd01_a" / "subj").is_dir()
    first, second = rows(build)
    assert f"verify_sd01_a_{STAMP}.log" in first and f"{STAMP}_verify_sd01_a" in first
    assert f"verify_sd01_a_{STAMP}-2.log" in second and f"{STAMP}-2_verify_sd01_a" in second


def test_5_archive_without_log_is_not_reused(tmp_path):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py")
    (build / "data" / ".gate-archive" / f"{STAMP}_verify_sd01_a").mkdir(parents=True)
    (build / "data" / "subj").mkdir()
    gate.cmd_gate_run(root, "b1", out=io.StringIO(), running=lambda: [], clock=clock_fixed)
    assert (build / "data/.gate-archive" / f"{STAMP}-2_verify_sd01_a" / "subj").is_dir()
    assert (build / ".ai/reports/gate_runs" / f"verify_sd01_a_{STAMP}-2.log").exists()


def test_6_interrupt_returns_130_and_stops(tmp_path, monkeypatch):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py")
    script(build, "verify_sd02_b.py")
    ran = []

    def fake(gs, build_dir, log, **kw):
        ran.append(gs.path.name)
        kw["out"].write("\n[deltactl gate] interrupted\n")
        return None

    monkeypatch.setattr(gate, "run_gate_script", fake)
    out = io.StringIO()
    assert gate.cmd_gate_run(root, "b1", out=out, running=lambda: [], clock=clock_fixed) == 130
    assert ran == ["verify_sd01_a.py"]
    assert "interrupted" in rows(build)[0]
    assert len(rows(build)) == 1
    assert "verify_sd02_b.py: not run" in out.getvalue()
    assert not (build / ".ai/reports/gate_runs/RUNNING").exists()


def test_6_keyboard_interrupt_inside_run_gate_script(tmp_path, monkeypatch):
    _, build = make_build(tmp_path)
    path = script(build, "verify_sd01_x.py")

    class Slow:
        def __init__(self):
            self.stdout = self
            self.calls = []

        def readline(self):
            raise KeyboardInterrupt

        def close(self):
            pass

        def wait(self, timeout=None):
            self.calls.append("wait")
            return 0

        def terminate(self):
            self.calls.append("terminate")

        def kill(self):
            self.calls.append("kill")

    proc = Slow()
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: proc)
    out, log = io.StringIO(), build / "l.log"
    assert gate.run_gate_script(GateScript(path, 1, ""), build, log, out=out) is None
    assert out.getvalue().endswith(
        "\n[deltactl gate] interrupted: verify_sd01_x.py did not finish\n"
    )
    assert "interrupted" in log.read_text()


def _run_or_fail(root, out):
    """`cmd_gate_run`, an escaping Ctrl-C made a failure: it would end the whole pytest session."""
    try:
        return gate.cmd_gate_run(root, "b1", out=out, running=lambda: [], clock=clock_fixed)
    except KeyboardInterrupt:
        pytest.fail("KeyboardInterrupt escaped cmd_gate_run")


@pytest.mark.parametrize("second", [KeyboardInterrupt, subprocess.TimeoutExpired("python", 30)])
def test_6_a_second_interrupt_or_a_child_that_outlives_the_wait_is_recorded(
    tmp_path, monkeypatch, second
):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py")
    script(build, "verify_sd02_b.py")
    calls = []

    class Stubborn:
        def __init__(self):
            self.stdout = self

        def readline(self):
            raise KeyboardInterrupt

        def close(self):
            pass

        def wait(self, timeout=None):
            calls.append(("wait", timeout))
            if timeout is not None:
                raise second
            return -9

        def terminate(self):
            calls.append(("terminate", None))

        def kill(self):
            calls.append(("kill", None))

    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: Stubborn())
    out = io.StringIO()
    assert _run_or_fail(root, out) == 130
    assert calls == [("wait", 30), ("kill", None), ("wait", None)]
    (row,) = rows(build)
    assert "| `verify_sd01_a.py` | 1 | interrupted |" in row
    assert "\n[deltactl gate] interrupted: verify_sd01_a.py did not finish\n" in out.getvalue()
    assert "verify_sd02_b.py: not run" in lines(out.getvalue())
    assert not (build / ".ai/reports/gate_runs/RUNNING").exists()


def test_6_an_interrupt_that_escapes_the_script_run_is_recorded(tmp_path, monkeypatch):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py")

    def escapes(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(gate, "run_gate_script", escapes)
    out = io.StringIO()
    assert _run_or_fail(root, out) == 130
    (row,) = rows(build)
    assert "| `verify_sd01_a.py` | 1 | interrupted |" in row


def test_7_green_run_no_archive_and_empty_data(tmp_path):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py")
    (build / "data" / "subj").mkdir()
    assert gate.cmd_gate_run(root, "b1", out=io.StringIO(), archive=False, clock=clock_fixed) == 0
    assert (build / "data" / "subj").is_dir()
    assert " | — | `" in rows(build)[0]
    assert not (build / "data/.gate-archive").exists()
    (build / "data" / "subj").rmdir()
    assert gate.cmd_gate_run(root, "b1", out=io.StringIO(), running=lambda: [],
                             clock=lambda: NOW + timedelta(seconds=9)) == 0
    assert " | — | `" in rows(build)[1]
    assert not (build / "data/.gate-archive").exists()


def test_42_failing_script_does_not_stop_the_run(tmp_path):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py", "import sys\nsys.exit(1)\n")
    script(build, "verify_sd02_b.py")
    assert gate.cmd_gate_run(root, "b1", out=io.StringIO(), running=lambda: [],
                             clock=clock_fixed) == 1
    first, second = rows(build)
    assert "exit 1" in first and "exit 0" in second


def test_run_refuses_unknown_and_missing(tmp_path):
    root, build = make_build(tmp_path)
    with pytest.raises(FileNotFoundError, match="scripts/verify_sd\\*.py"):
        gate.cmd_gate_run(root, "b1", out=io.StringIO())
    script(build, "verify_sd01_a.py")
    with pytest.raises(ValueError):
        gate.cmd_gate_run(root, "b1", ["sd77"], out=io.StringIO())
    assert not (build / ".ai/reports").exists()
    with pytest.raises(FileNotFoundError, match="build directory not found"):
        gate.cmd_gate_run(root, "zz", out=io.StringIO())


def old_index(build, header, row):
    path = build / ".ai/reports/gate_runs/RUNS.md"
    path.parent.mkdir(parents=True)
    rule = "|" + " --- |" * (header.count("|") - 1)
    path.write_text(f"# Gate runs\n\n{header}\n{rule}\n{row}\n")
    return path


def test_10_older_indexes_gain_headers_not_rows(tmp_path):
    base = "| started (UTC) | script | attempt | outcome | duration | log | archive |"
    row = "| 2026-01-01T00:00:00Z | `verify_sd01_a.py` | 1 | exit 0 | 1.0s | `a.log` | — |"
    with_sha = base + " script sha256 |"
    row_sha = row + " `abc` |"
    for header, old_row in ((base, row), (with_sha, row_sha)):
        t = tmp_path / ("x" + str(len(header)))
        t.mkdir()
        root, build = make_build(t)
        script(build, "verify_sd01_a.py")
        index = old_index(build, header, old_row)
        gate.cmd_gate_run(root, "b1", out=io.StringIO(), running=lambda: [], clock=clock_fixed)
        text = index.read_text()
        head = [l for l in lines(text) if l.startswith("| started")][0]
        assert "script sha256" in head and head.rstrip().endswith("mode |")
        assert head.count("script sha256") == 1 and head.count("mode") == 1
        assert old_row in lines(text)
        assert "| 2 | exit 0 |" in rows(build)[-1]


@pytest.mark.parametrize(("value", "mode"), [("1", "operator"), ("0", "—"), ("", "—"), (None, "—")])
def test_47_mode_column(tmp_path, monkeypatch, value, mode):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py")
    if value is not None:
        monkeypatch.setenv("DELTA_GATE_OPERATOR", value)
    gate.cmd_gate_run(root, "b1", out=io.StringIO(), running=lambda: [], clock=clock_fixed)
    assert rows(build)[0].endswith(f"| {mode} |")


def test_default_clock_is_utc_and_stamp_ends_z(tmp_path):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py")
    gate.cmd_gate_run(root, "b1", out=io.StringIO(), running=lambda: [])
    log = next((build / ".ai/reports/gate_runs").glob("*.log"))
    assert log.stem.endswith("Z")
    assert rows(build)[0].split("|")[1].strip().endswith("Z")


# --- 8, 9, 39, 38: status ------------------------------------------------------------------


def test_8_status_output(tmp_path):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py")
    script(build, "verify_sd02_b.py", "import sys\nsys.exit(1)\n")
    script(build, "verify_sd03_c.py")
    gate.cmd_gate_run(root, "b1", ["sd01", "sd02"], out=io.StringIO(), running=lambda: [],
                      clock=clock_fixed)
    (build / ".ai/reports/GATE_SD01_OPERATOR_PASS.md").write_text("ok")
    out = io.StringIO()
    assert gate.cmd_gate_status(root, "b1", out=out) == 0
    got = lines(out.getvalue())
    assert got[0] == "=== deltactl gate status: b1"
    started = clock_fixed().strftime("%Y-%m-%dT%H:%M:%SZ")
    assert got[1:] == [
        f"SD01 verify_sd01_a.py: runs: 1, last: {started} attempt 1 exit 0, report: yes",
        f"SD02 verify_sd02_b.py: runs: 1, last: {started} attempt 1 exit 1, report: MISSING",
        "SD03 verify_sd03_c.py: runs: 0, last: never run, report: MISSING",
    ]


def test_8_status_names_the_last_run_s_own_start_and_attempt(tmp_path):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py")
    starts = iter([datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
                   datetime(2026, 1, 2, 4, 4, 5, tzinfo=timezone.utc)])
    for _ in range(2):
        gate.cmd_gate_run(root, "b1", out=io.StringIO(), running=lambda: [],
                          clock=lambda: next(starts))
    out = io.StringIO()
    assert gate.cmd_gate_status(root, "b1", out=out) == 0
    assert lines(out.getvalue())[1] == (
        "SD01 verify_sd01_a.py: runs: 2, last: 2026-01-02T04:04:05Z attempt 2 exit 0, "
        "report: MISSING"
    )


def test_8_status_without_scripts(tmp_path):
    root, build = make_build(tmp_path)
    out = io.StringIO()
    assert gate.cmd_gate_status(root, "b1", out=out) == 0
    assert out.getvalue().endswith(f"no gate scripts (scripts/verify_sd*.py) in {build}\n")


def test_9_and_21_and_29_missing_build_exits_2(tmp_path, capsys):
    root = tmp_path / "root"
    (root / "data").mkdir(parents=True)
    for argv in (["gate", "status"], ["gate", "preflight"], ["gate", "cleanup", "--dry-run"],
                 ["gate", "run"]):
        rc = cli.main(["--framework-root", str(root), *argv, "--build", "ghost"])
        assert rc == 2
        assert "ghost" in capsys.readouterr().err


def test_build_flag_is_required(tmp_path, capsys):
    root = tmp_path / "root"
    root.mkdir()
    for leaf in ("run", "status", "preflight", "cleanup"):
        assert cli.main(["--framework-root", str(root), "gate", leaf]) == 2
        assert "--build" in capsys.readouterr().err


def test_38_satellite_discovery_selection_and_messages(tmp_path):
    sat = tmp_path / "sat"
    sat.mkdir()
    root, build = make_build(tmp_path, satellite=sat, stems=("DeltaConsoleCore", "DeltaConsoleCycle"))
    assert gate.snake_case("DeltaConsoleCycle") == "delta_console_cycle"
    assert gate.discover_gate_scripts(build) == []
    out = io.StringIO()
    gate.cmd_gate_status(root, "b1", out=out)
    assert (
        f"no gate scripts (scripts/verify_delta_console_core.py, "
        f"scripts/verify_delta_console_cycle.py) in {build}\n"
    ) in out.getvalue()
    script(build, "verify_delta_console_core.py")
    script(build, "verify_sd01_x.py")
    found = gate.discover_gate_scripts(build)
    assert [s.sd_id for s in found] == ["DeltaConsoleCore"]
    assert found[0].stem == "DeltaConsoleCore" and found[0].num == 0
    assert gate.select_gate_scripts(found, ["deltaconsolecore"]) == found
    assert gate.select_gate_scripts(found, ["Delta_Console_Core"]) == found
    with pytest.raises(ValueError, match="DeltaConsoleCore"):
        gate.select_gate_scripts(found, ["nope"])


def test_38_satellite_run_refusal_names_the_pattern(tmp_path):
    sat = tmp_path / "sat"
    sat.mkdir()
    root, build = make_build(tmp_path, satellite=sat, stems=("DeltaConsoleCore",))
    with pytest.raises(FileNotFoundError, match="scripts/verify_delta_console_core.py"):
        gate.cmd_gate_run(root, "b1", out=io.StringIO())


def test_39_satellite_framework_root_and_report(tmp_path, monkeypatch):
    sat = tmp_path / "sat"
    (sat / ".ai/reports").mkdir(parents=True)
    root, build = make_build(tmp_path, satellite=sat, stems=("DeltaConsoleCore",))
    script(build, "verify_delta_console_core.py",
           "import os\nprint('FW', os.environ['DELTA_FRAMEWORK_ROOT'])\n")
    monkeypatch.chdir(root.parent)
    out = io.StringIO()
    rel = Path(root.name)
    assert gate.cmd_gate_run(rel, "b1", out=out, clock=clock_fixed) == 0
    assert f"FW {root.resolve()}" in out.getvalue()
    status_out = io.StringIO()
    gate.cmd_gate_status(root, "b1", out=status_out)
    assert "report: MISSING" in status_out.getvalue()
    (sat / ".ai/reports/GATE_DeltaConsoleCore_b1.md").write_text("ok")
    status_out = io.StringIO()
    gate.cmd_gate_status(root, "b1", out=status_out)
    assert "report: yes" in status_out.getvalue()


# --- 41: the run lock --------------------------------------------------------------------------


def test_41_live_lock_refuses_everything(tmp_path):
    root, build = make_build(tmp_path)
    ran = build / "ran"
    script(build, "verify_sd01_a.py", f"open({str(ran)!r}, 'w').write('x')\n")
    (build / "data" / "subj").mkdir()
    lock = build / ".ai/reports/gate_runs/RUNNING"
    lock.parent.mkdir(parents=True)
    lock.write_text("4242\n")
    with pytest.raises(RuntimeError, match="pid 4242"):
        gate.cmd_gate_run(root, "b1", out=io.StringIO(), running=lambda: [],
                          alive=lambda pid: True, clock=clock_fixed)
    assert not ran.exists()
    assert (build / "data" / "subj").is_dir()
    assert not (build / ".ai/reports/gate_runs/RUNS.md").exists()
    assert lock.read_text() == "4242\n"


def test_41_live_lock_through_main_exits_2(tmp_path, capsys, monkeypatch):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py")
    lock = build / ".ai/reports/gate_runs/RUNNING"
    lock.parent.mkdir(parents=True)
    lock.write_text(f"{os.getpid()}\n")
    assert cli.main(["--framework-root", str(root), "gate", "run", "--build", "b1"]) == 2
    assert f"pid {os.getpid()}" in capsys.readouterr().err


@pytest.mark.parametrize("content", ["4242\n", "", "garbage\n"])
def test_41_stale_lock_is_taken_over(tmp_path, content):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py")
    lock = build / ".ai/reports/gate_runs/RUNNING"
    lock.parent.mkdir(parents=True)
    lock.write_text(content)
    asked = []
    out = io.StringIO()
    rc = gate.cmd_gate_run(root, "b1", out=out, running=lambda: [], clock=clock_fixed,
                           alive=lambda pid: asked.append(pid) or False)
    assert rc == 0
    assert "[deltactl gate] stale lock" in out.getvalue()
    assert asked == ([4242] if content.strip() == "4242" else [])
    assert len(rows(build)) == 1
    assert not lock.exists()


def test_41_lock_holds_pid_while_running(tmp_path):
    root, build = make_build(tmp_path)
    lock = build / ".ai/reports/gate_runs/RUNNING"
    script(build, "verify_sd01_a.py", f"print('LOCK', open({str(lock)!r}).read().strip())\n")
    out = io.StringIO()
    gate.cmd_gate_run(root, "b1", out=out, running=lambda: [], clock=clock_fixed)
    assert f"LOCK {os.getpid()}" in out.getvalue()
    assert not lock.exists()


def test_41_raising_run_removes_lock_and_directory(tmp_path):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py")
    (build / "data" / "subj-a").mkdir()
    with pytest.raises(RuntimeError, match="subj-a-delta-1"):
        gate.cmd_gate_run(root, "b1", out=io.StringIO(), running=lambda: ["subj-a-delta-1"],
                          clock=clock_fixed)
    assert not (build / ".ai/reports/gate_runs").exists()
    assert (build / "data" / "subj-a").is_dir()


def test_release_leaves_a_foreign_lock(tmp_path):
    _, build = make_build(tmp_path)
    lock = gate.acquire_run_lock(build, out=io.StringIO())
    lock.write_text("1\n")
    gate.release_run_lock(lock)
    assert lock.read_text() == "1\n"


# --- 30, 44: calling-session scrubbing -----------------------------------------------------


def test_30_stripped_names_line_in_log_and_output(tmp_path, monkeypatch):
    _, build = make_build(tmp_path)
    path = script(build, "verify_sd01_x.py")
    gs = GateScript(path, 1, "")
    out, log = io.StringIO(), build / "a.log"
    gate.run_gate_script(gs, build, log, out=out)
    first = "[deltactl gate] calling-session variables stripped: none\n"
    assert out.getvalue().startswith(first) and log.read_text().startswith(first)
    monkeypatch.setenv("CLAUDECODE", "secret-value")
    monkeypatch.setenv("CLAUDE_PID", "1")
    monkeypatch.setenv("DELTA_SHELL_GUARD", "on")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/cfg")
    out, log = io.StringIO(), build / "b.log"
    gate.run_gate_script(gs, build, log, out=out)
    assert gate.stripped_calling_session() == ["CLAUDECODE", "CLAUDE_PID", "DELTA_SHELL_GUARD"]
    head = "[deltactl gate] calling-session variables stripped: CLAUDECODE, CLAUDE_PID, DELTA_SHELL_GUARD\n"
    assert out.getvalue().startswith(head) and log.read_text().startswith(head)
    assert "secret-value" not in out.getvalue()
    assert gate.stripped_calling_session({"A": "1", "CLAUDE_CODE_X": "2"}) == ["CLAUDE_CODE_X"]


def test_44_exact_first_line(tmp_path, monkeypatch):
    _, build = make_build(tmp_path)
    path = script(build, "verify_sd01_x.py",
                  "import os\nprint('TOK', os.environ.get('CLAUDE_CODE_OAUTH_TOKEN'))\n")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_PID", "2")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "tok")
    out = io.StringIO()
    gate.run_gate_script(GateScript(path, 1, ""), build, build / "l.log", out=out)
    assert lines(out.getvalue())[0] == (
        "[deltactl gate] calling-session variables stripped: CLAUDECODE, CLAUDE_PID"
    )
    assert "TOK tok" in out.getvalue()


# --- 45: headings ---------------------------------------------------------------------------


def test_45_headings(tmp_path):
    root, build = make_build(tmp_path, "b1")
    script(build, "verify_sd01_a.py")
    out = io.StringIO()
    gate.cmd_gate_run(root, "b1", out=out, running=lambda: [], clock=clock_fixed)
    assert lines(out.getvalue())[0] == "=== deltactl gate run: b1"
    out = io.StringIO()
    gate.cmd_gate_cleanup(root, "b1", dry_run=True, out=out, run=FakeDocker().run,
                          tmp_root=tmp_path / "tmp")
    assert lines(out.getvalue())[0] == "=== deltactl gate cleanup: b1 (dry run)"
    out = io.StringIO()
    gate.cmd_gate_preflight(root, "b1", out=out, run=FakeDocker().run, which=lambda t: "/x",
                            environ={}, tmp_root=tmp_path / "tmp")
    assert lines(out.getvalue())[0] == "=== deltactl gate preflight: b1"


def test_45_interrupted_line_and_not_run_summary(tmp_path, monkeypatch):
    root, build = make_build(tmp_path)
    script(build, "verify_sd01_a.py")
    script(build, "verify_sd02_b.py")

    class Proc:
        def __init__(self):
            self.stdout = self

        def readline(self):
            raise KeyboardInterrupt

        def close(self):
            pass

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: Proc())
    out = io.StringIO()
    assert gate.cmd_gate_run(root, "b1", out=out, running=lambda: [], clock=clock_fixed) == 130
    assert "\n[deltactl gate] interrupted: verify_sd01_a.py did not finish\n" in out.getvalue()
    assert "verify_sd02_b.py: not run" in lines(out.getvalue())
    assert "verify_sd02_b" not in "".join(rows(build))


# --- 48: operator_run_ended ------------------------------------------------------------------


def write_index(build, *body):
    path = build / ".ai/reports/gate_runs/RUNS.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    head = (
        "# Gate runs\n\n| started (UTC) | script | attempt | outcome | duration | log | archive "
        "| script sha256 | mode |\n| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
    )
    path.write_text(head + "".join(f"{b}\n" for b in body))


def row(start, script_name, outcome, dur, mode="operator"):
    cells = f"| {start} | `{script_name}` | 1 | {outcome} | {dur} | `l.log` | — | `abc` |"
    return f"{cells} {mode} |" if mode is not None else cells


def test_48_operator_run_ended(tmp_path):
    _, build = make_build(tmp_path)
    assert gate.operator_run_ended(build, "SD_01_WebUi") is None
    name = "verify_sd_01_web_ui.py"
    write_index(
        build,
        row("2026-01-01T00:00:00Z", name, "exit 0", "5.0s", "—"),
        row("2026-01-02T00:00:00Z", name, "exit 0", "5.0s", None),
        row("2026-01-03T00:00:00Z", "verify_sd_01_web.py", "exit 0", "5.0s"),
        row("2026-01-04T00:00:00Z", name, "exit 0", "soon"),
        row("2026-01-05T00:00:00Z", name, "exit 0", "infs"),
        row("2026-01-06T00:00:00Z", name, "exit 0", "nans"),
        row("not-a-time", name, "exit 0", "5.0s"),
    )
    assert gate.operator_run_ended(build, "SD_01_WebUi") is None
    write_index(
        build,
        row("2026-01-08T00:00:00Z", name, "interrupted", "90.5s"),
        row("2026-01-07T00:00:00Z", name, "exit 1", "10.0s"),
        row("2026-01-09T00:00:00Z", name, "exit 0", "inf"),
    )
    assert gate.operator_run_ended(build, "SD_01_WebUi") == datetime(
        2026, 1, 8, 0, 1, 30, 500000, tzinfo=timezone.utc
    )


def test_48_round_trip_with_a_real_run(tmp_path, monkeypatch):
    sat = tmp_path / "sat"
    sat.mkdir()
    root, build = make_build(tmp_path, satellite=sat, stems=("SD_01_WebUi",))
    monkeypatch.setenv("DELTA_GATE_OPERATOR", "1")
    script(build, "verify_sd_01_web_ui.py")
    gate.cmd_gate_run(root, "b1", out=io.StringIO(), running=lambda: [], clock=clock_fixed)
    ended = gate.operator_run_ended(build, "SD_01_WebUi")
    assert ended is not None and NOW <= ended < NOW + timedelta(seconds=60)


# --- 11–21, 34, 35, 40: preflight -------------------------------------------------------------


class FakeDocker:
    """A fake `run`: answers docker/poetry argv, delegates git to the real one."""

    def __init__(self, containers=(), *, networks_ok=8, network_error="quota", rm_rc=0,
                 create_timeout_at=None, rm_timeout=False, ps_rc=0, poetry=None, images=(),
                 net_users=None, image_users=None, networks=None, fail=None, rm_fail=()):
        self.containers = list(containers)
        self.calls: list[list[str]] = []
        self.kwargs: list[dict] = []
        self.created: list[str] = []
        self.networks_ok, self.network_error, self.rm_rc = networks_ok, network_error, rm_rc
        self.create_timeout_at, self.rm_timeout = create_timeout_at, rm_timeout
        self.ps_rc, self.poetry = ps_rc, poetry
        self.images = set(images)
        self.net_users = net_users or {}
        self.image_users = image_users or {}
        self.networks = networks or {}
        self.fail = fail
        self.rm_fail = set(rm_fail)
        self.removed: list[str] = []

    def done(self, argv, rc=0, out="", err=""):
        return subprocess.CompletedProcess(argv, rc, out, err)

    def run(self, argv, **kw):
        argv = list(argv)
        self.calls.append(argv)
        self.kwargs.append(kw)
        if argv[0] == "git":
            return subprocess.run(argv, **{k: v for k, v in kw.items() if k in (
                "capture_output", "text", "timeout", "stdin")})
        if self.fail and self.fail(argv):
            return self.done(argv, 1, "", "daemon down")
        if argv[:2] == ["docker", "ps"] and "-aq" in argv:
            if self.ps_rc:
                return self.done(argv, self.ps_rc, "", "Cannot connect")
            return self.done(argv, 0, "".join(f"id{i}\n" for i, _ in enumerate(self.containers)))
        if argv[:2] == ["docker", "inspect"]:
            return self.done(argv, 0, "".join(
                f"/{c.name}\t{c.state}\t{c.modules_source}\t{c.project}\n" for c in self.containers
            ))
        if argv[:3] == ["docker", "network", "create"]:
            index = len(self.created)
            if self.create_timeout_at == index:
                raise subprocess.TimeoutExpired(argv, 30)
            if index >= self.networks_ok:
                return self.done(argv, 1, "", self.network_error)
            self.created.append(argv[-1])
            return self.done(argv)
        if argv[:3] == ["docker", "network", "rm"] and all(a in self.created for a in argv[3:]):
            if self.rm_timeout:
                raise subprocess.TimeoutExpired(argv, 60)
            if self.rm_rc == 0:
                self.created = [n for n in self.created if n not in argv[3:]]
            return self.done(argv, self.rm_rc, "", "refused" if self.rm_rc else "")
        if argv[:3] == ["docker", "network", "ls"]:
            project = argv[4].split("=", 2)[2]
            return self.done(argv, 0, "".join(f"{n}\n" for n in self.networks.get(project, [])))
        if argv[:2] == ["docker", "ps"] and "--filter" in argv:
            flt = argv[argv.index("--filter") + 1]
            kind, _, value = flt.partition("=")
            users = (self.net_users if kind == "network" else self.image_users).get(value, [])
            return self.done(argv, 0, "".join(f"{u}\n" for u in users))
        if argv[:3] == ["docker", "image", "ls"]:
            return self.done(argv, 0, "img\n" if argv[-1] in self.images else "")
        if argv[:2] == ["docker", "rm"] or argv[:3] in (["docker", "network", "rm"],
                                                        ["docker", "image", "rm"]):
            target = argv[-1]
            if target in self.rm_fail:
                return self.done(argv, 1, "", "no such container")
            self.removed.append(target)
            self.containers = [c for c in self.containers if c.name != target]
            return self.done(argv)
        if argv[:2] == ["poetry", "env"]:
            if callable(self.poetry):
                return self.poetry(argv, kw)
            return self.done(argv, 0, f"{self.poetry}\n")
        raise AssertionError(f"unexpected command {argv}")

    def commands(self):
        return {tuple(a[:2]) for a in self.calls}


def env_file(build, key="gk", root=None, extra=""):
    (build / ".env").write_text(
        f"GOOGLE_API_KEY={key}\nHOST_PROJECT_ROOT={root or build.resolve()}\n{extra}"
    )


def ready(tmp_path, name="b1"):
    root, build = make_build(tmp_path, name)
    env_file(build)
    venv = tmp_path / "poetry-venv"
    venv.mkdir(exist_ok=True)
    runtime = ContainerMount(f"{name}-delta-1", "running", str(build.resolve() / "modules"), name)
    return root, build, FakeDocker([runtime], poetry=str(venv))


def preflight(root, fake, *, project="b1", tmp_root=None, which=None, environ=None):
    out = io.StringIO()
    rc = gate.cmd_gate_preflight(
        root, project, out=out, run=fake.run, which=which or (lambda t: f"/bin/{t}"),
        environ={} if environ is None else environ,
        tmp_root=tmp_root if tmp_root is not None else root.parent / "tmp-empty",
    )
    return rc, out.getvalue()


def test_11_ready_build_passes_nine_checks(tmp_path):
    root, build, fake = ready(tmp_path)
    rc, text = preflight(root, fake)
    assert rc == 0
    got = [l for l in lines(text) if l.startswith("[")]
    assert [l.split(" ")[1] for l in got] == [
        ".env", "shell", "tools", "host", "runtime", "own", "foreign", "networks", "stubs"
    ]
    assert all(l.startswith("[PASS]") for l in got) and len(got) == 9
    assert lines(text)[-1] == "=== preflight: 0 FAIL, 0 STOP (9 passed)"
    assert fake.created == []


def test_12_env_file_cases(tmp_path):
    root, build, fake = ready(tmp_path)
    (build / ".env").unlink()
    rc, text = preflight(root, fake)
    assert rc == 1 and "[STOP] .env" in text
    (build / ".env").write_text(f"GOOGLE_API_KEY=k\n")
    assert "[STOP] .env" in preflight(root, fake)[1]
    (build / ".env").write_text(f"GOOGLE_API_KEY=\nHOST_PROJECT_ROOT={build.resolve()}\n")
    assert "[STOP] .env" in preflight(root, fake)[1]
    (build / ".env").write_text("GOOGLE_API_KEY=DECOYKEY\nHOST_PROJECT_ROOT=/another-tree-root\n")
    rc, text = preflight(root, fake)
    assert "[STOP] .env" in text
    assert "/another-tree-root" not in text and "DECOYKEY" not in text
    for gk, hp in (('"DECOYKEY"', f"'{build.resolve()}'"), ("'DECOYKEY'", f'"{build.resolve()}"')):
        (build / ".env").write_text(f"# note\n\nGOOGLE_API_KEY={gk}\nHOST_PROJECT_ROOT={hp}\n")
        rc, text = preflight(root, fake)
        assert "[PASS] .env" in text and "DECOYKEY" not in text


def test_read_env_file(tmp_path):
    path = tmp_path / ".env"
    path.write_text("# c\n\nA=1\nB=\"two\"\nC='three'\nD=\nexport E=5\nbad line\n")
    assert gate.read_env_file(path) == {"A": "1", "B": "two", "C": "three", "D": "", "E": "5"}


def test_13_shell_check(tmp_path):
    root, build, fake = ready(tmp_path)
    assert "[PASS] shell" in preflight(root, fake)[1]
    assert "[PASS] shell" in preflight(root, fake, environ={"HOST_PROJECT_ROOT": str(build.resolve())})[1]
    for value in ("/another-tree", ""):
        rc, text = preflight(root, fake, environ={"HOST_PROJECT_ROOT": value})
        assert rc == 1 and "[FAIL] shell" in text and "/another-tree" not in text


def test_14_tools_and_docker_missing(tmp_path):
    root, build, fake = ready(tmp_path)
    rc, text = preflight(root, fake, which=lambda t: None if t == "claude" else "/x")
    assert "[STOP] tools not on PATH: claude" in text and rc == 1
    fake = FakeDocker(poetry=str(tmp_path / "poetry-venv"))
    stub_root = tmp_path / "stubs"
    stub_root.mkdir()
    (stub_root / "gate-stub-1").mkdir()
    rc, text = preflight(root, fake, which=lambda t: None if t == "docker" else "/x",
                         tmp_root=stub_root)
    assert [l for l in lines(text) if l.startswith("[STOP] docker")]
    assert text.count("[STOP] docker") == 1
    for gone in ("runtime", "own subjects", "foreign subjects", "networks"):
        assert f"] {gone}" not in text
    assert "[FAIL] stubs" in text
    assert not [a for a in fake.calls if a[0] == "docker"]


def test_15_host_venv_failure_modes(tmp_path):
    root, build, fake = ready(tmp_path)
    venv = tmp_path / "poetry-venv"
    seen = {}

    def poetry(argv, kw):
        seen.update(kw, argv=argv)
        return fake.done(argv, 0, f"{venv}\n")

    fake.poetry = poetry
    assert "[PASS] host venv" in preflight(root, fake)[1]
    assert seen["argv"] == ["poetry", "env", "info", "-p"]
    assert seen["cwd"] == build and "VIRTUAL_ENV" not in seen["env"]
    assert seen["stdin"] is subprocess.DEVNULL
    remedy = "poetry install (from the build root)"
    gone = tmp_path / "missing-dir"

    def raising(exc):
        def go(argv, kw):
            raise exc
        return go

    cases = [
        lambda a, k: fake.done(a, 0, f"{gone}\n"),
        lambda a, k: fake.done(a, 1, "", "boom"),
        raising(FileNotFoundError("poetry")),
        raising(subprocess.TimeoutExpired(["poetry"], 60)),
        lambda a, k: fake.done(a, 0, "\n"),
        lambda a, k: fake.done(a, 2, f"{venv}\n"),
    ]
    for case in cases:
        fake.poetry = case
        rc, text = preflight(root, fake)
        assert "[FAIL] host venv" in text and f"remedy: {remedy}" in text
        assert "error:" not in text


def test_16_runtime_check(tmp_path):
    root, build, fake = ready(tmp_path)
    good = fake.containers[0]
    cases = [
        [],
        [ContainerMount("b1-delta-1", "exited", good.modules_source, "b1")],
        [ContainerMount("b1-delta-1", "running", "/other/modules", "b1")],
    ]
    for containers in cases:
        fake.containers = containers
        rc, text = preflight(root, fake)
        assert "[FAIL] runtime" in text and "remedy: docker compose up -d --build" in text


def test_17_subject_classification(tmp_path):
    root, build, fake = ready(tmp_path)
    modules = str(build.resolve() / "modules")
    other = str(tmp_path / "root" / "data" / "b10" / "data" / "s1" / "modules")
    cm = ContainerMount
    fake.containers = [
        cm("b1-delta-1", "running", modules),
        cm("mine-delta-1", "exited", str(build.resolve() / "data" / "mine" / "modules")),
        cm("theirs-delta-1", "running", str(tmp_path / "root" / "data" / "b2" / "data" / "t" / "modules")),
        cm("prefix-delta-1", "exited", other),
        cm("fw", "running", str(tmp_path / "root" / "modules")),
        cm("mountless", "running", ""),
        cm("old", "running", str(build.resolve() / "data-old" / "x" / "modules")),
    ]
    rc, text = preflight(root, fake)
    own = [l for l in lines(text) if l.startswith("[FAIL] own subjects")][0]
    foreign = [l for l in lines(text) if l.startswith("[STOP] foreign subjects")][0]
    assert "mine-delta-1" in own and "theirs" not in own
    assert "theirs-delta-1" in foreign and "prefix-delta-1" in foreign
    assert "mine-delta-1" not in foreign and "fw" not in foreign.split("subjects")[1]
    assert "old" not in foreign and "mountless" not in foreign
    assert "remedy: deltactl gate cleanup --build b1" in text
    assert ("remedy: the operator cleans them up from their own build "
            "(deltactl gate cleanup --build <that build>)") in text
    own_list = gate.own_subject_containers(build, fake.containers)
    assert [c.name for c in own_list] == ["mine-delta-1"]


def test_18_network_probe(tmp_path):
    fake = FakeDocker()
    check = gate.check_network_headroom(fake.run, tag="t")
    assert check == gate.PreflightCheck("networks", "PASS", "8 networks available")
    assert fake.created == []
    fake = FakeDocker(networks_ok=3, network_error="pool exhausted")
    check = gate.check_network_headroom(fake.run, tag="t")
    assert check.status == "STOP" and "3/8" in check.detail and "pool exhausted" in check.detail
    assert check.remedy == "the operator runs deltactl reap, then deltactl reap --yes"
    assert fake.created == []
    fake = FakeDocker(create_timeout_at=2)
    check = gate.check_network_headroom(fake.run, tag="t")
    assert check.status == "STOP" and "t-2" in check.detail
    assert check.remedy == "docker network rm t-2"
    assert fake.created == []
    fake = FakeDocker()
    gate.check_network_headroom(fake.run)
    assert all(c.startswith(f"delta-preflight-{os.getpid()}-") for c in
               [a[-1] for a in fake.calls if a[:3] == ["docker", "network", "create"]])
    for kwargs in ({"rm_rc": 1}, {"rm_timeout": True}):
        fake = FakeDocker(networks_ok=2, **kwargs)
        check = gate.check_network_headroom(fake.run, needed=2, tag="t")
        assert check.status == "STOP" and "t-0" in check.detail and "t-1" in check.detail
        assert check.remedy == "docker network rm t-0 t-1"


def test_18_a_docker_that_cannot_start_is_a_stop_never_a_traceback():
    fake = FakeDocker()

    def no_create(argv, **kw):
        if argv[2] == "create" and len(fake.created) == 2:
            raise OSError("cannot fork")
        return fake.run(argv, **kw)

    check = gate.check_network_headroom(no_create, tag="t")
    assert check.status == "STOP" and "2/8" in check.detail and "cannot fork" in check.detail
    assert check.remedy == "the operator runs deltactl reap, then deltactl reap --yes"
    assert fake.created == []

    fake = FakeDocker()

    def no_remove(argv, **kw):
        if argv[2] == "rm":
            raise OSError("cannot fork")
        return fake.run(argv, **kw)

    check = gate.check_network_headroom(no_remove, needed=2, tag="t")
    assert check.status == "STOP" and "cannot fork" in check.detail
    assert check.remedy == "docker network rm t-0 t-1"


def test_19_stale_stubs(tmp_path):
    root, build, fake = ready(tmp_path)
    tmp_root = tmp_path / "tmp"
    tmp_root.mkdir()
    (tmp_root / "gate-stub-b").write_text("")
    (tmp_root / "gate-stub-a").mkdir()
    rc, text = preflight(root, fake, tmp_root=tmp_root)
    line = [l for l in lines(text) if l.startswith("[FAIL] stubs")][0]
    assert line.index("gate-stub-a") < line.index("gate-stub-b")
    assert "remedy: deltactl gate cleanup --build b1" in text


def test_20_aggregation_and_read_only(tmp_path):
    root, build, fake = ready(tmp_path)
    fake.containers.append(
        ContainerMount("mine-delta-1", "running", str(build.resolve() / "data" / "m" / "modules"))
    )
    tmp_root = tmp_path / "tmp"
    tmp_root.mkdir()
    (tmp_root / "gate-stub-x").write_text("")
    rc, text = preflight(root, fake, tmp_root=tmp_root)
    assert rc == 1
    assert "[FAIL] own subjects" in text and "[FAIL] stubs" in text
    assert lines(text)[-1] == "=== preflight: 2 FAIL, 0 STOP (7 passed)"
    assert (tmp_root / "gate-stub-x").exists()
    assert fake.commands() <= {
        ("docker", "ps"), ("docker", "inspect"), ("docker", "network"), ("poetry", "env")
    }
    assert all(a[1] != "rm" for a in fake.calls if a[0] == "docker")


def test_21_preflight_dispatch(tmp_path, monkeypatch):
    from delta_console.commands import core

    root, build = make_build(tmp_path)
    seen = []
    monkeypatch.setattr(core, "cmd_gate_preflight", lambda r, b: seen.append((r, b)) or 0)
    assert cli.main(["--framework-root", str(root), "gate", "preflight", "--build", "b1"]) == 0
    assert seen == [(root.resolve(), "b1")]


def test_34_docker_listing_error_is_one_stop(tmp_path):
    root, build, fake = ready(tmp_path)
    fake.ps_rc = 1
    with pytest.raises(RuntimeError, match="docker ps -aq"):
        gate.docker_container_mounts(fake.run)
    rc, text = preflight(root, fake)
    assert text.count("[STOP] docker") == 1 and rc == 1
    assert "] runtime" not in text and "] networks" not in text
    assert "[PASS] stubs" in text


def test_35_subprocess_arguments_and_tab_split(tmp_path):
    root, build, fake = ready(tmp_path)
    preflight(root, fake)
    for argv, kw in zip(fake.calls, fake.kwargs):
        assert kw["stdin"] is subprocess.DEVNULL, argv
        assert kw["capture_output"] is True and kw["text"] is True and "timeout" in kw
    inspect = next(a for a in fake.calls if a[:2] == ["docker", "inspect"])
    fmt = inspect[inspect.index("--format") + 1]
    assert fmt.count("\t") == 3 and not fmt.startswith(("'", '"'))
    assert fmt == (
        "{{.Name}}\t{{.State.Status}}\t"
        '{{range .Mounts}}{{if eq .Destination "/app/modules"}}{{.Source}}{{end}}{{end}}\t'
        '{{index .Config.Labels "com.docker.compose.project"}}'
    )

    def run(argv, **kw):
        if "-aq" in argv:
            return fake.done(argv, 0, "x\n")
        return fake.done(argv, 0, "/c\trunning\t\tproj\n\n")

    assert gate.docker_container_mounts(run) == [ContainerMount("c", "running", "", "proj")]


def test_40_satellite_preflight(tmp_path):
    sat = tmp_path / "sat"
    sat.mkdir()
    root, build = make_build(tmp_path, satellite=sat, stems=("DeltaConsoleCore",))
    env_file(build)
    fake = FakeDocker()
    only = lambda have: (lambda t: "/x" if t in have else None)
    rc, text = preflight(root, fake, which=only({"claude", "git"}))
    assert "[FAIL] host venv" in text and "remedy: python3 -m venv .venv && .venv/bin/pip install -e '.[dev]' (from the build root)" in text
    assert "[PASS] tools claude, git" in text
    assert len([l for l in lines(text) if l.startswith("[")]) == 5
    (build / ".venv/bin").mkdir(parents=True)
    for name in ("python", "pytest"):
        (build / ".venv/bin" / name).write_text("")
    assert "[FAIL] host venv" in preflight(root, fake, which=only({"claude", "git"}))[1]
    for name in ("python", "pytest"):
        (build / ".venv/bin" / name).chmod(0o755)
    rc, text = preflight(root, fake, which=only({"claude", "git"}))
    assert rc == 0 and fake.calls == []
    rc, text = preflight(root, fake, which=only({"claude"}))
    assert "[STOP] tools not on PATH: git" in text
    (build / "docker-compose.yml").write_text("services: {}\n")
    rc, text = preflight(root, fake, which=only({"claude", "git"}))
    assert "[STOP] tools not on PATH: poetry, docker" in text
    assert len([l for l in lines(text) if l.startswith("[")]) == 5 and fake.calls == []


# --- cleanup --------------------------------------------------------------------------------


def cleanup_build(tmp_path, *, subject=True, compose_name="proj"):
    """A factory build that is a committed git repository with one gate subject in data/."""
    root, build = make_build(tmp_path)
    (build / ".gitignore").write_text("data/\n.venv/\n.env\n")
    (build / "fixtures").mkdir()
    (build / "fixtures" / "threads.db").write_text("DBBYTES")
    (build / "fixtures" / "seed.txt").write_text("SEED")
    init_repo(build, commit=False)
    git(build, "add", "-A")
    git(build, "commit", "-m", "base")
    if subject:
        (build / "data" / "subj").mkdir(exist_ok=True)
        (build / "data" / "subj" / "docker-compose.yml").write_text(
            f'name: {compose_name}  # a note\nservices: {{}}\n'
        )
    return root, build


def own(build, name="subj-delta-1", project="proj"):
    return ContainerMount(name, "running", str(build.resolve() / "data" / "subj" / "modules"), project)


def test_22_subject_projects(tmp_path):
    root, build = cleanup_build(tmp_path)
    (build / "data" / "q").mkdir()
    (build / "data" / "q" / "docker-compose.yml").write_text('name: "quoted"\n')
    (build / "data" / "nocompose").mkdir()
    arch = build / "data" / ".gate-archive" / "run1" / "old"
    arch.mkdir(parents=True)
    (arch / "docker-compose.yml").write_text("name: 'archived'\nservices: {}\n")
    (build / "data" / ".gate-archive" / "run1" / "empty").mkdir()
    assert gate.subject_projects(build) == ["archived", "proj", "quoted"]


def test_23_plan_order_and_isolation(tmp_path):
    root, build = cleanup_build(tmp_path)
    fake = FakeDocker(
        [own(build), ContainerMount("b1-delta-1", "running", str(build.resolve() / "modules"), "b1"),
         ContainerMount("other-delta-1", "running", "/r/data/b2/data/s/modules", "otherproj")],
        networks={"proj": ["proj_default"], "otherproj": ["other_default"]},
        images={"proj-delta"},
        net_users={"proj_default": ["subj-delta-1"]},
        image_users={"proj-delta": ["subj-delta-1"]},
    )
    plan = gate.plan_cleanup(build, fake.containers, fake.run, tmp_path / "tmp")
    assert [(a.kind, a.target) for a in plan] == [
        ("container", "subj-delta-1"), ("network", "proj_default"), ("image", "proj-delta"),
    ]
    assert plan[0].argv == ("docker", "rm", "-f", "subj-delta-1")
    assert plan[1].argv == ("docker", "network", "rm", "proj_default")
    assert plan[2].argv == ("docker", "image", "rm", "proj-delta")


def test_24_shared_resources_and_label_projects(tmp_path):
    root, build = cleanup_build(tmp_path, subject=False)
    fake = FakeDocker(
        [own(build, project="labeled")],
        networks={"labeled": ["shared", "mine"]},
        images={"labeled-delta"},
        net_users={"shared": ["subj-delta-1", "foreign"], "mine": []},
        image_users={"labeled-delta": ["subj-delta-1", "foreign"]},
    )
    plan = gate.plan_cleanup(build, fake.containers, fake.run, tmp_path / "tmp")
    assert [(a.kind, a.target) for a in plan] == [("container", "subj-delta-1"), ("network", "mine")]


def test_25_stubs_and_staged_inputs(tmp_path):
    root, build = cleanup_build(tmp_path, subject=False)
    tmp_root = tmp_path / "tmp"
    tmp_root.mkdir()
    (tmp_root / "gate-stub-b").write_text("x")
    (tmp_root / "gate-stub-a").write_text("x")
    (tmp_root / "other").write_text("x")
    data = build / "data"
    (data / "copy.txt").write_text("SEED")
    (data / "edited.txt").write_text("SEED!")
    (data / "empty.txt").write_text("")
    (data / "threads.db").write_text("DBBYTES")
    (build / "data" / "keep").mkdir()
    plan = gate.plan_cleanup(build, [], FakeDocker().run, tmp_root)
    assert [(a.kind, a.target) for a in plan] == [
        ("stub", str(tmp_root / "gate-stub-a")),
        ("stub", str(tmp_root / "gate-stub-b")),
        ("staged input", str(data / "copy.txt")),
    ]
    git(build, "add", "-f", "data/copy.txt")
    git(build, "commit", "-m", "track it")
    assert gate.staged_inputs(build, FakeDocker().run) == []


def test_26_dry_run_removes_nothing(tmp_path):
    root, build = cleanup_build(tmp_path)
    tmp_root = tmp_path / "tmp"
    tmp_root.mkdir()
    (tmp_root / "gate-stub-a").write_text("x")
    (build / "data" / "copy.txt").write_text("SEED")
    fake = FakeDocker([own(build)], networks={"proj": ["n"]}, images={"proj-delta"})
    out = io.StringIO()
    assert gate.cmd_gate_cleanup(root, "b1", dry_run=True, out=out, run=fake.run,
                                 tmp_root=tmp_root) == 0
    text = out.getvalue()
    assert "[would remove] container subj-delta-1" in text
    assert "[would remove] network n" in text and "[would remove] image proj-delta" in text
    assert fake.removed == [] and (tmp_root / "gate-stub-a").exists()
    assert (build / "data" / "copy.txt").exists()
    assert not (build / ".ai/reports/gate_runs/CLEANUP.md").exists()
    assert not [a for a in fake.calls if a[:2] == ["docker", "rm"]]


def test_27_to_31_cleanup_run_and_record(tmp_path):
    root, build = cleanup_build(tmp_path)
    runtime = ContainerMount("b1-delta-1", "running", str(build.resolve() / "modules"), "b1")
    fake = FakeDocker([own(build), runtime], networks={"proj": ["n"]}, images={"proj-delta"})
    tmp_root = tmp_path / "tmp"
    tmp_root.mkdir()
    (tmp_root / "gate-stub-a").write_text("x")
    (build / "data" / "threads.db").write_text("DBBYTES")
    out = io.StringIO()
    rc = gate.cmd_gate_cleanup(root, "b1", out=out, run=fake.run, tmp_root=tmp_root,
                               clock=lambda: NOW)
    text = out.getvalue()
    assert rc == 0, text
    assert fake.removed == ["subj-delta-1", "n", "proj-delta"]
    assert "git status: clean" in text and "=== cleanup: 4 removed, 0 failed\n" in text
    assert (build / "data" / "subj").is_dir() and (build / "data" / "threads.db").exists()
    assert not (tmp_root / "gate-stub-a").exists()
    assert [c.name for c in fake.containers] == ["b1-delta-1"]
    assert status(build) == ""
    record = (build / ".ai/reports/gate_runs/CLEANUP.md").read_text()
    assert record.startswith("# Gate cleanups\n")
    assert "## 2026-03-04 05:06:07 UTC — exit 0" in record
    assert "- 4 removed, 0 failed\n" in record
    assert "- removed container `subj-delta-1`" in record
    assert f"- removed stub `{tmp_root / 'gate-stub-a'}`" in record
    assert "- subject containers remaining: none" in record and "- git status: clean" in record
    assert git(build, "log", "-1", "--format=%s").stdout.strip() == "gate: cleanup record (exit 0)"
    assert git(build, "show", "--name-only", "--format=", "HEAD").stdout.split() == [
        ".ai/reports/gate_runs/CLEANUP.md"
    ]
    gate.cmd_gate_cleanup(root, "b1", out=io.StringIO(), run=fake.run, tmp_root=tmp_root,
                          clock=lambda: NOW + timedelta(days=1))
    assert record.count("## ") == 1
    second = (build / ".ai/reports/gate_runs/CLEANUP.md").read_text()
    assert second.count("## 2026-") == 2 and second.count("# Gate cleanups") == 1
    # a git spy sees the four calls with their keyword arguments by value
    git_calls = []
    spy_fake = FakeDocker([])

    def spy(argv, **kw):
        if argv[0] == "git":
            git_calls.append((argv, kw))
        return spy_fake.run(argv, **kw)

    (build / "data" / "copy.txt").write_text("SEED")
    gate.cmd_gate_cleanup(root, "b1", out=io.StringIO(), run=spy, tmp_root=tmp_root)
    seen = {tuple(a[3:5]) if a[3] != "commit" else ("commit",) for a, _ in git_calls}
    assert ("ls-files", "-z") in seen and ("status", "--short") in seen
    assert ("add", "--") in seen and ("commit",) in seen
    for _, kw in git_calls:
        assert kw["stdin"] is subprocess.DEVNULL and kw["timeout"] == 30
        assert kw["capture_output"] is True and kw["text"] is True


def test_27_empty_plan(tmp_path):
    root, build = cleanup_build(tmp_path, subject=False)
    out = io.StringIO()
    rc = gate.cmd_gate_cleanup(root, "b1", out=out, run=FakeDocker().run, tmp_root=tmp_path / "t")
    assert rc == 0 and "nothing to remove" in out.getvalue()
    assert "0 removed, 0 failed\n" in out.getvalue()


def test_28_failure_modes(tmp_path):
    root, build = cleanup_build(tmp_path)
    fake = FakeDocker([own(build)], rm_fail={"subj-delta-1"})
    (build / "dirty.txt").write_text("untracked")
    out = io.StringIO()
    rc = gate.cmd_gate_cleanup(root, "b1", out=out, run=fake.run, tmp_root=tmp_path / "t",
                               clock=lambda: NOW)
    text = out.getvalue()
    assert rc == 1
    assert "[FAILED] container subj-delta-1: no such container" in text
    assert "[FAILED] subject containers remain: subj-delta-1" in text
    assert "git status: not clean" in text and text.rstrip().endswith("— not clean")
    record = (build / ".ai/reports/gate_runs/CLEANUP.md").read_text()
    assert "— exit 1" in record and "FAILED container `subj-delta-1`: no such container" in record
    assert "- subject containers remaining: subj-delta-1" in record
    assert "- git status: not clean" in record
    assert (build / "dirty.txt").exists() and "dirty.txt" in status(build)
    assert git(build, "show", "--name-only", "--format=", "HEAD").stdout.split() == [
        ".ai/reports/gate_runs/CLEANUP.md"
    ]


def test_28_dirty_tree_alone_and_image_failure_alone(tmp_path):
    root, build = cleanup_build(tmp_path, subject=False)
    (build / "dirty.txt").write_text("x")
    out = io.StringIO()
    assert gate.cmd_gate_cleanup(root, "b1", out=out, run=FakeDocker().run,
                                 tmp_root=tmp_path / "t") == 1
    assert "[FAILED]" not in out.getvalue() and "— not clean" in out.getvalue()
    (build / "dirty.txt").unlink()
    git(build, "reset", "--hard", "-q")
    fake = FakeDocker([own(build)], images={"proj-delta"}, rm_fail={"proj-delta"})
    (build / "data" / "subj").mkdir(exist_ok=True)
    (build / "data" / "subj" / "docker-compose.yml").write_text("name: proj\n")
    out = io.StringIO()
    rc = gate.cmd_gate_cleanup(root, "b1", out=out, run=fake.run, tmp_root=tmp_path / "t")
    assert rc == 1 and "[FAILED] image proj-delta" in out.getvalue()
    assert "git status: clean" in out.getvalue()


def test_28_apply_cleanup_failures_only(tmp_path):
    stub_file = tmp_path / "gate-stub-f"
    stub_file.write_text("x")
    stub_dir = tmp_path / "gate-stub-d"
    (stub_dir / "sub").mkdir(parents=True)
    (stub_dir / "sub" / "f").write_text("x")
    missing = tmp_path / "gate-stub-missing"
    CA = gate.CleanupAction
    actions = [
        CA("container", "bad", argv=("docker", "rm", "-f", "bad")),
        CA("container", "good", argv=("docker", "rm", "-f", "good")),
        CA("stub", str(stub_file), path=stub_file),
        CA("stub", str(stub_dir), path=stub_dir),
        CA("stub", str(missing), path=missing),
    ]
    fake = FakeDocker([], rm_fail={"bad"})
    failures = gate.apply_cleanup(actions, fake.run)
    assert [a.target for a, _ in failures] == ["bad", str(missing)]
    assert failures[0][1] == "no such container"
    assert not stub_file.exists() and not stub_dir.exists()
    for kw in fake.kwargs:
        assert kw["timeout"] == 60 and kw["stdin"] is subprocess.DEVNULL


def cleanup_with(fake, root, tmp_path, **kw):
    return gate.cmd_gate_cleanup(root, "b1", out=io.StringIO(), run=fake.run,
                                 tmp_root=tmp_path / "tmp", **kw)


def test_33_timeouts_and_commit_failures(tmp_path):
    root, build = cleanup_build(tmp_path)
    fake = FakeDocker([own(build)], images={"proj-delta"})
    real = fake.run

    def run(argv, **kw):
        if argv == ["docker", "rm", "-f", "subj-delta-1"]:
            raise subprocess.TimeoutExpired(argv, 60)
        return real(argv, **kw)

    fake.run_ = run
    out = io.StringIO()
    rc = gate.cmd_gate_cleanup(root, "b1", out=out, run=run, tmp_root=tmp_path / "tmp")
    assert rc == 1
    assert "[FAILED] container subj-delta-1: timed out after 60 s" in out.getvalue()
    assert fake.removed == ["proj-delta"]
    record = (build / ".ai/reports/gate_runs/CLEANUP.md").read_text()
    assert "FAILED container `subj-delta-1`: timed out after 60 s" in record
    assert "exit 1" in git(build, "log", "-1", "--format=%s").stdout


@pytest.mark.parametrize("step", ["add", "commit"])
@pytest.mark.parametrize("how", ["rc", "timeout", "oserror"])
def test_33_record_commit_failure(tmp_path, step, how):
    root, build = cleanup_build(tmp_path, subject=False)
    fake = FakeDocker()

    def run(argv, **kw):
        if argv[0] == "git" and argv[3] == step:
            if how == "rc":
                return subprocess.CompletedProcess(argv, 1, "", "index locked")
            if how == "timeout":
                raise subprocess.TimeoutExpired(argv, 30)
            raise OSError("no git")
        return fake.run(argv, **kw)

    out = io.StringIO()
    rc = gate.cmd_gate_cleanup(root, "b1", out=out, run=run, tmp_root=tmp_path / "tmp")
    text = out.getvalue()
    assert rc == 1
    line = [l for l in lines(text) if l.startswith("[FAILED] cleanup record")][0]
    assert "CLEANUP.md not committed:" in line
    expect = {"rc": "index locked", "timeout": f"git {step} timed out after 30 s",
              "oserror": f"git {step} failed: no git"}[how]
    assert expect in line


@pytest.mark.parametrize("how", ["rc", "timeout", "oserror"])
def test_32_git_status_failures(tmp_path, how):
    root, build = cleanup_build(tmp_path, subject=False)
    fake = FakeDocker()

    def run(argv, **kw):
        if argv[0] == "git" and argv[3] == "status":
            if how == "rc":
                return subprocess.CompletedProcess(argv, 128, "", "fatal: bad")
            if how == "timeout":
                raise subprocess.TimeoutExpired(argv, 30)
            raise OSError("cannot start")
        return fake.run(argv, **kw)

    out = io.StringIO()
    assert gate.cmd_gate_cleanup(root, "b1", out=out, run=run, tmp_root=tmp_path / "tmp") == 1
    assert "git status: not clean\n" in out.getvalue()
    record = (build / ".ai/reports/gate_runs/CLEANUP.md").read_text()
    reason = {"rc": "git status failed: fatal: bad", "timeout": "git status timed out after 30 s",
              "oserror": "git status failed: cannot start"}[how]
    assert f"- git status: not clean ({reason})" in record
    assert "exit 1" in git(build, "log", "-1", "--format=%s").stdout


def test_32_add_exit_nonzero_prints_failed_record(tmp_path):
    root, build = cleanup_build(tmp_path, subject=False)
    fake = FakeDocker()

    def run(argv, **kw):
        if argv[0] == "git" and argv[3] == "add":
            return subprocess.CompletedProcess(argv, 1, "", "nope")
        return fake.run(argv, **kw)

    out = io.StringIO()
    assert gate.cmd_gate_cleanup(root, "b1", out=out, run=run, tmp_root=tmp_path / "tmp") == 1
    assert "[FAILED] cleanup record" in out.getvalue()


def test_29_cleanup_dispatch(tmp_path, monkeypatch):
    from delta_console.commands import core

    root, build = make_build(tmp_path)
    seen = []
    monkeypatch.setattr(core, "cmd_gate_cleanup", lambda r, b, **kw: seen.append((r, b, kw)) or 0)
    argv = ["--framework-root", str(root), "gate", "cleanup", "--build", "b1"]
    assert cli.main([*argv, "--dry-run"]) == 0
    assert cli.main(argv) == 0
    assert seen == [(root.resolve(), "b1", {"dry_run": True}), (root.resolve(), "b1", {"dry_run": False})]


def test_36_listing_failures_remove_nothing_and_write_no_record(tmp_path):
    def setup():
        root, build = cleanup_build(tmp_path / f"c{len(list(tmp_path.glob('c*')))}")
        tmp_root = build.parent.parent.parent / "tmp"
        tmp_root.mkdir()
        (tmp_root / "gate-stub-a").write_text("x")
        return root, build, tmp_root

    # the first listing
    root, build, tmp_root = setup()
    fake = FakeDocker([own(build)], ps_rc=1)
    with pytest.raises(RuntimeError):
        gate.cmd_gate_cleanup(root, "b1", out=io.StringIO(), run=fake.run, tmp_root=tmp_root)
    assert fake.removed == [] and (tmp_root / "gate-stub-a").exists()
    assert not (build / ".ai/reports/gate_runs/CLEANUP.md").exists()
    # the re-list after the removals
    root, build, tmp_root = setup()
    fake = FakeDocker([own(build)])
    real = fake.run
    state = {"n": 0}

    def run(argv, **kw):
        if argv[:2] == ["docker", "ps"] and "-aq" in argv:
            state["n"] += 1
            if state["n"] == 2:
                return subprocess.CompletedProcess(argv, 1, "", "gone")
        return real(argv, **kw)

    with pytest.raises(RuntimeError):
        gate.cmd_gate_cleanup(root, "b1", out=io.StringIO(), run=run, tmp_root=tmp_root)
    assert not (build / ".ai/reports/gate_runs/CLEANUP.md").exists()
    # each plan listing alone
    failing = (
        lambda a: a[1:3] == ["network", "ls"],
        lambda a: a[1:3] == ["ps", "-a"] and "network=n" in a,
        lambda a: a[1:3] == ["ps", "-a"] and "ancestor=proj-delta" in a,
    )
    for predicate in failing:
        root, build, tmp_root = setup()
        fake = FakeDocker([own(build)], networks={"proj": ["n"]}, images={"proj-delta"},
                          fail=predicate)
        with pytest.raises(RuntimeError):
            gate.cmd_gate_cleanup(root, "b1", out=io.StringIO(), run=fake.run, tmp_root=tmp_root)
        assert fake.removed == [] and (tmp_root / "gate-stub-a").exists()
        assert not (build / ".ai/reports/gate_runs/CLEANUP.md").exists()


def test_36_listing_argv_and_timeouts(tmp_path):
    root, build = cleanup_build(tmp_path)
    fake = FakeDocker([own(build)], networks={"proj": ["n"]}, images={"proj-delta"})
    gate.cmd_gate_cleanup(root, "b1", out=io.StringIO(), run=fake.run, tmp_root=tmp_path / "t")
    for argv, kw in zip(fake.calls, fake.kwargs):
        if argv[0] != "docker":
            continue
        if argv[1:3] in (["rm", "-f"], ["network", "rm"], ["image", "rm"]):
            assert kw["timeout"] == 60
        elif argv[1] == "inspect":
            assert kw["timeout"] == 60
        else:
            assert kw["timeout"] == 30
        if argv[1:3] == ["ps", "-a"]:
            assert argv[-2:] == ["--format", "{{.Names}}"]


def test_37_staged_inputs_ls_files_failure(tmp_path):
    root, build = cleanup_build(tmp_path)
    (build / "data" / "copy.txt").write_text("SEED")
    tmp_root = tmp_path / "tmp"
    tmp_root.mkdir()
    (tmp_root / "gate-stub-a").write_text("x")
    fake = FakeDocker([own(build)])
    real = fake.run

    def run(argv, **kw):
        if argv[0] == "git" and "ls-files" in argv:
            return subprocess.CompletedProcess(argv, 128, "", "fatal: index file corrupt")
        return real(argv, **kw)

    with pytest.raises(RuntimeError, match="ls-files"):
        gate.staged_inputs(build, run)
    with pytest.raises(RuntimeError):
        gate.cmd_gate_cleanup(root, "b1", out=io.StringIO(), run=run, tmp_root=tmp_root)
    assert fake.removed == [] and (tmp_root / "gate-stub-a").exists()
    assert (build / "data" / "copy.txt").exists()
    assert (build / "data" / "subj").is_dir()
    assert not (build / ".ai/reports/gate_runs/CLEANUP.md").exists()


def host_direct_build(tmp_path):
    sat = tmp_path / "sat"
    sat.mkdir()
    root, build = make_build(tmp_path, satellite=sat, stems=("DeltaConsoleCore",))
    (build / ".gitignore").write_text("data/\n")
    (build / "fixtures").mkdir()
    (build / "fixtures" / "seed.txt").write_text("SEED")
    init_repo(build, commit=False)
    git(build, "add", "-A")
    git(build, "commit", "-m", "base")
    return root, build


def only_git(argv, **kw):
    if argv[0] != "git":
        raise AssertionError(f"docker or other command run: {argv}")
    return subprocess.run(argv, **{k: v for k, v in kw.items() if k in (
        "capture_output", "text", "timeout", "stdin")})


def test_46a_host_direct_cleanup(tmp_path):
    root, build = host_direct_build(tmp_path)
    tmp_root = tmp_path / "tmp"
    tmp_root.mkdir()
    (tmp_root / "gate-stub-a").write_text("x")
    (build / "data" / "copy.txt").write_text("SEED")
    out = io.StringIO()
    assert gate.cmd_gate_cleanup(root, "b1", dry_run=True, out=out, run=only_git,
                                 tmp_root=tmp_root) == 0
    assert lines(out.getvalue())[1] == (
        "no docker-compose.yml: a host-direct build, no docker command run"
    )
    assert (tmp_root / "gate-stub-a").exists()
    out = io.StringIO()
    assert gate.cmd_gate_cleanup(root, "b1", out=out, run=only_git, tmp_root=tmp_root) == 0
    assert not (tmp_root / "gate-stub-a").exists() and not (build / "data/copy.txt").exists()
    record = (build / ".ai/reports/gate_runs/CLEANUP.md").read_text()
    assert "- subject containers remaining: not listed (a host-direct build)" in record


@pytest.mark.parametrize("where", ["data/subj", "data/.gate-archive/run1/subj"])
def test_46b_compose_file_makes_cleanup_list_containers(tmp_path, where):
    root, build = host_direct_build(tmp_path)
    (build / where).mkdir(parents=True)
    (build / where / "docker-compose.yml").write_text("name: p\n")
    assert gate.uses_docker(build)
    tmp_root = tmp_path / "tmp"
    tmp_root.mkdir()
    (tmp_root / "gate-stub-a").write_text("x")
    fake = FakeDocker(ps_rc=1)
    with pytest.raises(RuntimeError):
        gate.cmd_gate_cleanup(root, "b1", out=io.StringIO(), run=fake.run, tmp_root=tmp_root)
    assert (tmp_root / "gate-stub-a").exists()


def test_46c_host_direct_run_archives_without_docker(tmp_path):
    root, build = host_direct_build(tmp_path)
    script(build, "verify_delta_console_core.py")
    (build / "data" / "gate-x").mkdir()

    def boom():
        raise RuntimeError("docker is down")

    assert gate.cmd_gate_run(root, "b1", out=io.StringIO(), running=boom, clock=clock_fixed) == 0
    assert (build / "data/.gate-archive" / f"{STAMP}_verify_delta_console_core" / "gate-x").is_dir()
    (build / "data" / "subj").mkdir()
    (build / "data" / "subj" / "docker-compose.yml").write_text("name: s\n")
    with pytest.raises(RuntimeError, match="docker is down"):
        gate.cmd_gate_run(root, "b1", out=io.StringIO(), running=boom,
                          clock=lambda: NOW + timedelta(seconds=5))
    assert (build / "data" / "subj").is_dir()


def test_uses_docker_and_satellite_helpers(tmp_path):
    root, build = make_build(tmp_path)
    assert gate.uses_docker(build) is True
    assert gate.host_direct_satellite(build) is False
    sat = tmp_path / "sat"
    sat.mkdir()
    root2, sbuild = make_build(tmp_path / "two", satellite=sat)
    assert gate.host_direct_satellite(sbuild) is True and gate.uses_docker(sbuild) is False
    (sbuild / "docker-compose.yml").write_text("services: {}\n")
    assert gate.host_direct_satellite(sbuild) is False and gate.uses_docker(sbuild) is True
    assert gate.snake_case("DeltaConsoleCore") == "delta_console_core"
    assert gate.GATE_NETWORK_HEADROOM == 8
