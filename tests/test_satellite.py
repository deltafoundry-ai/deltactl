"""§4.1 / §4.2 satellite manifest and `promote satellite`: the model, the refusals, the carry and its commit.

Every test runs on real git repositories under `tmp_path` (a satellite, and a closed build of it under
a framework root's `data/`). Nothing pushes, and no suite, install or container runs.
"""

import importlib.abc
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import delta_console.satellite as satellite
from delta_console.cli import main, parse_arguments
from delta_console.satellite import (
    BuildRecords,
    CarryFile,
    SatellitePromotion,
    apply_promotion,
    build_dir_of,
    build_owned,
    load_satellite_manifest,
    manifest_at,
    parse_satellite_manifest,
    plan_carry_into,
    plan_promotion,
    plan_records,
    plan_source,
    promotion_message,
    read_plan_source,
)
from tests.gitrepo import git, head, snapshot, status

# ---- manifests ----------------------------------------------------------------------------------

RULE_PRIVATE = """
[[rule]]
paths = [".ai/reports/**"]
promote = "carry"
source = "parent"
publish = false
reason = "the records stay private"
"""
RULE_AX = """
[[rule]]
paths = ["pkg/ax.py"]
promote = "carry"
source = "parent"
publish = true
reason = "the repository's own file"
"""
RULE_REPO = """
[[rule]]
paths = ["README.md", "hard-assets.toml", "tests/test_parent_only.py", "scripts/**", "docs/**", ".ai/source_root", ".ai/carried", ".ai/_directives/**", "keep.txt"]
promote = "carry"
source = "parent"
publish = true
reason = "the repository's own"
"""
RULE_BUILD = """
[[rule]]
paths = ["delta_console/**", "tests/**", "pkg/**"]
promote = "drop"
source = "build"
publish = true
reason = "the build's"
"""


def manifest_text(*, head_rules="", header='threshold = "v1"') -> str:
    return f"[satellite]\n{header}\n{head_rules}{RULE_PRIVATE}{RULE_AX}{RULE_REPO}{RULE_BUILD}"


MANIFEST = manifest_text()

FULL_REPO = {
    "README.md": "repo readme\n",
    "tests/test_parent_only.py": "parent only\n",
    "delta_console/old.py": "old\n",
    "delta_console/same.py": "same\n",
    "delta_console/changed.py": "before\n",
}
FULL_BUILD = {
    "README.md": "build readme\n",
    "scripts/build_only.sh": "echo build\n",
    "delta_console/same.py": "same\n",
    "delta_console/changed.py": "after\n",
    "delta_console/new.py": "new\n",
    ".claude/run.jsonl": "{}\n",
    ".ai/RETROSPECTIVE.md": "retro\n",
    ".ai/milestones/MILESTONE_1.md": "one\n",
}
MINI_REPO = {"README.md": "repo readme\n", "pkg/mod.py": "mod\n"}
MINI_BUILD = {"README.md": "build readme\n", "pkg/mod.py": "mod\n"}


class Link:
    def __init__(self, target: str) -> None:
        self.target = target


class World:
    pass


def init_dir(path: Path) -> Path:
    """An empty git repository on `main` with an identity of its own."""
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "user.name", "Test")
    return path.resolve()


def put(root: Path, files: dict, modes: dict | None = None) -> None:
    for rel, value in files.items():
        target = root / rel
        if value is None:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(target):
            target.unlink()
        if isinstance(value, Link):
            os.symlink(value.target, target)
        elif isinstance(value, bytes):
            target.write_bytes(value)
        else:
            target.write_text(value)
        if modes and rel in modes:
            target.chmod(modes[rel])


def merged(base: dict, extra: dict | None) -> dict:
    files = dict(base)
    for key, value in (extra or {}).items():
        if value is None:
            files.pop(key, None)
        else:
            files[key] = value
    return files


def contract(owned=(), consumes=()) -> str:
    text = ""
    if owned is not None:
        text += "### 8.1 Owned files\n\n```\n" + "\n".join(owned) + "\n```\n\n"
    if consumes:
        text += "### 8.2 Consumes\n\n```\n" + "\n".join(consumes) + "\n```\n"
    return text


def make_world(
    tmp_path: Path,
    *,
    build: str = "b1",
    manifest: str = MANIFEST,
    repo_files: dict | None = None,
    build_files: dict | None = None,
    repo_extra: dict | None = None,
    build_extra: dict | None = None,
    repo_modes: dict | None = None,
    build_modes: dict | None = None,
    plans: tuple = ("Alpha",),
    close: str | None | bool = True,
    source_root: bool = True,
    repo_name: str = "sat",
) -> World:
    w = World()
    w.build = build
    w.root = (tmp_path / "fw").resolve()
    w.repo = init_dir(tmp_path / repo_name)
    w.build_dir = w.root / "data" / build
    repo_tree = merged(FULL_REPO if repo_files is None else repo_files, repo_extra)
    repo_tree["hard-assets.toml"] = manifest
    put(w.repo, repo_tree, repo_modes)
    git(w.repo, "add", "-A")
    git(w.repo, "commit", "-m", "initial")
    w.base = head(w.repo)
    init_dir(w.build_dir)
    build_tree = merged(FULL_BUILD if build_files is None else build_files, build_extra)
    if source_root:
        build_tree[".ai/source_root"] = str(w.repo)
    put(w.build_dir, build_tree, build_modes)
    git(w.build_dir, "add", "-A")
    git(w.build_dir, "commit", "-m", "build")
    for stem in plans:
        git(w.build_dir, "commit", "--allow-empty", "-m", f"plan: {stem}", "-m", f"Source-Commit: {w.base}")
    if close:
        name = build if close is True else close
        git(w.repo, "commit", "--allow-empty", "-m", f"close {name}", "-m", f"Close-Packet: {name}")
    w.close = head(w.repo)
    w.build_head = head(w.build_dir)
    return w


def plan_of(w: World) -> SatellitePromotion:
    return plan_promotion(w.root, w.build, w.repo)


def refusal(w: World, text: str) -> None:
    """`plan_promotion` raises `ValueError` holding `text`, and the repository is as it was."""
    before = (head(w.repo), snapshot(w.repo))
    with pytest.raises(ValueError) as caught:
        plan_of(w)
    assert text in str(caught.value)
    assert (head(w.repo), snapshot(w.repo)) == before


def argv(w: World, *extra: str, command: str = "satellite") -> list[str]:
    return ["--framework-root", str(w.root), "promote", command, "--build", w.build, "--repo", str(w.repo), *extra]


def promote(w: World) -> str:
    return apply_promotion(plan_of(w))


def tree(w: World) -> list[str]:
    return git(w.repo, "ls-tree", "-r", "--name-only", "HEAD").stdout.split("\n")[:-1]


# ---- 1: the manifest ----------------------------------------------------------------------------


def rule(promote_="drop", source="build", publish="true", paths='["a"]') -> str:
    publish_line = f"publish = {publish}\n" if publish is not None else ""
    source_line = f'source = "{source}"\n' if source is not None else ""
    return f'[[rule]]\npaths = {paths}\npromote = "{promote_}"\n{source_line}{publish_line}reason = "r"\n'


def test_the_manifest_defaults_its_branch_release_and_claims():
    manifest = parse_satellite_manifest('[satellite]\nthreshold = "v1"\n' + rule())
    assert (manifest.branch, manifest.release, manifest.claims) == ("main", "release", ("README.md",))
    assert manifest.threshold == "v1"
    assert manifest.published_branch == "release"
    assert (manifest.name, manifest.license, manifest.release_remote) == ("", "", "")
    assert [r.index for r in manifest.rules] == [1]


def test_the_manifest_keeps_the_values_it_names():
    text = (
        '[satellite]\nthreshold = "v2"\nbranch = "trunk"\nrelease = "stable"\n'
        'claims = ["README.md", "docs/x.md"]\npublished_branch = "pub"\nname = "n"\n'
        'license = "MIT"\nrelease_remote = "origin"\n' + rule()
    )
    manifest = parse_satellite_manifest(text)
    assert (manifest.branch, manifest.release, manifest.published_branch) == ("trunk", "stable", "pub")
    assert manifest.claims == ("README.md", "docs/x.md")
    assert (manifest.name, manifest.license, manifest.release_remote) == ("n", "MIT", "origin")


def test_a_release_without_a_published_branch_publishes_the_release_branch_never_a_default():
    manifest = parse_satellite_manifest('[satellite]\nthreshold = "v1"\nrelease = "stable"\n')
    assert manifest.published_branch == "stable"


def test_a_manifest_built_directly_fills_its_post_init_defaults():
    manifest = satellite.SatelliteManifest(rules=[], threshold="t", claims=None)
    assert manifest.claims == ("README.md",)
    assert manifest.rules == ()
    assert manifest.published_branch == "release"
    assert satellite.SatelliteManifest(rules=(), threshold="t", claims=["a"]).claims == ("a",)


@pytest.mark.parametrize(
    "text, message",
    [
        ("not toml [", "not valid TOML"),
        ('[satellite]\nthreshold = "v1"\n[other]\nx = 1\n', "unknown top-level key"),
        (rule(), "not a satellite's manifest"),
        ("[satellite]\n" + rule(), "threshold"),
        ('[satellite]\nthreshold = " "\n', "threshold"),
        ('[satellite]\nthreshold = "v"\nmystery = 1\n', "unknown key"),
        ('[satellite]\nthreshold = "v"\nbranch = "x"\nrelease = "x"\n', "branch"),
        ('[satellite]\nthreshold = "v"\nbranch = " "\n', "branch must be a non-blank string"),
        ('[satellite]\nthreshold = "v"\nrelease = ""\n', "release must be a non-blank string"),
        ('[satellite]\nthreshold = "v"\nclaims = "README.md"\n', "claims"),
        ('[satellite]\nthreshold = "v"\nclaims = []\n', "claims"),
        ('[satellite]\nthreshold = "v"\nclaims = ["/etc/x"]\n', "claims"),
        ('[satellite]\nthreshold = "v"\nclaims = ["a/../b"]\n', "claims"),
        ('[satellite]\nthreshold = "v"\nclaims = [" "]\n', "claims"),
        ('[satellite]\nthreshold = "v"\npublished_branch = " "\n', "published_branch must be a non-blank string"),
        ('[satellite]\nthreshold = "v"\nrelease_remote = " "\n', "[satellite] release_remote must be a non-blank string"),
        ('[satellite]\nthreshold = "v"\n' + rule(publish=None), "rule 1: a satellite rule must state publish"),
        ('[satellite]\nthreshold = "v"\n' + rule("archive", "build"), "rule 1"),
        ('[satellite]\nthreshold = "v"\n' + rule("exclude", "build"), "rule 1"),
        ('[satellite]\nthreshold = "v"\n' + rule("drop", "parent"), "rule 1"),
        ('[satellite]\nthreshold = "v"\n' + rule("carry", None), "rule 1"),
        ('[satellite]\nthreshold = "v"\n' + rule() + rule("carry", "build"), "rule 2"),
    ],
)
def test_each_refusal_of_the_manifest_is_its_own_case(text, message):
    with pytest.raises(ValueError) as caught:
        parse_satellite_manifest(text)
    assert message in str(caught.value)


def test_a_rule_may_publish_true_false_or_plan_and_a_bad_value_is_refused():
    for publish in ("true", "false", '"plan"'):
        manifest = parse_satellite_manifest('[satellite]\nthreshold = "v"\n' + rule(publish=publish))
        assert manifest.rules[0].publish == {"true": True, "false": False, '"plan"': "plan"}[publish]
    with pytest.raises(ValueError, match="publish"):
        parse_satellite_manifest('[satellite]\nthreshold = "v"\n' + rule(publish='"maybe"'))


def test_a_repository_owned_rule_is_carry_from_the_parent():
    manifest = parse_satellite_manifest('[satellite]\nthreshold = "v"\n' + rule("carry", "parent", "false"))
    assert manifest.rules[0].promote == "carry" and manifest.rules[0].source == "parent"


def test_build_owned_is_a_drop_rule_alone():
    manifest = parse_satellite_manifest(
        '[satellite]\nthreshold = "v"\n' + rule("drop", "build", paths='["a"]') + rule("carry", "parent")
    )
    assert build_owned(manifest.rules[0]) is True
    assert build_owned(manifest.rules[1]) is False
    assert build_owned(None) is False


# ---- 47, 77: name and license -------------------------------------------------------------------


def test_the_name_parses_defaults_to_empty_and_refuses_a_blank():
    assert parse_satellite_manifest('[satellite]\nthreshold = "v"\nname = "directive-loop"\n').name == "directive-loop"
    assert parse_satellite_manifest('[satellite]\nthreshold = "v"\n').name == ""
    with pytest.raises(ValueError, match="name"):
        parse_satellite_manifest('[satellite]\nthreshold = "v"\nname = " "\n')


def test_the_license_parses_defaults_to_empty_and_refuses_a_blank():
    assert parse_satellite_manifest('[satellite]\nthreshold = "v"\nlicense = "Apache-2.0"\n').license == "Apache-2.0"
    assert parse_satellite_manifest('[satellite]\nthreshold = "v"\n').license == ""
    with pytest.raises(ValueError, match=r"\[satellite\] license must be a non-blank string"):
        parse_satellite_manifest('[satellite]\nthreshold = "v"\nlicense = " "\n')


# ---- 57, 66: loading ----------------------------------------------------------------------------


def test_manifest_at_a_commit_without_the_file_raises_file_not_found(tmp_path):
    repo = init_dir(tmp_path / "r")
    (repo / "x").write_text("x")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "x")
    with pytest.raises(FileNotFoundError, match="no hard-assets.toml at"):
        manifest_at(repo, "HEAD")


def test_manifest_at_reads_the_commit_not_the_working_tree(tmp_path):
    w = make_world(tmp_path)
    (w.repo / "hard-assets.toml").write_text(manifest_text(header='threshold = "v9"'))
    assert manifest_at(w.repo, w.base).threshold == "v1"
    assert load_satellite_manifest(w.repo).threshold == "v9"


def test_the_working_tree_manifest_is_read_never_head(tmp_path):
    w = make_world(tmp_path)
    (w.repo / "hard-assets.toml").unlink()
    assert (w.repo / "hard-assets.toml").exists() is False
    assert "hard-assets.toml" in git(w.repo, "ls-tree", "--name-only", "HEAD").stdout
    with pytest.raises(FileNotFoundError):
        load_satellite_manifest(w.repo)
    with pytest.raises(FileNotFoundError):
        plan_of(w)


# ---- 62, refusal 1 ------------------------------------------------------------------------------


def test_a_missing_build_directory_is_a_value_error_before_the_repository_is_read(tmp_path):
    root = tmp_path / "fw"
    (root / "data").mkdir(parents=True)
    with pytest.raises(ValueError) as caught:
        plan_promotion(root, "nope", tmp_path / "no-such-repo")
    assert str(caught.value) == f"no build nope under {root}/data/"


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "/abs/path", "../x"])
def test_a_build_named_by_a_path_is_refused(tmp_path, name):
    w = make_world(tmp_path)
    refusal(
        type("W", (), {"root": w.root, "build": name, "repo": w.repo})(), "build"
    )


def test_build_dir_of_returns_the_directory_under_data(tmp_path):
    w = make_world(tmp_path)
    assert build_dir_of(w.root, w.build) == w.root / "data" / w.build


# ---- 2: the dry run -----------------------------------------------------------------------------


def test_the_dry_run_lists_the_triage_the_summary_and_the_threshold_and_writes_nothing(tmp_path, capsys):
    w = make_world(tmp_path)
    (w.repo / "docs").mkdir()
    (w.repo / "docs" / "with space.md").write_text("x")
    (w.repo / "docs" / "plain.md").write_text("y")
    before = (head(w.repo), status(w.repo), snapshot(w.repo))
    assert main(argv(w, "--dry-run")) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert "delete  delta_console/old.py" in lines
    assert "replace delta_console/changed.py" in lines
    assert not any("delta_console/new.py" in line for line in lines if line.startswith(("delete", "replace")))
    assert not any("same.py" in line for line in lines if line.startswith(("delete", "replace")))
    assert not any("README.md" in line for line in lines if line.startswith(("delete", "replace")))
    assert "carry: 1 added, 1 replaced, 1 deleted, 1 unchanged" in lines
    assert "Threshold: v1 (the Operator's call)" in lines
    assert "left untracked docs/with space.md" in lines
    assert "left untracked docs/plain.md" in lines
    assert "2 untracked file(s) under repository-owned paths, never staged:" in lines
    assert "dry run — nothing written" in lines
    assert (head(w.repo), status(w.repo), snapshot(w.repo)) == before


