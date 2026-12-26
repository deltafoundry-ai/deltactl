"""The workflow commands `init`, `plan` and `run`, over stubbed framework boundaries."""

import asyncio
from pathlib import Path

import pytest

from delta_console import workflows
from delta_console.framework import FrameworkUnavailable
from delta_console.session import load_session, save_session, update_session
from tests.gitrepo import init_repo


@pytest.fixture(autouse=True)
def _session_and_hook(monkeypatch, tmp_path_factory):
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)


class Boundary:
    """One spy over every boundary workflows calls; `calls` holds them in order."""

    def __init__(self, monkeypatch, *, script_rc=None, up_rc=0, install_rc=0, venv_rc=0,
                 flag="--build", script_lines=()):
        self.calls: list[tuple] = []
        self.script_rc = script_rc or {}
        self.up_rc, self.install_rc, self.venv_rc = up_rc, install_rc, venv_rc
        self.flag = flag
        self.script_lines = list(script_lines)
        self.env_at_install: bool | None = None

        def preflight(root, key):
            self.calls.append(("preflight", key))
            return Path(root) / "script.py"

        def preflight_flag(root, key):
            self.calls.append(("preflight_flag", key))
            return self.flag

        async def run_script(root, key, args, on_line):
            self.calls.append(("run_script", key, list(args)))
            if key == "plan":
                # The planner's own work: a file in the build, for the plan commit to hold.
                (Path(root) / "data" / args[3] / "planned.txt").write_text("planned")
            for line in self.script_lines:
                on_line(line)
            return self.script_rc.get(key, 0)

        async def compose_up(target, on_line):
            self.calls.append(("compose_up", Path(target)))
            return self.up_rc

        async def host_install(target, on_line):
            self.calls.append(("host_install", Path(target)))
            self.env_at_install = (Path(target) / ".env").is_file()
            return self.install_rc

        async def venv_install(target, on_line):
            self.calls.append(("venv_install", Path(target)))
            self.env_at_install = (Path(target) / ".env").is_file()
            return self.venv_rc

        monkeypatch.setattr(workflows, "preflight", preflight)
        monkeypatch.setattr(workflows, "preflight_flag", preflight_flag)
        monkeypatch.setattr(workflows, "run_script", run_script)
        monkeypatch.setattr(workflows, "compose_up", compose_up)
        monkeypatch.setattr(workflows, "host_install", host_install)
        monkeypatch.setattr(workflows, "venv_install", venv_install)

    def names(self):
        return [c[0] for c in self.calls]

    def script_args(self, key):
        return [c[2] for c in self.calls if c[0] == "run_script" and c[1] == key][0]


def make_root(tmp_path, build="b1", compose=True):
    root = tmp_path / "root"
    target = root / "data" / build
    target.mkdir(parents=True)
    if compose:
        (target / "docker-compose.yml").write_text("services: {}\n")
    return root


def plan_root(tmp_path, build="b1"):
    """A root whose build is its own committed git repository, with a directive `d.md`."""
    root = make_root(tmp_path, build, compose=False)
    (root / "d.md").write_text("d")
    init_repo(root / "data" / build)
    return root


def make_source(tmp_path, templates=("a",), files=()):
    source = tmp_path / "source"
    (source / "scaffold").mkdir(parents=True)
    for t in templates:
        (source / "scaffold" / t).mkdir()
    for f in files:
        (source / "scaffold" / f).write_text("x")
    return source


def run(coro):
    return asyncio.run(coro)


# --- print_next / NEXT_REPORT --------------------------------------------------------------------


def test_print_next_none_prints_nothing(capsys, tmp_path):
    workflows.print_next(tmp_path, "b")
    assert capsys.readouterr().out == ""


def test_print_next_prints_each_line(monkeypatch, capsys, tmp_path):
    seen = []
    monkeypatch.setattr(workflows, "NEXT_REPORT", lambda root, p: seen.append((root, p)) or ["l1", "l2"])
    workflows.print_next(tmp_path, "b")
    assert capsys.readouterr().out == "l1\nl2\n"
    assert seen == [(tmp_path, "b")]


