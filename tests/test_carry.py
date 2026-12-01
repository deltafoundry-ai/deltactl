"""The hard-asset carry (DeltaConsolePromote §4.4; §7.1 [Carry] 1–18, [Executor] 6, 8, 10, 14).

Every `git` call is real, in a temporary directory. `docker` and `poetry` never run: an autouse
fixture makes either raise, and another replaces `carry:restart_container`'s function for every
test; only the restart properties run the real step, with `subprocess.run` faked.

The fixture parent `<tmp>/fw` holds the build in its git-ignored `data/` and an untracked decoy
that is not ignored, so `git status --porcelain` lists it `??`.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from delta_console import assets
from delta_console import promote_build as pb
from delta_console import references
from delta_console.assets import CarryPlan, check_assets, load_manifest, parse_rules, plan_carry
from delta_console.cli import main
from delta_console.promote_build import build_steps, carved_file, carved_paths, promote
from delta_console.steps import FAIL, PASS, PLANNED, SKIP, run_steps
from tests.gitrepo import git, init_repo

_BOUNDARIES = ("claude", "docker", "poetry")
_REAL_RESTART = pb.restart_container
_REAL_RUN = subprocess.run


@pytest.fixture(autouse=True)
def _no_boundaries(monkeypatch):
    """A stray `claude`/`docker`/`poetry` subprocess fails at once."""
    real = subprocess.Popen.__init__

    def guarded(self, args, *rest, **kwargs):
        argv0 = args[0] if isinstance(args, (list, tuple)) else str(args).split()[0]
        if Path(str(argv0)).name in _BOUNDARIES:
            raise AssertionError(f"test reached the {argv0} boundary")
        return real(self, args, *rest, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", guarded)


@pytest.fixture(autouse=True)
def _fake_restart(monkeypatch):
    """`carry:restart_container`'s function is replaced, whatever step window a test selects."""
    monkeypatch.setattr(pb, "restart_container", lambda dest: "container restart faked")


# --------------------------------------------------------------------------------------------
# Fixtures, by value
# --------------------------------------------------------------------------------------------

_BASE_RULES = """
[[rule]]
paths = ["hard-assets.toml", "blueprints/**"]
promote = "carry"
source = "parent"
reason = "the parent's own assets"

[[rule]]
paths = ["docs/**"]
promote = "carry"
reason = "docs the build may keep"

[[rule]]
paths = ["archive/**"]
promote = "archive"
reason = "history"

[[rule]]
paths = ["scratch/**"]
promote = "drop"
reason = "scratch work"

[[rule]]
paths = ["**"]
promote = "carry"
reason = "the rest is the build's"
"""


def _rule(paths: list[str], promote: str, source: str = "build") -> str:
    return (
        f"\n[[rule]]\npaths = {json.dumps(paths)}\npromote = \"{promote}\"\n"
        f"source = \"{source}\"\nreason = \"a test rule\"\n"
    )


def _manifest(*first: str) -> str:
    return "".join(first) + _BASE_RULES


_PARENT_FILES = {
    ".gitignore": ".env\ndata/\n",
    "blueprints/persona.md": "parent persona\n",
    "docs/guide.md": "parent guide\n",
    "docs/parent_only.md": "parent doc\n",
    "archive/old.md": "old\n",
    "scratch/s.md": "scratch\n",
    "modules/core/src/app/__init__.py": "",
}

_BUILD_FILES = {
    "docker-compose.yml": (
        "name: b-1\nservices:\n  delta:\n    build: .\n    volumes:\n"
        "      - /var/run/docker.sock:/var/run/docker.sock\n"
    ),
    "pyproject.toml": (
        '[tool.poetry]\nname = "b-1"\npackages = [{include = "delta", from = "modules/core/src"}]\n'
    ),
    "modules/core/src/delta/__init__.py": "",
    "modules/core/src/delta/core/__init__.py": "VALUE = 1\n",
    "modules/orchestrator/src/delta/__init__.py": "",
    "modules/orchestrator/src/delta/orchestrator/__init__.py": (
        "from delta.core import VALUE\n\nDOUBLE = VALUE * 2\n"
    ),
    ".gitignore": ".env\ndata/\n",
    "README.md": "# build\n",
    "blueprints/persona.md": "build persona\n",
    "docs/guide.md": "build guide\n",
    ".ai/RETROSPECTIVE.md": "# log\n",
}

_BASE_SUMMARY = (
    "carry 2, archive 1, drop 1, exclude 0, remove 0; shared: 1 parent wins, 1 build kept, "
    "2 identical; 0 case collision(s)"
)


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _link(root: Path, links: dict[str, str]) -> None:
    for rel, target in links.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, root / rel)


def _commit(root: Path, message: str = "edit") -> None:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)


def _parent(
    tmp_path: Path,
    *,
    manifest: str | None = None,
    files: dict[str, str] | None = None,
    drop: tuple[str, ...] = (),
    links: dict[str, str] | None = None,
    forced: dict[str, str] | None = None,
) -> Path:
    """The fixture parent `<tmp>/fw`: committed, its `data/` ignored, an untracked decoy beside."""
    fw = tmp_path / "fw"
    tree = {**_PARENT_FILES, "hard-assets.toml": manifest or _manifest(), **(files or {})}
    for rel in drop:
        tree.pop(rel)
    init_repo(fw, commit=False)
    _write(fw, tree)
    _link(fw, links or {})
    git(fw, "add", "-A")
    if forced:
        _write(fw, forced)
        git(fw, "add", "-f", "--", *forced)
    git(fw, "commit", "-q", "-m", "parent")
    (fw / "decoy.txt").write_text("an untracked decoy, not ignored\n")
    return fw


def _build(
    fw: Path,
    name: str = "b-1",
    *,
    files: dict[str, str] | None = None,
    drop: tuple[str, ...] = (),
    links: dict[str, str] | None = None,
) -> Path:
    """A `delta.*` build at `<fw>/data/<name>`, committed once (its scaffolding)."""
    root = fw / "data" / name
    tree = {**_BUILD_FILES, **(files or {})}
    for rel in drop:
        tree.pop(rel)
    init_repo(root, commit=False)
    _write(root, tree)
    _link(root, links or {})
    _commit(root, "scaffold")
    return root


def _dest(tmp_path: Path) -> Path:
    (tmp_path / "out").mkdir(exist_ok=True)
    return tmp_path / "out" / "de-99"


def _step(result, name):
    return next(step for step in result.steps if step.name == name)


def _carve(source: Path, dest: Path, parent: Path | None = None, **kwargs):
    result = promote(source, dest, parent=parent, stop_after="carve", **kwargs)
    return result


def _carry(source: Path, dest: Path, parent: Path):
    result = promote(
        source, dest, parent=parent, resume_from="carry", stop_after="carry:copy_assets"
    )
    return _step(result, "carry:copy_assets")


def _carved_and_carried(source: Path, dest: Path, parent: Path, *, carve_parent: bool = True):
    carve = _carve(source, dest, parent if carve_parent else None)
    assert carve.success, carve.errors
    carry = _carry(source, dest, parent)
    assert carry.status == PASS, carry.detail
    return carry


