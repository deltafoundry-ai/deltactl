"""The workflow handlers `init`, `plan` and `run` (DeltaConsoleCore §4.3, §7.1 [Workflows]).

Every factory boundary is a stub: `run_script`, the preflights, `compose_up` and the installers
are replaced on `workflows`, and a real `subprocess.run` or child spawn fails the test at once.
"""

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from delta_console import framework, workflows
from delta_console.framework import SCRIPTS, FrameworkUnavailable
from delta_console.session import load_session, save_session
from delta_console.workflows import (
    cmd_init,
    cmd_plan,
    cmd_run,
    print_next,
    seed_target_env,
    source_template,
)

NAME = "b1"


# --------------------------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_live_boundary(monkeypatch):
    """No test reaches a real `poetry`, `docker` or other child: either call fails at once."""

    def refuse_run(*args, **kwargs):
        raise AssertionError(f"subprocess.run reached: {args!r}")

    async def refuse_spawn(*args, **kwargs):
        raise AssertionError(f"create_subprocess_exec reached: {args!r}")

    monkeypatch.setattr(subprocess, "run", refuse_run)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse_spawn)


@pytest.fixture(autouse=True)
def cwd(tmp_path, monkeypatch):
    """The operator's cwd: holds the session file, and is not the framework root."""
    path = tmp_path / "operator-cwd"
    path.mkdir()
    monkeypatch.chdir(path)
    return path


@pytest.fixture(autouse=True)
def no_reporter(monkeypatch):
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "fw-root"
    (path / "data").mkdir(parents=True)
    return path.resolve()


