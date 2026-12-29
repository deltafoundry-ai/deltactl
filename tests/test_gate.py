"""The Operator's gate: one test per carried case of Contract §4.6, numbered as the milestone does.

No test reaches `docker`, `poetry` or `claude`: the daemon is a fake `run`, and refusing stubs
stand first on `PATH`. Gate scripts are real children of `sys.executable`; `git` is real, on
throwaway repositories. Every preflight and cleanup is given its own `tmp_root`.
"""

import hashlib
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from delta_console import cli, gate
from delta_console.commands import core
from delta_console.gate import (
    CleanupAction,
    ContainerMount,
    GateScript,
    apply_cleanup,
    archive_subjects,
    check_network_headroom,
    cmd_gate_cleanup,
    cmd_gate_preflight,
    cmd_gate_run,
    cmd_gate_status,
    discover_gate_scripts,
    docker_container_mounts,
    operator_run_ended,
    plan_cleanup,
    run_gate_script,
    select_gate_scripts,
    snake_case,
    staged_inputs,
    subject_projects,
)
from delta_console.layout import LayoutResult
from tests.gitrepo import commit_file, git, init_repo, status

HOST_DIRECT_LINE = "no docker-compose.yml: a host-direct build, no docker command run"
OLD_HEADER = (
    "| started (UTC) | script | attempt | outcome | duration | log | archive |\n"
    "|---|---|---|---|---|---|---|\n"
)
FULL_HEADER = (
    "| started (UTC) | script | attempt | outcome | duration | log | archive | script sha256 "
    "| mode |\n|---|---|---|---|---|---|---|---|---|\n"
)


@pytest.fixture(autouse=True)
def _sealed(monkeypatch, tmp_path_factory):
    """No session variable of the host's, and no real `docker`, `poetry` or `claude`."""
    for name in list(os.environ):
        if name.startswith("CLAUDE") or name in (
            "DELTA_SHELL_GUARD",
            "DELTA_GATE_OPERATOR",
            "HOST_PROJECT_ROOT",
        ):
            monkeypatch.delenv(name)
    stubs = tmp_path_factory.mktemp("refusing")
    reached = stubs / "reached"
    for name in ("docker", "poetry", "claude"):
        stub = stubs / name
        stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "{reached}"\nexit 97\n')
        stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stubs}{os.pathsep}{os.environ['PATH']}")
    yield
    assert not reached.exists(), reached.read_text()


@pytest.fixture
def root(tmp_path):
    path = tmp_path.resolve() / "root"
    (path / "data" / "b1").mkdir(parents=True)
    return path


@pytest.fixture
def build(root):
    return root / "data" / "b1"


@pytest.fixture
def stubs_dir(tmp_path):
    path = tmp_path / "stub-tmp"
    path.mkdir()
    return path


@pytest.fixture
def repo(build):
    """`b1` as a repository of its own, with `data/` ignored."""
    init_repo(build, commit=False)
    commit_file(build, ".gitignore", "data/\n")
    return build


# --- Helpers -------------------------------------------------------------------------------------


def write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def script(build: Path, name: str, body: str = "") -> Path:
    return write(build / "scripts" / name, body)


def make_satellite(build: Path, *stems: str) -> Path:
    satellite = build.parent.parent.parent / "satellite"
    satellite.mkdir(exist_ok=True)
    write(build / ".ai" / "source_root", f"{satellite}\n")
    for stem in stems:
        write(build / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md", "plan\n")
    return satellite


def subject(build: Path, name: str, project: str | None = None, *, run: str = "") -> Path:
    parent = build / "data" / ".gate-archive" / run if run else build / "data"
    path = parent / name
    path.mkdir(parents=True, exist_ok=True)
    if project is not None:
        write(path / "docker-compose.yml", f"name: {project}\n")
    return path


def clock(hour: int = 3):
    return lambda: datetime(2026, 1, 2, hour, 4, 5, tzinfo=timezone.utc)


def run_gate(root: Path, *directives: str, **kwargs) -> tuple[int, str]:
    out = io.StringIO()
    kwargs.setdefault("running", lambda: [])
    # These builds are no git repositories: the layout check has its own tests, in test_layout.
    kwargs.setdefault("layout", lambda *_: LayoutResult("S", [], 0, []))
    code = cmd_gate_run(root, "b1", list(directives) or None, out=out, **kwargs)
    return code, out.getvalue()


def rows(build: Path) -> list[str]:
    index = build / ".ai" / "reports" / "gate_runs" / "RUNS.md"
    return index.read_text(encoding="utf-8").splitlines()[2:]


def cells(row: str) -> list[str]:
    return [cell.strip() for cell in row.strip("|").split("|")]


def lock_of(build: Path) -> Path:
    return build / ".ai" / "reports" / "gate_runs" / "RUNNING"


def done(code: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], code, stdout, stderr)


def timeout_of(argv: str, seconds: int = 30) -> subprocess.TimeoutExpired:
    return subprocess.TimeoutExpired(argv.split(), seconds)


class Daemon:
    """A fake `run`: `docker` and `poetry` answered from a small model, `git` run for real."""

    def __init__(self, containers=(), networks=None, images=(), users=None, venv=""):
        self.containers = list(containers)
        self.networks = networks or {}  # compose project -> network names
        self.images = set(images)
        self.users = users or {}  # "network=<n>" or "ancestor=<image>" -> container names
        self.venv = venv
        self.probes: list[str] = []  # networks created and not yet removed
        self.calls: list[tuple[list[str], dict]] = []
        self.overrides: list = []

    def on(self, outcome, *words):
        """Answer every argv that starts with `words`: an exception is raised."""
        self.overrides.append((list(words), outcome))
        return self

    def argvs(self) -> list[list[str]]:
        return [argv for argv, _ in self.calls]

    def removals(self) -> list[list[str]]:
        return [a for a in self.argvs() if a[0] == "docker" and "rm" in a[1:3]]

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        for words, outcome in self.overrides:
            if argv[: len(words)] == words:
                if isinstance(outcome, BaseException):
                    raise outcome
                return outcome
        if argv[0] == "git":
            return subprocess.run(argv, **kwargs)
        if argv[0] == "poetry":
            return done(stdout=f"{self.venv}\n")
        return self._docker(argv[1:])

    def _docker(self, argv):
        listed = lambda names: done(stdout="".join(f"{name}\n" for name in names))
        match argv:
            case ["ps", "-aq"]:
                return listed(c.name for c in self.containers)
            case ["inspect", "--format", _, *ids]:
                found = {c.name: c for c in self.containers}
                return listed(
                    f"/{c.name}\t{c.state}\t{c.modules_source}\t{c.project}"
                    for c in (found[i] for i in ids)
                )
            case ["ps", "-a", "--filter", key, "--format", _]:
                return listed(self.users.get(key, []))
            case ["network", "ls", "--filter", label, "--format", _]:
                return listed(self.networks.get(label.rpartition("=")[2], []))
            case ["image", "ls", "-q", image]:
                return listed(["abc123"] if image in self.images else [])
            case ["rm", "-f", name]:
                self.containers = [c for c in self.containers if c.name != name]
                return done()
            case ["network", "create", "--driver", "bridge", name]:
                self.probes.append(name)
                return done()
            case ["network", "rm", *names]:
                self.probes = [n for n in self.probes if n not in names]
                return done()
            case ["image", "rm", _]:
                return done()
        raise AssertionError(f"unexpected docker argv: {argv}")


def own_container(build: Path, name: str, project: str = "") -> ContainerMount:
    return ContainerMount(
        f"{name}-delta-1", "running", str(build / "data" / name / "modules"), project
    )


def runtime_container(build: Path, state: str = "running") -> ContainerMount:
    return ContainerMount("b1-delta-1", state, str(build / "modules"), "b1")


def ready(build: Path) -> Daemon:
    """A factory build that passes every preflight check, and the daemon that says so."""
    write(build / ".env", f"GOOGLE_API_KEY=decoy-key-value\nHOST_PROJECT_ROOT={build}\n")
    (build / "modules").mkdir(exist_ok=True)
    venv = build.parent / "venv"
    venv.mkdir(exist_ok=True)
    return Daemon([runtime_container(build)], venv=str(venv))


def preflight(root: Path, daemon: Daemon, stubs: Path, **kwargs) -> tuple[int, str]:
    out = io.StringIO()
    kwargs.setdefault("environ", {})
    kwargs.setdefault("which", lambda tool: f"/bin/{tool}")
    code = cmd_gate_preflight(root, "b1", out=out, run=daemon, tmp_root=stubs, **kwargs)
    return code, out.getvalue()


