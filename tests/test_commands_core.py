"""Core's commands through `main` (DeltaConsoleCore §4.3 REQUIRED 1–3, 5 and 7).

`main`'s discovery under these tests registers `commands.core` alone, so a later directive's
command module (Cycle's sets `workflows.NEXT_REPORT` on every parse) never changes what a test set.
"""

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from delta_console import cli, commands, workflows
from delta_console.cli import main
from delta_console.commands import core

NAME = "b1"
PROBE_MODULE = "zz_next_hook_probe"
_REAL_DISCOVER = cli.discover_commands


@pytest.fixture(autouse=True)
def core_commands_only(monkeypatch):
    """`main` discovers `delta_console.commands.core` and nothing else."""

    def discover_core(registry, package=None):
        core.register(registry)
        return ["core"]

    monkeypatch.setattr(cli, "discover_commands", discover_core)


@pytest.fixture(autouse=True)
def no_live_boundary(monkeypatch):
    def refuse_run(*args, **kwargs):
        raise AssertionError(f"subprocess.run reached: {args!r}")

    async def refuse_spawn(*args, **kwargs):
        raise AssertionError(f"create_subprocess_exec reached: {args!r}")

    monkeypatch.setattr(subprocess, "run", refuse_run)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse_spawn)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    cwd = tmp_path / "operator-cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "fw-root"
    (path / "data" / NAME).mkdir(parents=True)
    return path.resolve()


class HandlerSpy:
    """An async stand-in for a `workflows` handler, recording its arguments."""

    def __init__(self, value=0):
        self.calls: list[tuple[tuple, dict]] = []
        self.value = value

    async def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.value


@pytest.fixture
def spies(monkeypatch):
    found = {name: HandlerSpy() for name in ("cmd_init", "cmd_plan", "cmd_run")}
    for name, spy in found.items():
        monkeypatch.setattr(core, name, spy)
    return found


# --------------------------------------------------------------------------------------------
# REQUIRED 1 — the model flags reach cmd_run
# --------------------------------------------------------------------------------------------


def test_run_dispatch_forwards_all_three_model_flags(spies, root):
    rc = main(
        [
            "run", "--build", NAME, "--framework-root", str(root), "--thread", "t-1",
            "--phase1-model", "claude-haiku-5-5",
            "--phase1-model-map", "maps/routing.json",
            "--model", "claude-opus-5-5",
        ]
    )
    assert rc == 0
    assert spies["cmd_run"].calls == [
        (
            (NAME, "t-1", root),
            {
                "phase1_model": "claude-haiku-5-5",
                "phase1_model_map": "maps/routing.json",
                "model": "claude-opus-5-5",
                "effort": None,
                "phase1_effort": None,
            },
        )
    ]


@pytest.mark.parametrize(
    "flag,key",
    [
        ("--phase1-model", "phase1_model"),
        ("--phase1-model-map", "phase1_model_map"),
        ("--model", "model"),
    ],
)
def test_run_dispatch_forwards_one_model_flag_and_none_for_the_rest(spies, root, flag, key):
    main(["run", "--build", NAME, "--framework-root", str(root), flag, "given-value"])
    (args, kwargs), = spies["cmd_run"].calls
    assert args == (NAME, None, root)
    expected = {"phase1_model": None, "phase1_model_map": None, "model": None}
    expected[key] = "given-value"
    assert {k: kwargs[k] for k in expected} == expected


# --------------------------------------------------------------------------------------------
# REQUIRED 2, 3 — the effort flags
# --------------------------------------------------------------------------------------------


def test_run_dispatch_forwards_both_effort_flags(spies, root):
    main(
        [
            "run", "--build", NAME, "--framework-root", str(root),
            "--effort", "high", "--phase1-effort", "medium",
        ]
    )
    (args, kwargs), = spies["cmd_run"].calls
    assert kwargs["effort"] == "high"
    assert kwargs["phase1_effort"] == "medium"


@pytest.mark.parametrize("flag", ["--effort", "--phase1-effort"])
def test_run_refuses_an_unknown_effort(spies, root, flag):
    with pytest.raises(SystemExit):
        main(["run", "--build", NAME, "--framework-root", str(root), flag, "extreme"])
    assert spies["cmd_run"].calls == []


# --------------------------------------------------------------------------------------------
# init and plan dispatch
# --------------------------------------------------------------------------------------------


