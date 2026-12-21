"""§4.7 1-8: framework stack discovery, retention, teardown and `reap`. No real docker."""

import subprocess
from pathlib import Path

import pytest

from delta_console import cli, reap
from delta_console.commands import core
from delta_console.reap import Stack, cmd_reap, framework_stacks, keep_reason, reap_stack


@pytest.fixture(autouse=True)
def _no_boundary(monkeypatch):
    """A stray real subprocess fails at once; every test passes its own fake `run`."""

    def unreachable(*args, **kwargs):
        raise AssertionError(f"a boundary was reached: {args}")

    monkeypatch.setattr(subprocess, "run", unreachable)


def done(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout=stdout, stderr=stderr)


class Daemon:
    """A fake docker daemon: containers, per-project networks and images, a log of every call."""

    def __init__(self, containers=(), networks=None, images=(), fail=None, all_networks=("n-a", "n-b")):
        self.containers = list(containers)  # (name, state, modules_source, project)
        self.networks = networks or {}
        self.images = set(images)
        self.fail = fail or {}  # argv-prefix tuple -> ("code", stderr) or an exception
        self.all_networks = list(all_networks)
        self.calls = []  # (argv, kwargs)

    @property
    def removals(self):
        return [argv for argv, _ in self.calls if argv[1] in ("rm", "network", "image") and "ls" not in argv]

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        for prefix, outcome in self.fail.items():
            if tuple(argv[: len(prefix)]) == prefix:
                if isinstance(outcome, Exception):
                    raise outcome
                return done(code=outcome[0], stderr=outcome[1])
        if argv[:3] == ["docker", "ps", "-aq"]:
            return done("".join(f"id{i}\n" for i in range(len(self.containers))))
        if argv[:2] == ["docker", "inspect"]:
            lines = [f"/{n}\t{s}\t{src}\t{p}" for n, s, src, p in self.containers]
            return done("\n".join(lines) + "\n")
        if argv[:3] == ["docker", "network", "ls"] and "-q" not in argv:
            project = argv[4].rsplit("=", 1)[1]
            return done("".join(f"{n}\n" for n in self.networks.get(project, [])))
        if argv[:3] == ["docker", "network", "ls"]:
            return done("".join(f"{n}\n" for n in self.all_networks))
        if argv[:3] == ["docker", "image", "ls"]:
            return done("abc123\n" if argv[-1] in self.images else "")
        return done()


def mount(name, root, project="p", state="exited"):
    return (name, state, f"{root}/modules", project)


# ---- 1 ----------------------------------------------------------------------------------------


def test_1_stacks_group_by_project_and_are_sorted():
    daemon = Daemon(
        containers=[
            mount("zz-web", "/r-b", "beta"),
            mount("aa-db", "/r-a", "alpha"),
            mount("zz-db", "/r-a", "alpha"),
        ],
        networks={"alpha": ["alpha_b", "alpha_a"], "beta": ["beta_default"]},
        images={"alpha-delta"},
    )
    stacks = framework_stacks(run=daemon)
    assert stacks == [
        Stack("alpha", "/r-a", ["aa-db", "zz-db"], False, ["alpha_a", "alpha_b"], "alpha-delta"),
        Stack("beta", "/r-b", ["zz-web"], False, ["beta_default"], None),
    ]


def test_1_a_gate_subject_a_non_modules_mount_and_a_projectless_container_are_in_no_stack():
    daemon = Daemon(
        containers=[
            ("subj", "running", "/r/data/b1/data/s1/modules", "subjproj"),
            ("plain", "running", "/r-x/other", "plainproj"),
            ("nomount", "running", "", "emptyproj"),
            ("loose", "running", "/r-y/modules", ""),
            mount("kept", "/r-k", "keptproj"),
        ]
    )
    assert [s.project for s in framework_stacks(run=daemon)] == ["keptproj"]


def test_1_the_root_comes_from_the_container_the_daemon_lists_first_not_the_first_sorted():
    containers = [mount("zz-first", "/r-first", "p"), mount("aa-second", "/r-second", "p")]
    (stack,) = framework_stacks(run=Daemon(containers=containers))
    assert stack.root == "/r-first" and stack.containers == ["aa-second", "zz-first"]
    (flipped,) = framework_stacks(run=Daemon(containers=containers[::-1]))
    assert flipped.root == "/r-second"


def test_1_an_empty_daemon_gives_no_stack():
    daemon = Daemon()
    assert framework_stacks(run=daemon) == []


