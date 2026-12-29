"""Stack reaping, against a fake daemon. No test reaches `docker`: a real child process raises."""

import io
import subprocess
from pathlib import Path

import pytest

from delta_console import cli
from delta_console.commands import core
from delta_console.gate import ContainerMount
from delta_console.reap import Stack, cmd_reap, framework_stacks, keep_reason

CURRENT = "the current framework root"
BUILD = "a build of the current framework root"
RUNNING = "a container is running"


@pytest.fixture(autouse=True)
def _no_real_child(monkeypatch):
    def refuse(argv, *args, **kwargs):
        raise AssertionError(f"a real boundary was reached: {argv}")

    # `subprocess.run` looks `Popen` up at call time, so a default `run` is stopped too.
    monkeypatch.setattr(subprocess, "Popen", refuse)


@pytest.fixture
def root(tmp_path):
    path = tmp_path.resolve() / "root"
    (path / "data").mkdir(parents=True)
    return path


def done(code: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], code, stdout, stderr)


def listed(names) -> subprocess.CompletedProcess:
    return done(stdout="".join(f"{name}\n" for name in names))


def mount(name: str, source, project: str, state: str = "exited") -> ContainerMount:
    return ContainerMount(name, state, str(source), project)


class Daemon:
    """A fake `run` over a small model of the daemon; a removal takes its object out of it."""

    def __init__(self, containers=(), networks=None, images=()):
        self.containers = list(containers)  # in the order the daemon lists them
        self.networks = {p: list(names) for p, names in (networks or {}).items()}
        self.images = {name: f"sha{number:09d}" for number, name in enumerate(images, 1)}
        self.calls: list[tuple[list[str], dict]] = []
        self.overrides: list = []

    def on(self, outcome, *words):
        """Answer every argv that starts with `docker` and `words`; an exception is raised."""
        self.overrides.append((["docker", *words], outcome))
        return self

    def argvs(self) -> list[list[str]]:
        return [argv for argv, _ in self.calls]

    def removals(self) -> list[str]:
        """Each removal command, `docker` left off."""
        return [" ".join(a[1:]) for a in self.argvs() if "rm" in a[1:3]]

    def names(self) -> list[str]:
        return [c.name for c in self.containers]

    def all_networks(self) -> list[str]:
        return [name for names in self.networks.values() for name in names]

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        for words, outcome in self.overrides:
            if argv[: len(words)] == words:
                if isinstance(outcome, BaseException):
                    raise outcome
                return outcome
        assert argv[0] == "docker", argv
        match argv[1:]:
            case ["ps", "-aq"]:
                return listed(self.names())
            case ["inspect", "--format", _, *ids]:
                found = {c.name: c for c in self.containers}
                return listed(
                    f"/{c.name}\t{c.state}\t{c.modules_source}\t{c.project}"
                    for c in (found[i] for i in ids)
                )
            case ["network", "ls", "--filter", label, "--format", "{{.Name}}"]:
                prefix = "label=com.docker.compose.project="
                assert label.startswith(prefix), label
                return listed(self.networks.get(label.removeprefix(prefix), []))
            case ["network", "ls", "-q"]:
                return listed(f"id-{name}" for name in self.all_networks())
            case ["image", "ls", "-q", image]:
                return listed([self.images[image]] if image in self.images else [])
            case ["rm", "-f", name]:
                self.containers = [c for c in self.containers if c.name != name]
                return done()
            case ["network", "rm", name]:
                for names in self.networks.values():
                    if name in names:
                        names.remove(name)
                return done()
            case ["image", "rm", image]:
                del self.images[image]
                return done()
        raise AssertionError(f"unexpected docker argv: {argv}")


def reap(root: Path, daemon: Daemon, **kwargs) -> tuple[int, list[str]]:
    out = io.StringIO()
    code = cmd_reap(root, out=out, run=daemon, **kwargs)
    return code, out.getvalue().splitlines()