def _sha(root: Path) -> str:
    return git(root, "rev-parse", "--short", "HEAD").stdout.strip()


def _head(root: Path) -> str:
    return git(root, "rev-parse", "HEAD").stdout.strip()


def _message(root: Path, rev: str = "HEAD") -> str:
    return git(root, "log", "-1", "--format=%B", rev).stdout.rstrip("\n")


def _first_body_line(root: Path) -> str:
    return _message(root).split("\n")[2]


def _all_committed_paths(root: Path) -> set[str]:
    out = git(root, "-c", "core.quotePath=false", "log", "--all", "--format=", "--name-only")
    return {line for line in out.stdout.splitlines() if line}


def _all_messages(root: Path) -> str:
    return git(root, "log", "--all", "--format=%B").stdout


def _tracked(root: Path, rel: str) -> bool:
    return bool(git(root, "ls-files", "--", f":(literal){rel}").stdout.strip())


def _clean(root: Path) -> bool:
    return git(root, "status", "--porcelain").stdout == ""


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 1: the plan
# --------------------------------------------------------------------------------------------


def _rules(*raw: dict) -> list:
    return parse_rules([{"reason": "r", **rule} for rule in raw])


def _trees(tmp_path: Path, parent: dict[str, str], other: dict[str, str]) -> tuple[Path, Path]:
    p, o = tmp_path / "p", tmp_path / "o"
    p.mkdir()
    o.mkdir()
    _write(p, parent)
    _write(o, other)
    return p, o


def test_plan_1_each_parent_only_path_lands_by_its_rule(tmp_path):
    rules = _rules(
        {"paths": ["c/**"], "promote": "carry"},
        {"paths": ["a/**"], "promote": "archive"},
        {"paths": ["d/**"], "promote": "drop"},
    )
    p, o = _trees(tmp_path, {"c/1": "1", "a/1": "1", "d/1": "1", "c/0": "0"}, {})
    plan = plan_carry(p, rules, ["d/1", "c/1", "a/1", "c/0"], o, [])
    assert (plan.carry, plan.archive, plan.drop) == (["c/0", "c/1"], ["a/1"], ["d/1"])
    assert (plan.parent_wins, plan.build_kept, plan.shared_same) == ([], [], 0)


def test_plan_1_a_shared_path_lands_by_content_and_source(tmp_path):
    rules = _rules(
        {"paths": ["p/**"], "promote": "carry", "source": "parent"},
        {"paths": ["**"], "promote": "archive"},
    )
    p, o = _trees(
        tmp_path,
        {"p/same": "x", "p/diff": "parent", "k/same": "y", "k/diff": "parent"},
        {"p/same": "x", "p/diff": "build", "k/same": "y", "k/diff": "build"},
    )
    paths = ["p/same", "p/diff", "k/same", "k/diff"]
    plan = plan_carry(p, rules, paths, o, paths)
    assert plan.shared_same == 2
    assert plan.parent_wins == ["p/diff"]
    assert plan.build_kept == ["k/diff"]
    assert (plan.carry, plan.archive, plan.drop) == ([], [], [])  # shared, never archived


def test_plan_1_an_unclassified_parent_path_raises(tmp_path):
    rules = _rules({"paths": ["docs/**"], "promote": "carry"})
    p, o = _trees(tmp_path, {"docs/a": "a", "stray.txt": "s"}, {})
    with pytest.raises(ValueError, match="stray.txt"):
        plan_carry(p, rules, ["docs/a", "stray.txt"], o, [])


def test_plan_1_a_parent_link_and_a_build_file_with_its_bytes_are_not_identical(tmp_path):
    rules = _rules({"paths": ["**"], "promote": "carry", "source": "parent"})
    p, o = _trees(tmp_path, {"target.md": "bytes\n"}, {"target.md": "bytes\n", "f.md": "bytes\n"})
    _link(p, {"f.md": "target.md"})
    plan = plan_carry(p, rules, ["f.md", "target.md"], o, ["f.md", "target.md"])
    assert plan.parent_wins == ["f.md"]
    assert plan.shared_same == 1


def test_plan_1_two_links_to_different_targets_holding_the_same_bytes_are_not_identical(tmp_path):
    rules = _rules({"paths": ["**"], "promote": "carry"})
    p, o = _trees(tmp_path, {"t1": "same\n"}, {"t2": "same\n"})
    _link(p, {"l": "t1"})
    _link(o, {"l": "t2"})
    plan = plan_carry(p, rules, ["l"], o, ["l"])
    assert (plan.shared_same, plan.build_kept) == (0, ["l"])


def test_plan_1_two_links_with_the_same_target_text_are_identical(tmp_path):
    rules = _rules({"paths": ["**"], "promote": "carry"})
    p, o = _trees(tmp_path, {"t": "parent bytes\n"}, {"t": "other bytes\n"})
    _link(p, {"l": "t"})
    _link(o, {"l": "t"})
    plan = plan_carry(p, rules, ["l"], o, ["l"])
    assert (plan.shared_same, plan.build_kept, plan.parent_wins) == (1, [], [])


def test_plan_1_the_carry_places_a_parent_win_link_over_the_build_file(tmp_path):
    fw = _parent(tmp_path, links={"blueprints/linked.md": "persona.md"})
    source = _build(fw, files={"blueprints/linked.md": "parent persona\n"})
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw, carve_parent=False)
    assert os.path.islink(dest / "blueprints/linked.md")
    assert os.readlink(dest / "blueprints/linked.md") == "persona.md"
    assert _clean(dest)


def test_plan_summary_renders_every_group():
    plan = CarryPlan(
        carry=["a"],
        archive=["b", "c"],
        exclude=["d"],
        parent_wins=["e"],
        shared_same=4,
        remove=["f", "g", "h"],
        case_collisions=[("X", "x")],
    )
    assert plan.summary() == (
        "carry 1, archive 2, drop 0, exclude 1, remove 3; shared: 1 parent wins, 0 build kept, "
        "4 identical; 1 case collision(s)"
    )


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 2: carved paths
# --------------------------------------------------------------------------------------------


