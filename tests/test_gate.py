"""§4.6 1-45: gate discovery, runs, locking, preflight and cleanup. No real docker, poetry or claude."""

import hashlib
import inspect
import io
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from delta_console import cli, gate
from delta_console.commands import core
from delta_console.framework import is_claude_session_var
from delta_console.gate import (
    ContainerMount,
    GateScript,
    apply_cleanup,
    archive_subjects,
    cmd_gate_cleanup,
    cmd_gate_preflight,
    cmd_gate_status,
    CleanupAction,
    discover_gate_scripts,
    docker_container_mounts,
    run_gate_script,
    select_gate_scripts,
    snake_case,
    staged_inputs,
    subject_projects,
)
from delta_console.gate import cmd_gate_run as _cmd_gate_run
from delta_console.layout import LayoutResult
from tests.gitrepo import git, init_repo, status

FIXED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
STAMP = "20260102T030405Z"


def _nothing_checked(build_dir, framework_root):
    return LayoutResult(source="S", directives=[], owned=0, violations=[])


def cmd_gate_run(*args, layout=_nothing_checked, **kwargs):
    """The run under test, its layout check stubbed: the layout's own cases pass `layout` by value."""
    return _cmd_gate_run(*args, layout=layout, **kwargs)


@pytest.fixture(autouse=True)
def _no_boundary(monkeypatch):
    """A stray docker call fails at once; each test passes its own fake."""

    def unreachable(*args, **kwargs):
        raise AssertionError(f"a boundary was reached: {args}")

    monkeypatch.setattr(gate, "docker_container_names", unreachable)
    monkeypatch.delenv("HOST_PROJECT_ROOT", raising=False)
    for name in list(os.environ):
        if name in ("DELTA_SHELL_GUARD", "VIRTUAL_ENV") or is_claude_session_var(name):
            monkeypatch.delenv(name, raising=False)


@pytest.fixture
def fw(tmp_path):
    root = tmp_path / "fw"
    (root / "data" / "b1" / "scripts").mkdir(parents=True)
    return root.resolve()


def build(fw, name="b1"):
    return fw / "data" / name


def script_file(fw, name, body="pass\n", project="b1"):
    path = build(fw, project) / "scripts" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    return path


def no_docker():
    return []


def go(fw, directives=None, **kwargs):
    out = io.StringIO()
    kwargs.setdefault("running", no_docker)
    kwargs.setdefault("clock", lambda: FIXED)
    code = cmd_gate_run(fw, "b1", directives, out=out, python=sys.executable, **kwargs)
    return code, out.getvalue()


def index(fw):
    return (build(fw) / ".ai/reports/gate_runs/RUNS.md").read_text()


def rows(fw):
    return [line for line in index(fw).splitlines()[2:] if line.strip()]


# ---- 1, 2, 38 discovery and selection --------------------------------------------------------


def test_1_discovery_orders_and_ignores(fw):
    for name in ("verify_sd10_x.py", "verify_sd03b_x.py", "verify_sd01_a.py", "verify_sd03a_x.py", "verify_sd02_b.py"):
        script_file(fw, name)
    for name in ("verify.py", "verify_template.py", "verify_sd04_x.txt", "notes.md"):
        script_file(fw, name)
    found = discover_gate_scripts(build(fw))
    assert [s.sd_id for s in found] == ["SD01", "SD02", "SD03a", "SD03b", "SD10"]
    assert found[0].report_name == "GATE_SD01_OPERATOR_PASS.md"


def test_2_every_spelling_selects_one_script(fw):
    for name in ("verify_sd03a_x.py", "verify_sd03b_x.py", "verify_sd01_a.py"):
        script_file(fw, name)
    scripts = discover_gate_scripts(build(fw))
    for spelling in ("sd03a", "SD-03a", "SD_03A", "03a", "3a"):
        assert [s.sd_id for s in select_gate_scripts(scripts, [spelling])] == ["SD03a"]
    assert [s.sd_id for s in select_gate_scripts(scripts, ["3b", "1", "3b"])] == ["SD03b", "SD01"]
    assert select_gate_scripts(scripts, None) == scripts and select_gate_scripts(scripts, []) == scripts
    with pytest.raises(ValueError, match="SD01, SD03a, SD03b"):
        select_gate_scripts(scripts, ["sd09"])


def sat(tmp_path, stems=("DeltaConsoleCore",)):
    root = tmp_path / "fw"
    b = root / "data" / "sat"
    (b / ".ai" / "milestones").mkdir(parents=True)
    (b / ".ai" / "source_root").write_text(str(tmp_path / "sat-src"))
    for stem in stems:
        (b / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md").write_text("x")
    return root.resolve(), b.resolve() if b.exists() else b


def test_38_satellite_discovery_selection_and_messages(tmp_path):
    root, b = sat(tmp_path, ("DeltaConsoleCore", "DeltaConsoleCycle"))
    (b / "scripts").mkdir()
    (b / "scripts" / "verify_delta_console_core.py").write_text("")
    (b / "scripts" / "verify_deltaconsolecycle.py").write_text("")
    (b / "scripts" / "verify_sd01_x.py").write_text("")
    found = discover_gate_scripts(b)
    assert [s.sd_id for s in found] == ["DeltaConsoleCore"]
    assert snake_case("DeltaConsoleCycle") == "delta_console_cycle"
    for arg in ("DeltaConsoleCore", "deltaconsolecore", "delta_console_core"):
        assert select_gate_scripts(found, [arg]) == found
    with pytest.raises(ValueError, match="DeltaConsoleCore"):
        select_gate_scripts(found, ["Nope"])

    (b / "scripts" / "verify_delta_console_core.py").unlink()
    out = io.StringIO()
    assert cmd_gate_status(root, "sat", out=out) == 0
    assert "no gate scripts (scripts/verify_<snake_case stem>.py) in sat" in out.getvalue()
    with pytest.raises(FileNotFoundError, match=r"scripts/verify_<snake_case stem>\.py"):
        cmd_gate_run(root, "sat", out=io.StringIO())


def test_38_factory_no_scripts_names_sd_pattern(fw):
    out = io.StringIO()
    assert cmd_gate_status(fw, "b1", out=out) == 0
    assert "no gate scripts (scripts/verify_sd*.py) in b1" in out.getvalue()
    with pytest.raises(FileNotFoundError, match=r"verify_sd\*\.py"):
        cmd_gate_run(fw, "b1", out=io.StringIO())


# ---- 3 archiving -----------------------------------------------------------------------------


def test_3_archiving_moves_dirs_and_refuses(fw):
    b = build(fw)
    (b / "data" / "subj-a").mkdir(parents=True)
    (b / "data" / "subj-a" / "f").write_text("a")
    (b / "data" / "subj-b").mkdir()
    (b / "data" / "threads.db").write_text("db")
    (b / "data" / ".gate-archive" / "old").mkdir(parents=True)
    dest = archive_subjects(b, "L1", running=no_docker)
    assert dest == b / "data/.gate-archive/L1"
    assert (dest / "subj-a" / "f").read_text() == "a" and (dest / "subj-b").is_dir()
    assert (b / "data" / "threads.db").is_file() and (b / "data/.gate-archive/old").is_dir()
    assert [p.name for p in (b / "data").iterdir() if p.is_dir()] == [".gate-archive"]
    assert not (dest / ".gate-archive").exists()


def test_3_running_subject_refuses_before_moving(fw):
    b = build(fw)
    (b / "data" / "subj2").mkdir(parents=True)
    (b / "data" / "subj3").mkdir()
    with pytest.raises(RuntimeError) as err:
        archive_subjects(b, "L", running=lambda: ["subj2-delta-1"])
    assert str(err.value) == (  # 45e
        "subject container subj2-delta-1 is running: nothing archived "
        "(stop it, or run deltactl gate cleanup)"
    )
    assert (b / "data" / "subj2").is_dir() and (b / "data" / "subj3").is_dir()
    assert not (b / "data" / ".gate-archive").exists()


def test_3_existing_archive_refuses_and_stays(fw):
    b = build(fw)
    (b / "data" / "subj").mkdir(parents=True)
    existing = b / "data/.gate-archive/L"
    existing.mkdir(parents=True)
    (existing / "keep").write_text("k")
    with pytest.raises(RuntimeError, match="gate-archive/L"):
        archive_subjects(b, "L", running=no_docker)
    assert (b / "data" / "subj").is_dir() and (existing / "keep").read_text() == "k"
    assert [p.name for p in existing.iterdir()] == ["keep"]


def test_3_no_subject_dirs_returns_none(fw):
    (build(fw) / "data").mkdir()
    (build(fw) / "data" / "threads.db").write_text("x")
    assert archive_subjects(build(fw), "L", running=no_docker) is None


# ---- 4 real child ----------------------------------------------------------------------------


CHILD = """
import os, sys
print("cwd", os.getcwd())
print("hpr", os.environ.get("HOST_PROJECT_ROOT"))
print("dfr", os.environ.get("DELTA_FRAMEWORK_ROOT"))
print("venv", os.environ.get("VIRTUAL_ENV"))
print("unbuf", os.environ.get("PYTHONUNBUFFERED"))
print("pyenv", os.environ.get("PYENV_VERSION"), os.environ.get("PYENV_DIR"))
print("cfg", os.environ.get("CLAUDE_CONFIG_DIR"))
print("argv", sys.argv[0])
print("stdin", repr(sys.stdin.read()))
sys.exit(7)
"""


def test_4_real_child_environment_and_tee(fw, tmp_path, monkeypatch):
    path = script_file(fw, "verify_sd01_a.py", CHILD)
    monkeypatch.setenv("HOST_PROJECT_ROOT", "/decoy-hpr")
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "/decoy-dfr")
    monkeypatch.setenv("VIRTUAL_ENV", "/decoy-venv")
    monkeypatch.setenv("PYENV_VERSION", "3.1")
    monkeypatch.setenv("PYENV_DIR", "/decoy-pyenv")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/cfg")
    script = GateScript(path=path, num=1, suffix="")
    out, log = io.StringIO(), tmp_path / "logs" / "x.log"
    code = run_gate_script(script, build(fw), log, out=out, framework_root=fw)
    assert code == 7
    text = out.getvalue()
    assert text == log.read_text()
    assert f"cwd {build(fw)}\n" in text or f"cwd {os.path.realpath(build(fw))}\n" in text
    assert f"hpr {build(fw)}\n" in text and f"dfr {build(fw)}\n" in text
    assert "venv None" in text and "unbuf 1" in text and "pyenv None None" in text
    assert "cfg /cfg" in text and "argv scripts/verify_sd01_a.py" in text
    assert "stdin ''" in text
    assert "/decoy" not in text


