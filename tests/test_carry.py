"""§4.4 hard-asset carry: `plan_carry`, the carve prediction, the gate, `carve:check_carry`,
`carry:copy_assets`, `carry:restart_container` and `promote assets --from`.

Real `git` runs on temporary repositories. No test runs a real `docker` or `poetry`: an autouse fixture
replaces `carry:restart_container`'s function, and a stub `subprocess.run` raises on any other boundary.
"""

import os
import subprocess
from pathlib import Path

import pytest

from delta_console import assets as assets_module
from delta_console import promote_build as pb
from delta_console.assets import CarryPlan, check_assets, load_manifest, parse_rules, plan_carry, tracked_paths
from delta_console.cli import main
from delta_console.commands import promote as promote_cmd
from delta_console.promote_build import build_steps, carved_file, carved_paths, promote
from tests.gitrepo import git, init_repo

REAL_RESTART = pb.restart_container

MOD = "modules/core/src/delta/core"  # a delta build's module path
PMOD = "modules/core/src/app/core"  # the same path, carved

COMPOSE = """name: {name}
services:
  delta:
    volumes:
      - {source}/modules:/app/modules
      - /var/run/docker.sock:/var/run/docker.sock
"""

MANIFEST = """
[[rule]]
paths = ["hard-assets.toml", "assets/**"]
promote = "carry"
source = "parent"
reason = "parent assets"

[[rule]]
paths = ["notes/**"]
promote = "archive"
reason = "archived"

[[rule]]
paths = ["scratch/**"]
promote = "drop"
reason = "dropped"

[[rule]]
paths = ["modules/**"]
promote = "carry"
reason = "the build's code"
"""

PARENT_FILES = {
    "assets/carried.txt": "parent carried\n",
    "assets/wins.txt": "parent wins\n",
    "notes/archived.md": "archived\n",
    "scratch/dropped.txt": "dropped\n",
    f"{PMOD}/__init__.py": "VALUE = 1\n",
    f"{PMOD}/kept.py": 'KEPT = "parent"\n',
}

BUILD_FILES = {
    "assets/wins.txt": "build wins\n",
    f"{MOD}/kept.py": 'KEPT = "build"\n',
}


# ---- fixtures -----------------------------------------------------------------------------------


class Boundary:
    """Records every subprocess; passes `git` through, and answers anything else only if told how."""

    def __init__(self, real):
        self.real = real
        self.calls = []
        self.handler = None

    def of(self, first):
        return [(a, k) for a, k in self.calls if isinstance(a, list) and a[0] == first]

    def __call__(self, argv, *args, **kwargs):
        self.calls.append((argv, kwargs))
        if self.handler is not None:
            result = self.handler(argv, kwargs)
            if result != "real":
                return result
        elif not (isinstance(argv, list) and argv[0] == "git"):
            raise AssertionError(f"a test reached a boundary it did not fake: {argv}")
        return self.real(argv, *args, **kwargs)


@pytest.fixture(autouse=True)
def boundary(monkeypatch):
    fake = Boundary(subprocess.run)
    monkeypatch.setattr(subprocess, "run", fake)
    return fake


@pytest.fixture(autouse=True)
def identity(monkeypatch):
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "test@example.com")


@pytest.fixture(autouse=True)
def no_restart(monkeypatch):
    """The step's own function is replaced, never only its `docker compose` call."""
    monkeypatch.setattr(pb, "restart_container", lambda dest: "container restarted (stub)")


@pytest.fixture(autouse=True)
def wide(monkeypatch):
    monkeypatch.setenv("COLUMNS", "300")


def done(argv, stdout="", stderr="", code=0):
    return subprocess.CompletedProcess(argv, code, stdout, stderr)


def write(root: Path, rel: str, value) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(value, tuple):
        os.symlink(value[1], path)
    else:
        path.write_text(value, encoding="utf-8")


def make_parent(tmp_path, files=None, manifest=MANIFEST, name="fw", base=PARENT_FILES) -> Path:
    root = tmp_path / name
    init_repo(root, commit=False)
    tree = {**base, **(files or {}), "hard-assets.toml": manifest}
    for rel, value in tree.items():
        if value is not None:
            write(root, rel, value)
    git(root, "add", "-A", "-f")
    git(root, "commit", "-m", "the parent")
    with (root / ".git" / "info" / "exclude").open("a") as handle:
        handle.write("data/\n")
    write(root, "decoy.txt", "untracked, not ignored\n")
    return root


def make_build(parent: Path, name="b-1", files=None, native=False, base=BUILD_FILES) -> Path:
    root = parent / "data" / name
    pkg = "app" if native else "delta"
    tree = {
        "pyproject.toml": f'[tool.poetry]\nname = "{name}"\npackages = [{{include = "{pkg}", from = "src"}}]\n',
        "modules/core/pyproject.toml": '[tool.poetry]\nname = "core"\n',
        "modules/orchestrator/pyproject.toml": '[tool.poetry]\nname = "orchestrator"\n',
        f"modules/core/src/{pkg}/core/__init__.py": "VALUE = 1\n",
        f"modules/orchestrator/src/{pkg}/orchestrator/__init__.py": f"import {pkg}.core\n",
        "docker-compose.yml": COMPOSE.format(name=name, source=root),
        ".ai/foreman_state.json": "{}\n",
        ".ai/RETROSPECTIVE.md": "retro\n",
        ".claude/run.jsonl": "{}\n",
        **base,
        **(files or {}),
    }
    for rel, value in tree.items():
        if value is not None:
            write(root, rel, value)
    init_repo(root, commit=False)
    git(root, "add", "-A", "-f")
    git(root, "commit", "-m", "the build")
    write(root, "residue.txt", "untracked\n")
    return root


@pytest.fixture
def parent(tmp_path):
    return make_parent(tmp_path)


@pytest.fixture
def build(parent):
    return make_build(parent)


@pytest.fixture
def dest(tmp_path):
    return tmp_path / "de-99"


def carve(build, dest, parent=None, **kw):
    kw.setdefault("stop_after", "carve")
    return promote(build, dest, parent=parent, **kw)


def carry(build, dest, parent, **kw):
    kw.setdefault("resume_from", "carry:copy_assets")
    kw.setdefault("stop_after", "carry:copy_assets")
    return promote(build, dest, parent=parent, **kw)


def statuses(result):
    return {s.name: (s.status, s.detail) for s in result.steps}


def ok(result):
    assert result.success, result.errors
    return statuses(result)


def sha(root: Path) -> str:
    return git(root, "rev-parse", "--short", "HEAD").stdout.strip()


def head(root: Path) -> str:
    return git(root, "rev-parse", "HEAD").stdout.strip()


def message(root: Path, rev="HEAD") -> str:
    return git(root, "log", "-1", "--format=%B", rev).stdout.rstrip("\n")


def tracked(root: Path) -> list[str]:
    return tracked_paths(root)


def every_path_ever_committed(root: Path) -> str:
    return git(root, "log", "--all", "--name-only", "--format=").stdout


def carried(build, dest, parent, *, with_parent_carve=False):
    """A carve (without the parent unless told) then the carry; the carry's step detail."""
    ok(carve(build, dest, parent if with_parent_carve else None))
    return ok(carry(build, dest, parent))["carry:copy_assets"][1]


def dry(build, dest, parent, **kw):
    return statuses(promote(build, dest, parent=parent, dry_run=True, **kw))


def rules_of(*raw):
    return parse_rules(list(raw))


def rule(paths, promote_="carry", source="build"):
    return {"paths": paths, "promote": promote_, "source": source, "reason": "r"}