# --- seed_target_env (Workflows 1, 2) ------------------------------------------------------------


def test_workflows_2_missing_framework_env_writes_minimal(tmp_path):
    root = make_root(tmp_path)
    path = workflows.seed_target_env(root, "b1")
    assert path == (root / "data" / "b1" / ".env").resolve()
    assert path.read_text() == f"HOST_PROJECT_ROOT={root}/data/b1\n"


def test_workflows_2_appends_on_own_line_when_file_ends_in_newline(tmp_path):
    root = make_root(tmp_path)
    (root / ".env").write_text("SECRET=1\n")
    workflows.seed_target_env(root, "b1")
    assert (root / "data" / "b1" / ".env").read_text() == f"SECRET=1\nHOST_PROJECT_ROOT={root}/data/b1\n"


def test_workflows_2_appends_on_own_line_when_file_lacks_trailing_newline(tmp_path):
    root = make_root(tmp_path)
    (root / ".env").write_text("SECRET=1")
    workflows.seed_target_env(root, "b1")
    assert (root / "data" / "b1" / ".env").read_text() == f"SECRET=1\nHOST_PROJECT_ROOT={root}/data/b1\n"


def test_workflows_1_rewrites_every_host_project_root_line_keeping_secrets(tmp_path):
    root = make_root(tmp_path)
    (root / ".env").write_text(
        "A=1\nHOST_PROJECT_ROOT=/inherited-one\nB=2\nHOST_PROJECT_ROOT=/inherited-two\nC=3\n"
    )
    workflows.seed_target_env(root, "b1")
    text = (root / "data" / "b1" / ".env").read_text()
    assert text == (
        f"A=1\nHOST_PROJECT_ROOT={root}/data/b1\nB=2\nHOST_PROJECT_ROOT={root}/data/b1\nC=3\n"
    )
    assert "/inherited-one" not in text and "/inherited-two" not in text


@pytest.mark.parametrize("segment", ["a\\1b", "a\\\\b", "a\\gb", "a\\g<0>b"])
@pytest.mark.parametrize("framework_env", [None, "HOST_PROJECT_ROOT=/old-root\n", "X=1\n"])
def test_workflows_2_backslashes_in_root_are_written_byte_for_byte(tmp_path, segment, framework_env):
    root = tmp_path / segment
    (root / "data" / "b1").mkdir(parents=True)
    if framework_env is not None:
        (root / ".env").write_text(framework_env)
    workflows.seed_target_env(root, "b1")
    text = (root / "data" / "b1" / ".env").read_text()
    assert f"HOST_PROJECT_ROOT={root}/data/b1\n" in text