def test_1_running_is_true_when_any_container_runs():
    daemon = Daemon(containers=[mount("a", "/r", "p", "exited"), mount("b", "/r", "p", "running")])
    assert framework_stacks(run=daemon)[0].running is True
    daemon = Daemon(containers=[mount("b", "/r", "p", "running"), mount("a", "/r", "p", "exited")])
    assert framework_stacks(run=daemon)[0].running is True
    assert framework_stacks(run=Daemon(containers=[mount("a", "/r", "p", "exited")]))[0].running is False


def test_1_a_stack_is_frozen():
    stack = Stack("p", "/r", ["a"], False, [], None)
    with pytest.raises(Exception):
        stack.project = "q"


# ---- 2 ----------------------------------------------------------------------------------------


def stack_at(root, running=False):
    return Stack("p", str(root), ["c"], running, [], None)


@pytest.fixture
def fw(tmp_path):
    root = tmp_path / "fw"
    (root / "data" / "b1").mkdir(parents=True)
    (root / "elsewhere" / "b1").mkdir(parents=True)
    (tmp_path / "fw-sibling").mkdir()
    return root.resolve()


def test_2_the_current_root_a_build_of_it_and_a_running_stack_are_kept_with_their_reasons(fw, tmp_path):
    assert keep_reason(stack_at(fw), fw) == "the current framework root"
    assert keep_reason(stack_at(fw / "data" / "b1"), fw) == "a build of the current framework root"
    assert keep_reason(stack_at(tmp_path / "other-tree", running=True), fw) == "a container is running"
    assert keep_reason(stack_at(tmp_path / "other-tree"), fw) is None


def test_2_a_sibling_whose_path_has_the_root_as_a_string_prefix_is_reapable(fw, tmp_path):
    sibling = tmp_path / "fw-sibling"
    assert str(sibling).startswith(str(fw))
    assert keep_reason(stack_at(sibling), fw) is None
    (sibling / "data").mkdir()
    assert keep_reason(stack_at(sibling / "data"), fw) is None


def test_2_a_root_spelled_through_a_symlink_is_kept_with_the_same_reason(fw, tmp_path):
    link = tmp_path / "link-to-fw"
    link.symlink_to(fw)
    assert keep_reason(stack_at(link), fw) == "the current framework root"
    assert keep_reason(stack_at(link / "data" / "b1"), fw) == "a build of the current framework root"
    # and the framework root itself given through the link
    assert keep_reason(stack_at(fw), link) == "the current framework root"
    assert keep_reason(stack_at(fw / "data" / "b1"), link) == "a build of the current framework root"


def test_2_the_reasons_come_in_their_order_when_the_stack_also_runs(fw):
    assert keep_reason(stack_at(fw, running=True), fw) == "the current framework root"
    assert keep_reason(stack_at(fw / "data" / "b1", running=True), fw) == "a build of the current framework root"


def test_2_a_stopped_tree_under_the_root_but_not_under_data_is_reapable(fw):
    assert keep_reason(stack_at(fw / "elsewhere" / "b1"), fw) is None
    assert keep_reason(stack_at(fw / "elsewhere" / "b1", running=True), fw) == "a container is running"


# ---- 3 ----------------------------------------------------------------------------------------


def fleet(fw, tmp_path):
    """kept root, kept build, kept running, and two reapable stacks."""
    return Daemon(
        containers=[
            mount("root-c", fw, "rootp"),
            mount("build-c", fw / "data" / "b1", "buildp"),
            mount("run-c", tmp_path / "live-tree", "livep", "running"),
            mount("old-c1", tmp_path / "old-a", "olda"),
            mount("old-c2", tmp_path / "old-b", "oldb"),
            ("subj", "exited", f"{fw}/data/b1/data/s/modules", "subjp"),
            ("other", "running", "/x/not-modules", "otherp"),
        ],
        networks={"rootp": ["rootp_default"], "olda": ["olda_default"], "oldb": ["oldb_default"]},
        images={"olda-delta", "rootp-delta"},
    )


def test_3_without_yes_every_stack_is_listed_with_its_verdict_and_nothing_is_removed(fw, tmp_path, capsys):
    daemon = fleet(fw, tmp_path)
    assert cmd_reap(fw, run=daemon) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"=== deltactl reap (framework root {fw})"
    assert f"[keep (the current framework root)] rootp  {fw}  containers 1, networks 1, image rootp-delta" in out
    assert (
        f"[keep (a build of the current framework root)] buildp  {fw}/data/b1  "
        "containers 1, networks 0, image —"
    ) in out
    assert f"[keep (a container is running)] livep  {tmp_path}/live-tree  containers 1, networks 0, image —" in out
    assert f"[reap] olda  {tmp_path}/old-a  containers 1, networks 1, image olda-delta" in out
    assert f"[reap] oldb  {tmp_path}/old-b  containers 1, networks 1, image —" in out
    assert out[-1] == "=== 2 stack(s) to reap; pass --yes to remove them"
    assert not [a for a, _ in daemon.calls if a[1] in ("rm", "network", "image") and "ls" not in a]
    assert not daemon.removals