# ---- Carry 1: the plan --------------------------------------------------------------------------


def tree_of(root: Path, files: dict) -> None:
    for rel, value in files.items():
        write(root, rel, value)


def test_1_parent_paths_land_in_carry_archive_or_drop_by_their_rule(tmp_path):
    tree_of(tmp_path / "p", {"c/x": "1", "a/x": "1", "d/x": "1"})
    rules = rules_of(rule(["c/**"]), rule(["a/**"], "archive"), rule(["d/**"], "drop"))
    plan = plan_carry(tmp_path / "p", rules, ["c/x", "a/x", "d/x"], tmp_path / "o", [])
    assert (plan.carry, plan.archive, plan.drop) == (["c/x"], ["a/x"], ["d/x"])
    assert plan.parent_wins == plan.build_kept == plan.exclude == plan.remove == []
    assert plan.shared_same == 0


def test_1_a_shared_path_lands_in_identical_parent_wins_or_build_kept_by_content_and_source(tmp_path):
    parent_files = {"s/same": "1", "pw/x": "parent", "bk/x": "parent"}
    tree_of(tmp_path / "p", parent_files)
    tree_of(tmp_path / "o", {"s/same": "1", "pw/x": "build", "bk/x": "build"})
    rules = rules_of(rule(["pw/**"], source="parent"), rule(["s/**", "bk/**"]))
    plan = plan_carry(tmp_path / "p", rules, sorted(parent_files), tmp_path / "o", sorted(parent_files))
    assert plan.shared_same == 1
    assert plan.parent_wins == ["pw/x"]
    assert plan.build_kept == ["bk/x"]
    assert plan.carry == []


def test_1_an_unclassified_parent_path_raises(tmp_path):
    tree_of(tmp_path / "p", {"stray": "1"})
    with pytest.raises(ValueError, match="stray"):
        plan_carry(tmp_path / "p", rules_of(rule(["c/**"])), ["stray"], tmp_path / "o", [])


def test_1_a_parent_link_and_a_build_file_holding_its_bytes_are_not_identical(tmp_path):
    tree_of(tmp_path / "p", {"t": "bytes", "l": ("l", "t")})
    tree_of(tmp_path / "o", {"l": "bytes"})
    plan = plan_carry(tmp_path / "p", rules_of(rule(["l", "t"], source="parent")), ["l", "t"], tmp_path / "o", ["l"])
    assert plan.parent_wins == ["l"] and plan.shared_same == 0 and plan.carry == ["t"]


def test_1_two_links_to_different_targets_holding_the_same_bytes_are_not_identical(tmp_path):
    tree_of(tmp_path / "p", {"t1": "same", "l": ("l", "t1")})
    tree_of(tmp_path / "o", {"t2": "same", "l": ("l", "t2")})
    plan = plan_carry(tmp_path / "p", rules_of(rule(["l", "t1"], source="parent")), ["l", "t1"], tmp_path / "o", ["l", "t2"])
    assert plan.parent_wins == ["l"] and plan.shared_same == 0


def test_1_two_links_with_the_same_target_text_are_identical(tmp_path):
    tree_of(tmp_path / "p", {"t": "parent bytes", "l": ("l", "t")})
    tree_of(tmp_path / "o", {"t": "other bytes", "l": ("l", "t")})
    plan = plan_carry(tmp_path / "p", rules_of(rule(["l"], source="parent")), ["l"], tmp_path / "o", ["l", "t"])
    assert plan.shared_same == 1 and plan.parent_wins == []


def test_1_the_summary_template():
    plan = CarryPlan(carry=["a"], archive=["b", "c"], exclude=["e"], remove=["r"], shared_same=4,
                     parent_wins=["w"], build_kept=["k", "l", "m"], case_collisions=[("A", "a")])
    assert plan.summary() == (
        "carry 1, archive 2, drop 0, exclude 1, remove 1; shared: 1 parent wins, 3 build kept, 4 identical; "
        "1 case collision(s)"
    )


def test_1_the_summary_with_every_count_distinct():
    plan = CarryPlan(carry=["a"], archive=["b", "c"], drop=["d", "e", "f"], exclude=["g", "h", "i", "j"],
                     remove=["k", "l", "m", "n", "o"], parent_wins=["p", "q", "r", "s", "t", "u"],
                     build_kept=["v"] * 7, shared_same=8, case_collisions=[("A", "a")] * 9)
    assert plan.summary() == (
        "carry 1, archive 2, drop 3, exclude 4, remove 5; shared: 6 parent wins, 7 build kept, 8 identical; "
        "9 case collision(s)"
    )


def test_1_other_file_is_where_the_other_copy_is_read(tmp_path):
    tree_of(tmp_path / "p", {"x": "1"})
    tree_of(tmp_path / "elsewhere", {"y": "1"})
    plan = plan_carry(tmp_path / "p", rules_of(rule(["x"])), ["x"], tmp_path / "o", ["x"],
                      other_file=lambda path: tmp_path / "elsewhere" / "y")
    assert plan.shared_same == 1


# ---- Carry 2: carved paths ----------------------------------------------------------------------


def test_2a_run_state_is_excluded_and_src_delta_maps_to_src_app(parent, build):
    paths = carved_paths(build)
    assert f"{PMOD}/__init__.py" in paths and "modules/orchestrator/src/app/orchestrator/__init__.py" in paths
    assert not any("src/delta" in p for p in paths)
    assert ".ai/foreman_state.json" not in paths and ".claude/run.jsonl" not in paths
    assert ".ai/RETROSPECTIVE.md" not in paths and "residue.txt" not in paths
    assert paths == sorted(paths)


def test_2a_a_native_build_maps_to_itself(parent):
    native = make_build(parent, "n-1", native=True, base={})
    assert f"{PMOD}/__init__.py" in carved_paths(native)
    assert carved_file(native)(f"{PMOD}/__init__.py") == native / PMOD / "__init__.py"


def test_2_carved_file_reads_a_delta_build_at_src_delta(parent, build):
    locate = carved_file(build)
    assert locate(f"{PMOD}/__init__.py") == build / MOD / "__init__.py"
    assert locate("assets/wins.txt") == build / "assets/wins.txt"


def plan_against(parent, build):
    return plan_carry(parent, load_manifest(parent), tracked(parent), build, carved_paths(build),
                      other_file=carved_file(build))


def test_2b_a_delta_module_file_identical_to_the_parents_is_identical_never_build_kept(parent, build):
    plan = plan_against(parent, build)
    assert plan.shared_same == 1
    assert f"{PMOD}/__init__.py" not in plan.build_kept
    assert plan.build_kept == [f"{PMOD}/kept.py"]


def test_2c_check_carry_previews_it_as_identical_and_names_the_build_by_its_directory_name(parent, build, dest):
    detail = dry(build, dest, parent)["carve:check_carry"][1]
    assert detail.startswith("4 rule(s); preview against b-1: ")
    assert "1 identical" in detail
    assert str(build) not in detail and str(build.parent) not in detail


def test_2d_promote_assets_from_previews_it_as_identical(parent, build, capsys):
    assert main(["--framework-root", str(parent), "promote", "assets", "--from", "b-1"]) == 0
    assert "1 identical" in capsys.readouterr().out


# ---- Carry 3: applied ---------------------------------------------------------------------------


def run_carry(parent, build, dest, **kw):
    return carried(build, dest, parent, **kw)