def test_seed_does_not_create_the_target_directory(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with pytest.raises(FileNotFoundError):
        workflows.seed_target_env(root, "nope")
    assert not (root / "data" / "nope").exists()


# --- init (Workflows 1, 6, 7, 8, 13) -------------------------------------------------------------


def test_workflows_1_init_passes_no_runtime_and_seeds_after_exit_zero(monkeypatch, tmp_path, capsys):
    root = make_root(tmp_path)
    (root / ".env").write_text("SECRET=1\nHOST_PROJECT_ROOT=/old-root\n")
    spy = Boundary(monkeypatch)
    assert run(workflows.cmd_init("b1", root)) == 0
    assert spy.calls[:2] == [
        ("preflight", "init"),
        ("run_script", "init", ["--name", "b1", "--no-runtime"]),
    ]
    text = (root / "data" / "b1" / ".env").read_text()
    assert text == f"SECRET=1\nHOST_PROJECT_ROOT={root}/data/b1\n"
    assert str((root / "data" / "b1" / ".env").resolve()) in capsys.readouterr().out


def test_workflows_1_nonzero_factory_exit_short_circuits_before_seed_and_install(monkeypatch, tmp_path):
    root = make_root(tmp_path)
    spy = Boundary(monkeypatch, script_rc={"init": 7})
    assert run(workflows.cmd_init("b1", root)) == 7
    assert not (root / "data" / "b1" / ".env").exists()
    assert spy.names() == ["preflight", "run_script"]


def test_workflows_6_host_install_runs_after_seed_and_next_hint_follows(monkeypatch, tmp_path, capsys):
    root = make_root(tmp_path)
    spy = Boundary(monkeypatch)
    assert run(workflows.cmd_init("b1", root)) == 0
    assert spy.names() == ["preflight", "run_script", "host_install"]
    assert spy.calls[-1] == ("host_install", root / "data" / "b1")
    assert spy.env_at_install is True
    assert capsys.readouterr().out.rstrip().endswith("Next: deltactl plan")


def test_workflows_6_failed_install_is_returned_without_next(monkeypatch, tmp_path, capsys):
    root = make_root(tmp_path)
    Boundary(monkeypatch, install_rc=5)
    assert run(workflows.cmd_init("b1", root)) == 5
    out = capsys.readouterr().out
    assert "[FAILED] poetry install exited 5" in out
    assert "Next: deltactl plan" not in out


def test_workflows_8_host_direct_init_uses_venv_install(monkeypatch, tmp_path, capsys):
    root = make_root(tmp_path, compose=False)
    spy = Boundary(monkeypatch)
    assert run(workflows.cmd_init("b1", root)) == 0
    assert "venv_install" in spy.names() and "host_install" not in spy.names()
    assert spy.env_at_install is True
    assert "Next: deltactl plan" in capsys.readouterr().out


def test_workflows_8_failed_venv_install_prints_remedy_and_no_next(monkeypatch, tmp_path, capsys):
    root = make_root(tmp_path, compose=False)
    Boundary(monkeypatch, venv_rc=4)
    assert run(workflows.cmd_init("b1", root)) == 4
    out = capsys.readouterr().out
    assert (
        "[FAILED] venv install exited 4\n"
        "Remedy: python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'"
    ) in out
    assert "Next: deltactl plan" not in out


def test_workflows_7_no_source_no_template_forwards_neither(monkeypatch, tmp_path):
    root = make_root(tmp_path)
    spy = Boundary(monkeypatch)
    run(workflows.cmd_init("b1", root))
    args = spy.script_args("init")
    assert "--source" not in args and "--template" not in args


def test_workflows_7_source_with_one_template_forwards_it(monkeypatch, tmp_path):
    root = make_root(tmp_path)
    source = make_source(tmp_path, ("a",))
    spy = Boundary(monkeypatch)
    run(workflows.cmd_init("b1", root, source=str(source)))
    assert spy.script_args("init") == [
        "--name", "b1", "--no-runtime", "--source", str(source.resolve()), "--template", "a",
    ]


def test_workflows_7_source_with_named_template(monkeypatch, tmp_path):
    root = make_root(tmp_path)
    source = make_source(tmp_path, ("a", "b"))
    spy = Boundary(monkeypatch)
    run(workflows.cmd_init("b1", root, source=str(source), template="b"))
    assert spy.script_args("init")[-4:] == ["--source", str(source.resolve()), "--template", "b"]


def test_workflows_7_relative_source_resolves_against_cwd_not_root(monkeypatch, tmp_path):
    root = make_root(tmp_path)
    (root / "rel-src" / "scaffold" / "decoy").mkdir(parents=True)
    cwd = tmp_path / "elsewhere"
    source = cwd / "rel-src"
    (source / "scaffold" / "a").mkdir(parents=True)
    monkeypatch.chdir(cwd)
    spy = Boundary(monkeypatch)
    run(workflows.cmd_init("b1", root, source="rel-src"))
    args = spy.script_args("init")
    assert args[args.index("--source") + 1] == str(source.resolve())
    assert args[args.index("--template") + 1] == "a"


def test_workflows_7_template_without_source_is_unchecked(monkeypatch, tmp_path):
    root = make_root(tmp_path)
    spy = Boundary(monkeypatch)

    def boom(*a, **k):
        raise AssertionError("source_template must not be called")

    monkeypatch.setattr(workflows, "source_template", boom)
    run(workflows.cmd_init("b1", root, template="t"))
    assert spy.script_args("init") == ["--name", "b1", "--no-runtime", "--template", "t"]


def _refused(monkeypatch, tmp_path, source, template, match):
    root = make_root(tmp_path)
    spy = Boundary(monkeypatch)
    with pytest.raises(ValueError) as info:
        run(workflows.cmd_init("b1", root, source=str(source), template=template))
    assert spy.calls == []
    assert match in str(info.value)
    return str(info.value)


def test_workflows_7_refuses_a_source_with_no_template(monkeypatch, tmp_path):
    source = make_source(tmp_path, ())
    msg = _refused(monkeypatch, tmp_path, source, None, "holds 0 templates under scaffold/ (none)")
    assert msg.endswith(": name one with --template")


def test_workflows_7_refuses_a_source_with_two_templates(monkeypatch, tmp_path):
    source = make_source(tmp_path, ("a", "b"))
    _refused(monkeypatch, tmp_path, source, None, "holds 2 templates under scaffold/ (a, b)")


def test_workflows_7_refuses_a_template_the_source_lacks(monkeypatch, tmp_path):
    source = make_source(tmp_path, ("a",))
    _refused(
        monkeypatch, tmp_path, source, "zz",
        f"{source.resolve()}/scaffold/zz does not exist: init.py would make a bare project",
    )


def test_workflows_7_refuses_a_template_that_is_a_plain_file(monkeypatch, tmp_path):
    source = make_source(tmp_path, ("a",), files=("file",))
    msg = _refused(monkeypatch, tmp_path, source, "file", f"{source.resolve()}/scaffold/file does not exist")
    assert f"(templates in {source.resolve()}/scaffold: a)" in msg


def test_workflows_7_source_template_with_no_scaffold_dir(tmp_path):
    with pytest.raises(ValueError, match="holds 0 templates"):
        workflows.source_template(tmp_path)


def test_workflows_13_framework_root_and_symlink_are_refused(monkeypatch, tmp_path):
    root = make_root(tmp_path)
    link = tmp_path / "link-to-root"
    link.symlink_to(root)
    for source in (root, link):
        spy = Boundary(monkeypatch)
        with pytest.raises(ValueError) as info:
            run(workflows.cmd_init("b1", root, source=str(source)))
        assert str(info.value) == (
            f"{root.resolve()} is the framework root: a framework build takes no --source; omit it"
        )
        assert spy.calls == []


# --- plan (Workflows 3, 10) ----------------------------------------------------------------------


def test_workflows_3_plan_captures_thread_into_session(monkeypatch, tmp_path):
    root = plan_root(tmp_path)
    Boundary(monkeypatch, script_lines=["noise", "Thread: abc-123"])
    assert run(workflows.cmd_plan(["d.md"], "b1", root)) == 0
    assert load_session() == {"project": "b1", "thread": "abc-123", "directive": "d.md"}


def test_workflows_3_unanchored_thread_lines_are_ignored(monkeypatch, tmp_path):
    root = plan_root(tmp_path)
    Boundary(monkeypatch, script_lines=["  Thread: x", "the Thread: y", "Thread:z"])
    run(workflows.cmd_plan(["d.md"], "b1", root))
    assert load_session()["thread"] is None


def test_workflows_3_a_later_thread_line_wins(monkeypatch, tmp_path):
    root = plan_root(tmp_path)
    update_session(project="b1", thread="old")
    Boundary(monkeypatch, script_lines=["Thread: new"])
    run(workflows.cmd_plan(["d.md"], "b1", root))
    assert load_session()["thread"] == "new"


@pytest.mark.parametrize("flag", ["--build", "--project"])
def test_workflows_10_plan_uses_the_probed_flag(monkeypatch, tmp_path, flag):
    root = plan_root(tmp_path)
    spy = Boundary(monkeypatch, flag=flag)
    run(workflows.cmd_plan(["d.md"], "b1", root))
    assert spy.script_args("plan") == ["--directive", "d.md", flag, "b1"]
    assert spy.names() == ["preflight_flag", "run_script"]


@pytest.mark.parametrize("flag", ["--build", "--project"])
def test_workflows_10_run_uses_the_probed_flag(monkeypatch, tmp_path, flag):
    root = plan_root(tmp_path)
    spy = Boundary(monkeypatch, flag=flag)
    run(workflows.cmd_run("b1", "t1", root))
    assert spy.script_args("foreman") == ["--thread", "t1", flag, "b1"]


def test_plan_nonzero_exit_returns_it_with_no_next(monkeypatch, tmp_path, capsys):
    root = plan_root(tmp_path)
    Boundary(monkeypatch, script_rc={"plan": 3})
    assert run(workflows.cmd_plan(["d.md"], "b1", root)) == 3
    assert "Next:" not in capsys.readouterr().out


def test_plan_next_is_the_fixed_command_when_no_reporter(monkeypatch, tmp_path, capsys):
    root = plan_root(tmp_path)
    Boundary(monkeypatch)
    run(workflows.cmd_plan(["d.md"], "b1", root))
    assert capsys.readouterr().out.splitlines()[-1] == "Next: deltactl run --build b1"


def test_plan_next_is_the_reporter_when_set(monkeypatch, tmp_path, capsys):
    root = plan_root(tmp_path)
    Boundary(monkeypatch)
    monkeypatch.setattr(workflows, "NEXT_REPORT", lambda r, p: [f"report for {p}"])
    run(workflows.cmd_plan(["d.md"], "b1", root))
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == "report for b1"
    assert "Next: deltactl run" not in out


# --- run (Workflows 4, 5, 8, 14; Run 4, 5, 6) ----------------------------------------------------


def test_workflows_4_call_order_and_compose_up_target(monkeypatch, tmp_path):
    root = make_root(tmp_path)
    spy = Boundary(monkeypatch)
    assert run(workflows.cmd_run("b1", "t1", root)) == 0
    assert spy.names() == ["preflight_flag", "compose_up", "run_script"]
    assert spy.calls[1] == ("compose_up", root / "data" / "b1")
    assert spy.calls[0] == ("preflight_flag", "foreman")


def test_workflows_4_nonzero_compose_up_returns_without_foreman(monkeypatch, tmp_path):
    root = make_root(tmp_path)
    spy = Boundary(monkeypatch, up_rc=9)
    assert run(workflows.cmd_run("b1", "t1", root)) == 9
    assert "run_script" not in spy.names()


def test_workflows_4_no_thread_and_empty_session_raises(monkeypatch, tmp_path):
    root = make_root(tmp_path)
    spy = Boundary(monkeypatch)
    with pytest.raises(ValueError, match="no thread recorded for b1"):
        run(workflows.cmd_run("b1", None, root))
    assert spy.calls == []


def test_workflows_4_session_lends_thread_and_arg_beats_it(monkeypatch, tmp_path):
    root = make_root(tmp_path)
    update_session(project="b1", thread="from-session")
    spy = Boundary(monkeypatch)
    run(workflows.cmd_run("b1", None, root))
    assert spy.script_args("foreman")[:2] == ["--thread", "from-session"]
    spy2 = Boundary(monkeypatch)
    run(workflows.cmd_run("b1", "from-arg", root))
    assert spy2.script_args("foreman")[:2] == ["--thread", "from-arg"]


def test_run_without_a_name_raises(monkeypatch, tmp_path):
    spy = Boundary(monkeypatch)
    with pytest.raises(ValueError):
        run(workflows.cmd_run(None, "t", make_root(tmp_path)))
    assert spy.calls == []


@pytest.mark.parametrize(
    "session",
    [
        {"project": "other", "thread": "someone-elses"},
        {"project": None, "thread": "someone-elses"},
        {"project": "b1", "thread": None},
    ],
)
def test_workflows_14_another_builds_thread_is_never_used(monkeypatch, tmp_path, session):
    root = make_root(tmp_path, "b1")
    save_session(session)
    spy = Boundary(monkeypatch)
    with pytest.raises(ValueError) as info:
        run(workflows.cmd_run("b1", None, root))
    assert str(info.value) == "no thread recorded for b1 — plan it first or pass --thread"
    assert spy.calls == []


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({}, []),
        ({"phase1_model": "m1"}, ["--phase1-model", "m1"]),
        ({"phase1_model_map": "/p/map.json"}, ["--phase1-model-map", "/p/map.json"]),
        (
            {"phase1_model": "m1", "phase1_model_map": "/p/map.json"},
            ["--phase1-model", "m1", "--phase1-model-map", "/p/map.json"],
        ),
        ({"model": "mm"}, ["--model", "mm"]),
        ({"effort": "high"}, ["--effort", "high"]),
        ({"phase1_effort": "medium"}, ["--phase1-effort", "medium"]),
        (
            {"effort": "high", "phase1_effort": "medium"},
            ["--effort", "high", "--phase1-effort", "medium"],
        ),
    ],
)
def test_workflows_5_passthrough_flags_only_when_set(monkeypatch, tmp_path, kwargs, expected):
    root = make_root(tmp_path)
    spy = Boundary(monkeypatch)
    run(workflows.cmd_run("b1", "t1", root, **kwargs))
    argv = spy.script_args("foreman")
    assert argv[:4] == ["--thread", "t1", "--build", "b1"]
    assert argv[4:] == expected
    if not kwargs:
        for flag in ("--phase1-model", "--phase1-model-map", "--model", "--effort", "--phase1-effort"):
            assert flag not in argv


