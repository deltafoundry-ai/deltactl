"""The hard-asset carry, one test per carried case. No test reaches `docker` or `poetry`.

`carry:restart_container` is faked for every test; only the restart property runs the real step.
The wire phase is never run here: a case carves, then resumes from `carry`.
"""

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from delta_console import promote_build
from delta_console.assets import CarryPlan, load_manifest, parse_rules, plan_carry
from delta_console.cli import main
from delta_console.commands import promote as command
from delta_console.steps import FAIL, PASS, PLANNED, RunResult
from tests.gitrepo import git, init_repo

_REAL_RUN = subprocess.run
_REAL_RESTART = promote_build.restart_container
_SOCKET = "      - /var/run/docker.sock:/var/run/docker.sock\n"
_EXEC_ARGV = [
    "docker", "compose", "exec", "-T", "delta", "sh", "-c", "ls -A /app/.ai/_directives | wc -l",
]  # fmt: skip
_RESTART_ARGV = ["docker", "compose", "restart", "delta"]


@pytest.fixture(autouse=True)
def _no_live_boundary(monkeypatch):
    def guarded(cmd, *args, **kwargs):
        program = cmd.split()[0] if isinstance(cmd, str) else cmd[0]
        if program in ("docker", "poetry"):
            pytest.fail(f"a test reached the live {program}: {cmd}")  # not an Exception
        return _REAL_RUN(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", guarded)


@pytest.fixture(autouse=True)
def _faked_restart(monkeypatch):
    monkeypatch.setattr(promote_build, "restart_container", lambda dest: "restart faked")


@pytest.fixture(autouse=True)
def _operator(monkeypatch, tmp_path_factory):
    config = tmp_path_factory.mktemp("gitconfig") / "config"
    config.write_text("[user]\nname = Operator\nemail = op@example.invalid\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("COLUMNS", "250")
    for name in ("FORCE_COLOR", "TTY_COMPATIBLE"):
        monkeypatch.delenv(name, raising=False)


# --- Fixtures -----------------------------------------------------------------------------------


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def commit(repo: Path, message: str = "more") -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)


def rule(*paths: str, promote: str = "carry", source: str = "build") -> str:
    listed = ", ".join(f"'{path}'" for path in paths)
    return (
        f"[[rule]]\npaths = [{listed}]\npromote = \"{promote}\"\n"
        f'source = "{source}"\nreason = "why"\n'
    )


_MANIFEST = [
    rule("docs/guide.md", "docs/ref.md", "docs/link", "docs/café.md", source="parent"),
    rule("retired/**", source="parent"),
    rule("docs/**"),
    rule("assets/**", promote="archive"),
    rule("tmp/**", promote="drop"),
    rule("modules/**"),
    rule("**"),
]


def set_manifest(parent: Path, rules: list[str], *, commit_it: bool = True) -> None:
    write(parent, "hard-assets.toml", "".join(rules))
    if commit_it:
        commit(parent, "manifest")


def build_tree(build: Path) -> dict[str, str]:
    return {
        ".gitignore": ".env\npoetry.lock\ndata/\n",
        "pyproject.toml": (
            f'[tool.poetry]\nname = "{build.name}"\n'
            'packages = [{include = "delta", from = "modules/core/src"}]\n'
        ),
        "docker-compose.yml": (
            f"name: {build.name}\nservices:\n  delta:\n    volumes:\n"
            f"      - {build}:/workspace\n" + _SOCKET
        ),
        "modules/core/src/delta/core/__init__.py": "x = 1\n",
        "modules/core/src/delta/core/same.py": "SAME = 1\n",
        "modules/orchestrator/src/delta/orchestrator/__init__.py": "y = 1\n",
        "docs/guide.md": "build guide\n",
        "docs/ref.md": "build ref\n",
        "docs/notes.md": "build notes\n",
        ".ai/foreman_state.json": "{}\n",
        ".ai/RETROSPECTIVE.md": "run\n",
    }


def make_build(parent: Path, name: str = "b-1", extra: dict | None = None) -> Path:
    """A `delta.*` build under the parent's ignored `data/`, its first commit holding all."""
    build = init_repo(parent / "data" / name, commit=False)
    for rel, text in {**build_tree(build), **(extra or {})}.items():
        write(build, rel, text)
    commit(build, "scaffold")
    return build


def make_parent(tmp_path: Path, extra: dict | None = None, rules: list | None = None) -> Path:
    parent = init_repo(tmp_path / "fw", commit=False)
    files = {
        ".gitignore": "data/\n.env\n",
        "docs/guide.md": "parent guide\n",
        "docs/ref.md": "parent ref\n",
        "docs/notes.md": "parent notes\n",
        "docs/only.md": "only the parent's\n",
        "retired/keep.md": "kept\n",
        "assets/old.txt": "old\n",
        "tmp/junk.txt": "junk\n",
        "modules/core/src/app/core/same.py": "SAME = 1\n",
        ".ai/_directives/d.md": "directive\n",
        **(extra or {}),
    }
    for rel, text in files.items():
        write(parent, rel, text)
    os.symlink("guide.md", parent / "docs" / "link")
    set_manifest(parent, _MANIFEST if rules is None else rules, commit_it=False)
    commit(parent, "parent")
    write(parent, "decoy.txt", "untracked\n")
    return parent


@pytest.fixture
def world(tmp_path):
    parent = make_parent(tmp_path)
    return SimpleNamespace(parent=parent, build=make_build(parent), dest=tmp_path / "de-99")


def carve(world, *, with_parent: bool = True, **kwargs) -> RunResult:
    kwargs.setdefault("stop_after", "carve")
    parent = world.parent if with_parent else None
    return promote_build.promote(world.build, world.dest, parent=parent, **kwargs)


def carry(world) -> RunResult:
    return promote_build.promote(
        world.build, world.dest, resume_from="carry", parent=world.parent
    )


def carved(world, **kwargs) -> RunResult:
    result = carve(world, **kwargs)
    assert result.errors == []
    return result


def carried(world) -> RunResult:
    result = carry(world)
    assert result.errors == []
    return result


def detail(result: RunResult, name: str) -> str:
    return next(step.detail for step in result.steps if step.name == name)


def out(repo: Path, *args: str) -> str:
    return git(repo, "-c", "core.quotepath=off", *args).stdout


def message(repo: Path) -> str:
    return out(repo, "log", "-1", "--format=%B").rstrip("\n")


def first_body_line(repo: Path) -> str:
    return message(repo).split("\n")[2]


def section(repo: Path, heading_start: str) -> list[str]:
    for paragraph in message(repo).split("\n\n"):
        lines = paragraph.split("\n")
        if lines[0].startswith(heading_start):
            return [line.removeprefix("- ") for line in lines[1:]]
    return []


def tracked(repo: Path) -> list[str]:
    return [name for name in out(repo, "ls-files", "-z").split("\0") if name]


def history(repo: Path) -> str:
    """Every path any commit touches, and every commit message."""
    return out(repo, "log", "--all", "--name-only", "--format=%B")


def sha(repo: Path, rev: str = "HEAD") -> str:
    return out(repo, "rev-parse", rev).strip()


# --- 1: the plan --------------------------------------------------------------------------------


def trees(tmp_path: Path, mine: dict, theirs: dict) -> tuple[Path, Path]:
    for name, files in (("p", mine), ("o", theirs)):
        (tmp_path / name).mkdir()
        for rel, text in files.items():
            write(tmp_path / name, rel, text)
    return tmp_path / "p", tmp_path / "o"


def rules_of(*entries: tuple) -> list:
    return parse_rules(
        [
            {"paths": [pattern], "promote": promote, "source": source, "reason": "why"}
            for pattern, promote, source in entries
        ]
    )


def plan_of(tmp_path: Path, rules: list, mine: dict, theirs: dict) -> CarryPlan:
    parent, other = trees(tmp_path, mine, theirs)
    return plan_carry(parent, rules, list(mine), other, list(theirs))


def test_carry_1_each_path_lands_by_its_rule(tmp_path):
    rules = rules_of(
        ("c/**", "carry", "build"),
        ("a/**", "archive", "build"),
        ("d/**", "drop", "build"),
        ("w/**", "carry", "parent"),
        ("k/**", "carry", "build"),
    )
    mine = {"c/f": "1", "a/f": "1", "d/f": "1", "w/f": "p", "k/f": "p", "w/s": "s", "k/s": "s"}
    theirs = {"w/f": "b", "k/f": "b", "w/s": "s", "k/s": "s"}

    plan = plan_of(tmp_path, rules, mine, theirs)

    assert (plan.carry, plan.archive, plan.drop) == (["c/f"], ["a/f"], ["d/f"])
    assert (plan.parent_wins, plan.build_kept, plan.shared_same) == (["w/f"], ["k/f"], 2)
    assert (plan.exclude, plan.remove, plan.case_collisions) == ([], [], [])


def test_carry_1_an_unclassified_parent_path_raises(tmp_path):
    with pytest.raises(ValueError, match="stray"):
        plan_of(tmp_path, rules_of(("c/**", "carry", "build")), {"stray": "1"}, {})


def test_carry_1_twelve_excluded_paths_ahead_of_a_carried_one(tmp_path):
    rules = rules_of(("a/**", "exclude", "build"), ("**", "carry", "build"))
    mine = {f"a/p{i}": "1" for i in range(6)} | {"b/f": "1"}
    theirs = {f"a/o{i}": "1" for i in range(6)}

    plan = plan_of(tmp_path, rules, mine, theirs)

    assert plan.exclude == sorted([f"a/p{i}" for i in range(6)] + [f"a/o{i}" for i in range(6)])
    assert plan.carry == ["b/f"]


@pytest.mark.parametrize(
    "mine, theirs, same",
    [
        (("link", "target"), ("bytes", "held"), False),
        (("link", "target"), ("link", "other"), False),
        (("link", "target"), ("link", "target"), True),
        (("bytes", "held"), ("link", "target"), False),
    ],
    ids=["link_and_bytes", "two_targets", "one_target", "bytes_and_link"],
)
def test_carry_1_a_link_is_identical_only_to_its_like(tmp_path, mine, theirs, same):
    parent, other = trees(tmp_path, {}, {})
    for root, (kind, value) in ((parent, mine), (other, theirs)):
        write(root, "target", "held")
        write(root, "other", "held")
        if kind == "link":
            os.symlink(value, root / "f")
        else:
            write(root, "f", value)

    plan = plan_carry(
        parent, rules_of(("**", "carry", "parent")), ["f"], other, ["f"]
    )

    assert (plan.shared_same, plan.parent_wins) == ((1, []) if same else (0, ["f"]))


def test_carry_1_the_carry_places_the_link_over_the_bytes(tmp_path):
    parent = make_parent(tmp_path)
    build = make_build(parent, extra={"docs/link": "parent guide\n"})
    world = SimpleNamespace(parent=parent, build=build, dest=tmp_path / "de-99")
    carved(world, with_parent=False)

    carried(world)

    assert os.readlink(world.dest / "docs/link") == "guide.md"
    assert "docs/link" in section(world.dest, "Parent wins")


def test_carry_1_the_summary_is_verbatim():
    def paths(count):
        return [str(i) for i in range(count)]

    plan = CarryPlan(
        carry=paths(1), archive=paths(2), drop=paths(3), exclude=paths(4), remove=paths(5),
        parent_wins=paths(6), build_kept=paths(7), shared_same=8,
        case_collisions=[("a", "A")] * 9,
    )  # fmt: skip

    assert plan.summary() == (
        "carry 1, archive 2, drop 3, exclude 4, remove 5; shared: 6 parent wins, 7 build kept, "
        "8 identical; 9 case collision(s)"
    )


# --- 2: the carved paths ------------------------------------------------------------------------


def test_carry_2a_run_state_stays_and_the_package_is_renamed(world):
    write(world.build, ".ai/milestones/M.md", "m\n")
    write(world.build, ".ai/synthesis/s.md", "s\n")
    write(world.build, ".claude/events.jsonl", "{}\n")
    write(world.build, "modules/other/src/delta/x.py", "x = 1\n")
    commit(world.build)

    paths = promote_build.carved_paths(world.build)

    renamed = {rel.replace("modules/core/src/delta/", "modules/core/src/app/") for rel in
               build_tree(world.build) if not rel.startswith(".ai/")}  # fmt: skip
    renamed = {rel.replace("orchestrator/src/delta/", "orchestrator/src/app/") for rel in renamed}
    # A module the carve does not move keeps its package.
    assert paths == sorted(renamed | {"modules/other/src/delta/x.py"})
    locate = promote_build.carved_file(world.build)
    assert locate("modules/core/src/app/core/same.py") == (
        world.build / "modules/core/src/delta/core/same.py"
    )
    assert locate("modules/other/src/app/x.py") == world.build / "modules/other/src/app/x.py"
    assert locate("docs/guide.md") == world.build / "docs/guide.md"


def test_carry_2a_a_native_build_maps_to_itself(tmp_path):
    build = init_repo(tmp_path / "native")
    for module in ("core", "orchestrator"):
        write(build, f"modules/{module}/src/app/x.py", "x = 1\n")
    commit(build)

    assert promote_build.carved_paths(build) == [
        "README.md", "modules/core/src/app/x.py", "modules/orchestrator/src/app/x.py",
    ]  # fmt: skip
    assert promote_build.carved_file(build)("modules/core/src/app/x.py") == (
        build / "modules/core/src/app/x.py"
    )


_SAME_MODULE = "modules/core/src/app/core/same.py"


def test_carry_2b_an_identical_module_file_previews_as_identical(world):
    plan = plan_carry(
        world.parent,
        rules_of(("**", "carry", "build")),
        [_SAME_MODULE],
        world.build,
        promote_build.carved_paths(world.build),
        other_file=promote_build.carved_file(world.build),
    )

    assert (plan.shared_same, plan.build_kept, plan.carry) == (1, [], [])


_PREVIEW = (
    "carry 5, archive 1, drop 1, exclude 0, remove 0; shared: 2 parent wins, 2 build kept, "
    "1 identical; 0 case collision(s)"
)


def test_carry_2c_the_carve_previews_against_the_builds_name(world):
    result = carved(world)

    assert detail(result, "carve:check_carry") == f"7 rule(s); preview against b-1: {_PREVIEW}"


def test_carry_2d_assets_from_prints_the_preview_in_order(world, capsys):
    code = main(["promote", "assets", "--from", "b-1", "--framework-root", str(world.parent)])

    output = capsys.readouterr().out
    assert code == 0
    marks = [
        "Matched", "Carry preview — into a parent carved from ", _PREVIEW,
        "tracked path(s), ", "assets PASSED",
    ]  # fmt: skip
    assert [output.count(mark) for mark in marks] == [1] * len(marks)
    assert [output.index(mark) for mark in marks] == sorted(output.index(mark) for mark in marks)
    lines = output.splitlines()
    assert lines[-2:] == ["12 tracked path(s), 7 rule(s), 0 finding(s).", "assets PASSED"]
    start = lines.index("parent wins (2):")
    assert lines[start + 1 : start + 3] == ["  docs/guide.md", "  docs/ref.md"]
    assert "archive (1):" in lines and "  assets/old.txt" in lines
    assert not any(line.startswith("exclude (") for line in lines)
    assert "Finding" not in output  # one table: a clean tree has no findings to list


def test_the_preview_cuts_a_long_group_at_twenty(tmp_path, capsys):
    parent = make_parent(tmp_path, extra={f"many/f{i:02}": "x\n" for i in range(23)})
    make_build(parent)

    main(["promote", "assets", "--from", "b-1", "--framework-root", str(parent)])

    lines = capsys.readouterr().out.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("carry ("))
    assert lines[start] == "carry (28):"  # 23, and the five the fixture already carries
    assert lines[start + 21] == "  … +8 more"