def checks(output: str) -> dict[str, tuple[str, str, str]]:
    """name -> (status, detail, remedy)"""
    found, last = {}, None
    names = ("host venv", "own subjects", "foreign subjects")
    for line in output.splitlines():
        if line.startswith(("[PASS]", "[FAIL]", "[STOP]")):
            status_, rest = line[1:5], line[7:]
            last = next((n for n in names if rest.startswith(f"{n} ")), rest.split(" ")[0])
            found[last] = (status_, rest[len(last) + 1 :], "")
        elif line.startswith("    remedy: "):
            found[last] = (*found[last][:2], line.removeprefix("    remedy: "))
    return found


def cleanup(root: Path, daemon: Daemon, stubs: Path, **kwargs) -> tuple[int, str]:
    out = io.StringIO()
    kwargs.setdefault("clock", clock())
    code = cmd_gate_cleanup(root, "b1", out=out, run=daemon, tmp_root=stubs, **kwargs)
    return code, out.getvalue()


def record_of(build: Path) -> Path:
    return build / ".ai" / "reports" / "gate_runs" / "CLEANUP.md"


def dirty_fixture(build: Path, stubs: Path) -> tuple[Daemon, Path]:
    """One own subject with its network and image, and one stale stub."""
    subject(build, "s1", "p1")
    daemon = Daemon(
        [own_container(build, "s1", "p1")], networks={"p1": ["p1_default"]}, images=["p1-delta"]
    )
    return daemon, write(stubs / "gate-stub-x", "x")


# --- Cases ---------------------------------------------------------------------------------------


def test_case_01_discovery_orders_and_ignores(build):
    wanted = ["sd10_e", "sd03b_d", "sd01_a", "sd03a_c", "sd02_b"]
    for name in wanted:
        script(build, f"verify_{name}.py")
    for name in ("verify.py", "verify_template.py", "verify_sd04_x.txt", "verify_sd05_y.pyc"):
        script(build, name)

    found = discover_gate_scripts(build)

    assert [s.sd_id for s in found] == ["SD01", "SD02", "SD03a", "SD03b", "SD10"]
    assert found[2].report_name == "GATE_SD03a_OPERATOR_PASS.md"


def test_case_02_every_spelling_selects_one_script(build):
    script(build, "verify_sd01_a.py")
    script(build, "verify_sd03a_c.py")
    scripts = discover_gate_scripts(build)
    one, three = scripts

    for spelling in ("SD01", "sd01", "sd1", "1", "01", "SD_01", "Sd-01", "SD 001"):
        assert select_gate_scripts(scripts, [spelling]) == [one], spelling
    for spelling in ("3a", "SD03a", "sd_3A", "03a"):
        assert select_gate_scripts(scripts, [spelling]) == [three], spelling
    assert select_gate_scripts(scripts, ["3a", "1", "sd03a"]) == [three, one]
    assert select_gate_scripts(scripts, None) == select_gate_scripts(scripts, []) == scripts
    for unknown in ("sd09", "3", "SD_01_WebUi", "x"):
        with pytest.raises(ValueError, match="SD01, SD03a"):
            select_gate_scripts(scripts, [unknown])


def test_case_03_archiving_moves_directories_and_refuses_first(build):
    data = build / "data"
    write(subject(build, "s1") / "state", "1")
    subject(build, "s2")
    write(data / "threads.db", "db")
    subject(build, "old", run="earlier")

    with pytest.raises(RuntimeError, match="s2-delta-1 is running"):
        archive_subjects(build, "L1", running=lambda: ["s2-delta-1"])
    assert (data / "s1").is_dir() and (data / "s2").is_dir()
    assert not (data / ".gate-archive" / "L1").exists()

    archive = archive_subjects(build, "L1", running=lambda: ["other-delta-1"])

    assert archive == data / ".gate-archive" / "L1"
    assert sorted(p.name for p in archive.iterdir()) == ["s1", "s2"]
    assert (archive / "s1" / "state").read_text() == "1"
    assert sorted(p.name for p in data.iterdir()) == [".gate-archive", "threads.db"]
    assert (data / ".gate-archive" / "earlier" / "old").is_dir()
    assert archive_subjects(build, "L2", running=lambda: []) is None

    subject(build, "s3")
    with pytest.raises(RuntimeError, match=str(archive)):
        archive_subjects(build, "L1", running=lambda: [])
    assert (data / "s3").is_dir()
    assert sorted(p.name for p in archive.iterdir()) == ["s1", "s2"]


CHILD = """\
import json, os, sys
names = ("HOST_PROJECT_ROOT", "VIRTUAL_ENV", "PYTHONUNBUFFERED", "DELTA_FRAMEWORK_ROOT",
         "PYENV_VERSION", "PYENV_DIR")
seen = {name: os.environ.get(name) for name in names}
print(json.dumps({**seen, "cwd": os.getcwd(), "stdin": sys.stdin.read()}))
sys.stdout.flush()
sys.stdout.buffer.write(b"bad \\xff byte\\n")
sys.stdout.flush()
print("to stderr", file=sys.stderr)
sys.exit(7)
"""


