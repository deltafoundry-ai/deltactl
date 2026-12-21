"""§4.3 1-7: the `init` / `plan` / `run` registrations and dispatchers, and the NEXT_REPORT hook."""

import argparse

import pytest

from delta_console import cli, workflows
from delta_console.commands import core
from tests.gitrepo import init_repo


@pytest.fixture(autouse=True)
def _only_core(monkeypatch, tmp_path):
    """Discovery sees Core's registration alone; no boundary is reachable."""
    monkeypatch.setattr(cli, "discover_commands", lambda registry, package=None: core.register(registry))
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    monkeypatch.chdir(tmp_path)

    def unreachable(*args, **kwargs):
        raise AssertionError("a boundary was reached")

    async def unreachable_async(*args, **kwargs):
        raise AssertionError("a boundary was reached")

    monkeypatch.setattr(workflows, "preflight", unreachable)
    monkeypatch.setattr(workflows, "preflight_flag", unreachable)
    monkeypatch.setattr(workflows, "run_script", unreachable_async)
    monkeypatch.setattr(workflows, "compose_up", unreachable_async)
    monkeypatch.setattr(workflows, "host_install", unreachable_async)
    monkeypatch.setattr(workflows, "venv_install", unreachable_async)


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "fw"
    init_repo(path / "data" / "b1")
    return path.resolve()


@pytest.fixture
def seen_run(monkeypatch):
    seen = []

    async def fake(name, thread, framework_root, **kwargs):
        seen.append({"name": name, "thread": thread, "root": framework_root, **kwargs})
        return 0

    monkeypatch.setattr(core, "cmd_run", fake)
    return seen


def run_argv(root, *extra):
    return ["--framework-root", str(root), "run", "--build", "b1", "--thread", "t", *extra]


# ---- 1 ----------------------------------------------------------------------------------------


def test_1_the_phase1_and_model_flags_reach_cmd_run(root, seen_run):
    assert cli.main(run_argv(root, "--phase1-model", "p1", "--phase1-model-map", "/m.json", "--model", "mm")) == 0
    call = seen_run[0]
    assert call["phase1_model"] == "p1"
    assert call["phase1_model_map"] == "/m.json"
    assert call["model"] == "mm"
    assert call["name"] == "b1" and call["thread"] == "t" and call["root"] == root


def test_1_a_flag_not_given_reaches_cmd_run_as_none(root, seen_run):
    cli.main(run_argv(root))
    call = seen_run[0]
    for key in ("phase1_model", "phase1_model_map", "model", "effort", "phase1_effort"):
        assert call[key] is None


@pytest.mark.parametrize("flag, key", [
    ("--phase1-model", "phase1_model"),
    ("--phase1-model-map", "phase1_model_map"),
    ("--model", "model"),
])
def test_1_each_flag_alone_reaches_only_its_own_parameter(root, seen_run, flag, key):
    cli.main(run_argv(root, flag, "v"))
    call = seen_run[0]
    for other in ("phase1_model", "phase1_model_map", "model"):
        assert call[other] == ("v" if other == key else None)


# ---- 2 ----------------------------------------------------------------------------------------


def test_2_both_effort_flags_reach_cmd_run(root, seen_run):
    cli.main(run_argv(root, "--effort", "high", "--phase1-effort", "medium"))
    assert seen_run[0]["effort"] == "high" and seen_run[0]["phase1_effort"] == "medium"


# ---- 3 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("flag", ["--effort", "--phase1-effort"])
def test_3_an_invalid_effort_is_a_parse_error(root, flag):
    with pytest.raises(SystemExit) as info:
        cli.parse_arguments(run_argv(root, flag, "extreme"))
    assert info.value.code == 2


# ---- 4 ----------------------------------------------------------------------------------------


@pytest.fixture
def foreman(monkeypatch):
    captured = {"args": None, "events": []}

    def preflight_flag(root, key):
        return "--build"

    async def run_script(root, key, args, on_line):
        captured["args"] = list(args)
        return 0

    monkeypatch.setattr(workflows, "preflight_flag", preflight_flag)
    monkeypatch.setattr(workflows, "run_script", run_script)
    return captured