# --- 3: applied ---------------------------------------------------------------------------------


def test_carry_3abc_the_bytes_that_arrive(world):
    carved(world, with_parent=False)

    carried(world)

    dest, parent = world.dest, world.parent
    for rel in ("docs/only.md", "retired/keep.md", ".ai/_directives/d.md", "hard-assets.toml"):
        assert (dest / rel).read_bytes() == (parent / rel).read_bytes()
        assert rel in tracked(dest)
    for rel in ("assets/old.txt", "tmp/junk.txt", "decoy.txt"):
        assert not (dest / rel).exists()
    for rel in ("docs/guide.md", "docs/ref.md"):
        assert (dest / rel).read_text(encoding="utf-8") == (parent / rel).read_text("utf-8")
    assert (dest / "docs/notes.md").read_text(encoding="utf-8") == "build notes\n"


def test_carry_3d_the_whole_message_and_the_detail(world):
    carved(world, with_parent=False)
    origin = f"fw@{out(world.parent, 'rev-parse', '--short', 'HEAD').strip()}"

    result = carried(world)

    assert message(world.dest) == "\n".join(
        [
            f"chore: carry the hard assets forward from {origin}",
            "",
            "Manifest hard-assets.toml: 5 carried, 1 archived, 1 dropped, 0 excluded, "
            "0 removed; 2 parent wins, 2 build kept.",
            "",
            "Parent wins (overwrote the build's copy):",
            "- docs/guide.md",
            "- docs/ref.md",
            "",
            "Build kept (differs from the parent; the build's copy stays):",
            "- .gitignore",
            "- docs/notes.md",
            "",
            "Promoted-Build: b-1",
        ]
    )
    assert detail(result, "carry:copy_assets") == (
        f"committed from {origin}: 5 carried, 2 parent wins"
    )


