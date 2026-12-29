import pkgutil

import pytest

import delta_console.commands
from delta_console import cli, framework, workflows
from delta_console.commands import core
from delta_console.framework import FrameworkUnavailable
from delta_console.session import save_session
from tests.gitrepo import branch_of, commit_file, git, head, init_repo, log, snapshot, status


def refuse(*args, **kwargs):
    raise AssertionError(f"a real boundary was reached: {args}")


@pytest.fixture(autouse=True)
def core_only(tmp_path, monkeypatch):
    """Core's registrations alone, an empty cwd, no reporter and no real child process."""

    def discover(registry, package=None):
        core.register(registry)
        return ["core"]

    monkeypatch.setattr(cli, "discover_commands", discover)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    monkeypatch.setattr(framework, "_probe", refuse)
    monkeypatch.setattr(framework, "_stream", refuse)
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "root"
    (path / "data" / "b1").mkdir(parents=True)
    return path.resolve()


def record(monkeypatch, name, code=0):
    """Replace a handler's workflow with one that keeps its arguments."""
    calls = []

    async def workflow(*args, **kwargs):
        calls.append((args, kwargs))
        return code

    monkeypatch.setattr(core, name, workflow)
    return calls


def run_main(root, *argv):
    return cli.main(["--framework-root", str(root), *argv])


RUN_DEFAULTS = {
    "phase1_model": None,
    "phase1_model_map": None,
    "model": None,
    "effort": None,
    "phase1_effort": None,
}


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ([], {}),
        (["--phase1-model", "m-one"], {"phase1_model": "m-one"}),
        (["--phase1-model-map", "/maps/m.json"], {"phase1_model_map": "/maps/m.json"}),
        (["--model", "m-run"], {"model": "m-run"}),
        (
            ["--effort", "high", "--phase1-effort", "medium"],
            {"effort": "high", "phase1_effort": "medium"},
        ),
    ],
)
def test_run_forwards_its_flags(root, monkeypatch, given, expected):
    calls = record(monkeypatch, "cmd_run", code=9)

    assert run_main(root, "run", "--build", "b1", *given) == 9

    assert calls == [(("b1", None, root), {**RUN_DEFAULTS, **expected})]


def test_run_forwards_the_thread(root, monkeypatch):
    calls = record(monkeypatch, "cmd_run")

    run_main(root, "run", "--build", "b1", "--thread", "t9")

    assert calls[0][0] == ("b1", "t9", root)


@pytest.mark.parametrize("flag", ["--effort", "--phase1-effort"])
def test_an_unknown_effort_is_a_usage_error(root, monkeypatch, flag):
    calls = record(monkeypatch, "cmd_run")

    with pytest.raises(SystemExit) as exit_info:
        run_main(root, "run", "--build", "b1", flag, "extreme")

    assert exit_info.value.code == 2
    assert calls == []


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
def test_every_effort_level_parses(effort):
    args = cli.parse_arguments(
        ["run", "--build", "b1", "--effort", effort, "--phase1-effort", effort]
    )

    assert (args.effort, args.phase1_effort) == (effort, effort)


@pytest.mark.parametrize(
    ("given", "source", "template"),
    [([], None, None), (["--source", "src", "--template", "t"], "src", "t")],
)
def test_init_reaches_its_workflow(root, monkeypatch, given, source, template):
    calls = record(monkeypatch, "cmd_init", code=8)

    assert run_main(root, "init", "b1", *given) == 8

    assert calls == [(("b1", root), {"source": source, "template": template, "scope": None})]


def test_plan_reaches_its_workflow(root, monkeypatch):
    calls = record(monkeypatch, "cmd_plan", code=8)

    assert run_main(root, "plan", "--directive", "d.md", "--build", "b1") == 8

    assert calls == [((), {"directives": ["d.md"], "name": "b1", "framework_root": root})]


@pytest.mark.parametrize(
    "argv",
    [["plan", "--directive", "--build", "b1"], ["plan", "--build", "b1"]],
)
def test_plan_needs_a_directive(capsys, argv):
    with pytest.raises(SystemExit) as exit_info:
        cli.parse_arguments(argv)

    assert exit_info.value.code == 2
    assert "--directive" in capsys.readouterr().err.splitlines()[-1]


def test_plan_needs_a_build(root, monkeypatch, capsys):
    calls = record(monkeypatch, "cmd_plan")

    assert run_main(root, "plan", "--directive", "d.md") == 2

    assert "--build <name> is required" in capsys.readouterr().err
    assert calls == []


@pytest.mark.parametrize(
    "argv",
    [
        ["init", "b1"],
        ["plan", "--directive", "d.md", "--build", "b1"],
        ["run", "--build", "b1", "--thread", "t1"],
    ],
)
def test_an_unavailable_framework_exits_3(root, monkeypatch, capsys, argv):
    def unavailable(at, key):
        raise FrameworkUnavailable("no framework here")

    monkeypatch.setattr(framework, "_probe", unavailable)

    assert run_main(root, *argv) == 3

    assert capsys.readouterr().err == "error: no framework here\n"