async def test_4_cmd_run_forwards_both_effort_flags_when_set(foreman, root):
    await workflows.cmd_run("b1", "t", root, effort="high", phase1_effort="low", model="m")
    args = foreman["args"]
    assert args == ["--thread", "t", "--build", "b1", "--model", "m", "--effort", "high", "--phase1-effort", "low"]


async def test_4_cmd_run_forwards_neither_effort_flag_when_absent(foreman, root):
    await workflows.cmd_run("b1", "t", root)
    assert "--effort" not in foreman["args"] and "--phase1-effort" not in foreman["args"]
    assert "--model" not in foreman["args"]


async def test_4_one_effort_flag_alone(foreman, root):
    await workflows.cmd_run("b1", "t", root, phase1_effort="max")
    assert foreman["args"][-2:] == ["--phase1-effort", "max"]
    assert "--effort" not in foreman["args"]


# ---- 5 ----------------------------------------------------------------------------------------


async def test_5_framework_unavailable_propagates_before_compose_up_and_foreman(monkeypatch, root):
    from delta_console.framework import FrameworkUnavailable

    def broken(root, key):
        raise FrameworkUnavailable("poetry not found on PATH")

    monkeypatch.setattr(workflows, "preflight_flag", broken)
    (root / "data" / "b1" / "docker-compose.yml").write_text("services: {}\n")
    # compose_up and run_script are the autouse raisers: reaching either fails with AssertionError.
    with pytest.raises(FrameworkUnavailable):
        await workflows.cmd_run("b1", "t", root)


def test_5_through_main_it_is_exit_3(monkeypatch, root, capsys):
    from delta_console.framework import FrameworkUnavailable

    def broken(root, key):
        raise FrameworkUnavailable("poetry not found on PATH")

    monkeypatch.setattr(workflows, "preflight_flag", broken)
    assert cli.main(run_argv(root)) == 3
    assert "poetry not found on PATH" in capsys.readouterr().err


# ---- 6 ----------------------------------------------------------------------------------------


@pytest.fixture
def stubbed(monkeypatch):
    state = {"code": 0}

    def preflight_flag(root, key):
        return "--build"

    async def run_script(root, key, args, on_line):
        if key == "plan":
            (root / "data" / "b1" / "planned.txt").write_text("x")
        return state["code"]

    monkeypatch.setattr(workflows, "preflight_flag", preflight_flag)
    monkeypatch.setattr(workflows, "run_script", run_script)
    return state


def reporter(monkeypatch):
    calls = []

    def report(framework_root, project):
        calls.append((framework_root, project))
        return ["report line one", "report line two"]

    monkeypatch.setattr(workflows, "NEXT_REPORT", report)
    return calls