def test_case_04_a_real_child_is_teed_under_its_environment(
    root, build, tmp_path, monkeypatch
):
    script(build, "verify_sd01_a.py", CHILD)
    for name in ("HOST_PROJECT_ROOT", "DELTA_FRAMEWORK_ROOT", "VIRTUAL_ENV"):
        monkeypatch.setenv(name, "/ambient-decoy")
    monkeypatch.setenv("PYENV_VERSION", "3.0.0")
    monkeypatch.setenv("PYENV_DIR", "/ambient-decoy")
    spawned = []
    real = subprocess.Popen

    def spy(argv, **kwargs):
        spawned.append((argv, kwargs))
        return real(argv, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", spy)
    out, log = io.StringIO(), tmp_path / "logs" / "one.log"

    [only] = discover_gate_scripts(build)
    code = run_gate_script(only, build, log, out=out)

    expected = {
        "HOST_PROJECT_ROOT": str(build),
        "VIRTUAL_ENV": None,
        "PYTHONUNBUFFERED": "1",
        "DELTA_FRAMEWORK_ROOT": str(build),
        "PYENV_VERSION": None,
        "PYENV_DIR": None,
        "cwd": str(build),
        "stdin": "",
    }
    text = out.getvalue()
    assert code == 7
    assert log.read_bytes().decode("utf-8") == text
    assert json.loads(text.splitlines()[1]) == expected
    assert "bad � byte\n" in text and "to stderr\n" in text
    [(argv, kwargs)] = spawned
    assert argv[0] == sys.executable and os.path.isabs(argv[0])
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.PIPE
    assert kwargs["stderr"] is subprocess.STDOUT

    code, text = run_gate(root)
    assert code == 1
    [line] = [line for line in text.splitlines() if line.startswith("{")]
    assert json.loads(line) == expected

    work, home = tmp_path / "unrelated", tmp_path / "home"
    (work / "venv" / "bin").mkdir(parents=True)
    (work / "venv" / "bin" / "python").symlink_to(sys.executable)
    monkeypatch.chdir(work)
    monkeypatch.setenv("HOME", str(home))

    def parsed(value):
        argv = ["gate", "run", "--build", "b1", "--python", value]
        return cli.parse_arguments(argv).python

    assert parsed("venv/bin/python") == f"{os.getcwd()}/venv/bin/python"
    assert parsed("~/venv/bin/python") == f"{home}/venv/bin/python"
    assert parsed("python3.12") == "python3.12"


def test_case_05_runs_archive_between_scripts_and_count_attempts(root, build):
    first = script(
        build, "verify_sd01_a.py", "import os\nos.makedirs('data/dummy-target', exist_ok=True)\n"
    )
    second = script(
        build,
        "verify_sd02_b.py",
        "import os, sys\n"
        "print('present' if os.path.exists('data/dummy-target') else 'absent')\nsys.exit(1)\n",
    )

    code, text = run_gate(root, clock=clock(1))

    assert code == 1
    assert "absent" in text.splitlines() and "present" not in text.splitlines()
    one, two = map(cells, rows(build))
    assert (one[1], one[2], one[3]) == ("`verify_sd01_a.py`", "1", "exit 0")
    assert (two[1], two[2], two[3]) == ("`verify_sd02_b.py`", "1", "exit 1")
    for row, path in ((one, first), (two, second)):
        assert row[-2:] == [f"`{hashlib.sha256(path.read_bytes()).hexdigest()}`", "—"]

    first.write_text(first.read_text() + "# edited\n")
    run_gate(root, "1", clock=clock(2))
    third = cells(rows(build)[2])
    assert (third[2], third[7]) == ("2", f"`{hashlib.sha256(first.read_bytes()).hexdigest()}`")

    runs = build / ".ai" / "reports" / "gate_runs"
    archives = build / "data" / ".gate-archive"
    for _ in range(2):
        subject(build, "held")
        run_gate(root, "1", clock=clock(3))
    stamp = "20260102T030405Z"
    for label in (stamp, f"{stamp}-2"):
        assert (runs / f"verify_sd01_a_{label}.log").is_file()
        assert (archives / f"{label}_verify_sd01_a" / "held").is_dir()
    assert [cells(r)[5] for r in rows(build)[3:]] == [
        f"`verify_sd01_a_{stamp}.log`",
        f"`verify_sd01_a_{stamp}-2.log`",
    ]

    taken = archives / "20260102T040405Z_verify_sd01_a"
    taken.mkdir()
    run_gate(root, "1", clock=clock(4))
    assert cells(rows(build)[-1])[5] == "`verify_sd01_a_20260102T040405Z-2.log`"
    assert list(taken.iterdir()) == []


@pytest.mark.parametrize("how", ["second interrupt", "timeout", "raised by the runner"])
def test_case_06_an_interrupted_run_is_recorded_and_stops(root, build, monkeypatch, how):
    script(build, "verify_sd01_a.py")
    script(build, "verify_sd02_b.py")
    calls, spawned = [], []

    class Child:
        returncode = None

        def __init__(self):
            self.stdout = self

        def __iter__(self):
            raise KeyboardInterrupt

        def close(self):
            pass

        def wait(self, timeout=None):
            calls.append(("wait", timeout))
            if timeout is not None:
                if how == "timeout":
                    raise timeout_of("python", timeout)
                raise KeyboardInterrupt
            self.returncode = -9
            return self.returncode

        def kill(self):
            calls.append(("kill",))

        def terminate(self):
            calls.append(("terminate",))

    def popen(*args, **kwargs):
        spawned.append(args)
        return Child()

    def interrupted(*args, **kwargs):
        spawned.append(args)
        raise KeyboardInterrupt

    if how == "raised by the runner":
        monkeypatch.setattr(gate, "run_gate_script", interrupted)
    else:
        monkeypatch.setattr(subprocess, "Popen", popen)

    code, text = run_gate(root)

    assert code == 130
    assert len(spawned) == 1
    [row] = rows(build)
    assert cells(row)[3] == "interrupted"
    assert "verify_sd02_b.py: not run" in text.splitlines()
    assert not lock_of(build).exists()
    if how != "raised by the runner":
        assert calls == [("wait", 30), ("kill",), ("wait", None)]


def test_case_07_green_and_nothing_archived(root, build):
    script(build, "verify_sd01_a.py")
    subject(build, "s1")

    assert run_gate(root, archive=False, clock=clock(1))[0] == 0
    assert (build / "data" / "s1").is_dir()
    assert not (build / "data" / ".gate-archive").exists()

    (build / "data" / "s1").rmdir()
    write(build / "data" / "threads.db", "db")
    assert run_gate(root, clock=clock(2))[0] == 0

    assert [cells(r)[6] for r in rows(build)] == ["—", "—"]
    assert not (build / "data" / ".gate-archive").exists()


def test_case_07_with_no_subject_the_daemon_is_not_asked(root, build):
    script(build, "verify_sd01_a.py")

    def down():
        raise RuntimeError("docker ps failed: daemon down")

    assert archive_subjects(build, "L1", running=down) is None
    assert run_gate(root, running=down)[0] == 0
    assert [cells(row)[3] for row in rows(build)] == ["exit 0"]

    subject(build, "s1")
    with pytest.raises(RuntimeError, match="daemon down"):
        archive_subjects(build, "L1", running=down)


def test_case_08_status_lines_by_equality(root, build):
    script(build, "verify_sd01_a.py")
    script(build, "verify_sd02_b.py", "raise SystemExit(1)\n")
    script(build, "verify_sd03_c.py")
    run_gate(root, "1", "2", clock=clock(3))
    write(build / ".ai" / "reports" / "GATE_SD01_OPERATOR_PASS.md", "pass\n")

    def lines():
        out = io.StringIO()
        assert cmd_gate_status(root, "b1", out=out) == 0
        return out.getvalue().splitlines()[1:]

    assert lines() == [
        "SD01 verify_sd01_a.py: runs: 1, last: 2026-01-02T03:04:05Z attempt 1 exit 0, "
        "report: yes",
        "SD02 verify_sd02_b.py: runs: 1, last: 2026-01-02T03:04:05Z attempt 1 exit 1, "
        "report: MISSING",
        "SD03 verify_sd03_c.py: runs: 0, last: never run, report: MISSING",
    ]

    run_gate(root, "1", clock=clock(4))
    assert lines()[0] == (
        "SD01 verify_sd01_a.py: runs: 2, last: 2026-01-02T04:04:05Z attempt 2 exit 0, "
        "report: yes"
    )

    (root / "data" / "empty").mkdir()
    out = io.StringIO()
    assert cmd_gate_status(root, "empty", out=out) == 0
    assert out.getvalue().splitlines()[1] == "no gate scripts (scripts/verify_sd*.py) in empty"


def test_case_09_status_of_a_missing_build_exits_2(root, capsys):
    argv = ["gate", "status", "--build", "nowhere-build", "--framework-root", str(root)]

    assert cli.main(argv) == 2

    assert "nowhere-build" in capsys.readouterr().err


@pytest.mark.parametrize("columns", [7, 8])
def test_case_10_an_older_index_gains_headers_never_rows(root, build, columns):
    script(build, "verify_sd01_a.py")
    header = OLD_HEADER
    row = (
        "| 2025-01-01T00:00:00Z |  `verify_sd01_a.py`  | 1 | exit 0 | 1s | `old.log` | — |"
    )
    if columns == 8:
        header = header.replace("archive |", "archive | script sha256 |").replace(
            "---|\n", "---|---|\n"
        )
        row += " `abc` |"
    index = write(build / ".ai" / "reports" / "gate_runs" / "RUNS.md", f"{header}{row}\r\n")

    run_gate(root)

    content = index.read_bytes().decode("utf-8")
    assert content.startswith(f"{FULL_HEADER}{row}\r\n")
    assert cells(content.split("\n")[3])[2] == "2"
    assert len(content.rstrip("\n").split("\n")) == 4


def test_case_11_a_ready_build_passes_nine_checks(root, build, stubs_dir):
    daemon = ready(build)

    code, text = preflight(root, daemon, stubs_dir)

    assert code == 0
    assert list(checks(text)) == [
        ".env",
        "shell",
        "tools",
        "host venv",
        "runtime",
        "own subjects",
        "foreign subjects",
        "networks",
        "stubs",
    ]
    assert [status_ for status_, _, _ in checks(text).values()] == ["PASS"] * 9
    assert text.splitlines()[-1] == "=== preflight: 0 FAIL, 0 STOP"
    assert daemon.probes == []
    assert len([a for a in daemon.argvs() if a[1:3] == ["network", "create"]]) == 8


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (None, "STOP"),
        ("GOOGLE_API_KEY=decoy-key-value\n", "STOP"),
        ("GOOGLE_API_KEY=\nHOST_PROJECT_ROOT={root}\n", "STOP"),
        ("GOOGLE_API_KEY=decoy-key-value\nHOST_PROJECT_ROOT=/another-tree-root\n", "STOP"),
        ("GOOGLE_API_KEY=\"decoy-key-value\"\nHOST_PROJECT_ROOT='{root}'\n", "PASS"),
        ("GOOGLE_API_KEY='decoy-key-value'\nHOST_PROJECT_ROOT=\"{root}\"\n", "PASS"),
    ],
)
def test_case_12_env_file(root, build, stubs_dir, env, expected):
    daemon = ready(build)
    if env is None:
        (build / ".env").unlink()
    else:
        write(build / ".env", env.format(root=build))

    code, text = preflight(root, daemon, stubs_dir)

    assert checks(text)[".env"][0] == expected
    assert code == (0 if expected == "PASS" else 1)
    assert "decoy-key-value" not in text
    assert "/another-tree-root" not in text


@pytest.mark.parametrize(
    ("exported", "expected"),
    [(None, "PASS"), ("{root}", "PASS"), ("/another-tree-root", "FAIL"), ("", "FAIL")],
)
def test_case_13_shell_export(root, build, stubs_dir, exported, expected):
    environ = {} if exported is None else {"HOST_PROJECT_ROOT": exported.format(root=build)}

    _, text = preflight(root, ready(build), stubs_dir, environ=environ)

    assert checks(text)["shell"][0] == expected