def test_3a_carried_files_equal_the_parents_bytes(parent, build, dest):
    run_carry(parent, build, dest)
    for rel in ("assets/carried.txt", "hard-assets.toml"):
        assert (dest / rel).read_bytes() == (parent / rel).read_bytes()


def test_3b_archived_dropped_and_untracked_files_are_absent(parent, build, dest):
    run_carry(parent, build, dest)
    for rel in ("notes/archived.md", "scratch/dropped.txt", "residue.txt", "decoy.txt"):
        assert not os.path.lexists(dest / rel)
        assert rel not in tracked(dest)


def test_3c_parent_wins_files_equal_the_parents_copy_and_build_kept_the_builds(parent, build, dest):
    run_carry(parent, build, dest)
    assert (dest / "assets/wins.txt").read_text() == "parent wins\n"
    assert (dest / PMOD / "kept.py").read_text() == 'KEPT = "build"\n'


def expected_message(parent, line, wins=(), kept=()):
    parts = [f"chore: carry the hard assets forward from {parent.name}@{sha(parent)}", line]
    if wins:
        parts.append("\n".join(["Parent wins (overwrote the build's copy):", *(f"- {p}" for p in wins)]))
    if kept:
        parts.append(
            "\n".join(["Build kept (differs from the parent; the build's copy stays):", *(f"- {p}" for p in kept)])
        )
    parts.append("Promoted-Build: b-1")
    return "\n\n".join(parts)


def test_3d_the_commit_message_is_the_layout_line_for_line_and_the_detail_is_exact(parent, build, dest):
    detail = run_carry(parent, build, dest)
    assert detail == f"committed from {parent.name}@{sha(parent)}: 2 carried, 1 parent wins"
    assert message(dest) == expected_message(
        parent,
        "Manifest hard-assets.toml: 2 carried, 1 archived, 1 dropped, 0 excluded, 0 removed; "
        "1 parent wins, 1 build kept.",
        wins=["assets/wins.txt"],
        kept=[f"{PMOD}/kept.py"],
    )
    body = message(dest)
    assert "archived.md" not in body and "dropped.txt" not in body


def test_3e_with_the_carve_given_the_parent_the_carry_counts_0_parent_wins_and_no_build_object(parent, build, dest):
    detail = run_carry(parent, build, dest, with_parent_carve=True)
    assert detail.endswith("2 carried, 0 parent wins")
    assert "Parent wins" not in message(dest)
    assert "build wins" not in git(dest, "log", "--all", "-p").stdout
    assert (dest / "assets/wins.txt").read_text() == "parent wins\n"


def test_3f_the_tree_is_clean_afterwards(parent, build, dest):
    run_carry(parent, build, dest)
    assert git(dest, "status", "--porcelain").stdout == ""


def test_3g_a_parents_tracked_symlink_is_carried_as_a_link(tmp_path, build_factory=None):
    parent = make_parent(tmp_path, {"assets/link": ("l", "carried.txt")})
    build = make_build(parent)
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest)
    assert (dest / "assets/link").is_symlink() and os.readlink(dest / "assets/link") == "carried.txt"
    assert git(dest, "ls-files", "-s", "assets/link").stdout.startswith("120000")


def test_3_a_carried_file_keeps_its_mode_bits(tmp_path):
    parent = make_parent(tmp_path, {"assets/run.sh": "#!/bin/sh\n"})
    (parent / "assets/run.sh").chmod(0o755)
    git(parent, "add", "assets/run.sh")
    git(parent, "commit", "-m", "exec")
    build = make_build(parent)
    run_carry(parent, build, tmp_path / "de-99")
    assert (tmp_path / "de-99/assets/run.sh").stat().st_mode & 0o777 == 0o755


def test_3h_a_build_link_at_a_parent_wins_path_is_replaced_and_its_target_is_unchanged(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n")
    parent = make_parent(tmp_path)
    build = make_build(parent, files={"assets/wins.txt": ("l", str(outside))})
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest)
    assert not (dest / "assets/wins.txt").is_symlink()
    assert (dest / "assets/wins.txt").read_text() == "parent wins\n"
    assert outside.read_text() == "outside\n"
    assert "- assets/wins.txt" in message(dest)


def test_3i_a_link_that_replaces_a_parent_wins_file_after_the_carry_is_put_back_by_the_next(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n")
    parent = make_parent(tmp_path)
    build = make_build(parent)
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest)
    (dest / "assets/wins.txt").unlink()
    os.symlink(outside, dest / "assets/wins.txt")
    git(dest, "add", "-A")
    git(dest, "commit", "-m", "turn it into a link")
    detail = ok(carry(build, dest, parent))["carry:copy_assets"][1]
    assert detail.endswith("0 carried, 1 parent wins")
    assert "Parent wins (overwrote the build's copy):\n- assets/wins.txt" in message(dest)
    assert git(dest, "status", "--porcelain").stdout == "" and not (dest / "assets/wins.txt").is_symlink()


def test_3j_shared_archive_and_drop_paths_are_not_counted(tmp_path):
    parent = make_parent(tmp_path, {"notes/shared.md": "s\n", "scratch/shared.txt": "s\n"})
    build = make_build(parent, files={"notes/shared.md": "s\n", "scratch/shared.txt": "s\n"})
    dest = tmp_path / "de-99"
    ok(carve(build, dest))
    plan = plan_carry(parent, load_manifest(parent), tracked(parent), dest, tracked(dest))
    assert (len(plan.archive), len(plan.drop)) == (1, 1)
    ok(carry(build, dest, parent))
    assert "1 archived, 1 dropped" in message(dest).splitlines()[2]
    assert message(dest).splitlines()[2].startswith("Manifest hard-assets.toml: 2 carried, 1 archived, 1 dropped")


# ---- Carry 4: re-runnable -----------------------------------------------------------------------


def test_4_a_second_carry_is_nothing_to_carry_with_head_unchanged(parent, build, dest):
    run_carry(parent, build, dest)
    before = head(dest)
    detail = ok(carry(build, dest, parent))["carry:copy_assets"][1]
    assert detail.startswith("nothing to carry — carry ")
    assert head(dest) == before


def test_4_a_carry_that_fails_at_staging_after_the_copy_still_commits_the_overwrites_when_resumed(
    parent, build, dest, boundary
):
    ok(carve(build, dest))
    before = head(dest)
    boundary.handler = lambda argv, kw: done(argv, stderr="boom", code=1) if argv[:3] == ["git", "add", "-u"] else "real"
    result = carry(build, dest, parent)
    assert statuses(result)["carry:copy_assets"][0] == "FAIL"
    assert head(dest) == before and (dest / "assets/wins.txt").read_text() == "parent wins\n"
    boundary.handler = None
    detail = ok(carry(build, dest, parent))["carry:copy_assets"][1]
    assert detail.endswith("2 carried, 1 parent wins")
    assert "Parent wins (overwrote the build's copy):\n- assets/wins.txt" in message(dest)
    assert git(dest, "status", "--porcelain").stdout == ""


# ---- Carry 5: force -----------------------------------------------------------------------------


def test_5_a_carried_file_the_carried_gitignore_names_is_still_tracked(tmp_path):
    parent = make_parent(
        tmp_path,
        {".gitignore": "assets/ignored.log\n", "assets/ignored.log": "log\n"},
        manifest=MANIFEST.replace('"hard-assets.toml",', '"hard-assets.toml", ".gitignore",'),
    )
    assert "assets/ignored.log" in tracked(parent)
    build = make_build(parent)
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest)
    assert "assets/ignored.log" in tracked(dest) and ".gitignore" in tracked(dest)
    assert git(dest, "check-ignore", "--no-index", "assets/ignored.log").stdout.strip() == "assets/ignored.log"


