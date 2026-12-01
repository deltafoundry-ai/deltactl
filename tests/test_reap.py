"""Framework stack reaping (DeltaConsoleCore §4.7 REQUIRED 1–8).

Every `docker` call goes to `Daemon`, a fake `run` holding the daemon's state by value; no test
reaches a real daemon.
"""

from __future__ import annotations

import io
import subprocess
from pathlib import Path

import pytest

from delta_console import cli
from delta_console.cli import main
from delta_console.commands import core
from delta_console.reap import Stack, cmd_reap, framework_stacks, keep_reason, reap_stack


@pytest.fixture(autouse=True)
def no_live_boundary(monkeypatch):
    def refuse_run(*args, **kwargs):
        raise AssertionError(f"subprocess.run reached: {args!r}")

    monkeypatch.setattr(subprocess, "run", refuse_run)


@pytest.fixture(autouse=True)
def core_commands_only(monkeypatch):
    def discover_core(registry, package=None):
        core.register(registry)
        return ["core"]

    monkeypatch.setattr(cli, "discover_commands", discover_core)


def done(argv, rc=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(argv, rc, stdout=stdout, stderr=stderr)


class Daemon:
    """A fake `run` for `docker`: containers in listing order, networks and images by project."""

    def __init__(self, containers=(), *, networks=None, images=(), daemon_networks=4):
        # (id, name, state, modules source, compose project), in the daemon's listing order
        self.containers = list(containers)
        self.networks = dict(networks or {})
        self.images = set(images)
        self.daemon_networks = daemon_networks
        self.answers: dict[tuple[str, ...], object] = {}
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        answer = self.answers.get(tuple(argv))
        if answer == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
        if answer is not None:
            return answer
        assert argv[0] == "docker", argv
        args = argv[1:]
        if args == ["ps", "-aq"]:
            return done(argv, stdout="".join(f"{c[0]}\n" for c in self.containers))
        if args[0] == "inspect":
            ids = args[3:]
            lines = [
                f"/{name}\t{state}\t{source}\t{project}"
                for cid, name, state, source, project in self.containers
                if cid in ids
            ]
            return done(argv, stdout="\n".join(lines) + "\n")
        if args[:2] == ["network", "ls"] and "--filter" in args:
            project = args[args.index("--filter") + 1].split("=", 2)[2]
            return done(argv, stdout="".join(f"{n}\n" for n in self.networks.get(project, [])))
        if args == ["network", "ls", "-q"]:
            return done(argv, stdout="".join(f"n{i:04d}\n" for i in range(self.daemon_networks)))
        if args[:3] == ["image", "ls", "-q"]:
            found = args[3] in self.images
            return done(argv, stdout="sha256deadbeef\n" if found else "")
        if args[:2] == ["rm", "-f"] or args[:2] in (["network", "rm"], ["image", "rm"]):
            return done(argv)
        raise AssertionError(f"unexpected docker call: {argv!r}")

    def argvs(self):
        return [argv for argv, _ in self.calls]

    def removals(self):
        return [
            argv
            for argv in self.argvs()
            if argv[1:3] == ["rm", "-f"] or argv[1:3] in (["network", "rm"], ["image", "rm"])
        ]


@pytest.fixture
def fw(tmp_path):
    """The current framework root, a build of it, and a sibling sharing its string prefix."""
    root = tmp_path / "fw-root"
    (root / "data" / "b1").mkdir(parents=True)
    sibling = tmp_path / "fw-root-old"
    sibling.mkdir()
    return root.resolve(), sibling.resolve()


def _mixed_daemon(root: Path, sibling: Path, other: Path) -> Daemon:
    """The current root's stack, a build's, a running one, two reapable, a gate subject, strays."""
    return Daemon(
        [
            ("c1", "cur-delta-1", "exited", f"{root}/modules", "cur"),
            ("c2", "bld-delta-1", "exited", f"{root}/data/b1/modules", "bld"),
            ("c3", "live-delta-1", "running", f"{other}/live/modules", "live"),
            ("c4", "old-delta-1", "exited", f"{sibling}/modules", "old"),
            ("c5", "gone-delta-1", "exited", f"{other}/gone/modules", "gone"),
            ("c6", "subj-delta-1", "exited", f"{other}/x/data/b9/data/s1/modules", "subj"),
            ("c7", "plain-db-1", "exited", "", "plain"),
            ("c8", "loose-1", "exited", f"{other}/loose/modules", ""),
        ],
        networks={
            "cur": ["cur_default"],
            "bld": ["bld_default"],
            "live": ["live_default"],
            "old": ["old_default"],
            "gone": ["gone_default"],
            "subj": ["subj_default"],
        },
        images={"cur-delta", "bld-delta", "live-delta", "old-delta", "subj-delta"},
    )


# --------------------------------------------------------------------------------------------
# REQUIRED 1 — discovery
# --------------------------------------------------------------------------------------------


def test_01_stacks_group_by_project_with_root_containers_networks_and_image():
    daemon = Daemon(
        [
            ("i1", "zz-web-1", "exited", "/srv/zz-tree/modules", "zz"),
            ("i2", "subject-1", "running", "/srv/fw/data/b1/data/sub/modules", "subj"),
            # project pp: the daemon lists zeta first, though alpha sorts first
            ("i3", "pp-zeta-1", "exited", "/srv/pp-first/modules", "pp"),
            ("i4", "no-mount-1", "running", "", "nomount"),
            ("i5", "no-project-1", "exited", "/srv/np/modules", ""),
            ("i6", "pp-alpha-1", "running", "/srv/pp-second/modules", "pp"),
            ("i7", "other-src-1", "exited", "/srv/elsewhere/app", "oddsrc"),
        ],
        networks={"pp": ["pp_zz", "pp_aa"], "zz": ["zz_default"], "subj": ["subj_default"]},
        images={"pp-delta", "subj-delta"},
    )
    stacks = framework_stacks(daemon)
    assert stacks == [
        Stack(
            project="pp",
            root="/srv/pp-first",
            containers=["pp-alpha-1", "pp-zeta-1"],
            running=True,
            networks=["pp_aa", "pp_zz"],
            image="pp-delta",
        ),
        Stack(
            project="zz",
            root="/srv/zz-tree",
            containers=["zz-web-1"],
            running=False,
            networks=["zz_default"],
            image=None,
        ),
    ]


# --------------------------------------------------------------------------------------------
# REQUIRED 2 — what is kept
# --------------------------------------------------------------------------------------------


def _stack(root, *, running=False):
    return Stack(project="p", root=str(root), containers=["p-1"], running=running, networks=[], image=None)


def test_02_kept_stacks_carry_their_reasons_and_a_prefix_sibling_is_reapable(fw, tmp_path):
    root, sibling = fw
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    assert keep_reason(_stack(root), root) == "the current framework root"
    assert keep_reason(_stack(root / "data" / "b1"), root) == "a build of the current framework root"
    assert keep_reason(_stack(elsewhere, running=True), root) == "a container is running"
    assert str(sibling).startswith(str(root))
    assert keep_reason(_stack(sibling), root) is None
    assert keep_reason(_stack(elsewhere), root) is None


def test_02_a_stopped_stack_spelled_through_a_symlink_is_kept(fw, tmp_path):
    root, _ = fw
    link = tmp_path / "fw-link"
    link.symlink_to(root, target_is_directory=True)
    assert keep_reason(_stack(link), root) == "the current framework root"
    assert keep_reason(_stack(link / "data" / "b1"), root) == "a build of the current framework root"
    # the framework root itself spelled through the link
    assert keep_reason(_stack(root), link) == "the current framework root"
    assert keep_reason(_stack(root / "data" / "b1"), link) == "a build of the current framework root"


# --------------------------------------------------------------------------------------------
# REQUIRED 3 — the dry run
# --------------------------------------------------------------------------------------------


def test_03_without_yes_every_stack_is_listed_and_nothing_is_removed(fw, tmp_path):
    root, sibling = fw
    other = tmp_path / "other"
    daemon = _mixed_daemon(root, sibling, other)
    out = io.StringIO()
    assert cmd_reap(root, out=out, run=daemon) == 0
    assert out.getvalue().splitlines() == [
        f"=== deltactl reap (framework root {root})",
        f"[keep (a build of the current framework root)] bld  {root}/data/b1  "
        "containers 1, networks 1, image bld-delta",
        f"[keep (the current framework root)] cur  {root}  containers 1, networks 1, image cur-delta",
        f"[reap] gone  {other}/gone  containers 1, networks 1, image —",
        f"[keep (a container is running)] live  {other}/live  "
        "containers 1, networks 1, image live-delta",
        f"[reap] old  {sibling}  containers 1, networks 1, image old-delta",
        "=== 2 stack(s) to reap; pass --yes to remove them",
    ]
    assert daemon.removals() == []
    assert ["docker", "network", "ls", "-q"] not in daemon.argvs()


# --------------------------------------------------------------------------------------------
# REQUIRED 4 — the reap, in order
# --------------------------------------------------------------------------------------------


def test_04_with_yes_each_reapable_stack_loses_container_network_then_image(fw, tmp_path):
    root, sibling = fw
    other = tmp_path / "other"
    daemon = _mixed_daemon(root, sibling, other)
    out = io.StringIO()
    assert cmd_reap(root, yes=True, out=out, run=daemon) == 0
    assert daemon.removals() == [
        ["docker", "rm", "-f", "gone-delta-1"],
        ["docker", "network", "rm", "gone_default"],
        ["docker", "rm", "-f", "old-delta-1"],
        ["docker", "network", "rm", "old_default"],
        ["docker", "image", "rm", "old-delta"],
    ]
    assert out.getvalue().splitlines()[-1] == (
        "=== reaped 2 stack(s), 0 removal(s) failed; 4 networks on the daemon"
    )


def test_04_reap_stack_orders_several_containers_and_networks():
    daemon = Daemon()
    stack = Stack("p", "/srv/p", ["p-a", "p-b"], False, ["p_a", "p_b"], "p-delta")
    assert reap_stack(stack, daemon) == []
    assert daemon.removals() == [
        ["docker", "rm", "-f", "p-a"],
        ["docker", "rm", "-f", "p-b"],
        ["docker", "network", "rm", "p_a"],
        ["docker", "network", "rm", "p_b"],
        ["docker", "image", "rm", "p-delta"],
    ]


# --------------------------------------------------------------------------------------------
# REQUIRED 5 — a failed or timed-out removal
# --------------------------------------------------------------------------------------------


def _three_reapable(other: Path) -> Daemon:
    return Daemon(
        [
            (f"i{p}", f"{p}-delta-1", "exited", f"{other}/{p}/modules", p)
            for p in ("aa", "bb", "cc")
        ],
        networks={p: [f"{p}_default"] for p in ("aa", "bb", "cc")},
        images={"aa-delta", "bb-delta", "cc-delta"},
    )


def _all_removals(*projects):
    found = []
    for p in projects:
        found += [
            ["docker", "rm", "-f", f"{p}-delta-1"],
            ["docker", "network", "rm", f"{p}_default"],
            ["docker", "image", "rm", f"{p}-delta"],
        ]
    return found


def test_05_a_failed_removal_is_reported_and_the_rest_are_reaped(fw, tmp_path):
    root, _ = fw
    daemon = _three_reapable(tmp_path / "other")
    failing = ("docker", "network", "rm", "bb_default")
    daemon.answers[failing] = done(list(failing), rc=1, stderr="network has active endpoints\n")
    out = io.StringIO()
    assert cmd_reap(root, yes=True, out=out, run=daemon) == 1
    assert daemon.removals() == _all_removals("aa", "bb", "cc")
    lines = out.getvalue().splitlines()
    assert "[FAILED] bb: network rm bb_default: network has active endpoints" in lines
    assert lines[-1] == "=== reaped 3 stack(s), 1 removal(s) failed; 4 networks on the daemon"


def test_05_a_timed_out_removal_is_a_failed_line_and_later_removals_run(fw, tmp_path):
    root, _ = fw
    daemon = _three_reapable(tmp_path / "other")
    daemon.answers[("docker", "rm", "-f", "bb-delta-1")] = "timeout"
    out = io.StringIO()
    assert cmd_reap(root, yes=True, out=out, run=daemon) == 1
    assert daemon.removals() == _all_removals("aa", "bb", "cc")
    text = out.getvalue()
    assert "[FAILED] bb: rm -f bb-delta-1: timed out after 60s" in text.splitlines()
    assert "Traceback" not in text
    assert text.splitlines()[-1] == (
        "=== reaped 3 stack(s), 1 removal(s) failed; 4 networks on the daemon"
    )


# --------------------------------------------------------------------------------------------
# REQUIRED 6 — the subcommand
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("flags,expected", [([], False), (["--yes"], True)])
def test_06_reap_dispatches_with_root_and_yes(fw, monkeypatch, flags, expected):
    root, _ = fw
    calls = []

    def spy(framework_root, **kwargs):
        calls.append((framework_root, kwargs))
        return 0

    monkeypatch.setattr(core, "cmd_reap", spy)
    assert main(["reap", "--framework-root", str(root), *flags]) == 0
    assert calls == [(root, {"yes": expected})]


# --------------------------------------------------------------------------------------------
# REQUIRED 7 — a daemon that does not answer
# --------------------------------------------------------------------------------------------


def test_07_docker_ps_failure_raises_before_any_stack_is_listed(fw, tmp_path):
    root, sibling = fw
    daemon = _mixed_daemon(root, sibling, tmp_path / "other")
    daemon.answers[("docker", "ps", "-aq")] = done(
        ["docker", "ps", "-aq"], rc=1, stderr="Cannot connect to the Docker daemon"
    )
    out = io.StringIO()
    with pytest.raises(RuntimeError, match="Cannot connect"):
        cmd_reap(root, yes=True, out=out, run=daemon)
    assert daemon.argvs() == [["docker", "ps", "-aq"]]
    assert "stack(s)" not in out.getvalue()
    assert "[reap]" not in out.getvalue()


# --------------------------------------------------------------------------------------------
# REQUIRED 8 — every call's stdin and timeout, by value
# --------------------------------------------------------------------------------------------


def _expected_timeout(argv):
    args = argv[1:]
    if args == ["ps", "-aq"]:
        return 30
    if args[0] == "inspect":
        return 60
    if args[:2] in (["network", "ls"], ["image", "ls"]):
        return 30
    if args[:2] == ["rm", "-f"] or args[:2] in (["network", "rm"], ["image", "rm"]):
        return 60
    raise AssertionError(f"unclassified call {argv!r}")


def test_08_every_docker_call_carries_devnull_and_its_timeout(fw, tmp_path):
    root, sibling = fw
    daemon = _mixed_daemon(root, sibling, tmp_path / "other")
    cmd_reap(root, yes=True, out=io.StringIO(), run=daemon)
    kinds = {tuple(argv[1:3]) for argv in daemon.argvs()}
    assert {("ps", "-aq"), ("network", "ls"), ("image", "ls"), ("rm", "-f"),
            ("network", "rm"), ("image", "rm")} <= kinds
    assert any(argv[1] == "inspect" for argv in daemon.argvs())
    assert ["docker", "network", "ls", "-q"] in daemon.argvs()
    for argv, kwargs in daemon.calls:
        assert kwargs.get("stdin") == subprocess.DEVNULL, argv
        assert kwargs.get("timeout") == _expected_timeout(argv), argv


def test_08_a_failed_closing_network_count_raises_and_prints_no_count(fw, tmp_path):
    root, sibling = fw
    daemon = _mixed_daemon(root, sibling, tmp_path / "other")
    closing = ("docker", "network", "ls", "-q")
    daemon.answers[closing] = done(list(closing), rc=1, stderr="daemon went away")
    out = io.StringIO()
    with pytest.raises(RuntimeError):
        cmd_reap(root, yes=True, out=out, run=daemon)
    assert daemon.removals() != []
    assert "networks on the daemon" not in out.getvalue()