def test_a_later_command_module_never_sets_the_hook(root, tmp_path, monkeypatch, capsys):
    later = tmp_path / "later"
    later.mkdir()
    (later / "cycle.py").write_text(
        "from delta_console import workflows\n"
        "def register(registry):\n"
        "    workflows.NEXT_REPORT = lambda root, project: ['from-cycle']\n"
    )
    package = delta_console.commands
    monkeypatch.setattr(package, "__path__", [str(later), *package.__path__])
    assert "cycle" in [info.name for info in pkgutil.iter_modules(package.__path__)]

    async def run_script(at, key, script_args, on_line):
        (at / "data" / "b1" / "plan.md").write_text("plan\n")
        return 0

    init_repo(root / "data" / "b1")
    (root / "d.md").write_text("directive\n")
    monkeypatch.setattr(workflows, "preflight_flag", lambda at, key: "--build")
    monkeypatch.setattr(workflows, "run_script", run_script)

    assert run_main(root, "plan", "--directive", "d.md", "--build", "b1") == 0

    out = capsys.readouterr().out
    assert out.splitlines()[-1] == "Next: deltactl run --build b1"
    assert "from-cycle" not in out


# --- abort and finish ----------------------------------------------------------------------------

DELTA = "delta/20260102-030405-b1"


@pytest.fixture
def build(root):
    return init_repo(root / "data" / "b1")


def test_abort_returns_the_build_to_main(root, build, capsys):
    git(build, "checkout", "-b", DELTA)
    (build / "work").write_text("w")

    assert cli.main(["abort", "--build", "b1", "--framework-root", str(root)]) == 0

    assert capsys.readouterr().out == f"aborted {DELTA} — WIP pinned (if any); now on main\n"
    assert branch_of(build) == "main"


def test_finish_merges_the_delta_branch(root, build, capsys):
    git(build, "checkout", "-b", DELTA)
    commit_file(build, "work", "w")

    assert cli.main(["finish", "--build", "b1", "--framework-root", str(root)]) == 0

    assert DELTA in capsys.readouterr().out
    assert branch_of(build) == "main"
    assert (build / "work").read_text() == "w"


@pytest.mark.parametrize("command", ["abort", "finish"])
@pytest.mark.parametrize("branch", ["feature", "main"])
def test_case_2_a_build_with_no_git_leaves_the_root_alone(root, capsys, command, branch):
    init_repo(root, branch=branch)
    (root / "README.md").write_text("edited\n")
    before = snapshot(root)

    assert run_main(root, command, "--build", "b1") == 2

    assert "not its own git repository" in capsys.readouterr().err
    assert snapshot(root) == before


def test_case_6_abort_on_a_dirty_main_commits_nothing(root, build, capsys):
    (build / "new").write_text("x")
    before = snapshot(build)

    assert run_main(root, "abort", "--build", "b1") == 2

    assert "main" in capsys.readouterr().err
    assert snapshot(build) == before


@pytest.mark.parametrize("branch", ["main", "feature"])
def test_case_8_finish_refuses_a_branch_that_is_no_delta_branch(root, build, capsys, branch):
    if branch != "main":
        git(build, "checkout", "-b", branch)
        commit_file(build, "work", "w")
    before = (snapshot(build), git(build, "rev-parse", "main").stdout)

    assert run_main(root, "finish", "--build", "b1") == 2

    assert capsys.readouterr().err == f"error: finish acts on a delta branch only: {branch}\n"
    assert (snapshot(build), git(build, "rev-parse", "main").stdout) == before


def test_g13_finish_off_a_delta_branch_leaves_main(root, build):
    git(build, "checkout", "-b", "topic")
    commit_file(build, "work", "w")
    git(build, "checkout", "main")
    main = head(build)
    git(build, "checkout", "topic")

    assert run_main(root, "finish", "--build", "b1") == 2

    assert git(build, "rev-parse", "main").stdout.strip() == main


@pytest.mark.parametrize("argv", [["plan", "--directive", "d"], ["abort"], ["finish"]])
def test_case_24_only_run_takes_its_build_from_the_session(root, monkeypatch, capsys, argv):
    save_session({"project": "b1", "thread": "t", "directive": None})
    calls = record(monkeypatch, "cmd_plan")
    for name in ("abort_to_main", "require_delta_branch", "merge_to_main"):
        monkeypatch.setattr(core, name, refuse)

    assert run_main(root, *argv) == 2

    assert "--build <name> is required" in capsys.readouterr().err
    assert calls == []


def test_run_needs_no_build(root, monkeypatch):
    calls = record(monkeypatch, "cmd_run")

    assert run_main(root, "run") == 0

    assert calls[0][0] == (None, None, root)


def test_a_bare_build_flag_on_run_is_a_usage_error(root, monkeypatch):
    calls = record(monkeypatch, "cmd_run")

    with pytest.raises(SystemExit) as exit_info:
        run_main(root, "run", "--build")

    assert exit_info.value.code == 2
    assert calls == []