def test_4_non_utf8_line_decodes_with_replacement(fw, tmp_path):
    path = script_file(fw, "verify_sd01_a.py", "import sys\nsys.stdout.buffer.write(b'bad \\xff byte\\n')\nsys.exit(3)\n")
    out, log = io.StringIO(), tmp_path / "x.log"
    assert run_gate_script(GateScript(path, 1, ""), build(fw), log, out=out) == 3
    assert "bad \ufffd byte\n" in out.getvalue()
    assert out.getvalue() == log.read_text()


def test_4_popen_spy_and_default_interpreter(fw, tmp_path, monkeypatch):
    path = script_file(fw, "verify_sd01_x.py")
    seen = {}

    class Spy:
        stdout = io.BytesIO(b"hello\n")

        def __init__(self, argv, **kwargs):
            seen["argv"], seen["kwargs"] = argv, kwargs

        def wait(self, timeout=None):
            return 0

        def poll(self):
            return 0

    monkeypatch.setattr(gate.subprocess, "Popen", Spy)
    out = io.StringIO()
    assert run_gate_script(GateScript(path, 1, ""), build(fw), tmp_path / "l.log", out=out) == 0
    assert seen["argv"] == [sys.executable, "scripts/verify_sd01_x.py"]  # 43
    assert os.path.isabs(seen["argv"][0])
    kw = seen["kwargs"]
    assert kw["stdin"] is subprocess.DEVNULL and kw["stdout"] is subprocess.PIPE
    assert kw["stderr"] is subprocess.STDOUT and kw["cwd"] == build(fw)


def test_4_through_cmd_gate_run_factory_keeps_build_root(fw, monkeypatch):
    script_file(fw, "verify_sd01_a.py", "import os\nprint('dfr', os.environ['DELTA_FRAMEWORK_ROOT'])\n")
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "/decoy-dfr")
    code, text = go(fw)
    assert code == 0 and f"dfr {build(fw)}\n" in text


def test_4_python_flag_parsing(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "discover_commands", lambda registry, package=None: core.register(registry))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "venv" / "bin").mkdir(parents=True)
    (tmp_path / "venv" / "bin" / "python").symlink_to(sys.executable)
    base = ["--framework-root", str(tmp_path), "gate", "run", "--build", "b1", "--python"]
    assert cli.parse_arguments(base + ["venv/bin/python"]).python == os.path.abspath("venv/bin/python")
    assert cli.parse_arguments(base + ["venv/bin/python"]).python != os.path.realpath("venv/bin/python")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert cli.parse_arguments(base + ["~/venv/bin/python"]).python == str(tmp_path / "home/venv/bin/python")
    assert cli.parse_arguments(base + ["python3.12"]).python == "python3.12"
    args = cli.parse_arguments(["--framework-root", str(tmp_path), "gate", "run", "--build", "b1", "--no-archive"])
    assert args.archive is False and args.python is None and args.directive is None


# ---- 5, 6, 7 runs and index -----------------------------------------------------------------


def test_5_second_script_sees_archived_subject_and_rows(fw):
    script_file(
        fw, "verify_sd01_a.py",
        "import os\nos.makedirs('data/dummy-target', exist_ok=True)\n",
    )
    s2 = script_file(
        fw, "verify_sd02_b.py",
        "import os, sys\nprint('exists', os.path.exists('data/dummy-target'))\nsys.exit(1)\n",
    )
    clock_times = iter([FIXED.replace(second=s) for s in (1, 2, 3, 4)])
    code, text = go(fw, clock=lambda: next(clock_times))
    assert code == 1 and "exists False" in text
    lines = rows(fw)
    assert len(lines) == 2
    assert "| 1 | exit 0 |" in lines[0] and "| 1 | exit 1 |" in lines[1]
    assert lines[1].endswith(f"`{hashlib.sha256(s2.read_bytes()).hexdigest()}` |")
    assert (build(fw) / "data/.gate-archive/20260102T030402Z_verify_sd02_b/dummy-target").is_dir()

    p1 = build(fw) / "scripts/verify_sd01_a.py"
    p1.write_text(p1.read_text() + "# edited\n")
    clock_times = iter([FIXED.replace(second=20)])
    go(fw, ["sd01"], clock=lambda: next(clock_times))
    last = rows(fw)[-1]
    assert "| 2 | exit 0 |" in last
    assert last.endswith(f"`{hashlib.sha256(p1.read_bytes()).hexdigest()}` |")


def test_5_same_second_keeps_two_logs_and_archives(fw):
    script_file(fw, "verify_sd01_a.py")
    (build(fw) / "data" / "subj").mkdir(parents=True)
    go(fw)
    (build(fw) / "data" / "subj").mkdir()
    go(fw)
    runs = build(fw) / ".ai/reports/gate_runs"
    assert sorted(p.name for p in runs.glob("*.log")) == [
        f"verify_sd01_a_{STAMP}-2.log", f"verify_sd01_a_{STAMP}.log"
    ]
    arch = build(fw) / "data/.gate-archive"
    assert sorted(p.name for p in arch.iterdir()) == [f"{STAMP}-2_verify_sd01_a", f"{STAMP}_verify_sd01_a"]
    first, second = rows(fw)
    assert f"verify_sd01_a_{STAMP}.log" in first and f"verify_sd01_a_{STAMP}-2.log" in second


def test_5_archive_without_log_is_not_reused(fw):
    script_file(fw, "verify_sd01_a.py")
    (build(fw) / "data/.gate-archive" / f"{STAMP}_verify_sd01_a").mkdir(parents=True)
    (build(fw) / "data" / "subj").mkdir()
    assert go(fw)[0] == 0
    assert (build(fw) / "data/.gate-archive" / f"{STAMP}-2_verify_sd01_a" / "subj").is_dir()


def fake_interrupting_popen(monkeypatch):
    class Boom:
        def __iter__(self):
            raise KeyboardInterrupt

        def close(self):
            pass

    class Proc:
        stdout = Boom()
        killed = False

        def __init__(self, argv, **kwargs):
            pass

        def wait(self, timeout=None):
            return -2

        def poll(self):
            return -2

    monkeypatch.setattr(gate.subprocess, "Popen", Proc)


