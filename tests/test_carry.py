"""The hard-asset carry: `plan_carry`, the carve's with-parent steps, `carry:copy_assets`,
`carry:restart_container` and the `promote assets --from` preview (Contract §7.1 Carry 1-18,
Executor 6 (e), 8, 10 (d) (f) (g), 14 (c) (e), Literal rendering 3).

Every test fakes `carry:restart_container` by replacing its function; only the restart tests run
the real step, with `subprocess.run` faked for `docker compose` and `docker ps`. No test runs a
real `docker` or `poetry`. The carve and the carry run real `git` over synthetic repositories.
"""

import os
import re
import subprocess
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from delta_console import assets, promote_build
from delta_console.assets import CarryPlan, parse_rules, plan_carry
from delta_console.cli import main
from delta_console.promote_build import (
    _CONTAINER_UP_TIMEOUT,
    _DOCKER_TIMEOUT,
    _POETRY_TIMEOUT,
    build_steps,
    carved_file,
    carved_paths,
    promote,
)
from delta_console.steps import FAIL, PASS, PLANNED
from tests.gitrepo import git, init_repo

_real_subprocess_run = subprocess.run
_REAL_RESTART = promote_build._restart_container


@pytest.fixture(autouse=True)
def _no_docker_or_poetry(monkeypatch):
    """A stray `docker` or `poetry` fails at once, instead of running first."""

    def guarded(argv, *args, **kwargs):
        first = argv if isinstance(argv, str) else (argv[0] if argv else "")
        if str(first).split(" ")[0] in ("docker", "poetry"):
            raise AssertionError(f"a test reached the boundary: {argv!r}")
        return _real_subprocess_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", guarded)


@pytest.fixture(autouse=True)
def _fake_restart_container(monkeypatch):
    """The step's function is replaced, never only its `docker compose` call."""
    monkeypatch.setattr(promote_build, "_restart_container", lambda dest: "container restarted (fake)")


@pytest.fixture(autouse=True)
def _git_identity(monkeypatch):
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "test@example.invalid")


@pytest.fixture(autouse=True)
def _wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "300")
    monkeypatch.delenv("NO_COLOR", raising=False)


# ---------------------------------------------------------------------------------------------
# Synthetic parents and builds
# ---------------------------------------------------------------------------------------------

COMPOSE = textwrap.dedent(
    """\
    name: b-1
    services:
      delta:
        build: .
        volumes:
          - ${HOST_PROJECT_ROOT}:/app
          - /var/run/docker.sock:/var/run/docker.sock
    """
)
PYPROJECT = '[tool.poetry]\nname = "b-1"\npackages = [{include = "delta", from = "modules/core/src"}]\n'
GITIGNORE = "__pycache__/\n.env\ndata/\n"


def put(root: Path, rel: str, content) -> None:
    """Write a file, or a symlink for `("link", target)`; `None` removes the path."""
    path = root / rel
    if os.path.lexists(path):
        path.unlink()
    if content is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, tuple):
        os.symlink(content[1], path)
    else:
        path.write_text(content, encoding="utf-8")


def rule(paths, promote="carry", source="build"):
    listed = ", ".join(f'"{p}"' for p in paths)
    return (
        f'[[rule]]\npaths = [{listed}]\npromote = "{promote}"\nsource = "{source}"\n'
        f'reason = "{promote} {paths[0]}"\n'
    )


def manifest(front=(), middle=()):
    return "\n".join(
        [
            *front,
            rule(["hard-assets.toml", ".gitignore", "README.md", "modules/**"]),
            *middle,
            rule(["docs/**"], source="parent"),
            rule(["notes/**"], "archive"),
            rule(["scratch/**"], "drop"),
        ]
    )


def parent_files(manifest_text: str) -> dict:
    return {
        "hard-assets.toml": manifest_text,
        ".gitignore": GITIGNORE,
        "README.md": "# readme\n",
        "modules/core/src/app/__init__.py": "VALUE = 1\n",
        "modules/orchestrator/src/app/__init__.py": "",
        "docs/guide.md": "guide v2\n",
        "docs/only.md": "parent only\n",
        "notes/n.md": "n\n",
        "scratch/s.md": "s\n",
    }


def build_files() -> dict:
    return {
        "docker-compose.yml": COMPOSE,
        "pyproject.toml": PYPROJECT,
        ".gitignore": GITIGNORE,
        "README.md": "# readme\n",
        "modules/core/src/delta/__init__.py": "VALUE = 1\n",
        "modules/orchestrator/src/delta/__init__.py": "",
        "docs/guide.md": "guide v1\n",
        "docs/build_only.md": "only the build holds this\n",
        "extra/x.txt": "x\n",
    }


def make_world(tmp_path, *, manifest_text=None, parent=None, build=None, name="b-1"):
    """A parent framework (the build in its git-ignored `data/`, an untracked decoy beside it)
    and a committed `delta.*` build; the destination is `de-99`, not yet created."""
    files = parent_files(manifest_text if manifest_text is not None else manifest())
    files.update(parent or {})
    root = init_repo(tmp_path / "fw", commit=False)
    for rel, content in files.items():
        put(root, rel, content)
    tracked = [rel for rel, content in files.items() if content is not None]
    git(root, "add", "-f", "--", *tracked)
    git(root, "commit", "-m", "the parent")
    put(root, "decoy.txt", "untracked and not ignored\n")

    source = init_repo(root / "data" / name, commit=False)
    sfiles = build_files()
    sfiles.update(build or {})
    for rel, content in sfiles.items():
        put(source, rel, content)
    git(source, "add", "-A")
    git(source, "commit", "-m", "the build")
    put(source, ".env", "HOST_PROJECT_ROOT=/old/root\n")
    put(source, "junk.txt", "untracked")
    return SimpleNamespace(parent=root, source=source, dest=tmp_path / "de-99", tmp=tmp_path)


def carve(world, *, with_parent=True, **kwargs):
    return promote(
        world.source,
        world.dest,
        parent=world.parent if with_parent else None,
        stop_after="carve",
        **kwargs,
    )


def carry(world, **kwargs):
    return promote(
        world.source,
        world.dest,
        parent=world.parent,
        resume_from="carry:copy_assets",
        stop_after="carry:copy_assets",
        **kwargs,
    )


def detail(result, name):
    return next(s.detail for s in result.steps if s.name == name)


def status_of(result, name):
    return next(s.status for s in result.steps if s.name == name)


def carved_and_carried(world, *, with_parent=False):
    first = carve(world, with_parent=with_parent)
    assert first.success, first.errors
    second = carry(world)
    assert second.success, second.errors
    return second


def short_sha(world):
    return git(world.parent, "rev-parse", "--short", "HEAD").stdout.strip()


def message(repo):
    return git(repo, "log", "-1", "--format=%B").stdout.rstrip("\n")


def head(repo):
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def tracked(repo):
    return [p for p in git(repo, "ls-files", "-z").stdout.split("\0") if p]


def everything_ever_committed(repo):
    """Every path of every commit, and every commit message."""
    return git(repo, "log", "--all", "--name-only", "--format=%B", "-z").stdout


def step_named(world, name):
    return next(s for s in build_steps(world.source, world.dest, world.parent) if s.name == name)


def paths_of(root: Path, files: dict) -> list[str]:
    return sorted(rel for rel, content in files.items() if content is not None)


# ---------------------------------------------------------------------------------------------
# Carry 1: the plan
# ---------------------------------------------------------------------------------------------

_PLAN_RULES = parse_rules(
    [
        {"paths": ["c/**"], "promote": "carry", "reason": "r"},
        {"paths": ["p/**"], "promote": "carry", "source": "parent", "reason": "r"},
        {"paths": ["a/**"], "promote": "archive", "reason": "r"},
        {"paths": ["d/**"], "promote": "drop", "reason": "r"},
    ]
)


def _tree(root: Path, files: dict) -> list[str]:
    for rel, content in files.items():
        put(root, rel, content)
    return sorted(files)