def test_carry_3e_a_carve_with_the_parent_leaves_no_parent_win(world):
    builds_copy = sha(world.build, "HEAD:docs/guide.md")
    carved(world)

    carried(world)

    assert "; 0 parent wins, " in first_body_line(world.dest)
    assert git(world.dest, "cat-file", "-e", builds_copy, check=False).returncode != 0


def test_carry_3fg_the_tree_is_clean_and_a_link_stays_a_link(world):
    carved(world)

    carried(world)

    assert out(world.dest, "status", "--porcelain") == ""
    assert os.readlink(world.dest / "docs/link") == "guide.md"
    assert out(world.dest, "ls-files", "-s", "docs/link").startswith("120000 ")


def test_carry_3h_the_builds_link_is_replaced_not_written_through(tmp_path):
    parent = make_parent(tmp_path)
    build = make_build(parent)
    outside = write(tmp_path, "outside.txt", "outside\n")
    (build / "docs/guide.md").unlink()
    os.symlink(outside, build / "docs/guide.md")
    commit(build)
    world = SimpleNamespace(parent=parent, build=build, dest=tmp_path / "de-99")
    carved(world, with_parent=False)
    assert (world.dest / "docs/guide.md").is_symlink()

    carried(world)

    assert not (world.dest / "docs/guide.md").is_symlink()
    assert (world.dest / "docs/guide.md").read_text(encoding="utf-8") == "parent guide\n"
    assert outside.read_text(encoding="utf-8") == "outside\n"