def test_case_14_missing_tools_and_no_docker(root, build, stubs_dir):
    daemon = ready(build)
    without_claude = lambda tool: None if tool == "claude" else f"/bin/{tool}"
    _, text = preflight(root, daemon, stubs_dir, which=without_claude)
    assert checks(text)["tools"][:2] == ("STOP", "not on PATH: claude")

    daemon = ready(build)
    write(stubs_dir / "gate-stub-old")
    without_docker = lambda tool: None if tool == "docker" else f"/bin/{tool}"
    code, text = preflight(root, daemon, stubs_dir, which=without_docker)

    found = checks(text)
    assert code == 1
    assert list(found) == [".env", "shell", "tools", "host venv", "docker", "stubs"]
    assert (found["docker"][0], found["stubs"][0]) == ("STOP", "FAIL")
    assert [argv for argv in daemon.argvs() if argv[0] == "docker"] == []


@pytest.mark.parametrize(
    "outcome",
    [
        "missing path",
        "non-zero exit",
        "no poetry",
        "timeout",
        "only a newline",
        "non-zero with a directory",
    ],
)
def test_case_15_host_venv(root, build, stubs_dir, monkeypatch, outcome):
    monkeypatch.setenv("VIRTUAL_ENV", "/console-venv")
    daemon = ready(build)
    _, text = preflight(root, daemon, stubs_dir)
    [(argv, kwargs)] = [call for call in daemon.calls if call[0][0] == "poetry"]
    assert argv == ["poetry", "env", "info", "-p"]
    assert kwargs["cwd"] == build and kwargs["stdin"] is subprocess.DEVNULL
    assert "VIRTUAL_ENV" not in kwargs["env"]
    assert checks(text)["host venv"][0] == "PASS"

    answers = {
        "missing path": done(stdout="/no/such/venv-anywhere\n"),
        "non-zero exit": done(1),
        "no poetry": FileNotFoundError("poetry"),
        "timeout": timeout_of("poetry env info -p", 60),
        "only a newline": done(stdout="\n"),
        "non-zero with a directory": done(1, stdout=f"{build}\n"),
    }
    daemon = ready(build).on(answers[outcome], "poetry")

    code, text = preflight(root, daemon, stubs_dir)

    status_, _, remedy = checks(text)["host venv"]
    assert (code, status_) == (1, "FAIL")
    assert remedy.startswith("poetry install")
    assert not any(line.startswith("error:") for line in text.splitlines())


@pytest.mark.parametrize("state", ["ready", "absent", "exited", "another tree"])
def test_case_16_runtime(root, build, stubs_dir, state):
    daemon = ready(build)
    if state == "absent":
        daemon.containers = []
    elif state == "exited":
        daemon.containers = [runtime_container(build, "exited")]
    elif state == "another tree":
        daemon.containers = [ContainerMount("b1-delta-1", "running", "/elsewhere/modules", "b1")]

    _, text = preflight(root, daemon, stubs_dir)

    status_, _, remedy = checks(text)["runtime"]
    assert status_ == ("PASS" if state == "ready" else "FAIL")
    if state != "ready":
        assert remedy == "docker compose up -d --build (from the build root)"


def test_case_17_subjects_are_classified_by_mount(root, build, stubs_dir):
    daemon = ready(build)
    elsewhere = root / "data"
    daemon.containers += [
        ContainerMount("mine", "exited", str(build / "data" / "s1" / "modules")),
        ContainerMount("theirs", "running", str(elsewhere / "b2" / "data" / "s" / "modules")),
        ContainerMount("prefixed", "exited", str(elsewhere / "b10" / "data" / "s" / "modules")),
        ContainerMount("framework", "running", str(root / "modules")),
        ContainerMount("mountless", "running", ""),
        ContainerMount("old", "running", str(build / "data-old" / "x" / "modules")),
    ]

    _, text = preflight(root, daemon, stubs_dir)

    found = checks(text)
    assert found["own subjects"] == ("FAIL", "mine", "deltactl gate cleanup --build b1")
    assert found["foreign subjects"][:2] == ("STOP", "theirs, prefixed")


def test_case_18_the_network_probe_leaves_nothing():
    pid = os.getpid()
    daemon = Daemon()
    assert check_network_headroom(daemon).status == "PASS"
    assert daemon.probes == []
    created = [a[-1] for a in daemon.argvs() if a[2] == "create"]
    assert created == [f"delta-preflight-{pid}-{i}" for i in range(8)]

    def third(outcome):
        fake = Daemon().on(
            outcome, "docker", "network", "create", "--driver", "bridge", "t-2"
        )
        check = check_network_headroom(fake, tag="t")
        assert fake.probes == []
        assert fake.removals() == [["docker", "network", "rm", "t-0", "t-1"]]
        return check

    shortfall = "the operator runs deltactl reap, then deltactl reap --yes"
    check = third(done(1, stderr="all predefined address pools have been subnetted"))
    assert check.status == "STOP" and check.remedy == shortfall
    assert "2/8" in check.detail and "address pools" in check.detail
    check = third(timeout_of("docker network create t-2"))
    assert (check.status, check.remedy) == ("STOP", "docker network rm t-2")
    assert check.detail.startswith("probe network t-2 may remain: its create did not finish (")
    check = third(OSError("cannot fork"))
    assert check.status == "STOP" and check.remedy == shortfall
    assert "2/8" in check.detail and "cannot fork" in check.detail

    for outcome, reason in (
        (done(1, stderr="has active endpoints"), "has active endpoints"),
        (timeout_of("docker network rm", 60), "timed out"),
        (OSError("cannot fork"), "cannot fork"),
    ):
        fake = Daemon().on(outcome, "docker", "network", "rm")
        check = check_network_headroom(fake, needed=2, tag="t")
        assert (check.status, check.remedy) == ("STOP", "docker network rm t-0 t-1")
        assert check.detail.startswith("probe networks may remain: t-0 t-1 (")
        assert reason in check.detail

    daemon = Daemon()
    check_network_headroom(daemon, needed=2, tag="t")
    assert [(argv, kwargs["timeout"]) for argv, kwargs in daemon.calls] == [
        (["docker", "network", "create", "--driver", "bridge", "t-0"], 30),
        (["docker", "network", "create", "--driver", "bridge", "t-1"], 30),
        (["docker", "network", "rm", "t-0", "t-1"], 60),
    ]


def test_case_19_stale_stubs_fail_sorted(root, build, stubs_dir):
    for name in ("gate-stub-zz", "gate-stub-aa", "unrelated"):
        write(stubs_dir / name)

    _, text = preflight(root, ready(build), stubs_dir)

    assert checks(text)["stubs"] == (
        "FAIL",
        f"{stubs_dir}/gate-stub-aa, {stubs_dir}/gate-stub-zz",
        "deltactl gate cleanup --build b1",
    )


def test_case_20_several_failures_change_nothing(root, build, stubs_dir):
    daemon = ready(build)
    daemon.containers.append(own_container(build, "s1"))
    stub = write(stubs_dir / "gate-stub-old")

    code, text = preflight(root, daemon, stubs_dir)

    found = checks(text)
    assert code == 1
    for name in ("own subjects", "stubs"):
        assert (found[name][0], found[name][2]) == ("FAIL", "deltactl gate cleanup --build b1")
    assert text.splitlines()[-1] == "=== preflight: 2 FAIL, 0 STOP"
    assert stub.exists()
    kinds = {" ".join(argv[:3] if argv[1] == "network" else argv[:2]) for argv in daemon.argvs()}
    assert kinds == {
        "docker ps",
        "docker inspect",
        "docker network create",
        "docker network rm",
        "poetry env",
    }


def test_case_21_preflight_dispatch(root, monkeypatch, capsys):
    calls = []
    with monkeypatch.context() as patched:
        patched.setattr(core, "cmd_gate_preflight", lambda *args: calls.append(args) or 1)
        argv = ["gate", "preflight", "--build", "b1", "--framework-root", str(root)]
        assert cli.main(argv) == 1
    assert calls == [(root, "b1")]

    argv = ["--framework-root", str(root), "gate", "preflight", "--build", "nowhere-build"]
    assert cli.main(argv) == 2
    assert "nowhere-build" in capsys.readouterr().err


def test_case_22_subject_projects_reads_every_compose_name(repo):
    subject(repo, "a", "plain")
    subject(repo, "b", '"double"')
    subject(repo, "c", "'single'")
    subject(repo, "d")  # no compose file
    subject(repo, "e", "p  # a note", run="run1")
    subject(repo, "f", "hashed#note", run="run2")

    assert subject_projects(repo) == ["double", "hashed", "p", "plain", "single"]