def test_run_4_framework_unavailable_propagates_before_any_bringup(monkeypatch, tmp_path):
    root = make_root(tmp_path)
    spy = Boundary(monkeypatch)

    def unavailable(root, key):
        raise FrameworkUnavailable("no framework")

    monkeypatch.setattr(workflows, "preflight_flag", unavailable)
    with pytest.raises(FrameworkUnavailable):
        run(workflows.cmd_run("b1", "t1", root))
    assert spy.calls == []


def test_workflows_8_host_direct_run_never_calls_compose_up(monkeypatch, tmp_path, capsys):
    root = make_root(tmp_path, compose=False)
    spy = Boundary(monkeypatch)
    assert run(workflows.cmd_run("b1", "t1", root)) == 0
    assert "compose_up" not in spy.names()
    assert spy.names()[-1] == "run_script"
    assert f"{root / 'data' / 'b1'} has no docker-compose.yml: a host-direct build" in capsys.readouterr().out


@pytest.mark.parametrize("rc, printed", [(0, True), (2, True), (1, False)])
def test_run_6_next_report_after_foreman_exit_0_and_2_not_1(monkeypatch, tmp_path, capsys, rc, printed):
    root = make_root(tmp_path)
    Boundary(monkeypatch, script_rc={"foreman": rc})
    monkeypatch.setattr(workflows, "NEXT_REPORT", lambda r, p: [f"report {p}"])
    assert run(workflows.cmd_run("b1", "t1", root)) == rc
    assert ("report b1" in capsys.readouterr().out) is printed


@pytest.mark.parametrize("rc", [0, 1, 2])
def test_run_6_no_reporter_prints_no_report(monkeypatch, tmp_path, capsys, rc):
    root = make_root(tmp_path)
    Boundary(monkeypatch, script_rc={"foreman": rc})
    run(workflows.cmd_run("b1", "t1", root))
    assert "Next:" not in capsys.readouterr().out


def test_workflows_imports_no_cycle_module():
    import ast

    tree = ast.parse(Path(workflows.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert "cycle" not in (node.module or "")
        if isinstance(node, ast.Import):
            assert not any("cycle" in a.name for a in node.names)