class Harness:
    """Stubs every boundary `workflows` calls, recording each call into one ordered list."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.events: list[tuple] = []
        self.flag = "--build"
        self.script_rc: dict[str, int] = {}
        self.script_lines: dict[str, list[str]] = {}
        self.up_rc = 0
        self.install_rc = 0
        self.venv_rc = 0
        self.init_makes_compose = True

    def target(self) -> Path:
        return self.root / "data" / NAME

    def preflight(self, root, key):
        self.events.append(("preflight", root, key))
        return root / SCRIPTS[key]

    def preflight_flag(self, root, key):
        self.events.append(("preflight_flag", root, key))
        return self.flag

    async def run_script(self, root, key, script_args, on_line):
        self.events.append(("run_script", root, key, list(script_args)))
        rc = self.script_rc.get(key, 0)
        if key == "init":
            # The factory's init.py makes the target directory; the console never does.
            self.target().mkdir(parents=True, exist_ok=True)
            if self.init_makes_compose:
                (self.target() / "docker-compose.yml").write_text("services: {}\n")
        for line in self.script_lines.get(key, []):
            on_line(line)
        return rc

    # The target's git (§4.5): stubbed here; tests/test_gitflow.py runs it on real repositories.

    def ensure_on_main_clean(self, project_dir):
        self.events.append(("ensure_on_main_clean", project_dir))

    def create_delta_branch(self, project_dir, project):
        self.events.append(("create_delta_branch", project_dir, project))
        return f"delta/stub-{project}"

    def planned_source(self, framework_root, project_dir, directive):
        return None

    def _git(self, project_dir, args):
        self.events.append(("git", project_dir, list(args)))
        return subprocess.CompletedProcess(["git", *args], 0, stdout="", stderr="")

    async def compose_up(self, target_dir, on_line):
        self.events.append(("compose_up", target_dir))
        return self.up_rc

    async def host_install(self, target_dir, on_line):
        self.events.append(("host_install", target_dir, (target_dir / ".env").is_file()))
        return self.install_rc

    async def venv_install(self, target_dir, on_line):
        self.events.append(("venv_install", target_dir, (target_dir / ".env").is_file()))
        return self.venv_rc

    def names(self) -> list[str]:
        return [event[0] for event in self.events]

    def script_args(self, key: str) -> list[str]:
        calls = [e[3] for e in self.events if e[0] == "run_script" and e[2] == key]
        assert len(calls) == 1, calls
        return calls[0]


@pytest.fixture
def harness(root, monkeypatch):
    h = Harness(root)
    for name in (
        "preflight",
        "preflight_flag",
        "run_script",
        "compose_up",
        "host_install",
        "venv_install",
        "ensure_on_main_clean",
        "create_delta_branch",
        "planned_source",
        "_git",
    ):
        monkeypatch.setattr(workflows, name, getattr(h, name))
    # M9's scope check (tested in `test_scope.py`) finds no seed commit in these builds.
    monkeypatch.setitem(workflows.cmd_plan.__kwdefaults__, "scope", lambda project_dir, planned: None)
    return h


@pytest.fixture
def build(root):
    """A planned containerised build `data/b1`, with its `docker-compose.yml`."""
    target = root / "data" / NAME
    target.mkdir()
    (target / "docker-compose.yml").write_text("services: {}\n")
    return target


@pytest.fixture
def host_build(root):
    """A planned host-direct build `data/b1`: no `docker-compose.yml`."""
    target = root / "data" / NAME
    target.mkdir()
    return target


class Reporter:
    def __init__(self):
        self.calls: list[tuple[Path, str]] = []

    def __call__(self, root, project):
        self.calls.append((root, project))
        return ["report-line-one", "report-line-two"]


def _scaffold(source: Path, *templates: str) -> Path:
    (source / "scaffold").mkdir(parents=True)
    for template in templates:
        (source / "scaffold" / template).mkdir()
    return source


# --------------------------------------------------------------------------------------------
# [Workflows] 1 — init: --no-runtime, the seed, the short-circuit
# --------------------------------------------------------------------------------------------


async def test_init_passes_no_runtime_and_nothing_else_by_default(harness, root):
    assert await cmd_init(NAME, root) == 0
    assert harness.script_args("init") == ["--name", NAME, "--no-runtime"]
    assert ("preflight", root, "init") in harness.events


async def test_init_seeds_target_env_on_exit_zero(harness, root):
    (root / ".env").write_text("API_KEY=secret-value\nHOST_PROJECT_ROOT=/old-root-a\nOTHER=2\n")
    assert await cmd_init(NAME, root) == 0
    target = (root / "data" / NAME).resolve()
    assert (root / "data" / NAME / ".env").read_text() == (
        f"API_KEY=secret-value\nHOST_PROJECT_ROOT={target}\nOTHER=2\n"
    )


async def test_init_nonzero_factory_exit_short_circuits_before_the_seed(harness, root):
    (root / ".env").write_text("API_KEY=secret-value\n")
    harness.script_rc["init"] = 5
    assert await cmd_init(NAME, root) == 5
    assert harness.target().is_dir()
    assert not (harness.target() / ".env").exists()
    assert "host_install" not in harness.names()
    assert "venv_install" not in harness.names()


# --------------------------------------------------------------------------------------------
# [Workflows] 2 — seed_target_env
# --------------------------------------------------------------------------------------------


def _target(root: Path) -> Path:
    target = root / "data" / NAME
    target.mkdir()
    return target


def test_seed_appends_when_framework_env_ends_in_a_newline(root):
    target = _target(root)
    (root / ".env").write_text("API_KEY=k1\n")
    assert seed_target_env(root, NAME) == target / ".env"
    assert (target / ".env").read_text() == f"API_KEY=k1\nHOST_PROJECT_ROOT={target.resolve()}\n"


def test_seed_appends_on_its_own_line_when_framework_env_lacks_a_final_newline(root):
    target = _target(root)
    (root / ".env").write_text("API_KEY=k1")
    seed_target_env(root, NAME)
    assert (target / ".env").read_text() == f"API_KEY=k1\nHOST_PROJECT_ROOT={target.resolve()}\n"


def test_seed_writes_a_minimal_env_when_framework_env_is_absent(root):
    target = _target(root)
    assert seed_target_env(root, NAME) == target / ".env"
    assert (target / ".env").read_text() == f"HOST_PROJECT_ROOT={target.resolve()}\n"


def test_seed_rewrites_every_host_project_root_line(root):
    target = _target(root)
    (root / ".env").write_text(
        "HOST_PROJECT_ROOT=/old-root-a\nAPI_KEY=k1\nHOST_PROJECT_ROOT=/old-root-b\n"
    )
    seed_target_env(root, NAME)
    line = f"HOST_PROJECT_ROOT={target.resolve()}"
    assert (target / ".env").read_text() == f"{line}\nAPI_KEY=k1\n{line}\n"


def test_seed_writes_a_backslashed_root_byte_for_byte(tmp_path):
    root = (tmp_path / r"fw\1-\\-\g<0>-root").resolve()
    target = root / "data" / NAME
    target.mkdir(parents=True)
    (root / ".env").write_text("API_KEY=k1\nHOST_PROJECT_ROOT=/old-root-a\n")
    seed_target_env(root, NAME)
    expected = f"HOST_PROJECT_ROOT={target.resolve()}"
    assert r"fw\1-\\-\g<0>-root" in expected
    assert (target / ".env").read_bytes() == f"API_KEY=k1\n{expected}\n".encode()


def test_seed_never_creates_the_target_directory(root):
    (root / ".env").write_text("API_KEY=k1\n")
    with pytest.raises(FileNotFoundError):
        seed_target_env(root, NAME)
    assert not (root / "data" / NAME).exists()


# --------------------------------------------------------------------------------------------
# [Workflows] 3 — plan captures the thread
# --------------------------------------------------------------------------------------------


async def test_plan_captures_the_thread_line_into_the_session(harness, root, capsys):
    harness.script_lines["plan"] = ["planning m1", "Thread: 0f1e2d3c-uuid-one  ", "done"]
    assert await cmd_plan(["directives/d1.md"], NAME, root) == 0
    session = load_session()
    assert session["thread"] == "0f1e2d3c-uuid-one"
    assert session["project"] == NAME
    assert session["directive"] == "directives/d1.md"
    out = capsys.readouterr().out
    assert "planning m1\n" in out and "done\n" in out


async def test_plan_later_thread_line_wins(harness, root):
    harness.script_lines["plan"] = ["Thread: uuid-first", "Thread: uuid-last"]
    await cmd_plan(["d.md"], NAME, root)
    assert load_session()["thread"] == "uuid-last"


async def test_plan_without_a_thread_line_writes_no_session(harness, root, cwd):
    save_session({"project": "kept-project", "thread": "kept-thread", "directive": "kept.md"})
    harness.script_lines["plan"] = ["no thread here", "Threads: not-a-thread"]
    await cmd_plan(["d.md"], NAME, root)
    assert json.loads((cwd / ".delta" / "session.json").read_text())["thread"] == "kept-thread"


# --------------------------------------------------------------------------------------------
# [Workflows] 4 — run's ordering and its thread
# --------------------------------------------------------------------------------------------


async def test_run_preflight_then_compose_up_then_foreman(harness, root, build):
    assert await cmd_run(NAME, "t-1", root) == 0
    assert harness.events == [
        ("preflight_flag", root, "foreman"),
        ("compose_up", root / "data" / NAME),
        ("run_script", root, "foreman", ["--thread", "t-1", "--build", NAME]),
    ]


async def test_run_returns_compose_up_failure_without_the_foreman(harness, root, build):
    harness.up_rc = 17
    assert await cmd_run(NAME, "t-1", root) == 17
    assert "run_script" not in harness.names()


async def test_run_with_no_thread_and_empty_session_raises(harness, root, build):
    with pytest.raises(ValueError, match="no thread"):
        await cmd_run(NAME, None, root)
    assert harness.events == []


async def test_run_takes_the_session_thread_when_none_is_given(harness, root, build):
    save_session({"project": NAME, "thread": "session-thread", "directive": "d.md"})
    await cmd_run(NAME, None, root)
    assert harness.script_args("foreman")[:2] == ["--thread", "session-thread"]


async def test_run_given_thread_wins_over_the_session(harness, root, build):
    save_session({"project": NAME, "thread": "session-thread", "directive": "d.md"})
    await cmd_run(NAME, "given-thread", root)
    assert harness.script_args("foreman")[:2] == ["--thread", "given-thread"]


async def test_run_with_no_project_raises(harness, root):
    with pytest.raises(ValueError, match="no project"):
        await cmd_run(None, "t-1", root)
    assert harness.events == []


# --------------------------------------------------------------------------------------------
# [Workflows] 5 — Phase-1 routing passthrough
# --------------------------------------------------------------------------------------------


async def test_run_forwards_phase1_model(harness, root, build):
    await cmd_run(NAME, "t-1", root, phase1_model="claude-sonnet-5-5")
    assert harness.script_args("foreman") == [
        "--thread", "t-1", "--build", NAME, "--phase1-model", "claude-sonnet-5-5",
    ]


async def test_run_forwards_phase1_model_map(harness, root, build):
    await cmd_run(NAME, "t-1", root, phase1_model_map="maps/routing.json")
    assert harness.script_args("foreman") == [
        "--thread", "t-1", "--build", NAME, "--phase1-model-map", "maps/routing.json",
    ]


async def test_run_forwards_both_phase1_routing_flags(harness, root, build):
    await cmd_run(
        NAME, "t-1", root, phase1_model="claude-haiku-5-5", phase1_model_map="maps/routing.json"
    )
    args = harness.script_args("foreman")
    assert args[args.index("--phase1-model") + 1] == "claude-haiku-5-5"
    assert args[args.index("--phase1-model-map") + 1] == "maps/routing.json"


async def test_run_unrouted_forwards_neither_phase1_flag(harness, root, build):
    await cmd_run(NAME, "t-1", root)
    args = harness.script_args("foreman")
    assert "--phase1-model" not in args
    assert "--phase1-model-map" not in args
    assert args == ["--thread", "t-1", "--build", NAME]


async def test_run_forwards_the_run_wide_model(harness, root, build):
    await cmd_run(NAME, "t-1", root, model="claude-opus-5-5")
    assert harness.script_args("foreman") == [
        "--thread", "t-1", "--build", NAME, "--model", "claude-opus-5-5",
    ]


# --------------------------------------------------------------------------------------------
# [Workflows] 6 — the host install and the next step
# --------------------------------------------------------------------------------------------


async def test_init_awaits_host_install_on_the_target_after_the_seed(harness, root, capsys):
    assert await cmd_init(NAME, root) == 0
    assert ("host_install", root / "data" / NAME, True) in harness.events
    assert "venv_install" not in harness.names()
    out = capsys.readouterr().out
    assert "Next: deltactl plan" in out
    assert str(root / "data" / NAME / ".env") in out


async def test_init_host_install_not_awaited_after_a_factory_failure(harness, root):
    harness.script_rc["init"] = 1
    await cmd_init(NAME, root)
    assert "host_install" not in harness.names()


async def test_init_failed_host_install_returns_its_code_without_next(harness, root, capsys):
    harness.install_rc = 7
    assert await cmd_init(NAME, root) == 7
    out = capsys.readouterr().out
    assert "[FAILED] poetry install exited 7" in out
    assert "poetry install" in out.split("[FAILED] poetry install exited 7", 1)[1]
    assert "Next: deltactl plan" not in out


# --------------------------------------------------------------------------------------------
# [Workflows] 7 — the source and its template
# --------------------------------------------------------------------------------------------


async def test_init_forwards_source_and_named_template(harness, root, tmp_path):
    source = _scaffold(tmp_path / "src-checkout", "alpha", "beta")
    await cmd_init(NAME, root, source=str(source), template="beta")
    assert harness.script_args("init") == [
        "--name", NAME, "--no-runtime", "--source", str(source.resolve()), "--template", "beta",
    ]


async def test_init_source_without_template_forwards_its_only_template(harness, root, tmp_path):
    source = _scaffold(tmp_path / "src-checkout", "only-one")
    await cmd_init(NAME, root, source=str(source))
    assert harness.script_args("init") == [
        "--name", NAME, "--no-runtime", "--source", str(source.resolve()), "--template", "only-one",
    ]


async def test_init_relative_source_is_made_absolute_against_the_cwd(harness, root, cwd):
    _scaffold(cwd / "rel-src", "from-cwd")
    _scaffold(root / "rel-src", "from-root-a", "from-root-b")
    await cmd_init(NAME, root, source="rel-src")
    assert harness.script_args("init") == [
        "--name", NAME, "--no-runtime",
        "--source", str((cwd / "rel-src").resolve()), "--template", "from-cwd",
    ]


async def test_init_refuses_a_source_with_no_template(harness, root, tmp_path):
    source = _scaffold(tmp_path / "src-checkout").resolve()
    with pytest.raises(ValueError) as exc:
        await cmd_init(NAME, root, source=str(source))
    assert str(exc.value) == (
        f"{source} holds 0 templates under scaffold/ (none): name one with --template"
    )
    assert harness.events == []


async def test_init_refuses_a_source_with_two_templates(harness, root, tmp_path):
    source = _scaffold(tmp_path / "src-checkout", "zeta", "alpha").resolve()
    with pytest.raises(ValueError) as exc:
        await cmd_init(NAME, root, source=str(source))
    assert str(exc.value) == (
        f"{source} holds 2 templates under scaffold/ (alpha, zeta): name one with --template"
    )
    assert harness.events == []


async def test_init_refuses_a_named_template_the_source_lacks(harness, root, tmp_path):
    source = _scaffold(tmp_path / "src-checkout", "zeta", "alpha").resolve()
    with pytest.raises(ValueError) as exc:
        await cmd_init(NAME, root, source=str(source), template="missing")
    assert str(exc.value) == (
        f"{source}/scaffold/missing does not exist: init.py would make a bare project "
        f"(templates in {source}/scaffold: alpha, zeta)"
    )
    assert harness.events == []


async def test_init_template_without_source_is_forwarded_unchecked(harness, root, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("source_template called")

    monkeypatch.setattr(workflows, "source_template", refuse)
    await cmd_init(NAME, root, template="t")
    assert harness.script_args("init") == ["--name", NAME, "--no-runtime", "--template", "t"]


def test_source_template_with_no_scaffold_directory_names_none(tmp_path):
    with pytest.raises(ValueError) as exc:
        source_template(tmp_path / "bare-src", "t")
    src = tmp_path / "bare-src"
    assert str(exc.value) == (
        f"{src}/scaffold/t does not exist: init.py would make a bare project "
        f"(templates in {src}/scaffold: none)"
    )


def test_source_template_ignores_plain_files(tmp_path):
    source = _scaffold(tmp_path / "src-checkout", "only-dir")
    (source / "scaffold" / "README.md").write_text("not a template\n")
    assert source_template(source) == "only-dir"


# --------------------------------------------------------------------------------------------
# [Workflows] 8 — a host-direct target
# --------------------------------------------------------------------------------------------


async def test_init_host_direct_target_awaits_venv_install(harness, root, capsys):
    harness.init_makes_compose = False
    assert await cmd_init(NAME, root) == 0
    assert ("venv_install", root / "data" / NAME, True) in harness.events
    assert "host_install" not in harness.names()
    assert "Next: deltactl plan" in capsys.readouterr().out


async def test_init_host_direct_failed_venv_install(harness, root, capsys):
    harness.init_makes_compose = False
    harness.venv_rc = 4
    assert await cmd_init(NAME, root) == 4
    out = capsys.readouterr().out
    assert "[FAILED] venv install exited 4" in out
    assert "python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'" in out
    assert "Next: deltactl plan" not in out


async def test_run_host_direct_starts_the_foreman_without_compose_up(
    harness, root, host_build, capsys
):
    assert await cmd_run(NAME, "t-1", root) == 0
    assert "compose_up" not in harness.names()
    assert harness.script_args("foreman") == ["--thread", "t-1", "--build", NAME]
    assert (
        f"{host_build} has no docker-compose.yml: a host-direct build, no container to start"
        in capsys.readouterr().out
    )


# --------------------------------------------------------------------------------------------
# [Workflows] 10 — the build flag, from one real probe each
# --------------------------------------------------------------------------------------------


HELP_BUILD = "usage: x.py [-h] [--build BUILD]\n\noptions:\n  -h, --help     show help\n  --build BUILD  the build\n"
HELP_PROJECT = "usage: x.py [-h] [--project P]\n\noptions:\n  -h, --help     show help\n  --project P    the project\n"


@pytest.fixture
def probe(root, monkeypatch, harness):
    """The real `preflight_flag` over a stubbed `--help` run; records each probe."""
    for key in ("plan", "foreman"):
        script = root / SCRIPTS[key]
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("# factory script stand-in\n")
    monkeypatch.setattr(workflows, "preflight_flag", framework.preflight_flag)
    calls: list[list[str]] = []
    state = {"help": HELP_BUILD}

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout=state["help"].encode(), stderr=b"")

    monkeypatch.setattr(framework.subprocess, "run", fake_run)
    return calls, state


@pytest.mark.parametrize("help_text,flag", [(HELP_BUILD, "--build"), (HELP_PROJECT, "--project")])
async def test_plan_passes_the_probed_build_flag(harness, root, probe, help_text, flag):
    calls, state = probe
    state["help"] = help_text
    await cmd_plan(["d.md"], NAME, root)
    assert harness.script_args("plan") == ["--directive", "d.md", flag, NAME]
    assert [c[-1] for c in calls] == ["--help"]
    assert calls[0][-2] == str(root / SCRIPTS["plan"])


@pytest.mark.parametrize("help_text,flag", [(HELP_BUILD, "--build"), (HELP_PROJECT, "--project")])
async def test_run_passes_the_probed_build_flag(harness, root, build, probe, help_text, flag):
    calls, state = probe
    state["help"] = help_text
    await cmd_run(NAME, "t-1", root, model="m")
    assert harness.script_args("foreman") == ["--thread", "t-1", flag, NAME, "--model", "m"]
    assert len(calls) == 1
    assert calls[0][-2] == str(root / SCRIPTS["foreman"])


# --------------------------------------------------------------------------------------------
# §4.3 REQUIRED 4 — effort passthrough
# --------------------------------------------------------------------------------------------


async def test_run_forwards_both_effort_flags_when_set(harness, root, build):
    await cmd_run(NAME, "t-1", root, effort="high", phase1_effort="medium")
    assert harness.script_args("foreman") == [
        "--thread", "t-1", "--build", NAME, "--effort", "high", "--phase1-effort", "medium",
    ]


async def test_run_forwards_neither_effort_flag_when_absent(harness, root, build):
    await cmd_run(NAME, "t-1", root, model="m")
    args = harness.script_args("foreman")
    assert "--effort" not in args
    assert "--phase1-effort" not in args


# --------------------------------------------------------------------------------------------
# §4.3 REQUIRED 5 — an unavailable framework
# --------------------------------------------------------------------------------------------


async def test_run_preflight_failure_propagates_before_any_bring_up(
    harness, root, build, probe, monkeypatch
):
    def failing_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, stdout=b"", stderr=b"boom\n")

    monkeypatch.setattr(framework.subprocess, "run", failing_run)
    with pytest.raises(FrameworkUnavailable):
        await cmd_run(NAME, "t-1", root)
    assert "compose_up" not in harness.names()
    assert "run_script" not in harness.names()


# --------------------------------------------------------------------------------------------
# §4.3 REQUIRED 6 — the next-step reporter
# --------------------------------------------------------------------------------------------


async def test_plan_prints_the_reporter_lines_in_place_of_the_fixed_next(
    harness, root, monkeypatch, capsys
):
    reporter = Reporter()
    monkeypatch.setattr(workflows, "NEXT_REPORT", reporter)
    assert await cmd_plan(["d.md"], NAME, root) == 0
    out = capsys.readouterr().out
    assert out.endswith("report-line-one\nreport-line-two\n")
    assert "Next: deltactl run" not in out
    assert reporter.calls == [(root, NAME)]


async def test_plan_with_no_reporter_prints_the_fixed_next(harness, root, capsys):
    assert await cmd_plan(["d.md"], NAME, root) == 0
    assert capsys.readouterr().out.endswith(f"Next: deltactl run --build {NAME}\n")


async def test_plan_failure_prints_no_next_step(harness, root, monkeypatch, capsys):
    reporter = Reporter()
    monkeypatch.setattr(workflows, "NEXT_REPORT", reporter)
    harness.script_rc["plan"] = 1
    assert await cmd_plan(["d.md"], NAME, root) == 1
    out = capsys.readouterr().out
    assert "report-line-one" not in out
    assert "Next: deltactl run" not in out
    assert reporter.calls == []


@pytest.mark.parametrize("rc", [0, 2])
async def test_run_prints_the_report_after_foreman_exit(harness, root, build, monkeypatch, capsys, rc):
    reporter = Reporter()
    monkeypatch.setattr(workflows, "NEXT_REPORT", reporter)
    harness.script_rc["foreman"] = rc
    assert await cmd_run(NAME, "t-1", root) == rc
    assert capsys.readouterr().out.endswith("report-line-one\nreport-line-two\n")
    assert reporter.calls == [(root, NAME)]


async def test_run_prints_no_report_after_foreman_exit_one(harness, root, build, monkeypatch, capsys):
    reporter = Reporter()
    monkeypatch.setattr(workflows, "NEXT_REPORT", reporter)
    harness.script_rc["foreman"] = 1
    assert await cmd_run(NAME, "t-1", root) == 1
    assert "report-line-one" not in capsys.readouterr().out
    assert reporter.calls == []


async def test_run_with_no_reporter_prints_no_report(harness, root, build, capsys):
    harness.script_lines["foreman"] = ["foreman-last-line"]
    assert await cmd_run(NAME, "t-1", root) == 0
    assert capsys.readouterr().out.endswith("foreman-last-line\n")


def test_print_next_with_no_reporter_prints_nothing(root, capsys):
    print_next(root, NAME)
    assert capsys.readouterr().out == ""


def test_print_next_prints_each_reporter_line(root, monkeypatch, capsys):
    monkeypatch.setattr(workflows, "NEXT_REPORT", Reporter())
    print_next(root, NAME)
    assert capsys.readouterr().out == "report-line-one\nreport-line-two\n"