def test_the_dry_run_names_the_plan_source_or_says_why_there_is_none(tmp_path, capsys):
    w = make_world(tmp_path)
    assert main(argv(w, "--dry-run")) == 0
    assert f"plan source {w.base} (Plan-Source)" in capsys.readouterr().out.splitlines()
    bare = make_world(tmp_path / "bare", plans=())
    assert main(argv(bare, "--dry-run")) == 0
    out = capsys.readouterr().out
    assert (
        "no Plan-Source: the build has no plan: commit; a release publishes the "
        'publish = "plan" paths as the promotion holds them'
    ) in out


# ---- 3: a promotion -----------------------------------------------------------------------------


def test_a_promotion_carries_the_build_owned_paths_and_leaves_the_repository_owned(tmp_path):
    w = make_world(tmp_path)
    (w.repo / "docs").mkdir()
    (w.repo / "docs" / "note.md").write_text("untracked bytes\n")
    sha = promote(w)
    assert head(w.repo) == sha
    assert git(w.repo, "rev-parse", "HEAD^").stdout.strip() == w.close
    assert (w.repo / "delta_console/changed.py").read_text() == "after\n"
    assert (w.repo / "delta_console/new.py").read_text() == "new\n"
    assert not (w.repo / "delta_console/old.py").exists()
    assert (w.repo / "README.md").read_text() == "repo readme\n"
    assert (w.repo / "tests/test_parent_only.py").read_text() == "parent only\n"
    assert not (w.repo / "scripts").exists()
    assert not (w.repo / ".claude").exists()
    assert status(w.repo) == "?? docs/\n"
    assert "docs/note.md" not in tree(w)
    assert (w.repo / "docs/note.md").read_text() == "untracked bytes\n"


def test_a_clean_promotion_leaves_the_repository_clean(tmp_path):
    w = make_world(tmp_path)
    promote(w)
    assert status(w.repo) == ""


def test_a_build_owned_path_that_reads_as_a_glob_is_carried_and_a_repository_one_beside_it_is_not(tmp_path):
    w = make_world(tmp_path, repo_files=MINI_REPO, build_files=MINI_BUILD, build_extra={"pkg/[ab]x.py": "glob\n"})
    (w.repo / "pkg").mkdir(exist_ok=True)
    (w.repo / "pkg/ax.py").write_text("repo ax\n")
    promote(w)
    assert "pkg/[ab]x.py" in tree(w)
    assert "pkg/ax.py" not in tree(w)
    assert git(w.repo, "status", "--porcelain", "-uall").stdout == "?? pkg/ax.py\n"
    assert (w.repo / "pkg/ax.py").read_text() == "repo ax\n"


# ---- 4: the message -----------------------------------------------------------------------------


def test_the_message_is_the_template_line_for_line(tmp_path):
    w = make_world(tmp_path)
    plan = plan_of(w)
    promote(w)
    message = git(w.repo, "log", "-1", "--format=%B").stdout.rstrip("\n") + "\n"
    assert message == (
        f"promote: {w.build}'s build-owned paths\n\n"
        f"Build: {w.build}, HEAD {w.build_head}.\n"
        f"Planned from: Alpha {w.base}.\n"
        "Gates: none recorded.\n"
        f"Close packet: {w.close}.\n"
        "Threshold: v1.\n"
        "Carried: 1 added, 1 replaced, 1 deleted, 1 unchanged.\n"
        f"Records: 2 file(s) under .ai/reports/builds/{w.build}.\n"
        "\n"
        f"Plan-Source: {w.base}\n"
        f"Promoted-Build: {w.build}\n"
    )
    assert plan.message() == message


def test_git_reads_both_trailers_back(tmp_path):
    w = make_world(tmp_path)
    promote(w)
    promoted = git(w.repo, "log", "-1", "--format=%(trailers:key=Promoted-Build,valueonly)").stdout.strip()
    source = git(w.repo, "log", "-1", "--format=%(trailers:key=Plan-Source,valueonly)").stdout.strip()
    assert promoted == w.build
    assert source == w.base


def test_a_plan_commit_with_no_trailer_reads_not_recorded_and_no_plan_source(tmp_path):
    w = make_world(tmp_path, plans=())
    git(w.build_dir, "commit", "--allow-empty", "-m", "plan: Alpha")
    plan = plan_of(w)
    assert plan.planned_from == (("Alpha", None),)
    assert plan.plan_source is None
    assert plan.plan_source_why == "Alpha records no Source-Commit"
    message = plan.message()
    assert "Planned from: Alpha not recorded.\n" in message
    assert "Plan-Source" not in message
    assert message.endswith(f"\nPromoted-Build: {w.build}\n")


def test_no_plan_commit_reads_not_recorded_alone(tmp_path):
    w = make_world(tmp_path, plans=())
    plan = plan_of(w)
    assert plan.plan_source is None
    assert "Planned from: not recorded.\n" in plan.message()


def test_two_differing_plan_commits_give_no_plan_source(tmp_path):
    w = make_world(tmp_path, plans=("Alpha",))
    other = git(w.repo, "commit", "--allow-empty", "-m", "x") and head(w.repo)
    git(w.build_dir, "commit", "--allow-empty", "-m", "plan: Beta", "-m", f"Source-Commit: {other}")
    plan = plan_of(w)
    assert plan.plan_source is None
    assert plan.plan_source_why == (
        f"the plan commits read different commits (Alpha {w.base[:12]}, Beta {other[:12]})"
    )


def test_an_accepted_fail_reads_with_its_reason(tmp_path):
    reports = {
        ".ai/reports/GATE_Alpha_b1.md": "**Overall Result:** FAIL\n**Accepted by the Operator:** known flake\n"
    }
    w = make_world(tmp_path, repo_extra=reports)
    assert plan_of(w).gates == (("GATE_Alpha_b1.md", "FAIL (accepted by the Operator: known flake)"),)
    assert "Gates: GATE_Alpha_b1.md FAIL (accepted by the Operator: known flake).\n" in plan_of(w).message()


def test_promotion_message_is_the_template_with_and_without_records():
    text = promotion_message("b", "H", [("A", "s1"), ("B", None)], [("g1", "PASS"), ("g2", "FAIL")], "C", "t", "S", "P")
    assert text == (
        "promote: b's build-owned paths\n\n"
        "Build: b, HEAD H.\n"
        "Planned from: A s1, B not recorded.\n"
        "Gates: g1 PASS; g2 FAIL.\n"
        "Close packet: C.\n"
        "Threshold: t.\n"
        "Carried: S.\n"
        "\n"
        "Plan-Source: P\n"
        "Promoted-Build: b\n"
    )
    assert "Records: none.\n" in promotion_message("b", "H", [], [], "C", "t", "S", None, "none")
    assert "Records:" not in text


# ---- 5, 56: modes and links ---------------------------------------------------------------------


def test_an_executable_bit_and_a_link_travel_as_such(tmp_path):
    w = make_world(
        tmp_path,
        repo_files=MINI_REPO,
        build_files=MINI_BUILD,
        build_extra={"pkg/run.sh": "#!/bin/sh\n", "pkg/link": Link("mod.py")},
        build_modes={"pkg/run.sh": 0o755},
    )
    promote(w)
    listing = git(w.repo, "ls-files", "-s", "pkg").stdout
    assert any(line.startswith("100755") and line.endswith("pkg/run.sh") for line in listing.splitlines())
    assert any(line.startswith("120000") and line.endswith("pkg/link") for line in listing.splitlines())
    assert os.readlink(w.repo / "pkg/link") == "mod.py"
    assert os.access(w.repo / "pkg/run.sh", os.X_OK)


def test_a_file_that_differs_only_by_its_executable_bit_is_replaced(tmp_path):
    w = make_world(
        tmp_path,
        repo_files=MINI_REPO,
        build_files=MINI_BUILD,
        repo_modes={"pkg/mod.py": 0o755},
    )
    plan = plan_of(w)
    assert [f.path for f in plan.replaced] == ["pkg/mod.py"]
    assert plan.replaced[0].mode == 0o100644
    promote(w)
    assert "100644" in git(w.repo, "ls-files", "-s", "pkg/mod.py").stdout.split()[0]
    assert status(w.repo) == ""


def test_the_other_way_the_build_executable_and_the_repository_not_is_replaced(tmp_path):
    w = make_world(tmp_path, repo_files=MINI_REPO, build_files=MINI_BUILD, build_modes={"pkg/mod.py": 0o755})
    plan = plan_of(w)
    assert [(f.path, f.mode) for f in plan.replaced] == [("pkg/mod.py", 0o100755)]


def test_a_file_where_the_build_holds_a_link_is_replaced_and_lands_as_a_link(tmp_path):
    w = make_world(
        tmp_path,
        repo_files={**MINI_REPO, "pkg/l": "t"},
        build_files={**MINI_BUILD, "pkg/l": Link("t")},
    )
    plan = plan_of(w)
    assert [(f.path, f.mode, f.data) for f in plan.replaced] == [("pkg/l", 0o120000, b"t")]
    promote(w)
    assert git(w.repo, "ls-files", "-s", "pkg/l").stdout.startswith("120000")
    assert os.readlink(w.repo / "pkg/l") == "t"


def test_a_link_where_the_build_holds_a_file_is_replaced_and_lands_as_a_file(tmp_path):
    w = make_world(
        tmp_path,
        repo_files={**MINI_REPO, "pkg/l": Link("t")},
        build_files={**MINI_BUILD, "pkg/l": "t"},
    )
    assert [f.path for f in plan_of(w).replaced] == ["pkg/l"]
    promote(w)
    assert git(w.repo, "ls-files", "-s", "pkg/l").stdout.startswith("100644")
    assert not (w.repo / "pkg/l").is_symlink()


def test_a_link_equals_only_a_link_with_the_same_target_text(tmp_path):
    same = make_world(
        tmp_path / "a", repo_files={**MINI_REPO, "pkg/l": Link("t")}, build_files={**MINI_BUILD, "pkg/l": Link("t")}
    )
    assert plan_of(same).unchanged == ("pkg/l", "pkg/mod.py")
    other = make_world(
        tmp_path / "b", repo_files={**MINI_REPO, "pkg/l": Link("t")}, build_files={**MINI_BUILD, "pkg/l": Link("u")}
    )
    assert [f.path for f in plan_of(other).replaced] == ["pkg/l"]


# ---- 6: run state -------------------------------------------------------------------------------


def test_a_tracked_run_log_that_no_rule_classifies_is_neither_refused_nor_carried(tmp_path):
    w = make_world(tmp_path)
    assert git(w.build_dir, "ls-files", ".claude/run.jsonl").stdout.strip() == ".claude/run.jsonl"
    plan = plan_of(w)
    assert all(not f.path.startswith(".claude") for f in (*plan.added, *plan.replaced))
    promote(w)
    assert ".claude/run.jsonl" not in tree(w)


# ---- 7: nothing to carry ------------------------------------------------------------------------


def test_a_build_identical_to_the_repository_still_commits_and_stages_no_untracked_file(tmp_path):
    w = make_world(tmp_path, repo_files=MINI_REPO, build_files=MINI_REPO)
    (w.repo / "docs").mkdir()
    (w.repo / "docs/untracked.md").write_text("x")
    plan = plan_of(w)
    assert (plan.added, plan.replaced, plan.deleted) == ((), (), ())
    assert plan.records is not None and plan.records.summary() == "none"
    sha = apply_promotion(plan)
    assert git(w.repo, "diff", "--name-only", f"{sha}^", sha).stdout == ""
    assert git(w.repo, "log", "-1", "--format=%(trailers:key=Promoted-Build,valueonly)").stdout.strip() == w.build
    assert "Records: none.\n" in git(w.repo, "log", "-1", "--format=%B").stdout
    assert status(w.repo) == "?? docs/\n"


# ---- 8: the refusals ----------------------------------------------------------------------------


def test_refusal_2_no_source_record(tmp_path):
    w = make_world(tmp_path, source_root=False)
    refusal(w, "not a satellite build")


def test_refusal_2_another_source(tmp_path):
    w = make_world(tmp_path)
    (w.build_dir / ".ai/source_root").write_text("/another-satellite-x\n")
    refusal(w, "was built from /another-satellite-x")


def test_refusal_5_no_close_packet(tmp_path):
    refusal(make_world(tmp_path, close=False), "no Close-Packet: b1 commit")


def test_refusal_5_a_superseded_build(tmp_path):
    w = make_world(tmp_path, close=False)
    git(w.repo, "commit", "--allow-empty", "-m", "close", "-m", "Close-Packet: b1\nSuperseded-By: b2")
    refusal(w, "superseded by b2")


def test_refusal_4_another_branch(tmp_path):
    w = make_world(tmp_path)
    git(w.repo, "checkout", "-b", "feature")
    refusal(w, "is on feature, not its working branch main")


def test_refusal_4_a_modified_tracked_file(tmp_path):
    w = make_world(tmp_path)
    (w.repo / "README.md").write_text("changed\n")
    refusal(w, "is not clean:  M README.md")


def test_refusal_4_a_staged_new_file_under_a_repository_owned_path(tmp_path):
    w = make_world(tmp_path)
    (w.repo / "scripts").mkdir()
    (w.repo / "scripts/new.sh").write_text("x")
    git(w.repo, "add", "scripts/new.sh")
    refusal(w, "is not clean: A  scripts/new.sh")


def test_refusal_4_an_untracked_file_under_a_build_owned_path(tmp_path):
    w = make_world(tmp_path)
    (w.repo / "delta_console/loose.py").write_text("x")
    refusal(w, "untracked under build-owned paths: delta_console/loose.py")


def test_refusal_4_an_untracked_file_no_rule_classifies(tmp_path):
    w = make_world(tmp_path)
    (w.repo / "stray.txt").write_text("x")
    refusal(w, "untracked, and no rule of hard-assets.toml classifies: stray.txt")


def test_refusal_6_a_dirty_build(tmp_path):
    w = make_world(tmp_path)
    (w.build_dir / "delta_console/same.py").write_text("dirty\n")
    refusal(w, "uncommitted tracked changes")


def test_refusal_7_an_unclassified_path_in_the_build(tmp_path):
    w = make_world(tmp_path, build_extra={"weird.txt": "x"})
    refusal(w, "weird.txt (build)")


def test_refusal_7_an_unclassified_path_in_the_repository(tmp_path):
    w = make_world(tmp_path, repo_extra={"odd.txt": "x"})
    refusal(w, "odd.txt (repository)")


def test_refusal_4_names_each_tracked_entry_as_git_prints_it(tmp_path):
    w = make_world(tmp_path)
    (w.repo / "README.md").write_text("changed\n")
    git(w.repo, "add", "README.md")
    with pytest.raises(ValueError) as caught:
        plan_of(w)
    assert str(caught.value).endswith("is not clean: M  README.md")


# ---- 35: refusal 8 ------------------------------------------------------------------------------


def off_branch(w: World) -> str:
    git(w.repo, "checkout", "-b", "side")
    git(w.repo, "commit", "--allow-empty", "-m", "side commit")
    side = head(w.repo)
    git(w.repo, "checkout", "main")
    return side


def test_a_hand_edit_recording_a_commit_off_the_branch_is_refused_whole(tmp_path):
    w = make_world(tmp_path)
    side = off_branch(w)
    git(w.build_dir, "commit", "--allow-empty", "-m", "plan: edit the Alpha rows", "-m", f"Source-Commit: {side}")
    edit = head(w.build_dir)[:12]
    before = (head(w.repo), snapshot(w.repo))
    with pytest.raises(ValueError) as caught:
        plan_of(w)
    assert str(caught.value) == (
        f"the plan commit {edit} records Source-Commit: {side}, which is not an ancestor of {w.repo}'s HEAD"
    )
    assert (head(w.repo), snapshot(w.repo)) == before


def test_a_synthesis_commit_recording_a_commit_off_the_branch_names_its_stem(tmp_path):
    w = make_world(tmp_path, plans=())
    side = off_branch(w)
    git(w.build_dir, "commit", "--allow-empty", "-m", "plan: Alpha", "-m", f"Source-Commit: {side}")
    refusal(w, f"the plan commit Alpha records Source-Commit: {side}, which is not an ancestor of {w.repo}'s HEAD")


# ---- 42, plan source ----------------------------------------------------------------------------