def mixed(root: Path, tmp_path: Path) -> Daemon:
    """Two reapable stacks, three kept ones, and containers that belong to no stack."""
    old = tmp_path.resolve() / "old-tree"
    build = root / "data" / "b1"
    return Daemon(
        [
            mount("zeta-delta-1", old / "zeta" / "modules", "zeta"),
            mount("cur-delta-1", root / "modules", "cur"),
            mount("bld-delta-1", build / "modules", "bld"),
            mount("live-delta-1", old / "live" / "modules", "live", "running"),
            mount("subject-delta-1", build / "data" / "s1" / "modules", "subject"),
            mount("unmounted-1", "", "unmounted"),
            mount("alpha-db-1", old / "alpha" / "modules", "alpha"),
            mount("alpha-delta-1", old / "alpha" / "modules", "alpha"),
            mount("loose-1", old / "loose" / "modules", ""),
        ],
        networks={
            name: [f"{name}_default"]
            for name in ("zeta", "cur", "bld", "live", "subject", "unmounted", "alpha")
        },
        images=["zeta-delta", "cur-delta", "bld-delta", "live-delta", "alpha-delta"],
    )


# --- Case 1: grouping and attribution ------------------------------------------------------------


def test_case_1_stacks_group_by_project():
    daemon = Daemon(
        [
            # The daemon lists `z-web` first: its tree is the root, though `a-db` sorts first.
            mount("z-web", "/trees/first/modules", "two", "running"),
            mount("gate-1", "/fw/data/b1/data/s1/modules", "gate"),
            mount("bare-1", "", "bare"),
            mount("other-1", "/trees/other/modules-old", "other"),
            mount("loose-1", "/trees/loose/modules", ""),
            mount("late-a", "/trees/late/modules", "late"),
            mount("a-db", "/trees/second/modules", "two"),
            mount("late-b", "/trees/late/modules", "late", "running"),
            mount("idle-1", "/trees/idle/modules", "idle"),
        ],
        networks={"two": ["two_back", "two_app"], "late": ["late_default"]},
        images=["two-delta", "gate-delta"],
    )

    assert framework_stacks(run=daemon) == [
        Stack("idle", "/trees/idle", ["idle-1"], False, [], None),
        Stack("late", "/trees/late", ["late-a", "late-b"], True, ["late_default"], None),
        Stack(
            "two",
            "/trees/first",
            ["a-db", "z-web"],
            True,
            ["two_app", "two_back"],
            "two-delta",
        ),
    ]


def test_case_1_a_daemon_with_no_container_gives_no_stack():
    daemon = Daemon(networks={"two": ["two_default"]}, images=["two-delta"])

    assert framework_stacks(run=daemon) == []
    assert daemon.argvs() == [["docker", "ps", "-aq"]]


# --- Case 2: retention reasons -------------------------------------------------------------------


def stack_at(path, running: bool = False) -> Stack:
    return Stack("p", str(path), ["p-delta-1"], running, [], None)


@pytest.mark.parametrize(
    ("relative", "running", "reason"),
    [
        ("root", False, CURRENT),
        ("root", True, CURRENT),
        ("root/data/b1", False, BUILD),
        ("root/data/b1", True, BUILD),
        ("elsewhere", True, RUNNING),
        ("elsewhere", False, None),
        ("root-sibling", False, None),
        ("root/elsewhere/b1", False, None),
    ],
)
def test_case_2_the_reasons_in_their_order(root, relative, running, reason):
    path = root.parent / relative
    path.mkdir(parents=True, exist_ok=True)

    assert keep_reason(stack_at(path, running), root) == reason


@pytest.mark.parametrize(("below", "reason"), [("", CURRENT), ("data/b1", BUILD)])
@pytest.mark.parametrize("linked", ["stack", "framework root"])
def test_case_2_a_root_through_a_symlink_is_kept(root, below, reason, linked):
    (root / "data" / "b1").mkdir()
    link = root.parent / "link"
    link.symlink_to(root, target_is_directory=True)
    stack_root, framework_root = (link, root) if linked == "stack" else (root, link)

    assert keep_reason(stack_at(stack_root / below), framework_root) == reason


# --- Case 3: dry run -----------------------------------------------------------------------------