def test_init_dispatch_forwards_name_root_source_and_template(spies, root):
    rc = main(
        ["init", "new-build", "--framework-root", str(root), "--source", "src", "--template", "t"]
    )
    assert rc == 0
    assert spies["cmd_init"].calls == [
        (("new-build", root), {"source": "src", "template": "t", "scope": None})
    ]


def test_init_dispatch_defaults_source_and_template_to_none(spies, root):
    main(["init", "new-build", "--framework-root", str(root)])
    assert spies["cmd_init"].calls == [
        (("new-build", root), {"source": None, "template": None, "scope": None})
    ]


def test_plan_dispatch_forwards_directive_build_and_root(spies, root):
    spies["cmd_plan"].value = 6
    assert main(["plan", "--directive", "d.md", "--build", NAME, "--framework-root", str(root)]) == 6
    assert spies["cmd_plan"].calls == [((["d.md"], NAME, root), {})]


def test_plan_without_build_exits_two_before_dispatch(spies, root, capsys):
    assert main(["plan", "--directive", "d.md", "--framework-root", str(root)]) == 2
    assert "--build <name> is required" in capsys.readouterr().err
    assert spies["cmd_plan"].calls == []


def test_plan_without_directive_is_a_usage_error(spies, root):
    with pytest.raises(SystemExit):
        main(["plan", "--build", NAME, "--framework-root", str(root)])
    assert spies["cmd_plan"].calls == []


def test_dispatch_root_from_the_environment(spies, root, monkeypatch):
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))
    main(["run", "--build", NAME, "--thread", "t-1"])
    assert spies["cmd_run"].calls[0][0] == (NAME, "t-1", root)


# --------------------------------------------------------------------------------------------
# Errors through main
# --------------------------------------------------------------------------------------------


def test_run_with_no_thread_exits_two_through_main(root, monkeypatch, capsys):
    def refuse_flag(*args):
        raise AssertionError("preflight reached")

    monkeypatch.setattr(workflows, "preflight_flag", refuse_flag)
    assert main(["run", "--build", NAME, "--framework-root", str(root)]) == 2
    assert capsys.readouterr().err.startswith("error: no thread")


def test_run_framework_unavailable_exits_three_through_main(root, monkeypatch, capsys):
    from delta_console.framework import FrameworkUnavailable

    def unavailable(*args):
        raise FrameworkUnavailable("factory script not found: foreman.py")

    monkeypatch.setattr(workflows, "preflight_flag", unavailable)
    assert main(["run", "--build", NAME, "--framework-root", str(root), "--thread", "t"]) == 3
    assert "error: factory script not found" in capsys.readouterr().err


# --------------------------------------------------------------------------------------------
# REQUIRED 7 — Core's tests see Core's registrations alone
# --------------------------------------------------------------------------------------------


@pytest.fixture
def hook_setting_module(tmp_path, monkeypatch):
    """A command module, present in the commands package, whose `register` sets the hook."""
    extra = tmp_path / "extra-commands"
    extra.mkdir()
    (extra / f"{PROBE_MODULE}.py").write_text(
        "from delta_console import workflows\n\n\n"
        "def register(registry):\n"
        "    workflows.NEXT_REPORT = lambda root, project: ['set-by-a-later-module']\n"
    )
    monkeypatch.setattr(commands, "__path__", [*commands.__path__, str(extra)])
    yield
    sys.modules.pop(f"delta_console.commands.{PROBE_MODULE}", None)


@pytest.fixture
def plan_stubs(monkeypatch):
    monkeypatch.setattr(workflows, "preflight_flag", lambda root, key: "--build")

    async def run_script(root, key, script_args, on_line):
        on_line("Thread: probe-thread")
        return 0

    monkeypatch.setattr(workflows, "run_script", run_script)
    # The target's git (§4.5) is stubbed: this module reaches no subprocess.
    monkeypatch.setattr(workflows, "ensure_on_main_clean", lambda project_dir: None)
    monkeypatch.setattr(workflows, "create_delta_branch", lambda project_dir, project: "delta/x")
    monkeypatch.setattr(workflows, "planned_source", lambda root, project_dir, directive: None)
    # M9's scope check (tested in `test_scope.py`) finds no seed commit in these builds.
    monkeypatch.setitem(workflows.cmd_plan.__kwdefaults__, "scope", lambda project_dir, planned: None)
    monkeypatch.setattr(
        workflows,
        "_git",
        lambda project_dir, args: subprocess.CompletedProcess(args, 0, stdout="", stderr=""),
    )