def test_the_plan_source_is_read_from_the_builds_log_alone(tmp_path):
    w = make_world(tmp_path)
    git(w.repo, "commit", "--allow-empty", "-m", "later")
    later = head(w.repo)
    git(w.repo, "commit", "--allow-empty", "-m", "plan: edit the Alpha rows", "-m", f"Source-Commit: {later}")
    assert read_plan_source(w.repo, w.build_dir) == (w.base, "")
    plan = plan_of(w)
    assert plan.plan_source == w.base
    assert f"Plan-Source: {w.base}\n" in plan.message()
    assert later not in plan.message()


def test_a_hand_edit_moves_the_source_when_it_descends(tmp_path):
    w = make_world(tmp_path)
    git(w.repo, "commit", "--allow-empty", "-m", "later")
    later = head(w.repo)
    git(w.build_dir, "commit", "--allow-empty", "-m", "plan: Release, b1 plan review rows R1-R10", "-m", f"Source-Commit: {later}")
    assert read_plan_source(w.repo, w.build_dir) == (later, "")
    assert plan_of(w).plan_source == later


def test_a_hand_edit_that_does_not_descend_gives_no_source_and_says_why(tmp_path):
    w = make_world(tmp_path)
    git(w.repo, "commit", "--allow-empty", "-m", "later")
    later = head(w.repo)
    git(w.repo, "commit", "--allow-empty", "-m", "latest")
    git(w.build_dir, "commit", "--allow-empty", "-m", "plan: edit one", "-m", f"Source-Commit: {later}")
    git(w.build_dir, "commit", "--allow-empty", "-m", "plan: edit two", "-m", f"Source-Commit: {w.base}")
    edit = head(w.build_dir)[:12]
    source, why = read_plan_source(w.repo, w.build_dir)
    assert source is None
    assert why == (
        f"the hand-edit {edit} records Source-Commit: {w.base[:12]}, which does not descend from {later[:12]}"
    )


def test_plan_source_pure_cases():
    assert plan_source([]) == (None, "the build has no plan: commit")
    assert plan_source([("A", "s")]) == ("s", "")
    assert plan_source([("A", "s"), ("B", "s")]) == ("s", "")
    assert plan_source([("A", None), ("B", "s")]) == (None, "A records no Source-Commit")
    source, why = plan_source([("A", "s1"), ("B", "s2")])
    assert source is None and why.startswith("the plan commits read different commits (")
    calls = []

    def ancestor(older, newer):
        calls.append((older, newer))
        return True

    assert plan_source([("A", "s")], [("e1", "t1"), ("e2", None), ("e3", "t3")], ancestor) == ("t3", "")
    assert calls == [("s", "t1"), ("t1", "t3")]


# ---- 36: from a subdirectory --------------------------------------------------------------------


def test_run_from_a_subdirectory_with_no_repo_flag_reads_the_git_top_level(tmp_path, monkeypatch, capsys):
    w = make_world(tmp_path)
    (w.repo / "docs").mkdir()
    (w.repo / "docs/keep.md").write_text("x")
    git(w.repo, "add", "-A")
    git(w.repo, "commit", "-m", "docs")
    git(w.repo, "commit", "--allow-empty", "-m", "close again", "-m", "Close-Packet: b1")
    monkeypatch.chdir(w.repo / "docs")
    command = ["--framework-root", str(w.root), "promote", "satellite", "--build", w.build, "--dry-run"]
    assert main(command) == 0
    assert f"Repository: {w.repo}" in capsys.readouterr().out.splitlines()


# ---- 37, 49: literal rendering ------------------------------------------------------------------


def test_every_value_renders_literally(tmp_path, capsys):
    build = "b[abc]*[bold]x"
    w = make_world(
        tmp_path,
        build=build,
        repo_name="sat[abc]",
        manifest=manifest_text(header='threshold = "[bold]v1[/bold]"'),
        repo_files={**MINI_REPO, "pkg/[abc]*.md": "old\n"},
        build_files={**MINI_BUILD, "pkg/[abc]*.md": "new\n"},
    )
    assert main(argv(w, "--dry-run")) == 0
    lines = capsys.readouterr().out.splitlines()
    assert f"Build: {build}" in lines
    assert f"Repository: {w.repo}" in lines
    assert "Working branch: main" in lines
    assert "Threshold: [bold]v1[/bold] (the Operator's call)" in lines
    assert "replace pkg/[abc]*.md" in lines


def test_the_threshold_line_is_by_value(tmp_path, capsys):
    w = make_world(tmp_path)
    assert main(argv(w, "--dry-run")) == 0
    assert "Threshold: v1 (the Operator's call)" in capsys.readouterr().out.splitlines()


# ---- 39: refusal 9 ------------------------------------------------------------------------------

ALPHA_FILES = ["delta_console/a.py", "tests/test_a.py"]
LAYOUT_REPO = {
    "README.md": "readme\n",
    "delta_console/a.py": "def f(): pass\n",
    "tests/test_a.py": "t\n",
    "delta_console/b.py": "x = 1\n",
    ".ai/_directives/Alpha.contract.md": contract(ALPHA_FILES),
    ".ai/_directives/Beta.contract.md": contract(["delta_console/b.py"]),
}


def layout_world(tmp_path, **kw) -> World:
    kw.setdefault("repo_files", LAYOUT_REPO)
    kw.setdefault("build_files", {k: v for k, v in LAYOUT_REPO.items() if not k.startswith(".ai/")})
    return make_world(tmp_path, **kw)


def test_39a_an_unowned_file_is_refused_by_the_dry_run_and_by_the_plan(tmp_path, capsys):
    w = layout_world(tmp_path, build_extra={"delta_console/c.py": "c\n"})
    before = (head(w.repo), snapshot(w.repo))
    assert main(argv(w, "--dry-run")) == 2
    assert "delta_console/c.py" in capsys.readouterr().err
    refusal(w, "delta_console/c.py: no directive's §8.1 owns it")
    assert (head(w.repo), snapshot(w.repo)) == before


def test_39b_an_import_beta_does_not_list_is_refused(tmp_path):
    w = layout_world(tmp_path, build_extra={"delta_console/b.py": "from delta_console.a import f\n"})
    with pytest.raises(ValueError) as caught:
        plan_of(w)
    message = str(caught.value)
    assert "delta_console/b.py" in message and "delta_console.a" in message and " f " in message


def test_39c_the_same_import_listed_in_betas_8_2_promotes(tmp_path):
    repo = {**LAYOUT_REPO, ".ai/_directives/Beta.contract.md": contract(["delta_console/b.py"], ["from delta_console.a import f"])}
    w = layout_world(tmp_path, repo_files=repo, build_extra={"delta_console/b.py": "from delta_console.a import f\n"})
    sha = promote(w)
    assert (w.repo / "delta_console/b.py").read_text() == "from delta_console.a import f\n"
    assert head(w.repo) == sha


def test_39d_an_8_2_entry_committed_after_the_plan_source_does_not_admit_the_import(tmp_path):
    w = layout_world(tmp_path, build_extra={"delta_console/b.py": "from delta_console.a import f\n"})
    later = contract(["delta_console/b.py"], ["from delta_console.a import f"])
    (w.repo / ".ai/_directives/Beta.contract.md").write_text(later)
    git(w.repo, "add", "-A")
    git(w.repo, "commit", "-m", "admit the import")
    assert plan_source_is(w, w.base)
    with pytest.raises(ValueError, match="delta_console.a"):
        plan_of(w)


def plan_source_is(w: World, sha: str) -> bool:
    return read_plan_source(w.repo, w.build_dir)[0] == sha


def test_39e_directives_with_no_8_1_check_nothing(tmp_path):
    repo = {"README.md": "r\n", "delta_console/z.py": "z\n", ".ai/_directives/Alpha.contract.md": "no sections\n"}
    w = make_world(tmp_path, repo_files=repo, build_files={"delta_console/z.py": "z2\n", "delta_console/y.py": "y\n"})
    promote(w)
    assert (w.repo / "delta_console/y.py").exists()


def test_39f_ten_findings_show_eight_then_the_count_of_the_rest(tmp_path):
    extra = {f"delta_console/x{i}.py": "x\n" for i in range(10)}
    w = layout_world(tmp_path, build_extra=extra)
    with pytest.raises(ValueError) as caught:
        plan_of(w)
    findings = "; ".join(f"delta_console/x{i}.py: no directive's §8.1 owns it" for i in range(8))
    assert str(caught.value) == (
        f"the layout check fails for {w.build} against the directives at {w.base[:12]} "
        f"(10 finding(s)): {findings}; … 2 more"
    )
    assert "x8.py" not in str(caught.value) and "x9.py" not in str(caught.value)


def test_39g_with_no_plan_source_the_layout_is_read_at_head(tmp_path):
    w = layout_world(tmp_path, plans=(), build_extra={"delta_console/c.py": "c\n"})
    with pytest.raises(ValueError) as caught:
        plan_of(w)
    assert f"against the directives at {head(w.repo)[:12]}" in str(caught.value)


def test_the_layout_is_read_from_git_objects_never_the_working_tree(tmp_path):
    w = layout_world(tmp_path, build_extra={"delta_console/c.py": "c\n"})
    # A directive that would own c.py exists only as an untracked working-tree file.
    (w.repo / ".ai/_directives/Gamma.contract.md").write_text(contract(["delta_console/c.py"]))
    with pytest.raises(ValueError, match="delta_console/c.py"):
        plan_of(w)


# ---- 40: refusal 10 -----------------------------------------------------------------------------


def carried_world(tmp_path, *, edit=(), delete=()) -> World:
    build = {**MINI_BUILD, "pkg/c1.py": "c1\n", "pkg/c2.py": "c2\n"}
    repo = {**MINI_REPO, "pkg/c1.py": "c1\n", "pkg/c2.py": "c2\n"}
    w = make_world(tmp_path, repo_files=repo, build_files=build, plans=())
    listing = ""
    for rel in ("pkg/c1.py", "pkg/c2.py"):
        blob = git(w.build_dir, "hash-object", rel).stdout.strip()
        listing += f"{blob}  {rel}\n"
    (w.build_dir / ".ai/carried").write_text(listing)
    git(w.build_dir, "add", "-A")
    git(w.build_dir, "commit", "-m", "carried")
    for rel in edit:
        (w.build_dir / rel).write_text("edited\n")
        git(w.build_dir, "add", "-A")
        git(w.build_dir, "commit", "-m", f"edit {rel}")
    for rel in delete:
        (w.build_dir / rel).unlink()
        git(w.build_dir, "add", "-A")
        git(w.build_dir, "commit", "-m", f"delete {rel}")
    return w


def test_40a_a_carried_file_edited_after_the_seed_is_refused_by_both(tmp_path, capsys):
    w = carried_world(tmp_path, edit=["pkg/c1.py"])
    assert main(argv(w, "--dry-run")) == 2
    assert "carried path(s) changed in b1 since its seed: pkg/c1.py" in capsys.readouterr().err
    refusal(w, "carried path(s) changed in b1 since its seed: pkg/c1.py")


def test_40b_a_carried_file_deleted_is_missing(tmp_path):
    w = carried_world(tmp_path, delete=["pkg/c2.py"])
    refusal(w, "carried path(s) changed in b1 since its seed: pkg/c2.py (missing)")


def test_40c_both_unchanged_the_build_promotes(tmp_path):
    w = carried_world(tmp_path)
    assert head(w.repo) == w.close
    assert promote(w) == head(w.repo)


def test_40d_a_build_with_no_carried_listing_promotes(tmp_path):
    w = make_world(tmp_path)
    assert not (w.build_dir / ".ai/carried").exists()
    promote(w)


def test_54_several_changed_carried_paths_are_joined_by_a_comma(tmp_path):
    w = carried_world(tmp_path, edit=["pkg/c1.py", "pkg/c2.py"])
    with pytest.raises(ValueError) as caught:
        plan_of(w)
    assert str(caught.value) == "carried path(s) changed in b1 since its seed: pkg/c1.py, pkg/c2.py"


def test_refusal_10_runs_after_refusal_9_and_neither_runs_in_plan_carry_into(tmp_path):
    w = carried_world(tmp_path, edit=["pkg/c1.py"])
    (w.build_dir / "pkg/loose.py").write_text("x")
    git(w.build_dir, "add", "-A")
    git(w.build_dir, "commit", "-m", "more")
    plan = plan_carry_into(
        w.build, w.repo, w.build_dir, load_satellite_manifest(w.repo),
        [p for p in git(w.build_dir, "ls-files").stdout.split() if not p.startswith(".ai/m")],
        lambda path: satellite._read_build_file(w.build_dir, path),
    )
    assert plan.plan_source is None and plan.plan_source_why == "" and plan.records is None
    assert plan.planned_from == () and plan.gates == ()


# ---- 45, 46: ordering ---------------------------------------------------------------------------


def test_triage_orders_by_path_alone():
    plan = SatellitePromotion(
        build="b", repo=Path("/r"), build_dir=Path("/b"), manifest=satellite.SatelliteManifest((), "t"),
        build_head="h", close_packet="c", planned_from=(), plan_source=None, plan_source_why="",
        gates=(), untracked=(), records=None,
        added=(), replaced=(CarryFile("m", b"", 0o100644), CarryFile("a", b"", 0o100644)),
        deleted=("k", "b"), unchanged=(),
    )
    assert plan.triage() == ["replace a", "delete  b", "delete  k", "replace m"]
    assert plan.summary() == "0 added, 2 replaced, 2 deleted, 0 unchanged"


def test_gates_are_sorted_by_report_name_never_in_plan_order(tmp_path):
    reports = {
        ".ai/reports/GATE_Alpha_b1.md": "**Overall Result:** PASS\n",
        ".ai/reports/GATE_Beta_b1.md": "**Overall Result:** PASS\n",
    }
    w = make_world(tmp_path, plans=("Beta", "Alpha"), repo_extra=reports)
    plan = plan_of(w)
    assert list(plan.gates) == [("GATE_Alpha_b1.md", "PASS"), ("GATE_Beta_b1.md", "PASS")]
    assert [stem for stem, _ in plan.planned_from] == ["Beta", "Alpha"]
    assert "Gates: GATE_Alpha_b1.md PASS; GATE_Beta_b1.md PASS.\n" in plan.message()


def test_53_an_unaccepted_fail_reads_plain_fail(tmp_path):
    w = make_world(tmp_path, repo_extra={".ai/reports/GATE_Alpha_b1.md": "**Overall Result:** FAIL\n"})
    plan = plan_of(w)
    assert plan.gates == (("GATE_Alpha_b1.md", "FAIL"),)
    assert "Gates: GATE_Alpha_b1.md FAIL.\n" in plan.message()


# ---- 51, 52, 64, 65: refusals 4, 5, 6 -----------------------------------------------------------


def test_51_a_close_packet_naming_another_build_is_not_this_builds(tmp_path):
    refusal(make_world(tmp_path, close="other"), "no Close-Packet: b1 commit")


def test_52a_another_branch_and_no_close_packet_is_refusal_4s(tmp_path):
    w = make_world(tmp_path, close=False)
    git(w.repo, "checkout", "-b", "feature")
    with pytest.raises(ValueError) as caught:
        plan_of(w)
    assert "is on feature, not its working branch main" in str(caught.value)
    assert "Close-Packet" not in str(caught.value)


def test_52b_the_working_branch_comes_from_the_manifest(tmp_path):
    w = make_world(tmp_path, manifest=manifest_text(header='threshold = "v1"\nbranch = "trunk"'))
    refusal(w, "is on main, not its working branch trunk")


def test_52c_no_close_packet_and_an_unclassified_build_path_is_refusal_5s(tmp_path):
    w = make_world(tmp_path, close=False, build_extra={"weird.txt": "x"})
    with pytest.raises(ValueError) as caught:
        plan_of(w)
    assert "no Close-Packet: b1 commit" in str(caught.value)
    assert "weird.txt" not in str(caught.value)


def test_64_the_newest_close_packet_wins_over_an_older_superseded_one(tmp_path):
    w = make_world(tmp_path, close=False)
    git(w.repo, "commit", "--allow-empty", "-m", "old close", "-m", "Close-Packet: b1\nSuperseded-By: b2")
    git(w.repo, "commit", "--allow-empty", "-m", "new close", "-m", "Close-Packet: b1")
    newer = head(w.repo)
    plan = plan_of(w)
    assert plan.close_packet == newer
    assert promote(w) == head(w.repo)


def test_65_an_untracked_file_in_the_build_does_not_refuse(tmp_path):
    w = make_world(tmp_path)
    (w.build_dir / "scratch.txt").write_text("x")
    assert plan_of(w).build == "b1"