def test_a_linked_directory_is_never_carried_through(tmp_path):
    parent = make_parent(tmp_path, extra={"vendor/x.txt": "x\n"})
    build = make_build(parent)
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, build / "vendor")
    commit(build)
    world = SimpleNamespace(parent=parent, build=build, dest=tmp_path / "de-99")
    carved(world, with_parent=False)

    result = carry(world)

    assert result.status_of("carry:copy_assets") == FAIL
    assert "vendor is a symlink" in detail(result, "carry:copy_assets")
    assert list(outside.iterdir()) == []


def test_carry_3i_a_link_over_a_parent_win_is_carried_back(world):
    carved(world)
    carried(world)
    (world.dest / "docs/guide.md").unlink()
    os.symlink("notes.md", world.dest / "docs/guide.md")
    commit(world.dest, "link")

    result = carried(world)

    assert detail(result, "carry:copy_assets").endswith("0 carried, 1 parent wins")
    assert section(world.dest, "Parent wins") == ["docs/guide.md"]
    assert not (world.dest / "docs/guide.md").is_symlink()
    assert (world.dest / "docs/notes.md").read_text(encoding="utf-8") == "build notes\n"
    assert out(world.dest, "status", "--porcelain") == ""


def test_carry_3j_shared_paths_are_never_counted_archived_or_dropped(tmp_path):
    shared = {"assets/both.txt": "parent\n", "tmp/both.txt": "parent\n"}
    parent = make_parent(tmp_path, extra=shared)
    build = make_build(parent, extra={"assets/both.txt": "build\n", "tmp/both.txt": "build\n"})
    world = SimpleNamespace(parent=parent, build=build, dest=tmp_path / "de-99")
    preview = dry_detail(world)
    carved(world, with_parent=False)

    carried(world)

    assert "archive 1, drop 1," in preview
    assert ", 1 archived, 1 dropped, " in first_body_line(world.dest)


# --- 4, 5: re-runnable, and forced --------------------------------------------------------------


def test_carry_4_a_second_carry_is_nothing_to_carry(world):
    carved(world)
    carried(world)
    head = sha(world.dest)

    result = carried(world)

    assert detail(result, "carry:copy_assets").startswith("nothing to carry — carry 0, ")
    assert sha(world.dest) == head


def test_carry_4_a_failure_at_staging_is_resumed(world, monkeypatch):
    carved(world, with_parent=False)
    real = promote_build.run

    def failing(cmd, **kwargs):
        if cmd[:3] == ["git", "add", "-u"]:
            raise RuntimeError("staging failed")
        return real(cmd, **kwargs)

    monkeypatch.setattr(promote_build, "run", failing)
    assert carry(world).status_of("carry:copy_assets") == FAIL
    assert (world.dest / "docs/guide.md").read_text(encoding="utf-8") == "parent guide\n"
    monkeypatch.setattr(promote_build, "run", real)

    result = carried(world)

    assert detail(result, "carry:copy_assets").endswith("5 carried, 2 parent wins")
    assert section(world.dest, "Parent wins") == ["docs/guide.md", "docs/ref.md"]
    assert out(world.dest, "status", "--porcelain") == ""


def test_carry_5_an_ignored_carried_file_is_still_tracked(tmp_path):
    parent = make_parent(tmp_path, extra={"vendor/.gitignore": "*.bin\n"})
    write(parent, "vendor/blob.bin", "blob\n")
    git(parent, "add", "-f", "vendor/blob.bin")
    git(parent, "commit", "-m", "blob")
    world = SimpleNamespace(parent=parent, build=make_build(parent), dest=tmp_path / "de-99")
    carved(world)

    carried(world)

    assert "vendor/blob.bin" in tracked(world.dest)


# --- 6: the gate --------------------------------------------------------------------------------


def assert_refused(world, result: RunResult) -> None:
    assert result.status_of("carve:check_carry") == FAIL
    assert not os.path.lexists(world.dest)


def test_carry_6a_an_unclassified_parent_file(world):
    set_manifest(world.parent, _MANIFEST[:-1])

    result = carve(world)

    assert_refused(world, result)


def test_carry_6b_a_dirty_parent_is_refused_by_name(world):
    write(world.parent, "docs/guide.md", "changed\n")

    result = carve(world)

    assert_refused(world, result)
    assert "docs/guide.md" in detail(result, "carve:check_carry")
    assert "decoy.txt" not in detail(result, "carve:check_carry")


def test_carry_6b_the_untracked_decoy_alone_passes(world):
    assert carved(world).status_of("carve:check_carry") == PASS


def test_carry_6c_a_dry_run_checks_and_plans(world):
    result = promote_build.promote(world.build, world.dest, dry_run=True, parent=world.parent)

    assert detail(result, "carve:check_carry").endswith(f"preview against b-1: {_PREVIEW}")
    assert result.status_of("carve:check_carry") == PASS
    planned = [s.status for s in result.steps if s.name.startswith("carry:")]
    assert planned and set(planned) == {PLANNED}
    assert not os.path.lexists(world.dest)


def test_carry_6d_a_resume_from_carry_gates_again(world):
    carved(world)
    head = sha(world.dest)
    write(world.parent, "docs/guide.md", "edited after the carve\n")

    result = carry(world)

    assert result.status_of("carry:copy_assets") == FAIL
    assert "docs/guide.md" in detail(result, "carry:copy_assets")
    assert sha(world.dest) == head


def test_carry_6e_the_decoy_is_untracked_to_git(world):
    assert "?? decoy.txt" in out(world.parent, "status", "--porcelain").splitlines()


_WINDOWS = pytest.mark.parametrize(
    "window", [{"dry_run": True}, {"stop_after": "carve"}], ids=["dry_run", "stop_after"]
)


def assert_one_finding(tmp_path: Path, parent: Path, window: dict, finding: str) -> None:
    world = SimpleNamespace(parent=parent, build=make_build(parent), dest=tmp_path / "de-99")

    result = promote_build.promote(world.build, world.dest, parent=parent, **window)

    assert_refused(world, result)
    assert detail(result, "carve:check_carry").endswith(f"has 1 hard-asset finding(s): {finding}")