def test_case_23_the_plan_holds_only_this_builds_subjects(repo, stubs_dir):
    subject(repo, "s2", "p2")
    subject(repo, "s1", "p1")
    other = ContainerMount(
        "o-delta-1", "running", str(repo.parent / "b2" / "data" / "o" / "modules"), "other"
    )
    mine = own_container(repo, "s1", "p1")
    daemon = Daemon(
        [runtime_container(repo), other, mine],
        networks={"p1": ["p1_default"], "p2": ["p2_default"], "b1": ["b1_default"],
                  "other": ["other_default"]},
        images=["p1-delta", "p2-delta", "b1-delta", "other-delta"],
        users={"network=p1_default": [mine.name], "ancestor=p1-delta": [mine.name]},
    )

    actions = plan_cleanup(repo, daemon.containers, daemon, stubs_dir)

    assert [(a.kind, a.target, a.argv) for a in actions] == [
        ("container", "s1-delta-1", ("docker", "rm", "-f", "s1-delta-1")),
        ("network", "p1_default", ("docker", "network", "rm", "p1_default")),
        ("image", "p1-delta", ("docker", "image", "rm", "p1-delta")),
        ("network", "p2_default", ("docker", "network", "rm", "p2_default")),
        ("image", "p2-delta", ("docker", "image", "rm", "p2-delta")),
    ]


def test_case_24_shared_resources_are_not_planned(repo, stubs_dir):
    subject(repo, "s1", "p1")
    mine = own_container(repo, "s1", "label-only")
    daemon = Daemon(
        [mine],
        networks={"p1": ["p1_default"], "label-only": ["label-only_default"]},
        images=["p1-delta", "label-only-delta"],
        users={
            "network=p1_default": [mine.name, "o-delta-1"],
            "ancestor=p1-delta": ["o-delta-1"],
        },
    )

    actions = plan_cleanup(repo, daemon.containers, daemon, stubs_dir)

    assert [a.target for a in actions] == [
        "s1-delta-1",
        "label-only_default",
        "label-only-delta",
    ]


def test_case_25_stubs_and_staged_copies_are_planned(repo, stubs_dir):
    commit_file(repo, "fixtures/seed.json", "seed\n")
    commit_file(repo, "fixtures/threads.db", "threads\n")
    commit_file(repo, "fixtures/empty", "")
    write(repo / "data" / "copy.json", "seed\n")
    write(repo / "data" / "edited.json", "seed!\n")
    write(repo / "data" / "threads.db", "threads\n")
    write(repo / "data" / "empty", "")
    write(repo / "data" / "tracked.json", "seed\n")
    git(repo, "add", "-f", "data/tracked.json")
    write(repo / "data" / "s1" / "nested.json", "seed\n")
    stubs = [write(stubs_dir / name) for name in ("gate-stub-b", "gate-stub-a")]

    actions = plan_cleanup(repo, [], Daemon(), stubs_dir)

    assert [(a.kind, a.path) for a in actions] == [
        ("stub", stubs[1]),
        ("stub", stubs[0]),
        ("staged input", repo / "data" / "copy.json"),
    ]


def test_case_26_a_dry_run_removes_nothing(root, repo, stubs_dir):
    commit_file(repo, "fixtures/seed.json", "seed\n")
    daemon, stub = dirty_fixture(repo, stubs_dir)
    staged = write(repo / "data" / "copy.json", "seed\n")

    code, text = cleanup(root, daemon, stubs_dir, dry_run=True)

    assert code == 0
    assert text.splitlines()[1:] == [
        "[would remove] container s1-delta-1",
        "[would remove] network p1_default",
        "[would remove] image p1-delta",
        f"[would remove] stub {stub}",
        f"[would remove] staged input {staged}",
    ]
    assert daemon.removals() == []
    assert stub.exists() and staged.exists()


def test_case_27_a_run_removes_in_plan_order(root, repo, stubs_dir):
    daemon, stub = dirty_fixture(repo, stubs_dir)
    other = ContainerMount(
        "o-delta-1", "running", str(repo.parent / "b2" / "data" / "o" / "modules"), "other"
    )
    daemon.containers += [runtime_container(repo), other]
    archived = subject(repo, "old", "p2", run="run1")
    daemon.networks["p2"] = ["p2_default"]
    daemon.images.add("p2-delta")
    write(repo / "data" / "threads.db", "db")

    code, text = cleanup(root, daemon, stubs_dir)

    assert code == 0
    assert daemon.removals() == [
        ["docker", "rm", "-f", "s1-delta-1"],
        ["docker", "network", "rm", "p1_default"],
        ["docker", "image", "rm", "p1-delta"],
        ["docker", "network", "rm", "p2_default"],
        ["docker", "image", "rm", "p2-delta"],
    ]
    assert "git status: clean" in text.splitlines()
    assert text.splitlines()[-1] == "=== cleanup: 6 removed, 0 failed"
    assert not stub.exists()
    assert (repo / "data" / "s1").is_dir() and archived.is_dir()
    assert (repo / "data" / "threads.db").exists()
    assert [c.name for c in daemon.containers] == ["b1-delta-1", "o-delta-1"]

    daemon.networks, daemon.images = {}, set()
    code, text = cleanup(root, daemon, stubs_dir)
    assert code == 0
    assert "nothing to remove" in text.splitlines()
    record = record_of(repo).read_text(encoding="utf-8")
    assert record.startswith("# Gate cleanups\n")
    assert (record.count("# Gate cleanups"), record.count("\n## ")) == (1, 2)


def test_case_28_failures_are_reported_and_the_rest_still_run(root, repo, stubs_dir, tmp_path):
    daemon, stub = dirty_fixture(repo, stubs_dir)
    daemon.on(done(1, stderr="device busy"), "docker", "rm")
    code, text = cleanup(root, daemon, stubs_dir)
    assert code == 1
    assert "[FAILED] container s1-delta-1: device busy" in text.splitlines()
    assert "[FAILED] subject containers remain: s1-delta-1" in text.splitlines()
    assert not stub.exists()

    write(repo / "uncommitted.txt", "x")
    code, text = cleanup(root, Daemon(), stubs_dir)
    assert code == 1
    assert "[FAILED]" not in text and "git status: not clean" in text.splitlines()
    (repo / "uncommitted.txt").unlink()

    daemon = Daemon(images=["p1-delta"]).on(done(1, stderr="in use"), "docker", "image", "rm")
    code, text = cleanup(root, daemon, stubs_dir)
    assert code == 1
    assert "git status: clean" in text.splitlines()
    assert "[FAILED] image p1-delta: in use" in text.splitlines()

    daemon = Daemon([own_container(repo, "s1", "p1")]).on(done(), "docker", "rm", "-f")
    code, text = cleanup(root, daemon, stubs_dir)
    assert code == 1
    assert "[FAILED] subject containers remain: s1-delta-1" in text.splitlines()
    assert "git status: clean" in text.splitlines()
    assert text.splitlines()[-1].endswith(", 0 failed — not clean")

    stub_file = write(tmp_path / "gate-stub-file")
    stub_tree = write(tmp_path / "gate-stub-dir" / "deeper" / "f").parent.parent
    missing = tmp_path / "gate-stub-missing"
    actions = [
        CleanupAction("container", "a", ("docker", "rm", "-f", "a")),
        CleanupAction("container", "b", ("docker", "rm", "-f", "b")),
        CleanupAction("stub", str(stub_file), path=stub_file),
        CleanupAction("stub", str(stub_tree), path=stub_tree),
        CleanupAction("stub", str(missing), path=missing),
    ]
    daemon = Daemon().on(done(1, stderr="no such container"), "docker", "rm", "-f", "a")

    failures = apply_cleanup(actions, daemon)

    assert [action for action, _ in failures] == [actions[0], actions[4]]
    assert failures[0][1] == "no such container"
    assert str(missing) in failures[1][1]
    assert not stub_file.exists() and not stub_tree.exists()
    for _, kwargs in daemon.calls:
        assert kwargs["timeout"] == 60 and kwargs["stdin"] is subprocess.DEVNULL


def test_case_29_cleanup_dry_run_dispatch(root, monkeypatch, capsys):
    calls = []

    def fake(*args, **kwargs):
        calls.append((args, kwargs))
        return 0

    with monkeypatch.context() as patched:
        patched.setattr(core, "cmd_gate_cleanup", fake)
        argv = ["gate", "cleanup", "--dry-run", "--build", "b1", "--framework-root", str(root)]
        assert cli.main(argv) == 0
    assert calls == [((root, "b1"), {"dry_run": True})]

    argv = ["--framework-root", str(root), "gate", "cleanup", "--dry-run", "--build", "gone-b"]
    assert cli.main(argv) == 2
    assert "gone-b" in capsys.readouterr().err