def test_plan_through_main_prints_the_fixed_next_with_a_hook_module_present(
    root, hook_setting_module, plan_stubs, capsys
):
    assert main(["plan", "--directive", "d.md", "--build", NAME, "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert out.endswith(f"Next: deltactl run --build {NAME}\n")
    assert "set-by-a-later-module" not in out
    assert workflows.NEXT_REPORT is None


def test_unrestricted_discovery_would_register_the_hook_module(hook_setting_module):
    """The probe is live: the real discovery registers it and it sets the hook."""
    parser, registry = cli.build_parser()
    assert PROBE_MODULE in _REAL_DISCOVER(registry)
    assert workflows.NEXT_REPORT is not None
    assert workflows.NEXT_REPORT(Path("/x"), NAME) == ["set-by-a-later-module"]


def test_core_registers_init_plan_and_run(root):
    parser, registry = cli.build_parser()
    core.register(registry)
    assert {"init", "plan", "run"} <= set(registry.names())


# --------------------------------------------------------------------------------------------
# §4.5 — the revised parsers and the abort/finish dispatch
# --------------------------------------------------------------------------------------------


def test_core_registers_abort_and_finish(root):
    parser, registry = cli.build_parser()
    core.register(registry)
    assert {"abort", "finish"} <= set(registry.names())


def test_plan_dispatch_forwards_every_directive_in_order(spies, root):
    main(
        ["plan", "--directive", "b.md", "a.md", "--build", NAME, "--framework-root", str(root)]
    )
    assert spies["cmd_plan"].calls == [((["b.md", "a.md"], NAME, root), {})]


def test_run_with_a_bare_build_flag_is_a_usage_error(spies, root):
    with pytest.raises(SystemExit):
        main(["run", "--framework-root", str(root), "--build"])
    assert spies["cmd_run"].calls == []


def test_run_dispatch_without_build_forwards_none(spies, root):
    assert main(["run", "--framework-root", str(root)]) == 0
    assert spies["cmd_run"].calls[0][0] == (None, None, root)


def test_abort_dispatch_prints_the_pinned_branch(root, monkeypatch, capsys):
    calls = []

    def abort(project_dir):
        calls.append(project_dir)
        return "delta/20260101-000000-b1"

    monkeypatch.setattr(core, "abort_to_main", abort)
    assert main(["abort", "--build", NAME, "--framework-root", str(root)]) == 0
    assert calls == [root / "data" / NAME]
    assert "aborted delta/20260101-000000-b1 — WIP pinned (if any); now on main" in (
        capsys.readouterr().out
    )


def test_finish_dispatch_merges_the_checked_branch(root, monkeypatch, capsys):
    calls = []

    def require(project_dir, command):
        calls.append(("require", project_dir, command))
        return "delta/20260101-000000-b1"

    def merge(project_dir, branch):
        calls.append(("merge", project_dir, branch))

    monkeypatch.setattr(core, "require_delta_branch", require)
    monkeypatch.setattr(core, "merge_to_main", merge)
    assert main(["finish", "--build", NAME, "--framework-root", str(root)]) == 0
    target = root / "data" / NAME
    assert calls == [
        ("require", target, "finish"),
        ("merge", target, "delta/20260101-000000-b1"),
    ]
    assert "delta/20260101-000000-b1" in capsys.readouterr().out


# --------------------------------------------------------------------------------------------
# §4.1 over every Core command — each handler replaced (M7)
# --------------------------------------------------------------------------------------------

# Each leaf's argv with what it needs to parse, and the dispatcher main hands it to.
CORE_LEAVES = {
    "init": (["init", "new-build"], "_cmd_init"),
    "plan": (["plan", "--directive", "d"], "_cmd_plan"),
    "run": (["run"], "_cmd_run"),
    "follow": (["follow", NAME], "_cmd_follow"),
    "abort": (["abort"], "_cmd_abort"),
    "finish": (["finish"], "_cmd_finish"),
    "gate run": (["gate", "run"], "_cmd_gate_run"),
    "gate status": (["gate", "status"], "_cmd_gate_status"),
    "gate preflight": (["gate", "preflight"], "_cmd_gate_preflight"),
    "gate cleanup": (["gate", "cleanup"], "_cmd_gate_cleanup"),
    "reap": (["reap"], "_cmd_reap"),
}
BUILD_FLAG_LEAVES = [
    "plan", "run", "abort", "finish", "gate run", "gate status", "gate preflight", "gate cleanup",
]
BUILD_LEAVES = [*BUILD_FLAG_LEAVES, "follow"]


@pytest.fixture
def dispatched(monkeypatch):
    """Every Core dispatcher replaced by a recorder of the namespace `main` hands it."""
    calls: dict[str, list] = {}
    for _, dispatcher in CORE_LEAVES.values():
        calls[dispatcher] = []

        def record(args, _name=dispatcher):
            calls[_name].append(args)
            return 0

        monkeypatch.setattr(core, dispatcher, record)
    return calls


def _with_build(leaf: str, build: str) -> list[str]:
    argv, _ = CORE_LEAVES[leaf]
    if leaf == "follow":
        return ["follow", build]
    return [*argv, "--build", build]


def test_the_sweep_names_core_leaves_that_are_registered():
    parser, registry = cli.build_parser()
    core.register(registry)
    leaves = set(registry.names()) - {"gate"}
    leaves |= {f"gate {n}" for n in registry.group("gate").names()}
    assert set(CORE_LEAVES) <= leaves


@pytest.mark.parametrize("leaf", sorted(CORE_LEAVES))
def test_subcommand_flag_top_level_value_survives_on_every_core_leaf(dispatched, leaf):
    argv, dispatcher = CORE_LEAVES[leaf]
    extra = ["--build", NAME] if leaf in BUILD_FLAG_LEAVES else []
    assert main(["--framework-root", "/top-root-value", *argv, *extra]) == 0
    (args,) = dispatched[dispatcher]
    assert args.framework_root == "/top-root-value"


@pytest.mark.parametrize("leaf", sorted(CORE_LEAVES))
def test_subcommand_flag_subcommand_value_wins_on_every_core_leaf(dispatched, leaf):
    argv, dispatcher = CORE_LEAVES[leaf]
    extra = ["--build", NAME] if leaf in BUILD_FLAG_LEAVES else []
    assert main(
        ["--framework-root", "/top-root-value", *argv, *extra, "--framework-root", "/sub-root-value"]
    ) == 0
    (args,) = dispatched[dispatcher]
    assert args.framework_root == "/sub-root-value"


@pytest.mark.parametrize("leaf", sorted(CORE_LEAVES))
def test_subcommand_flag_given_only_after_the_subcommand_is_not_none(dispatched, leaf):
    argv, dispatcher = CORE_LEAVES[leaf]
    extra = ["--build", NAME] if leaf in BUILD_FLAG_LEAVES else []
    assert main([*argv, *extra, "--framework-root", "/sub-root-value"]) == 0
    (args,) = dispatched[dispatcher]
    assert args.framework_root == "/sub-root-value"


@pytest.mark.parametrize("leaf", BUILD_LEAVES)
def test_cwd_relative_build_path_reaches_every_core_handler_as_its_name(
    dispatched, root, monkeypatch, leaf
):
    monkeypatch.chdir(root)
    _, dispatcher = CORE_LEAVES[leaf]
    assert main([*_with_build(leaf, f"data/{NAME}"), "--framework-root", str(root)]) == 0
    (args,) = dispatched[dispatcher]
    assert args.build == NAME


@pytest.mark.parametrize("leaf", BUILD_FLAG_LEAVES)
def test_retired_project_on_every_core_build_leaf_exits_two_with_its_correction(
    dispatched, root, capsys, leaf
):
    argv, dispatcher = CORE_LEAVES[leaf]
    assert main([*argv, "--project", NAME, "--framework-root", str(root)]) == 2
    assert f"did you mean --build {NAME}?" in capsys.readouterr().err
    assert dispatched[dispatcher] == []


@pytest.mark.parametrize("leaf", BUILD_FLAG_LEAVES)
def test_retired_project_absent_from_every_core_build_leaf_help(dispatched, capsys, leaf):
    argv, _ = CORE_LEAVES[leaf]
    with pytest.raises(SystemExit):
        main([*argv, "--help"])
    out = capsys.readouterr().out
    assert "--build" in out
    assert "--project" not in out


# --------------------------------------------------------------------------------------------
# Mode 2 port (console-54-1): CO-3w39; the rename's no-thread line
# --------------------------------------------------------------------------------------------


def test_plan_requires_at_least_one_directive(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.parse_arguments(["plan", "--directive", "--build", "b1"])
    assert exc.value.code == 2
    assert "--directive" in capsys.readouterr().err


def test_run_with_no_thread_names_deltactl_plan_by_value(root, monkeypatch, capsys):
    monkeypatch.setattr(workflows, "preflight_flag", lambda *args: "--build")
    assert main(["run", "--build", NAME, "--framework-root", str(root)]) == 2
    assert capsys.readouterr().err == "error: no thread — run `deltactl plan` first or pass --thread\n"