@_WINDOWS
def test_carry_6f_a_stale_rule_fails_the_check(tmp_path, window):
    parent = make_parent(tmp_path, rules=[rule("nothing/**"), *_MANIFEST])

    assert_one_finding(tmp_path, parent, window, "stale rule 1")


@_WINDOWS
def test_carry_6f_a_reproduced_path_fails_the_check(tmp_path, window):
    under_modules = rule("modules/**", source="parent")
    rules = [under_modules if entry == rule("modules/**") else entry for entry in _MANIFEST]
    parent = make_parent(tmp_path, extra={"modules/core/parent_only.py": "p = 1\n"})
    git(parent, "rm", "-q", _SAME_MODULE)  # the parent's one other path under `modules/`
    set_manifest(parent, rules)

    assert_one_finding(tmp_path, parent, window, "reproduced modules/core/parent_only.py")


# --- 7: the commands ----------------------------------------------------------------------------


def test_carry_7_build_passes_the_framework_root_as_parent(world, monkeypatch):
    calls = []
    monkeypatch.setattr(command, "promote", lambda **kw: calls.append(kw) or RunResult())

    main(["promote", "build", "--from", "b-1", "--to", "d",
          "--framework-root", str(world.parent)])  # fmt: skip

    assert calls[0]["parent"] == world.parent.resolve()


def test_carry_7_a_finding_stops_the_preview(world, monkeypatch, capsys):
    set_manifest(world.parent, [rule("nothing/**"), *_MANIFEST])
    monkeypatch.setattr(command, "plan_carry", lambda *a, **k: pytest.fail("a plan was made"))

    code = main(["promote", "assets", "--from", "b-1", "--framework-root", str(world.parent)])

    output = capsys.readouterr().out
    assert code == 2
    assert "Matched" in output and "Finding" in output and "1 finding(s)." in output
    assert "Carry preview" not in output
    assert output.splitlines()[-1] == "assets FAILED"


@pytest.mark.parametrize("bad", ["no-such-build", "excluding"])
def test_a_preview_that_cannot_be_made_prints_nothing(world, capsys, bad):
    if bad == "excluding":
        set_manifest(world.parent, [rule("**/secret.py", promote="exclude"), *_MANIFEST])
        make_build(world.parent, bad, extra={"modules/core/secret.py": "s = 1\n"})

    code = main(["promote", "assets", "--from", bad, "--framework-root", str(world.parent)])

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err.startswith("error: ")


# --- 8: a parent-only file in the reproduced half -----------------------------------------------


_TEST_FILE = "modules/core/tests/test_x.py"


def test_carry_8_a_parent_only_file_is_carried_until_the_build_holds_it(tmp_path):
    rules = [rule(_TEST_FILE), *_MANIFEST]
    parent = make_parent(tmp_path, extra={_TEST_FILE: "parent = 1\n"}, rules=rules)
    world = SimpleNamespace(parent=parent, build=make_build(parent), dest=tmp_path / "de-99")
    result = carved(world)
    assert detail(result, "carve:check_carry").startswith("8 rule(s); ")
    carried(world)

    assert (world.dest / _TEST_FILE).read_text(encoding="utf-8") == "parent = 1\n"
    assert (world.dest / "modules/core/src/app/core/__init__.py").read_text("utf-8") == "x = 1\n"
    assert _TEST_FILE in out(world.dest, "show", "--name-only", "--format=")

    write(world.build, _TEST_FILE, "build = 1\n")
    commit(world.build)
    plan = plan_carry(
        parent,
        load_manifest(parent),
        [_TEST_FILE],
        world.build,
        promote_build.carved_paths(world.build),
        other_file=promote_build.carved_file(world.build),
    )
    assert (plan.build_kept, plan.carry, plan.parent_wins) == ([_TEST_FILE], [], [])


# --- 9: exclude ---------------------------------------------------------------------------------


_EXCLUDE = rule("**/private-*", promote="exclude")
_SHARED_PRIVATE = "docs/private-shared.md"
_BUILD_PRIVATE = "docs/private-build.md"


def excluding_world(tmp_path: Path, parent_extra: dict | None = None) -> SimpleNamespace:
    parent = make_parent(
        tmp_path,
        extra={_SHARED_PRIVATE: "parent secret\n", **(parent_extra or {})},
        rules=[_EXCLUDE, *_MANIFEST],
    )
    build = make_build(
        parent,
        extra={
            _SHARED_PRIVATE: "build secret\n",
            _BUILD_PRIVATE: "build only secret\n",
            "docs/decoy.md": "decoy\n",
        },
    )
    return SimpleNamespace(parent=parent, build=build, dest=tmp_path / "de-99")


def test_carry_9abdef_neither_excluded_copy_arrives(tmp_path):
    world = excluding_world(tmp_path)
    carved(world)

    carried(world)

    for rel in (_SHARED_PRIVATE, _BUILD_PRIVATE):
        assert not (world.dest / rel).exists()
        assert rel not in history(world.dest)
    assert (world.dest / "docs/decoy.md").read_text(encoding="utf-8") == "decoy\n"
    assert ", 1 excluded, 0 removed; " in first_body_line(world.dest)

    head = sha(world.dest)
    result = carried(world)
    assert detail(result, "carry:copy_assets").startswith("nothing to carry — ")
    assert sha(world.dest) == head


@pytest.mark.parametrize(
    "parent_extra", [{}, {"docs/private-parent.md": "p\n"}], ids=["shared", "parent_only_too"]
)
def test_carry_9c_the_carve_counts_what_it_withheld_and_took(tmp_path, parent_extra):
    result = carved(excluding_world(tmp_path, parent_extra))

    assert detail(result, "carve:copy_tree").endswith(
        "; 2 left out by fw's manifest; 2 taken from fw"
    )


def test_carry_9g_a_resumed_carry_removes_a_newly_excluded_path(tmp_path):
    parent = make_parent(tmp_path, extra={_SHARED_PRIVATE: "parent secret\n"})
    build = make_build(parent, extra={_SHARED_PRIVATE: "build secret\n"})
    world = SimpleNamespace(parent=parent, build=build, dest=tmp_path / "de-99")
    carved(world)
    assert _SHARED_PRIVATE in tracked(world.dest)
    set_manifest(parent, [_EXCLUDE, *_MANIFEST])

    carried(world)

    assert _SHARED_PRIVATE not in tracked(world.dest)
    assert not (world.dest / _SHARED_PRIVATE).exists()
    assert ", 1 excluded, 0 removed; " in first_body_line(world.dest)


