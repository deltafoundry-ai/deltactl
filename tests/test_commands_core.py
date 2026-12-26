"""The `init`, `plan` and `run` registrations and dispatchers, through `main`."""

import pytest

from delta_console import cli, workflows
from delta_console.commands import core
from tests.gitrepo import init_repo


@pytest.fixture(autouse=True)
def _core_only(monkeypatch, tmp_path_factory):
    """Core's registrations alone (Run 7), and a session of their own."""
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    monkeypatch.setattr(
        cli, "discover_commands", lambda registry, package=None: core.register(registry) or ["core"]
    )


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "root"
    (root / "data" / "b1").mkdir(parents=True)
    return root


@pytest.fixture
def captured(monkeypatch):
    """Replace each `cmd_*` the dispatchers call; return the list of their calls."""
    calls: list[tuple] = []

    async def cmd_run(*args, **kwargs):
        calls.append(("run", args, kwargs))
        return 0

    async def cmd_init(*args, **kwargs):
        calls.append(("init", args, kwargs))
        return 0

    async def cmd_plan(*args, **kwargs):
        calls.append(("plan", args, kwargs))
        return 0

    monkeypatch.setattr(core, "cmd_run", cmd_run)
    monkeypatch.setattr(core, "cmd_init", cmd_init)
    monkeypatch.setattr(core, "cmd_plan", cmd_plan)
    return calls


def test_run_1_dispatcher_threads_model_flags(root, captured):
    rc = cli.main(
        ["run", "--build", "b1", "--framework-root", str(root), "--thread", "t",
         "--phase1-model", "p1", "--phase1-model-map", "/m.json", "--model", "mm"]
    )
    assert rc == 0
    _, args, kwargs = captured[0]
    assert args == ("b1", "t", root.resolve())
    assert kwargs["phase1_model"] == "p1"
    assert kwargs["phase1_model_map"] == "/m.json"
    assert kwargs["model"] == "mm"


def test_run_1_ungiven_flags_reach_cmd_run_as_none(root, captured):
    cli.main(["run", "--build", "b1", "--framework-root", str(root)])
    _, args, kwargs = captured[0]
    assert args[1] is None
    assert kwargs == {
        "phase1_model": None, "phase1_model_map": None, "model": None,
        "effort": None, "phase1_effort": None,
    }


def test_run_2_effort_flags_reach_cmd_run(root, captured):
    cli.main(
        ["run", "--build", "b1", "--framework-root", str(root),
         "--effort", "high", "--phase1-effort", "medium"]
    )
    kwargs = captured[0][2]
    assert kwargs["effort"] == "high" and kwargs["phase1_effort"] == "medium"


def test_run_3_unknown_effort_is_a_parse_error(root, capsys):
    with pytest.raises(SystemExit) as info:
        cli.main(["run", "--build", "b1", "--framework-root", str(root), "--effort", "extreme"])
    assert info.value.code == 2
    with pytest.raises(SystemExit):
        cli.main(["run", "--build", "b1", "--framework-root", str(root), "--phase1-effort", "extreme"])


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
def test_run_3_every_listed_effort_parses(effort):
    args = cli.parse_arguments(["run", "--build", "b", "--effort", effort])
    assert args.effort == effort


def test_init_dispatcher_passes_name_source_template(root, captured, monkeypatch):
    cli.main(["init", "newb", "--framework-root", str(root), "--source", "s", "--template", "t"])
    assert captured[0] == ("init", ("newb", root.resolve()), {"source": "s", "template": "t", "scope": None})
    cli.main(["init", "newb", "--framework-root", str(root)])
    assert captured[1][2] == {"source": None, "template": None, "scope": None}


def test_plan_dispatcher_passes_directive_and_build(root, captured):
    cli.main(["plan", "--build", "b1", "--directive", "d.md", "--framework-root", str(root)])
    assert captured[0] == ("plan", (["d.md"], "b1", root.resolve()), {})


def test_dispatchers_take_the_root_from_the_environment(root, captured, monkeypatch):
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    cli.main(["plan", "--build", "b1", "--directive", "d.md"])
    assert captured[0][1][2] == root.resolve()


def test_workflows_11_directive_without_value_exits_2(capsys):
    with pytest.raises(SystemExit) as info:
        cli.parse_arguments(["plan", "--directive", "--build", "b1"])
    assert info.value.code == 2
    assert "--directive" in capsys.readouterr().err