def test_case_3_without_yes_every_stack_is_listed_and_nothing_removed(root, tmp_path):
    daemon = mixed(root, tmp_path)
    old = tmp_path.resolve() / "old-tree"

    code, lines = reap(root, daemon)

    assert code == 0
    assert lines == [
        f"=== deltactl reap (framework root {root})",
        f"[reap] alpha  {old}/alpha  containers 2, networks 1, image alpha-delta",
        f"[keep ({BUILD})] bld  {root}/data/b1  containers 1, networks 1, image bld-delta",
        f"[keep ({CURRENT})] cur  {root}  containers 1, networks 1, image cur-delta",
        f"[keep ({RUNNING})] live  {old}/live  containers 1, networks 1, image live-delta",
        f"[reap] zeta  {old}/zeta  containers 1, networks 1, image zeta-delta",
        "=== 2 stack(s) to reap; pass --yes to remove them",
    ]
    assert daemon.removals() == []


def test_case_3_a_stack_with_no_image_prints_a_dash(root):
    daemon = Daemon([mount("p-delta-1", "/old-tree-p/modules", "p")])

    _, lines = reap(root, daemon)

    assert lines[1] == "[reap] p  /old-tree-p  containers 1, networks 0, image —"


# --- Case 4: execution order ---------------------------------------------------------------------


def test_case_4_yes_removes_the_reapable_stacks_in_order(root, tmp_path):
    daemon = mixed(root, tmp_path)

    code, lines = reap(root, daemon, yes=True)

    assert code == 0
    assert daemon.removals() == [
        "rm -f alpha-db-1",
        "rm -f alpha-delta-1",
        "network rm alpha_default",
        "image rm alpha-delta",
        "rm -f zeta-delta-1",
        "network rm zeta_default",
        "image rm zeta-delta",
    ]
    assert daemon.names() == [
        "cur-delta-1",
        "bld-delta-1",
        "live-delta-1",
        "subject-delta-1",
        "unmounted-1",
        "loose-1",
    ]
    assert daemon.all_networks() == [
        "cur_default",
        "bld_default",
        "live_default",
        "subject_default",
        "unmounted_default",
    ]
    assert sorted(daemon.images) == ["bld-delta", "cur-delta", "live-delta"]
    assert lines[-1] == (
        "=== reaped 2 stack(s), 0 removal(s) failed; 5 networks on the daemon"
    )


def test_case_4_no_tree_on_disk_is_removed(root, tmp_path):
    tree = tmp_path / "old-tree"
    (tree / "modules").mkdir(parents=True)
    (tree / "modules" / "kept.py").write_text("kept\n")
    daemon = Daemon([mount("p-delta-1", tree / "modules", "p")])

    assert reap(root, daemon, yes=True)[0] == 0

    assert daemon.names() == []
    assert (tree / "modules" / "kept.py").read_text() == "kept\n"


# --- Case 5: failures and timeouts ---------------------------------------------------------------


def three_stacks() -> Daemon:
    return Daemon(
        [mount(f"{p}-delta-1", f"/old-trees/{p}/modules", p) for p in ("one", "two", "six")],
        networks={p: [f"{p}_default"] for p in ("one", "two", "six")},
        images=["one-delta", "two-delta", "six-delta"],
    )


# In project order: one, six, two.
ALL_REMOVALS = [
    command
    for p in ("one", "six", "two")
    for command in (f"rm -f {p}-delta-1", f"network rm {p}_default", f"image rm {p}-delta")
]


@pytest.mark.parametrize(
    "words",
    [("rm", "-f", "six-delta-1"), ("network", "rm", "six_default"), ("image", "rm", "six-delta")],
)
def test_case_5_a_failed_removal_stops_nothing(root, words):
    daemon = three_stacks().on(done(1, stderr="device busy\n"), *words)

    code, lines = reap(root, daemon, yes=True)

    assert code == 1
    assert daemon.removals() == ALL_REMOVALS
    assert [line for line in lines if line.startswith("[FAILED]")] == [
        f"[FAILED] six: {' '.join(words)}: device busy"
    ]
    assert lines[-1].startswith("=== reaped 3 stack(s), 1 removal(s) failed; ")