def test_case_30_the_stripped_names_banner(root, build, monkeypatch):
    script(
        build, "verify_sd01_a.py", "import os\nprint(os.environ.get('CLAUDE_CONFIG_DIR'))\n"
    )
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/kept-config")

    def output(hour):
        _, text = run_gate(root, clock=clock(hour))
        log = next(build.glob(f".ai/reports/gate_runs/*T{hour:02d}*.log")).read_text()
        assert log.splitlines()[0] == text.splitlines()[3]  # after heading, layout, carried
        return log.splitlines()

    lines = output(1)
    assert lines[:2] == [
        "[deltactl gate] calling-session variables stripped: none",
        "/kept-config",
    ]

    monkeypatch.setenv("DELTA_SHELL_GUARD", "value-one")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "value-two")
    monkeypatch.setenv("CLAUDE_EFFORT", "value-three")
    lines = output(2)
    assert lines[0] == (
        "[deltactl gate] calling-session variables stripped: "
        "CLAUDE_CODE_ENTRYPOINT, CLAUDE_EFFORT, DELTA_SHELL_GUARD"
    )
    assert "value-" not in "\n".join(lines)


def test_case_31_the_record_is_committed_alone(root, repo, stubs_dir):
    daemon, stub = dirty_fixture(repo, stubs_dir)
    write(repo / "data" / "not-tracked.json", "{}")

    assert cleanup(root, daemon, stubs_dir)[0] == 0

    assert git(repo, "log", "-1", "--format=%s").stdout == "gate: cleanup record (exit 0)\n"
    changed = git(repo, "show", "--name-only", "--format=", "HEAD").stdout.split()
    assert changed == [".ai/reports/gate_runs/CLEANUP.md"]
    assert status(repo) == ""
    record = record_of(repo).read_text(encoding="utf-8")
    assert record.startswith("# Gate cleanups\n\n## 2026-01-02 03:04:05 UTC — exit 0\n\n")
    for line in (
        "- 4 removed, 0 failed",
        "- removed container `s1-delta-1`",
        "- removed network `p1_default`",
        "- removed image `p1-delta`",
        f"- removed stub `{stub}`",
        "- subject containers remaining: none",
        "- git status: clean",
    ):
        assert line in record.splitlines()
    spied = [(a[3:5], k) for a, k in daemon.calls if a[0] == "git"]
    assert [words[0] for words, _ in spied] == ["ls-files", "status", "add", "commit"]
    assert spied[0][0] == ["ls-files", "-z"] and spied[1][0] == ["status", "--short"]
    for _, kwargs in spied:
        assert kwargs["stdin"] is subprocess.DEVNULL and kwargs["timeout"] == 30

    assert cleanup(root, Daemon(), stubs_dir, clock=clock(4))[0] == 0
    assert record_of(repo).read_text().count("\n## ") == 2


def test_case_32_a_failed_cleanup_and_a_failing_status(root, repo, stubs_dir):
    daemon, _ = dirty_fixture(repo, stubs_dir)
    daemon.on(done(1, stderr="device\nbusy"), "docker", "rm")
    write(repo / "dirty.txt", "x")

    assert cleanup(root, daemon, stubs_dir)[0] == 1

    record = record_of(repo).read_text().splitlines()
    for line in (
        "## 2026-01-02 03:04:05 UTC — exit 1",
        "- FAILED container `s1-delta-1`: device busy",
        "- subject containers remaining: s1-delta-1",
        "- git status: not clean",
    ):
        assert line in record
    assert git(repo, "log", "-1", "--format=%s").stdout == "gate: cleanup record (exit 1)\n"
    assert status(repo) == "?? dirty.txt\n"
    (repo / "dirty.txt").unlink()

    git_status = ["git", "-C", str(repo), "status", "--short"]
    for outcome, reason in (
        (done(128, stderr="fatal: bad index"), "git status failed: fatal: bad index"),
        (timeout_of("git status"), "git status timed out after 30 s"),
        (OSError("cannot fork"), "git status failed: cannot fork"),
    ):
        code, text = cleanup(root, Daemon().on(outcome, *git_status), stubs_dir)
        assert code == 1
        assert "git status: not clean" in text.splitlines()
        assert f"- git status: not clean ({reason})" in record_of(repo).read_text().splitlines()
        assert git(repo, "log", "-1", "--format=%s").stdout.endswith("(exit 1)\n")
        assert status(repo) == ""

    refused = Daemon().on(done(1, stderr="index.lock"), "git", "-C", str(repo), "add")
    code, text = cleanup(root, refused, stubs_dir)
    assert code == 1
    assert "[FAILED] cleanup record" in text and "index.lock" in text


def test_case_33_dry_run_commit_failures_and_a_removal_timeout(root, repo, stubs_dir):
    assert cleanup(root, Daemon(), stubs_dir, dry_run=True)[0] == 0
    assert not record_of(repo).exists()

    for step, outcome, expected in (
        ("commit", done(1, stderr="hook refused"), "hook refused"),
        ("add", timeout_of("git add"), "git add timed out after 30 s"),
        ("commit", timeout_of("git commit"), "git commit timed out after 30 s"),
        ("add", OSError("cannot fork"), "cannot fork"),
        ("commit", OSError("cannot fork"), "cannot fork"),
    ):
        daemon = Daemon().on(outcome, "git", "-C", str(repo), step)
        code, text = cleanup(root, daemon, stubs_dir)
        assert code == 1
        [line] = [ln for ln in text.splitlines() if ln.startswith("[FAILED] cleanup record")]
        assert f"{record_of(repo)} not committed: " in line and expected in line
        assert "=== cleanup: 0 removed, 0 failed — not clean" in text.splitlines()

    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "settle")
    daemon, stub = dirty_fixture(repo, stubs_dir)
    daemon.on(timeout_of("docker rm", 60), "docker", "rm", "-f")
    code, text = cleanup(root, daemon, stubs_dir)

    assert code == 1
    assert len(daemon.removals()) == 3 and not stub.exists()
    assert "- FAILED container `s1-delta-1`: timed out after 60 s" in record_of(repo).read_text()
    assert git(repo, "log", "-1", "--format=%s").stdout == "gate: cleanup record (exit 1)\n"


def test_case_34_a_failed_listing_is_one_docker_stop(root, build, stubs_dir):
    daemon = ready(build).on(done(1, stderr="daemon down"), "docker", "ps", "-aq")
    with pytest.raises(RuntimeError, match="daemon down"):
        docker_container_mounts(daemon)

    code, text = preflight(root, daemon, stubs_dir)

    assert code == 1
    assert [ln.split()[1] for ln in text.splitlines() if ln.startswith("[STOP]")] == ["docker"]
    assert not {"runtime", "networks"} & set(checks(text))


def test_case_35_preflight_subprocess_arguments(root, build, stubs_dir):
    daemon = ready(build)

    preflight(root, daemon, stubs_dir)

    assert {a[0] for a in daemon.argvs()} == {"poetry", "docker"}
    for argv, kwargs in daemon.calls:
        assert kwargs["stdin"] is subprocess.DEVNULL, argv
        assert kwargs["capture_output"] is True and kwargs["text"] is True, argv
        assert kwargs["timeout"] > 0, argv
    [inspect] = [a for a in daemon.argvs() if a[1] == "inspect"]
    template = inspect[inspect.index("--format") + 1]
    assert template == (
        "{{.Name}}\t{{.State.Status}}\t"
        '{{range .Mounts}}{{if eq .Destination "/app/modules"}}{{.Source}}{{end}}{{end}}\t'
        '{{index .Config.Labels "com.docker.compose.project"}}'
    )

    fake = Daemon([ContainerMount("c", "running", "", "proj")])
    assert docker_container_mounts(fake) == [ContainerMount("c", "running", "", "proj")]