def test_workflows_11_missing_directive_exits_2(capsys):
    with pytest.raises(SystemExit) as info:
        cli.parse_arguments(["plan", "--build", "b1"])
    assert info.value.code == 2
    assert "--directive" in capsys.readouterr().err


def test_workflows_11_missing_build_exits_2(root, capsys):
    rc = cli.main(["plan", "--directive", "d.md", "--framework-root", str(root)])
    assert rc == 2
    assert "--build" in capsys.readouterr().err


def test_workflows_12_no_thread_message_by_value(root, capsys, monkeypatch):
    async def boom(*a, **k):
        raise AssertionError("no boundary may run")

    for name in ("preflight_flag", "compose_up", "run_script"):
        monkeypatch.setattr(workflows, name, boom)
    rc = cli.main(["run", "--build", "b1", "--framework-root", str(root)])
    assert rc == 2
    assert capsys.readouterr().err == (
        "error: no thread recorded for b1 — plan it first or pass --thread\n"
    )


def test_core_does_not_add_framework_root_itself():
    parser, registry = cli.build_parser()
    core.register(registry)
    assert {"init", "plan", "run"} <= set(registry.names())
    for argv in (["init", "n"], ["plan", "--build", "b", "--directive", "d"], ["run", "--build", "b"]):
        assert cli.parse_arguments(argv + ["--framework-root", "x"]).framework_root == "x"


