"""`deltactl reap`: stack discovery, retention, removal and the command driver.

No test reaches a real docker daemon: every boundary is the `FakeDaemon` `run`, and any other
`subprocess.run` raises at once.
"""

import io
import os
import subprocess

import pytest

from delta_console import cli, reap
from delta_console.commands import core
from delta_console.reap import Stack


@pytest.fixture(autouse=True)
def _no_real_boundary(monkeypatch, tmp_path_factory):
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))

    def boom(*args, **kwargs):
        raise AssertionError(f"a real subprocess was started: {args!r}")

    monkeypatch.setattr(subprocess, "run", boom)


class FakeDaemon:
    """A docker daemon answering `ps -aq`, `inspect`, `network ls`, `image ls` and removals."""

    def __init__(self):
        self.containers: list[dict] = []  # in the daemon's listing order
        self.networks: dict[str, str] = {}  # network name -> compose project
        self.images: set[str] = set()
        self.calls: list[tuple[list[str], dict]] = []
        self.listing_failures: dict[tuple, str] = {}  # argv-after-docker prefix -> stderr
        self.removal_failures: dict[tuple, str] = {}  # argv-after-docker -> stderr
        self.removal_timeouts: set[tuple] = set()

    def add(self, name, source, project, state="exited"):
        self.containers.append(
            {"name": name, "state": state, "source": source, "project": project}
        )

    def argvs(self):
        return [tuple(argv[1:]) for argv, _ in self.calls]

    def removals(self):
        return [a for a in self.argvs()
                if a[0] == "rm" or a[:2] in (("network", "rm"), ("image", "rm"))]

    def _done(self, argv, out="", err="", rc=0):
        return subprocess.CompletedProcess(argv, rc, stdout=out, stderr=err)

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        assert argv[0] == "docker"
        rest = tuple(argv[1:])
        for prefix, stderr in self.listing_failures.items():
            if rest[: len(prefix)] == prefix:
                return self._done(argv, err=stderr, rc=1)
        if rest == ("ps", "-aq"):
            return self._done(argv, "".join(f"id{i}\n" for i in range(len(self.containers))))
        if rest[0] == "inspect":
            rows = [
                f"/{c['name']}\t{c['state']}\t{c['source']}\t{c['project']}\n"
                for c in self.containers
            ]
            return self._done(argv, "".join(rows))
        if rest[:2] == ("network", "ls") and "--filter" in rest:
            label = rest[rest.index("--filter") + 1]
            project = label.split("=", 2)[2]
            return self._done(
                argv, "".join(f"{n}\n" for n, p in sorted(self.networks.items()) if p == project)
            )
        if rest == ("network", "ls", "-q"):
            return self._done(argv, "".join(f"nid-{n}\n" for n in sorted(self.networks)))
        if rest[:3] == ("image", "ls", "-q"):
            return self._done(argv, "sha256:abc123\n" if rest[3] in self.images else "")
        if rest in self.removal_timeouts:
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
        if rest in self.removal_failures:
            return self._done(argv, err=self.removal_failures[rest] + "\n", rc=1)
        if rest[:2] == ("rm", "-f"):
            self.containers = [c for c in self.containers if c["name"] != rest[2]]
        elif rest[:2] == ("network", "rm"):
            self.networks.pop(rest[2], None)
        elif rest[:2] == ("image", "rm"):
            assert rest[2:] == (rest[2],), "image rm must take no flag"
            self.images.discard(rest[2])
        else:
            raise AssertionError(f"unexpected docker call {rest!r}")
        return self._done(argv)


def stack(project="p", root="/r", *, containers=("c",), running=False, networks=("n",), image=None):
    return Stack(project, root, list(containers), running, list(networks), image)


# --- §4.7 (1): stack discovery ---------------------------------------------------------------