@pytest.mark.parametrize(
    "words",
    [("rm", "-f", "six-delta-1"), ("network", "rm", "six_default"), ("image", "rm", "six-delta")],
)
def test_case_5_a_timed_out_removal_is_a_failed_line(root, words):
    daemon = three_stacks().on(subprocess.TimeoutExpired(["docker", *words], 60), *words)

    code, lines = reap(root, daemon, yes=True)

    assert code == 1
    assert daemon.removals() == ALL_REMOVALS
    assert [line for line in lines if line.startswith("[FAILED]")] == [
        f"[FAILED] six: {' '.join(words)}: timed out after 60s"
    ]
    assert lines[-1].startswith("=== reaped 3 stack(s), 1 removal(s) failed; ")


def test_case_5_every_failed_removal_is_counted(root):
    daemon = three_stacks().on(done(1, stderr="nope"), "network", "rm")

    code, lines = reap(root, daemon, yes=True)

    assert code == 1
    assert lines[-1] == (
        "=== reaped 3 stack(s), 3 removal(s) failed; 3 networks on the daemon"
    )


# --- Case 6: CLI dispatch ------------------------------------------------------------------------


@pytest.mark.parametrize(("flags", "yes"), [([], False), (["--yes"], True)])
def test_case_6_reap_is_dispatched(root, monkeypatch, flags, yes):
    calls = []

    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        return 7

    monkeypatch.setattr(core, "cmd_reap", spy)
    monkeypatch.chdir(root.parent)

    assert cli.main(["reap", "--framework-root", "root", *flags]) == 7
    assert calls == [((root,), {"yes": yes})]


# --- Case 7: a daemon that does not answer -------------------------------------------------------


def test_case_7_a_failed_ps_raises_before_any_stack(root):
    daemon = three_stacks().on(done(1, stderr="daemon down"), "ps", "-aq")
    out = io.StringIO()

    with pytest.raises(RuntimeError, match="daemon down"):
        cmd_reap(root, out=out, run=daemon)

    assert out.getvalue() == f"=== deltactl reap (framework root {root})\n"
    assert daemon.argvs() == [["docker", "ps", "-aq"]]


@pytest.mark.parametrize("listing", [("network", "ls"), ("image", "ls", "-q")])
def test_case_7_a_failed_stack_listing_raises(listing):
    daemon = three_stacks().on(done(1, stderr="daemon down"), *listing)

    with pytest.raises(RuntimeError, match="daemon down"):
        framework_stacks(run=daemon)


def test_case_7_main_reports_the_failure(root, monkeypatch, capsys):
    daemon = three_stacks().on(done(1, stderr="daemon down"), "ps", "-aq")
    monkeypatch.setattr(core, "cmd_reap", lambda at, *, yes: cmd_reap(at, yes=yes, run=daemon))

    assert cli.main(["reap", "--framework-root", str(root)]) == 2

    captured = capsys.readouterr()
    assert "daemon down" in captured.err
    assert "stack(s)" not in captured.out


# --- Case 8: the subprocess contract -------------------------------------------------------------


def test_case_8_every_docker_call_carries_devnull_and_a_timeout(root):
    daemon = three_stacks()

    assert reap(root, daemon, yes=True)[0] == 0

    seen = set()
    for argv, kwargs in daemon.calls:
        assert argv[0] == "docker"
        kind = argv[1] if argv[1] in ("ps", "inspect", "rm") else f"{argv[1]} {argv[2]}"
        seen.add((kind, kwargs["timeout"]))
        assert kwargs["stdin"] == subprocess.DEVNULL, argv
    assert seen == {
        ("ps", 30),
        ("network ls", 30),
        ("image ls", 30),
        ("inspect", 60),
        ("rm", 60),
        ("network rm", 60),
        ("image rm", 60),
    }
    assert daemon.argvs()[-1] == ["docker", "network", "ls", "-q"]


def test_case_8_a_failed_closing_count_raises_with_no_summary(root):
    daemon = three_stacks().on(done(1, stderr="daemon down"), "network", "ls", "-q")
    out = io.StringIO()

    with pytest.raises(RuntimeError, match="daemon down"):
        cmd_reap(root, yes=True, out=out, run=daemon)

    assert daemon.removals() == ALL_REMOVALS
    assert "networks on the daemon" not in out.getvalue()


def test_an_empty_daemon_lists_nothing_and_says_so(root):
    code, lines = reap(root, Daemon())
    assert code == 0
    assert lines[-1] == "=== 0 stack(s) to reap; pass --yes to remove them"