def test_run_6_plan_through_main_prints_fixed_next_with_hook_none(root, monkeypatch, capsys):
    init_repo(root / "data" / "b1")
    (root / "d.md").write_text("d")

    async def run_script(root_, key, args, on_line):
        (root / "data" / "b1" / "planned.txt").write_text("planned")
        return 0

    monkeypatch.setattr(workflows, "preflight_flag", lambda r, k: "--build")
    monkeypatch.setattr(workflows, "run_script", run_script)
    assert cli.main(["plan", "--build", "b1", "--directive", "d.md", "--framework-root", str(root)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "Next: deltactl run --build b1"


def test_run_7_discovery_under_main_registers_core_alone(monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(
        cli, "discover_commands",
        lambda registry, package=None: (core.register(registry), seen.extend(registry.names())) and [],
    )
    cli.parse_arguments(["run", "--build", "b"])
    assert {"init", "plan", "run"} <= set(seen)
    assert workflows.NEXT_REPORT is None


# --- Milestone 5: abort, finish, plan's list of directives, run's optional build ---------------


def test_no_prior_command_is_removed_and_abort_and_finish_are_added():
    parser, registry = cli.build_parser()
    core.register(registry)
    names = set(registry.names())
    assert {"init", "plan", "run", "follow"} <= names
    assert {"abort", "finish"} <= names


def test_plan_takes_one_or_more_directives_in_order(root, captured):
    cli.main(
        ["plan", "--build", "b1", "--directive", "a.md", "b.md", "c.md", "--framework-root", str(root)]
    )
    assert captured[0][1][0] == ["a.md", "b.md", "c.md"]


def test_plan_with_no_directive_value_is_a_parse_error(capsys):
    with pytest.raises(SystemExit) as info:
        cli.parse_arguments(["plan", "--build", "b1", "--directive"])
    assert info.value.code == 2


def test_run_build_is_optional_and_reaches_cmd_run_as_none(root, captured):
    cli.main(["run", "--framework-root", str(root), "--thread", "t"])
    assert captured[0][1][0] is None


def test_a_bare_build_flag_on_run_is_an_argparse_error(capsys):
    with pytest.raises(SystemExit) as info:
        cli.parse_arguments(["run", "--build"])
    assert info.value.code == 2


@pytest.mark.parametrize("command", ["abort", "finish"])
def test_abort_and_finish_require_a_build_and_take_the_root_from_the_registry(command, root, capsys):
    assert cli.parse_arguments([command, "--build", "b", "--framework-root", "x"]).framework_root == "x"
    assert cli.main([command, "--framework-root", str(root)]) == 2
    assert "--build <name> is required" in capsys.readouterr().err


def test_abort_and_finish_handlers_call_the_gitflow_functions(root, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(core, "abort_to_main", lambda p: seen.append(("abort", p)) or "delta/x")
    monkeypatch.setattr(core, "require_delta_branch", lambda p, c: seen.append((c, p)) or "delta/y")
    monkeypatch.setattr(core, "merge_to_main", lambda p, b: seen.append(("merge", p, b)))
    assert cli.main(["abort", "--build", "b1", "--framework-root", str(root)]) == 0
    assert cli.main(["finish", "--build", "b1", "--framework-root", str(root)]) == 0
    target = root.resolve() / "data" / "b1"
    assert seen == [("abort", target), ("finish", target), ("merge", target, "delta/y")]
    out = capsys.readouterr().out
    assert out == (
        "aborted delta/x — WIP pinned (if any); now on main\n"
        "delta/y merged to main; branch may now be deleted\n"
    )


# --- Milestone 7: M1's three staged cases over every Core command ------------------------------

HANDLERS = {
    ("init",): "_cmd_init",
    ("plan",): "_cmd_plan",
    ("run",): "_cmd_run",
    ("follow",): "_cmd_follow",
    ("abort",): "_cmd_abort",
    ("finish",): "_cmd_finish",
    ("gate", "run"): "_cmd_gate_run",
    ("gate", "status"): "_cmd_gate_status",
    ("gate", "preflight"): "_cmd_gate_preflight",
    ("gate", "cleanup"): "_cmd_gate_cleanup",
    ("reap",): "_cmd_reap",
}
# the arguments a command needs besides its build
EXTRA = {("init",): ["n"], ("plan",): ["--directive", "d"]}
# `--build` takers: (path, build required)
BUILD_COMMANDS = [
    (("plan",), True), (("run",), False), (("abort",), True), (("finish",), True),
    (("gate", "run"), True), (("gate", "status"), True), (("gate", "preflight"), True),
    (("gate", "cleanup"), True),
]


@pytest.fixture
def seen(monkeypatch):
    """Replace every Core handler by one recording its namespace; return the record."""
    record: list[tuple[tuple, object]] = []
    for path, name in HANDLERS.items():
        monkeypatch.setattr(core, name, lambda args, path=path: record.append((path, args)) or 0)
    return record


@pytest.mark.parametrize("path,required", BUILD_COMMANDS, ids=lambda v: str(v))
def test_path_2_the_cwd_relative_form_reaches_every_core_handler_as_the_name(
    path, required, root, seen, monkeypatch
):
    monkeypatch.chdir(root)
    assert cli.main(["--framework-root", str(root), *path, *EXTRA.get(path, []),
                     "--build", "data/b1"]) == 0
    assert [(p, a.build) for p, a in seen] == [(path, "b1")]


def test_path_2_the_cwd_relative_form_reaches_follows_positional(root, seen, monkeypatch):
    monkeypatch.chdir(root)
    assert cli.main(["--framework-root", str(root), "follow", "data/b1"]) == 0
    assert [(p, a.build) for p, a in seen] == [(("follow",), "b1")]


@pytest.mark.parametrize("path,required", BUILD_COMMANDS, ids=lambda v: str(v))
def test_path_5_the_retired_project_flag_is_refused_on_every_core_build_command(
    path, required, root, seen, capsys
):
    argv = ["--framework-root", str(root), *path, *EXTRA.get(path, []), "--project", "b1"]
    assert cli.main(argv) == 2
    err = capsys.readouterr().err
    assert "did you mean --build b1?" in err
    assert err.startswith("error: ")
    assert seen == []
    with pytest.raises(SystemExit):
        cli.main([*path, "--help"])
    assert "--project" not in capsys.readouterr().out


FLAG_COMMANDS = [*HANDLERS]
FLAG_EXTRA = {**EXTRA, ("follow",): ["b1"]}


def _flag_root(argv):
    return cli.parse_arguments(argv).framework_root


@pytest.mark.parametrize("path", FLAG_COMMANDS, ids=lambda p: " ".join(p))
def test_flag_1_four_cases_over_every_core_subcommand(path):
    extra = FLAG_EXTRA.get(path, [])
    assert _flag_root(["--framework-root", "/before", *path, *extra]) == "/before"
    assert _flag_root(
        ["--framework-root", "/before", *path, *extra, "--framework-root", "/after"]
    ) == "/after"
    assert _flag_root([*path, *extra, "--framework-root", "/after"]) == "/after"
    assert _flag_root([*path, *extra]) is None