def test_carry_9h_an_exclude_rule_reaching_modules_raises(tmp_path):
    parent, other = trees(tmp_path, {}, {"modules/core/secret.py": "s"})

    with pytest.raises(ValueError, match=r"rule 1.*modules/core/secret\.py"):
        plan_carry(
            parent, rules_of(("**/secret.py", "exclude", "build")), [], other,
            ["modules/core/secret.py"],
        )  # fmt: skip


# --- 10: the restart, and the executor's compose properties -------------------------------------


class Docker:
    """A faked `subprocess.run` for the restart step: records each call."""

    def __init__(self, monkeypatch, count: str = "2\n", status: str = "Up 3 seconds\n"):
        self.calls: list[tuple] = []
        self.count, self.status = count, status
        monkeypatch.setattr(subprocess, "run", self)

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        output = ""
        if cmd[:2] == ["docker", "ps"]:
            output = self.status
        elif cmd == _EXEC_ARGV:
            output = self.count
        return subprocess.CompletedProcess(cmd, 0, output, "")

    def compose(self) -> list[tuple]:
        return [call for call in self.calls if call[0][:2] == ["docker", "compose"]]


def restart_step(monkeypatch, dest: Path):
    """The real step, as the pipeline holds it."""
    monkeypatch.setattr(promote_build, "restart_container", _REAL_RESTART)
    steps = promote_build.build_steps(dest.parent / "b", dest, dest.parent / "p")
    return next(step for step in steps if step.name == "carry:restart_container")


@pytest.fixture
def restarted(tmp_path):
    """A new parent holding two directive entries, one of them hidden."""
    dest = tmp_path / "de-99"
    write(dest, ".ai/_directives/d.md", "d\n")
    write(dest, ".ai/_directives/.hidden", "h\n")
    return dest


def test_carry_10a_equal_counts_pass(restarted, monkeypatch):
    docker = Docker(monkeypatch, "       2\n")

    result = restart_step(monkeypatch, restarted).run()

    assert result == "container restarted; it sees all 2 entries of .ai/_directives"
    assert [call[0] for call in docker.compose()] == [_RESTART_ARGV, _EXEC_ARGV]


@pytest.mark.parametrize("count", [1, 3], ids=["lower", "higher"])
def test_carry_10bc_a_different_count_names_both(restarted, monkeypatch, count):
    Docker(monkeypatch, f"{count}\n")

    with pytest.raises(RuntimeError, match=f"holds 2 entries on the host but {count} in"):
        restart_step(monkeypatch, restarted).run()


def test_carry_10d_a_container_never_up_raises(restarted, monkeypatch):
    docker = Docker(monkeypatch, status="Exited (1)\n")
    now = [0.0]
    clock = SimpleNamespace(
        monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds)
    )
    monkeypatch.setattr(promote_build, "time", clock)

    with pytest.raises(RuntimeError, match="not Up"):
        restart_step(monkeypatch, restarted).run()

    assert [call[0] for call in docker.compose()] == [_RESTART_ARGV]


def test_carry_10e_with_no_directives_nothing_is_counted(tmp_path, monkeypatch):
    dest = tmp_path / "de-99"
    dest.mkdir()
    docker = Docker(monkeypatch)

    assert restart_step(monkeypatch, dest).run() == "container restarted"
    assert [call[0] for call in docker.compose()] == [_RESTART_ARGV]


@pytest.mark.parametrize("output", ["no such directory", ""], ids=["text", "empty"])
def test_carry_10f_an_unreadable_count_names_the_output(restarted, monkeypatch, output):
    Docker(monkeypatch, output)

    with pytest.raises(RuntimeError) as caught:
        restart_step(monkeypatch, restarted).run()

    assert repr(output) in str(caught.value)


def test_executor_10dg_both_calls_run_in_the_destination_with_its_root(tmp_path, monkeypatch):
    write(tmp_path / "real" / "de-99", ".ai/_directives/d.md", "d\n")
    (tmp_path / "linked").symlink_to(tmp_path / "real")
    dest = tmp_path / "linked" / "de-99"
    monkeypatch.setenv("HOST_PROJECT_ROOT", str(tmp_path / "decoy"))
    docker = Docker(monkeypatch, "1\n")

    restart_step(monkeypatch, dest).run()

    calls = docker.compose()
    assert len(calls) == 2
    for _, kwargs in calls:
        assert kwargs["env"]["HOST_PROJECT_ROOT"] == str((tmp_path / "real" / "de-99").resolve())
        assert kwargs["cwd"] == dest


def test_executor_10f_14cf_argv_timeouts_and_stdin(restarted, monkeypatch):
    docker = Docker(monkeypatch)

    restart_step(monkeypatch, restarted).run()

    assert [(cmd, kwargs["timeout"]) for cmd, kwargs in docker.compose()] == [
        (_RESTART_ARGV, promote_build._DOCKER_TIMEOUT),
        (_EXEC_ARGV, promote_build._POETRY_TIMEOUT),
    ]
    assert all(kwargs["stdin"] is subprocess.DEVNULL for _, kwargs in docker.calls)


@pytest.mark.parametrize("with_parent", [True, False], ids=["given_the_parent", "removing"])
def test_executor_14ef_a_real_carry_runs_bounded_git_alone(tmp_path, monkeypatch, with_parent):
    world = excluding_world(tmp_path)
    carved(world, with_parent=with_parent)
    calls = []

    def recording(cmd, *args, **kwargs):
        calls.append((cmd, kwargs))
        return _REAL_RUN(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording)

    carried(world)

    assert {cmd[0] for cmd, _ in calls} == {"git"}
    ran = {cmd[1] for cmd, _ in calls}
    assert {"add", "commit", "diff", "status", "rev-parse"} <= ran
    assert ("rm" in ran) is not with_parent
    for cmd, kwargs in calls:
        assert kwargs["timeout"] == (60 if cmd == ["git", "ls-files", "-z"] else 120), cmd
        assert kwargs["stdin"] is subprocess.DEVNULL, cmd


# --- Executor 6e, 8 -----------------------------------------------------------------------------