@pytest.mark.parametrize(
    "failing", ["first", "re-list", "network users", "image users", "network ls"]
)
def test_case_36_a_failed_listing_is_never_read_as_none(root, repo, stubs_dir, failing):
    daemon, stub = dirty_fixture(repo, stubs_dir)
    broken = done(1, stderr="daemon down")
    ps = ["docker", "ps", "-a", "--filter"]
    words = {
        "first": ["docker", "ps", "-aq"],
        "network users": [*ps, "network=p1_default"],
        "image users": [*ps, "ancestor=p1-delta"],
        "network ls": ["docker", "network", "ls", "--filter"],
    }
    if failing == "re-list":
        real = daemon._docker
        listings = []

        def second_listing_fails(argv):
            if argv == ["ps", "-aq"]:
                listings.append(argv)
                if len(listings) == 2:
                    return broken
            return real(argv)

        daemon._docker = second_listing_fails
    else:
        daemon.on(broken, *words[failing])

    with pytest.raises(RuntimeError, match="daemon down"):
        cleanup(root, daemon, stubs_dir)

    assert not record_of(repo).exists()
    if failing != "re-list":
        assert daemon.removals() == []
        assert stub.exists() and (repo / "data" / "s1").is_dir()

    healthy, _ = dirty_fixture(repo, stubs_dir)
    cleanup(root, healthy, stubs_dir)
    filters = [a for a in healthy.argvs() if a[1:4] == ["ps", "-a", "--filter"]]
    assert len(filters) == 2
    assert all(a[-2:] == ["--format", "{{.Names}}"] for a in filters)
    assert [
        "docker",
        "network",
        "ls",
        "--filter",
        "label=com.docker.compose.project=p1",
        "--format",
        "{{.Name}}",
    ] in healthy.argvs()
    for argv, kwargs in healthy.calls:
        if argv[0] == "docker" and argv[1] != "inspect":
            assert kwargs["timeout"] == (60 if argv in healthy.removals() else 30), argv


def test_case_37_a_failed_ls_files_removes_nothing(root, repo, stubs_dir):
    commit_file(repo, "fixtures/seed.json", "seed\n")
    daemon, stub = dirty_fixture(repo, stubs_dir)
    staged = write(repo / "data" / "copy.json", "seed\n")
    daemon.on(
        done(128, stderr="fatal: index file corrupt"), "git", "-C", str(repo), "ls-files"
    )

    with pytest.raises(RuntimeError, match="ls-files"):
        staged_inputs(repo, daemon)
    with pytest.raises(RuntimeError, match="ls-files"):
        cleanup(root, daemon, stubs_dir)

    assert daemon.removals() == []
    assert stub.exists() and staged.exists() and (repo / "data" / "s1").is_dir()
    assert not record_of(repo).exists()


def test_case_38_satellite_discovery_by_planned_stem(root, build):
    make_satellite(build, "DeltaConsoleCore", "DeltaConsoleCycle")
    script(build, "verify_sd01_a.py")

    out = io.StringIO()
    assert cmd_gate_status(root, "b1", out=out) == 0
    assert out.getvalue().splitlines()[1] == (
        "no gate scripts (scripts/verify_<snake_case stem>.py) in b1"
    )
    with pytest.raises(FileNotFoundError, match=r"verify_<snake_case stem>\.py") as refused:
        run_gate(root)
    assert "verify_sd" not in str(refused.value)

    script(build, "verify_delta_console_core.py")
    found = discover_gate_scripts(build)

    assert snake_case("DeltaConsoleCycle") == "delta_console_cycle"
    assert [(s.sd_id, s.path.name) for s in found] == [
        ("DeltaConsoleCore", "verify_delta_console_core.py")
    ]
    for spelling in ("DeltaConsoleCore", "deltaconsolecore", "DELTA_CONSOLE_CORE"):
        assert select_gate_scripts(found, [spelling]) == found
    with pytest.raises(ValueError, match="DeltaConsoleCore"):
        select_gate_scripts(found, ["sd01"])


def test_case_39_a_satellite_script_gets_the_framework_root(
    root, build, tmp_path, monkeypatch
):
    satellite = make_satellite(build, "DeltaConsoleCore")
    script(
        build,
        "verify_delta_console_core.py",
        "import os\nprint(os.environ['DELTA_FRAMEWORK_ROOT'])\n",
    )
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", "/ambient-decoy")
    [only] = discover_gate_scripts(build)
    out = io.StringIO()
    run_gate_script(only, build, tmp_path / "x.log", out=out, framework_root=root)
    assert out.getvalue().splitlines()[1] == str(root)

    monkeypatch.chdir(tmp_path)
    code, text = run_gate(Path("root"))
    assert code == 0
    assert str(root) in text.splitlines()

    def report_column():
        out = io.StringIO()
        cmd_gate_status(root, "b1", out=out)
        return out.getvalue().splitlines()[1].rpartition(", ")[2]

    assert report_column() == "report: MISSING"
    write(satellite / ".ai" / "reports" / "GATE_DeltaConsoleCore_b1.md", "pass\n")
    assert report_column() == "report: yes"


def test_case_40_a_satellite_preflight_has_five_checks(root, build, stubs_dir):
    make_satellite(build, "DeltaConsoleCore")
    write(build / ".env", f"GOOGLE_API_KEY=k\nHOST_PROJECT_ROOT={build}\n")
    daemon = Daemon()
    remedy = "python3 -m venv .venv && .venv/bin/pip install -e '.[dev]' (from the build root)"

    def look(*absent):
        which = lambda tool: None if tool in absent else f"/bin/{tool}"
        return preflight(root, daemon, stubs_dir, which=which)

    code, text = look()
    assert code == 1
    assert checks(text)["host venv"][::2] == ("FAIL", remedy)
    programs = [write(build / ".venv" / "bin" / name) for name in ("python", "pytest")]
    assert checks(look()[1])["host venv"][0] == "FAIL"
    for program in programs:
        program.chmod(0o755)

    code, text = look("docker", "poetry")
    assert code == 0
    assert "[PASS] tools claude, git" in text.splitlines()
    assert checks(look("docker", "poetry", "git")[1])["tools"][:2] == (
        "STOP",
        "not on PATH: git",
    )

    write(build / "docker-compose.yml", "name: b1\n")
    found = checks(look("docker", "poetry")[1])
    assert found["tools"][:2] == ("STOP", "not on PATH: poetry, docker")
    assert list(found) == [".env", "shell", "tools", "host venv", "stubs"]
    assert daemon.calls == []


@pytest.mark.parametrize("item", ["a", "b", "c", "d", "e"])
def test_case_41_the_run_lock(root, build, capsys, item):
    lock = lock_of(build)
    if item in ("a", "b"):
        script(build, "verify_sd01_a.py", "open('ran', 'w')\n")
        subject(build, "s1")
        write(lock, "424242\n")
        if item == "a":
            held = lock.read_text()
            with pytest.raises(RuntimeError, match="pid 424242"):
                run_gate(root, alive=lambda pid: True)
        else:
            write(lock, f"{os.getpid()}\n")  # a pid that is surely alive
            argv = ["gate", "run", "--build", "b1", "--framework-root", str(root)]
            held = lock.read_text()
            assert cli.main(argv) == 2
            assert f"pid {os.getpid()}" in capsys.readouterr().err
        assert not (build / "ran").exists() and (build / "data" / "s1").is_dir()
        assert not (lock.parent / "RUNS.md").exists()
        assert lock.read_text() == held
    elif item == "c":
        script(build, "verify_sd01_a.py")
        for held, reason in (
            ("424242\n", "pid 424242 not running"),
            ("not a pid\n", "no pid held"),
            ("", "no pid held"),
        ):
            write(lock, held)
            asked = []
            code, text = run_gate(root, alive=lambda pid: asked.append(pid) and False)
            assert code == 0
            assert f"[deltactl gate] stale lock {lock} ({reason}): taken over" in text
            assert asked == ([424242] if held.startswith("4") else [])
            assert not lock.exists()
        assert len(rows(build)) == 3
    elif item == "d":
        script(
            build,
            "verify_sd01_a.py",
            "print('held', open('.ai/reports/gate_runs/RUNNING').read().strip())\n",
        )
        assert f"held {os.getpid()}" in run_gate(root)[1].splitlines()
        assert not lock.exists()
    else:
        script(build, "verify_sd01_a.py", "open('ran', 'w')\n")
        subject(build, "subj-a")
        with pytest.raises(RuntimeError, match="subj-a-delta-1"):
            run_gate(root, running=lambda: ["subj-a-delta-1"])
        assert not (build / "ran").exists()
        assert not lock.parent.exists()


def test_case_42_a_failure_continues_an_interrupt_stops(root, build, monkeypatch):
    script(build, "verify_sd01_a.py", "raise SystemExit(1)\n")
    script(build, "verify_sd02_b.py")

    code, _ = run_gate(root, clock=clock(1))

    assert code == 1
    assert [cells(r)[3] for r in rows(build)] == ["exit 1", "exit 0"]

    monkeypatch.setattr(gate, "run_gate_script", lambda *args, **kwargs: None)
    code, text = run_gate(root, clock=clock(2))
    assert code == 130
    assert "verify_sd02_b.py: not run" in text.splitlines()
    assert len(rows(build)) == 3