# ---- Carry 6: the gate --------------------------------------------------------------------------


def test_6a_an_unclassified_parent_file_fails_check_carry_and_the_destination_is_never_created(tmp_path, dest):
    parent = make_parent(tmp_path, {"stray.txt": "x\n"})
    build = make_build(parent)
    result = statuses(carve(build, dest, parent))
    assert result["carve:check_carry"][0] == "FAIL" and "unclassified stray.txt" in result["carve:check_carry"][1]
    assert not os.path.lexists(dest)


def test_6b_a_dirty_parent_fails_the_gate(parent, build, dest):
    (parent / "assets/carried.txt").write_text("edited, uncommitted\n")
    result = statuses(carve(build, dest, parent))
    assert result["carve:check_carry"][0] == "FAIL" and "uncommitted" in result["carve:check_carry"][1]
    assert not os.path.lexists(dest)


def test_6b_the_untracked_decoy_alone_does_not_fail_the_gate(parent, build, dest):
    assert ok(carve(build, dest, parent))["carve:check_carry"][0] == "PASS"


def test_6c_a_dry_run_runs_the_gate_for_real_with_the_exact_summary_and_plans_every_carry_step(parent, build, dest):
    result = dry(build, dest, parent)
    assert result["carve:check_carry"] == (
        "PASS",
        "4 rule(s); preview against b-1: carry 2, archive 1, drop 1, exclude 0, remove 0; "
        "shared: 1 parent wins, 1 build kept, 1 identical; 0 case collision(s)",
    )
    carry_steps = {name: status for name, (status, _) in result.items() if name.startswith("carry:")}
    assert carry_steps and set(carry_steps.values()) == {"PLANNED"}
    assert not os.path.lexists(dest)


def test_6d_a_resume_from_carry_regates_so_a_parent_edited_after_the_carve_is_refused(parent, build, dest):
    ok(carve(build, dest, parent))
    before = head(dest)
    (parent / "assets/carried.txt").write_text("edited after the carve\n")
    result = statuses(carry(build, dest, parent))
    assert result["carry:copy_assets"][0] == "FAIL" and "uncommitted" in result["carry:copy_assets"][1]
    assert head(dest) == before


def test_6e_the_decoy_is_listed_untracked_by_status_in_the_parent(parent):
    assert "?? decoy.txt" in git(parent, "status", "--porcelain").stdout.splitlines()


STALE = {"paths": ["nothing/**"], "promote": "carry", "reason": "matches nothing"}


def _stale_manifest():
    return MANIFEST.replace('[[rule]]\npaths = ["hard-assets.toml"', '[[rule]]\npaths = ["nothing/**"]\npromote = "carry"\n'
                            'reason = "x"\n\n[[rule]]\npaths = ["hard-assets.toml"', 1)


def _reproduced_parent(tmp_path):
    manifest = (
        '[[rule]]\npaths = ["hard-assets.toml"]\npromote = "carry"\nsource = "parent"\nreason = "m"\n\n'
        '[[rule]]\npaths = ["modules/**"]\npromote = "carry"\nsource = "parent"\nreason = "r"\n'
    )
    parent = make_parent(tmp_path, manifest=manifest, base={"modules/core/parent_only.py": "X = 1\n"})
    return parent, "reproduced modules/core/parent_only.py"


def _stale_parent(tmp_path):
    return make_parent(tmp_path, manifest=_stale_manifest()), "stale rule 1"


@pytest.mark.parametrize("maker", [_stale_parent, _reproduced_parent], ids=["stale", "reproduced"])
@pytest.mark.parametrize("mode", ["dry", "stopped"])
def test_6f_a_manifest_finding_plan_carry_accepts_fails_check_carry_with_no_destination(maker, mode, tmp_path, dest):
    parent, finding = maker(tmp_path)
    build = make_build(parent)
    assert len(check_assets(parent).findings) == 1
    if mode == "dry":
        result = dry(build, dest, parent)
    else:
        result = statuses(carve(build, dest, parent))
    status, detail = result["carve:check_carry"]
    assert status == "FAIL" and detail.endswith(f"has 1 hard-asset finding(s): {finding}")
    assert not os.path.lexists(dest)


# ---- Carry 7: commands --------------------------------------------------------------------------


def test_7_promote_build_passes_the_framework_root_as_parent(parent, build, dest, capsys):
    code = main(["--framework-root", str(parent), "promote", "build", "--from", "b-1", "--to", str(dest), "--dry-run"])
    out = capsys.readouterr().out
    assert code == 0
    assert "carve:check_carry" in out and "preview against b-1" in out and "carry:restart_container" in out


def test_7_promote_build_with_a_dirty_framework_root_fails_the_gate(parent, build, dest, capsys):
    (parent / "assets/carried.txt").write_text("dirty\n")
    code = main(["--framework-root", str(parent), "promote", "build", "--from", "b-1", "--to", str(dest), "--dry-run"])
    assert code == 2 and "carve:check_carry" in capsys.readouterr().out