def test_1_stacks_group_by_project_and_skip_non_stacks():
    d = FakeDaemon()
    d.add("zeta", "/fw/a/modules", "alpha")  # listed first, sorts last: its mount is the root
    d.add("alpha-c", "/fw/other/modules", "alpha")
    d.add("beta-c", "/fw/b/modules", "beta")
    d.add("subject", "/fw/data/b1/data/s1/modules", "subj")  # a gate subject
    d.add("nomod", "/fw/c/code", "gamma")  # not a modules mount
    d.add("nomount", "", "delta")
    d.add("noproj", "/fw/e/modules", "")
    d.networks.update({"alpha_default": "alpha", "alpha_extra": "alpha", "beta_default": "beta"})
    d.networks["unrelated_default"] = "other"
    d.images.add("alpha-delta")
    assert reap.framework_stacks(run=d) == [
        Stack("alpha", "/fw/a", ["alpha-c", "zeta"], False, ["alpha_default", "alpha_extra"],
              "alpha-delta"),
        Stack("beta", "/fw/b", ["beta-c"], False, ["beta_default"], None),
    ]


def test_1_running_is_true_when_any_container_runs():
    d = FakeDaemon()
    d.add("a", "/fw/a/modules", "p", state="exited")
    d.add("b", "/fw/a/modules", "p", state="running")
    d.add("c", "/fw/b/modules", "q", state="exited")
    found = {s.project: s for s in reap.framework_stacks(run=d)}
    assert found["p"].running is True
    assert found["q"].running is False


def test_1_image_is_looked_up_by_name_and_answered_by_id():
    d = FakeDaemon()
    d.add("a", "/fw/a/modules", "p")
    d.images.add("other-delta")
    assert reap.framework_stacks(run=d)[0].image is None
    assert ("image", "ls", "-q", "p-delta") in d.argvs()
    d.images.add("p-delta")
    assert reap.framework_stacks(run=d)[0].image == "p-delta"


def test_1_empty_daemon_gives_no_stack():
    assert reap.framework_stacks(run=FakeDaemon()) == []


def test_1_stacks_are_sorted_by_project():
    d = FakeDaemon()
    d.add("x", "/fw/z/modules", "zz")
    d.add("y", "/fw/a/modules", "aa")
    assert [s.project for s in reap.framework_stacks(run=d)] == ["aa", "zz"]


def test_1_network_listing_is_an_argv_list_after_docker():
    d = FakeDaemon()
    d.add("x", "/fw/z/modules", "zz")
    reap.framework_stacks(run=d)
    assert [
        "docker", "network", "ls", "--filter", "label=com.docker.compose.project=zz",
        "--format", "{{.Name}}",
    ] in [argv for argv, _ in d.calls]


# --- §4.7 (2): retention ---------------------------------------------------------------------


@pytest.fixture
def fw(tmp_path):
    root = tmp_path / "fw"
    (root / "data" / "b1").mkdir(parents=True)
    (root / "elsewhere" / "b1").mkdir(parents=True)
    (tmp_path / "fw-sibling").mkdir()
    return root


def test_2_the_current_root_is_kept(fw):
    assert reap.keep_reason(stack(root=str(fw)), fw) == "the current framework root"


def test_2_a_build_of_the_root_is_kept(fw):
    got = reap.keep_reason(stack(root=str(fw / "data" / "b1")), fw)
    assert got == "a build of the current framework root"