def test_case_43_the_script_is_named_relative_to_the_build(
    root, build, tmp_path, monkeypatch
):
    script(build, "verify_sd01_x.py")
    spawned = []
    real = subprocess.Popen

    def spy(argv, **kwargs):
        spawned.append((argv, kwargs["cwd"]))
        return real(argv, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", spy)
    [only] = discover_gate_scripts(build)

    run_gate_script(only, build, tmp_path / "x.log", out=io.StringIO())

    assert spawned == [([sys.executable, "scripts/verify_sd01_x.py"], build)]


@pytest.mark.parametrize("token", [None, "login-token-value"])
def test_case_44_the_login_token_is_kept(build, tmp_path, monkeypatch, token):
    path = script(
        build,
        "verify_sd01_a.py",
        "import os\nprint(os.environ.get('CLAUDE_CODE_OAUTH_TOKEN'))\n",
    )
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_PID", "99")
    if token:
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", token)
    out, log = io.StringIO(), tmp_path / "x.log"

    run_gate_script(GateScript(path, 1, ""), build, log, out=out)

    banner = "[deltactl gate] calling-session variables stripped: CLAUDECODE, CLAUDE_PID"
    assert out.getvalue().splitlines() == [banner, str(token)]
    assert log.read_text().splitlines()[0] == banner


@pytest.mark.parametrize("item", list("abcdefgh"))
def test_case_45_headings_and_refusals_by_value(
    root, build, stubs_dir, tmp_path, monkeypatch, item
):
    path = script(build, "verify_sd01_a.py")
    out = io.StringIO()
    if item == "a":
        assert run_gate(root)[1].splitlines()[0] == "=== deltactl gate run: b1"
    elif item == "b":
        cmd_gate_status(root, "b1", out=out)
        assert out.getvalue().splitlines()[0] == "=== deltactl gate status: b1"
    elif item == "c":
        text = preflight(root, ready(build), stubs_dir)[1]
        assert text.splitlines()[0] == "=== deltactl gate preflight: b1"
    elif item == "d":
        init_repo(build)
        text = cleanup(root, Daemon(), stubs_dir, dry_run=True)[1]
        assert text.splitlines()[0] == "=== deltactl gate cleanup: b1 (dry run)"
    elif item == "e":
        subject(build, "subj2")
        with pytest.raises(RuntimeError) as refused:
            archive_subjects(build, "L", running=lambda: ["subj2-delta-1"])
        assert str(refused.value) == (
            "subject container subj2-delta-1 is running: nothing archived "
            "(stop it, or run deltactl gate cleanup)"
        )
    elif item == "f":

        def interrupt(*args, **kwargs):
            raise KeyboardInterrupt

        real = subprocess.Popen

        def popen(*args, **kwargs):
            child = real(*args, **kwargs)
            waits = [interrupt, child.wait]
            child.wait = lambda timeout=None: waits.pop(0)(timeout=timeout)
            return child

        monkeypatch.setattr(subprocess, "Popen", popen)
        only = GateScript(path, 1, "")
        assert run_gate_script(only, build, tmp_path / "x.log", out=out) is None
        line = "\n[deltactl gate] interrupted: verify_sd01_a.py did not finish\n"
        assert out.getvalue().endswith(line)
        assert (tmp_path / "x.log").read_text().endswith(line)
    elif item == "g":
        daemon = ready(build)
        foreign = root / "data" / "b2" / "data" / "s" / "modules"
        daemon.containers.append(ContainerMount("f", "running", str(foreign)))
        text = preflight(root, daemon, stubs_dir)[1]
        assert checks(text)["foreign subjects"][2] == (
            "the operator cleans them up from their own build "
            "(deltactl gate cleanup --build <that build>)"
        )
    else:
        daemon = ready(build).on(done(1, stderr="full"), "docker", "network", "create")
        text = preflight(root, daemon, stubs_dir)[1]
        assert checks(text)["networks"][2] == (
            "the operator runs deltactl reap, then deltactl reap --yes"
        )


@pytest.mark.parametrize("item", ["a", "b data", "b archive", "c"])
def test_case_46_a_host_direct_satellite(root, repo, stubs_dir, item):
    make_satellite(repo, "DeltaConsoleCore")
    stub = write(stubs_dir / "gate-stub-old", "x")

    def only_git(argv, **kwargs):
        assert argv[0] == "git", argv
        return subprocess.run(argv, **kwargs)

    if item == "a":
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "satellite")
        commit_file(repo, "fixtures/seed.json", "seed\n")
        staged = write(repo / "data" / "copy.json", "seed\n")
        _, text = cleanup(root, only_git, stubs_dir, dry_run=True)
        assert text.splitlines()[1] == HOST_DIRECT_LINE

        assert cleanup(root, only_git, stubs_dir)[0] == 0

        assert not stub.exists() and not staged.exists()
        assert "- subject containers remaining: not listed (a host-direct build)" in (
            record_of(repo).read_text().splitlines()
        )
    elif item.startswith("b"):
        subject(repo, "subj", "p1", run="run1" if item == "b archive" else "")
        daemon = Daemon().on(done(1, stderr="daemon down"), "docker", "ps", "-aq")
        with pytest.raises(RuntimeError, match="daemon down"):
            cleanup(root, daemon, stubs_dir)
        assert stub.exists()
    else:
        script(repo, "verify_delta_console_core.py")
        subject(repo, "gate-x")

        def running():
            raise RuntimeError("asked the daemon")

        assert run_gate(root, running=running, clock=clock(1))[0] == 0
        assert not (repo / "data" / "gate-x").exists()

        subject(repo, "subj", "p1")
        with pytest.raises(RuntimeError, match="asked the daemon"):
            run_gate(root, running=running, clock=clock(2))
        assert (repo / "data" / "subj").is_dir()


@pytest.mark.parametrize(
    ("value", "mode"), [("1", "operator"), ("0", "—"), ("", "—"), (None, "—")]
)
def test_case_47_the_mode_column(root, build, monkeypatch, value, mode):
    script(build, "verify_sd01_a.py")
    if value is not None:
        monkeypatch.setenv("DELTA_GATE_OPERATOR", value)

    run_gate(root)

    assert rows(build)[0].endswith(f"| {mode} |")


def test_case_48_operator_run_ended(build):
    stem, name = "SD_01_WebUi", "verify_sd_01_web_ui.py"
    assert operator_run_ended(build, stem) is None

    def row(start, duration, mode="operator", script_name=name, outcome="exit 0"):
        return (
            f"| {start} | `{script_name}` | 1 | {outcome} | {duration} | `l.log` | — "
            f"| `abc` | {mode} |\n"
        )

    index = build / ".ai" / "reports" / "gate_runs" / "RUNS.md"
    unreadable = [
        row("2026-05-01T00:00:00Z", "soon"),
        row("2026-05-01T00:00:00Z", "inf"),
        row("2026-05-01T00:00:00Z", "nan"),
        row("yesterday", "5.0s"),
    ]
    no_mode = f"| 2026-05-01T00:00:00Z | `{name}` | 1 | exit 0 | 5.0s | `l.log` | — |\n"
    write(
        index,
        FULL_HEADER
        + row("2026-06-01T00:00:00Z", "5.0s", mode="—")
        + no_mode
        + row("2026-05-01T00:00:00Z", "5.0s", script_name="verify_sd_01_web.py")
        + "".join(unreadable),
    )
    assert operator_run_ended(build, stem) is None

    newest = row("2026-03-01T00:00:00Z", "90.5s", outcome="interrupted")
    older = row("2026-02-01T00:00:00Z", "1.0s")
    later = [
        row("2026-04-01T00:00:00Z", duration)
        for duration in ("inf", "infs", "soon", "nans", "1e300s")
    ]
    write(index, FULL_HEADER + newest + older + "".join(later) + unreadable[3])
    ended = datetime(2026, 3, 1, tzinfo=timezone.utc) + timedelta(seconds=90.5)
    assert operator_run_ended(build, stem) == ended

    write(index, FULL_HEADER + row("2026-04-01T00:00:00Z", "1e300s"))
    assert operator_run_ended(build, stem) is None


def test_case_48_the_row_a_real_run_writes_is_read_back(root, build, monkeypatch):
    make_satellite(build, "SD_01_WebUi")
    script(build, "verify_sd_01_web_ui.py")
    monkeypatch.setenv("DELTA_GATE_OPERATOR", "1")

    assert run_gate(root, "SD_01_WebUi", clock=clock())[0] == 0

    began = clock()()
    ended = operator_run_ended(build, "SD_01_WebUi")
    assert ended is not None and began <= ended < began + timedelta(seconds=60)