def test_7_assets_from_prints_the_carry_preview_with_its_group_counts(parent, build, capsys):
    assert main(["--framework-root", str(parent), "promote", "assets", "--from", "b-1"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    heading = next(i for i, l in enumerate(lines) if l.startswith("Carry preview"))
    assert lines[heading] == f"Carry preview — into a parent carved from {parent / 'data' / 'b-1'}".replace(
        str(parent), os.path.realpath(parent)
    )
    assert lines[heading + 1] == (
        "carry 2, archive 1, drop 1, exclude 0, remove 0; shared: 1 parent wins, 1 build kept, 1 identical; "
        "0 case collision(s)"
    )
    assert "carry: 2" in lines and "  - assets/carried.txt" in lines and "parent_wins: 1" in lines
    assert "exclude: 0" not in lines
    summary = next(i for i, l in enumerate(lines) if "tracked path(s)" in l)
    table = max(i for i, l in enumerate(lines) if l.startswith("└"))
    assert table < heading < summary and lines[-1] == "assets PASSED"


def test_7_assets_from_over_a_finding_prints_the_tables_and_failed_and_computes_no_plan(tmp_path, monkeypatch, capsys):
    parent = make_parent(tmp_path, {"stray.txt": "x\n"})
    make_build(parent)

    def boom(*a, **k):
        raise AssertionError("a plan was computed")

    monkeypatch.setattr(promote_cmd, "plan_carry", boom)
    assert main(["--framework-root", str(parent), "promote", "assets", "--from", "b-1"]) == 2
    out = capsys.readouterr().out
    assert "unclassified" in out and "Carry preview" not in out
    assert "1 finding(s)." in out and out.splitlines()[-1] == "assets FAILED"


def test_7_assets_without_from_is_unchanged(parent, build, capsys):
    assert main(["--framework-root", str(parent), "promote", "assets"]) == 0
    assert "Carry preview" not in capsys.readouterr().out


def test_4_3_a_preview_whose_plan_raises_exits_2_with_the_error_on_stderr_and_nothing_on_stdout(tmp_path, capsys):
    manifest = MANIFEST.replace('[[rule]]\npaths = ["hard-assets.toml"', '[[rule]]\npaths = ["modules/core/secret.py"]\n'
                                'promote = "exclude"\nreason = "x"\n\n[[rule]]\npaths = ["hard-assets.toml"', 1)
    parent = make_parent(tmp_path, manifest=manifest)
    make_build(parent, files={"modules/core/secret.py": "X = 1\n"})
    assert main(["--framework-root", str(parent), "promote", "assets", "--from", "b-1"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("error:") and "modules/core/secret.py" in captured.err


def test_4_3_a_missing_build_directory_is_the_same_error(parent, capsys):
    assert main(["--framework-root", str(parent), "promote", "assets", "--from", "no-such-build"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("error:")


# ---- Carry 8: a parent-only file in the reproduced half -----------------------------------------

TEST_FILE = "modules/core/tests/test_x.py"


def _reproduced_half_manifest():
    return MANIFEST.replace('[[rule]]\npaths = ["modules/**"]', f'[[rule]]\npaths = ["{TEST_FILE}"]\npromote = "carry"\n'
                            'reason = "a test"\n\n[[rule]]\npaths = ["modules/**"]', 1)


def test_8_a_carry_rule_for_one_test_file_ahead_of_modules_carries_it_and_keeps_the_builds_code(tmp_path):
    parent = make_parent(tmp_path, {TEST_FILE: "def test_x(): pass\n"}, manifest=_reproduced_half_manifest())
    build = make_build(parent)
    assert check_assets(parent).findings == []
    plan = plan_against(parent, build)
    assert plan.carry.count(TEST_FILE) == 1 and TEST_FILE not in plan.parent_wins
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest)
    assert (dest / TEST_FILE).read_bytes() == (parent / TEST_FILE).read_bytes()
    assert (dest / PMOD / "kept.py").read_text() == 'KEPT = "build"\n'


def test_8_once_the_build_holds_the_same_path_the_plan_keeps_the_builds_copy(tmp_path):
    parent = make_parent(tmp_path, {TEST_FILE: "def test_x(): pass\n"}, manifest=_reproduced_half_manifest())
    build = make_build(parent, files={TEST_FILE: "def test_x(): assert True\n"})
    plan = plan_against(parent, build)
    assert TEST_FILE in plan.build_kept
    assert TEST_FILE not in plan.carry and TEST_FILE not in plan.parent_wins


# ---- Carry 9: exclude ---------------------------------------------------------------------------

EXCLUDE_MANIFEST = """
[[rule]]
paths = ["assets/secret/**"]
promote = "exclude"
reason = "never"

[[rule]]
paths = ["assets/**"]
promote = "carry"
reason = "assets, the build's"

[[rule]]
paths = ["hard-assets.toml", "pw/**"]
promote = "carry"
source = "parent"
reason = "the parent's"

[[rule]]
paths = ["modules/**"]
promote = "carry"
reason = "code"
"""
SECRET_SHARED = "assets/secret/shared.txt"
SECRET_BUILD_ONLY = "assets/secret/build_only.txt"


def exclude_world(tmp_path, **kw):
    parent = make_parent(
        tmp_path,
        {SECRET_SHARED: "parent secret\n", "assets/plain.txt": "p\n", "pw/a.txt": "pa\n", "pw/b.txt": "pb\n",
         "assets/carried.txt": None, "assets/wins.txt": None, "notes/archived.md": None,
         "scratch/dropped.txt": None, f"{PMOD}/kept.py": None, **kw.get("parent_files", {})},
        manifest=EXCLUDE_MANIFEST,
    )
    build = make_build(
        parent,
        files={SECRET_SHARED: "build secret\n", SECRET_BUILD_ONLY: "b\n", "assets/decoy.txt": "decoy\n",
               "pw/a.txt": "ba\n", "pw/b.txt": "bb\n", "assets/wins.txt": None, f"{MOD}/kept.py": None},
    )
    return parent, build


def test_9a_a_build_only_file_and_a_shared_file_are_each_in_exclude_and_absent_after_the_carry(tmp_path):
    parent, build = exclude_world(tmp_path)
    assert plan_against(parent, build).exclude == [SECRET_BUILD_ONLY, SECRET_SHARED]
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest)
    assert SECRET_SHARED not in tracked(dest) and SECRET_BUILD_ONLY not in tracked(dest)
    assert not os.path.lexists(dest / SECRET_SHARED) and not os.path.lexists(dest / SECRET_BUILD_ONLY)


def test_9b_a_decoy_build_only_file_under_the_broader_carry_rule_survives(tmp_path):
    parent, build = exclude_world(tmp_path)
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest)
    assert "assets/decoy.txt" in tracked(dest)


def test_9c_the_carves_detail_ends_with_the_left_out_and_taken_counts(tmp_path):
    parent, build = exclude_world(tmp_path)
    detail = ok(carve(build, tmp_path / "de-99", parent))["carve:copy_tree"][1]
    assert detail.endswith("; 2 left out by fw's manifest; 2 taken from fw")


def test_9c_a_parent_only_exclude_is_not_counted_left_out(tmp_path):
    parent, build = exclude_world(tmp_path, parent_files={"assets/secret/parent_only.txt": "x\n"})
    detail = ok(carve(build, tmp_path / "de-99", parent))["carve:copy_tree"][1]
    assert "; 2 left out by fw's manifest;" in detail


def test_9d_neither_excluded_path_is_in_any_commit_or_named_in_any_message(tmp_path):
    parent, build = exclude_world(tmp_path)
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest, with_parent_carve=True)
    assert "assets/secret" not in every_path_ever_committed(dest)
    assert "secret" not in git(dest, "log", "--all", "--format=%B").stdout
    assert "build secret" not in git(dest, "log", "--all", "-p").stdout


def test_9e_the_first_body_line_reads_1_excluded_0_removed(tmp_path):
    parent, build = exclude_world(tmp_path)
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest, with_parent_carve=True)
    assert "1 excluded, 0 removed" in message(dest).splitlines()[2]


def test_9f_a_second_carry_is_nothing_to_carry(tmp_path):
    parent, build = exclude_world(tmp_path)
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest, with_parent_carve=True)
    before = head(dest)
    assert ok(carry(build, dest, parent))["carry:copy_assets"][1].startswith("nothing to carry")
    assert head(dest) == before


def test_9g_a_carry_resumed_into_a_destination_still_holding_the_shared_path_removes_it(tmp_path):
    parent, build = exclude_world(tmp_path)
    git(build, "rm", "-q", "--", SECRET_BUILD_ONLY)
    git(build, "commit", "-m", "no build-only")
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest)  # carved without the parent: the destination holds the shared path
    assert SECRET_SHARED not in tracked(dest)
    assert "1 excluded, 0 removed" in message(dest).splitlines()[2]


def test_9h_an_exclude_rule_reaching_a_build_only_file_under_modules_makes_plan_carry_raise(tmp_path):
    tree_of(tmp_path / "p", {"x": "1"})
    rules = rules_of(rule(["modules/secret.py"], "exclude"), rule(["x"]))
    with pytest.raises(ValueError, match=r"rule 1.*modules/secret\.py"):
        plan_carry(tmp_path / "p", rules, ["x"], tmp_path / "o", ["modules/secret.py"])


# ---- Carry 10: restart --------------------------------------------------------------------------


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(pb.time, "monotonic", fake.monotonic)
    monkeypatch.setattr(pb.time, "sleep", fake.sleep)
    return fake


@pytest.fixture
def docker(boundary, monkeypatch):
    """The real `carry:restart_container` step, `docker compose` and `docker ps` faked."""
    monkeypatch.setattr(pb, "restart_container", REAL_RESTART)
    state = {"exec": "3\n", "ps": "Up 3 seconds\n"}

    def handler(argv, kwargs):
        if argv[:3] == ["docker", "compose", "restart"]:
            return done(argv)
        if argv[:2] == ["docker", "ps"]:
            return done(argv, stdout=state["ps"])
        if argv[:3] == ["docker", "compose", "exec"]:
            return done(argv, stdout=state["exec"])
        return "real"

    boundary.handler = handler
    return state