def test_carry_1_each_parent_path_lands_by_its_rule_and_by_content(tmp_path):
    parent, other = tmp_path / "parent", tmp_path / "other"
    parent_paths = _tree(
        parent,
        {
            "c/new": "1",
            "a/new": "2",
            "d/new": "3",
            "c/same": "same",
            "c/diff": "parent",
            "p/diff": "parent",
            "p/same": "same",
        },
    )
    other_paths = _tree(
        other,
        {"c/same": "same", "c/diff": "build", "p/diff": "build", "p/same": "same", "p/old": "o", "c/mine": "m"},
    )
    plan = plan_carry(parent, _PLAN_RULES, parent_paths, other, other_paths)
    assert plan.carry == ["c/new"]
    assert plan.archive == ["a/new"]
    assert plan.drop == ["d/new"]
    assert plan.parent_wins == ["p/diff"]
    assert plan.build_kept == ["c/diff"]
    assert plan.shared_same == 2
    assert plan.remove == ["p/old"]  # a build-only path under a carry / source = parent rule
    assert plan.exclude == [] and plan.case_collisions == []


def test_carry_1_an_unclassified_parent_path_raises(tmp_path):
    parent = tmp_path / "parent"
    paths = _tree(parent, {"c/x": "1", "stray": "2"})
    with pytest.raises(ValueError, match="stray"):
        plan_carry(parent, _PLAN_RULES, paths, tmp_path / "other", [])


def test_carry_1_a_build_only_path_under_another_rule_is_untouched(tmp_path):
    parent, other = tmp_path / "parent", tmp_path / "other"
    paths = _tree(parent, {"c/x": "1"})
    only = _tree(other, {"c/b": "1", "a/b": "1", "d/b": "1", "unruled": "1"})
    plan = plan_carry(parent, _PLAN_RULES, paths, other, only)
    assert plan.remove == [] and plan.carry == ["c/x"]


def test_carry_1_a_parent_link_and_a_file_holding_its_bytes_are_not_identical(tmp_path):
    parent, other = tmp_path / "parent", tmp_path / "other"
    _tree(parent, {"p/f": "bytes", "p/real": "bytes"})
    put(parent, "p/l", ("link", "real"))
    _tree(other, {"p/l": "bytes"})
    plan = plan_carry(parent, _PLAN_RULES, ["p/l", "p/real"], other, ["p/l"])
    assert plan.shared_same == 0
    assert plan.parent_wins == ["p/l"]  # and the carry places the link
    assert plan.carry == ["p/real"]


def test_carry_1_two_links_to_different_targets_holding_the_same_bytes_are_not_identical(tmp_path):
    parent, other = tmp_path / "parent", tmp_path / "other"
    _tree(parent, {"t1": "same bytes"})
    _tree(other, {"t2": "same bytes"})
    put(parent, "c/l", ("link", "../t1"))
    put(other, "c/l", ("link", "../t2"))
    plan = plan_carry(parent, _PLAN_RULES, ["c/l"], other, ["c/l"])
    assert plan.shared_same == 0 and plan.build_kept == ["c/l"]


def test_carry_1_two_links_with_the_same_target_text_are_identical(tmp_path):
    parent, other = tmp_path / "parent", tmp_path / "other"
    put(parent, "c/l", ("link", "nowhere"))  # a dangling link is still compared by its text
    put(other, "c/l", ("link", "nowhere"))
    plan = plan_carry(parent, _PLAN_RULES, ["c/l"], other, ["c/l"])
    assert plan.shared_same == 1 and plan.build_kept == [] and plan.parent_wins == []


def test_carry_1_summary_is_exact():
    plan = CarryPlan(
        carry=["a"],
        archive=["a", "b"],
        drop=["a", "b", "c"],
        exclude=list("abcd"),
        remove=list("abcde"),
        parent_wins=list("abcdef"),
        build_kept=list("abcdefg"),
        shared_same=8,
        case_collisions=[("a", "A")] * 9,
    )
    assert plan.summary() == (
        "carry 1, archive 2, drop 3, exclude 4, remove 5; "
        "shared: 6 parent wins, 7 build kept, 8 identical; 9 case collision(s)"
    )


def test_carry_1_the_other_copy_is_read_through_other_file(tmp_path):
    parent, other = tmp_path / "parent", tmp_path / "other"
    paths = _tree(parent, {"c/x": "same"})
    _tree(other, {"elsewhere/x": "same"})
    plan = plan_carry(parent, _PLAN_RULES, paths, other, ["c/x"], other_file=lambda p: other / "elsewhere/x")
    assert plan.shared_same == 1


# ---------------------------------------------------------------------------------------------
# Carry 2: carved paths
# ---------------------------------------------------------------------------------------------


def test_carry_2a_run_state_is_excluded_and_src_delta_maps_to_src_app(tmp_path):
    world = make_world(
        tmp_path,
        build={
            ".ai/foreman_state.json": "{}",
            ".ai/RETROSPECTIVE.md": "r",
            ".ai/milestones/MILESTONE_1.md": "m",
            ".claude/events.jsonl": "{}",
            ".ai/_directives/d.md": "d",
        },
    )
    paths = carved_paths(world.source)
    assert "modules/core/src/app/__init__.py" in paths
    assert not any("/src/delta/" in p for p in paths)
    assert ".ai/_directives/d.md" in paths
    assert not any(p.startswith(".ai/milestones/") or p.endswith(".jsonl") for p in paths)
    assert ".ai/foreman_state.json" not in paths and ".ai/RETROSPECTIVE.md" not in paths
    assert paths == sorted(paths)


def test_carry_2a_a_native_build_maps_to_itself(tmp_path):
    world = make_world(
        tmp_path,
        build={
            "modules/core/src/delta/__init__.py": None,
            "modules/orchestrator/src/delta/__init__.py": None,
            "modules/core/src/app/__init__.py": "VALUE = 1\n",
            "modules/orchestrator/src/app/__init__.py": "",
        },
    )
    git(world.source, "add", "-A")
    git(world.source, "commit", "-m", "native")
    assert "modules/core/src/app/__init__.py" in carved_paths(world.source)
    resolve = carved_file(world.source)
    assert resolve("modules/core/src/app/__init__.py") == world.source / "modules/core/src/app/__init__.py"


def test_carry_2_carved_file_reads_a_delta_build_at_src_delta(tmp_path):
    world = make_world(tmp_path)
    resolve = carved_file(world.source)
    assert resolve("modules/core/src/app/__init__.py") == world.source / "modules/core/src/delta/__init__.py"
    assert resolve("docs/guide.md") == world.source / "docs/guide.md"


def _plan_against(world):
    return plan_carry(
        world.parent,
        assets.load_manifest(world.parent),
        assets.tracked_paths(world.parent),
        world.source,
        carved_paths(world.source),
        other_file=carved_file(world.source),
    )


def test_carry_2b_a_delta_build_module_file_identical_to_the_parents_previews_as_identical(tmp_path):
    world = make_world(tmp_path)
    plan = _plan_against(world)
    assert "modules/core/src/app/__init__.py" not in plan.build_kept
    assert plan.shared_same == 4  # .gitignore, README.md and the two module files


def test_carry_2c_check_carry_detail_names_the_build_and_the_identical_module_file(tmp_path):
    world = make_world(tmp_path)
    result = promote(world.source, world.dest, parent=world.parent, dry_run=True)
    assert detail(result, "carve:check_carry") == (
        "4 rule(s); preview against b-1: carry 2, archive 1, drop 1, exclude 0, remove 1; "
        "shared: 1 parent wins, 0 build kept, 4 identical; 0 case collision(s)"
    )
    assert str(world.source) not in detail(result, "carve:check_carry")