def test_3_the_stack_lines_follow_the_projects_sort_order(fw, tmp_path, capsys):
    cmd_reap(fw, run=fleet(fw, tmp_path))
    projects = [line.split("] ", 1)[1].split()[0] for line in capsys.readouterr().out.splitlines()[1:-1]]
    assert projects == sorted(projects)


def test_3_no_stack_at_all_says_zero_to_reap(fw, capsys):
    assert cmd_reap(fw, run=Daemon()) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "=== 0 stack(s) to reap; pass --yes to remove them"


# ---- 4 ----------------------------------------------------------------------------------------


def test_4_with_yes_each_reapable_stack_loses_container_network_then_image(fw, tmp_path, capsys):
    daemon = fleet(fw, tmp_path)
    assert cmd_reap(fw, yes=True, run=daemon) == 0
    assert daemon.removals == [
        ["docker", "rm", "-f", "old-c1"],
        ["docker", "network", "rm", "olda_default"],
        ["docker", "image", "rm", "olda-delta"],
        ["docker", "rm", "-f", "old-c2"],
        ["docker", "network", "rm", "oldb_default"],
    ]
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == "=== reaped 2 stack(s), 0 removal(s) failed; 2 networks on the daemon"
    removed = {name for argv in daemon.removals for name in argv[-1:]}
    assert not removed & {"root-c", "build-c", "run-c", "subj", "other", "rootp_default", "rootp-delta"}


def test_4_the_image_removal_never_takes_force(fw, tmp_path):
    daemon = fleet(fw, tmp_path)
    cmd_reap(fw, yes=True, run=daemon)
    (image_call,) = [a for a in daemon.removals if a[1] == "image"]
    assert "-f" not in image_call and "--force" not in image_call


def test_4_reap_stack_orders_every_container_before_every_network_before_the_image():
    daemon = Daemon()
    stack = Stack("p", "/r", ["c1", "c2"], False, ["n1", "n2"], "p-delta")
    assert reap_stack(stack, daemon) == []
    assert [a[1:] for a, _ in daemon.calls] == [
        ["rm", "-f", "c1"],
        ["rm", "-f", "c2"],
        ["network", "rm", "n1"],
        ["network", "rm", "n2"],
        ["image", "rm", "p-delta"],
    ]


def test_4_a_stack_without_an_image_runs_no_image_removal():
    daemon = Daemon()
    reap_stack(Stack("p", "/r", ["c"], False, [], None), daemon)
    assert [a for a, _ in daemon.calls] == [["docker", "rm", "-f", "c"]]


def test_4_nothing_on_disk_is_removed(fw, tmp_path):
    victim = tmp_path / "old-a"
    victim.mkdir()
    (victim / "keep.txt").write_text("x")
    (victim / "modules").mkdir()
    cmd_reap(fw, yes=True, run=fleet(fw, tmp_path))
    assert (victim / "keep.txt").read_text() == "x" and (victim / "modules").is_dir()


# ---- 5 ----------------------------------------------------------------------------------------


def two_reapable(tmp_path):
    return [
        mount("a1", tmp_path / "t-a", "pa"),
        mount("b1", tmp_path / "t-b", "pb"),
        mount("c1", tmp_path / "t-c", "pc"),
    ]


def test_5_a_failed_removal_prints_its_line_returns_1_and_the_other_stacks_are_still_reaped(fw, tmp_path, capsys):
    daemon = Daemon(
        containers=two_reapable(tmp_path),
        networks={"pa": ["pa_n"], "pb": ["pb_n"], "pc": ["pc_n"]},
        images={"pa-delta", "pb-delta", "pc-delta"},
        fail={("docker", "rm", "-f", "b1"): (1, "boom\n")},
    )
    assert cmd_reap(fw, yes=True, run=daemon) == 1
    out = capsys.readouterr().out.splitlines()
    assert "[FAILED] pb: rm -f b1: boom" in out
    assert out[-1] == "=== reaped 3 stack(s), 1 removal(s) failed; 2 networks on the daemon"
    removed = [a[-1] for a in daemon.removals]
    # before, within (its network and image still run) and after the failing stack
    assert removed == ["a1", "pa_n", "pa-delta", "b1", "pb_n", "pb-delta", "c1", "pc_n", "pc-delta"]