@pytest.fixture
def newparent(tmp_path):
    root = tmp_path / "newp"
    write(root, "docker-compose.yml", "name: newp\n")
    for name in ("a.md", "b.md", ".hidden"):
        write(root, f".ai/_directives/{name}", "x\n")
    return root


def restart_step(root):
    (step,) = [s for s in build_steps(root, root, root) if s.name == "carry:restart_container"]
    return step


def test_10a_it_passes_when_the_container_counts_as_many_entries_as_the_host_a_hidden_one_counting(
    docker, newparent, boundary
):
    assert restart_step(newparent).run() == "container restarted; it sees all 3 entries of .ai/_directives"
    restart = boundary.of("docker")[0]
    assert restart[0] == ["docker", "compose", "restart", "delta"] and restart[1]["cwd"] == newparent


def test_10b_a_lower_count_raises_naming_both_counts(docker, newparent):
    docker["exec"] = "2\n"
    with pytest.raises(RuntimeError, match=r"sees 2 .*holds 3"):
        restart_step(newparent).run()


def test_10c_a_higher_count_raises_naming_both_counts(docker, newparent):
    docker["exec"] = "4\n"
    with pytest.raises(RuntimeError, match=r"sees 4 .*holds 3"):
        restart_step(newparent).run()


def test_10d_a_container_that_never_reaches_up_raises(docker, newparent, clock, boundary):
    docker["ps"] = "Exited (1)\n"
    with pytest.raises(RuntimeError, match="Up"):
        restart_step(newparent).run()
    assert not [c for c in boundary.calls if c[0][:3] == ["docker", "compose", "exec"]]


def test_10e_a_new_parent_without_directives_passes_and_runs_no_exec(docker, tmp_path, boundary):
    root = tmp_path / "bare"
    write(root, "docker-compose.yml", "name: bare\n")
    assert restart_step(root).run() == "container restarted"
    assert not [c for c in boundary.calls if c[0][:3] == ["docker", "compose", "exec"]]


@pytest.mark.parametrize("output", ["abc\n", ""], ids=["not-an-integer", "empty"])
def test_10f_an_exec_output_that_is_not_an_integer_raises_naming_its_repr(output, docker, newparent):
    docker["exec"] = output
    with pytest.raises(RuntimeError) as caught:
        restart_step(newparent).run()
    assert repr(output.strip()) in str(caught.value) and not isinstance(caught.value, ValueError)


# ---- Carry 11: build edits ----------------------------------------------------------------------


def edited_detail(parent, build, dest, edits):
    for rel, text in edits.items():
        write(build, rel, text)
    git(build, "add", "-A")
    git(build, "commit", "-m", "an edit")
    return dry(build, dest, parent)["carve:check_carry"][1]


WINS2 = {"assets/wins2.txt": "parent wins two\n"}


@pytest.fixture
def two_wins(tmp_path):
    parent = make_parent(tmp_path, WINS2)
    return parent, make_build(parent, files={"assets/wins2.txt": "build wins two\n"})


def test_11a_no_build_edit_is_named_while_the_parent_wins_files_are_unchanged(two_wins, dest):
    parent, build = two_wins
    assert "after scaffolding" not in dry(build, dest, parent)["carve:check_carry"][1]


def test_11b_one_edited_parent_wins_file_is_named_and_ends_the_detail(two_wins, dest):
    parent, build = two_wins
    detail = edited_detail(parent, build, dest, {"assets/wins.txt": "edited\n", f"{MOD}/kept.py": 'KEPT = "edit"\n'})
    assert detail.endswith("; the parent's copy replaces 1 file(s) the build edited after scaffolding: assets/wins.txt")


def test_11c_two_edited_files_are_named_sorted_and_joined(two_wins, dest):
    parent, build = two_wins
    detail = edited_detail(parent, build, dest, {"assets/wins2.txt": "e2\n", "assets/wins.txt": "e1\n"})
    assert detail.endswith("replaces 2 file(s) the build edited after scaffolding: assets/wins.txt, assets/wins2.txt")


def test_11d_the_build_kept_file_the_commit_edited_is_never_named(two_wins, dest):
    parent, build = two_wins
    detail = edited_detail(parent, build, dest, {"assets/wins.txt": "e\n", f"{MOD}/kept.py": 'KEPT = "edit"\n'})
    assert "kept.py" not in detail.split("after scaffolding:")[1]


def test_11_a_delta_build_edit_is_named_by_its_carved_path(parent, build):
    write(build, f"{MOD}/kept.py", 'KEPT = "edit"\n')
    git(build, "add", f"{MOD}/kept.py")
    git(build, "commit", "-m", "edit")
    assert pb._build_edits(build, {f"{PMOD}/kept.py"}) == [f"{PMOD}/kept.py"]


# ---- Carry 12: remove ---------------------------------------------------------------------------


def test_12a_a_build_only_file_under_a_parent_source_rule_is_removed_and_in_no_commit_or_message(parent, tmp_path):
    build = make_build(parent, files={"assets/build_only.txt": "b\n"})
    assert plan_against(parent, build).remove == ["assets/build_only.txt"]
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest, with_parent_carve=True)
    assert "assets/build_only.txt" not in tracked(dest) and not os.path.lexists(dest / "assets/build_only.txt")
    assert "build_only" not in every_path_ever_committed(dest)
    assert "build_only" not in git(dest, "log", "--all", "--format=%B").stdout


def test_12b_a_build_only_file_under_a_build_source_rule_survives(parent, tmp_path):
    build = make_build(parent, files={f"{MOD}/extra.py": "EXTRA = 1\n"})
    plan = plan_against(parent, build)
    assert f"{PMOD}/extra.py" not in plan.remove
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest)
    assert f"{PMOD}/extra.py" in tracked(dest)


# ---- Carry 13: case collisions ------------------------------------------------------------------


def test_13_a_case_only_difference_is_a_pair_and_fails_check_carry_before_the_wire_phase(tmp_path, dest):
    parent = make_parent(tmp_path, {"assets/Case.txt": "p\n"})
    build = make_build(parent, files={"assets/case.txt": "b\n"})
    assert plan_against(parent, build).case_collisions == [("assets/Case.txt", "assets/case.txt")]
    result = dry(build, dest, parent)
    status, detail = result["carve:check_carry"]
    assert status == "FAIL" and "assets/Case.txt" in detail and "assets/case.txt" in detail
    assert result["carve:copy_tree"][0] == "SKIP" and not os.path.lexists(dest)
    assert statuses(carve(build, dest, parent))["carve:check_carry"][0] == "FAIL"
    assert not os.path.lexists(dest)


ASSETS_ONLY = '[[rule]]\npaths = ["hard-assets.toml", "assets/**"]\npromote = "carry"\nsource = "parent"\nreason = "r"\n'

# ---- Carry 14: no renames -----------------------------------------------------------------------


def test_14_a_removal_and_a_similar_carried_file_are_each_counted_never_one_rename(tmp_path):
    text = "".join(f"line {i} of a document that is long enough to be a rename\n" for i in range(40))
    parent = make_parent(tmp_path, {"assets/doc.txt": text}, manifest=ASSETS_ONLY, base={})
    build = make_build(parent, files={"assets/old/doc.txt": text}, base={})
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest)
    first = message(dest).splitlines()[2]
    assert first.startswith("Manifest hard-assets.toml: 2 carried, ") and "0 excluded, 1 removed;" in first
    assert "assets/old/doc.txt" not in tracked(dest)