def test_carry_2d_assets_from_previews_the_module_file_as_identical(tmp_path, capsys):
    world = make_world(tmp_path)
    assert main(["promote", "assets", "--from", "b-1", "--framework-root", str(world.parent)]) == 0
    out = capsys.readouterr().out
    assert "shared: 1 parent wins, 0 build kept, 4 identical" in out
    # after the tables and before the summary line
    order = ["Matched", "Carry preview — into a parent carved from ", "shared: 1 parent wins",
             "tracked path(s), ", "assets PASSED"]
    assert [out.count(text) for text in order] == [1] * 5
    assert sorted(order, key=out.index) == order


# ---------------------------------------------------------------------------------------------
# Carry 3: the applied carry
# ---------------------------------------------------------------------------------------------


def test_carry_3a_carried_files_equal_the_parents_bytes(tmp_path):
    world = make_world(tmp_path)
    carved_and_carried(world, with_parent=False)
    for rel in ("hard-assets.toml", "docs/only.md"):
        assert (world.dest / rel).read_bytes() == (world.parent / rel).read_bytes()
        assert rel in tracked(world.dest)


def test_carry_3b_archived_dropped_and_untracked_files_are_absent(tmp_path):
    world = make_world(tmp_path)
    carved_and_carried(world, with_parent=False)
    assert not (world.dest / "notes/n.md").exists()
    assert not (world.dest / "scratch/s.md").exists()
    assert not (world.dest / "decoy.txt").exists()
    assert not (world.dest / "junk.txt").exists()


def test_carry_3c_parent_wins_files_equal_the_parents_and_build_kept_the_builds(tmp_path):
    world = make_world(tmp_path, build={"README.md": "# build readme\n"})
    carved_and_carried(world, with_parent=False)
    assert (world.dest / "docs/guide.md").read_text() == "guide v2\n"
    assert (world.dest / "README.md").read_text() == "# build readme\n"


def test_carry_3d_the_commit_message_is_the_layout_line_for_line(tmp_path):
    world = make_world(tmp_path, build={"README.md": "# build readme\n"})
    result = carved_and_carried(world, with_parent=False)
    label = f"fw@{short_sha(world)}"
    assert message(world.dest) == "\n".join(
        [
            f"chore: carry the hard assets forward from {label}",
            "",
            "Manifest hard-assets.toml: 2 carried, 1 archived, 1 dropped, 0 excluded, 1 removed; "
            "1 parent wins, 1 build kept.",
            "",
            "Parent wins (overwrote the build's copy):",
            "- docs/guide.md",
            "",
            "Build kept (differs from the parent; the build's copy stays):",
            "- README.md",
            "",
            "Promoted-Build: b-1",
        ]
    )
    assert detail(result, "carry:copy_assets") == f"committed from {label}: 2 carried, 1 parent wins"
    body = message(world.dest)
    assert "notes/n.md" not in body and "scratch/s.md" not in body and "build_only" not in body


def test_carry_3d_an_empty_section_is_omitted(tmp_path):
    world = make_world(tmp_path, build={"docs/guide.md": "guide v2\n", "docs/build_only.md": None})
    carved_and_carried(world, with_parent=False)
    body = message(world.dest)
    assert "Parent wins" not in body and "Build kept" not in body
    assert body.endswith(
        "0 removed; 0 parent wins, 0 build kept.\n\nPromoted-Build: b-1"
    )


def test_carry_3e_with_the_carve_given_the_parent_the_carry_counts_no_parent_wins(tmp_path):
    world = make_world(tmp_path)
    first = carve(world)
    assert first.success, first.errors
    assert detail(first, "carve:copy_tree").endswith("; 1 left out by fw's manifest; 1 taken from fw")
    second = carry(world)
    assert second.success, second.errors
    assert detail(second, "carry:copy_assets").endswith(": 2 carried, 0 parent wins")
    assert "Parent wins" not in message(world.dest)
    assert (world.dest / "docs/guide.md").read_text() == "guide v2\n"
    # the build's copy of the parent-wins file is no object of the new parent
    assert "guide v1" not in git(world.dest, "log", "--all", "-p").stdout


def test_carry_3f_the_tree_is_clean_afterwards(tmp_path):
    world = make_world(tmp_path)
    carved_and_carried(world, with_parent=False)
    assert git(world.dest, "status", "--porcelain").stdout == ""


def test_carry_3g_a_parents_tracked_symlink_is_carried_as_a_link(tmp_path):
    world = make_world(tmp_path, parent={"docs/link.md": ("link", "guide.md")})
    carved_and_carried(world, with_parent=False)
    link = world.dest / "docs/link.md"
    assert link.is_symlink() and os.readlink(link) == "guide.md"
    assert git(world.dest, "ls-files", "-s", "docs/link.md").stdout.startswith("120000")