def test_5_reap_stack_reports_each_failure_without_stopping():
    daemon = Daemon(
        fail={
            ("docker", "rm", "-f", "c1"): (1, "no such container"),
            ("docker", "network", "rm"): (1, "in use"),
        }
    )
    stack = Stack("p", "/r", ["c1", "c2"], False, ["n1"], "p-delta")
    assert reap_stack(stack, daemon) == ["rm -f c1: no such container", "network rm n1: in use"]
    assert [a for a, _ in daemon.calls][-1] == ["docker", "image", "rm", "p-delta"]


def test_5_a_timeout_is_a_failed_line_naming_it_and_the_later_removals_still_run(fw, tmp_path, capsys):
    timeout = subprocess.TimeoutExpired(["docker", "rm", "-f", "b1"], 60)
    daemon = Daemon(
        containers=two_reapable(tmp_path),
        networks={"pb": ["pb_n"]},
        images={"pb-delta"},
        fail={("docker", "rm", "-f", "b1"): timeout},
    )
    assert cmd_reap(fw, yes=True, run=daemon) == 1
    out = capsys.readouterr().out.splitlines()
    assert "[FAILED] pb: rm -f b1: timed out after 60s" in out
    assert [a[-1] for a in daemon.removals] == ["a1", "b1", "pb_n", "pb-delta", "c1"]
    assert out[-1] == "=== reaped 3 stack(s), 1 removal(s) failed; 2 networks on the daemon"


def test_5_several_failures_in_one_stack_each_count(fw, tmp_path, capsys):
    daemon = Daemon(
        containers=[mount("a1", tmp_path / "t-a", "pa")],
        networks={"pa": ["pa_n"]},
        images={"pa-delta"},
        fail={("docker", "rm"): (1, "x"), ("docker", "network", "rm"): (1, "y"), ("docker", "image", "rm"): (1, "z")},
    )
    assert cmd_reap(fw, yes=True, run=daemon) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == "=== reaped 1 stack(s), 3 removal(s) failed; 2 networks on the daemon"
    assert [line for line in out if line.startswith("[FAILED]")] == [
        "[FAILED] pa: rm -f a1: x",
        "[FAILED] pa: network rm pa_n: y",
        "[FAILED] pa: image rm pa-delta: z",
    ]


# ---- 6 ----------------------------------------------------------------------------------------


@pytest.fixture
def seen_reap(monkeypatch):
    seen = []

    def fake(framework_root, *, yes=False, **kwargs):
        seen.append((framework_root, yes))
        return 0

    monkeypatch.setattr(core, "cmd_reap", fake)
    monkeypatch.setattr(cli, "discover_commands", lambda registry, package=None: core.register(registry))
    return seen


def test_6_main_dispatches_reap_with_the_resolved_root_and_yes_false(seen_reap, tmp_path):
    root = tmp_path / "fw6"
    root.mkdir()
    assert cli.main(["--framework-root", str(root), "reap"]) == 0
    assert seen_reap == [(root.resolve(), False)]


def test_6_yes_is_true_under_the_flag_and_the_root_may_follow_the_command(seen_reap, tmp_path):
    root = tmp_path / "fw6"
    root.mkdir()
    assert cli.main(["reap", "--yes", "--framework-root", str(root)]) == 0
    assert seen_reap == [(root.resolve(), True)]


def test_6_the_exit_code_of_cmd_reap_is_the_exit_code_of_main(monkeypatch, tmp_path):
    root = tmp_path / "fw6"
    root.mkdir()
    monkeypatch.setattr(core, "cmd_reap", lambda framework_root, *, yes=False: 1)
    monkeypatch.setattr(cli, "discover_commands", lambda registry, package=None: core.register(registry))
    assert cli.main(["--framework-root", str(root), "reap", "--yes"]) == 1


# ---- 7 ----------------------------------------------------------------------------------------


def test_7_a_failed_docker_ps_raises_before_any_stack_is_listed(fw, capsys):
    daemon = Daemon(containers=[mount("c", "/r", "p")], fail={("docker", "ps"): (1, "daemon down")})
    with pytest.raises(RuntimeError, match="daemon down"):
        cmd_reap(fw, run=daemon)
    assert "stack(s)" not in capsys.readouterr().out
    assert all(argv[1] == "ps" for argv, _ in daemon.calls)


def test_7_a_failed_inspect_raises_too(fw):
    daemon = Daemon(containers=[mount("c", "/r", "p")], fail={("docker", "inspect"): (1, "daemon down")})
    with pytest.raises(RuntimeError, match="daemon down"):
        framework_stacks(run=daemon)