def test_carved_2_a_run_state_is_excluded_and_src_delta_maps_to_src_app(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    carved = carved_paths(source)
    assert ".ai/RETROSPECTIVE.md" not in carved
    assert "modules/core/src/app/core/__init__.py" in carved
    assert not any("/src/delta/" in rel for rel in carved)
    assert carved == sorted(carved)
    locate = carved_file(source)
    assert locate("modules/core/src/app/core/__init__.py") == (
        source / "modules/core/src/delta/core/__init__.py"
    )
    assert locate("docs/guide.md") == source / "docs/guide.md"

    native_files = {
        rel.replace("/src/delta/", "/src/app/"): text
        for rel, text in _BUILD_FILES.items()
        if "/src/delta/" in rel
    }
    native = _build(fw, "n-1", files=native_files, drop=tuple(
        rel for rel in _BUILD_FILES if "/src/delta/" in rel
    ))
    assert pb.is_app_native(native)
    native_carved = carved_paths(native)
    assert "modules/core/src/app/core/__init__.py" in native_carved
    assert ".ai/RETROSPECTIVE.md" not in native_carved
    assert carved_file(native)("modules/core/src/app/core/__init__.py") == (
        native / "modules/core/src/app/core/__init__.py"
    )


def test_carved_2_b_an_identical_module_file_previews_as_identical(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    plan = plan_carry(
        fw,
        load_manifest(fw),
        assets.tracked_paths(fw),
        source,
        carved_paths(source),
        other_file=carved_file(source),
    )
    assert "modules/core/src/app/__init__.py" not in plan.build_kept + plan.carry
    assert plan.build_kept == ["docs/guide.md"]
    assert plan.shared_same == 2


def test_carved_2_c_check_carry_names_the_build_by_its_directory_name(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    result = promote(source, _dest(tmp_path), parent=fw, dry_run=True)
    check = _step(result, "carve:check_carry")
    assert check.status == PASS
    assert check.detail == f"5 rule(s); preview against b-1: {_BASE_SUMMARY}"
    assert str(source) not in check.detail


def test_carved_2_d_promote_assets_from_previews_it_as_identical(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "1000")
    fw = _parent(tmp_path)
    _build(fw)
    assert main(["promote", "assets", "--from", "b-1", "--framework-root", str(fw)]) == 0
    out = capsys.readouterr().out
    assert _BASE_SUMMARY in out
    kept = out[out.index("build kept (1):"):].splitlines()
    assert kept[1].strip() == "docs/guide.md"
    assert "modules/core/src/app/__init__.py" not in out.split("Carry preview")[1]


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 3: the applied carry
# --------------------------------------------------------------------------------------------


def test_applied_3_a_carried_files_equal_the_parents_bytes(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw)
    for rel in ("hard-assets.toml", "docs/parent_only.md"):
        assert (dest / rel).read_bytes() == (fw / rel).read_bytes()
        assert _tracked(dest, rel)


def test_applied_3_b_archived_dropped_and_untracked_files_are_absent(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw)
    for rel in ("archive/old.md", "scratch/s.md", "decoy.txt"):
        assert not os.path.lexists(dest / rel)


def test_applied_3_c_parent_wins_take_the_parents_copy_and_build_kept_the_builds(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw, carve_parent=False)
    assert (dest / "blueprints/persona.md").read_text() == "parent persona\n"
    assert (dest / "docs/guide.md").read_text() == "build guide\n"


def test_applied_3_d_the_whole_message_and_the_detail(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    carry = _carved_and_carried(source, dest, fw, carve_parent=False)
    sha = _sha(fw)
    assert _message(dest) == "\n".join(
        [
            f"chore: carry the hard assets forward from fw@{sha}",
            "",
            "Manifest hard-assets.toml: 2 carried, 1 archived, 1 dropped, 0 excluded, 0 removed; "
            "1 parent wins, 1 build kept.",
            "",
            "Parent wins (overwrote the build's copy):",
            "- blueprints/persona.md",
            "",
            "Build kept (differs from the parent; the build's copy stays):",
            "- docs/guide.md",
            "",
            "Promoted-Build: b-1",
        ]
    )
    assert carry.detail == f"committed from fw@{sha}: 2 carried, 1 parent wins"
    assert "archive/old.md" not in _message(dest) and "scratch/s.md" not in _message(dest)


def test_applied_3_e_a_carve_given_the_parent_leaves_no_build_copy_of_a_parent_win(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    carry = _carved_and_carried(source, dest, fw)
    assert carry.detail.endswith(": 2 carried, 0 parent wins")
    build_blob = git(source, "rev-parse", "HEAD:blueprints/persona.md").stdout.strip()
    assert git(dest, "cat-file", "-e", build_blob, check=False).returncode != 0
    assert (dest / "blueprints/persona.md").read_text() == "parent persona\n"


def test_applied_3_f_the_tree_is_clean_afterwards(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw, carve_parent=False)
    assert _clean(dest)


def test_applied_3_g_a_tracked_parent_symlink_is_carried_as_a_link(tmp_path):
    fw = _parent(tmp_path, links={"blueprints/alias.md": "persona.md"})
    source = _build(fw)
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw)
    assert os.path.islink(dest / "blueprints/alias.md")
    assert os.readlink(dest / "blueprints/alias.md") == "persona.md"
    assert _tracked(dest, "blueprints/alias.md")


def test_applied_3_h_a_build_link_at_a_parent_win_is_replaced_not_written_through(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside, untouched\n")
    fw = _parent(tmp_path)
    source = _build(fw, drop=("blueprints/persona.md",), links={"blueprints/persona.md": str(outside)})
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw, carve_parent=False)
    persona = dest / "blueprints/persona.md"
    assert not os.path.islink(persona)
    assert persona.read_text() == "parent persona\n"
    assert outside.read_text() == "outside, untouched\n"


def test_applied_3_i_a_parent_win_turned_into_a_link_is_committed_back(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw)
    os.unlink(dest / "blueprints/persona.md")
    os.symlink("../docs/guide.md", dest / "blueprints/persona.md")
    _commit(dest, "a link")
    carry = _carry(source, dest, fw)
    assert carry.status == PASS, carry.detail
    assert carry.detail.endswith("0 carried, 1 parent wins")
    assert "Parent wins (overwrote the build's copy):\n- blueprints/persona.md\n" in _message(dest)
    assert not os.path.islink(dest / "blueprints/persona.md")
    assert _clean(dest)


def test_applied_3_j_archived_and_dropped_counts_are_the_previews(tmp_path):
    shared = {"archive/shared.md": "kept history\n", "scratch/shared.md": "kept scratch\n"}
    fw = _parent(tmp_path, files=shared)
    source = _build(fw, files=shared)
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw)
    assert ", 1 archived, 1 dropped, " in _first_body_line(dest)
    assert (dest / "archive/shared.md").read_text() == "kept history\n"


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 4: re-runnable
# --------------------------------------------------------------------------------------------


def test_rerun_4_a_second_carry_is_nothing_to_carry(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw)
    head = _head(dest)
    again = _carry(source, dest, fw)
    assert again.status == PASS
    assert again.detail.startswith("nothing to carry — ")
    assert _head(dest) == head


def test_rerun_4_a_carry_failing_at_staging_still_commits_the_overwrites_when_resumed(
    tmp_path, monkeypatch
):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    assert _carve(source, dest).success
    real_git = pb._git

    def failing(args, cwd):
        if args == ["add", "-u"]:
            raise RuntimeError("`git add -u` exited 1: index.lock")
        return real_git(args, cwd)

    monkeypatch.setattr(pb, "_git", failing)
    failed = _carry(source, dest, fw)
    assert failed.status == FAIL
    assert (dest / "blueprints/persona.md").read_text() == "parent persona\n"  # copied already

    monkeypatch.setattr(pb, "_git", real_git)
    resumed = _carry(source, dest, fw)
    assert resumed.status == PASS, resumed.detail
    assert resumed.detail.endswith(": 2 carried, 1 parent wins")
    assert "Parent wins (overwrote the build's copy):\n- blueprints/persona.md\n" in _message(dest)
    assert _clean(dest)


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 5: force
# --------------------------------------------------------------------------------------------


def test_force_5_a_carried_file_the_carried_gitignore_names_is_still_tracked(tmp_path):
    fw = _parent(
        tmp_path,
        manifest=_manifest(_rule([".gitignore"], "carry", "parent")),
        files={".gitignore": ".env\ndata/\n*.local\n"},
        forced={"docs/notes.local": "local notes\n"},
    )
    source = _build(fw)
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw)
    assert "*.local" in (dest / ".gitignore").read_text()
    assert _tracked(dest, "docs/notes.local")
    assert _clean(dest)


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 6: the gate
# --------------------------------------------------------------------------------------------


def test_gate_6_a_an_unclassified_parent_file_fails_check_carry(tmp_path):
    manifest = _BASE_RULES.replace('paths = ["**"]', 'paths = [".gitignore", "modules/**"]')
    fw = _parent(tmp_path, manifest=manifest, files={"stray.txt": "stray\n"})
    source = _build(fw)
    dest = _dest(tmp_path)
    result = _carve(source, dest, fw)
    check = _step(result, "carve:check_carry")
    assert check.status == FAIL
    assert "unclassified stray.txt" in check.detail
    assert _step(result, "carve:copy_tree").status == SKIP
    assert not os.path.lexists(dest)


def test_gate_6_b_a_dirty_parent_fails_while_the_decoy_alone_does_not(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    clean = promote(source, dest, parent=fw, dry_run=True)
    assert _step(clean, "carve:check_carry").status == PASS

    (fw / "docs/guide.md").write_text("an uncommitted edit\n")
    dirty = promote(source, dest, parent=fw, dry_run=True)
    check = _step(dirty, "carve:check_carry")
    assert check.status == FAIL
    assert "uncommitted" in check.detail and "docs/guide.md" in check.detail


def test_gate_6_c_a_dry_run_runs_the_check_and_plans_every_carry_step(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    result = promote(source, dest, parent=fw, dry_run=True)
    assert result.success
    assert _step(result, "carve:check_carry").detail.endswith(f": {_BASE_SUMMARY}")
    carry = [step for step in result.steps if step.name.startswith("carry:")]
    assert [s.name for s in carry][:2] == ["carry:copy_assets", "carry:restart_container"]
    assert all(step.status == PLANNED for step in carry)
    assert not os.path.lexists(dest)


def test_gate_6_d_a_resume_from_carry_regates(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    assert _carve(source, dest, fw).success
    head = _head(dest)
    (fw / "blueprints/persona.md").write_text("edited after the carve\n")
    carry = _carry(source, dest, fw)
    assert carry.status == FAIL
    assert "uncommitted" in carry.detail
    assert _head(dest) == head
    assert (dest / "blueprints/persona.md").read_text() == "parent persona\n"


def test_gate_6_e_the_decoy_is_listed_untracked_in_the_parent(tmp_path):
    fw = _parent(tmp_path)
    _build(fw)
    assert "?? decoy.txt" in git(fw, "status", "--porcelain").stdout.splitlines()


_STALE = (
    _manifest(_rule(["nothing/**"], "carry")),
    {},
    (),
    "stale rule 1",
)
_REPRODUCED = (
    _manifest(_rule(["modules/**"], "carry", "parent")),
    {"modules/core/parent_only.py": "PARENT = 1\n"},
    ("modules/core/src/app/__init__.py",),
    "reproduced modules/core/parent_only.py",
)


@pytest.mark.parametrize("case", [_STALE, _REPRODUCED], ids=["stale", "reproduced"])
@pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "stop-after-carve"])
def test_gate_6_f_a_finding_plan_carry_accepts_fails_check_carry(tmp_path, case, dry_run):
    manifest, files, drop, finding = case
    fw = _parent(tmp_path, manifest=manifest, files=files, drop=drop)
    source = _build(fw)
    dest = _dest(tmp_path)
    plan_carry(  # the plan itself accepts this manifest: only the gate can refuse it
        fw, load_manifest(fw), assets.tracked_paths(fw), source, carved_paths(source),
        other_file=carved_file(source),
    )
    if dry_run:
        result = promote(source, dest, parent=fw, dry_run=True)
    else:
        result = _carve(source, dest, fw)
    check = _step(result, "carve:check_carry")
    assert check.status == FAIL
    assert check.detail.endswith(f"has 1 hard-asset finding(s): {finding}")
    assert not os.path.lexists(dest)


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 7: the commands
# --------------------------------------------------------------------------------------------


def test_commands_7_promote_build_passes_the_framework_root_as_parent(tmp_path, monkeypatch):
    seen = {}

    def fake(source, dest, parent=None):
        seen.update(parent=parent)
        return []

    monkeypatch.setattr(pb, "build_steps", fake)
    fw = tmp_path / "fw"
    (fw / "data" / "b-1").mkdir(parents=True)
    argv = ["promote", "build", "--from", "b-1", "--to", str(tmp_path / "o"),
            "--framework-root", str(fw)]
    assert main(argv) == 0
    assert seen["parent"] == fw.resolve()


def test_commands_7_promote_assets_from_prints_the_preview_with_group_counts(
    tmp_path, capsys, monkeypatch
):
    monkeypatch.setenv("COLUMNS", "1000")
    fw = _parent(tmp_path)
    source = _build(fw)
    assert main(["promote", "assets", "--from", "b-1", "--framework-root", str(fw)]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    heading = lines.index(f"Carry preview — into a parent carved from {source.resolve()}")
    assert lines[heading + 1] == _BASE_SUMMARY
    preview = lines[heading + 2:]
    for group, paths in (
        ("carry (2):", ["docs/parent_only.md", "hard-assets.toml"]),
        ("archive (1):", ["archive/old.md"]),
        ("drop (1):", ["scratch/s.md"]),
        ("parent wins (1):", ["blueprints/persona.md"]),
        ("build kept (1):", ["docs/guide.md"]),
    ):
        at = preview.index(group)
        assert [line.strip() for line in preview[at + 1: at + 1 + len(paths)]] == paths
    assert "exclude (" not in out and "remove (" not in out
    assert lines[-2].endswith("finding(s).") and lines[-1] == "assets PASSED"
    assert out.index("Paths") < out.index("Carry preview")


def test_commands_7_a_parent_with_a_finding_prints_no_preview_and_exits_2(
    tmp_path, capsys, monkeypatch
):
    from delta_console.commands import promote as promote_cmd

    monkeypatch.setenv("COLUMNS", "1000")
    planned = []
    monkeypatch.setattr(promote_cmd, "plan_carry", lambda *a, **k: planned.append(a))
    fw = _parent(tmp_path, manifest=_manifest(_rule(["nothing/**"], "carry")))
    _build(fw)
    assert main(["promote", "assets", "--from", "b-1", "--framework-root", str(fw)]) == 2
    out = capsys.readouterr().out
    assert "Paths" in out and "Finding" in out
    assert "1 finding(s)." in out
    assert out.rstrip().endswith("assets FAILED")
    assert "Carry preview" not in out
    assert planned == []


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 8: a parent-only file in the reproduced half
# --------------------------------------------------------------------------------------------

_TEST_FILE = "modules/core/tests/test_parent.py"
_REPRODUCED_RULES = _manifest(_rule([_TEST_FILE], "carry"), _rule(["modules/**"], "carry"))


def test_reproduced_8_a_parent_only_test_file_is_carried_and_the_code_stays_the_builds(tmp_path):
    fw = _parent(
        tmp_path, manifest=_REPRODUCED_RULES, files={_TEST_FILE: "def test_parent():\n    pass\n"}
    )
    source = _build(fw)
    assert not check_assets(fw).has_findings
    plan = plan_carry(
        fw, load_manifest(fw), assets.tracked_paths(fw), source, carved_paths(source),
        other_file=carved_file(source),
    )
    assert _TEST_FILE in plan.carry
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw)
    assert (dest / _TEST_FILE).read_bytes() == (fw / _TEST_FILE).read_bytes()
    orch = dest / "modules/orchestrator/src/app/orchestrator/__init__.py"
    assert orch.read_text() == "from app.core import VALUE\n\nDOUBLE = VALUE * 2\n"


def test_reproduced_8_once_the_build_holds_the_path_the_build_keeps_it(tmp_path):
    fw = _parent(
        tmp_path, manifest=_REPRODUCED_RULES, files={_TEST_FILE: "def test_parent():\n    pass\n"}
    )
    source = _build(fw, files={_TEST_FILE: "def test_build():\n    pass\n"})
    plan = plan_carry(
        fw, load_manifest(fw), assets.tracked_paths(fw), source, carved_paths(source),
        other_file=carved_file(source),
    )
    assert _TEST_FILE not in plan.carry and _TEST_FILE not in plan.parent_wins
    assert _TEST_FILE in plan.build_kept
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw)
    assert (dest / _TEST_FILE).read_text() == "def test_build():\n    pass\n"


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 9: exclude
# --------------------------------------------------------------------------------------------

_EXCLUDE_MANIFEST = _manifest(_rule(["docs/private/**"], "exclude"))
_EXCLUDE_PARENT = {
    "docs/private/shared.md": "parent private\n",
    "blueprints/second.md": "parent second\n",
}
_EXCLUDE_BUILD = {
    "docs/private/shared.md": "build private\n",
    "docs/private/build_only.md": "build only private\n",
    "docs/build_extra.md": "a decoy under the broader carry rule\n",
    "blueprints/second.md": "build second\n",
}


def _excluded(tmp_path: Path):
    fw = _parent(tmp_path, manifest=_EXCLUDE_MANIFEST, files=_EXCLUDE_PARENT)
    source = _build(fw, files=_EXCLUDE_BUILD)
    return fw, source, _dest(tmp_path)


def test_exclude_9_a_a_build_only_and_a_shared_path_are_excluded_and_absent(tmp_path):
    fw, source, dest = _excluded(tmp_path)
    plan = plan_carry(
        fw, load_manifest(fw), assets.tracked_paths(fw), source, carved_paths(source),
        other_file=carved_file(source),
    )
    assert plan.exclude == ["docs/private/build_only.md", "docs/private/shared.md"]
    _carved_and_carried(source, dest, fw)
    assert not os.path.lexists(dest / "docs/private/shared.md")
    assert not os.path.lexists(dest / "docs/private/build_only.md")


def test_exclude_9_b_a_build_only_decoy_under_the_broader_carry_rule_survives(tmp_path):
    fw, source, dest = _excluded(tmp_path)
    _carved_and_carried(source, dest, fw)
    assert (dest / "docs/build_extra.md").read_text() == "a decoy under the broader carry rule\n"
    assert _tracked(dest, "docs/build_extra.md")


def test_exclude_9_c_the_carves_detail_counts_left_out_and_taken(tmp_path):
    fw, source, dest = _excluded(tmp_path)
    result = _carve(source, dest, fw)
    assert result.success, result.errors
    assert _step(result, "carve:copy_tree").detail.endswith(
        "; 2 left out by fw's manifest; 2 taken from fw"
    )


def test_exclude_9_d_no_commit_holds_or_names_an_excluded_path(tmp_path):
    fw, source, dest = _excluded(tmp_path)
    _carved_and_carried(source, dest, fw)
    committed = _all_committed_paths(dest)
    messages = _all_messages(dest)
    for rel in ("docs/private/shared.md", "docs/private/build_only.md"):
        assert rel not in committed
        assert rel not in messages


def test_exclude_9_e_the_first_body_line_counts_the_parents_own_copy(tmp_path):
    fw, source, dest = _excluded(tmp_path)
    _carved_and_carried(source, dest, fw)
    assert ", 1 excluded, 0 removed;" in _first_body_line(dest)


def test_exclude_9_f_a_second_carry_is_nothing_to_carry(tmp_path):
    fw, source, dest = _excluded(tmp_path)
    _carved_and_carried(source, dest, fw)
    head = _head(dest)
    again = _carry(source, dest, fw)
    assert again.detail.startswith("nothing to carry — ")
    assert _head(dest) == head


def test_exclude_9_g_a_resumed_carry_removes_a_shared_path_the_manifest_now_excludes(tmp_path):
    fw = _parent(tmp_path, files=_EXCLUDE_PARENT)
    build = {k: v for k, v in _EXCLUDE_BUILD.items() if k != "docs/private/build_only.md"}
    source = _build(fw, files=build)
    dest = _dest(tmp_path)
    assert _carve(source, dest, fw).success
    assert _tracked(dest, "docs/private/shared.md")
    (fw / "hard-assets.toml").write_text(_EXCLUDE_MANIFEST)
    _commit(fw, "exclude docs/private")
    carry = _carry(source, dest, fw)
    assert carry.status == PASS, carry.detail
    assert not os.path.lexists(dest / "docs/private/shared.md")
    assert not _tracked(dest, "docs/private/shared.md")
    assert ", 1 excluded, 0 removed;" in _first_body_line(dest)


def test_exclude_9_h_an_exclude_reaching_a_build_only_modules_path_raises(tmp_path):
    fw = _parent(tmp_path, manifest=_manifest(_rule(["modules/core/secret/**"], "exclude")))
    source = _build(fw, files={"modules/core/secret/key.py": "KEY = 1\n"})
    assert not check_assets(fw).has_findings  # the check cannot see a build-only path
    with pytest.raises(ValueError, match=r"rule 1.*modules/core/secret/key\.py"):
        plan_carry(
            fw, load_manifest(fw), assets.tracked_paths(fw), source, carved_paths(source),
            other_file=carved_file(source),
        )


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 10 and [Executor] 10 (d), (f), 14 (c): the restart, with docker faked
# --------------------------------------------------------------------------------------------


class _Docker:
    """`subprocess.run` for `docker compose` and `docker ps`: records each call."""

    def __init__(self, count: str = "2\n", up: bool = True):
        self.count, self.up = count, up
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        if cmd[:2] == ["docker", "ps"]:
            out = "Up 3 seconds\n" if self.up else "Exited (1) 2 seconds ago\n"
        elif cmd[:3] == ["docker", "compose", "exec"]:
            out = self.count
        else:
            out = ""
        return subprocess.CompletedProcess(cmd, 0, out, "")

    def compose(self):
        return [(c, k) for c, k in self.calls if c[:2] == ["docker", "compose"]]


class _Clock:
    def __init__(self):
        self.now = 500.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def docker(monkeypatch):
    monkeypatch.setattr(pb, "restart_container", _REAL_RESTART)
    clock = _Clock()
    monkeypatch.setattr(pb, "_clock", clock)
    monkeypatch.setattr(pb, "_sleep", clock.sleep)
    fake = _Docker()
    monkeypatch.setattr(pb.subprocess, "run", fake)
    return fake


def _restart(dest: Path):
    steps = build_steps(dest.parent / "src", dest, dest.parent / "fw")
    result = run_steps(
        steps, resume_from="carry:restart_container", stop_after="carry:restart_container"
    )
    return _step(result, "carry:restart_container")


def _with_directives(tmp_path: Path, entries=("d.md", ".hidden")) -> Path:
    dest = tmp_path / "de-99"
    directives = dest / ".ai/_directives"
    directives.mkdir(parents=True)
    for entry in entries:
        (directives / entry).write_text("x\n")
    return dest


def test_restart_10_a_a_matching_count_passes_a_hidden_entry_counting(tmp_path, docker):
    dest = _with_directives(tmp_path)
    step = _restart(dest)
    assert (step.status, step.detail) == (
        PASS,
        "container restarted; it sees all 2 entries of .ai/_directives",
    )
    assert docker.compose()[0][0] == ["docker", "compose", "restart", "delta"]
    assert docker.compose()[0][1]["cwd"] == dest


def test_restart_10_b_a_lower_count_raises_naming_both(tmp_path, docker):
    docker.count = "1\n"
    step = _restart(_with_directives(tmp_path))
    assert step.status == FAIL
    assert "sees 1 " in step.detail and "holds 2" in step.detail


def test_restart_10_c_a_higher_count_raises_naming_both(tmp_path, docker):
    docker.count = "3\n"
    step = _restart(_with_directives(tmp_path))
    assert step.status == FAIL
    assert "sees 3 " in step.detail and "holds 2" in step.detail


def test_restart_10_d_a_container_never_up_raises(tmp_path, docker):
    docker.up = False
    step = _restart(_with_directives(tmp_path))
    assert step.status == FAIL
    assert "did not come Up" in step.detail
    assert not any(c[:3] == ["docker", "compose", "exec"] for c, _ in docker.calls)


def test_restart_10_e_no_directives_passes_and_runs_no_exec(tmp_path, docker):
    dest = tmp_path / "de-99"
    dest.mkdir()
    step = _restart(dest)
    assert (step.status, step.detail) == (PASS, "container restarted")
    assert [c for c, _ in docker.compose()] == [["docker", "compose", "restart", "delta"]]


@pytest.mark.parametrize("output", ["two\n", ""], ids=["not-an-integer", "empty"])
def test_restart_10_f_an_unreadable_count_raises_naming_its_repr(tmp_path, docker, output):
    docker.count = output
    step = _restart(_with_directives(tmp_path))
    assert step.status == FAIL
    assert repr(output.strip()) in step.detail
    assert "invalid literal" not in step.detail


def test_executor_10_d_the_restart_and_the_exec_receive_the_destination_resolved(
    tmp_path, docker, monkeypatch
):
    decoy = tmp_path / "decoy-root"
    decoy.mkdir()
    monkeypatch.setenv("HOST_PROJECT_ROOT", str(decoy))
    real = tmp_path / "real"
    _with_directives(real)
    os.symlink(real, tmp_path / "via")
    dest = tmp_path / "via" / "de-99"
    assert _restart(dest).status == PASS
    compose = docker.compose()
    assert [c[2] for c, _ in compose] == ["restart", "exec"]
    for _, kwargs in compose:
        assert kwargs["env"] is not None
        assert kwargs["env"]["HOST_PROJECT_ROOT"] == str(real / "de-99")
        assert kwargs["env"]["HOST_PROJECT_ROOT"] != str(decoy)


def test_executor_10_f_the_exec_argv(tmp_path, docker):
    assert _restart(_with_directives(tmp_path)).status == PASS
    execs = [c for c, _ in docker.compose() if c[2] == "exec"]
    assert execs == [
        ["docker", "compose", "exec", "-T", "delta", "sh", "-c", "ls -A /app/.ai/_directives | wc -l"]
    ]


def test_executor_14_c_the_restart_and_exec_timeouts(tmp_path, docker):
    assert _restart(_with_directives(tmp_path)).status == PASS
    assert [(c[2], k["timeout"]) for c, k in docker.compose()] == [
        ("restart", pb._DOCKER_TIMEOUT),
        ("exec", pb._POETRY_TIMEOUT),
    ]
    assert (pb._DOCKER_TIMEOUT, pb._POETRY_TIMEOUT) == (1800, 900)
    assert all(k["stdin"] is subprocess.DEVNULL for _, k in docker.calls)


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 11: build edits
# --------------------------------------------------------------------------------------------

_EDIT_TAIL = "the build edited after scaffolding: "


def _check_detail(source: Path, fw: Path, dest: Path) -> str:
    result = promote(source, dest, parent=fw, dry_run=True)
    check = _step(result, "carve:check_carry")
    assert check.status == PASS, check.detail
    return check.detail


def test_edits_11_a_no_edit_is_named_while_parent_wins_are_unchanged(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    _write(source, {"docs/guide.md": "a later build-kept edit\n", "README.md": "# edited\n"})
    _commit(source, "later work")
    detail = _check_detail(source, fw, _dest(tmp_path))
    assert detail == f"5 rule(s); preview against b-1: {_BASE_SUMMARY}"


def test_edits_11_b_an_edited_parent_win_is_named(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    _write(source, {"blueprints/persona.md": "edited persona\n", "docs/guide.md": "edited guide\n"})
    _commit(source, "edit persona and guide")
    detail = _check_detail(source, fw, _dest(tmp_path))
    assert detail.endswith(
        "; the parent's copy replaces 1 file(s) the build edited after scaffolding: "
        "blueprints/persona.md"
    )


def test_edits_11_c_two_edited_parent_wins_are_named_sorted(tmp_path):
    fw = _parent(tmp_path, files={"blueprints/second.md": "parent second\n"})
    source = _build(fw, files={"blueprints/second.md": "build second\n"})
    _write(source, {"blueprints/second.md": "edited second\n"})
    _commit(source, "edit second")
    _write(source, {"blueprints/persona.md": "edited persona\n"})
    _commit(source, "edit persona")
    detail = _check_detail(source, fw, _dest(tmp_path))
    assert detail.endswith(
        "replaces 2 file(s) the build edited after scaffolding: "
        "blueprints/persona.md, blueprints/second.md"
    )


def test_edits_11_d_the_edited_build_kept_file_is_never_named(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    _write(source, {"blueprints/persona.md": "edited persona\n", "docs/guide.md": "edited guide\n"})
    _commit(source, "edit persona and guide")
    detail = _check_detail(source, fw, _dest(tmp_path))
    assert "docs/guide.md" not in detail
    assert _EDIT_TAIL in detail


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 12: remove
# --------------------------------------------------------------------------------------------


def test_remove_12_a_a_build_only_file_under_a_parent_source_rule_is_removed(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw, files={"blueprints/build_only.md": "build only\n"})
    plan = plan_carry(
        fw, load_manifest(fw), assets.tracked_paths(fw), source, carved_paths(source),
        other_file=carved_file(source),
    )
    assert plan.remove == ["blueprints/build_only.md"]
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw)
    assert not os.path.lexists(dest / "blueprints/build_only.md")
    assert "blueprints/build_only.md" not in _all_committed_paths(dest)
    assert "blueprints/build_only.md" not in _all_messages(dest)


def test_remove_12_b_a_build_only_file_under_a_build_source_rule_survives(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw, files={"docs/build_only.md": "build only doc\n"})
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw)
    assert (dest / "docs/build_only.md").read_text() == "build only doc\n"
    assert _tracked(dest, "docs/build_only.md")


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 13: case collision
# --------------------------------------------------------------------------------------------


def test_case_13_a_case_only_difference_fails_check_carry_before_the_wire(tmp_path):
    fw = _parent(tmp_path, files={"readme.md": "parent readme\n"})
    source = _build(fw)  # holds README.md
    plan = plan_carry(
        fw, load_manifest(fw), assets.tracked_paths(fw), source, carved_paths(source),
        other_file=carved_file(source),
    )
    assert plan.case_collisions == [("readme.md", "README.md")]
    dest = _dest(tmp_path)
    result = promote(source, dest, parent=fw, stop_after="wire")
    check = _step(result, "carve:check_carry")
    assert check.status == FAIL
    assert "readme.md" in check.detail and "README.md" in check.detail
    assert all(s.status == SKIP for s in result.steps if s.name.startswith("wire:"))
    assert not os.path.lexists(dest)


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 14: no renames
# --------------------------------------------------------------------------------------------


def test_no_renames_14_a_removal_and_a_similar_carried_file_are_each_counted(tmp_path):
    body = "".join(f"line {n} of a long shared persona body\n" for n in range(40))
    fw = _parent(tmp_path, files={"blueprints/new_name.md": body})
    source = _build(fw, files={"blueprints/old_name.md": body})
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw, carve_parent=False)
    assert _first_body_line(dest) == (
        "Manifest hard-assets.toml: 3 carried, 1 archived, 1 dropped, 0 excluded, 1 removed; "
        "1 parent wins, 1 build kept."
    )
    assert not os.path.lexists(dest / "blueprints/old_name.md")
    assert (dest / "blueprints/new_name.md").read_text() == body


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 15: quoted paths
# --------------------------------------------------------------------------------------------

_CAFE = "docs/café.md"
_NAIVE = "docs/private/naïve.md"


def _quoted(tmp_path: Path):
    manifest = _manifest(_rule([_CAFE], "carry", "parent"), _rule(["docs/private/**"], "exclude"))
    fw = _parent(tmp_path, manifest=manifest, files={_CAFE: "parent café\n"})
    source = _build(fw, files={_CAFE: "build café\n", _NAIVE: "naïve\n"})
    _write(source, {_CAFE: "build café, edited\n"})
    _commit(source, "edit café")
    return fw, source, _dest(tmp_path)


def test_quoted_15_a_the_build_edit_detail_names_the_path_as_it_is(tmp_path):
    fw, source, dest = _quoted(tmp_path)
    detail = _check_detail(source, fw, dest)
    assert detail.endswith(f"scaffolding: {_CAFE}")


def test_quoted_15_b_the_parent_wins_section_lists_it_as_it_is(tmp_path):
    fw, source, dest = _quoted(tmp_path)
    _carved_and_carried(source, dest, fw, carve_parent=False)
    assert f"Parent wins (overwrote the build's copy):\n- blueprints/persona.md\n- {_CAFE}\n" in (
        _message(dest)
    )


def test_quoted_15_c_the_excluded_file_is_counted_excluded_not_removed(tmp_path):
    fw, source, dest = _quoted(tmp_path)
    _carved_and_carried(source, dest, fw, carve_parent=False)
    assert ", 1 excluded, 0 removed;" in _first_body_line(dest)
    assert not os.path.lexists(dest / _NAIVE)


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 16: literal pathspecs
# --------------------------------------------------------------------------------------------

_GLOB = "docs/[ab].md"


def test_literal_16_a_the_carry_removes_the_glob_named_file_alone(tmp_path):
    fw = _parent(
        tmp_path,
        manifest=_manifest(_rule(["docs/a.md", "docs/[[]ab].md"], "carry", "parent")),
        files={"docs/a.md": "shared a\n"},
    )
    source = _build(fw, files={"docs/a.md": "shared a\n", _GLOB: "build-only glob\n"})
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw, carve_parent=False)
    assert not os.path.lexists(dest / _GLOB)
    assert _tracked(dest, "docs/a.md")
    assert (dest / "docs/a.md").read_text() == "shared a\n"
    assert ", 1 removed;" in _first_body_line(dest)


def test_literal_16_b_a_carried_glob_named_file_forces_no_ignored_local_file(tmp_path):
    fw = _parent(tmp_path, files={_GLOB: "parent glob\n"})
    source = _build(fw)
    dest = _dest(tmp_path)
    assert _carve(source, dest, fw).success
    (dest / ".git/info/exclude").write_text("docs/a.md\n")
    (dest / "docs/a.md").write_text("an ignored local file\n")
    carry = _carry(source, dest, fw)
    assert carry.status == PASS, carry.detail
    assert _tracked(dest, _GLOB)
    assert "docs/a.md" not in _all_committed_paths(dest)


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 17: the promotion point
# --------------------------------------------------------------------------------------------


def _trailers(root: Path, rev: str = "HEAD") -> str:
    return git(
        root, "log", "-1", "--format=%(trailers:key=Promoted-Build,valueonly)", rev
    ).stdout.strip()


def test_promotion_17_the_carry_commit_alone_carries_the_trailer(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw)
    assert _trailers(dest) == "b-1"
    history = git(dest, "rev-list", "--first-parent", "HEAD").stdout.split()
    carrying = [rev for rev in history if _trailers(dest, rev)]
    assert carrying == [_head(dest)]
    assert len(history) >= 2  # the genesis commit is in the history, without one


def test_promotion_17_a_resumed_carry_with_nothing_staged_commits_once_empty(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    _carved_and_carried(source, dest, fw)
    git(dest, "commit", "-q", "--amend", "-m", "chore: the carry, its trailer amended away")
    amended = _head(dest)
    assert _trailers(dest) == ""

    carry = _carry(source, dest, fw)
    assert carry.status == PASS, carry.detail
    assert carry.detail.startswith("committed from fw@")
    assert git(dest, "rev-parse", "HEAD^").stdout.strip() == amended
    assert git(dest, "rev-parse", "HEAD^{tree}").stdout == git(
        dest, "rev-parse", f"{amended}^{{tree}}"
    ).stdout
    assert _trailers(dest) == "b-1"

    head = _head(dest)
    again = _carry(source, dest, fw)
    assert again.detail.startswith("nothing to carry — ")
    assert _head(dest) == head


# --------------------------------------------------------------------------------------------
# §7.1 [Carry] 18: an absent copy
# --------------------------------------------------------------------------------------------


def test_absent_18_a_an_absent_copy_is_identical_to_nothing(tmp_path):
    rules = _rules(
        {"paths": ["k/**"], "promote": "carry"},
        {"paths": ["p/**"], "promote": "carry", "source": "parent"},
    )
    p, o = _trees(tmp_path, {"k/f": "k\n", "p/f": "p\n"}, {})
    plan = plan_carry(p, rules, ["k/f", "p/f"], o, ["k/f", "p/f"])
    assert plan.shared_same == 0
    assert plan.build_kept == ["k/f"]
    assert plan.parent_wins == ["p/f"]


def test_absent_18_b_a_deleted_build_kept_file_carves_with_the_parent(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    os.unlink(source / "docs/guide.md")
    dest = _dest(tmp_path)
    result = _carve(source, dest, fw)
    assert result.success, result.errors
    assert _step(result, "carve:check_carry").status == PASS
    assert not os.path.lexists(dest / "docs/guide.md")


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 6 (e), 8, 14 (e), (f)
# --------------------------------------------------------------------------------------------


def test_executor_6_e_resume_from_copy_tree_with_a_parent_fails_there(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    dest.mkdir()
    (dest / "keep.txt").write_text("keep\n")
    assert not check_assets(fw).has_findings
    result = promote(source, dest, parent=fw, resume_from="carve:copy_tree")
    assert _step(result, "carve:check_carry").status == SKIP
    copy = _step(result, "carve:copy_tree")
    assert copy.status == FAIL
    assert str(dest) in copy.detail
    assert sorted(p.name for p in dest.iterdir()) == ["keep.txt"]
    assert (dest / "keep.txt").read_text() == "keep\n"


def test_executor_8_with_a_parent_the_names_in_order(tmp_path):
    names = [step.name for step in build_steps(Path("/s/b-1"), Path("/d/de-99"), Path("/fw"))]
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
    ]
    assert names[: len(expected)] == expected
    readonly = [
        step.name
        for step in build_steps(Path("/s"), Path("/d"), Path("/fw"))
        if step.readonly
    ]
    assert readonly == ["carve:validate_source", "carve:check_destination", "carve:check_carry"]


def _recording(monkeypatch):
    calls = []

    def recorder(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return _REAL_RUN(cmd, **kwargs)

    monkeypatch.setattr(pb.subprocess, "run", recorder)
    return calls


def test_executor_14_e_a_real_carry_runs_only_git_with_its_timeouts(tmp_path, monkeypatch):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    assert _carve(source, dest, fw).success
    calls = _recording(monkeypatch)
    carry = _carry(source, dest, fw)
    assert carry.status == PASS, carry.detail
    assert calls
    assert all(cmd[0] == "git" for cmd, _ in calls)
    for cmd, kwargs in calls:
        expected = assets._GIT_TIMEOUT if cmd == ["git", "ls-files", "-z"] else 120
        assert kwargs["timeout"] == expected, cmd
    assert any(cmd == ["git", "ls-files", "-z"] for cmd, _ in calls)
    assert any(cmd[1:3] == ["commit", "-q"] for cmd, _ in calls)


def test_executor_14_f_every_carry_subprocess_closes_stdin(tmp_path, monkeypatch):
    fw = _parent(tmp_path)
    source = _build(fw, files={"blueprints/build_only.md": "build only\n"})
    dest = _dest(tmp_path)
    calls = _recording(monkeypatch)
    assert _carve(source, dest).success  # without the parent: the carry's `git rm` runs
    assert _carry(source, dest, fw).status == PASS
    assert any(cmd[1:2] == ["rm"] for cmd, _ in calls)
    assert all(kwargs["stdin"] is subprocess.DEVNULL for _, kwargs in calls)


# --------------------------------------------------------------------------------------------
# §7.1 [References] 7: `carry:check_references` (§4.5)
# --------------------------------------------------------------------------------------------


def test_references_7_a_carried_doc_citing_an_archived_report_passes_with_the_summary(tmp_path):
    fw = _parent(
        tmp_path, files={"docs/parent_only.md": "The old report: [old](../archive/old.md).\n"}
    )
    source = _build(fw)
    dest = _dest(tmp_path)
    assert _carve(source, dest, fw).success
    result = promote(source, dest, parent=fw, resume_from="carry")
    assert result.success, result.errors
    assert _step(result, "carry:restart_container").detail == "container restart faked"
    assert not (dest / "archive/old.md").exists()
    check = _step(result, "carry:check_references")
    assert check.status == PASS
    assert check.detail.startswith("1 dangling citation(s) to 1 target(s) in 1 file(s)")
    assert check.detail.endswith(f" — details: deltactl promote refs --framework-root {dest}")


def test_references_7_without_the_citation_the_same_carry_reports_none(tmp_path):
    # The control: the dangling count above comes from the citation, not the fixture.
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    assert _carve(source, dest, fw).success
    result = promote(source, dest, parent=fw, resume_from="carry")
    assert result.success, result.errors
    assert _step(result, "carry:check_references").detail.startswith(
        "0 dangling citation(s) to 0 target(s) in 0 file(s)"
    )


def test_references_7_over_a_parent_with_no_git_the_run_returns_not_checked(tmp_path):
    dest = tmp_path / "new-parent"
    dest.mkdir()
    (dest / "docs").mkdir()
    (dest / "docs/guide.md").write_text("See docs/absent.md.\n")
    step = next(
        s for s in build_steps(tmp_path / "b-1", dest, tmp_path / "fw")
        if s.name == "carry:check_references"
    )
    detail = step.run()
    assert isinstance(detail, str)
    assert detail.startswith("references not checked:")
    assert detail.endswith(f" — details: deltactl promote refs --framework-root {dest}")


def test_references_7_a_git_failure_is_not_checked_and_the_step_passes(tmp_path, monkeypatch):
    dest = tmp_path / "new-parent"
    init_repo(dest)

    def timed_out(root):
        raise RuntimeError("git ls-files timed out after 120s")

    monkeypatch.setattr(references, "tracked_paths", timed_out)
    steps = build_steps(tmp_path / "b-1", dest, tmp_path / "fw")
    result = run_steps(
        steps, resume_from="carry:check_references", stop_after="carry:check_references"
    )
    check = _step(result, "carry:check_references")
    assert check.status == PASS
    assert check.detail.startswith("references not checked: git ls-files timed out after 120s")


def test_references_a_dry_run_plans_check_references(tmp_path):
    fw = _parent(tmp_path)
    source = _build(fw)
    dest = _dest(tmp_path)
    result = promote(source, dest, parent=fw, dry_run=True)
    assert result.success
    assert result.steps[-1].name == "carry:check_references"
    assert _step(result, "carry:check_references").status == PLANNED
    assert not os.path.lexists(dest)