def test_plan_takes_several_directives(root, monkeypatch):
    calls = record(monkeypatch, "cmd_plan")

    run_main(root, "plan", "--directive", "a.md", "b.md", "--build", "b1")

    assert calls[0][1]["directives"] == ["a.md", "b.md"]


@pytest.mark.parametrize("own_repo", [True, False])
def test_case_29_a_missing_factory_directive_is_refused(
    root, build, monkeypatch, capsys, own_repo
):
    if own_repo:
        init_repo(root, commit=False)
        commit_file(root, ".gitignore", "data/\n")
    before = log(build)
    monkeypatch.setattr(workflows, "preflight_flag", lambda at, key: "--build")
    monkeypatch.setattr(workflows, "run_script", refuse)

    assert run_main(root, "plan", "--directive", "SD_01_Core", "--build", "b1") == 2

    captured = capsys.readouterr()
    assert captured.err == (
        f"error: no directive file {root}/SD_01_Core: nothing planned (a relative --directive "
        f"resolves against the framework root {root})\n"
    )
    assert "carry check" not in captured.out
    assert (branch_of(build), status(build), log(build)) == ("main", "", before)
    assert git(build, "branch", "--list", "delta/*").stdout == ""


def test_session_3_run_over_a_session_that_is_no_object_names_the_project(
    root, tmp_path, capsys
):
    (tmp_path / "work" / ".delta").mkdir()
    (tmp_path / "work" / ".delta" / "session.json").write_text('["b1"]')

    assert run_main(root, "run") == 2

    assert capsys.readouterr().err == "error: no project\n"


# --- The staged CLI cases, over every Core command ------------------------------------------------

# name -> the argv that reaches the leaf, up to where its build is given
BUILD_LEAVES = {
    "plan": ["plan", "--directive", "d", "--build"],
    "run": ["run", "--build"],
    "abort": ["abort", "--build"],
    "finish": ["finish", "--build"],
    "gate run": ["gate", "run", "--build"],
    "gate status": ["gate", "status", "--build"],
    "gate preflight": ["gate", "preflight", "--build"],
    "gate cleanup": ["gate", "cleanup", "--build"],
    "follow": ["follow"],
}
FLAGGED_BUILD_LEAVES = [name for name in BUILD_LEAVES if name != "follow"]
# name -> a whole argv that reaches the leaf's handler
EVERY_LEAF = {
    "init": ["init", "b1"],
    **{name: [*words, "b1"] for name, words in BUILD_LEAVES.items()},
    "reap": ["reap"],
}


def spy_on(monkeypatch, name):
    """Replace the handler of the leaf `name`; return the namespaces it is given."""
    calls = []
    handler = f"_cmd_{name.replace(' ', '_')}"
    monkeypatch.setattr(core, handler, lambda args: calls.append(args) or 0)
    return calls


@pytest.mark.parametrize("name", BUILD_LEAVES)
def test_a_cwd_relative_build_reaches_every_handler_as_its_name(root, monkeypatch, name):
    calls = spy_on(monkeypatch, name)
    monkeypatch.chdir(root)

    assert run_main(root, *BUILD_LEAVES[name], "data/b1") == 0

    assert [args.build for args in calls] == ["b1"]


@pytest.mark.parametrize("name", BUILD_LEAVES)
@pytest.mark.parametrize("value", ["data/b1/below", "./data", ".", ".."])
def test_every_command_refuses_a_path_that_is_no_build(root, monkeypatch, capsys, name, value):
    calls = spy_on(monkeypatch, name)
    monkeypatch.chdir(root)

    assert run_main(root, *BUILD_LEAVES[name], value) == 2

    err = capsys.readouterr().err
    assert err.startswith("error: ")
    assert "directly under <root>/data" in err
    assert calls == []


@pytest.mark.parametrize("name", FLAGGED_BUILD_LEAVES)
def test_the_retired_project_flag_names_the_build_flag(root, monkeypatch, capsys, name):
    calls = spy_on(monkeypatch, name)

    assert run_main(root, *BUILD_LEAVES[name][:-1], "--project", "b1") == 2

    assert "did you mean --build b1?" in capsys.readouterr().err
    assert calls == []


@pytest.mark.parametrize("name", FLAGGED_BUILD_LEAVES)
def test_the_retired_project_flag_is_in_no_help(capsys, name):
    with pytest.raises(SystemExit) as exit_info:
        cli.main([*name.split(), "--help"])

    assert exit_info.value.code == 0
    out = capsys.readouterr().out
    assert "--build" in out
    assert "--project" not in out


@pytest.mark.parametrize("name", EVERY_LEAF)
@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ("/root-before", None, "/root-before"),
        ("/root-before", "/root-after", "/root-after"),
        (None, "/root-after", "/root-after"),
        (None, None, None),
    ],
)
def test_the_subcommand_flag_on_every_command(monkeypatch, name, before, after, expected):
    calls = spy_on(monkeypatch, name)
    argv = [
        *(["--framework-root", before] if before else []),
        *EVERY_LEAF[name],
        *(["--framework-root", after] if after else []),
    ]

    assert cli.main(argv) == 0

    assert [vars(args)["framework_root"] for args in calls] == [expected]