def test_7_a_failed_network_listing_raises_never_a_stack_with_no_network():
    daemon = Daemon(
        containers=[mount("c", "/r", "p")], fail={("docker", "network", "ls"): (1, "daemon down")}
    )
    with pytest.raises(RuntimeError, match="daemon down"):
        framework_stacks(run=daemon)


def test_7_a_failed_image_listing_raises_never_a_stack_with_no_image():
    daemon = Daemon(
        containers=[mount("c", "/r", "p")],
        networks={"p": ["p_n"]},
        fail={("docker", "image", "ls"): (1, "daemon down")},
    )
    with pytest.raises(RuntimeError, match="daemon down"):
        framework_stacks(run=daemon)


def test_7_through_main_a_down_daemon_is_exit_2_not_zero_stacks(monkeypatch, tmp_path, capsys):
    root = tmp_path / "fw7"
    root.mkdir()
    daemon = Daemon(fail={("docker", "ps"): (1, "daemon down")})
    real = reap.cmd_reap
    monkeypatch.setattr(core, "cmd_reap", lambda framework_root, *, yes=False: real(framework_root, yes=yes, run=daemon))
    monkeypatch.setattr(cli, "discover_commands", lambda registry, package=None: core.register(registry))
    assert cli.main(["--framework-root", str(root), "reap"]) == 2
    captured = capsys.readouterr()
    assert "daemon down" in captured.err and "stack(s)" not in captured.out


# ---- 8 ----------------------------------------------------------------------------------------


def test_8_every_docker_call_carries_devnull_stdin_and_its_timeout_by_value(fw, tmp_path):
    daemon = fleet(fw, tmp_path)
    cmd_reap(fw, yes=True, run=daemon)
    assert daemon.calls
    for argv, kwargs in daemon.calls:
        assert argv[0] == "docker"
        assert kwargs["stdin"] == subprocess.DEVNULL, argv
        if argv[1] in ("ps",) or argv[1:3] in (["network", "ls"], ["image", "ls"]):
            assert kwargs["timeout"] == 30, argv
        elif argv[1] == "inspect" or argv[1] in ("rm",) or argv[1:3] in (["network", "rm"], ["image", "rm"]):
            assert kwargs["timeout"] == 60, argv
        else:
            raise AssertionError(f"an unexpected docker call: {argv}")
    kinds = {" ".join(a[1:3]) for a, _ in daemon.calls}
    assert {"ps -aq", "inspect --format", "network ls", "image ls", "rm -f", "network rm", "image rm"} <= kinds


def test_8_the_closing_count_is_a_network_ls_q_listing():
    daemon = Daemon(all_networks=["a", "b", "c"])
    pass_calls = []
    cmd_reap(Path("/nowhere-fw"), yes=True, run=daemon, out=_Sink(pass_calls))
    assert daemon.calls[-1][0] == ["docker", "network", "ls", "-q"]
    assert pass_calls[-1].strip() == "=== reaped 0 stack(s), 0 removal(s) failed; 3 networks on the daemon"


class _Sink:
    def __init__(self, lines):
        self.lines = lines

    def write(self, text):
        if text != "\n":
            self.lines.append(text)


def test_8_a_failed_closing_network_count_raises_and_prints_no_summary(fw, tmp_path, capsys):
    daemon = fleet(fw, tmp_path)
    daemon.fail[("docker", "network", "ls", "-q")] = (1, "daemon down")
    with pytest.raises(RuntimeError, match="daemon down"):
        cmd_reap(fw, yes=True, run=daemon)
    out = capsys.readouterr().out
    assert "networks on the daemon" not in out and "=== reaped" not in out
    assert daemon.removals  # the removals ran before the count failed


def test_8_a_removal_timeout_is_the_value_60_whatever_the_listing_timeout():
    daemon = Daemon()
    reap_stack(Stack("p", "/r", ["c"], False, ["n"], "p-delta"), daemon)
    assert [kw["timeout"] for _, kw in daemon.calls] == [60, 60, 60]
    assert all(kw["stdin"] == subprocess.DEVNULL for _, kw in daemon.calls)


def test_the_closing_summary_counts_the_non_empty_lines(fw):
    mounts_ = Daemon(all_networks=["a", "", "b"])
    lines = []
    cmd_reap(fw, yes=True, run=mounts_, out=_Sink(lines))
    assert lines[-1].strip().endswith("2 networks on the daemon")


def test_reap_py_names_no_tree_removal():
    source = Path(reap.__file__).read_text()
    assert "rmtree" not in source and "unlink" not in source