# ---- 55: empty directories ----------------------------------------------------------------------


def test_55_the_directories_a_deletion_leaves_empty_are_removed(tmp_path):
    w = make_world(
        tmp_path,
        repo_files={**MINI_REPO, "pkg/sub/deep/only.py": "x\n"},
        build_files=MINI_BUILD,
    )
    promote(w)
    assert not (w.repo / "pkg/sub").exists()
    assert (w.repo / "pkg").is_dir()
    assert "pkg/sub/deep/only.py" not in tree(w)


def test_a_directory_still_holding_another_file_is_kept(tmp_path):
    w = make_world(
        tmp_path,
        repo_files={**MINI_REPO, "pkg/sub/gone.py": "x\n", "pkg/sub/kept.py": "y\n"},
        build_files={**MINI_BUILD, "pkg/sub/kept.py": "y\n"},
    )
    promote(w)
    assert (w.repo / "pkg/sub/kept.py").exists() and not (w.repo / "pkg/sub/gone.py").exists()


# ---- 63: the git calls --------------------------------------------------------------------------


def test_63_the_touched_paths_are_staged_in_one_literal_call_then_committed(tmp_path, monkeypatch):
    w = make_world(tmp_path, repo_files=MINI_REPO, build_files={**MINI_BUILD, "pkg/[ab]x.py": "glob\n"})
    plan = plan_of(w)
    calls = []
    real = subprocess.run

    def spy(args, *a, **kw):
        if isinstance(args, list) and args[:1] == ["git"] and args[1] in ("add", "commit"):
            calls.append((args, kw.get("input")))
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", spy)
    apply_promotion(plan)
    assert [c[0] for c in calls] == [
        ["git", "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"],
        ["git", "commit", "--allow-empty", "-F", "-"],
    ]
    assert calls[0][1] == ":(literal)pkg/[ab]x.py"
    assert calls[1][1] == plan.message()


def test_63_with_no_touched_path_there_is_no_add_at_all(tmp_path, monkeypatch):
    w = make_world(tmp_path, repo_files=MINI_REPO, build_files=MINI_REPO)
    plan = plan_of(w)
    seen = []
    real = subprocess.run

    def spy(args, *a, **kw):
        seen.append(args)
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", spy)
    apply_promotion(plan)
    assert not [a for a in seen if a[:2] == ["git", "add"]]
    assert [a for a in seen if a[:2] == ["git", "commit"]] == [["git", "commit", "--allow-empty", "-F", "-"]]


# ---- 10: apply with nothing of the build or the console left -----------------------------------