def test_6_plan_prints_the_reporters_lines_in_place_of_the_fixed_next_command(monkeypatch, stubbed, root, capsys):
    calls = reporter(monkeypatch)
    assert cli.main(["--framework-root", str(root), "plan", "--directive", "d.md", "--build", "b1"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[-2:] == ["report line one", "report line two"]
    assert "Next: deltactl run" not in out
    assert calls == [(root, "b1")]


def test_6_plan_with_no_reporter_prints_the_fixed_next_command(stubbed, root, capsys):
    cli.main(["--framework-root", str(root), "plan", "--directive", "d.md", "--build", "b1"])
    assert capsys.readouterr().out.splitlines()[-1] == "Next: deltactl run --build b1"


def test_6_a_failed_plan_prints_no_next_step(monkeypatch, stubbed, root, capsys):
    stubbed["code"] = 1
    calls = reporter(monkeypatch)
    cli.main(["--framework-root", str(root), "plan", "--directive", "d.md", "--build", "b1"])
    out = capsys.readouterr().out
    assert "Next:" not in out and "report line" not in out and calls == []


@pytest.mark.parametrize("code, printed", [(0, True), (2, True), (1, False)])
def test_6_run_prints_the_report_after_exit_0_and_2_and_not_1(monkeypatch, stubbed, root, capsys, code, printed):
    stubbed["code"] = code
    reporter(monkeypatch)
    assert cli.main(run_argv(root)) == code
    out = capsys.readouterr().out
    assert ("report line one" in out) is printed


def test_6_run_with_no_reporter_prints_no_report(stubbed, root, capsys):
    assert cli.main(run_argv(root)) == 0
    assert "Next:" not in capsys.readouterr().out


def test_6_print_next_is_a_no_op_without_a_reporter(capsys):
    workflows.print_next(workflows.Path("/x-root"), "b1")
    assert capsys.readouterr().out == ""


# ---- 7 ----------------------------------------------------------------------------------------


def test_7_core_registers_its_three_commands_alone():
    parser, registry = cli.build_parser()
    core.register(registry)
    assert {"init", "plan", "run"} <= set(registry.names())


def test_7_a_test_set_hook_survives_parsing(monkeypatch):
    def mine(framework_root, project):
        return ["mine"]

    monkeypatch.setattr(workflows, "NEXT_REPORT", mine)
    cli.parse_arguments(["plan", "--directive", "d.md", "--build", "b1"])
    assert workflows.NEXT_REPORT is mine


def test_7_the_real_discovery_registers_core(monkeypatch):
    monkeypatch.undo()  # the autouse stubbing off: the real discovery
    parser, registry = cli.build_parser()
    names = cli.discover_commands(registry)
    assert "core" in names
    assert {"init", "plan", "run"} <= set(registry.names())


# ---- registration and dispatch ----------------------------------------------------------------


def test_init_dispatch_threads_name_source_and_template(monkeypatch, root):
    seen = []

    async def fake(name, framework_root, *, source=None, template=None, scope=None):
        seen.append((name, framework_root, source, template))
        return 0

    monkeypatch.setattr(core, "cmd_init", fake)
    assert cli.main(["--framework-root", str(root), "init", "n1", "--source", "/s-x", "--template", "t"]) == 0
    assert cli.main(["--framework-root", str(root), "init", "n2"]) == 0
    assert seen == [("n1", root, "/s-x", "t"), ("n2", root, None, None)]


def test_plan_dispatch_threads_directive_and_build(monkeypatch, root):
    seen = []

    async def fake(directives, name, framework_root):
        seen.append((directives, name, framework_root))
        return 0

    monkeypatch.setattr(core, "cmd_plan", fake)
    assert cli.main(["--framework-root", str(root), "plan", "--directive", "d.md", "--build", "b1"]) == 0
    assert cli.main(
        ["--framework-root", str(root), "plan", "--directive", "d.md", "e.md", "--build", "b1"]
    ) == 0
    assert seen == [(["d.md"], "b1", root), (["d.md", "e.md"], "b1", root)]


def test_the_framework_root_flag_is_accepted_after_the_command(monkeypatch, root, seen_run):
    assert cli.main(["run", "--build", "b1", "--thread", "t", "--framework-root", str(root)]) == 0
    assert seen_run[0]["root"] == root


def test_core_py_registers_no_second_framework_root():
    from pathlib import Path

    assert "_add_framework_root" not in Path(core.__file__).read_text()


# ---- §4.1 carried cases over every Core command ------------------------------------------------

# (handler attribute, argv words before the build, how the build is given, takes --build)
_BUILD_COMMANDS = {
    "plan": (["plan", "--directive", "d"], "_cmd_plan"),
    "run": (["run"], "_cmd_run"),
    "abort": (["abort"], "_cmd_abort"),
    "finish": (["finish"], "_cmd_finish"),
    "gate run": (["gate", "run"], "_cmd_gate_run"),
    "gate status": (["gate", "status"], "_cmd_gate_status"),
    "gate preflight": (["gate", "preflight"], "_cmd_gate_preflight"),
    "gate cleanup": (["gate", "cleanup"], "_cmd_gate_cleanup"),
}


@pytest.fixture
def recorded(monkeypatch):
    """Every Core handler replaced by one that records its namespace and returns 0."""
    seen = []

    def recorder(args):
        seen.append(args)
        return 0

    for name in [attr for _, attr in _BUILD_COMMANDS.values()] + ["_cmd_follow", "_cmd_init", "_cmd_reap"]:
        monkeypatch.setattr(core, name, recorder)
    return seen


@pytest.mark.parametrize("command", sorted(_BUILD_COMMANDS))
def test_carried_build_path_2_the_cwd_relative_form_is_resolved_by_main(root, recorded, monkeypatch, command):
    monkeypatch.chdir(root)
    words, _ = _BUILD_COMMANDS[command]
    assert cli.main(["--framework-root", str(root), *words, "--build", "data/b1"]) == 0
    assert [a.build for a in recorded] == ["b1"]


def test_carried_build_path_2_follows_positional_is_resolved_by_main(root, recorded, monkeypatch):
    monkeypatch.chdir(root)
    assert cli.main(["--framework-root", str(root), "follow", "data/b1"]) == 0
    assert [a.build for a in recorded] == ["b1"]


def _leaf_parser(words):
    parser, registry = cli.build_parser()
    core.register(registry)
    current = parser
    for word in words:
        sub = next(a for a in current._actions if isinstance(a, argparse._SubParsersAction))
        current = sub.choices[word]
    return current


@pytest.mark.parametrize("command", sorted(_BUILD_COMMANDS))
def test_carried_build_path_5_the_retired_project_flag_is_refused(root, recorded, capsys, command):
    words, _ = _BUILD_COMMANDS[command]
    code = cli.main(["--framework-root", str(root), *words, "--project", "b1"])
    assert code == 2
    assert "did you mean --build b1?" in capsys.readouterr().err
    assert recorded == []
    assert "--project" not in _leaf_parser(command.split()).format_help()


def test_carried_build_path_5_covers_a_required_and_an_optional_build_leaf():
    required = {c for c in _BUILD_COMMANDS if _leaf_parser(c.split()).get_default("build_required")}
    assert "run" not in required and {"plan", "abort", "finish", "gate run"} <= required


_FLAG_LEAVES = {
    "init": ["init", "n1"],
    "plan": ["plan", "--directive", "d"],
    "run": ["run"],
    "follow": ["follow", "b1"],
    "abort": ["abort"],
    "finish": ["finish"],
    "gate run": ["gate", "run"],
    "gate status": ["gate", "status"],
    "gate preflight": ["gate", "preflight"],
    "gate cleanup": ["gate", "cleanup"],
    "reap": ["reap"],
}


@pytest.mark.parametrize("leaf", sorted(_FLAG_LEAVES))
def test_carried_subcommand_flag_1_top_level_survives_and_subcommand_wins(leaf):
    words = _FLAG_LEAVES[leaf]
    # the leaf's own words come first, the flag at any depth after them
    top = cli.parse_arguments(["--framework-root", "/top-root-x", *words])
    assert top.framework_root == "/top-root-x"
    both = cli.parse_arguments(["--framework-root", "/top-root-x", *words, "--framework-root", "/sub-root-y"])
    assert both.framework_root == "/sub-root-y"
    only_sub = cli.parse_arguments([*words, "--framework-root", "/sub-root-y"])
    assert only_sub.framework_root == "/sub-root-y"


def test_carried_subcommand_flag_1_names_every_core_leaf():
    parser, registry = cli.build_parser()
    core.register(registry)
    names = {"init", "plan", "run", "follow", "abort", "finish", "reap"}
    assert names <= set(registry.names()) and "gate" in registry.names()
    assert set(registry.group("gate").names()) >= {"run", "status", "preflight", "cleanup"}


# ---- reap registration -------------------------------------------------------------------------


def test_reap_is_registered_with_a_yes_flag_and_no_second_framework_root():
    args = cli.parse_arguments(["reap", "--yes"])
    assert args.yes is True
    assert cli.parse_arguments(["reap"]).yes is False