def test_carry_3h_a_build_link_at_a_parent_wins_path_is_replaced_and_its_target_left_alone(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n")
    world = make_world(tmp_path, build={"docs/guide.md": ("link", str(outside))})
    carved_and_carried(world, with_parent=False)
    guide = world.dest / "docs/guide.md"
    assert not guide.is_symlink()
    assert guide.read_text() == "guide v2\n"
    assert outside.read_text() == "outside\n"


def test_carry_3i_a_file_turned_into_a_link_after_the_carry_is_carried_back(tmp_path):
    world = make_world(tmp_path)
    carved_and_carried(world, with_parent=True)
    guide = world.dest / "docs/guide.md"
    guide.unlink()
    os.symlink("only.md", guide)
    git(world.dest, "add", "-A")
    git(world.dest, "commit", "-m", "turn the file into a link")
    again = carry(world)
    assert again.success, again.errors
    assert detail(again, "carry:copy_assets").endswith("0 carried, 1 parent wins")
    assert "Parent wins (overwrote the build's copy):\n- docs/guide.md" in message(world.dest)
    assert not guide.is_symlink() and guide.read_text() == "guide v2\n"
    assert git(world.dest, "status", "--porcelain").stdout == ""


def test_carry_3j_shared_archive_and_drop_paths_are_not_counted(tmp_path):
    shared = {"notes/shared.md": "same\n", "scratch/shared.md": "same\n"}
    world = make_world(tmp_path, parent=shared, build=shared)
    plan = _plan_against(world)
    assert (len(plan.archive), len(plan.drop)) == (1, 1)  # the parent-only paths alone
    carved_and_carried(world, with_parent=False)
    first_line = message(world.dest).split("\n")[2]
    assert f"{len(plan.archive)} archived, {len(plan.drop)} dropped" in first_line


# ---------------------------------------------------------------------------------------------
# Carry 4 and 5: re-runnable, forced
# ---------------------------------------------------------------------------------------------


def test_carry_4_a_second_carry_is_nothing_to_carry_and_head_is_unchanged(tmp_path):
    world = make_world(tmp_path)
    carved_and_carried(world, with_parent=False)
    before = head(world.dest)
    again = carry(world)
    assert again.success, again.errors
    assert detail(again, "carry:copy_assets").startswith("nothing to carry — carry 0, ")
    assert head(world.dest) == before


def test_carry_4_a_carry_that_failed_at_staging_commits_the_overwrites_when_resumed(tmp_path, monkeypatch):
    world = make_world(tmp_path)
    assert carve(world, with_parent=False).success
    real_run = promote_build.run

    def failing(cmd, **kwargs):
        if cmd[:3] == ["git", "add", "-u"]:
            raise RuntimeError("staging failed")
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(promote_build, "run", failing)
    failed = carry(world)
    assert status_of(failed, "carry:copy_assets") == FAIL
    assert (world.dest / "docs/guide.md").read_text() == "guide v2\n"  # copied, not staged
    monkeypatch.setattr(promote_build, "run", real_run)
    resumed = carry(world)
    assert resumed.success, resumed.errors
    assert detail(resumed, "carry:copy_assets").endswith("1 parent wins")
    assert "Parent wins (overwrote the build's copy):\n- docs/guide.md" in message(world.dest)
    assert git(world.dest, "status", "--porcelain").stdout == ""


def test_carry_5_a_carried_file_the_carried_gitignore_names_is_still_tracked(tmp_path):
    ignored = GITIGNORE + "docs/only.md\n"
    world = make_world(tmp_path, parent={".gitignore": ignored}, build={".gitignore": ignored})
    carved_and_carried(world, with_parent=False)
    assert "docs/only.md" in tracked(world.dest)


# ---------------------------------------------------------------------------------------------
# Carry 6: the gate
# ---------------------------------------------------------------------------------------------


def test_carry_6a_an_unclassified_parent_file_fails_check_carry_and_the_destination_is_never_created(tmp_path):
    world = make_world(tmp_path, parent={"stray.txt": "x"})
    result = carve(world)
    assert status_of(result, "carve:check_carry") == FAIL
    assert "unclassified stray.txt" in detail(result, "carve:check_carry")
    assert not world.dest.exists()


def test_carry_6b_a_dirty_parent_fails_while_the_untracked_decoy_alone_does_not(tmp_path):
    world = make_world(tmp_path)
    assert carve(world, dry_run=True).success  # the decoy alone: the gate reads tracked changes only
    (world.parent / "docs/guide.md").write_text("edited, uncommitted\n")
    result = carve(world)
    assert status_of(result, "carve:check_carry") == FAIL
    assert "uncommitted" in detail(result, "carve:check_carry")
    assert not world.dest.exists()


def test_carry_6c_a_dry_run_runs_the_gate_for_real_and_plans_the_carry(tmp_path):
    world = make_world(tmp_path)
    result = promote(world.source, world.dest, parent=world.parent, dry_run=True)
    assert status_of(result, "carve:check_carry") == PASS
    assert detail(result, "carve:check_carry").startswith("4 rule(s); preview against b-1: carry 2, ")
    carry_steps = [s for s in result.steps if s.name.startswith("carry:")]
    assert [s.name for s in carry_steps][:2] == ["carry:copy_assets", "carry:restart_container"]
    assert all(s.status == PLANNED for s in carry_steps)
    assert not world.dest.exists()


def test_carry_6d_a_resume_from_carry_regates_so_a_parent_edited_after_the_carve_is_refused(tmp_path):
    world = make_world(tmp_path)
    assert carve(world).success
    before = head(world.dest)
    (world.parent / "docs/guide.md").write_text("edited after the carve\n")
    result = carry(world)
    assert status_of(result, "carry:copy_assets") == FAIL
    assert "uncommitted" in detail(result, "carry:copy_assets")
    assert head(world.dest) == before


def test_carry_6e_the_decoy_is_listed_untracked_by_status_in_the_parent(tmp_path):
    world = make_world(tmp_path)
    assert "?? decoy.txt" in git(world.parent, "status", "--porcelain").stdout


_STALE = rule(["nothing/**"])


def _reproduced_world(tmp_path):
    text = rule(["modules/**"], source="parent") + rule(["hard-assets.toml", ".gitignore", "README.md"])
    files = {
        "modules/core/src/app/__init__.py": None,
        "modules/orchestrator/src/app/__init__.py": None,
        "docs/guide.md": None,
        "docs/only.md": None,
        "notes/n.md": None,
        "scratch/s.md": None,
        "modules/core/parent_only.py": "x = 1\n",
    }
    return make_world(tmp_path, manifest_text=text, parent=files)


@pytest.mark.parametrize("kind", ["stale", "reproduced"])
@pytest.mark.parametrize("dry_run", [True, False])
def test_carry_6f_a_manifest_finding_plan_carry_accepts_fails_check_carry(tmp_path, kind, dry_run):
    if kind == "stale":
        world = make_world(tmp_path, manifest_text=_STALE + manifest())
        expected = "has 1 hard-asset finding(s): stale rule 1"
    else:
        world = _reproduced_world(tmp_path)
        expected = "has 1 hard-asset finding(s): reproduced modules/core/parent_only.py"
    result = carve(world, dry_run=dry_run)
    assert status_of(result, "carve:check_carry") == FAIL
    assert detail(result, "carve:check_carry").endswith(expected)
    assert not world.dest.exists()


# ---------------------------------------------------------------------------------------------
# Carry 7: the commands
# ---------------------------------------------------------------------------------------------


def test_carry_7_promote_build_passes_the_framework_root_as_the_parent(tmp_path, monkeypatch):
    from delta_console.commands import promote as promote_command
    from delta_console.steps import RunResult, StepResult

    seen = {}

    def fake(source, dest, **kwargs):
        seen.update(kwargs)
        return RunResult(steps=[StepResult("carve:validate_source", PASS, "")], dry_run=False)

    monkeypatch.setattr(promote_command, "promote", fake)
    world = make_world(tmp_path)
    assert main(["promote", "build", "--from", "b-1", "--to", str(world.dest),
                 "--framework-root", str(world.parent)]) == 0
    assert seen["parent"] == world.parent.resolve()


def test_carry_7_assets_from_prints_the_carry_preview_with_its_group_counts(tmp_path, capsys):
    world = make_world(tmp_path)
    assert main(["promote", "assets", "--from", "b-1", "--framework-root", str(world.parent)]) == 0
    out = capsys.readouterr().out
    assert f"Carry preview — into a parent carved from {world.source}" in out
    assert "carry 2, archive 1, drop 1, exclude 0, remove 1; shared: 1 parent wins" in out
    for line in ("carry (2)", "archive (1)", "drop (1)", "remove (1)", "parent wins (1)"):
        assert line in out
    assert "docs/only.md" in out and "docs/build_only.md" in out
    assert "exclude (" not in out and "build kept (" not in out and "case collisions (" not in out
    assert out.rstrip().endswith("assets PASSED")


def test_carry_7_assets_from_over_a_manifest_finding_fails_without_a_preview(tmp_path, capsys, monkeypatch):
    from delta_console.commands import promote as promote_command

    world = make_world(tmp_path, parent={"stray.txt": "x"})

    def never(*args, **kwargs):
        raise AssertionError("a plan was computed")

    monkeypatch.setattr(promote_command, "plan_carry", never)
    assert main(["promote", "assets", "--from", "b-1", "--framework-root", str(world.parent)]) == 2
    out = capsys.readouterr().out
    assert "unclassified" in out and "stray.txt" in out
    assert "tracked path(s)" in out and "assets FAILED" in out
    assert "Carry preview" not in out


def test_carry_7_assets_without_from_is_unchanged(tmp_path, capsys):
    world = make_world(tmp_path)
    assert main(["promote", "assets", "--framework-root", str(world.parent)]) == 0
    out = capsys.readouterr().out
    assert "assets PASSED" in out and "Carry preview" not in out


def test_carry_7_a_preview_group_shows_twenty_paths_and_counts_the_rest(tmp_path, capsys):
    many = {f"docs/p{i:02d}.md": "x\n" for i in range(25)}
    world = make_world(tmp_path, parent=many)
    assert main(["promote", "assets", "--from", "b-1", "--framework-root", str(world.parent)]) == 0
    out = capsys.readouterr().out
    assert "carry (27)" in out
    assert "docs/p00.md" in out and "… +7 more" in out


def test_carry_7_a_preview_that_raises_reaches_main_with_nothing_on_stdout(tmp_path, capsys):
    world = make_world(tmp_path)
    assert main(["promote", "assets", "--from", "no-such-build", "--framework-root", str(world.parent)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")


def test_carry_7_a_plan_error_reaches_main_with_nothing_on_stdout(tmp_path, capsys):
    # An `exclude` rule that reaches a build-only file under modules/: `check_assets` cannot see it.
    world = make_world(
        tmp_path,
        manifest_text=manifest(front=[rule(["modules/core/src/app/mine.py"], "exclude")]),
        build={"modules/core/src/delta/mine.py": "x = 1\n"},
    )
    assert main(["promote", "assets", "--from", "b-1", "--framework-root", str(world.parent)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "modules/core/src/app/mine.py" in captured.err and "rule 1" in captured.err


# ---------------------------------------------------------------------------------------------
# Carry 8: a parent-only file in the reproduced half
# ---------------------------------------------------------------------------------------------


def _test_file_world(tmp_path, build=None):
    text = manifest(front=[rule(["modules/core/tests/test_x.py"])])
    parent = {"modules/core/tests/test_x.py": "parent test\n", "modules/core/src/app/__init__.py": "VALUE = 2\n"}
    return make_world(tmp_path, manifest_text=text, parent=parent, build=build)


def test_carry_8_the_parents_test_file_is_carried_and_the_builds_code_stays_the_builds(tmp_path):
    world = _test_file_world(tmp_path)
    assert assets.check_assets(world.parent).findings == []
    plan = _plan_against(world)
    assert "modules/core/tests/test_x.py" in plan.carry
    assert "modules/core/src/app/__init__.py" in plan.build_kept
    carved_and_carried(world, with_parent=True)
    assert (world.dest / "modules/core/tests/test_x.py").read_text() == "parent test\n"
    assert (world.dest / "modules/core/src/app/__init__.py").read_text() == "VALUE = 1\n"


def test_carry_8_once_the_build_holds_the_same_path_the_builds_copy_is_kept(tmp_path):
    world = _test_file_world(tmp_path, build={"modules/core/tests/test_x.py": "build test\n"})
    plan = _plan_against(world)
    assert "modules/core/tests/test_x.py" in plan.build_kept
    assert "modules/core/tests/test_x.py" not in plan.carry + plan.parent_wins


# ---------------------------------------------------------------------------------------------
# Carry 9: exclude
# ---------------------------------------------------------------------------------------------

_EXCLUDE_MANIFEST = manifest(
    front=[rule(["keep/secret*.md"], "exclude")], middle=[rule(["keep/**"])]
)
_EXCLUDE_PARENT = {"keep/secret_shared.md": "parent secret\n", "keep/pub.md": "pub\n"}


def _exclude_world(tmp_path, *, build_only=True, extra_parent=None):
    build = {
        "keep/secret_shared.md": "build secret\n",
        "keep/decoy.md": "a decoy\n",
        "docs/guide2.md": "guide2 v1\n",
        "docs/build_only.md": None,
    }
    if build_only:
        build["keep/secret_buildonly.md"] = "only the build\n"
    parent = {**_EXCLUDE_PARENT, "docs/guide2.md": "guide2 v2\n", **(extra_parent or {})}
    return make_world(tmp_path, manifest_text=_EXCLUDE_MANIFEST, parent=parent, build=build)


def test_carry_9a_excluded_build_only_and_shared_files_are_absent_after_the_carry(tmp_path):
    world = _exclude_world(tmp_path)
    plan = _plan_against(world)
    assert plan.exclude == ["keep/secret_buildonly.md", "keep/secret_shared.md"]
    carved_and_carried(world, with_parent=True)
    assert not (world.dest / "keep/secret_shared.md").exists()
    assert not (world.dest / "keep/secret_buildonly.md").exists()


def test_carry_9b_a_decoy_under_the_broader_carry_rule_survives(tmp_path):
    world = _exclude_world(tmp_path)
    carved_and_carried(world, with_parent=True)
    assert (world.dest / "keep/decoy.md").read_text() == "a decoy\n"


def test_carry_9c_the_carves_detail_counts_what_it_left_out_and_took(tmp_path):
    world = _exclude_world(tmp_path)
    result = carve(world)
    assert result.success, result.errors
    assert detail(result, "carve:copy_tree").endswith("; 2 left out by fw's manifest; 2 taken from fw")


def test_carry_9c_an_excluded_path_only_the_parent_holds_is_not_counted_left_out(tmp_path):
    world = _exclude_world(tmp_path, extra_parent={"keep/secret_parentonly.md": "x\n"})
    result = carve(world)
    assert result.success, result.errors
    assert detail(result, "carve:copy_tree").endswith("; 2 left out by fw's manifest; 2 taken from fw")


def test_carry_9d_neither_excluded_path_is_in_any_commit_or_message(tmp_path):
    world = _exclude_world(tmp_path)
    carved_and_carried(world, with_parent=True)
    history = everything_ever_committed(world.dest)
    assert "secret_shared" not in history and "secret_buildonly" not in history
    assert "only the build" not in git(world.dest, "log", "--all", "-p").stdout


def test_carry_9e_the_first_body_line_counts_the_parents_own_copy_as_excluded(tmp_path):
    world = _exclude_world(tmp_path)
    carved_and_carried(world, with_parent=True)
    assert "1 excluded, 0 removed" in message(world.dest).split("\n")[2]


def test_carry_9f_a_second_carry_is_nothing_to_carry(tmp_path):
    world = _exclude_world(tmp_path)
    carved_and_carried(world, with_parent=True)
    before = head(world.dest)
    assert detail(carry(world), "carry:copy_assets").startswith("nothing to carry")
    assert head(world.dest) == before


def test_carry_9g_a_resumed_carry_removes_a_shared_path_the_manifest_now_excludes(tmp_path):
    world = _exclude_world(tmp_path, build_only=False)
    assert carve(world, with_parent=False).success
    assert (world.dest / "keep/secret_shared.md").exists()
    result = carry(world)
    assert result.success, result.errors
    assert not (world.dest / "keep/secret_shared.md").exists()
    assert "1 excluded, 0 removed" in message(world.dest).split("\n")[2]


def test_carry_9h_an_exclude_rule_reaching_a_build_only_modules_file_makes_the_plan_raise(tmp_path):
    rules = parse_rules(
        [
            {"paths": ["modules/**"], "promote": "exclude", "reason": "r"},
            {"paths": ["c/**"], "promote": "carry", "reason": "r"},
        ]
    )
    parent, other = tmp_path / "parent", tmp_path / "other"
    _tree(other, {"modules/x/only_here.py": "x"})
    _tree(parent, {"c/f": "1"})
    with pytest.raises(ValueError, match=r"rule 1.*modules/x/only_here\.py"):
        plan_carry(parent, rules, ["c/f"], other, ["modules/x/only_here.py"])


# ---------------------------------------------------------------------------------------------
# Carry 10: the restart, with `docker` faked
# ---------------------------------------------------------------------------------------------


class DockerFake:
    def __init__(self, count="3\n", ps="Up 5 seconds"):
        self.count, self.ps, self.calls = count, ps, []

    def __call__(self, argv, *args, **kwargs):
        self.calls.append((list(argv), kwargs))
        if argv[:3] == ["docker", "compose", "exec"]:
            return subprocess.CompletedProcess(argv, 0, self.count, "")
        if argv[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(argv, 0, self.ps + "\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def compose(self):
        return [(a, k) for a, k in self.calls if a[:2] == ["docker", "compose"]]

    def execs(self):
        return [(a, k) for a, k in self.calls if a[:3] == ["docker", "compose", "exec"]]


@pytest.fixture
def restart(monkeypatch, tmp_path):
    """The real restart step over a destination holding three `.ai/_directives` entries, one
    hidden; `HOST_PROJECT_ROOT` in the caller's environment is a decoy."""
    decoy = tmp_path / "decoy-root"
    decoy.mkdir()
    monkeypatch.setenv("HOST_PROJECT_ROOT", str(decoy))
    monkeypatch.setattr(promote_build, "_restart_container", _REAL_RESTART)
    dest = tmp_path / "de-99"
    directives = dest / ".ai" / "_directives"
    directives.mkdir(parents=True)
    for name in ("a.md", "b.md", ".hidden"):
        (directives / name).write_text("x")

    def go(fake):
        monkeypatch.setattr(subprocess, "run", fake)
        return SimpleNamespace(dest=dest, run=lambda: promote_build._restart_container(dest))

    return go


def test_carry_10a_it_passes_when_the_container_counts_what_the_host_holds(restart):
    fake = DockerFake(count="3\n")
    case = restart(fake)
    assert case.run() == "container restarted; it sees all 3 entries of .ai/_directives"
    assert fake.compose()[0][0] == ["docker", "compose", "restart", "delta"]


def test_carry_10b_a_lower_count_raises_naming_both(restart):
    case = restart(DockerFake(count="2\n"))
    with pytest.raises(RuntimeError, match=r"(?s)(?=.*\b2\b)(?=.*\b3\b)"):
        case.run()


def test_carry_10c_a_higher_count_raises_naming_both(restart):
    case = restart(DockerFake(count="4\n"))
    with pytest.raises(RuntimeError, match=r"(?s)(?=.*\b4\b)(?=.*\b3\b)"):
        case.run()


def test_carry_10d_a_container_that_never_reaches_up_raises(restart, monkeypatch):
    monkeypatch.setattr(promote_build, "_CONTAINER_UP_TIMEOUT", 0)
    fake = DockerFake(ps="Exited (1) 3 seconds ago")
    case = restart(fake)
    with pytest.raises(RuntimeError, match="not Up"):
        case.run()
    assert fake.execs() == []


def test_carry_10e_a_destination_without_directives_passes_and_runs_no_exec(restart):
    fake = DockerFake()
    case = restart(fake)
    (case.dest / ".ai" / "_directives" / "a.md").unlink()
    for child in list((case.dest / ".ai" / "_directives").iterdir()):
        child.unlink()
    (case.dest / ".ai" / "_directives").rmdir()
    assert case.run() == "container restarted"
    assert fake.execs() == []


@pytest.mark.parametrize("output", ["not a number\n", "", "  \n", "3 4\n"])
def test_carry_10f_an_exec_output_that_is_not_an_integer_raises_naming_its_repr(restart, output):
    case = restart(DockerFake(count=output))
    with pytest.raises(RuntimeError) as caught:
        case.run()
    assert type(caught.value) is RuntimeError
    assert repr(output.strip()) in str(caught.value)


def test_executor_10d_the_restart_and_the_exec_receive_the_destination_as_host_project_root(restart):
    fake = DockerFake()
    case = restart(fake)
    case.run()
    compose = fake.compose()
    assert [a[2] for a, _ in compose] == ["restart", "exec"]
    for _argv, kwargs in compose:
        assert kwargs["env"] is not None
        assert kwargs["env"]["HOST_PROJECT_ROOT"] == str(case.dest.resolve())


def test_executor_10d_the_poll_probe_gets_the_destination_too(restart):
    fake = DockerFake()
    case = restart(fake)
    case.run()
    probes = [(a, k) for a, k in fake.calls if a[:2] == ["docker", "ps"]]
    assert probes and all(k["env"]["HOST_PROJECT_ROOT"] == str(case.dest.resolve()) for _, k in probes)


def test_executor_10f_the_exec_argv_is_exactly_the_prescribed_list(restart):
    fake = DockerFake()
    restart(fake).run()
    (argv, _kwargs), = fake.execs()
    assert argv == ["docker", "compose", "exec", "-T", "delta", "sh", "-c", "ls -A /app/.ai/_directives | wc -l"]
    assert isinstance(argv, list)


def test_executor_10g_every_compose_call_runs_with_the_destination_as_its_cwd(restart, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    fake = DockerFake()
    case = restart(fake)
    case.run()
    assert len(fake.compose()) == 2
    for _argv, kwargs in fake.compose():
        assert Path(kwargs["cwd"]) == case.dest != Path.cwd()


def test_executor_14c_the_restart_runs_with_the_docker_timeout_and_the_exec_with_the_poetry_one(restart):
    fake = DockerFake()
    restart(fake).run()
    (restart_call, exec_call) = fake.compose()
    assert restart_call[1]["timeout"] == _DOCKER_TIMEOUT
    assert exec_call[1]["timeout"] == _POETRY_TIMEOUT
    assert all(kwargs["stdin"] == subprocess.DEVNULL for _a, kwargs in fake.compose())


def test_carry_10_the_poll_is_the_shared_one_with_the_container_up_bound(restart, monkeypatch):
    seen = {}

    def fake_poll(root, timeout=None):
        seen.update(root=root, timeout=timeout)
        return True

    monkeypatch.setattr(promote_build, "poll_container_up", fake_poll)
    restart(DockerFake()).run()
    assert seen["timeout"] == _CONTAINER_UP_TIMEOUT


# ---------------------------------------------------------------------------------------------
# Carry 11: build edits named by the dry run
# ---------------------------------------------------------------------------------------------


def _edit_in_build(world, rel, text):
    put(world.source, rel, text)
    git(world.source, "add", "--", rel)
    git(world.source, "commit", "-m", f"edit {rel}")


def _check_detail(world):
    result = promote(world.source, world.dest, parent=world.parent, dry_run=True)
    return detail(result, "carve:check_carry")


_REPLACES = "; the parent's copy replaces "


def test_carry_11a_nothing_is_named_while_the_parent_wins_files_are_unchanged(tmp_path):
    world = make_world(tmp_path, build={"README.md": "# build readme\n"})
    assert _REPLACES not in _check_detail(world)


def test_carry_11b_an_edited_parent_wins_file_is_named_and_a_build_kept_file_is_not(tmp_path):
    world = make_world(tmp_path, build={"README.md": "# build readme\n"})
    _edit_in_build(world, "docs/guide.md", "guide v1 edited\n")
    _edit_in_build(world, "README.md", "# build readme edited\n")
    assert _check_detail(world).endswith(
        "; the parent's copy replaces 1 file(s) the build edited after scaffolding: docs/guide.md"
    )


def test_carry_11c_two_edited_parent_wins_files_are_named_sorted_and_joined(tmp_path):
    world = make_world(
        tmp_path,
        parent={"docs/aaa.md": "a2\n"},
        build={"docs/aaa.md": "a1\n"},
    )
    _edit_in_build(world, "docs/guide.md", "guide v1 edited\n")
    _edit_in_build(world, "docs/aaa.md", "a1 edited\n")
    assert _check_detail(world).endswith(
        "replaces 2 file(s) the build edited after scaffolding: docs/aaa.md, docs/guide.md"
    )


def test_carry_11d_a_build_kept_file_the_commit_edited_is_never_named(tmp_path):
    world = make_world(tmp_path, build={"README.md": "# build readme\n"})
    _edit_in_build(world, "README.md", "# build readme edited\n")
    assert _REPLACES not in _check_detail(world)


def test_carry_11_the_edit_log_maps_a_delta_path_to_its_carved_name(tmp_path):
    world = make_world(
        tmp_path,
        manifest_text=manifest(front=[rule(["modules/core/src/app/__init__.py"], source="parent")]),
        parent={"modules/core/src/app/__init__.py": "VALUE = 2\n"},
    )
    # a parent-source rule inside modules/ is a manifest finding, so ask the helper directly
    _edit_in_build(world, "modules/core/src/delta/__init__.py", "VALUE = 3\n")
    edited = promote_build._build_edits(world.source, ["modules/core/src/app/__init__.py", "docs/guide.md"])
    assert edited == ["modules/core/src/app/__init__.py"]


# ---------------------------------------------------------------------------------------------
# Carry 12: remove
# ---------------------------------------------------------------------------------------------


def test_carry_12a_a_build_only_file_under_a_parent_source_rule_is_removed(tmp_path):
    world = make_world(tmp_path)
    assert "docs/build_only.md" in _plan_against(world).remove
    carved_and_carried(world, with_parent=True)
    assert not (world.dest / "docs/build_only.md").exists()
    assert "build_only" not in everything_ever_committed(world.dest)


def test_carry_12a_a_carry_into_a_destination_holding_it_removes_and_counts_it(tmp_path):
    world = make_world(tmp_path)
    carved_and_carried(world, with_parent=False)
    assert not (world.dest / "docs/build_only.md").exists()
    assert "1 removed" in message(world.dest).split("\n")[2]
    assert "build_only" not in message(world.dest)


def test_carry_12b_a_build_only_file_under_a_build_source_rule_survives(tmp_path):
    world = make_world(tmp_path, build={"modules/core/src/delta/mine.py": "x = 1\n"})
    assert _plan_against(world).remove == ["docs/build_only.md"]
    carved_and_carried(world, with_parent=True)
    assert (world.dest / "modules/core/src/app/mine.py").read_text() == "x = 1\n"


# ---------------------------------------------------------------------------------------------
# Carry 13 and 14: case collisions, no renames
# ---------------------------------------------------------------------------------------------


def test_carry_13_a_case_only_difference_is_a_collision_pair(tmp_path):
    parent, other = tmp_path / "parent", tmp_path / "other"
    paths = _tree(parent, {"c/Case.md": "1"})
    plan = plan_carry(parent, _PLAN_RULES, paths, other, ["c/case.md"])
    assert plan.case_collisions == [("c/Case.md", "c/case.md")]
    assert plan_carry(parent, _PLAN_RULES, paths, other, ["c/Case.md"]).case_collisions == []


def test_carry_13_a_case_collision_fails_check_carry_before_the_wire_phase(tmp_path):
    world = make_world(tmp_path, parent={"docs/Case.md": "1\n"}, build={"docs/case.md": "1\n"})
    result = carve(world)
    assert status_of(result, "carve:check_carry") == FAIL
    assert "docs/Case.md" in detail(result, "carve:check_carry")
    assert "docs/case.md" in detail(result, "carve:check_carry")
    assert not world.dest.exists()
    assert status_of(result, "carve:copy_tree") != PASS


def test_carry_14_a_removal_and_a_similar_carried_file_are_each_counted(tmp_path):
    text = "a long enough body that git would call the removal and the addition a rename\n" * 5
    world = make_world(
        tmp_path, parent={"docs/new.md": text}, build={"docs/build_only.md": text}
    )
    carved_and_carried(world, with_parent=False)
    first = message(world.dest).split("\n")[2]
    assert first.startswith("Manifest hard-assets.toml: 3 carried, ")
    assert "1 removed" in first


# ---------------------------------------------------------------------------------------------
# Carry 15: non-ASCII paths
# ---------------------------------------------------------------------------------------------

_CAFE = "docs/café.md"
_PRIVATE = "private/café_secret.md"


def _quoted_world(tmp_path):
    return make_world(
        tmp_path,
        manifest_text=manifest(front=[rule(["private/**"], "exclude")]),
        parent={_CAFE: "café v2\n", "docs/build_only.md": None},
        build={_CAFE: "café v1\n", _PRIVATE: "secret\n", "docs/build_only.md": None},
    )


def test_carry_15a_the_dry_runs_build_edit_detail_names_the_path_as_it_is(tmp_path):
    world = _quoted_world(tmp_path)
    _edit_in_build(world, _CAFE, "café v1 edited\n")
    assert _check_detail(world).endswith(f"after scaffolding: {_CAFE}")


def test_carry_15b_the_commit_bodys_parent_wins_section_lists_it_as_it_is(tmp_path):
    world = _quoted_world(tmp_path)
    carved_and_carried(world, with_parent=False)
    assert f"Parent wins (overwrote the build's copy):\n- {_CAFE}" in message(world.dest)


def test_carry_15c_the_excluded_file_is_counted_excluded_not_removed(tmp_path):
    world = _quoted_world(tmp_path)
    carved_and_carried(world, with_parent=False)
    assert not (world.dest / _PRIVATE).exists()
    assert "1 excluded, 0 removed" in message(world.dest).split("\n")[2]


# ---------------------------------------------------------------------------------------------
# Carry 16: literal pathspecs
# ---------------------------------------------------------------------------------------------


def test_carry_16a_git_rm_removes_the_bracket_file_alone(tmp_path):
    shared = {"docs/a.md": "a\n"}
    world = make_world(
        tmp_path,
        parent=shared,
        build={**shared, "docs/[ab].md": "bracket\n", "docs/build_only.md": None},
    )
    assert carve(world, with_parent=False).success
    assert "docs/[ab].md" in tracked(world.dest)
    result = carry(world)
    assert result.success, result.errors
    assert "docs/[ab].md" not in tracked(world.dest)
    assert "docs/a.md" in tracked(world.dest)
    assert (world.dest / "docs/a.md").read_text() == "a\n"
    assert "1 removed" in message(world.dest).split("\n")[2]


def test_carry_16b_git_add_force_tracks_the_bracket_file_and_not_the_ignored_local_one(tmp_path):
    world = make_world(tmp_path, parent={"docs/[ab].md": "bracket\n"})
    assert carve(world, with_parent=False).success
    (world.dest / "docs").mkdir(exist_ok=True)
    (world.dest / "docs/a.md").write_text("local, ignored\n")
    with (world.dest / ".git" / "info" / "exclude").open("a") as handle:
        handle.write("docs/a.md\n")
    assert git(world.dest, "status", "--porcelain", "--ignored").stdout.count("docs/a.md") == 1
    assert carry(world).success
    assert "docs/[ab].md" in tracked(world.dest)
    assert "docs/a.md" not in everything_ever_committed(world.dest)


# ---------------------------------------------------------------------------------------------
# Carry 17: the promotion point
# ---------------------------------------------------------------------------------------------


def _trailers(repo, rev="HEAD"):
    return git(repo, "log", "-1", "--format=%(trailers:key=Promoted-Build,valueonly)", rev).stdout.strip()


def test_carry_17_the_carry_commit_alone_carries_the_trailer(tmp_path):
    world = make_world(tmp_path)
    carved_and_carried(world, with_parent=False)
    assert _trailers(world.dest) == "b-1"
    carrying = [
        h
        for h in git(world.dest, "log", "--first-parent", "--format=%H").stdout.split()
        if _trailers(world.dest, h)
    ]
    assert carrying == [head(world.dest)]


def test_carry_17_with_the_trailer_amended_away_a_resumed_carry_commits_once_empty(tmp_path):
    world = make_world(tmp_path)
    carved_and_carried(world, with_parent=False)
    git(world.dest, "commit", "--amend", "-m", "chore: carry, without the trailer")
    amended = head(world.dest)
    assert _trailers(world.dest) == ""
    result = carry(world)
    assert result.success, result.errors
    assert detail(result, "carry:copy_assets").endswith("0 carried, 0 parent wins")
    assert git(world.dest, "rev-parse", "HEAD~1").stdout.strip() == amended
    assert git(world.dest, "rev-parse", "HEAD^{tree}").stdout == git(world.dest, "rev-parse", "HEAD~1^{tree}").stdout
    assert _trailers(world.dest) == "b-1"
    again = head(world.dest)
    assert detail(carry(world), "carry:copy_assets").startswith("nothing to carry")
    assert head(world.dest) == again


# ---------------------------------------------------------------------------------------------
# Carry 18: an absent copy
# ---------------------------------------------------------------------------------------------


def test_carry_18a_an_absent_copy_is_identical_to_nothing_and_never_an_error(tmp_path):
    rules = parse_rules(
        [
            {"paths": ["k/**"], "promote": "carry", "reason": "r"},
            {"paths": ["p/**"], "promote": "carry", "source": "parent", "reason": "r"},
        ]
    )
    plan = plan_carry(tmp_path / "parent", rules, ["k/f", "p/f"], tmp_path / "other", ["k/f", "p/f"])
    assert plan.shared_same == 0
    assert plan.build_kept == ["k/f"]
    assert plan.parent_wins == ["p/f"]


def test_carry_18b_a_build_kept_file_deleted_from_the_working_tree_is_not_an_error(tmp_path):
    world = make_world(tmp_path)
    (world.source / "README.md").unlink()
    assert "README.md" in _plan_against(world).build_kept
    result = carve(world)
    assert result.success, result.errors
    assert status_of(result, "carve:check_carry") == PASS
    assert not (world.dest / "README.md").exists()


# ---------------------------------------------------------------------------------------------
# Executor 6 (e), 8, 14 (e)
# ---------------------------------------------------------------------------------------------


def test_executor_6e_a_resume_past_the_check_into_an_existing_destination_leaves_it_as_it_was(tmp_path):
    world = make_world(tmp_path)
    world.dest.mkdir()
    (world.dest / "mine.txt").write_text("keep me")
    result = promote(
        world.source, world.dest, parent=world.parent, resume_from="carve:copy_tree", stop_after="carve"
    )
    assert status_of(result, "carve:copy_tree") == FAIL
    assert str(world.dest) in detail(result, "carve:copy_tree")
    assert sorted(p.name for p in world.dest.iterdir()) == ["mine.txt"]
    assert (world.dest / "mine.txt").read_text() == "keep me"


def test_executor_8_with_a_parent_the_steps_are_the_prescribed_names_in_order(tmp_path):
    names = [s.name for s in build_steps(tmp_path / "s", tmp_path / "d", tmp_path / "fw")]
    assert names[:21] == [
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
    ]


def test_executor_8_with_a_parent_the_full_shape_ends_with_check_references(tmp_path):
    names = [s.name for s in build_steps(tmp_path / "s", tmp_path / "d", tmp_path / "fw")]
    assert names == [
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


def test_executor_8_check_references_is_not_read_only(tmp_path):
    steps = {s.name: s for s in build_steps(tmp_path / "s", tmp_path / "d", tmp_path / "fw")}
    assert steps["carry:check_references"].readonly is False


def test_references_7_a_dry_run_plans_check_references(tmp_path):
    world = make_world(tmp_path)
    result = promote(world.source, world.dest, parent=world.parent, dry_run=True)
    assert status_of(result, "carry:check_references") == PLANNED
    assert not world.dest.exists()


def test_references_7_a_carried_doc_citing_an_archived_report_passes_with_one_dangling(tmp_path):
    world = make_world(
        tmp_path,
        manifest_text=manifest(middle=[rule([".ai/reports/**"], "archive")]),
        parent={".ai/reports/old.md": "archived\n"},
        build={"README.md": "# readme\nsee .ai/reports/old.md for history\n"},
    )
    carved_and_carried(world)
    result = step_named(world, "carry:check_references").run()
    assert isinstance(result, str)
    assert result.startswith("1 dangling citation(s) to 1 target(s) in 1 file(s)")
    assert f"deltactl promote refs --framework-root {world.dest}" in result


def test_references_7_over_a_destination_with_no_git_the_step_returns_not_checked(tmp_path):
    bare = tmp_path / "nogit"
    bare.mkdir()
    steps = {s.name: s for s in build_steps(tmp_path / "s", bare, tmp_path / "fw")}
    detail_text = steps["carry:check_references"].run()
    assert detail_text.startswith("references not checked: ")
    assert detail_text.endswith(f"details: deltactl promote refs --framework-root {bare}")


def test_references_7_a_git_timeout_is_not_checked_and_never_a_failure(tmp_path, monkeypatch):
    def timed_out(argv, *args, **kwargs):
        raise subprocess.TimeoutExpired(argv, 1)

    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(subprocess, "run", timed_out)
    step = next(s for s in build_steps(tmp_path / "s", tmp_path, tmp_path / "fw") if s.name == "carry:check_references")
    assert step.run().startswith("references not checked: ")


def test_references_7_promote_build_does_not_import_references_at_module_level():
    import ast

    tree = ast.parse(Path(promote_build.__file__).read_text())
    top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert not any("references" in (getattr(n, "module", "") or "") for n in top)


def test_executor_8_check_carry_is_read_only_and_the_carry_steps_are_not(tmp_path):
    steps = {s.name: s for s in build_steps(tmp_path / "s", tmp_path / "d", tmp_path / "fw")}
    assert steps["carve:check_carry"].readonly is True
    assert steps["carry:copy_assets"].readonly is False
    assert steps["carry:restart_container"].readonly is False


@pytest.fixture
def recorded(monkeypatch):
    calls = []
    previous = subprocess.run

    def record(argv, *args, **kwargs):
        calls.append((list(argv), kwargs))
        return previous(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", record)
    return calls


def _assert_git_timeouts(calls):
    assert calls
    for argv, kwargs in calls:
        assert argv[0] == "git", argv
        expected = assets._GIT_TIMEOUT if argv == ["git", "ls-files", "-z"] else 120
        assert kwargs["timeout"] == expected, argv
        assert kwargs["stdin"] == subprocess.DEVNULL, argv


def test_executor_14e_over_a_real_carry_every_subprocess_is_git_with_its_timeout(tmp_path, recorded):
    world = make_world(tmp_path)
    assert carve(world).success
    recorded.clear()
    result = carry(world)
    assert result.success, result.errors
    _assert_git_timeouts(recorded)
    assert ["git", "ls-files", "-z"] in [argv for argv, _ in recorded]
    assert any(argv[:2] == ["git", "commit"] for argv, _ in recorded)


def test_executor_14e_over_a_real_carry_that_removes_and_forces_every_subprocess_is_git(tmp_path, recorded):
    world = make_world(tmp_path)
    assert carve(world, with_parent=False).success
    recorded.clear()
    assert carry(world).success
    _assert_git_timeouts(recorded)
    verbs = [argv[1] for argv, _ in recorded]
    assert "rm" in verbs and "add" in verbs and "diff" in verbs


def test_executor_14e_the_literal_pathspecs_are_what_git_rm_and_git_add_receive(tmp_path, recorded):
    world = make_world(tmp_path)
    assert carve(world, with_parent=False).success
    recorded.clear()
    assert carry(world).success
    rm = next(argv for argv, _ in recorded if argv[:2] == ["git", "rm"])
    assert rm == ["git", "rm", "-q", "--", ":(literal)docs/build_only.md"]
    forced = next(argv for argv, _ in recorded if argv[:3] == ["git", "add", "-f"])
    assert forced == ["git", "add", "-f", "--", ":(literal)docs/only.md", ":(literal)hard-assets.toml"]
    assert ["git", "add", "-u"] in [argv for argv, _ in recorded]
    diff = next(argv for argv, _ in recorded if argv[:2] == ["git", "diff"])
    assert diff == ["git", "diff", "--cached", "--name-status", "--no-renames", "-z"]


def test_executor_14e_no_git_rm_runs_when_nothing_is_removed(tmp_path, recorded):
    world = make_world(tmp_path)
    assert carve(world).success
    recorded.clear()
    assert carry(world).success
    assert not any(argv[:2] == ["git", "rm"] for argv, _ in recorded)


def test_executor_14e_the_dry_runs_check_carry_is_git_only_with_its_timeouts(tmp_path, recorded):
    world = make_world(tmp_path)
    _edit_in_build(world, "docs/guide.md", "guide v1 edited\n")
    recorded.clear()
    assert promote(world.source, world.dest, parent=world.parent, dry_run=True).success
    _assert_git_timeouts(recorded)
    log = next(argv for argv, _ in recorded if argv[:2] == ["git", "log"])
    assert log[:5] == ["git", "log", "-z", "--format=", "--name-only"]


# ---------------------------------------------------------------------------------------------
# Literal rendering 3: `promote assets --from`
# ---------------------------------------------------------------------------------------------


def test_literal_rendering_3_the_carry_preview_renders_paths_and_the_source_as_given(tmp_path, capsys):
    world = make_world(
        tmp_path,
        parent={"docs/[abc]*.md": "x\n", "docs/[bold]x[/bold].md": "y\n"},
        name="[b]-1",
    )
    assert main(["promote", "assets", "--from", "[b]-1", "--framework-root", str(world.parent)]) == 0
    out = capsys.readouterr().out
    assert f"Carry preview — into a parent carved from {world.parent.resolve()}/data/[b]-1" in out
    assert "docs/[abc]*.md" in out
    assert "docs/[bold]x[/bold].md" in out