def test_6_interrupt_returns_130_and_stops(fw, monkeypatch):
    script_file(fw, "verify_sd01_a.py")
    script_file(fw, "verify_sd02_b.py")
    fake_interrupting_popen(monkeypatch)
    code, text = go(fw)
    assert code == 130
    assert len(rows(fw)) == 1 and "| interrupted |" in rows(fw)[0]
    assert "  verify_sd02_b.py: not run\n" in text  # 42: the script's file name
    assert "\n[deltactl gate] interrupted: verify_sd01_a.py did not finish\n" in text  # 45f
    log = next((build(fw) / ".ai/reports/gate_runs").glob("*.log")).read_text()
    assert "\n[deltactl gate] interrupted: verify_sd01_a.py did not finish\n" in log


def test_6_interrupt_after_run_gate_script_raises(fw, monkeypatch):
    script_file(fw, "verify_sd01_a.py")
    script_file(fw, "verify_sd02_b.py")

    def raising(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(gate, "run_gate_script", raising)
    code, _ = go(fw)
    assert code == 130 and len(rows(fw)) == 1


def test_7_green_no_archive_and_empty_data(fw):
    script_file(fw, "verify_sd01_a.py")
    (build(fw) / "data" / "subj").mkdir(parents=True)
    code, _ = go(fw, archive=False)
    assert code == 0 and (build(fw) / "data" / "subj").is_dir()
    assert rows(fw)[0].split("|")[7].strip() == "—"
    shutil_rm = build(fw) / "data" / "subj"
    shutil_rm.rmdir()
    code, _ = go(fw)
    assert code == 0 and rows(fw)[1].split("|")[7].strip() == "—"
    assert not (build(fw) / "data/.gate-archive").exists()


def test_42_failing_script_does_not_stop_the_run(fw):
    script_file(fw, "verify_sd01_a.py", "import sys\nsys.exit(1)\n")
    script_file(fw, "verify_sd02_b.py", "print('second ran')\n")
    code, text = go(fw)
    assert code == 1 and "second ran" in text and len(rows(fw)) == 2


def test_45a_heading(fw):
    script_file(fw, "verify_sd01_a.py")
    assert "=== deltactl gate run: b1\n" in go(fw)[1]


# ---- 8, 9, 10 status and index ---------------------------------------------------------------


def test_8_status_lines(fw):
    script_file(fw, "verify_sd01_a.py")
    script_file(fw, "verify_sd02_b.py")
    go(fw, ["sd01"])
    out = io.StringIO()
    assert cmd_gate_status(fw, "b1", out=out) == 0
    lines = out.getvalue().splitlines()
    assert lines[0] == "=== deltactl gate status: b1"  # 45b
    sd1 = next(line for line in lines if line.startswith("SD01"))
    assert "1 runs" in sd1 and "attempt 1 exit 0" in sd1 and "report: MISSING" in sd1
    sd2 = next(line for line in lines if line.startswith("SD02"))
    assert "never run" in sd2 and "0 runs" in sd2
    report = build(fw) / ".ai/reports/GATE_SD02_OPERATOR_PASS.md"
    report.write_text("x")
    out = io.StringIO()
    cmd_gate_status(fw, "b1", out=out)
    assert "report: yes" in next(line for line in out.getvalue().splitlines() if line.startswith("SD02"))


def test_39_satellite_status_report(tmp_path):
    root, b = sat(tmp_path)
    (b / "scripts").mkdir()
    (b / "scripts" / "verify_delta_console_core.py").write_text("")
    out = io.StringIO()
    cmd_gate_status(root, "sat", out=out)
    assert "DeltaConsoleCore" in out.getvalue() and "report: MISSING" in out.getvalue()
    report = tmp_path / "sat-src/.ai/reports/GATE_DeltaConsoleCore_sat.md"
    report.parent.mkdir(parents=True)
    report.write_text("r")
    out = io.StringIO()
    cmd_gate_status(root, "sat", out=out)
    assert "report: yes" in out.getvalue()


def test_39_satellite_script_gets_resolved_framework_root(tmp_path, monkeypatch):
    root, b = sat(tmp_path)
    (b / "scripts").mkdir()
    (b / "scripts" / "verify_delta_console_core.py").write_text(
        "import os\nprint('dfr', os.environ['DELTA_FRAMEWORK_ROOT'])\n"
    )
    monkeypatch.chdir(tmp_path)
    out = io.StringIO()
    code = cmd_gate_run(
        Path("fw"), "sat", out=out, python=sys.executable, running=no_docker, clock=lambda: FIXED
    )
    assert code == 0 and f"dfr {root}\n" in out.getvalue()


def test_9_status_on_missing_build_exits_2(fw, capsys):
    assert cli.main(["--framework-root", str(fw), "gate", "status", "--build", "nope"]) == 2
    assert "nope" in capsys.readouterr().err


def test_10_old_index_gains_column_and_counts_rows(fw):
    script_file(fw, "verify_sd01_a.py")
    runs = build(fw) / ".ai/reports/gate_runs"
    runs.mkdir(parents=True)
    old_rows = (
        "| 2026-01-01T00:00:00Z | `verify_sd01_a.py` | 1 | exit 0 | 1.0s | `l1.log` | — |\n"
        "| 2026-01-01T00:01:00Z | `verify_sd01_a.py` | 2 | exit 1 | 1.0s | `l2.log` | — |\n"
    )
    (runs / "RUNS.md").write_text(
        "| started (UTC) | script | attempt | outcome | duration | log | archive |\n"
        "|---|---|---|---|---|---|---|\n" + old_rows
    )
    go(fw)
    text = index(fw)
    assert text.splitlines()[0].endswith("| archive | script sha256 |")
    assert text.splitlines()[1] == "|---|---|---|---|---|---|---|---|"
    assert old_rows in text
    assert "| 3 | exit 0 |" in text.splitlines()[-1]


# ---- 41 run lock -----------------------------------------------------------------------------


def lock_path(fw):
    return build(fw) / ".ai/reports/gate_runs/RUNNING"


def test_41a_live_lock_refuses(fw):
    script_file(fw, "verify_sd01_a.py", "open('ran', 'w').write('x')\n")
    (build(fw) / "data" / "subj").mkdir(parents=True)
    lock_path(fw).parent.mkdir(parents=True)
    lock_path(fw).write_text("4242\n")
    with pytest.raises(RuntimeError, match="4242"):
        go(fw, alive=lambda pid: True)
    assert lock_path(fw).read_text() == "4242\n"
    assert not (build(fw) / "ran").exists() and (build(fw) / "data" / "subj").is_dir()
    assert not (build(fw) / ".ai/reports/gate_runs/RUNS.md").exists()


def test_41b_live_lock_through_main_exits_2(fw, capsys):
    script_file(fw, "verify_sd01_a.py")
    lock_path(fw).parent.mkdir(parents=True)
    lock_path(fw).write_text(f"{os.getpid()}\n")
    assert cli.main(["--framework-root", str(fw), "gate", "run", "--build", "b1"]) == 2
    assert str(os.getpid()) in capsys.readouterr().err


@pytest.mark.parametrize("content", ["999999\n", "no digits\n", ""])
def test_41c_stale_lock_taken_over(fw, content):
    script_file(fw, "verify_sd01_a.py")
    lock_path(fw).parent.mkdir(parents=True)
    lock_path(fw).write_text(content)
    asked = []

    def alive(pid):
        asked.append(pid)
        return False

    code, text = go(fw, alive=alive)
    assert code == 0 and "[deltactl gate] stale lock" in text and "taken over" in text
    assert asked == ([999999] if content.startswith("9") else [])
    assert len(rows(fw)) == 1 and not lock_path(fw).exists()


def test_41d_lock_holds_pid_while_script_runs(fw):
    script_file(
        fw, "verify_sd01_a.py",
        "print('lock', open('.ai/reports/gate_runs/RUNNING').read().strip())\n",
    )
    code, text = go(fw)
    assert f"lock {os.getpid()}\n" in text and not lock_path(fw).exists()


def test_41e_raising_run_removes_lock_and_directory(fw):
    script_file(fw, "verify_sd01_a.py", "open('ran', 'w').write('x')\n")
    (build(fw) / "data" / "subj-a").mkdir(parents=True)
    with pytest.raises(RuntimeError, match="subj-a-delta-1"):
        go(fw, running=lambda: ["subj-a-delta-1"])
    assert not (build(fw) / ".ai/reports/gate_runs").exists()
    assert not (build(fw) / "ran").exists()


# ---- 30, 44 stripped line --------------------------------------------------------------------


def test_30_44_stripped_line_first(fw, monkeypatch):
    script_file(fw, "verify_sd01_a.py", "import os\nprint('cfg', os.environ.get('CLAUDE_CONFIG_DIR'))\n")
    code, text = go(fw)
    assert text.splitlines()[3] == "[deltactl gate] calling-session variables stripped: none"
    monkeypatch.setenv("CLAUDECODE", "1-secret")
    monkeypatch.setenv("CLAUDE_PID", "7")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/cfg")
    code, text = go(fw)
    line = "[deltactl gate] calling-session variables stripped: CLAUDECODE, CLAUDE_PID"
    assert text.splitlines()[3] == line and "1-secret" not in text and "cfg /cfg" in text
    second = build(fw) / f".ai/reports/gate_runs/verify_sd01_a_{STAMP}-2.log"
    assert second.read_text().splitlines()[0] == line


# ---- preflight -------------------------------------------------------------------------------


class Daemon:
    """A fake docker/poetry answering by argv."""

    def __init__(self, containers="", venv=None, create_fail_after=None, create_timeout_at=None,
                 rm_rc=0, rm_timeout=False, ps_rc=0):
        self.containers = containers
        self.venv = venv
        self.calls = []
        self.networks = set()
        self.create_fail_after = create_fail_after
        self.create_timeout_at = create_timeout_at
        self.rm_rc, self.rm_timeout, self.ps_rc = rm_rc, rm_timeout, ps_rc

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        cp = lambda out="", rc=0, err="": subprocess.CompletedProcess(argv, rc, out, err)  # noqa: E731
        if argv[:3] == ["docker", "ps", "-aq"]:
            return cp("id1\nid2\n" if self.containers else "", self.ps_rc, "daemon down" if self.ps_rc else "")
        if argv[:2] == ["docker", "inspect"]:
            return cp(self.containers)
        if argv[:3] == ["docker", "network", "create"]:
            name = argv[-1]
            created = len(self.networks)
            if self.create_timeout_at is not None and created == self.create_timeout_at:
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            if self.create_fail_after is not None and created >= self.create_fail_after:
                return cp("", 1, "all predefined address pools have been fully subnetted")
            self.networks.add(name)
            return cp(name)
        if argv[:3] == ["docker", "network", "rm"]:
            if self.rm_timeout:
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            if self.rm_rc:
                return cp("", self.rm_rc, "network in use")
            self.networks.discard(argv[-1])
            return cp(argv[-1])
        if argv[:4] == ["poetry", "env", "info", "-p"]:
            if self.venv is None:
                raise FileNotFoundError("poetry")
            return cp(f"{self.venv}\n")
        raise AssertionError(f"unexpected command {argv}")


def tools(missing=()):
    return lambda name: None if name in missing else f"/bin/{name}"


def ready(fw, tmp_path, *, env_lines=None):
    b = build(fw)
    (b / ".env").write_text(env_lines or f"GOOGLE_API_KEY=decoy-secret\nHOST_PROJECT_ROOT={b}\n")
    (b / "modules").mkdir(exist_ok=True)
    venv = tmp_path / "poetry-venv"
    venv.mkdir(exist_ok=True)
    tmp = tmp_path / "tmp"
    tmp.mkdir(exist_ok=True)
    return venv, tmp


def runtime_line(fw, project="b1"):
    return f"/{project}-delta-1\trunning\t{build(fw, project) / 'modules'}\t{project}\n"


def pre(fw, daemon, tmp, **kwargs):
    out = io.StringIO()
    kwargs.setdefault("environ", {})
    kwargs.setdefault("which", tools())
    code = cmd_gate_preflight(fw, "b1", out=out, run=daemon, tmp_root=tmp, **kwargs)
    return code, out.getvalue()


def test_11_ready_build_nine_pass_and_no_probe_network(fw, tmp_path):
    venv, tmp = ready(fw, tmp_path)
    daemon = Daemon(runtime_line(fw), venv)
    code, text = pre(fw, daemon, tmp)
    assert code == 0, text
    lines = text.splitlines()
    assert lines[0] == "=== deltactl gate preflight: b1"  # 45c
    assert [line.split()[1] for line in lines if line.startswith("[PASS]")] == [
        ".env", "shell", "tools", "host", "runtime", "own", "foreign", "networks", "stubs"
    ]
    assert sum(line.startswith("[PASS]") for line in lines) == 9
    assert daemon.networks == set()
    assert "decoy-secret" not in text


@pytest.mark.parametrize(
    "content",
    [
        None,
        "GOOGLE_API_KEY=k\n",
        "GOOGLE_API_KEY=\nHOST_PROJECT_ROOT={b}\n",
        "GOOGLE_API_KEY=k\nHOST_PROJECT_ROOT=/another-tree-root\n",
    ],
)
def test_12_env_stops(fw, tmp_path, content):
    venv, tmp = ready(fw, tmp_path)
    env = build(fw) / ".env"
    if content is None:
        env.unlink()
    else:
        env.write_text(content.replace("{b}", str(build(fw))))
    code, text = pre(fw, Daemon(runtime_line(fw), venv), tmp)
    assert code == 1 and "[STOP] .env" in text
    assert "/another-tree-root" not in text


@pytest.mark.parametrize("key_q,root_q", [('"', "'"), ("'", '"')])
def test_12_quoted_values_pass(fw, tmp_path, key_q, root_q):
    venv, tmp = ready(
        fw, tmp_path,
        env_lines=f"# c\n\nGOOGLE_API_KEY={key_q}decoy-secret{key_q}\nHOST_PROJECT_ROOT={root_q}{build(fw)}{root_q}\n",
    )
    code, text = pre(fw, Daemon(runtime_line(fw), venv), tmp)
    assert code == 0 and "decoy-secret" not in text


def test_13_shell(fw, tmp_path):
    venv, tmp = ready(fw, tmp_path)
    for environ, expected in (
        ({}, "PASS"),
        ({"HOST_PROJECT_ROOT": str(build(fw))}, "PASS"),
        ({"HOST_PROJECT_ROOT": "/elsewhere"}, "FAIL"),
        ({"HOST_PROJECT_ROOT": ""}, "FAIL"),
    ):
        _, text = pre(fw, Daemon(runtime_line(fw), venv), tmp, environ=environ)
        assert f"[{expected}] shell" in text
        assert "/elsewhere" not in text


def test_14_missing_tool_and_no_docker(fw, tmp_path):
    venv, tmp = ready(fw, tmp_path)
    (tmp / "gate-stub-z").write_text("")
    daemon = Daemon(runtime_line(fw), venv)
    code, text = pre(fw, daemon, tmp, which=tools({"claude"}))
    assert code == 1 and "[STOP] tools not on PATH: claude" in text
    daemon = Daemon("", venv)
    code, text = pre(fw, daemon, tmp, which=tools({"docker"}))
    assert "[STOP] tools" in text and "docker" in text
    assert sum(line.startswith("[STOP] docker") for line in text.splitlines()) == 1
    for name in ("runtime", "own subjects", "foreign subjects", "networks"):
        assert f"] {name}" not in text
    assert "[FAIL] stubs" in text and "gate-stub-z" in text
    assert not any(call[0][0] == "docker" for call in daemon.calls)


def test_15_host_venv(fw, tmp_path):
    venv, tmp = ready(fw, tmp_path)
    daemon = Daemon(runtime_line(fw), venv)
    pre(fw, daemon, tmp, which=tools())
    argv, kwargs = next(c for c in daemon.calls if c[0][0] == "poetry")
    assert argv == ["poetry", "env", "info", "-p"] and kwargs["cwd"] == build(fw)
    assert "VIRTUAL_ENV" not in kwargs["env"] and kwargs["stdin"] is subprocess.DEVNULL
    for bad in (tmp_path / "nowhere", None):
        _, text = pre(fw, Daemon(runtime_line(fw), bad), tmp)
        assert "[FAIL] host venv" in text and "poetry install" in text and "error:" not in text
    daemon = Daemon(runtime_line(fw), venv)
    orig = daemon.__call__

    def nonzero(argv, **kwargs):
        if argv[0] == "poetry":
            return subprocess.CompletedProcess(argv, 1, "", "boom")
        return orig(argv, **kwargs)

    _, text = pre(fw, nonzero, tmp)
    assert "[FAIL] host venv" in text and "poetry install (from the build root)" in text


def test_16_runtime_cases(fw, tmp_path):
    venv, tmp = ready(fw, tmp_path)
    cases = {
        "absent": "",
        "exited": f"/b1-delta-1\texited\t{build(fw) / 'modules'}\tb1\n",
        "other tree": "/b1-delta-1\trunning\t/other/modules\tb1\n",
    }
    for name, containers in cases.items():
        _, text = pre(fw, Daemon(containers, venv), tmp)
        assert "[FAIL] runtime" in text and "docker compose up -d --build" in text, name


def test_17_subject_classification(fw, tmp_path):
    venv, tmp = ready(fw, tmp_path)
    b = build(fw)
    containers = (
        runtime_line(fw)
        + f"/subj-a-delta-1\trunning\t{b}/data/subj-a/modules\tsubj-a\n"
        + f"/other-1\texited\t{fw}/data/b2/data/s/modules\ts\n"
        + f"/prefix-1\trunning\t{fw}/data/b1x/data/s/modules\ts\n"
        + f"/olddata\trunning\t{b}/data-old/x/modules\tx\n"
        + "/framework\trunning\t/fw-elsewhere/modules\tfw\n"
        + "/mountless\trunning\t\tproj\n"
    )
    code, text = pre(fw, Daemon(containers, venv), tmp)
    assert code == 1
    own = next(line for line in text.splitlines() if line.startswith("[FAIL] own subjects"))
    assert "subj-a-delta-1" in own and "other-1" not in own and "olddata" not in own
    assert "  remedy: deltactl gate cleanup --build b1" in text
    foreign = next(line for line in text.splitlines() if line.startswith("[STOP] foreign subjects"))
    assert "other-1" in foreign and "prefix-1" in foreign
    assert "subj-a" not in foreign and "olddata" not in foreign and "framework" not in foreign
    assert (  # 45g
        "  remedy: the operator cleans them up from their own build "
        "(deltactl gate cleanup --build <that build>)"
    ) in text


def test_18_network_probe(tmp_path):
    daemon = Daemon()
    assert gate.check_network_headroom(daemon).status == "PASS" and daemon.networks == set()
    names = [c[0][-1] for c in daemon.calls if c[0][2] == "create"]
    assert names == [f"delta-preflight-{os.getpid()}-{i}" for i in range(8)]

    daemon = Daemon(create_fail_after=3)
    check = gate.check_network_headroom(daemon, tag="t")
    assert check.status == "STOP" and "3" in check.detail and "fully subnetted" in check.detail
    assert check.remedy == "the operator runs deltactl reap, then deltactl reap --yes"  # 45h
    assert daemon.networks == set()

    daemon = Daemon(create_timeout_at=2)
    check = gate.check_network_headroom(daemon, tag="t")
    assert check.status == "STOP" and "t-2" in check.detail and check.remedy == "docker network rm t-2"
    assert daemon.networks == set()

    for daemon in (Daemon(rm_rc=1), Daemon(rm_timeout=True)):
        check = gate.check_network_headroom(daemon, needed=2, tag="t")
        assert check.status == "STOP" and "t-0" in check.detail and "t-1" in check.detail
        assert check.remedy == "docker network rm t-0 t-1"


def test_19_stale_stubs_sorted(fw, tmp_path):
    venv, tmp = ready(fw, tmp_path)
    (tmp / "gate-stub-b").write_text("")
    (tmp / "gate-stub-a").mkdir()
    _, text = pre(fw, Daemon(runtime_line(fw), venv), tmp)
    line = next(line for line in text.splitlines() if line.startswith("[FAIL] stubs"))
    assert line.index("gate-stub-a") < line.index("gate-stub-b")
    assert "  remedy: deltactl gate cleanup --build b1" in text


def test_20_own_subject_and_stub_returns_1(fw, tmp_path):
    venv, tmp = ready(fw, tmp_path)
    (tmp / "gate-stub-x").write_text("")
    containers = runtime_line(fw) + f"/subj-delta-1\trunning\t{build(fw)}/data/subj/modules\tsubj\n"
    daemon = Daemon(containers, venv)
    code, text = pre(fw, daemon, tmp)
    assert code == 1 and "2 FAIL, 0 STOP" in text and (tmp / "gate-stub-x").exists()
    assert text.count("  remedy:") == 2
    kinds = {" ".join(c[0][:3]) for c in daemon.calls}
    assert kinds <= {"docker ps -aq", "docker inspect --format", "docker network create",
                     "docker network rm", "poetry env info"}


def test_21_preflight_through_main(fw, tmp_path, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(core, "cmd_gate_preflight", lambda root, build_name: seen.append((root, build_name)) or 0)
    assert cli.main(["--framework-root", str(fw), "gate", "preflight", "--build", "b1"]) == 0
    assert seen == [(fw, "b1")]
    monkeypatch.undo()
    assert cli.main(["--framework-root", str(fw), "gate", "preflight", "--build", "nope"]) == 2
    assert "nope" in capsys.readouterr().err


def test_34_ps_failure_makes_one_docker_stop(fw, tmp_path):
    venv, tmp = ready(fw, tmp_path)
    with pytest.raises(RuntimeError):
        docker_container_mounts(Daemon(runtime_line(fw), ps_rc=1))
    code, text = pre(fw, Daemon(runtime_line(fw), venv, ps_rc=1), tmp)
    assert code == 1
    assert sum(line.startswith("[STOP] docker") for line in text.splitlines()) == 1
    assert "] runtime" not in text and "] networks" not in text


def test_35_subprocess_kwargs_and_inspect_parsing(fw, tmp_path):
    venv, tmp = ready(fw, tmp_path)
    daemon = Daemon(runtime_line(fw), venv)
    pre(fw, daemon, tmp)
    for argv, kwargs in daemon.calls:
        assert kwargs["stdin"] is subprocess.DEVNULL and kwargs["capture_output"] is True
        assert kwargs["text"] is True and kwargs["timeout"] > 0, argv
    inspect = next(c[0] for c in daemon.calls if c[0][1] == "inspect")
    fmt = inspect[inspect.index("--format") + 1]
    assert "\t" in fmt and not fmt.startswith(("'", '"')) and not fmt.endswith(("'", '"'))
    assert fmt.count("\t") == 3
    mounts = docker_container_mounts(Daemon("/c\trunning\t\tproj\n"))
    assert mounts == [ContainerMount("c", "running", "", "proj")]


def test_40_satellite_preflight(tmp_path):
    root, b = sat(tmp_path)
    (b / ".env").write_text(f"GOOGLE_API_KEY=k\nHOST_PROJECT_ROOT={b.resolve()}\n")
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        raise AssertionError("no docker or poetry for a satellite")

    def go_pre(which=tools()):
        out = io.StringIO()
        code = cmd_gate_preflight(root, "sat", out=out, environ={}, which=which, run=run, tmp_root=tmp)
        return code, out.getvalue()

    code, text = go_pre()
    assert code == 1 and "[FAIL] host venv" in text and "'.[dev]'" in text
    bin_dir = b / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("python", "pytest"):
        (bin_dir / name).write_text("")
        os.chmod(bin_dir / name, 0o644)
    assert "[FAIL] host venv" in go_pre()[1]
    for name in ("python", "pytest"):
        os.chmod(bin_dir / name, 0o755)
    code, text = go_pre()
    assert code == 0 and sum(line.startswith("[PASS]") for line in text.splitlines()) == 5
    _, text = go_pre(tools({"docker"}))
    assert "[STOP] tools not on PATH: docker" in text and calls == []


# ---- cleanup ---------------------------------------------------------------------------------


class Cleanup:
    """A fake docker daemon plus real git: containers, networks and images by name."""

    def __init__(self, fw, *, containers=None, networks=None, images=None, fail=(), timeout=(),
                 fail_lists=(), git_hooks=None):
        self.fw = fw
        self.containers = containers or {}  # name -> (mount, project)
        self.networks = networks or {}  # net -> (project, [container names])
        self.images = images or {}  # image -> [container names]
        self.calls = []
        self.fail, self.timeout, self.fail_lists = set(fail), set(timeout), set(fail_lists)
        self.git_hooks = git_hooks or {}
        self.ps_count = 0

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        cp = lambda out="", rc=0, err="": subprocess.CompletedProcess(argv, rc, out, err)  # noqa: E731
        if argv[0] == "git":
            step = argv[3]
            hook = self.git_hooks.get(step)
            if hook is not None:
                result = hook(argv, kwargs)
                if result is not None:
                    return result
            return subprocess.run(argv, **kwargs)
        key = " ".join(argv[1:3])
        if key in self.fail_lists or " ".join(argv[1:5]) in self.fail_lists:
            return cp("", 1, "daemon error")
        if argv[1:3] == ["ps", "-aq"]:
            self.ps_count += 1
            if "ps-aq" in self.fail_lists or (self.ps_count == 2 and "relist" in self.fail_lists):
                return cp("", 1, "daemon error")
            return cp("\n".join(f"id-{n}" for n in self.containers) + ("\n" if self.containers else ""))
        if argv[1] == "inspect":
            return cp("".join(f"/{n}\trunning\t{m}\t{p}\n" for n, (m, p) in self.containers.items()))
        if argv[1:3] == ["network", "ls"]:
            project = argv[4].split("=", 2)[2]
            return cp("".join(f"{n}\n" for n, (p, _) in self.networks.items() if p == project))
        if argv[1:3] == ["image", "ls"]:
            return cp("sha\n" if argv[-1] in self.images else "")
        if argv[1:3] == ["ps", "-a"]:
            flt = argv[4]
            assert argv[5:] == ["--format", "{{.Names}}"]
            if flt.startswith("network="):
                users = self.networks[flt.split("=", 1)[1]][1]
            else:
                users = self.images[flt.split("=", 1)[1]]
            return cp("".join(f"{u}\n" for u in users))
        if argv[1] == "rm" or argv[1:3] in (["network", "rm"], ["image", "rm"]):
            target = argv[-1]
            if target in self.timeout:
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            if target in self.fail:
                return cp("", 1, f"Error: no such container: {target}")
            self.containers.pop(target, None)
            self.networks.pop(target, None)
            self.images.pop(target, None)
            return cp(target)
        raise AssertionError(f"unexpected {argv}")


def cleanup_build(fw, tmp_path):
    """A git-tracked build with a compose subject project `subj` and its archived copy."""
    b = build(fw)
    init_repo(b)
    (b / "data" / "subj").mkdir(parents=True)
    (b / "data" / "subj" / "docker-compose.yml").write_text('name: "subj-proj"\nservices: {}\n')
    (b / ".gitignore").write_text("data/subj/\ndata/.gate-archive/\n")
    git(b, "add", "-A")
    git(b, "commit", "-m", "base")
    tmp = tmp_path / "tmp"
    tmp.mkdir(exist_ok=True)
    return b, tmp


def mounts(fw):
    b = build(fw)
    return {
        "b1-delta-1": (f"{b}/modules", "b1"),
        "subj-delta-1": (f"{b}/data/subj/modules", "subj-proj"),
        "other-delta-1": (f"{fw}/data/b2/data/s/modules", "other-proj"),
    }


def clean(fw, daemon, tmp, **kwargs):
    out = io.StringIO()
    kwargs.setdefault("clock", lambda: FIXED)
    code = cmd_gate_cleanup(fw, "b1", out=out, run=daemon, tmp_root=tmp, **kwargs)
    return code, out.getvalue()


def test_22_subject_projects(fw, tmp_path):
    b, _ = cleanup_build(fw, tmp_path)
    (b / "data" / "plain").mkdir()
    (b / "data" / "noted").mkdir()
    (b / "data" / "noted" / "docker-compose.yml").write_text("name: p  # a note\n")
    arch = b / "data/.gate-archive/run1/old"
    arch.mkdir(parents=True)
    (arch / "docker-compose.yml").write_text("name: 'arch-proj'\n")
    assert subject_projects(b) == ["arch-proj", "p", "subj-proj"]


def test_23_24_plan_contents(fw, tmp_path):
    b, tmp = cleanup_build(fw, tmp_path)
    daemon = Cleanup(
        fw,
        containers=mounts(fw),
        networks={
            "subj-net": ("subj-proj", ["subj-delta-1"]),
            "shared-net": ("subj-proj", ["subj-delta-1", "other-delta-1"]),
            "b1-net": ("b1", ["b1-delta-1"]),
        },
        images={"subj-proj-delta": ["subj-delta-1"], "b1-delta": ["b1-delta-1"], "other-proj-delta": ["other-delta-1"]},
    )
    plan = gate.plan_cleanup(b, gate.docker_container_mounts(daemon), daemon, tmp)
    assert [(a.kind, a.target) for a in plan] == [
        ("container", "subj-delta-1"), ("network", "subj-net"), ("image", "subj-proj-delta")
    ]
    assert plan[0].argv == ("docker", "rm", "-f", "subj-delta-1")
    assert plan[2].argv == ("docker", "image", "rm", "subj-proj-delta")

    # 24: shared image blocked; a project known only from an own container's label is planned
    (b / "data" / "subj" / "docker-compose.yml").unlink()
    daemon = Cleanup(
        fw,
        containers=mounts(fw),
        networks={"lab-net": ("subj-proj", ["subj-delta-1"])},
        images={"subj-proj-delta": ["subj-delta-1", "other-delta-1"]},
    )
    plan = gate.plan_cleanup(b, gate.docker_container_mounts(daemon), daemon, tmp)
    assert [(a.kind, a.target) for a in plan] == [("container", "subj-delta-1"), ("network", "lab-net")]
    for argv, kwargs in daemon.calls:
        if argv[0] == "docker" and argv[1] not in ("ps", "inspect") or argv[1:3] == ["ps", "-a"]:
            assert kwargs["timeout"] == 30


def test_25_stubs_and_staged_inputs(fw, tmp_path):
    b, tmp = cleanup_build(fw, tmp_path)
    (tmp / "gate-stub-b").write_text("")
    (tmp / "gate-stub-a").mkdir()
    (tmp / "unrelated").write_text("")
    (b / "tracked.txt").write_text("payload\n")
    (b / "data" / "tracked-too.txt").write_text("other payload\n")
    (b / "fixtures").mkdir()
    (b / "fixtures" / "threads.db").write_text("db")
    git(b, "add", "-A", "-f")
    git(b, "commit", "-m", "tracked")
    (b / "data" / "copy.txt").write_text("payload\n")
    (b / "data" / "edited.txt").write_text("payload edited\n")
    (b / "data" / "threads.db").write_text("db")  # byte-identical to fixtures/threads.db
    (b / "data" / "empty.txt").write_text("")
    daemon = Cleanup(fw)
    plan = gate.plan_cleanup(b, [], daemon, tmp)
    assert [(a.kind, a.path) for a in plan] == [
        ("stub", tmp / "gate-stub-a"), ("stub", tmp / "gate-stub-b"), ("staged input", b / "data" / "copy.txt")
    ]


def test_26_dry_run(fw, tmp_path):
    b, tmp = cleanup_build(fw, tmp_path)
    (tmp / "gate-stub-a").write_text("")
    (b / "README.copy").write_text("")
    (b / "data" / "copy.txt").write_text("base\n")
    daemon = Cleanup(fw, containers=mounts(fw))
    code, text = clean(fw, daemon, tmp, dry_run=True)
    assert code == 0
    assert text.splitlines()[0] == "=== deltactl gate cleanup: b1 (dry run)"  # 45d
    assert "[would remove] container subj-delta-1" in text and "gate-stub-a" in text
    assert not any("rm" in c[0][1:3] for c in daemon.calls)
    assert (tmp / "gate-stub-a").exists() and (b / "data" / "copy.txt").exists()
    assert not (b / ".ai/reports/gate_runs/CLEANUP.md").exists()  # 33


def test_27_run_removes_in_plan_order_and_commits(fw, tmp_path):
    b, tmp = cleanup_build(fw, tmp_path)
    (b / "data" / "threads.db").write_text("db")
    git(b, "add", "-f", "data/threads.db")
    git(b, "commit", "-m", "db")
    daemon = Cleanup(
        fw,
        containers=mounts(fw),
        networks={"subj-net": ("subj-proj", ["subj-delta-1"])},
        images={"subj-proj-delta": ["subj-delta-1"]},
    )
    code, text = clean(fw, daemon, tmp)
    assert code == 0, text
    removals = [c[0][1:] for c in daemon.calls if "rm" in c[0][1:3]]
    assert removals == [["rm", "-f", "subj-delta-1"], ["network", "rm", "subj-net"], ["image", "rm", "subj-proj-delta"]]
    assert "git status: clean" in text and "=== cleanup: 3 removed, 0 failed\n" in text
    assert (b / "data" / "subj").is_dir() and (b / "data" / "threads.db").is_file()
    assert "b1-delta-1" in daemon.containers and "other-delta-1" in daemon.containers
    for argv, kwargs in daemon.calls:
        if "rm" in argv[1:3]:
            assert kwargs["timeout"] == 60 and kwargs["stdin"] is subprocess.DEVNULL
    assert status(b) == ""


def test_27_empty_plan_prints_nothing_to_remove(fw, tmp_path):
    b, tmp = cleanup_build(fw, tmp_path)
    (b / "data" / "subj" / "docker-compose.yml").unlink()
    code, text = clean(fw, Cleanup(fw), tmp)
    assert code == 0 and "nothing to remove" in text


def test_28_failure_modes(fw, tmp_path):
    b, tmp = cleanup_build(fw, tmp_path)
    # failed container removal
    code, text = clean(fw, Cleanup(fw, containers=mounts(fw), fail={"subj-delta-1"}), tmp)
    assert code == 1
    assert "[FAILED] container subj-delta-1: Error: no such container" in text
    assert "[FAILED] subject containers remain: subj-delta-1" in text and "— not clean" in text
    # dirty tree alone
    (b / "dirty.txt").write_text("x")
    daemon = Cleanup(fw, containers=mounts(fw))
    code, text = clean(fw, daemon, tmp)
    assert code == 1 and "[FAILED]" not in text and "git status: not clean" in text
    assert (b / "dirty.txt").exists()
    # failed image removal alone, clean tree
    (b / "dirty.txt").unlink()
    daemon = Cleanup(fw, images={"subj-proj-delta": []}, fail={"subj-proj-delta"})
    code, text = clean(fw, daemon, tmp)
    assert code == 1 and "[FAILED] image subj-proj-delta" in text


def test_28_apply_cleanup_returns_failures_only(tmp_path):
    stub_file = tmp_path / "gate-stub-f"
    stub_file.write_text("")
    stub_dir = tmp_path / "gate-stub-d"
    (stub_dir / "sub").mkdir(parents=True)
    (stub_dir / "sub" / "x").write_text("x")
    missing = tmp_path / "gate-stub-missing"
    actions = [
        CleanupAction("container", "c1", argv=("docker", "rm", "-f", "c1")),
        CleanupAction("container", "c2", argv=("docker", "rm", "-f", "c2")),
        CleanupAction("stub", str(stub_file), path=stub_file),
        CleanupAction("stub", str(stub_dir), path=stub_dir),
        CleanupAction("stub", str(missing), path=missing),
    ]
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[-1] == "c1":
            return subprocess.CompletedProcess(argv, 1, "", "no such container")
        return subprocess.CompletedProcess(argv, 0, "", "")

    failures = apply_cleanup(actions, run)
    assert [(a.target, err == "no such container") for a, err in failures][0] == ("c1", True)
    assert len(failures) == 2 and failures[1][0].path == missing
    assert not stub_file.exists() and not stub_dir.exists()
    assert all(k["timeout"] == 60 and k["stdin"] is subprocess.DEVNULL for _, k in calls) and len(calls) == 2


def test_29_cleanup_through_main(fw, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(core, "cmd_gate_cleanup", lambda root, name, dry_run: seen.append((root, name, dry_run)) or 0)
    assert cli.main(["--framework-root", str(fw), "gate", "cleanup", "--dry-run", "--build", "b1"]) == 0
    assert seen == [(fw, "b1", True)]
    monkeypatch.undo()
    assert cli.main(["--framework-root", str(fw), "gate", "cleanup", "--dry-run", "--build", "nope"]) == 2
    assert "nope" in capsys.readouterr().err
    assert cli.main(["--framework-root", str(fw), "gate", "cleanup"]) == 2


def test_31_record_commits_alone_and_appends(fw, tmp_path):
    b, tmp = cleanup_build(fw, tmp_path)
    daemon = Cleanup(fw, containers=mounts(fw))
    code, _ = clean(fw, daemon, tmp)
    assert code == 0
    record = (b / ".ai/reports/gate_runs/CLEANUP.md").read_text()
    assert record.startswith("# Gate cleanups\n\n## 2026-01-02 03:04:05 UTC — exit 0\n")
    assert "- 1 removed, 0 failed" in record and "- removed container `subj-delta-1`" in record
    assert "- git status: clean" in record and status(b) == ""
    assert git(b, "log", "-1", "--format=%s").stdout.strip() == "gate: cleanup record (exit 0)"
    assert git(b, "show", "--name-only", "--format=", "HEAD").stdout.split() == [".ai/reports/gate_runs/CLEANUP.md"]
    steps = {c[0][3]: c[1] for c in daemon.calls if c[0][0] == "git"}
    assert set(steps) == {"ls-files", "status", "add", "commit"}
    for kwargs in steps.values():
        assert kwargs["stdin"] is subprocess.DEVNULL and kwargs["timeout"] == 30
        assert kwargs["capture_output"] is True and kwargs["text"] is True
    clean(fw, Cleanup(fw), tmp)
    assert (b / ".ai/reports/gate_runs/CLEANUP.md").read_text().count("UTC — exit") == 2


def test_32_failed_cleanup_record(fw, tmp_path):
    b, tmp = cleanup_build(fw, tmp_path)
    (b / "dirty.txt").write_text("x")
    code, _ = clean(fw, Cleanup(fw, containers=mounts(fw), fail={"subj-delta-1"}), tmp)
    assert code == 1
    record = (b / ".ai/reports/gate_runs/CLEANUP.md").read_text()
    assert "exit 1" in record and "- FAILED container `subj-delta-1`" in record
    assert "- subject containers remaining: subj-delta-1" in record and "git status: not clean" in record
    assert git(b, "show", "--name-only", "--format=", "HEAD").stdout.split() == [".ai/reports/gate_runs/CLEANUP.md"]
    assert "?? dirty.txt" in status(b)


def status_cases():
    cp = subprocess.CompletedProcess
    return [
        (lambda argv, kw: cp(argv, 1, "", "fatal: bad"), "not clean (git status failed: fatal: bad)"),
        (lambda argv, kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(argv, 30)),
         "not clean (git status timed out after 30 s)"),
        (lambda argv, kw: (_ for _ in ()).throw(OSError("no git")), "not clean (git status failed: no git)"),
    ]


@pytest.mark.parametrize("index", [0, 1, 2])
def test_32_status_failures(fw, tmp_path, index):
    b, tmp = cleanup_build(fw, tmp_path)
    hook, expected = status_cases()[index]
    daemon = Cleanup(fw, git_hooks={"status": hook})
    code, text = clean(fw, daemon, tmp)
    assert code == 1 and f"git status: {expected}" in text
    assert f"- git status: {expected}" in (b / ".ai/reports/gate_runs/CLEANUP.md").read_text()
    assert git(b, "log", "-1", "--format=%s").stdout.strip() == "gate: cleanup record (exit 1)"


def test_32_add_failure(fw, tmp_path):
    b, tmp = cleanup_build(fw, tmp_path)
    hook = lambda argv, kw: subprocess.CompletedProcess(argv, 1, "", "add refused")  # noqa: E731
    code, text = clean(fw, Cleanup(fw, git_hooks={"add": hook}), tmp)
    assert code == 1 and "[FAILED] cleanup record" in text and "add refused" in text


@pytest.mark.parametrize("step", ["add", "commit"])
@pytest.mark.parametrize("how", ["rc", "timeout", "oserror"])
def test_33_record_not_committed(fw, tmp_path, step, how):
    b, tmp = cleanup_build(fw, tmp_path)

    def hook(argv, kw):
        if how == "rc":
            return subprocess.CompletedProcess(argv, 1, "", "refused")
        if how == "timeout":
            raise subprocess.TimeoutExpired(argv, 30)
        raise OSError("cannot start")

    code, text = clean(fw, Cleanup(fw, git_hooks={step: hook}), tmp)
    assert code == 1
    line = next(line for line in text.splitlines() if line.startswith("[FAILED] cleanup record"))
    assert "CLEANUP.md not committed" in line
    if how == "timeout":
        assert step in line and "30 s" in line


def test_33_container_timeout_is_recorded_and_later_removals_run(fw, tmp_path):
    b, tmp = cleanup_build(fw, tmp_path)
    daemon = Cleanup(
        fw,
        containers=mounts(fw),
        networks={"subj-net": ("subj-proj", ["subj-delta-1"])},
        timeout={"subj-delta-1"},
    )
    code, text = clean(fw, daemon, tmp)
    assert code == 1
    assert "[FAILED] container subj-delta-1: timed out after 60 s" in text
    assert ["network", "rm", "subj-net"] in [c[0][1:] for c in daemon.calls]
    record = (b / ".ai/reports/gate_runs/CLEANUP.md").read_text()
    assert "FAILED container `subj-delta-1`: timed out after 60 s" in record and "exit 1" in record
    assert git(b, "log", "-1", "--format=%s").stdout.strip() == "gate: cleanup record (exit 1)"


def assert_no_removal_no_record(b, tmp, daemon):
    assert not any("rm" in c[0][1:3] for c in daemon.calls if c[0][0] == "docker")
    assert not (b / ".ai/reports/gate_runs/CLEANUP.md").exists()
    assert (b / "data" / "subj").is_dir() and (tmp / "gate-stub-x").exists()


@pytest.mark.parametrize("which", ["ps-aq", "relist"])
def test_36_listing_failures_raise(fw, tmp_path, which):
    b, tmp = cleanup_build(fw, tmp_path)
    (tmp / "gate-stub-x").write_text("")
    daemon = Cleanup(fw, containers=mounts(fw), fail_lists={which})
    if which == "relist":
        with pytest.raises(RuntimeError):
            clean(fw, daemon, tmp)
        assert not (b / ".ai/reports/gate_runs/CLEANUP.md").exists()
        return
    with pytest.raises(RuntimeError):
        clean(fw, daemon, tmp)
    assert_no_removal_no_record(b, tmp, daemon)


@pytest.mark.parametrize("failing", ["network ls", "ps -a", "image ls"])
def test_36_plan_listing_failures_raise(fw, tmp_path, failing):
    b, tmp = cleanup_build(fw, tmp_path)
    (tmp / "gate-stub-x").write_text("")
    daemon = Cleanup(
        fw,
        containers=mounts(fw),
        networks={"subj-net": ("subj-proj", ["subj-delta-1"])},
        images={"subj-proj-delta": ["subj-delta-1"]},
        fail_lists={failing},
    )
    # `ps -a` must not trip the `ps -aq` answer: only the plan's `--filter` listings fail
    orig = daemon.__call__

    def pick(argv, **kwargs):
        if argv[1:3] == ["ps", "-aq"]:
            saved, daemon.fail_lists = daemon.fail_lists, set()
            try:
                return orig(argv, **kwargs)
            finally:
                daemon.fail_lists = saved
        return orig(argv, **kwargs)

    with pytest.raises(RuntimeError):
        clean(fw, pick, tmp)
    assert_no_removal_no_record(b, tmp, daemon)
    for argv, kwargs in daemon.calls:
        if argv[1:3] == ["ps", "-a"]:
            assert argv[-2:] == ["--format", "{{.Names}}"] and kwargs["timeout"] == 30


def test_37_ls_files_failure(fw, tmp_path):
    b, tmp = cleanup_build(fw, tmp_path)
    (tmp / "gate-stub-x").write_text("")
    (b / "data" / "copy.txt").write_text("base\n")
    hook = lambda argv, kw: subprocess.CompletedProcess(argv, 128, "", "fatal: index file corrupt")  # noqa: E731
    with pytest.raises(RuntimeError, match="ls-files"):
        staged_inputs(b, Cleanup(fw, git_hooks={"ls-files": hook}))
    daemon = Cleanup(fw, containers=mounts(fw), git_hooks={"ls-files": hook})
    with pytest.raises(RuntimeError, match="ls-files"):
        clean(fw, daemon, tmp)
    assert_no_removal_no_record(b, tmp, daemon)
    assert (b / "data" / "copy.txt").exists()


# ---- §4.8 10, 15, 16, 17 the gate's layout check --------------------------------------------


def _reporting(result, calls=None):
    def layout(build_dir, framework_root):
        if calls is not None:
            calls.append((build_dir, framework_root))
        return result

    return layout


def test_48_10_a_violation_stops_the_run_before_anything_moves(fw):
    script_file(fw, "verify_sd01_a.py", "open('ran', 'w').write('x')\n")
    subject = build(fw) / "data" / "subj"
    subject.mkdir(parents=True)
    (subject / "keep.txt").write_text("k")
    calls = []
    result = LayoutResult(source="S", directives=["A"], owned=2, violations=["delta_console/x.py: stray"])
    code, text = go(fw, layout=_reporting(result, calls))
    assert code == 1
    assert "[deltactl gate] layout: delta_console/x.py: stray\n" in text
    assert text.endswith("[deltactl gate] FAILED layout check: 1 violation(s); no gate script run\n")
    assert "gate run summary" not in text and "clean" not in text
    assert calls == [(build(fw), fw)]
    assert not (build(fw) / "ran").exists() and (subject / "keep.txt").exists()
    assert not (build(fw) / "data" / ".gate-archive").exists()
    assert not (build(fw) / ".ai/reports/gate_runs/RUNS.md").exists()
    assert not lock_path(fw).exists()
    assert not list((build(fw) / ".ai/reports/gate_runs").glob("*.log"))


def test_48_10_every_violation_has_its_own_line(fw):
    script_file(fw, "verify_sd01_a.py")
    result = LayoutResult(source="S", directives=["A"], owned=1, violations=["v1", "v2"])
    code, text = go(fw, layout=_reporting(result))
    assert code == 1
    lines = text.splitlines()
    assert lines[1:] == [
        "[deltactl gate] layout: v1",
        "[deltactl gate] layout: v2",
        "[deltactl gate] FAILED layout check: 2 violation(s); no gate script run",
    ]


def test_48_10_clean_line_comes_before_the_first_script_output(fw):
    script_file(fw, "verify_sd01_a.py", "print('script output')\n")
    result = LayoutResult(source="S at abc", directives=["A", "B"], owned=7, violations=[])
    code, text = go(fw, layout=_reporting(result))
    clean = "[deltactl gate] layout: 2 directive(s), 7 owned path(s) from S at abc: clean"
    assert code == 0 and clean in text
    assert text.index(clean) < text.index("script output")
    assert len(rows(fw)) == 1


def test_48_10_no_directive_prints_nothing_checked_and_runs(fw):
    script_file(fw, "verify_sd01_a.py", "print('script output')\n")
    code, text = go(fw)
    line = "[deltactl gate] layout: no directive in S declares §8.1 owned files; nothing checked"
    assert code == 0 and line in text and text.index(line) < text.index("script output")


def test_48_15_the_run_lock_comes_before_the_layout_check(fw):
    script_file(fw, "verify_sd01_a.py")
    lock_path(fw).parent.mkdir(parents=True)
    lock_path(fw).write_text("4242\n")
    calls = []
    result = LayoutResult(source="S", directives=["A"], owned=1, violations=["v"])
    out = io.StringIO()
    with pytest.raises(RuntimeError, match="4242"):
        cmd_gate_run(
            fw, "b1", out=out, python=sys.executable, running=no_docker, clock=lambda: FIXED,
            alive=lambda pid: True, layout=_reporting(result, calls),
        )
    assert calls == [] and "layout" not in out.getvalue()
    assert lock_path(fw).read_text() == "4242\n"


def test_48_15_layout_runs_while_the_lock_is_held_and_it_is_released_after(fw):
    script_file(fw, "verify_sd01_a.py")
    seen = {}

    def layout(build_dir, framework_root):
        seen["lock"] = lock_path(fw).exists()
        return LayoutResult(source="S", directives=["A"], owned=1, violations=["v"])

    assert go(fw, layout=layout)[0] == 1
    assert seen["lock"] is True and not lock_path(fw).exists()


def test_48_16_no_directive_outranks_the_violations(fw):
    script_file(fw, "verify_sd01_a.py", "print('script output')\n")
    result = LayoutResult(source="S", directives=[], owned=0, violations=["x: stray"])
    code, text = go(fw, layout=_reporting(result))
    assert code == 0 and "script output" in text
    assert "[deltactl gate] layout: no directive in S declares §8.1 owned files; nothing checked\n" in text
    assert "x: stray" not in text and "FAILED layout check" not in text


def test_48_17_no_flag_skips_the_check(tmp_path, monkeypatch, capsys):
    from delta_console.layout import check_layout

    assert inspect.signature(gate.cmd_gate_run).parameters["layout"].default is check_layout
    monkeypatch.setattr(cli, "discover_commands", lambda registry, package=None: core.register(registry))
    with pytest.raises(SystemExit):
        cli.parse_arguments(["--framework-root", str(tmp_path), "gate", "run", "--help"])
    help_text = capsys.readouterr().out
    assert "--build" in help_text
    assert "layout" not in help_text.lower() and "skip" not in help_text.lower()