# ---- Carry 15: quoted paths ---------------------------------------------------------------------

CAFE = "docs/café.md"
EXCLUDED = "docs/exclüded.md"


def _cafe_world(tmp_path):
    manifest = MANIFEST.replace('[[rule]]\npaths = ["hard-assets.toml", "assets/**"]',
                                '[[rule]]\npaths = ["docs/exclüded.md"]\npromote = "exclude"\nreason = "e"\n\n'
                                '[[rule]]\npaths = ["hard-assets.toml", "assets/**", "docs/**"]', 1)
    parent = make_parent(tmp_path, {CAFE: "parent café\n"}, manifest=manifest)
    build = make_build(parent, files={CAFE: "build café\n", EXCLUDED: "x\n"})
    write(build, CAFE, "edited café\n")
    git(build, "add", "-A")
    git(build, "commit", "-m", "edit the non-ASCII file")
    return parent, build


def test_15a_the_dry_runs_build_edit_detail_names_the_path_as_it_is(tmp_path, dest):
    parent, build = _cafe_world(tmp_path)
    assert dry(build, dest, parent)["carve:check_carry"][1].endswith(f"after scaffolding: {CAFE}")


def test_15b_the_commit_bodys_parent_wins_section_lists_it_as_it_is(tmp_path):
    parent, build = _cafe_world(tmp_path)
    run_carry(parent, build, tmp_path / "de-99")
    section = message(tmp_path / "de-99").split("\n\n")[2].splitlines()
    assert section == ["Parent wins (overwrote the build's copy):", "- assets/wins.txt", f"- {CAFE}"]


def test_15c_the_excluded_non_ascii_file_is_counted_excluded_not_removed(tmp_path):
    parent, build = _cafe_world(tmp_path)
    dest = tmp_path / "de-99"
    run_carry(parent, build, dest)
    assert "1 excluded, 0 removed" in message(dest).splitlines()[2]
    assert EXCLUDED not in tracked(dest)


# ---- Carry 16: literal pathspecs ----------------------------------------------------------------

DOCS_MANIFEST = MANIFEST.replace('"hard-assets.toml", "assets/**"', '"hard-assets.toml", "assets/**", "docs/**"')


def test_16a_the_carry_removes_a_bracket_named_file_alone_and_leaves_the_shared_one(tmp_path):
    parent = make_parent(tmp_path, {"docs/a.md": "shared\n"}, manifest=DOCS_MANIFEST)
    build = make_build(parent, files={"docs/a.md": "shared\n", "docs/[ab].md": "build only\n"})
    dest = tmp_path / "de-99"
    ok(carve(build, dest))
    assert "docs/[ab].md" in tracked(dest)
    ok(carry(build, dest, parent))
    assert "docs/[ab].md" not in tracked(dest) and "docs/a.md" in tracked(dest)
    assert (dest / "docs/a.md").read_text() == "shared\n"
    assert "1 removed" in message(dest).splitlines()[2]


def test_16b_a_parent_only_bracket_file_is_added_and_an_ignored_local_file_is_not(tmp_path):
    parent = make_parent(tmp_path, {"docs/[ab].md": "bracket\n"}, manifest=DOCS_MANIFEST)
    build = make_build(parent, files={".gitignore": "docs/a.md\n"})
    dest = tmp_path / "de-99"
    ok(carve(build, dest))
    write(dest, "docs/a.md", "ignored, local\n")
    ok(carry(build, dest, parent))
    assert "docs/[ab].md" in tracked(dest) and "docs/a.md" not in tracked(dest)
    assert "docs/a.md" not in every_path_ever_committed(dest).splitlines()


# ---- Carry 17: the promotion point --------------------------------------------------------------


def trailer(root, rev="HEAD"):
    return git(root, "log", "-1", "--format=%(trailers:key=Promoted-Build,valueonly)", rev).stdout.strip()


def test_17_the_carry_commit_alone_carries_the_trailer_and_a_resume_after_amending_it_away_commits_empty(
    parent, build, dest
):
    run_carry(parent, build, dest)
    assert trailer(dest) == "b-1"
    history = git(dest, "rev-list", "--first-parent", "HEAD").stdout.split()
    assert [trailer(dest, rev) for rev in history if trailer(dest, rev)] == ["b-1"]
    git(dest, "commit", "--amend", "-m", "chore: amended, trailer gone")
    amended, tree = head(dest), git(dest, "rev-parse", "HEAD^{tree}").stdout
    assert trailer(dest) == ""
    detail = ok(carry(build, dest, parent))["carry:copy_assets"][1]
    assert detail.startswith("committed from ") and detail.endswith("0 carried, 0 parent wins")
    assert git(dest, "rev-parse", "HEAD~1").stdout.strip() == amended
    assert git(dest, "rev-parse", "HEAD^{tree}").stdout == tree and trailer(dest) == "b-1"
    again = head(dest)
    assert ok(carry(build, dest, parent))["carry:copy_assets"][1].startswith("nothing to carry")
    assert head(dest) == again


# ---- Carry 18: an absent copy -------------------------------------------------------------------


def test_18a_an_absent_copy_is_identical_to_nothing_and_never_an_error(tmp_path):
    tree_of(tmp_path / "p", {"k/f": "1", "p/f": "1"})
    rules = rules_of(rule(["k/**"]), rule(["p/**"], source="parent"))
    plan = plan_carry(tmp_path / "p", rules, ["k/f", "p/f"], tmp_path / "o", ["k/f", "p/f"])
    assert plan.shared_same == 0 and plan.build_kept == ["k/f"] and plan.parent_wins == ["p/f"]


def test_18b_a_tracked_build_kept_file_deleted_from_the_working_tree_is_previewed_and_not_carved(parent, build, dest):
    (build / MOD / "kept.py").unlink()
    result = ok(carve(build, dest, parent))
    assert result["carve:check_carry"][0] == "PASS"
    assert not os.path.lexists(dest / PMOD / "kept.py")


def test_18_an_absent_parent_wins_copy_is_still_replaced_by_the_parents_in_the_carve(parent, build, dest):
    (build / "assets/wins.txt").unlink()
    ok(carve(build, dest, parent))
    assert (dest / "assets/wins.txt").read_text() == "parent wins\n"


# ---- Executor 6 (e), 8, 10 (d) (f), 14 (c) (e) ---------------------------------------------------


def test_e6e_a_resume_at_copy_tree_into_an_existing_directory_fails_there_and_leaves_it_alone(parent, build, dest):
    write(dest, "keep.txt", "mine\n")
    result = statuses(promote(build, dest, parent=parent, resume_from="carve:copy_tree", stop_after="carve:copy_tree"))
    status, detail = result["carve:copy_tree"]
    assert status == "FAIL" and str(dest) in detail
    assert sorted(p.name for p in dest.iterdir()) == ["keep.txt"] and (dest / "keep.txt").read_text() == "mine\n"


def test_e8_with_a_parent_the_step_names_are_the_21_in_order(tmp_path):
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
    steps = build_steps(tmp_path / "s", tmp_path / "d", tmp_path / "p")
    assert [s.name for s in steps][:21] == expected
    assert [s.name for s in steps if s.readonly] == ["carve:validate_source", "carve:check_destination", "carve:check_carry"]


@pytest.fixture
def decoy_root(monkeypatch, tmp_path):
    decoy = tmp_path / "decoy-root"
    decoy.mkdir()
    monkeypatch.setenv("HOST_PROJECT_ROOT", str(decoy))
    return decoy