def test_2_a_running_stack_elsewhere_is_kept(fw, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    assert reap.keep_reason(stack(root=str(other), running=True), fw) == "a container is running"
    assert reap.keep_reason(stack(root=str(other), running=False), fw) is None


def test_2_reasons_come_in_their_order(fw):
    assert reap.keep_reason(stack(root=str(fw), running=True), fw) == "the current framework root"
    got = reap.keep_reason(stack(root=str(fw / "data" / "b1"), running=True), fw)
    assert got == "a build of the current framework root"


def test_2_a_string_prefix_sibling_is_reapable(fw, tmp_path):
    sibling = tmp_path / "fw-sibling"
    assert str(sibling).startswith(str(fw))
    assert reap.keep_reason(stack(root=str(sibling)), fw) is None
    nested = fw.parent / "fw-sibling" / "data" / "b1"
    nested.mkdir(parents=True)
    assert reap.keep_reason(stack(root=str(nested)), fw) is None


def test_2_a_tree_under_the_root_but_not_its_data_is_reapable(fw):
    assert reap.keep_reason(stack(root=str(fw / "elsewhere" / "b1")), fw) is None


def test_2_symlinked_roots_are_kept_with_the_same_reasons(fw, tmp_path):
    link = tmp_path / "link"
    os.symlink(fw, link)
    assert reap.keep_reason(stack(root=str(link)), fw) == "the current framework root"
    assert reap.keep_reason(stack(root=str(link / "data" / "b1")), fw) == (
        "a build of the current framework root"
    )
    # and the framework root itself given through the link
    assert reap.keep_reason(stack(root=str(fw)), link) == "the current framework root"
    assert reap.keep_reason(stack(root=str(fw / "data" / "b1")), link) == (
        "a build of the current framework root"
    )


# --- command driver fixtures -----------------------------------------------------------------


@pytest.fixture
def daemon(fw, tmp_path):
    """A kept root stack, a kept build, a running stack, two reapable stacks and a subject."""
    d = FakeDaemon()
    stale = tmp_path / "stale"
    d.add("root-c", f"{fw}/modules", "rootp")
    d.add("build-c", f"{fw}/data/b1/modules", "buildp")
    d.add("live-c", f"{tmp_path}/live/modules", "livep", state="running")
    d.add("old1-c", f"{stale}/one/modules", "old1")
    d.add("old2-c", f"{stale}/two/modules", "old2")
    d.add("subj-c", f"{fw}/data/b1/data/s1/modules", "subjp")
    d.add("stranger", "/elsewhere/not-a-stack", "")
    for project in ("rootp", "buildp", "livep", "old1", "old2", "subjp"):
        d.networks[f"{project}_default"] = project
        d.images.add(f"{project}-delta")
    return d


def run_cmd(fw, d, *, yes=False):
    out = io.StringIO()
    rc = reap.cmd_reap(fw.resolve(), yes=yes, out=out, run=d)
    return rc, out.getvalue()


# --- §4.7 (3): dry run -----------------------------------------------------------------------


def test_3_dry_run_lists_every_stack_and_removes_nothing(fw, daemon, tmp_path):
    before = list(daemon.containers)
    rc, text = run_cmd(fw, daemon)
    assert rc == 0
    root = fw.resolve()
    assert text.splitlines() == [
        f"=== deltactl reap (framework root {root})",
        f"[keep (a build of the current framework root)] buildp  {fw}/data/b1  "
        "containers 1, networks 1, image buildp-delta",
        f"[keep (a container is running)] livep  {tmp_path}/live  "
        "containers 1, networks 1, image livep-delta",
        f"[reap] old1  {tmp_path}/stale/one  containers 1, networks 1, image old1-delta",
        f"[reap] old2  {tmp_path}/stale/two  containers 1, networks 1, image old2-delta",
        f"[keep (the current framework root)] rootp  {fw}  "
        "containers 1, networks 1, image rootp-delta",
        "=== 2 stack(s) to reap; pass --yes to remove them",
    ]
    assert daemon.containers == before
    assert daemon.removals() == []


def test_3_an_absent_image_prints_a_dash(fw):
    d = FakeDaemon()
    d.add("c", f"{fw.parent}/stale/modules", "old")
    _, text = run_cmd(fw, d)
    assert "containers 1, networks 0, image —" in text


def test_3_an_empty_daemon_lists_nothing_and_returns_0(fw):
    rc, text = run_cmd(fw, FakeDaemon())
    assert rc == 0
    assert text.splitlines()[-1] == "=== 0 stack(s) to reap; pass --yes to remove them"


# --- §4.7 (4): removal sequence --------------------------------------------------------------


def test_4_yes_removes_container_then_network_then_image(fw, daemon):
    rc, text = run_cmd(fw, daemon, yes=True)
    assert rc == 0
    assert daemon.removals() == [
        ("rm", "-f", "old1-c"), ("network", "rm", "old1_default"), ("image", "rm", "old1-delta"),
        ("rm", "-f", "old2-c"), ("network", "rm", "old2_default"), ("image", "rm", "old2-delta"),
    ]
    assert {c["name"] for c in daemon.containers} == {
        "root-c", "build-c", "live-c", "subj-c", "stranger"
    }
    assert set(daemon.images) == {"rootp-delta", "buildp-delta", "livep-delta", "subjp-delta"}
    assert "old1_default" not in daemon.networks and "rootp_default" in daemon.networks
    assert text.splitlines()[-1] == "=== reaped 2 stack(s), 0 removal(s) failed; 4 networks on the daemon"


def test_4_a_stack_with_no_image_runs_no_image_removal(fw):
    d = FakeDaemon()
    d.add("c", f"{fw.parent}/stale/modules", "old")
    d.networks["old_default"] = "old"
    run_cmd(fw, d, yes=True)
    assert not any(a[:2] == ("image", "rm") for a in d.argvs())


# --- §4.7 (5): faults ------------------------------------------------------------------------


def test_5_a_failed_removal_is_reported_and_the_rest_still_run(fw, daemon):
    daemon.removal_failures[("rm", "-f", "old1-c")] = "no such container"
    rc, text = run_cmd(fw, daemon, yes=True)
    assert rc == 1
    assert "[FAILED] old1: rm -f old1-c: no such container" in text.splitlines()
    assert ("network", "rm", "old1_default") in daemon.argvs()
    assert ("image", "rm", "old1-delta") in daemon.argvs()
    assert ("rm", "-f", "old2-c") in daemon.argvs()
    assert "old2-delta" not in daemon.images
    assert text.splitlines()[-1].startswith("=== reaped 2 stack(s), 1 removal(s) failed; ")


def test_5_the_stack_after_the_failing_one_is_reaped_too(fw, daemon):
    daemon.removal_failures[("network", "rm", "old2_default")] = "in use"
    rc, text = run_cmd(fw, daemon, yes=True)
    assert rc == 1
    assert ("image", "rm", "old2-delta") in daemon.argvs()
    assert "old1-delta" not in daemon.images
    assert "[FAILED] old2: network rm old2_default: in use" in text


def test_5_a_timeout_is_a_failed_line_and_later_removals_run(fw, daemon):
    daemon.removal_timeouts.add(("rm", "-f", "old1-c"))
    rc, text = run_cmd(fw, daemon, yes=True)
    assert rc == 1
    assert "[FAILED] old1: rm -f old1-c: timed out after 60s" in text.splitlines()
    assert ("network", "rm", "old1_default") in daemon.argvs()
    assert ("image", "rm", "old1-delta") in daemon.argvs()
    assert "=== reaped 2 stack(s), 1 removal(s) failed" in text.splitlines()[-1]


def test_5_reap_stack_collects_every_error():
    d = FakeDaemon()
    d.removal_failures[("rm", "-f", "a")] = "x"
    d.removal_timeouts.add(("image", "rm", "i"))
    errors = reap.reap_stack(stack(containers=("a", "b"), networks=("n",), image="i"), d)
    assert errors == ["rm -f a: x", "image rm i: timed out after 60s"]


# --- §4.7 (6): dispatch ----------------------------------------------------------------------


@pytest.fixture
def core_only(monkeypatch):
    monkeypatch.setattr(
        cli, "discover_commands", lambda registry, package=None: core.register(registry) or ["core"]
    )


@pytest.mark.parametrize("flags,yes", [([], False), (["--yes"], True)])
def test_6_main_dispatches_with_the_root_and_yes(monkeypatch, core_only, fw, flags, yes):
    seen = []
    monkeypatch.setattr(core, "cmd_reap", lambda **kw: seen.append(kw) or 0)
    assert cli.main(["reap", "--framework-root", str(fw), *flags]) == 0
    assert seen == [{"framework_root": fw.resolve(), "yes": yes}]


def test_6_the_exit_code_reaches_main(monkeypatch, core_only, fw):
    monkeypatch.setattr(core, "cmd_reap", lambda **kw: 1)
    assert cli.main(["reap", "--framework-root", str(fw)]) == 1


def test_6_reap_is_registered_with_its_help(core_only):
    parser, registry = cli.build_parser()
    core.register(registry)
    assert "reap" in registry.names()
    assert cli.parse_arguments(["reap"]).yes is False


# --- §4.7 (7): a daemon that does not answer -------------------------------------------------


def test_7_a_failed_ps_raises_before_any_stack_is_listed(fw, daemon):
    daemon.listing_failures[("ps", "-aq")] = "daemon down"
    out = io.StringIO()
    with pytest.raises(RuntimeError, match="daemon down"):
        reap.cmd_reap(fw.resolve(), out=out, run=daemon)
    assert out.getvalue() == ""
    with pytest.raises(RuntimeError, match="daemon down"):
        reap.cmd_reap(fw.resolve(), yes=True, out=out, run=daemon)
    assert out.getvalue() == ""


def test_7_a_failed_network_listing_raises(daemon):
    daemon.listing_failures[("network", "ls", "--filter")] = "daemon down"
    with pytest.raises(RuntimeError, match="daemon down"):
        reap.framework_stacks(run=daemon)


def test_7_a_failed_image_listing_raises(daemon):
    daemon.listing_failures[("image", "ls")] = "daemon down"
    with pytest.raises(RuntimeError, match="daemon down"):
        reap.framework_stacks(run=daemon)


# --- §4.7 (8): flags by value ----------------------------------------------------------------


def test_8_every_call_carries_devnull_and_its_timeout(fw, daemon):
    run_cmd(fw, daemon, yes=True)
    assert daemon.calls
    for argv, kwargs in daemon.calls:
        assert kwargs["stdin"] == subprocess.DEVNULL, argv
        rest = argv[1:]
        if rest == ["ps", "-aq"] or rest[:2] == ["network", "ls"] or rest[:2] == ["image", "ls"]:
            assert kwargs["timeout"] == 30, argv
        else:
            assert kwargs["timeout"] == 60, argv
    kinds = {tuple(argv[1:3]) for argv, _ in daemon.calls}
    assert {("ps", "-aq"), ("network", "ls"), ("image", "ls"), ("rm", "-f"), ("network", "rm"),
            ("image", "rm"), ("inspect", "--format")} <= kinds
    # the closing count is the last call, a listing
    assert daemon.calls[-1][0] == ["docker", "network", "ls", "-q"]
    assert daemon.calls[-1][1]["timeout"] == 30


def test_8_a_failed_closing_count_raises_and_prints_no_summary(fw, daemon):
    daemon.listing_failures[("network", "ls", "-q")] = "daemon down"
    out = io.StringIO()
    with pytest.raises(RuntimeError, match="daemon down"):
        reap.cmd_reap(fw.resolve(), yes=True, out=out, run=daemon)
    assert "networks on the daemon" not in out.getvalue()


def test_reap_never_forces_an_image_removal_or_touches_the_disk(fw, daemon):
    run_cmd(fw, daemon, yes=True)
    assert ("image", "rm", "-f") not in [a[:3] for a in daemon.argvs()]
    assert (fw / "data" / "b1").is_dir() and (fw / "elsewhere" / "b1").is_dir()