def test_executor_6e_an_existing_destination_is_left_alone(world):
    write(world.dest, "mine.txt", "mine\n")

    result = promote_build.promote(
        world.build, world.dest, resume_from="carve:copy_tree", stop_after="carve:copy_tree",
        parent=world.parent,
    )  # fmt: skip

    assert result.status_of("carve:copy_tree") == FAIL
    assert str(world.dest) in detail(result, "carve:copy_tree")
    assert [p.name for p in world.dest.iterdir()] == ["mine.txt"]


def test_executor_8_the_step_names_with_a_parent(tmp_path):
    steps = promote_build.build_steps(tmp_path / "b", tmp_path / "d", tmp_path / "p")
    expected = [
        "carve:validate_source",
        "carve:check_destination",
        "carve:check_carry",
        "carve:copy_tree",
        "carve:move_packages",
        "carve:rename_namespace",
        "carve:rewrite_pyproject",
        "carve:rewrite_env",
        "carve:rewrite_compose",
        "carve:rewrite_gitignore",
        "carve:verify_namespace",
        "carve:git_init",
        "wire:host_poetry_install",
        "wire:docker_rebuild",
        "wire:container_poetry_core",
        "wire:container_poetry_orchestrator",
        "wire:verify_host_import",
        "wire:verify_container_import",
        "seal:commit_lockfiles",
        "carry:copy_assets",
        "carry:restart_container",
        "carry:check_references",
    ]

    assert [step.name for step in steps] == expected
    assert [step.name for step in steps if step.readonly] == expected[:3]


# --- References 7: the carry's report ------------------------------------------------------------


def references_step(dest: Path):
    steps = promote_build.build_steps(dest.parent / "b", dest, dest.parent / "p")
    return next(step for step in steps if step.name == "carry:check_references")


def test_references_7_a_carried_doc_citing_an_archived_report_passes(tmp_path):
    archived = "docs/reports/audit.md"
    parent = make_parent(
        tmp_path,
        extra={archived: "report\n", "docs/cites.md": f"See {archived}.\n"},
        rules=[rule("docs/reports/**", promote="archive"), *_MANIFEST],
    )
    world = SimpleNamespace(parent=parent, build=make_build(parent), dest=tmp_path / "de-99")
    carved(world)

    result = carried(world)

    assert not (world.dest / archived).exists()
    assert result.status_of("carry:check_references") == PASS
    assert detail(result, "carry:check_references") == (
        "1 dangling citation(s) to 1 target(s) in 1 file(s); 0 memory link(s) in 0 file(s) "
        f"— details: deltactl promote refs --framework-root {world.dest}"
    )


def test_references_7_a_new_parent_with_no_git_is_said_and_never_raised(tmp_path):
    dest = tmp_path / "de-99"
    write(dest, "a.md", "see docs/gone.md\n")

    assert references_step(dest).run() == (
        f"references not checked: not a git repository root (no .git): {dest} "
        f"— details: deltactl promote refs --framework-root {dest}"
    )