class _Refuse(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == "delta_console" or name.startswith("delta_console."):
            raise ImportError(f"{name} must not be imported from apply_promotion on")
        return None


def test_10_apply_promotion_succeeds_with_the_build_deleted_and_no_console_module_loaded(tmp_path):
    w = make_world(tmp_path)
    plan = plan_of(w)
    shutil.rmtree(w.build_dir)
    saved = {k: v for k, v in sys.modules.items() if k == "delta_console" or k.startswith("delta_console.")}
    for name in saved:
        del sys.modules[name]
    finder = _Refuse()
    sys.meta_path.insert(0, finder)
    try:
        sha = apply_promotion(plan)
        assert not [k for k in sys.modules if k.startswith("delta_console")]
    finally:
        sys.meta_path.remove(finder)
        sys.modules.update(saved)
    assert head(w.repo) == sha
    assert (w.repo / "delta_console/new.py").read_text() == "new\n"


# ---- 80: the build's records --------------------------------------------------------------------

RECORD_BUILD = {
    **MINI_BUILD,
    ".ai/RETROSPECTIVE.md": "retro\n",
    ".ai/milestones/MILESTONE_1.md": "one\n",
    ".ai/milestones/MILESTONE_PLAN_Alpha.md": "plan\n",
    ".ai/milestones/sub/deep.md": "deep\n",
    ".ai/milestones/notes.txt": "notes\n",
}
RECORD_DIR = ".ai/reports/builds/b1"


def record_world(tmp_path, **kw) -> World:
    return make_world(tmp_path, repo_files=MINI_REPO, build_files=RECORD_BUILD, **kw)


def test_80a_the_records_are_the_milestones_and_the_retrospective(tmp_path):
    w = record_world(tmp_path)
    plan = plan_of(w)
    assert [f.path for f in plan.records.added] == [
        f"{RECORD_DIR}/MILESTONE_1.md",
        f"{RECORD_DIR}/MILESTONE_PLAN_Alpha.md",
        f"{RECORD_DIR}/RETROSPECTIVE.md",
    ]
    assert plan.records.directory == RECORD_DIR
    promote(w)
    assert [p for p in tree(w) if p.startswith(".ai/")] == [f"{RECORD_DIR}/{n}" for n in ("MILESTONE_1.md", "MILESTONE_PLAN_Alpha.md", "RETROSPECTIVE.md")]
    assert (w.repo / RECORD_DIR / "RETROSPECTIVE.md").read_bytes() == b"retro\n"
    assert (w.repo / RECORD_DIR / "MILESTONE_1.md").read_bytes() == b"one\n"
    assert f"Records: 3 file(s) under {RECORD_DIR}.\n" in git(w.repo, "log", "-1", "--format=%B").stdout


def test_80a_a_symlink_among_the_milestones_is_not_a_record(tmp_path):
    w = record_world(tmp_path, build_extra={".ai/milestones/LINK.md": Link("MILESTONE_1.md")})
    assert [f.path.rsplit("/", 1)[1] for f in plan_of(w).records.added] == [
        "MILESTONE_1.md", "MILESTONE_PLAN_Alpha.md", "RETROSPECTIVE.md"
    ]


def test_80b_a_published_rule_makes_the_records_not_private(tmp_path):
    published = """
[[rule]]
paths = [".ai/reports/builds/**"]
promote = "carry"
source = "parent"
publish = true
reason = "oops"
"""
    w = record_world(tmp_path, manifest=manifest_text(head_rules=published))
    refusal(w, f"would not stay private")
    with pytest.raises(ValueError) as caught:
        plan_of(w)
    assert (
        f"for {RECORD_DIR}/MILESTONE_1.md, {RECORD_DIR}/MILESTONE_PLAN_Alpha.md, "
        f"{RECORD_DIR}/RETROSPECTIVE.md is not"
    ) in str(caught.value)


def test_80f_records_no_rule_classifies_are_refused_at_plan_time(tmp_path):
    w = record_world(tmp_path, manifest=f'[satellite]\nthreshold = "v1"\n{RULE_AX}{RULE_REPO}{RULE_BUILD}')
    refusal(
        w,
        f"the records of b1 would not stay private: the first rule of hard-assets.toml for "
        f"{RECORD_DIR}/MILESTONE_1.md, {RECORD_DIR}/MILESTONE_PLAN_Alpha.md, "
        f"{RECORD_DIR}/RETROSPECTIVE.md is not promote = \"carry\", source = \"parent\", publish = false",
    )
    with pytest.raises(ValueError, match="would not stay private"):
        plan_records(w.build, w.repo, w.build_dir, load_satellite_manifest(w.repo))


def test_80c_other_bytes_at_every_record_path_are_named(tmp_path):
    w = record_world(
        tmp_path,
        repo_extra={f"{RECORD_DIR}/MILESTONE_1.md": "other\n", f"{RECORD_DIR}/RETROSPECTIVE.md": "other\n"},
    )
    with pytest.raises(ValueError) as caught:
        plan_of(w)
    assert (
        f"already holds other bytes at {RECORD_DIR}/MILESTONE_1.md, {RECORD_DIR}/RETROSPECTIVE.md: "
        "a build's records are never rewritten"
    ) in str(caught.value)


def test_80c_other_bytes_at_a_record_path_refuse(tmp_path):
    w = record_world(tmp_path, repo_extra={f"{RECORD_DIR}/MILESTONE_1.md": "other\n"})
    with pytest.raises(ValueError) as caught:
        plan_of(w)
    assert f"already holds other bytes at {RECORD_DIR}/MILESTONE_1.md" in str(caught.value)
    assert "RETROSPECTIVE" not in str(caught.value)


def test_80d_a_committed_record_is_unchanged_and_an_untracked_one_is_added(tmp_path):
    w = record_world(tmp_path, repo_extra={f"{RECORD_DIR}/MILESTONE_1.md": "one\n"})
    (w.repo / RECORD_DIR / "RETROSPECTIVE.md").write_text("retro\n")
    plan = plan_of(w)
    assert plan.records.unchanged == (f"{RECORD_DIR}/MILESTONE_1.md",)
    assert [f.path for f in plan.records.added] == [f"{RECORD_DIR}/MILESTONE_PLAN_Alpha.md", f"{RECORD_DIR}/RETROSPECTIVE.md"]
    assert f"{RECORD_DIR}/RETROSPECTIVE.md" not in plan.untracked
    assert f"Records: 2 file(s) under {RECORD_DIR}, 1 already there.\n" in plan.message()
    promote(w)
    assert status(w.repo) == ""


def test_records_summary_none_and_counts():
    empty = BuildRecords("b", Path("/r"), "d", (), ())
    assert empty.summary() == "none"
    assert BuildRecords("b", Path("/r"), "d", (), ("x",)).summary() == "0 file(s) under d, 1 already there"
    assert BuildRecords("b", Path("/r"), "d", (CarryFile("p", b"", 0o100644),), ()).summary() == "1 file(s) under d"


def test_a_record_destination_that_is_a_directory_conflicts(tmp_path):
    w = record_world(tmp_path)
    (w.repo / RECORD_DIR / "RETROSPECTIVE.md").mkdir(parents=True)
    (w.repo / RECORD_DIR / "RETROSPECTIVE.md" / "x").write_text("x")
    with pytest.raises(ValueError, match="already holds other bytes"):
        plan_records(w.build, w.repo, w.build_dir, load_satellite_manifest(w.repo))


# ---- misc ---------------------------------------------------------------------------------------


def test_parse_arguments_takes_yes_in_both_spellings():
    base = ["--framework-root", "/x", "promote", "satellite", "--build", "b"]
    assert parse_arguments([*base, "--yes"]).yes is True
    assert parse_arguments([*base, "-y"]).yes is True
    assert parse_arguments(base).yes is False


def test_the_module_imports_no_rich():
    source = Path(satellite.__file__).read_text()
    assert "import rich" not in source and "from rich" not in source


# ======================================================================================================
# M17: promote release, the claims list and the docs release (§4.3)
# ======================================================================================================

from delta_console.satellite import (  # noqa: E402
    CLAIM_HOME,
    CLAIM_PATH,
    CLAIM_TAG,
    DOCS_ADDED,
    DOCS_CHANGED,
    DOCS_DELETED,
    Claim,
    DocsChange,
    DocsRelease,
    Release,
    apply_docs_release,
    apply_release,
    claim_tokens,
    plan_docs_release,
    plan_release,
)


def _rule(paths, *, promote_="carry", source="parent", publish="true", extra=""):
    return (
        f"[[rule]]\npaths = {paths}\npromote = \"{promote_}\"\nsource = \"{source}\"\n"
        f"publish = {publish}\n{extra}reason = \"r\"\n\n"
    )


def rel_manifest(*, header="", first="", private='[".ai/reports/**", ".ai/source_root", ".ai/carried", "private/**", "docs/**"]'):
    return (
        f'[satellite]\nthreshold = "v1"\n{header}\n\n'
        + first
        + _rule(private, publish="false")
        + _rule('["README.md", "hard-assets.toml", "LICENSE", "keep.txt", "pages/**", "pyproject.toml"]')
        + _rule('["delta_console/**"]', promote_="drop", source="build")
    )


REL_MANIFEST = rel_manifest()
REL_REPO = {
    "README.md": "readme\n",
    "LICENSE": "mit v1\n",
    "keep.txt": "keep\n",
    "docs/x.md": "x\n",
    "private/secret.txt": "secret\n",
}
REL_BUILD = {"delta_console/mod.py": "mod\n"}


def commit_files(repo: Path, files: dict, message: str = "change", delete=()) -> str:
    put(repo, files)
    for rel in delete:
        git(repo, "rm", "-q", "-f", rel)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return head(repo)


def rel_world(tmp_path, *, manifest=REL_MANIFEST, repo_files=None, build_files=None, **kw) -> World:
    w = make_world(
        tmp_path,
        manifest=manifest,
        repo_files=dict(REL_REPO) if repo_files is None else repo_files,
        build_files=dict(REL_BUILD) if build_files is None else build_files,
        **kw,
    )
    w.p = promote(w)
    return w


def refs(w: World) -> str:
    return git(w.repo, "for-each-ref").stdout


def tags(w: World) -> list[str]:
    return git(w.repo, "tag", "-l").stdout.split()


def blobs(repo: Path, rev: str) -> dict[str, str]:
    out = git(repo, "ls-tree", "-r", "-z", rev).stdout
    result = {}
    for record in out.split("\0"):
        meta, _, path = record.partition("\t")
        if path:
            result[path] = meta.split()[2]
    return result


def trailer(repo: Path, rev: str, key: str) -> str:
    return git(repo, "log", "-1", f"--format=%(trailers:key={key},valueonly)", rev).stdout.strip()


def release_it(w: World, tag: str, commit: str | None = None) -> str:
    return apply_release(plan_release(w.repo, tag, commit=commit))


def refused(w: World, match: str, *args, **kw) -> str:
    """`plan_release` refuses with `match` in its message, and nothing moves."""
    before = (refs(w), head(w.repo), status(w.repo))
    with pytest.raises(ValueError) as caught:
        plan_release(w.repo, *args, **kw)
    assert match in str(caught.value)
    assert (refs(w), head(w.repo), status(w.repo)) == before
    return str(caught.value)


def side_commit(w: World, name: str = "side") -> str:
    git(w.repo, "checkout", "-q", "-b", name)
    sha = commit_files(w.repo, {f"{name}.txt": "side\n"}, name)
    git(w.repo, "checkout", "-q", "main")
    return sha


# ---- the small pieces ---------------------------------------------------------------------------


def test_the_claim_kinds_are_the_constants_by_value_and_defined_once():
    assert CLAIM_PATH == "unpublished path"
    assert CLAIM_TAG == "tag not on the release branch"
    assert CLAIM_HOME == "home path"
    assert satellite._DEFAULT_CLAIMS == ("README.md",)
    text = Path(satellite.__file__).read_text()
    for name in ("CLAIM_PATH", "CLAIM_TAG", "CLAIM_HOME", "_DEFAULT_CLAIMS"):
        assert len(re.findall(rf"^{name} = ", text, re.M)) == 1


def test_a_claim_renders_file_line_token_and_kind():
    assert Claim("README.md", 3, "docs/x.md", CLAIM_PATH).render() == "README.md:3: docs/x.md (unpublished path)"
    with pytest.raises(Exception):
        Claim("a", 1, "b", "c").file = "z"


def test_claims_summary_counts_or_says_none():
    base = dict(repo=Path("."), tag="t", branch="main", release="release", commit="c" * 40, promotion="p" * 40, build="b", entries=[], tip=None)
    assert Release(**base).claims_summary() == "no references outside the published tree"
    claims = [Claim("a", 1, "b", CLAIM_PATH)] * 2
    assert Release(**base, claims=claims).claims_summary() == "2 reference(s) outside the published tree"


def test_the_release_message_is_the_template_with_and_without_a_plan_source():
    base = dict(repo=Path("."), tag="v1", branch="main", release="release", commit="c" * 40, promotion="p" * 40, build="b1", entries=[], tip=None)
    assert Release(**base).message() == (
        f"release: v1\n\nThe promotion of b1, released from {'c' * 12}.\n\n"
        f"Promotion-Commit: {'p' * 40}\nRelease-Source: {'c' * 40}\n"
    )
    with_plan = Release(**base, plan_source="s" * 40).message()
    assert with_plan.endswith(f"Release-Source: {'c' * 40}\nPlan-Source: {'s' * 40}\n")


def test_a_docs_change_renders_counts_or_binary_and_the_docs_message_is_the_template():
    assert DocsChange("a.md", DOCS_CHANGED, 2, 1).render() == "changed a.md (+2 -1)"
    assert DocsChange("a.svg", DOCS_ADDED, 1, 0).render() == "added a.svg (+1 -0)"
    assert DocsChange("a.png", DOCS_DELETED).render() == "deleted a.png (binary)"
    plan = DocsRelease(Path("."), "main", "release", "c" * 40, "t" * 40, [], [])
    assert plan.held == [] and plan.claims_unread == []
    assert plan.message() == (
        f"release: the docs of {'c' * 12}\n\nThe docs paths of {'c' * 12} on {'t' * 12}; no tag.\n\n"
        f"Docs-Source: {'c' * 40}\n"
    )


@pytest.mark.parametrize(
    "line, expected",
    [
        ("see `docs/x.md` now", ["docs/x.md"]),
        ("`a b/ ./c`", ["a", "b", "c"]),
        ("`./docs/`", ["docs"]),
        ("[t](./docs/x.md#frag)", ["docs/x.md"]),
        ("[t](./././docs/x.md \"title\")", ["docs/x.md"]),
        ("[x]: ./docs/x.md", ["docs/x.md"]),
        ("[t](https://example.com/a) and `http://x/y` and [m](mailto:a@b)", []),
        ("[t](#section) `#top`", []),
        ("docs/x.md in plain prose", []),
        ("# docs/x.md", []),
        ("`a` and `a` and [t](a)", ["a"]),
        ("`./`", []),
    ],
)
def test_claim_tokens(line, expected):
    assert claim_tokens(line) == expected


# ---- 11, 12: the first release and the second ---------------------------------------------------


def test_11_the_first_release_is_a_root_commit_of_the_published_paths_and_touches_nothing(tmp_path):
    w = rel_world(tmp_path)
    before = (head(w.repo), status(w.repo), git(w.repo, "ls-files", "-s").stdout)
    plan = plan_release(w.repo, "v1")
    sha = apply_release(plan)
    assert (head(w.repo), status(w.repo), git(w.repo, "ls-files", "-s").stdout) == before
    assert git(w.repo, "rev-parse", "refs/heads/release").stdout.strip() == sha
    assert git(w.repo, "rev-list", "--parents", "-n1", sha).stdout.split() == [sha]
    published = sorted(git(w.repo, "ls-tree", "-r", "--name-only", sha).stdout.split())
    assert published == ["LICENSE", "README.md", "delta_console/mod.py", "hard-assets.toml", "keep.txt"]
    assert trailer(w.repo, sha, "Promotion-Commit") == w.p
    assert trailer(w.repo, sha, "Release-Source") == w.p
    assert trailer(w.repo, sha, "Plan-Source") == w.base  # the promotion read a plan commit
    assert git(w.repo, "cat-file", "-t", "v1").stdout.strip() == "tag"
    assert git(w.repo, "rev-parse", "v1^{commit}").stdout.strip() == sha
    assert plan.build == "b1" and plan.promotion == w.p and plan.commit == w.p and plan.tip is None


def test_11_a_carry_commit_layout_is_found_as_the_promotion_naming_its_build(tmp_path):
    w = make_world(tmp_path, manifest=REL_MANIFEST, repo_files=dict(REL_REPO), build_files=dict(REL_BUILD))
    git(
        w.repo, "commit", "--allow-empty", "-m", "carry: b-1 into the parent", "-m", "3 carried, 1 parent wins",
        "-m", "Parent wins (overwrote the build's copy):\n- LICENSE", "-m", "Promoted-Build: b-1",
    )
    carry = head(w.repo)
    plan = plan_release(w.repo, "v1")
    assert (plan.promotion, plan.build) == (carry, "b-1")


def test_the_promotion_is_found_by_its_trailer_never_by_its_subject(tmp_path):
    w = make_world(tmp_path, manifest=REL_MANIFEST, repo_files=dict(REL_REPO), build_files=dict(REL_BUILD))
    git(w.repo, "commit", "--allow-empty", "-m", "Promoted-Build: b1")
    refused(w, "no promotion behind", "v1")


def test_12_a_repository_owned_change_after_the_promotion_is_released_under_a_second_tag(tmp_path):
    w = rel_world(tmp_path)
    first = release_it(w, "v1")
    c = commit_files(w.repo, {"LICENSE": "mit v2\n"})
    second = release_it(w, "v2")
    assert git(w.repo, "rev-parse", f"{second}^").stdout.strip() == first
    assert git(w.repo, "show", f"{second}:LICENSE").stdout == "mit v2\n"
    assert trailer(w.repo, second, "Promotion-Commit") == w.p
    assert trailer(w.repo, second, "Release-Source") == c
    assert git(w.repo, "rev-parse", "v2^{commit}").stdout.strip() == second


# ---- 13: build-owned changes ---------------------------------------------------------------------


def _build_change(w):
    return commit_files(w.repo, {"delta_console/mod.py": "edited\n", "LICENSE": "beside\n"})


def test_13a_a_build_owned_change_after_the_promotion_is_refused_naming_the_path(tmp_path):
    w = rel_world(tmp_path)
    _build_change(w)
    message = refused(w, "build-owned path(s) changed since the promotion", "v1")
    assert f"{w.p} (b1): delta_console/mod.py" in message
    assert "LICENSE" not in message


def test_13b_a_later_manifest_that_reclassifies_the_path_as_repository_owned_does_not_help(tmp_path):
    w = rel_world(tmp_path)
    manifest = REL_MANIFEST.replace(
        'promote = "drop"\nsource = "build"', 'promote = "carry"\nsource = "parent"'
    )
    assert manifest != REL_MANIFEST
    commit_files(w.repo, {"hard-assets.toml": manifest, "delta_console/mod.py": "edited\n", "LICENSE": "beside\n"})
    message = refused(w, "delta_console/mod.py", "v1")
    assert "LICENSE" not in message


def test_13c_a_later_manifest_that_makes_a_repository_path_build_owned_refuses_it(tmp_path):
    w = rel_world(tmp_path)
    manifest = REL_MANIFEST + _rule('["docs/**"]', promote_="drop", source="build")
    manifest = manifest.replace(_rule('[".ai/reports/**", ".ai/source_root", ".ai/carried", "private/**", "docs/**"]', publish="false"),
                                _rule('[".ai/reports/**", ".ai/source_root", ".ai/carried", "private/**"]', publish="false"))
    commit_files(w.repo, {"hard-assets.toml": manifest, "docs/x.md": "edited\n", "LICENSE": "beside\n"})
    message = refused(w, "docs/x.md", "v1")
    assert "LICENSE" not in message


def test_a_renamed_build_owned_path_is_checked_on_both_paths(tmp_path):
    w = rel_world(tmp_path)
    git(w.repo, "mv", "delta_console/mod.py", "keep2.txt")
    git(w.repo, "commit", "-q", "-m", "rename out")
    message = refused(w, "build-owned path(s) changed", "v1")
    assert "delta_console/mod.py" in message


# ---- 14, 15: ordering and the other refusals ------------------------------------------------------


def test_14_releasing_the_promotion_after_a_later_release_is_refused(tmp_path):
    w = rel_world(tmp_path)
    c = commit_files(w.repo, {"LICENSE": "mit v2\n"})
    release_it(w, "v1", commit=c)
    refused(w, "a release only moves forward", "v2", commit=w.p)


def test_14_a_release_whose_only_change_is_an_unpublished_path_has_nothing_to_release(tmp_path):
    w = rel_world(tmp_path)
    release_it(w, "v1")
    commit_files(w.repo, {"docs/x.md": "changed\n", "private/secret.txt": "changed\n"})
    refused(w, "nothing to release", "v2")


def test_15_no_promotion(tmp_path):
    w = make_world(tmp_path, manifest=REL_MANIFEST, repo_files=dict(REL_REPO), build_files=dict(REL_BUILD))
    refused(w, "no promotion behind", "v1")


def test_15_a_commit_off_the_working_branch(tmp_path):
    w = rel_world(tmp_path)
    side = side_commit(w)
    refused(w, "is not on the working branch main", "v1", commit=side)


def test_15_a_commit_that_does_not_resolve(tmp_path):
    w = rel_world(tmp_path)
    refused(w, "is not a commit", "v1", commit="no-such-rev")


def test_15_an_already_released_commit(tmp_path):
    w = rel_world(tmp_path)
    c = commit_files(w.repo, {"LICENSE": "mit v2\n"})
    release_it(w, "v1", commit=w.p)
    release_it(w, "v2", commit=c)
    refused(w, "is already released", "v3", commit=w.p)


def test_15_an_existing_tag(tmp_path):
    w = rel_world(tmp_path)
    git(w.repo, "tag", "v1", w.p)
    refused(w, "already exists", "v1")


@pytest.mark.parametrize("tag", ["-v1", "a b", "v1..2", "v1~"])
def test_15_a_tag_git_refuses_as_a_name(tmp_path, tag):
    w = rel_world(tmp_path)
    refused(w, "is not a valid tag name", tag)


def test_15_a_promotion_trailer_only_on_a_merged_side_branch(tmp_path):
    w = make_world(tmp_path, manifest=REL_MANIFEST, repo_files=dict(REL_REPO), build_files=dict(REL_BUILD))
    git(w.repo, "checkout", "-q", "-b", "side")
    git(w.repo, "commit", "-q", "--allow-empty", "-m", "promote: b1", "-m", "Promoted-Build: b1")
    git(w.repo, "checkout", "-q", "main")
    git(w.repo, "merge", "-q", "--no-ff", "side", "-m", "merge side")
    refused(w, "no promotion behind", "v1")


def test_15_the_release_branch_checked_out(tmp_path):
    w = rel_world(tmp_path)
    release_it(w, "v1")
    git(w.repo, "checkout", "-q", "release")
    refused(w, "has release checked out", "v2")


def test_15_the_release_branch_checked_out_in_another_worktree(tmp_path):
    w = rel_world(tmp_path)
    release_it(w, "v1")
    git(w.repo, "worktree", "add", "-q", str(tmp_path / "wt"), "release")
    refused(w, "has release checked out", "v2")


def test_15_a_release_tip_made_by_hand_is_refused(tmp_path):
    w = rel_world(tmp_path)
    git(w.repo, "branch", "release", w.p)
    refused(w, "carries no Release-Source or Docs-Source: it was not made by promote release", "v1")


def test_an_unclassified_path_at_the_commit_is_refused(tmp_path):
    w = rel_world(tmp_path)
    commit_files(w.repo, {"stray.bin": "x\n"})
    refused(w, "stray.bin", "v1")


# ---- 16: dry run, no framework root, races, detached HEAD, tag failure ------------------------------


def test_16a_planning_writes_no_ref(tmp_path):
    w = rel_world(tmp_path)
    before = (refs(w), head(w.repo), status(w.repo))
    plan_release(w.repo, "v1")
    assert (refs(w), head(w.repo), status(w.repo)) == before and tags(w) == []


def test_16c_a_release_branch_made_after_the_plan_stops_the_first_apply(tmp_path):
    w = rel_world(tmp_path)
    plan = plan_release(w.repo, "v1")
    git(w.repo, "branch", "release", w.p)
    with pytest.raises(ValueError):
        apply_release(plan)
    assert git(w.repo, "rev-parse", "refs/heads/release").stdout.strip() == w.p
    assert tags(w) == []


def test_16d_a_release_branch_moved_after_the_plan_stops_a_later_apply(tmp_path):
    w = rel_world(tmp_path)
    release_it(w, "v1")
    commit_files(w.repo, {"LICENSE": "mit v2\n"})
    plan = plan_release(w.repo, "v2")
    git(w.repo, "branch", "-f", "release", w.p)
    with pytest.raises(ValueError):
        apply_release(plan)
    assert git(w.repo, "rev-parse", "refs/heads/release").stdout.strip() == w.p
    assert tags(w) == ["v1"]


def test_16e_a_detached_head_at_the_promotion_releases_the_working_branch_tip(tmp_path):
    w = rel_world(tmp_path)
    c = commit_files(w.repo, {"LICENSE": "mit v2\n"})
    git(w.repo, "checkout", "-q", "--detach", w.p)
    sha = release_it(w, "v1")
    assert trailer(w.repo, sha, "Release-Source") == c
    assert git(w.repo, "show", f"{sha}:LICENSE").stdout == "mit v2\n"
    assert head(w.repo) == w.p


def test_16f_a_tag_made_after_the_plan_rolls_a_first_release_back(tmp_path):
    w = rel_world(tmp_path)
    plan = plan_release(w.repo, "v1")
    git(w.repo, "tag", "v1", w.p)
    with pytest.raises(ValueError) as caught:
        apply_release(plan)
    assert str(caught.value).startswith("tag v1 failed; refs/heads/release removed: ")
    assert git(w.repo, "rev-parse", "--verify", "--quiet", "refs/heads/release", check=False).returncode != 0
    assert git(w.repo, "rev-parse", "v1").stdout.strip() == w.p
    git(w.repo, "tag", "-d", "v1")
    sha = release_it(w, "v1")
    assert git(w.repo, "rev-parse", "release").stdout.strip() == sha


def test_16g_a_tag_made_after_the_plan_moves_a_later_release_back(tmp_path):
    w = rel_world(tmp_path)
    first = release_it(w, "v1")
    commit_files(w.repo, {"LICENSE": "mit v2\n"})
    plan = plan_release(w.repo, "v2")
    git(w.repo, "tag", "v2", w.p)
    with pytest.raises(ValueError) as caught:
        apply_release(plan)
    assert str(caught.value).startswith(f"tag v2 failed; refs/heads/release moved back to {first[:12]}: ")
    assert git(w.repo, "rev-parse", "release").stdout.strip() == first
    git(w.repo, "tag", "-d", "v2")
    sha = release_it(w, "v2")
    assert git(w.repo, "rev-parse", f"{sha}^").stdout.strip() == first


# ---- 18: a release already pushed ------------------------------------------------------------------


def bare_remote(w: World, tmp_path, name="origin") -> Path:
    bare = tmp_path / f"{name}.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(w.repo, "remote", "add", name, str(bare))
    return bare


def push_and_forget(w: World, tmp_path, *, to="release"):
    bare_remote(w, tmp_path)
    git(w.repo, "push", "-q", "origin", f"release:{to}")
    git(w.repo, "push", "-q", "origin", "v1")
    git(w.repo, "branch", "-D", "release")
    git(w.repo, "tag", "-d", "v1")


def test_18a_a_pushed_release_with_no_local_branch_is_refused_naming_the_ref_and_the_fix(tmp_path):
    w = rel_world(tmp_path)
    sha = release_it(w, "v1")
    push_and_forget(w, tmp_path)
    ref = "refs/remotes/origin/release"
    assert git(w.repo, "rev-parse", ref).stdout.strip() == sha
    message = refused(w, ref, "v1")
    assert f"{ref} is at {sha}" in message
    assert f"git branch release {ref}" in message


def test_18b_the_branch_restored_from_the_ref_releases_the_fix_as_the_pushed_releases_child(tmp_path):
    w = rel_world(tmp_path)
    sha = release_it(w, "v1")
    push_and_forget(w, tmp_path)
    git(w.repo, "branch", "release", "refs/remotes/origin/release")
    commit_files(w.repo, {"LICENSE": "mit v2\n"})
    fixed = release_it(w, "v2")
    assert git(w.repo, "rev-parse", f"{fixed}^").stdout.strip() == sha


def test_18c_the_ref_checked_is_the_published_branch(tmp_path):
    w = rel_world(tmp_path, manifest=rel_manifest(header='published_branch = "main"'))
    release_it(w, "v1")
    push_and_forget(w, tmp_path, to="main")
    refused(w, "refs/remotes/origin/main", "v1")


def test_18d_a_backup_remote_holding_the_working_branch_does_not_block_the_first_release(tmp_path):
    w = rel_world(tmp_path, manifest=rel_manifest(header='published_branch = "main"'))
    bare_remote(w, tmp_path, "backup")
    git(w.repo, "push", "-q", "backup", "main")
    assert git(w.repo, "rev-parse", "refs/remotes/backup/main").stdout.strip() == head(w.repo)
    release_it(w, "v1")
    assert tags(w) == ["v1"]


# ---- 59, 60: a bad plan source, an awkward path -----------------------------------------------------


def promotion_with(w: World, *trailers: str) -> str:
    git(w.repo, "commit", "-q", "--allow-empty", "-m", "promote: b1", "-m", "\n".join([*trailers, "Promoted-Build: b1"]))
    return head(w.repo)


def test_59_a_plan_source_naming_no_commit_is_refused_whole(tmp_path):
    w = make_world(tmp_path, manifest=REL_MANIFEST, repo_files=dict(REL_REPO), build_files=dict(REL_BUILD))
    bogus = "ab" * 20
    p = promotion_with(w, f"Plan-Source: {bogus}")
    message = refused(w, "", "v1")
    assert message == (
        f"the promotion {p[:12]} records Plan-Source: {bogus}, which is not an ancestor of it: "
        "its directives cannot be published"
    )


def test_60_a_path_with_a_space_and_a_non_ascii_character_is_released_as_committed(tmp_path):
    files = {**REL_REPO, "pages/a bé.md": "bytes é\n"}
    w = rel_world(tmp_path, repo_files=files)
    sha = release_it(w, "v1")
    names = git(w.repo, "ls-tree", "-r", "-z", "--name-only", sha).stdout.split("\0")
    assert "pages/a bé.md" in names
    assert git(w.repo, "show", f"{sha}:pages/a bé.md").stdout == "bytes é\n"
    assert blobs(w.repo, sha)["pages/a bé.md"] == blobs(w.repo, w.p)["pages/a bé.md"]


# ---- 79: the tag against the version ----------------------------------------------------------------


def version_world(tmp_path, pyproject: str | None):
    files = dict(REL_REPO)
    if pyproject is not None:
        files["pyproject.toml"] = pyproject
    return rel_world(tmp_path, repo_files=files)


def test_79_a_tag_that_contradicts_the_version_is_refused(tmp_path):
    w = version_world(tmp_path, '[project]\nname = "x"\nversion = "0.2.0"\n')
    message = refused(w, "the tag v0.3.0 releases version 0.3.0", "v0.3.0")
    assert "[project].version = '0.2.0': bump one of them" in message


def test_79_a_matching_version_is_planned_with_and_without_the_v(tmp_path):
    w = version_world(tmp_path, '[project]\nname = "x"\nversion = "0.3.0"\n')
    assert plan_release(w.repo, "0.3.0").tag == "0.3.0"
    release_it(w, "v0.3.0")
    assert tags(w) == ["v0.3.0"]


def test_79_no_pyproject_is_not_checked(tmp_path):
    w = version_world(tmp_path, None)
    assert plan_release(w.repo, "v9.9.9").tag == "v9.9.9"


def test_79_a_poetry_only_version_is_not_checked(tmp_path):
    w = version_world(tmp_path, '[tool.poetry]\nname = "x"\nversion = "0.2.0"\n')
    assert plan_release(w.repo, "v9.9.9").tag == "v9.9.9"


def test_79_the_version_is_read_from_the_commit_never_the_working_tree(tmp_path):
    w = version_world(tmp_path, '[project]\nname = "x"\nversion = "0.3.0"\n')
    (w.repo / "pyproject.toml").write_text('[project]\nversion = "9.0.0"\n')
    assert plan_release(w.repo, "v0.3.0").tag == "v0.3.0"


def test_79_an_invalid_pyproject_is_refused_naming_the_file(tmp_path):
    w = version_world(tmp_path, "[project\n")
    refused(w, "pyproject.toml at", "v1")


# ---- 17: the claims list ------------------------------------------------------------------------------

CLAIMS_MANIFEST = rel_manifest(first=_rule('["mixed/pub.md"]') + _rule('["mixed/**"]', publish="false"))


def claim_world(tmp_path, readme: str, **kw):
    files = {**REL_REPO, "README.md": readme, "mixed/pub.md": "p\n", "mixed/priv.md": "q\n", "pages/p.md": "p\n"}
    return rel_world(tmp_path, manifest=kw.pop("manifest", CLAIMS_MANIFEST), repo_files=files, **kw)


def test_17_paths_in_spans_links_and_definitions_are_listed_and_published_ones_are_not(tmp_path):
    readme = "\n".join(
        [
            "see `docs/x.md` here",  # 1
            "the dir `./private/` there",  # 2
            "[link](./docs/x.md#frag) done",  # 3
            "[ref]: ./docs/x.md",  # 4
            "`keep.txt` and `pages/p.md` are published",  # 5
            "`mixed/` holds a published file",  # 6
            "`mixed/priv.md` is not",  # 7
            "docs/x.md in plain prose",  # 8
            "[web](https://example.com/docs/x.md)",  # 9
            "",
        ]
    )
    w = claim_world(tmp_path, readme)
    plan = plan_release(w.repo, "v1")
    assert [claim.render() for claim in plan.claims] == [
        "README.md:1: docs/x.md (unpublished path)",
        "README.md:2: private (unpublished path)",
        "README.md:3: docs/x.md (unpublished path)",
        "README.md:4: docs/x.md (unpublished path)",
        "README.md:7: mixed/priv.md (unpublished path)",
    ]
    assert plan.claims_unread == []
    assert plan.claims_summary() == "5 reference(s) outside the published tree"
    release_it(w, "v1")  # a claim never refuses
    assert tags(w) == ["v1"]


def test_17_a_clean_readme_lists_nothing(tmp_path):
    w = claim_world(tmp_path, "`keep.txt` is here\n")
    plan = plan_release(w.repo, "v1")
    assert plan.claims == [] and plan.claims_summary() == "no references outside the published tree"


def test_17_a_tag_on_the_working_branch_only_is_listed_lightweight_or_annotated_and_an_earlier_release_is_not(tmp_path):
    w = claim_world(tmp_path, "`keep.txt`\n")
    release_it(w, "v1")
    commit_files(w.repo, {"README.md": "`wip`\n`ann`\n`v1`\n`keep.txt`\n"})
    git(w.repo, "tag", "wip")
    git(w.repo, "tag", "-a", "ann", "-m", "ann")
    plan = plan_release(w.repo, "v2")
    assert [claim.render() for claim in plan.claims] == [
        "README.md:1: wip (tag not on the release branch)",
        "README.md:2: ann (tag not on the release branch)",
    ]


def test_17_with_no_release_tip_every_existing_tag_is_listed(tmp_path):
    w = claim_world(tmp_path, "`older`\n")
    git(w.repo, "tag", "older", w.base)
    plan = plan_release(w.repo, "v1")
    assert [claim.kind for claim in plan.claims] == [CLAIM_TAG]


def test_17_a_path_under_the_home_is_listed_from_anywhere_in_a_line(tmp_path, monkeypatch):
    home = str(tmp_path / "homedir")
    monkeypatch.setenv("HOME", home)
    readme = "\n".join(
        [
            f"run it at {home}/proj/x.md, then stop",  # 1
            f"(see {home}/a/b)",  # 2
            f"sibling {home}2/y and {home}-z/w",  # 3
            "a ~/z path and /Users/<you>/proj",  # 4
            f"`{home}/in/span`",  # 5
            "",
        ]
    )
    w = claim_world(tmp_path, readme)
    plan = plan_release(w.repo, "v1")
    assert [claim.render() for claim in plan.claims] == [
        f"README.md:1: {home}/proj/x.md (home path)",
        f"README.md:2: {home}/a/b (home path)",
        f"README.md:5: {home}/in/span (home path)",
    ]


def test_17_a_home_path_is_listed_where_it_stands_in_its_line(tmp_path, monkeypatch):
    home = str(tmp_path / "homedir")
    monkeypatch.setenv("HOME", home)
    w = claim_world(tmp_path, f"{home}/first, then `older` and {home}/last\n")
    git(w.repo, "tag", "older", w.base)
    plan = plan_release(w.repo, "v1")
    assert [claim.render() for claim in plan.claims] == [
        f"README.md:1: {home}/first (home path)",
        "README.md:1: older (tag not on the release branch)",
        f"README.md:1: {home}/last (home path)",
    ]


def test_17_a_default_readme_absent_from_the_commit_is_one_unread_line_and_no_claim(tmp_path):
    files = {k: v for k, v in REL_REPO.items() if k != "README.md"}
    w = rel_world(tmp_path, repo_files=files)
    plan = plan_release(w.repo, "v1")
    assert plan.claims == []
    assert plan.claims_unread == [f"README.md: not in the published tree of {w.p[:12]}; no claims read"]


def test_17_an_explicit_claims_file_unpublished_at_the_commit_refuses_with_every_ref_unchanged(tmp_path):
    w = rel_world(tmp_path, manifest=rel_manifest(header='claims = ["docs/x.md"]'))
    refused(w, f"claims file(s) not published at {w.p[:12]}: docs/x.md", "v1")


def test_17_the_claims_are_read_from_the_commit_never_the_working_tree(tmp_path):
    w = claim_world(tmp_path, "`keep.txt`\n")
    (w.repo / "README.md").write_text("`docs/x.md`\n")
    assert plan_release(w.repo, "v1").claims == []


# ---- 26-29, 32c: directives from the plan commit ------------------------------------------------------

PLAN_RULE = _rule('[".ai/_directives/**"]', publish='"plan"')
HIDE_AI = _rule('[".ai/**"]', publish="false")
DIRECTIVE = ".ai/_directives/Alpha.md"


def plan_world(tmp_path, *, alpha="alpha v1\n", plans=("Alpha",), claims_header="", extra_repo=None):
    base_manifest = rel_manifest(header=claims_header, first=HIDE_AI)
    files = {**REL_REPO, DIRECTIVE: alpha, **(extra_repo or {})}
    return rel_world(tmp_path, manifest=base_manifest, repo_files=files, plans=plans)


def plan_rule_manifest(claims_header="") -> str:
    return rel_manifest(header=claims_header, first=PLAN_RULE + HIDE_AI)


def test_27_plan_paths_are_published_as_the_plan_read_them_classified_by_the_commits_manifest(tmp_path):
    w = plan_world(tmp_path)
    assert DIRECTIVE not in git(w.repo, "show", f"{w.base}:hard-assets.toml").stdout
    c = commit_files(
        w.repo,
        {"hard-assets.toml": plan_rule_manifest(), DIRECTIVE: "alpha v2\n", ".ai/_directives/Beta.md": "beta\n"},
    )
    plan = plan_release(w.repo, "v1")
    paths = [entry[3] for entry in plan.entries]
    assert DIRECTIVE in paths  # (a)
    assert git(w.repo, "show", f"{w.base}:{DIRECTIVE}").stdout == "alpha v1\n"
    sha = apply_release(plan)
    assert git(w.repo, "show", f"{sha}:{DIRECTIVE}").stdout == "alpha v1\n"  # (b)
    assert ".ai/_directives/Beta.md" not in paths  # (c)
    assert len(paths) == len(set(paths))  # (d)
    assert trailer(w.repo, sha, "Plan-Source") == w.base  # (e)
    assert plan.plan_source == w.base and plan.plan_entries == 1
    assert trailer(w.repo, sha, "Release-Source") == c


def test_27g_a_directive_amended_between_the_source_and_the_promotion_is_published_as_the_source_holds_it(tmp_path):
    w = make_world(
        tmp_path,
        manifest=rel_manifest(first=HIDE_AI),
        repo_files={**REL_REPO, DIRECTIVE: "alpha v1\n"},
        build_files=dict(REL_BUILD),
    )
    commit_files(w.repo, {DIRECTIVE: "alpha v2\n"}, "amend")
    git(w.repo, "commit", "-q", "--allow-empty", "-m", "close again", "-m", "Close-Packet: b1")
    w.p = promote(w)
    commit_files(w.repo, {"hard-assets.toml": plan_rule_manifest(), DIRECTIVE: "alpha v3\n"})
    sha = release_it(w, "v1")
    assert git(w.repo, "show", f"{w.p}:{DIRECTIVE}").stdout == "alpha v2\n"
    assert git(w.repo, "show", f"{sha}:{DIRECTIVE}").stdout == "alpha v1\n"


def test_27h_a_claims_file_that_is_a_plan_path_is_read_as_the_source_holds_it(tmp_path):
    w = plan_world(tmp_path, alpha="see `docs/x.md`\n")
    commit_files(
        w.repo,
        {
            "hard-assets.toml": plan_rule_manifest(f'claims = ["{DIRECTIVE}"]'),
            DIRECTIVE: "see `private/secret.txt`\n",
        },
    )
    plan = plan_release(w.repo, "v1")
    assert [claim.render() for claim in plan.claims] == [f"{DIRECTIVE}:1: docs/x.md (unpublished path)"]


def test_27f_the_dry_run_line_counts_the_plan_entries(tmp_path, capsys):
    w = plan_world(tmp_path)
    commit_files(w.repo, {"hard-assets.toml": plan_rule_manifest()})
    assert main(["promote", "release", "--tag", "v1", "--repo", str(w.repo), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert f"1 of them from Plan-Source {w.base}, the commit the build was planned from" in out.splitlines()


def test_28_a_plan_source_off_the_working_branch_is_refused_naming_it(tmp_path):
    w = make_world(tmp_path, manifest=REL_MANIFEST, repo_files=dict(REL_REPO), build_files=dict(REL_BUILD))
    off = side_commit(w)
    p = promotion_with(w, f"Plan-Source: {off}")
    refused(w, f"the promotion {p[:12]} records Plan-Source: {off}, which is not an ancestor of it", "v1")


def test_29_a_promotion_with_no_plan_source_publishes_the_directive_as_it_holds_it_and_says_so(tmp_path, capsys):
    w = plan_world(tmp_path, alpha="alpha v1\n", plans=("Alpha",))
    git(w.build_dir, "commit", "--allow-empty", "-m", "plan: Beta")  # no Source-Commit
    w.p = promote(w)
    assert trailer(w.repo, w.p, "Plan-Source") == ""
    commit_files(w.repo, {"hard-assets.toml": plan_rule_manifest(), DIRECTIVE: "alpha v3\n"})
    plan = plan_release(w.repo, "v1")
    note = f'the promotion {w.p[:12]} records no Plan-Source: the publish = "plan" paths are published as it holds them'
    assert plan.plan_source is None and plan.plan_note == note
    assert main(["promote", "release", "--tag", "v1", "--repo", str(w.repo), "--dry-run"]) == 0
    assert note in capsys.readouterr().out.splitlines()
    sha = apply_release(plan)
    assert trailer(w.repo, sha, "Plan-Source") == ""
    assert git(w.repo, "show", f"{sha}:{DIRECTIVE}").stdout == "alpha v1\n"


def test_32c_a_directive_amended_after_the_hand_edits_source_is_released_as_it_stood_there(tmp_path):
    w = plan_world(tmp_path)
    git(w.repo, "commit", "-q", "--allow-empty", "-m", "later")
    b = head(w.repo)
    git(w.build_dir, "commit", "--allow-empty", "-m", "plan: Release, b1 plan review rows R1-R10", "-m", f"Source-Commit: {b}")
    git(w.repo, "commit", "-q", "--allow-empty", "-m", "close again", "-m", "Close-Packet: b1")
    # promoted before the amendment, so the directive is the one at B
    p = promote(w)
    assert trailer(w.repo, p, "Plan-Source") == b
    commit_files(w.repo, {"hard-assets.toml": plan_rule_manifest(), DIRECTIVE: "alpha amended\n"})
    sha = release_it(w, "v1")
    assert git(w.repo, "show", f"{sha}:{DIRECTIVE}").stdout == "alpha v1\n"
    assert trailer(w.repo, sha, "Plan-Source") == b


def test_36_a_dry_run_from_a_subdirectory_reads_the_git_top_level(tmp_path, monkeypatch, capsys):
    w = rel_world(tmp_path)
    monkeypatch.chdir(w.repo / "docs")
    assert main(["promote", "release", "--tag", "v1", "--dry-run"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "dry run — nothing written"
    assert tags(w) == []


# ---- 70-73: the docs release ----------------------------------------------------------------------------

DOCS_MANIFEST = (
    '[satellite]\nthreshold = "v1"\n\n'
    + _rule('["README.md", "assets/**"]', extra="docs = true\n")
    + _rule('[".ai/reports/**", ".ai/source_root", "docs/**"]', publish="false")
    + _rule('["LICENSE", "hard-assets.toml"]')
    + _rule('["pkg/**"]', promote_="drop", source="build")
)
DOCS_REPO = {
    "README.md": "readme\n",
    "LICENSE": "mit v1\n",
    "docs/x.md": "x\n",
    "assets/old.png": b"\x89PNG\r\n\x00\x01\x02\x03",
    "assets/keep.svg": "<svg/>\n",
}


def docs_world(tmp_path, manifest=DOCS_MANIFEST, change=True) -> World:
    w = rel_world(tmp_path, manifest=manifest, repo_files=dict(DOCS_REPO), build_files={"pkg/keep.py": "k\n"})
    w.v1 = release_it(w, "v1")
    if change:
        w.c = commit_files(
            w.repo,
            {
                "pkg/keep.py": "k2\n",
                "LICENSE": "mit v2\n",
                "docs/x.md": "x2\n",
                "README.md": "readme\nmore\n",
                "assets/new.svg": "<svg/>\n",
            },
            delete=["assets/old.png"],
        )
    return w


def test_70a_the_docs_release_tree_is_the_tip_with_only_the_docs_paths_of_the_commit(tmp_path):
    w = docs_world(tmp_path)
    plan = plan_docs_release(w.repo)
    sha = apply_docs_release(plan)
    new, old, at_c = blobs(w.repo, sha), blobs(w.repo, w.v1), blobs(w.repo, w.c)
    assert "assets/old.png" not in new and "assets/new.svg" in new
    assert new["README.md"] == at_c["README.md"] and new["README.md"] != old["README.md"]
    assert new["LICENSE"] == old["LICENSE"] and new["pkg/keep.py"] == old["pkg/keep.py"]
    assert new["assets/keep.svg"] == old["assets/keep.svg"]
    assert set(new) == (set(old) - {"assets/old.png"}) | {"assets/new.svg"}


def test_70b_the_docs_release_is_a_child_of_the_tip_with_a_docs_source_alone_and_no_tag(tmp_path):
    w = docs_world(tmp_path)
    before = (head(w.repo), status(w.repo), git(w.repo, "ls-files", "-s").stdout)
    sha = apply_docs_release(plan_docs_release(w.repo))
    assert git(w.repo, "rev-parse", f"{sha}^").stdout.strip() == w.v1
    assert trailer(w.repo, sha, "Docs-Source") == w.c
    assert trailer(w.repo, sha, "Release-Source") == "" and trailer(w.repo, sha, "Promotion-Commit") == ""
    assert tags(w) == ["v1"]
    assert git(w.repo, "rev-parse", "release").stdout.strip() == sha
    assert (head(w.repo), status(w.repo), git(w.repo, "ls-files", "-s").stdout) == before


def test_70c_the_changes_render_in_path_order_and_the_held_paths_are_listed(tmp_path):
    w = docs_world(tmp_path)
    plan = plan_docs_release(w.repo)
    assert [change.render() for change in plan.changes] == [
        "changed README.md (+1 -0)",
        "added assets/new.svg (+1 -0)",
        "deleted assets/old.png (binary)",
    ]
    assert plan.held == ["LICENSE", "pkg/keep.py"]
    assert (plan.commit, plan.tip) == (w.c, w.v1)


def docs_refused(w: World, match: str, **kw) -> str:
    before = (refs(w), head(w.repo), status(w.repo))
    with pytest.raises(ValueError) as caught:
        plan_docs_release(w.repo, **kw)
    assert match in str(caught.value)
    assert (refs(w), head(w.repo), status(w.repo)) == before
    return str(caught.value)


def test_71a_no_release_branch(tmp_path):
    w = rel_world(tmp_path, manifest=DOCS_MANIFEST, repo_files=dict(DOCS_REPO), build_files={"pkg/keep.py": "k\n"})
    docs_refused(w, "has no release branch release: a docs release goes on top of a release (promote release --tag <tag> first)")


def test_71b_a_release_branch_at_the_promotion_carries_neither_trailer(tmp_path):
    w = rel_world(tmp_path, manifest=DOCS_MANIFEST, repo_files=dict(DOCS_REPO), build_files={"pkg/keep.py": "k\n"})
    git(w.repo, "branch", "release", w.p)
    docs_refused(w, "carries no Release-Source or Docs-Source")


def test_71c_a_commit_behind_a_later_releases_source(tmp_path):
    w = docs_world(tmp_path, change=False)
    later = commit_files(w.repo, {"LICENSE": "mit v2\n"})
    release_it(w, "v2", commit=later)
    docs_refused(w, "a release only moves forward", commit=w.p)


def test_71d_a_manifest_with_no_docs_rule(tmp_path):
    w = rel_world(tmp_path)
    release_it(w, "v1")
    c = commit_files(w.repo, {"README.md": "more\n"})
    docs_refused(w, f"no rule of hard-assets.toml at {c[:12]} sets docs = true: nothing is a docs path")


def test_71e_a_commit_changing_only_a_published_non_docs_path_has_nothing_to_release(tmp_path):
    w = docs_world(tmp_path, change=False)
    c = commit_files(w.repo, {"LICENSE": "mit v2\n"})
    docs_refused(w, f"nothing to release: no docs path differs between release's tip {w.v1[:12]} and {c[:12]}")


def test_71f_a_readme_naming_a_tracked_unpublished_path_is_refused_naming_the_claim(tmp_path):
    w = docs_world(tmp_path, change=False)
    commit_files(w.repo, {"README.md": "readme\n`docs/x.md`\n"})
    docs_refused(w, "README.md:2: docs/x.md (unpublished path)")


def test_71g_the_release_branch_checked_out_in_a_worktree(tmp_path):
    w = docs_world(tmp_path)
    git(w.repo, "worktree", "add", "-q", str(tmp_path / "wt"), "release")
    docs_refused(w, "has release checked out")


def test_71h_a_commit_on_a_side_branch(tmp_path):
    w = docs_world(tmp_path)
    side = side_commit(w)
    docs_refused(w, "is not on the working branch", commit=side)


def test_71_an_explicit_claims_file_missing_from_the_docs_release_is_refused(tmp_path):
    w = docs_world(tmp_path, change=False)
    manifest = DOCS_MANIFEST.replace('threshold = "v1"', 'threshold = "v1"\nclaims = ["README.md", "extra.txt"]')
    manifest = manifest.replace('["LICENSE", "hard-assets.toml"]', '["LICENSE", "hard-assets.toml", "extra.txt"]')
    c = commit_files(w.repo, {"hard-assets.toml": manifest, "extra.txt": "e\n", "README.md": "more\n"})
    docs_refused(w, f"claims file(s) not in the docs release of {c[:12]}: extra.txt")


def test_72a_a_tagged_release_of_the_docs_commit_is_its_child_with_the_commits_license(tmp_path):
    w = docs_world(tmp_path, change=False)
    b = commit_files(w.repo, {"LICENSE": "mit v2\n"})
    c = commit_files(w.repo, {"README.md": "readme\nmore\n", "LICENSE": "mit v3\n"})
    docs = apply_docs_release(plan_docs_release(w.repo))
    sha = release_it(w, "v2", commit=c)
    assert git(w.repo, "rev-parse", f"{sha}^").stdout.strip() == docs
    assert trailer(w.repo, sha, "Release-Source") == c
    assert git(w.repo, "show", f"{sha}:LICENSE").stdout == "mit v3\n"
    assert b != c


def test_72b_a_tagged_release_of_a_commit_behind_the_docs_source_is_refused(tmp_path):
    w = docs_world(tmp_path, change=False)
    b = commit_files(w.repo, {"LICENSE": "mit v2\n"})
    commit_files(w.repo, {"README.md": "readme\nmore\n"})
    apply_docs_release(plan_docs_release(w.repo))
    refused(w, "a release only moves forward", "v2", commit=b)


def test_72c_a_second_docs_release_goes_on_top_of_the_docs_commit(tmp_path):
    w = docs_world(tmp_path, change=False)
    commit_files(w.repo, {"README.md": "readme\nmore\n"})
    first = apply_docs_release(plan_docs_release(w.repo))
    c2 = commit_files(w.repo, {"README.md": "readme\nmore\nmost\n"})
    second = apply_docs_release(plan_docs_release(w.repo))
    assert git(w.repo, "rev-parse", f"{second}^").stdout.strip() == first
    assert trailer(w.repo, second, "Docs-Source") == c2


def test_72d_a_pushed_and_fetched_docs_commit_with_no_local_branch_refuses_a_tagged_release(tmp_path):
    w = docs_world(tmp_path, change=False)
    commit_files(w.repo, {"README.md": "readme\nmore\n"})
    apply_docs_release(plan_docs_release(w.repo))
    bare_remote(w, tmp_path)
    git(w.repo, "push", "-q", "origin", "release:release")
    git(w.repo, "fetch", "-q", "origin")
    git(w.repo, "branch", "-D", "release")
    git(w.repo, "tag", "-d", "v1")
    refused(w, "refs/remotes/origin/release", "v1")


def test_73_a_docs_rule_matching_the_manifest_does_not_make_it_a_docs_path(tmp_path):
    manifest = DOCS_MANIFEST.replace('paths = ["README.md", "assets/**"]', 'paths = ["README.md", "assets/**", "hard-assets.toml"]')
    manifest = manifest.replace(_rule('["LICENSE", "hard-assets.toml"]'), _rule('["LICENSE"]'))
    w = docs_world(tmp_path, manifest=manifest, change=False)
    commit_files(w.repo, {"hard-assets.toml": manifest + "\n# edited\n", "README.md": "readme\nmore\n"})
    plan = plan_docs_release(w.repo)
    assert [change.path for change in plan.changes] == ["README.md"]
    assert plan.held == ["hard-assets.toml"]
    sha = apply_docs_release(plan)
    assert blobs(w.repo, sha)["hard-assets.toml"] == blobs(w.repo, w.v1)["hard-assets.toml"]


def test_a_plan_path_is_never_held(tmp_path):
    manifest = DOCS_MANIFEST + _rule('[".ai/_directives/**"]', publish='"plan"')
    manifest = manifest.replace('".ai/reports/**", ".ai/source_root", "docs/**"', '".ai/reports/**", ".ai/source_root", "docs/**"')
    manifest = manifest.replace(_rule('["LICENSE", "hard-assets.toml"]'), _rule('[".ai/_directives/**"]', publish='"plan"') + _rule('["LICENSE", "hard-assets.toml"]'))
    files = {**DOCS_REPO, DIRECTIVE: "alpha\n"}
    w = rel_world(tmp_path, manifest=manifest, repo_files=files, build_files={"pkg/keep.py": "k\n"})
    release_it(w, "v1")
    commit_files(w.repo, {DIRECTIVE: "alpha 2\n", "README.md": "readme\nmore\n"})
    assert plan_docs_release(w.repo).held == []


def test_a_docs_path_the_commit_lacks_is_deleted_and_its_claims_are_read_from_the_new_tree(tmp_path):
    w = docs_world(tmp_path, change=False)
    commit_files(w.repo, {"README.md": "`assets/keep.svg`\n"}, delete=["assets/keep.svg"])
    plan = plan_docs_release(w.repo)
    assert [c.render() for c in plan.changes] == ["changed README.md (+1 -1)", "deleted assets/keep.svg (+0 -1)"]


# ======================================================================================================
# M18: promote publish (§4.4)
# ======================================================================================================

from delta_console.satellite import Publish, apply_publish, plan_publish  # noqa: E402


def pub_world(tmp_path, *, manifest=REL_MANIFEST, release=True) -> World:
    """A released satellite (`v1`) and an empty bare remote `origin`."""
    w = rel_world(tmp_path, manifest=manifest)
    if release:
        w.v1 = release_it(w, "v1")
    w.bare = bare_remote(w, tmp_path)
    return w


def remote_refs(bare: Path) -> str:
    return git(bare, "for-each-ref", "--format=%(objectname) %(refname)").stdout


def publish(w: World, tag: str | None = "v1", remote: str = "origin"):
    return apply_publish(plan_publish(w.repo, tag, remote))


def v1_object(w: World) -> str:
    return git(w.repo, "rev-parse", "refs/tags/v1").stdout.strip()


def pub_refused(w: World, match: str, tag: str | None = "v1", remote: str = "origin") -> str:
    """`plan_publish` refuses with `match`, and neither this repository's refs nor the remote's moved."""
    before = (refs(w), remote_refs(w.bare), head(w.repo), status(w.repo))
    with pytest.raises(ValueError) as caught:
        plan_publish(w.repo, tag, remote)
    assert match in str(caught.value)
    assert (refs(w), remote_refs(w.bare), head(w.repo), status(w.repo)) == before
    return str(caught.value)


def second_release(w: World) -> str:
    commit_files(w.repo, {"LICENSE": "mit v2\n"})
    w.v2 = release_it(w, "v2")
    return w.v2


# ---- the data model -----------------------------------------------------------------------------


def make_publish(**kw) -> Publish:
    values = dict(
        repo=Path("/r"), tag="v1", remote="origin", release="rel", published_branch="pub",
        tip="t" * 40, tag_object="o" * 40, remote_branch=None, remote_tag=None,
    )
    values.update(kw)
    return Publish(**values)


def test_a_tagged_publish_has_two_refspecs_and_the_atomic_argv():
    plan = make_publish()
    assert plan.refspecs() == ["refs/heads/rel:refs/heads/pub", "refs/tags/v1:refs/tags/v1"]
    assert plan.argv() == [
        "git", "push", "--atomic", "--no-follow-tags", "origin",
        "refs/heads/rel:refs/heads/pub", "refs/tags/v1:refs/tags/v1",
    ]
    assert plan.remote_url == ""


def test_a_branch_only_publish_has_one_refspec():
    plan = make_publish(tag=None, tag_object=None)
    assert plan.refspecs() == ["refs/heads/rel:refs/heads/pub"]
    assert plan.argv() == ["git", "push", "--atomic", "--no-follow-tags", "origin", "refs/heads/rel:refs/heads/pub"]


def test_the_argv_holds_no_force_and_no_wide_flag():
    for plan in (make_publish(), make_publish(tag=None, tag_object=None)):
        for word in plan.argv():
            assert word not in ("--force", "--tags", "--all", "--mirror", "--follow-tags", "-f")
            assert not word.startswith("+") and "+refs" not in word


def test_published_needs_both_refs_with_a_tag_and_the_branch_alone_without():
    tip, obj = "t" * 40, "o" * 40
    assert make_publish(remote_branch=tip, remote_tag=obj).published is True
    assert make_publish(remote_branch=tip, remote_tag=None).published is False
    assert make_publish(remote_branch=tip, remote_tag="x" * 40).published is False
    assert make_publish(remote_branch="x" * 40, remote_tag=obj).published is False
    assert make_publish(remote_branch=None, remote_tag=obj).published is False
    assert make_publish(tag=None, tag_object=None, remote_branch=tip).published is True
    assert make_publish(tag=None, tag_object=None, remote_branch=None).published is False
    assert make_publish(tag=None, tag_object=None, remote_branch="x" * 40).published is False


# ---- 19: the tagged publish ---------------------------------------------------------------------


def test_19_a_publish_leaves_the_remote_holding_exactly_the_branch_and_the_tag_object(tmp_path):
    w = pub_world(tmp_path)
    plan = plan_publish(w.repo, "v1", "origin")
    assert (plan.tip, plan.tag_object) == (w.v1, v1_object(w))
    assert plan.tag_object != w.v1  # annotated: the tag object is not the commit
    assert (plan.remote_branch, plan.remote_tag, plan.remote_url) == (None, None, str(w.bare))
    assert plan.published is False
    changes = apply_publish(plan)
    assert changes == [
        ("refs/heads/release", None, w.v1),
        ("refs/tags/v1", None, v1_object(w)),
    ]
    assert remote_refs(w.bare).splitlines() == sorted(
        [f"{w.v1} refs/heads/release", f"{v1_object(w)} refs/tags/v1"], key=lambda line: line.split()[1]
    )


def test_19_a_tag_on_the_working_branch_and_a_followed_tag_do_not_arrive(tmp_path):
    w = pub_world(tmp_path)
    git(w.repo, "tag", "working-tag", "main")
    git(w.repo, "config", "push.followTags", "true")
    git(w.repo, "tag", "-a", "other-annotated", "-m", "other", w.v1)
    publish(w)
    assert remote_refs(w.bare).count("\n") == 2
    assert "working-tag" not in remote_refs(w.bare) and "other-annotated" not in remote_refs(w.bare)
    assert "refs/heads/main" not in remote_refs(w.bare)


def test_19_a_published_branch_of_main_puts_the_release_tip_at_the_remotes_main(tmp_path):
    w = pub_world(tmp_path, manifest=rel_manifest(header='published_branch = "main"'))
    plan = plan_publish(w.repo, "v1", "origin")
    assert plan.published_branch == "main"
    assert plan.argv()[-2:] == ["refs/heads/release:refs/heads/main", "refs/tags/v1:refs/tags/v1"]
    changes = apply_publish(plan)
    assert changes[0] == ("refs/heads/main", None, w.v1)
    assert git(w.bare, "rev-parse", "refs/heads/main").stdout.strip() == w.v1
    assert w.v1 != head(w.repo)
    assert "refs/heads/release" not in remote_refs(w.bare)


def test_19_a_second_plan_of_the_same_tag_is_published_and_a_second_apply_changes_nothing(tmp_path):
    w = pub_world(tmp_path)
    publish(w)
    before = remote_refs(w.bare)
    again = plan_publish(w.repo, "v1", "origin")
    assert again.published is True
    assert (again.remote_branch, again.remote_tag) == (w.v1, v1_object(w))
    apply_publish(again)  # a push with nothing to move
    assert remote_refs(w.bare) == before


def test_19_an_older_releases_tag_is_pushed_alone_to_a_remote_whose_branch_is_at_the_tip(tmp_path):
    w = pub_world(tmp_path)
    second_release(w)
    publish(w, "v2")
    assert "refs/tags/v1" not in remote_refs(w.bare)
    plan = plan_publish(w.repo, "v1", "origin")
    assert (plan.remote_branch, plan.remote_tag, plan.tip) == (w.v2, None, w.v2)
    changes = apply_publish(plan)
    assert changes == [("refs/heads/release", w.v2, w.v2), ("refs/tags/v1", None, v1_object(w))]
    assert git(w.bare, "rev-parse", "refs/tags/v1").stdout.strip() == v1_object(w)
    assert git(w.bare, "rev-parse", "refs/heads/release").stdout.strip() == w.v2


def test_19_a_remote_whose_update_hook_rejects_tags_receives_neither_ref(tmp_path):
    w = pub_world(tmp_path)
    hook = w.bare / "hooks" / "update"
    hook.write_text('#!/bin/sh\ncase "$1" in refs/tags/*) exit 1;; esac\nexit 0\n')
    hook.chmod(0o755)
    plan = plan_publish(w.repo, "v1", "origin")
    with pytest.raises(RuntimeError, match=r"nothing published \(the push is atomic\)"):
        apply_publish(plan)
    assert remote_refs(w.bare) == ""


def test_19_a_manifest_with_publish_false_for_itself_publishes_as_any_other(tmp_path):
    manifest = REL_MANIFEST.replace('"README.md", "hard-assets.toml", ', '"README.md", ')
    manifest = manifest.replace('"private/**", "docs/**"]', '"private/**", "docs/**", "hard-assets.toml"]')
    assert manifest != REL_MANIFEST
    w = pub_world(tmp_path, manifest=manifest)
    assert "hard-assets.toml" not in git(w.repo, "ls-tree", "-r", "--name-only", w.v1).stdout.split()
    assert apply_publish(plan_publish(w.repo, "v1", "origin"))[0] == ("refs/heads/release", None, w.v1)
    assert git(w.bare, "rev-parse", "refs/heads/release").stdout.strip() == w.v1


def test_19_no_remote_is_refused_and_the_console_adds_none(tmp_path):
    w = rel_world(tmp_path)
    release_it(w, "v1")
    before = refs(w)
    with pytest.raises(ValueError, match="has no remote: the Operator adds the release remote"):
        plan_publish(w.repo, "v1", "origin")
    assert git(w.repo, "remote").stdout == "" and refs(w) == before


def test_19_an_unknown_remote_is_refused_naming_the_remotes_it_has(tmp_path):
    w = pub_world(tmp_path)
    message = pub_refused(w, "nowhere", remote="nowhere")
    assert "origin" in message


def test_19_a_tag_off_the_release_branch_is_refused(tmp_path):
    w = pub_world(tmp_path)
    git(w.repo, "tag", "-a", "off", "-m", "off", "main")
    pub_refused(w, "is not on release", tag="off")


def test_19_a_tag_that_does_not_exist_is_refused(tmp_path):
    w = pub_world(tmp_path)
    pub_refused(w, "has no tag nope", tag="nope")


def test_19_a_branch_that_does_not_exist_is_refused(tmp_path):
    w = pub_world(tmp_path, release=False)
    pub_refused(w, "has no release branch release", tag="v1")


def test_19_the_remotes_tag_at_another_commit_is_refused(tmp_path):
    w = pub_world(tmp_path)
    git(w.repo, "push", "-q", "origin", "main:refs/tags/v1")  # a lightweight tag at the working branch
    message = pub_refused(w, "already has the tag v1 at")
    assert "a published tag is never moved" in message


def test_19_the_remotes_tag_at_another_tag_object_on_the_same_commit_is_refused(tmp_path):
    w = pub_world(tmp_path)
    git(w.repo, "tag", "-a", "twin", "-m", "a different message", w.v1)
    twin = git(w.repo, "rev-parse", "refs/tags/twin").stdout.strip()
    assert twin != v1_object(w)
    assert git(w.repo, "rev-parse", "twin^{commit}").stdout.strip() == w.v1
    git(w.repo, "push", "-q", "origin", "refs/tags/twin:refs/tags/v1")
    message = pub_refused(w, "already has the tag v1 at")
    assert twin in message


def test_19_a_non_fast_forward_is_refused(tmp_path):
    w = pub_world(tmp_path)
    git(w.repo, "push", "-q", "origin", "main:refs/heads/release")
    pub_refused(w, "is not an ancestor of release")


def test_19_a_remote_tip_this_repository_lacks_is_refused(tmp_path):
    w = pub_world(tmp_path)
    other = init_dir(tmp_path / "other")
    commit_files(other, {"x.txt": "x\n"})
    lacked = head(other)
    git(other, "push", "-q", str(w.bare), "main:refs/heads/release")
    assert git(w.repo, "cat-file", "-t", lacked, check=False).returncode != 0
    message = pub_refused(w, "does not hold")
    assert lacked in message and f"fetch origin and look first" in message


def test_19_the_tag_published_without_the_branch_is_refused(tmp_path):
    w = pub_world(tmp_path)
    git(w.repo, "push", "-q", "origin", "v1")
    pub_refused(w, "publish the newest release's tag")


def test_19_the_tag_published_with_the_remotes_branch_behind_the_tip_is_refused(tmp_path):
    w = pub_world(tmp_path)
    second_release(w)
    git(w.repo, "push", "-q", "origin", f"{w.v1}:refs/heads/release", "v2")
    plan = None
    with pytest.raises(ValueError, match="publish the newest release's tag"):
        plan = plan_publish(w.repo, "v2", "origin")
    assert plan is None
    assert f"{w.v1} refs/heads/release" in remote_refs(w.bare)


def test_19_the_branch_published_without_the_tag_is_refused(tmp_path):
    w = pub_world(tmp_path)
    git(w.repo, "push", "-q", "origin", "release")
    pub_refused(w, "changed outside promote publish")


def test_19_a_tag_behind_the_tip_absent_from_a_remote_at_the_tip_is_not_refused(tmp_path):
    w = pub_world(tmp_path)
    second_release(w)
    git(w.repo, "push", "-q", "origin", "release")
    plan = plan_publish(w.repo, "v1", "origin")
    assert plan.published is False and plan.remote_tag is None


def test_19_a_publish_checks_the_branch_name_first(tmp_path):
    w = pub_world(tmp_path, manifest=rel_manifest(header='published_branch = "a..b"'))
    pub_refused(w, "is not a valid branch name")


def test_19_the_manifest_is_the_working_trees_never_a_commits(tmp_path):
    w = pub_world(tmp_path, manifest=rel_manifest(header='published_branch = "pub"'))
    plan = plan_publish(w.repo, "v1", "origin")
    assert plan.published_branch == "pub" and plan.release == "release"


def test_19_a_failed_push_raises_and_a_changed_read_back_raises(tmp_path, monkeypatch):
    w = pub_world(tmp_path)
    plan = plan_publish(w.repo, "v1", "origin")
    shutil.rmtree(w.bare)
    with pytest.raises(RuntimeError, match="nothing published"):
        apply_publish(plan)
    # a push that succeeds but whose read-back differs
    w2 = pub_world(tmp_path / "again")
    plan2 = plan_publish(w2.repo, "v1", "origin")
    monkeypatch.setattr(satellite, "_ls_remote", lambda repo, remote, *names: {})
    with pytest.raises(RuntimeError, match="refs/heads/release"):
        apply_publish(plan2)


# ---- 67: satellite.py renders nothing and pushes only through Publish.argv ----------------------


def test_67_the_source_holds_no_rich_and_the_one_push_string():
    source = Path(satellite.__file__).read_text()
    assert "import rich" not in source and "from rich" not in source
    assert source.count('"push"') == 1
    assert source.count("'push'") == 0


# ---- 68: apply_publish runs exactly one push, plan.argv() by value -----------------------------


def test_68_apply_publish_runs_one_push_with_stdin_closed_and_every_git_call_of_it_takes_300(tmp_path, monkeypatch):
    w = pub_world(tmp_path)
    plan = plan_publish(w.repo, "v1", "origin")
    calls = []
    real = subprocess.run

    def spy(args, *a, **kw):
        calls.append((list(args), kw))
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", spy)
    apply_publish(plan)
    pushes = [(args, kw) for args, kw in calls if "push" in args]
    assert len(pushes) == 1
    args, kw = pushes[0]
    assert args == plan.argv() and args is not plan.argv()
    assert kw["stdin"] == subprocess.DEVNULL and kw["timeout"] == 300 == satellite._PUSH_TIMEOUT
    for word in ("--force", "--tags", "--all", "--mirror", "--follow-tags"):
        assert word not in args
    reads = [(args, kw) for args, kw in calls if "ls-remote" in args]
    assert reads and all(kw["timeout"] == 300 and kw["stdin"] == subprocess.DEVNULL for _, kw in reads)
    assert len(calls) == len(pushes) + len(reads)


def test_68_a_branch_only_apply_reads_back_the_branch_alone(tmp_path, monkeypatch):
    w = pub_world(tmp_path)
    publish(w)
    calls = []
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda args, *a, **kw: (calls.append(list(args)), real(args, *a, **kw))[1])
    only = make_publish(
        repo=w.repo, tag=None, tag_object=None, release="release", published_branch="release",
        tip=w.v1, remote_branch=w.v1, remote_tag=None,
    )
    assert apply_publish(only) == [("refs/heads/release", w.v1, w.v1)]
    reads = [args for args in calls if "ls-remote" in args]
    assert reads == [["git", "ls-remote", "origin", "refs/heads/release"]]


# ---- 75: the branch-only publish ----------------------------------------------------------------


def docs_on_top(tmp_path) -> World:
    """`v1` published with its tag, and a docs release on top of it."""
    w = rel_world(tmp_path, manifest=DOCS_MANIFEST, repo_files=dict(DOCS_REPO), build_files={"pkg/keep.py": "k\n"})
    w.v1 = release_it(w, "v1")
    w.bare = bare_remote(w, tmp_path)
    return w


def add_docs_release(w: World) -> str:
    commit_files(w.repo, {"README.md": f"readme\n{head(w.repo)}\n"})
    w.docs = apply_docs_release(plan_docs_release(w.repo))
    return w.docs


def test_75a_the_branch_only_argv_and_its_push_leave_the_tag_unchanged(tmp_path):
    w = docs_on_top(tmp_path)
    publish(w, "v1")
    add_docs_release(w)
    plan = plan_publish(w.repo, None, "origin")
    assert plan.argv() == ["git", "push", "--atomic", "--no-follow-tags", "origin", "refs/heads/release:refs/heads/release"]
    assert plan.published is False
    assert apply_publish(plan) == [("refs/heads/release", w.v1, w.docs)]
    assert sorted(remote_refs(w.bare).splitlines(), key=lambda line: line.split()[1]) == sorted(
        [f"{w.docs} refs/heads/release", f"{v1_object(w)} refs/tags/v1"], key=lambda line: line.split()[1]
    )
    assert plan_publish(w.repo, None, "origin").published is True


def test_75b_with_no_published_branch_on_the_remote_it_is_refused_naming_the_tag(tmp_path):
    w = docs_on_top(tmp_path)
    add_docs_release(w)
    message = pub_refused(w, "promote publish --tag v1 --remote origin", tag=None)
    assert f"{w.v1[:12]} on release is a release, not a docs release, and origin lacks it" in message


def test_75c_a_later_tagged_release_unpublished_under_a_docs_release_is_refused_naming_it(tmp_path):
    w = docs_on_top(tmp_path)
    publish(w, "v1")
    commit_files(w.repo, {"LICENSE": "mit v2\n"})
    w.v2 = release_it(w, "v2")
    add_docs_release(w)
    message = pub_refused(w, "promote publish --tag v2 --remote origin", tag=None)
    assert w.v2[:12] in message and "promote publish --tag v1" not in message


def test_75c_a_release_with_no_tag_pointing_at_it_names_the_placeholder(tmp_path):
    w = docs_on_top(tmp_path)
    git(w.repo, "tag", "-d", "v1")
    add_docs_release(w)
    pub_refused(w, "promote publish --tag <tag> --remote origin", tag=None)


def test_75d_a_remote_branch_force_moved_to_the_working_main_is_refused(tmp_path):
    w = docs_on_top(tmp_path)
    publish(w, "v1")
    add_docs_release(w)
    git(w.repo, "push", "-q", "-f", "origin", "main:refs/heads/release")
    pub_refused(w, "is not an ancestor of release", tag=None)


def test_75_a_remote_tip_this_repository_lacks_is_refused_branch_only(tmp_path):
    w = docs_on_top(tmp_path)
    other = init_dir(tmp_path / "other")
    commit_files(other, {"x.txt": "x\n"})
    git(other, "push", "-q", str(w.bare), "main:refs/heads/release")
    pub_refused(w, "does not hold", tag=None)


def test_75_a_branch_already_at_the_tip_is_published_and_asks_for_no_docs_check(tmp_path):
    w = docs_on_top(tmp_path)
    git(w.repo, "push", "-q", "origin", "release")  # no tag, branch at a non-docs release
    plan = plan_publish(w.repo, None, "origin")
    assert plan.published is True


def test_75_every_docs_release_the_remote_lacks_is_pushed_in_one_fast_forward(tmp_path):
    w = docs_on_top(tmp_path)
    publish(w, "v1")
    add_docs_release(w)
    first = w.docs
    add_docs_release(w)
    assert git(w.repo, "merge-base", "--is-ancestor", first, w.docs, check=False).returncode == 0
    assert apply_publish(plan_publish(w.repo, None, "origin")) == [("refs/heads/release", w.v1, w.docs)]


# ---- 82: the release remote ---------------------------------------------------------------------


def test_82a_release_remote_parses_defaults_to_empty_and_a_blank_is_refused():
    on = parse_satellite_manifest('[satellite]\nthreshold = "v"\nrelease_remote = "public"\n' + rule())
    assert on.release_remote == "public"
    assert parse_satellite_manifest('[satellite]\nthreshold = "v"\n' + rule()).release_remote == ""
    with pytest.raises(ValueError, match=re.escape("[satellite] release_remote must be a non-blank string")):
        parse_satellite_manifest('[satellite]\nthreshold = "v"\nrelease_remote = " "\n' + rule())


def two_remotes(tmp_path, header='release_remote = "public"') -> World:
    w = pub_world(tmp_path, manifest=rel_manifest(header=header))
    w.public = bare_remote(w, tmp_path, name="public")
    return w


def test_82b_another_remote_is_refused_and_neither_repository_moved(tmp_path):
    w = two_remotes(tmp_path)
    before = (remote_refs(w.bare), remote_refs(w.public), refs(w))
    with pytest.raises(ValueError) as caught:
        plan_publish(w.repo, "v1", "origin")
    assert "--remote origin is not this repository's release remote public" in str(caught.value)
    assert "[satellite] release_remote in hard-assets.toml" in str(caught.value)
    assert (remote_refs(w.bare), remote_refs(w.public), refs(w)) == before


def test_82b_the_release_remote_itself_is_planned_with_its_url(tmp_path):
    w = two_remotes(tmp_path)
    plan = plan_publish(w.repo, "v1", "public")
    assert plan.remote_url == str(w.public) and plan.remote == "public"
    apply_publish(plan)
    assert remote_refs(w.bare) == "" and f"{w.v1} refs/heads/release" in remote_refs(w.public)


def test_82_a_manifest_without_a_release_remote_takes_any_remote_that_exists(tmp_path):
    w = pub_world(tmp_path)
    other = bare_remote(w, tmp_path, name="second")
    assert plan_publish(w.repo, "v1", "second").remote_url == str(other)


# ---- 36: from a subdirectory, with no --repo ----------------------------------------------------


def test_36_promote_publish_run_from_docs_reads_the_git_top_level(tmp_path, monkeypatch, capsys):
    w = pub_world(tmp_path)
    monkeypatch.chdir(w.repo / "docs")
    before = remote_refs(w.bare)
    assert main(["promote", "publish", "--tag", "v1", "--remote", "origin", "--dry-run"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert f"Repository: {w.repo}" in out
    assert remote_refs(w.bare) == before