def test_e10d_the_restart_and_the_exec_each_receive_the_resolved_destination_never_the_decoy(
    docker, tmp_path, decoy_root, boundary
):
    real = tmp_path / "real"
    write(real, "de/docker-compose.yml", "name: de\n")
    write(real, "de/.ai/_directives/a.md", "x\n")
    os.symlink(real, tmp_path / "linked")
    dest = tmp_path / "linked" / "de"
    docker["exec"] = "1\n"
    restart_step(dest).run()
    calls = [c for c in boundary.calls if c[0][:2] == ["docker", "compose"]]
    assert [c[0][2] for c in calls] == ["restart", "exec"]
    for argv, kwargs in calls:
        assert kwargs["env"] is not None
        assert kwargs["env"]["HOST_PROJECT_ROOT"] == os.path.realpath(dest) != str(decoy_root)


def test_e10f_the_exec_argv_is_exact(docker, newparent, boundary):
    restart_step(newparent).run()
    (call,) = [c for c in boundary.calls if c[0][:3] == ["docker", "compose", "exec"]]
    assert call[0] == ["docker", "compose", "exec", "-T", "delta", "sh", "-c", "ls -A /app/.ai/_directives | wc -l"]


def test_e14c_the_restart_runs_with_the_docker_timeout_and_the_exec_with_the_poetry_timeout(docker, newparent, boundary):
    restart_step(newparent).run()
    (restart,) = [c for c in boundary.calls if c[0][:3] == ["docker", "compose", "restart"]]
    (probe,) = [c for c in boundary.calls if c[0][:3] == ["docker", "compose", "exec"]]
    assert restart[1]["timeout"] == pb._DOCKER_TIMEOUT and probe[1]["timeout"] == pb._POETRY_TIMEOUT
    assert restart[1]["stdin"] is subprocess.DEVNULL and probe[1]["stdin"] is subprocess.DEVNULL


def test_e14e_over_a_real_carry_every_subprocess_is_git_with_timeout_120_but_the_listing(parent, build, dest, boundary):
    ok(carve(build, dest, parent))
    start = len(boundary.calls)
    ok(carry(build, dest, parent))
    calls = boundary.calls[start:]
    assert calls
    for argv, kwargs in calls:
        assert argv[0] == "git", argv
        assert kwargs["timeout"] == (assets_module._GIT_TIMEOUT if argv == ["git", "ls-files", "-z"] else 120), argv
        assert kwargs["stdin"] is subprocess.DEVNULL, argv
    assert [a for a, _ in calls if a == ["git", "ls-files", "-z"]]


def test_e14f_every_git_call_of_the_carve_given_a_parent_closes_stdin_with_the_timeout(parent, build, dest, boundary):
    start = len(boundary.calls)
    ok(carve(build, dest, parent))
    calls = boundary.calls[start:]
    assert calls
    for argv, kwargs in calls:
        assert argv[0] == "git" and kwargs["stdin"] is subprocess.DEVNULL
        assert kwargs["timeout"] in (120, assets_module._GIT_TIMEOUT)


# ---- Literal rendering 3 ------------------------------------------------------------------------


def test_lr3_the_carry_previews_paths_and_heading_render_exactly_as_given(tmp_path, capsys):
    manifest = MANIFEST.replace('"hard-assets.toml", "assets/**"', '"hard-assets.toml", "assets/**", "docs/**"')
    glob, tag = "docs/[abc]*.md", "docs/[bold]x[/bold].md"
    parent = make_parent(tmp_path, {glob: "g\n", tag: "t\n"}, manifest=manifest)
    build = make_build(parent, name="b[b]-1")
    code = main(["--framework-root", str(parent), "promote", "assets", "--from", str(build)])
    out = capsys.readouterr().out.splitlines()
    assert code == 0
    assert f"Carry preview — into a parent carved from {build}" in out
    assert f"  - {glob}" in out and f"  - {tag}" in out


def test_lr3_more_than_twenty_paths_print_twenty_and_a_more_line(tmp_path, capsys):
    parent = make_parent(tmp_path, {f"assets/f{i:02}.txt": "x\n" for i in range(23)})
    make_build(parent)
    assert main(["--framework-root", str(parent), "promote", "assets", "--from", "b-1"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "carry: 25" in lines and "  … +5 more" in lines
    assert len([l for l in lines if l.startswith("  - assets/f")]) == 19


# ---- References 7 (carry), Executor 8 (with a parent) --------------------------------------------

REFS_MANIFEST = MANIFEST + """
[[rule]]
paths = ["docs/**"]
promote = "carry"
reason = "docs"

[[rule]]
paths = [".ai/reports/**"]
promote = "archive"
reason = "archived reports"
"""


def check_references_step(root, source=None):
    (step,) = [s for s in build_steps(source or root, root, root) if s.name == "carry:check_references"]
    return step


def test_r7_a_carried_doc_citing_an_archived_report_passes_with_one_dangling_citation(tmp_path, dest):
    parent = make_parent(
        tmp_path,
        {"docs/guide.md": "See .ai/reports/old.md for history.\n", ".ai/reports/old.md": "old\n"},
        manifest=REFS_MANIFEST,
    )
    build = make_build(parent)
    ok(carve(build, dest, parent))
    ok(carry(build, dest, parent))
    result = promote(build, dest, parent=parent, resume_from="carry:check_references")
    status, detail = statuses(result)["carry:check_references"]
    assert result.success and status == "PASS"
    assert not (dest / ".ai/reports/old.md").exists() and (dest / "docs/guide.md").exists()
    assert detail.startswith("1 dangling citation(s) to 1 target(s) in 1 file(s)")
    assert detail.endswith(f"— details: deltactl promote refs --framework-root {dest}")


def test_r7_over_a_new_parent_with_no_git_the_step_returns_references_not_checked_and_never_raises(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    detail = check_references_step(plain).run()
    assert isinstance(detail, str)
    assert detail.startswith("references not checked: ")
    assert detail.endswith(f"— details: deltactl promote refs --framework-root {plain}")


def test_r7_a_git_timeout_is_not_checked_either(tmp_path, monkeypatch):
    root = init_repo(tmp_path / "t")

    def timeout(argv, *args, **kwargs):
        raise subprocess.TimeoutExpired(argv, 1)

    monkeypatch.setattr(subprocess, "run", timeout)
    assert check_references_step(root).run().startswith("references not checked: git ls-files timed out")


def test_r7_a_dry_run_plans_carry_check_references(parent, build, dest):
    result = dry(build, dest, parent)
    assert result["carry:check_references"] == ("PLANNED", "")
    assert not os.path.lexists(dest)
    assert check_references_step(dest).readonly is False


def test_r7_promote_build_does_not_import_references_at_module_level():
    import ast

    tree = ast.parse(Path(pb.__file__).read_text())
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            assert node.module != "delta_console.references"
        elif isinstance(node, ast.Import):
            assert all(a.name != "delta_console.references" for a in node.names)


def test_e8_with_a_parent_the_step_names_are_exactly_these_22_in_order(tmp_path):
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
    names = [s.name for s in build_steps(tmp_path / "s", tmp_path / "d", tmp_path / "p")]
    assert names == expected
    assert [n.split(":")[0] for n in names].count("carve") == 12
    assert [n.split(":")[0] for n in names].count("wire") == 6
    assert [n.split(":")[0] for n in names].count("seal") == 1
    assert [n.split(":")[0] for n in names].count("carry") == 3