def test_references_7_a_git_timeout_is_said_and_never_raised(tmp_path, monkeypatch):
    dest = init_repo(tmp_path / "de-99")
    guarded = subprocess.run

    def timing_out(cmd, *args, **kwargs):
        if cmd == ["git", "ls-files", "-z"]:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return guarded(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", timing_out)

    said = references_step(dest).run()

    assert said.startswith(f"references not checked: git ls-files could not run in {dest}: ")
    assert said.endswith(f" — details: deltactl promote refs --framework-root {dest}")


def test_references_7_a_dry_run_plans_the_check(world):
    result = promote_build.promote(world.build, world.dest, dry_run=True, parent=world.parent)

    assert result.status_of("carry:check_references") == PLANNED


# --- Literal rendering 3 ------------------------------------------------------------------------


def test_literal_rendering_3_the_preview_prints_names_as_given(tmp_path, capsys):
    hostile = ["docs/[abc]*.md", "docs/[bold]x[/bold]"]
    parent = make_parent(tmp_path, extra={name: "x\n" for name in hostile})
    make_build(parent, "b[b]-1")

    code = main(["promote", "assets", "--from", "b[b]-1", "--framework-root", str(parent)])

    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    source = parent.resolve() / "data" / "b[b]-1"
    assert f"Carry preview — into a parent carved from {source}" in lines
    for name in hostile:
        assert f"  {name}" in lines


# --- 11: the build's edits ----------------------------------------------------------------------


def dry_detail(world) -> str:
    result = promote_build.promote(world.build, world.dest, dry_run=True, parent=world.parent)
    assert result.errors == []
    return detail(result, "carve:check_carry")


def edit(world, *names: str) -> None:
    for name in names:
        write(world.build, name, f"edited {name}\n")
    commit(world.build, "a milestone")


def test_carry_11a_an_untouched_parent_win_is_not_named(world):
    edit(world, "docs/later.md")

    assert "the build edited" not in dry_detail(world)


def test_carry_11bd_one_edited_parent_win_is_named_and_no_build_kept_one(world):
    edit(world, "docs/guide.md", "docs/notes.md")

    text = dry_detail(world)

    assert text.endswith(
        "; the parent's copy replaces 1 file(s) the build edited after scaffolding: docs/guide.md"
    )
    assert "docs/notes.md" not in text


def test_carry_11c_two_are_named_sorted(world):
    edit(world, "docs/ref.md")
    edit(world, "docs/guide.md")

    assert dry_detail(world).endswith(
        "replaces 2 file(s) the build edited after scaffolding: docs/guide.md, docs/ref.md"
    )


def test_an_edited_module_file_is_named_as_carved(tmp_path):
    satellite = "[satellite]\nname = 'brand'\n"
    module = "modules/core/src/app/core/same.py"
    parent = make_parent(
        tmp_path,
        extra={"modules/core/other.py": "o = 1\n"},
        rules=[rule(module, source="parent"), *_MANIFEST, satellite],
    )
    world = SimpleNamespace(parent=parent, build=make_build(parent), dest=tmp_path / "de-99")
    edit(world, "modules/core/src/delta/core/same.py")

    assert dry_detail(world).endswith(f"after scaffolding: {module}")


# --- 12: remove ---------------------------------------------------------------------------------


def test_carry_12_only_a_parent_source_rule_removes(tmp_path):
    parent = make_parent(tmp_path)
    build = make_build(parent, extra={"retired/gone.md": "gone\n", "docs/own.md": "own\n"})
    world = SimpleNamespace(parent=parent, build=build, dest=tmp_path / "de-99")
    carved(world)

    carried(world)

    assert not (world.dest / "retired/gone.md").exists()
    assert "retired/gone.md" not in history(world.dest)
    assert (world.dest / "docs/own.md").read_text(encoding="utf-8") == "own\n"


# --- 13: case collisions ------------------------------------------------------------------------


def test_carry_13_a_case_only_difference_fails_before_the_wire_phase(tmp_path):
    parent = make_parent(tmp_path, extra={"docs/case.md": "p\n"})
    build = make_build(parent, extra={"docs/Case.md": "b\n"})

    plan = plan_carry(
        parent, rules_of(("**", "carry", "build")), ["docs/case.md"], build, ["docs/Case.md"]
    )
    result = promote_build.promote(build, tmp_path / "de-99", parent=parent)

    assert plan.case_collisions == [("docs/case.md", "docs/Case.md")]
    assert result.status_of("carve:check_carry") == FAIL
    text = detail(result, "carve:check_carry")
    assert "docs/case.md" in text and "docs/Case.md" in text
    assert not os.path.lexists(tmp_path / "de-99")


# --- 14, 15, 16: what git is told and what it says ----------------------------------------------


def test_carry_14_a_removal_and_a_similar_file_are_no_rename(tmp_path):
    text = "".join(f"line {i}\n" for i in range(20))
    parent = make_parent(tmp_path, extra={"docs/new.md": text})
    build = make_build(parent, extra={"retired/old.md": text})
    world = SimpleNamespace(parent=parent, build=build, dest=tmp_path / "de-99")
    carved(world, with_parent=False)

    carried(world)

    line = first_body_line(world.dest)
    assert line.startswith("Manifest hard-assets.toml: 6 carried, ")
    assert ", 1 removed; " in line


@pytest.fixture
def accented(tmp_path):
    parent = make_parent(
        tmp_path, extra={"docs/café.md": "parent\n"}, rules=[_EXCLUDE, *_MANIFEST]
    )
    build = make_build(parent, extra={"docs/café.md": "build\n", "docs/private-é.md": "s\n"})
    world = SimpleNamespace(parent=parent, build=build, dest=tmp_path / "de-99")
    edit(world, "docs/café.md")
    return world


def test_carry_15a_the_edit_is_named_as_it_is(accented):
    assert dry_detail(accented).endswith("after scaffolding: docs/café.md")


def test_carry_15bc_the_commit_names_and_counts_it(accented):
    carved(accented, with_parent=False)

    carried(accented)

    assert "docs/café.md" in section(accented.dest, "Parent wins")
    assert ", 1 excluded, 0 removed; " in first_body_line(accented.dest)


def test_carry_16a_a_bracket_name_is_removed_alone(tmp_path):
    rules = [rule("docs/**", source="parent"), rule("**")]
    parent = make_parent(tmp_path, extra={"docs/a.md": "a\n"}, rules=rules)
    build = make_build(parent, extra={"docs/a.md": "a\n", "docs/[ab].md": "glob\n"})
    world = SimpleNamespace(parent=parent, build=build, dest=tmp_path / "de-99")
    carved(world, with_parent=False)

    carried(world)

    assert "docs/a.md" in tracked(world.dest)
    assert (world.dest / "docs/a.md").read_text(encoding="utf-8") == "a\n"
    assert "docs/[ab].md" not in tracked(world.dest)
    assert ", 1 removed; " in first_body_line(world.dest)


def test_carry_16b_a_bracket_name_is_added_alone(tmp_path):
    parent = make_parent(tmp_path, extra={"docs/[ab].md": "glob\n"})
    world = SimpleNamespace(parent=parent, build=make_build(parent), dest=tmp_path / "de-99")
    carved(world, with_parent=False)
    write(world.dest, "docs/a.md", "local\n")
    write(world.dest, ".git/info/exclude", "docs/a.md\n")

    carried(world)

    assert "docs/[ab].md" in tracked(world.dest)
    assert "docs/a.md" not in history(world.dest).splitlines()


# --- 17: the promotion point --------------------------------------------------------------------


_TRAILERS = "--format=%H %(trailers:key=Promoted-Build,valueonly,separator=%x2C)"


def promoted_commits(dest: Path) -> list[tuple[str, str]]:
    rows = out(dest, "log", "--first-parent", _TRAILERS).splitlines()
    return [(row.split()[0], row.split()[1]) for row in rows if len(row.split()) == 2]


def test_carry_17_the_trailer_marks_the_carry_commit_alone(world):
    carved(world)
    carried(world)
    assert promoted_commits(world.dest) == [(sha(world.dest), "b-1")]

    git(world.dest, "commit", "--amend", "-m", "no trailer")
    amended, tree = sha(world.dest), sha(world.dest, "HEAD^{tree}")
    carried(world)

    assert sha(world.dest, "HEAD^") == amended
    assert sha(world.dest, "HEAD^{tree}") == tree
    assert promoted_commits(world.dest) == [(sha(world.dest), "b-1")]

    head = sha(world.dest)
    result = carried(world)
    assert detail(result, "carry:copy_assets").startswith("nothing to carry — ")
    assert sha(world.dest) == head


# --- 18: an absent copy -------------------------------------------------------------------------


def test_carry_18a_an_absent_copy_is_identical_to_nothing(tmp_path):
    rules = rules_of(("k/**", "carry", "build"), ("p/**", "carry", "parent"))
    parent, other = trees(tmp_path, {}, {})

    plan = plan_carry(parent, rules, ["k/f", "p/f"], other, ["k/f", "p/f"])

    assert (plan.shared_same, plan.build_kept, plan.parent_wins) == (0, ["k/f"], ["p/f"])


def test_carry_18b_a_deleted_build_kept_file_stays_absent(world):
    (world.build / "docs/notes.md").unlink()

    result = carved(world)

    assert result.status_of("carve:check_carry") == PASS
    assert not (world.dest / "docs/notes.md").exists()


def test_carry_18c_a_deleted_parent_win_is_taken_from_the_parent(world):
    (world.build / "docs/guide.md").unlink()

    carved(world)

    assert (world.dest / "docs/guide.md").read_text(encoding="utf-8") == "parent guide\n"
