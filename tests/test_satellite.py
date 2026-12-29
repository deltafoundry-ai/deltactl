"""The satellite manifest, the promotion core, the build's records and the releases, one test per
carried case.

Every test runs on real git repositories: a satellite, and a closed build of it under a framework
root's `data/`.
"""

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from delta_console import satellite
from delta_console.assets import MANIFEST_FILENAME, AssetRule, parse_rules
from delta_console.assets import classify, tracked_paths
from delta_console.build_records import CLOSE_PACKET_TRAILER, SUPERSEDED_BY_TRAILER
from delta_console.build_records import accepted_fail, gate_result, satellite_root
from delta_console.cli import main
from delta_console.layout import boundary_violations, coverage_violations, read_contracts
from delta_console.layout import read_layout, tracked_files
from delta_console.promote_build import PROMOTED_BUILD_TRAILER, is_build_run_state
from delta_console.satellite import (
    Claim,
    DocsChange,
    DocsRelease,
    Publish,
    Release,
    apply_docs_release,
    apply_promotion,
    apply_publish,
    apply_records,
    apply_release,
    build_dir_of,
    claim_tokens,
    plan_docs_release,
    plan_release,
    load_satellite_manifest,
    manifest_at,
    parse_satellite_manifest,
    plan_carry_into,
    plan_promotion,
    plan_publish,
    plan_records,
    plan_records_commit,
    plan_source,
    read_plan_source,
)
from delta_console.seed import carried_changes
from tests.gitrepo import git, head, init_repo, snapshot, status

BUILD = "b1"
_REAL_RUN = subprocess.run  # a test's own push: the console's own runs are guarded below

RECORDS_RULE = """
[[rule]]
paths = [".ai/reports/builds/**"]
promote = "carry"
source = "parent"
publish = false
reason = "a build's records stay private"
"""

OWN_RULE = """
[[rule]]
paths = ["README.md", "hard-assets.toml", "scripts/**", "tests/test_parent_only.py", "pkg/ax.py", "docs/**", ".ai/**"]
promote = "carry"
source = "parent"
publish = false
reason = "the repository's own"
"""

BUILT_RULE = """
[[rule]]
paths = ["delta_console/**", "pkg/**", "tests/**"]
promote = "drop"
publish = true
reason = "built"
"""

MANIFEST = '[satellite]\nthreshold = "v1"\n' + RECORDS_RULE + OWN_RULE + BUILT_RULE

REPO_FILES = {
    "README.md": "repo readme\n",
    "delta_console/a.py": "A = 1\n",
    "delta_console/old.py": "OLD = 1\n",
    "delta_console/same.py": "SAME = 1\n",
    "tests/test_parent_only.py": "# the repository's\n",
    "docs/guide.md": "guide\n",
    ".ai/_directives/Alpha.md": "# Alpha\n",
}

BUILD_FILES = {
    "README.md": "build readme\n",
    "delta_console/a.py": "A = 2\n",
    "delta_console/new.py": "NEW = 1\n",
    "delta_console/same.py": "SAME = 1\n",
    "tests/test_parent_only.py": "# the build's\n",
    "scripts/build_only.sh": "exit 0\n",
    ".claude/run.jsonl": "{}\n",
}

MILESTONES = {
    ".ai/milestones/MILESTONE_1.md": "one\n",
    ".ai/milestones/MILESTONE_PLAN_Alpha.md": "plan\n",
    ".ai/milestones/sub/deep.md": "deep\n",
    ".ai/milestones/notes.txt": "notes\n",
    ".ai/RETROSPECTIVE.md": "retro\n",
}

RECORDS = [
    f".ai/reports/builds/{BUILD}/MILESTONE_1.md",
    f".ai/reports/builds/{BUILD}/MILESTONE_PLAN_Alpha.md",
    f".ai/reports/builds/{BUILD}/RETROSPECTIVE.md",
]


@pytest.fixture(autouse=True)
def _git_is_the_only_process(monkeypatch):
    """No suite, install, container or push: any process but `git`, and any push, fails at once."""
    real = subprocess.run

    def guarded(cmd, *args, **kwargs):
        if cmd[0] != "git" or "push" in cmd:
            raise AssertionError(f"a forbidden process was started: {cmd}")
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", guarded)


# --- Helpers -------------------------------------------------------------------------------------


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def commit(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "--allow-empty", "-m", message)
    return head(repo)


def tree(repo: Path) -> dict[str, str]:
    """`{path: mode}` of HEAD's tree."""
    listing = git(repo, "ls-tree", "-r", "-z", "HEAD").stdout.split("\0")
    return {line.split("\t", 1)[1]: line.split()[0] for line in listing if line}


def committed(repo: Path, path: str) -> str:
    return git(repo, "show", f"HEAD:{path}").stdout


def message_of(repo: Path) -> str:
    return git(repo, "log", "-1", "--format=%B").stdout.rstrip("\n")


@dataclass
class World:
    root: Path  # the framework root
    repo: Path  # the satellite
    build: Path
    source: str  # the commit the build was planned from
    close: str | None

    def plan(self, name: str | None = None):
        return plan_promotion(self.root, name or self.build.name, self.repo)

    def promote(self) -> str:
        return apply_promotion(self.plan())


def make_world(
    tmp_path: Path,
    *,
    manifest: str = MANIFEST,
    repo_files: dict[str, str] | None = None,
    build_files: dict[str, str] | None = None,
    stems: tuple[str, ...] = ("Alpha",),
    close: bool = True,
    name: str = BUILD,
    repo: Path | None = None,
) -> World:
    repo = init_repo(repo or tmp_path / "sat", commit=False)
    write(repo, {**(REPO_FILES if repo_files is None else repo_files), MANIFEST_FILENAME: manifest})
    source = commit(repo, "seed the satellite")

    root = tmp_path / "framework"
    build = init_repo(root / "data" / name, commit=False)
    write(build, BUILD_FILES if build_files is None else build_files)
    write(build, {".ai/source_root": f"{repo}\n"})
    commit(build, "chore: scaffold")
    for stem in stems:
        commit(build, f"plan: {stem}\n\nSource-Commit: {source}")

    packet = commit(repo, f"close {name}\n\nClose-Packet: {name}") if close else None
    return World(root, repo, build, source, packet)


def refused(world: World, expected: str) -> None:
    """The plan is refused with exactly `expected`, and the repository is untouched."""
    before = snapshot(world.repo)
    with pytest.raises(ValueError) as error:
        world.plan()
    assert str(error.value) == expected
    assert snapshot(world.repo) == before


def contract(owns: tuple[str, ...] = (), consumes: tuple[str, ...] = ()) -> str:
    text = "# Contract\n\n## 8. Interface\n"
    if owns:
        text += "\n### 8.1 Owned\n\n```text\n" + "".join(f"{line}\n" for line in owns) + "```\n"
    if consumes:
        text += "\n### 8.2 Consumes\n\n```text\n"
        text += "".join(f"{line}\n" for line in consumes) + "```\n"
    return text


# --- Consumed names ------------------------------------------------------------------------------


def test_consumes_1_names_are_reused_not_redefined():
    for name, value in (
        ("AssetRule", AssetRule),
        ("parse_rules", parse_rules),
        ("classify", classify),
        ("tracked_paths", tracked_paths),
        ("CLOSE_PACKET_TRAILER", CLOSE_PACKET_TRAILER),
        ("SUPERSEDED_BY_TRAILER", SUPERSEDED_BY_TRAILER),
        ("accepted_fail", accepted_fail),
        ("gate_result", gate_result),
        ("satellite_root", satellite_root),
        ("read_layout", read_layout),
        ("read_contracts", read_contracts),
        ("tracked_files", tracked_files),
        ("coverage_violations", coverage_violations),
        ("boundary_violations", boundary_violations),
        ("carried_changes", carried_changes),
        ("PROMOTED_BUILD_TRAILER", PROMOTED_BUILD_TRAILER),
        ("is_build_run_state", is_build_run_state),
    ):
        assert getattr(satellite, name) is value, name


def test_the_constants_by_value():
    assert satellite.SATELLITE_TABLE == "satellite"
    assert satellite._SATELLITE_KEYS == {
        "threshold", "branch", "release", "claims", "published_branch", "name", "license",
        "release_remote",
    }
    assert (satellite._DEFAULT_BRANCH, satellite._DEFAULT_RELEASE) == ("main", "release")
    assert satellite._DEFAULT_CLAIMS == ("README.md",)
    assert satellite.CLAIM_PATH == "unpublished path"
    assert satellite.CLAIM_TAG == "tag not on the release branch"
    assert satellite.CLAIM_HOME == "home path"
    assert satellite.PROMOTION_COMMIT_TRAILER == "Promotion-Commit"
    assert satellite.RELEASE_SOURCE_TRAILER == "Release-Source"
    assert satellite.SOURCE_COMMIT_TRAILER == "Source-Commit"
    assert satellite.PLAN_SOURCE_TRAILER == "Plan-Source"
    assert (satellite._GIT_TIMEOUT, satellite._PUSH_TIMEOUT) == (60, 300)
    assert satellite.RECORDS_DIR == ".ai/reports/builds"


# --- The manifest --------------------------------------------------------------------------------


def manifest_text(table: str = 'threshold = "v1"', rules: str = BUILT_RULE) -> str:
    return f"[satellite]\n{table}\n{rules}"


def rule_text(promote: str, source: str | None = None, publish: str | None = "false") -> str:
    lines = ["[[rule]]", 'paths = ["x/**"]', f'promote = "{promote}"', 'reason = "r"']
    if source:
        lines.append(f'source = "{source}"')
    if publish:
        lines.append(f"publish = {publish}")
    return "\n".join(lines) + "\n"


def test_manifest_1_defaults_and_named_values():
    manifest = parse_satellite_manifest(manifest_text())

    assert (manifest.branch, manifest.release) == ("main", "release")
    assert manifest.claims == ("README.md",)
    assert manifest.published_branch == "release"
    assert (manifest.name, manifest.license, manifest.release_remote) == ("", "", "")

    named = parse_satellite_manifest(
        manifest_text(
            'threshold = "v2"\nbranch = "trunk"\nrelease = "ship"\nclaims = ["a.md", "d/b.md"]\n'
            'published_branch = "public"\nrelease_remote = "origin"'
        )
    )
    assert (named.threshold, named.branch, named.release) == ("v2", "trunk", "ship")
    assert named.claims == ("a.md", "d/b.md")
    assert (named.published_branch, named.release_remote) == ("public", "origin")


def test_manifest_1_published_branch_follows_the_release_branch():
    manifest = parse_satellite_manifest(manifest_text('threshold = "v1"\nrelease = "stable"'))

    assert manifest.published_branch == "stable"


def test_manifest_1_publish_may_be_plan():
    manifest = parse_satellite_manifest(manifest_text(rules=rule_text("drop", publish='"plan"')))

    assert manifest.rules[0].publish == "plan"


@pytest.mark.parametrize(
    "text, named",
    [
        (BUILT_RULE, "not a satellite's manifest"),
        (manifest_text('branch = "main"'), "threshold"),
        (manifest_text('threshold = " "'), "[satellite] threshold must be a non-blank string"),
        (manifest_text('threshold = "v1"\ncolour = "red"'), "colour"),
        (manifest_text('threshold = "v1"\nbranch = "release"'), "branch and release"),
        (manifest_text('threshold = "v1"\nclaims = "README.md"'), "claims"),
        (manifest_text('threshold = "v1"\nclaims = []'), "claims"),
        (manifest_text('threshold = "v1"\nclaims = [" "]'), "claims"),
        (manifest_text('threshold = "v1"\nclaims = ["/etc/x.md"]'), "claims"),
        (manifest_text('threshold = "v1"\nclaims = ["a/../x.md"]'), "claims"),
        (manifest_text('threshold = "v1"\npublished_branch = ""'), "published_branch"),
        (
            manifest_text('threshold = "v1"\nrelease_remote = " "'),
            "[satellite] release_remote must be a non-blank string",
        ),
        (manifest_text(rules=rule_text("drop", publish=None)), "rule 1: a satellite rule must state publish"),
        (manifest_text(rules=BUILT_RULE + rule_text("archive")), "rule 2"),
        (manifest_text(rules=rule_text("exclude")), "rule 1"),
        (manifest_text(rules=rule_text("drop", "parent")), "rule 1"),
        (manifest_text(rules=rule_text("carry")), "rule 1"),
        (manifest_text() + "[other]\nx = 1\n", "other"),
        ("[satellite\n", ""),
    ],
)
def test_manifest_1_refusals(text, named):
    with pytest.raises(ValueError) as error:
        parse_satellite_manifest(text)

    assert named in str(error.value)


def test_manifest_47_name():
    named = parse_satellite_manifest(manifest_text('threshold = "v1"\nname = "directive-loop"'))

    assert named.name == "directive-loop"
    assert parse_satellite_manifest(manifest_text()).name == ""
    with pytest.raises(ValueError, match="name"):
        parse_satellite_manifest(manifest_text('threshold = "v1"\nname = " "'))


def test_manifest_77_license():
    named = parse_satellite_manifest(manifest_text('threshold = "v1"\nlicense = "Apache-2.0"'))

    assert named.license == "Apache-2.0"
    assert parse_satellite_manifest(manifest_text()).license == ""
    with pytest.raises(ValueError) as error:
        parse_satellite_manifest(manifest_text('threshold = "v1"\nlicense = " "'))
    assert str(error.value) == "[satellite] license must be a non-blank string"


def test_manifest_57_manifest_at_a_commit_without_one(tmp_path):
    repo = init_repo(tmp_path / "sat")

    with pytest.raises(FileNotFoundError, match="no hard-assets.toml at"):
        manifest_at(repo, head(repo))


def test_manifest_at_reads_the_commit(tmp_path):
    world = make_world(tmp_path)
    (world.repo / MANIFEST_FILENAME).write_text("not toml [", encoding="utf-8")

    assert manifest_at(world.repo, world.source).threshold == "v1"


def test_manifest_66_the_working_tree_is_read_never_head(tmp_path):
    world = make_world(tmp_path)
    (world.repo / MANIFEST_FILENAME).unlink()

    with pytest.raises(FileNotFoundError):
        load_satellite_manifest(world.repo)
    with pytest.raises(FileNotFoundError):
        world.plan()


# --- The carry -----------------------------------------------------------------------------------


def test_promotion_3_the_files_carried(tmp_path):
    world = make_world(
        tmp_path,
        build_files={**BUILD_FILES, "pkg/[ab]x.py": "glob\n"},
    )
    write(world.repo, {"pkg/ax.py": "beside\n", "scripts/two words.sh": "mine\n"})

    sha = world.promote()

    assert sha == head(world.repo)
    assert committed(world.repo, "delta_console/a.py") == "A = 2\n"
    assert committed(world.repo, "delta_console/new.py") == "NEW = 1\n"
    assert committed(world.repo, "pkg/[ab]x.py") == "glob\n"
    paths = tree(world.repo)
    assert "delta_console/old.py" not in paths
    assert not (world.repo / "delta_console/old.py").exists()
    assert committed(world.repo, "README.md") == "repo readme\n"
    assert committed(world.repo, "tests/test_parent_only.py") == "# the repository's\n"
    assert not (world.repo / "scripts/build_only.sh").exists()
    assert not (world.repo / ".claude").exists()
    assert "pkg/ax.py" not in paths and "scripts/two words.sh" not in paths
    assert (world.repo / "pkg/ax.py").read_text() == "beside\n"
    assert status(world.repo).splitlines() == ["?? pkg/ax.py", "?? scripts/"]
    assert (world.repo / "scripts/two words.sh").read_text() == "mine\n"
    assert git(world.repo, "rev-parse", "HEAD^").stdout.strip() == world.close


def test_promotion_4_the_message_line_for_line(tmp_path):
    world = make_world(tmp_path)
    write(
        world.repo,
        {
            f".ai/reports/GATE_Alpha_{BUILD}.md": "**Overall Result:** PASS\n",
            f".ai/reports/GATE_Beta_{BUILD}.md": (
                "**Overall Result:** FAIL\n**Accepted by the Operator:** known gap\n"
            ),
        },
    )
    packet = commit(world.repo, f"reports\n\nClose-Packet: {BUILD}")

    world.promote()

    assert message_of(world.repo) == "\n".join(
        [
            f"promote: {BUILD}'s build-owned paths",
            "",
            f"Build: {BUILD}, HEAD {head(world.build)}.",
            f"Planned from: Alpha {world.source}.",
            f"Gates: GATE_Alpha_{BUILD}.md PASS; GATE_Beta_{BUILD}.md FAIL (accepted by the "
            "Operator: known gap).",
            f"Close packet: {packet}.",
            "Threshold: v1.",
            "Carried: 1 added, 1 replaced, 1 deleted, 1 unchanged.",
            "Records: none.",
            "",
            f"Plan-Source: {world.source}",
            f"Promoted-Build: {BUILD}",
        ]
    )
    for key, value in (("Promoted-Build", BUILD), ("Plan-Source", world.source)):
        read = git(world.repo, "log", "-1", f"--format=%(trailers:key={key},valueonly)")
        assert read.stdout.strip() == value


def test_promotion_4_a_plan_with_no_trailer_is_not_recorded(tmp_path):
    world = make_world(tmp_path, stems=())
    commit(world.build, "plan: Alpha")

    plan = world.plan()

    assert "Planned from: Alpha not recorded." in plan.message().splitlines()
    assert "Gates: none recorded." in plan.message().splitlines()
    assert "Plan-Source" not in plan.message()
    assert (plan.plan_source, plan.plan_source_why) == (None, "Alpha records no Source-Commit")


def test_promotion_4_no_plan_commit(tmp_path):
    plan = make_world(tmp_path, stems=()).plan()

    assert "Planned from: not recorded." in plan.message().splitlines()
    assert plan.plan_source_why == "the build has no plan: commit"


def test_promotion_5_modes_and_links_travel(tmp_path):
    world = make_world(tmp_path, repo_files={**REPO_FILES, "delta_console/run.sh": "run\n"})
    write(world.build, {"delta_console/run.sh": "run\n", "delta_console/tool.sh": "tool\n"})
    (world.build / "delta_console/run.sh").chmod(0o755)
    (world.build / "delta_console/tool.sh").chmod(0o755)
    (world.build / "delta_console/link").symlink_to("a.py")
    commit(world.build, "modes")

    plan = world.plan()
    apply_promotion(plan)

    assert "delta_console/run.sh" in plan.replaced
    paths = tree(world.repo)
    assert paths["delta_console/run.sh"] == "100755"
    assert paths["delta_console/tool.sh"] == "100755"
    assert paths["delta_console/link"] == "120000"
    assert os.readlink(world.repo / "delta_console/link") == "a.py"


def test_promotion_6_run_state_is_neither_refused_nor_carried(tmp_path):
    world = make_world(tmp_path)

    plan = world.plan()
    apply_promotion(plan)

    assert ".claude/run.jsonl" in tracked_paths(world.build)
    assert ".claude/run.jsonl" not in [*plan.added, *plan.replaced, *plan.deleted]
    assert ".claude/run.jsonl" not in tree(world.repo)


def test_promotion_7_an_empty_carry_commits_and_stages_nothing(tmp_path):
    files = {"delta_console/a.py": "A = 1\n"}
    world = make_world(tmp_path, repo_files=files, build_files=files)
    write(world.repo, {"scripts/loose.sh": "mine\n"})

    world.promote()

    assert git(world.repo, "rev-parse", "HEAD^").stdout.strip() == world.close
    assert git(world.repo, "diff", "--name-only", "HEAD^", "HEAD").stdout == ""
    assert message_of(world.repo).endswith(f"Promoted-Build: {BUILD}")
    assert status(world.repo) == "?? scripts/\n"


# --- The refusals --------------------------------------------------------------------------------


def test_refusal_8_a_path_given_for_a_name(tmp_path):
    world = make_world(tmp_path)
    before = snapshot(world.repo)

    with pytest.raises(ValueError, match="named, not given by path"):
        world.plan(f"data/{BUILD}")

    assert snapshot(world.repo) == before


@pytest.mark.parametrize("name", ["", ".", "..", "a/b"])
def test_refusal_1_invalid_names(tmp_path, name):
    with pytest.raises(ValueError, match="named, not given by path"):
        build_dir_of(tmp_path, name)


def test_refusal_62_no_build_directory(tmp_path):
    with pytest.raises(ValueError) as error:
        plan_promotion(tmp_path, "nope", tmp_path / "not-a-repo")

    assert str(error.value) == f"no build nope under {tmp_path}/data/"


def test_refusal_8_no_source_record(tmp_path):
    world = make_world(tmp_path)
    git(world.build, "rm", "-q", ".ai/source_root")
    commit(world.build, "no record")

    refused(world, "not a satellite build")


def test_refusal_8_another_source(tmp_path):
    world = make_world(tmp_path)
    other = tmp_path / "elsewhere"
    write(world.build, {".ai/source_root": f"{other}\n"})
    commit(world.build, "another record")

    refused(world, f"was built from {other}")


def test_refusal_8_no_close_packet(tmp_path):
    refused(make_world(tmp_path, close=False), f"no Close-Packet: {BUILD} commit")


def test_refusal_8_a_superseded_build(tmp_path):
    world = make_world(tmp_path, close=False)
    packet = commit(world.repo, f"close\n\nClose-Packet: {BUILD}\nSuperseded-By: b2")

    refused(world, f"the close packet {packet[:12]} of {BUILD} is superseded by b2")


def test_refusal_8_another_branch(tmp_path):
    world = make_world(tmp_path)
    git(world.repo, "checkout", "-q", "-b", "feature")

    refused(world, "is on feature, not its working branch main")


def test_refusal_8_modified_tracked_files(tmp_path):
    world = make_world(tmp_path)
    for name in ("README.md", MANIFEST_FILENAME):
        with (world.repo / name).open("a") as handle:
            handle.write("# edit\n")

    refused(world, "is not clean:  M README.md,  M hard-assets.toml")


def test_refusal_50_a_work_tree_edit(tmp_path):
    world = make_world(tmp_path)
    write(world.repo, {"README.md": "edited\n"})

    refused(world, "is not clean:  M README.md")


def test_refusal_50_a_staged_edit(tmp_path):
    world = make_world(tmp_path)
    write(world.repo, {"README.md": "edited\n"})
    git(world.repo, "add", "README.md")

    refused(world, "is not clean: M  README.md")


def test_refusal_50_a_staged_new_file(tmp_path):
    world = make_world(tmp_path)
    write(world.repo, {"scripts/new.sh": "new\n"})
    git(world.repo, "add", "scripts/new.sh")

    refused(world, "is not clean: A  scripts/new.sh")


def test_refusal_8_a_staged_rename_is_named_once(tmp_path):
    world = make_world(tmp_path)
    git(world.repo, "mv", "docs/guide.md", "docs/manual.md")

    refused(world, "is not clean: R  docs/manual.md")


def test_refusal_8_untracked_under_build_owned_paths(tmp_path):
    world = make_world(tmp_path)
    write(world.repo, {"delta_console/loose_a.py": "", "delta_console/loose_b.py": ""})

    refused(
        world,
        "is not clean: untracked under build-owned paths: "
        "delta_console/loose_a.py, delta_console/loose_b.py",
    )


def test_refusal_8_untracked_under_no_rule(tmp_path):
    world = make_world(tmp_path)
    write(world.repo, {"stray-a.txt": "", "stray-b.txt": ""})

    refused(
        world,
        "is not clean: untracked, and no rule of hard-assets.toml classifies: "
        "stray-a.txt, stray-b.txt",
    )


def test_refusal_8_a_dirty_build(tmp_path):
    world = make_world(tmp_path)
    write(world.build, {"delta_console/a.py": "A = 3\n"})
    before = snapshot(world.repo)

    with pytest.raises(ValueError, match="uncommitted changes.*delta_console/a.py"):
        world.plan()

    assert snapshot(world.repo) == before


def test_refusal_8_an_unclassified_build_path(tmp_path):
    world = make_world(tmp_path, build_files={**BUILD_FILES, "odd.txt": ""})

    refused(world, "no rule of hard-assets.toml classifies: odd.txt (build)")


def test_refusal_8_an_unclassified_repository_path(tmp_path):
    world = make_world(tmp_path, repo_files={**REPO_FILES, "odd.txt": ""})

    refused(world, "no rule of hard-assets.toml classifies: odd.txt (repository)")


def test_refusal_51_another_builds_close_packet_does_not_count(tmp_path):
    world = make_world(tmp_path, close=False)
    commit(world.repo, "close\n\nClose-Packet: other")

    refused(world, f"no Close-Packet: {BUILD} commit")


def test_refusal_52_the_branch_comes_before_the_close_packet(tmp_path):
    world = make_world(tmp_path, close=False)
    git(world.repo, "checkout", "-q", "-b", "feature")

    refused(world, "is on feature, not its working branch main")


def test_refusal_52_the_manifests_branch(tmp_path):
    manifest = MANIFEST.replace('"v1"\n', '"v1"\nbranch = "trunk"\n')

    refused(make_world(tmp_path, manifest=manifest), "is on main, not its working branch trunk")


def test_refusal_52_the_close_packet_comes_before_classification(tmp_path):
    world = make_world(tmp_path, build_files={**BUILD_FILES, "odd.txt": ""}, close=False)

    refused(world, f"no Close-Packet: {BUILD} commit")


def test_refusal_64_the_newest_close_packet_is_read(tmp_path):
    world = make_world(tmp_path, close=False)
    commit(world.repo, f"old\n\nClose-Packet: {BUILD}\nSuperseded-By: b2")
    newest = commit(world.repo, f"new\n\nClose-Packet: {BUILD}")
    commit(world.repo, "later work")

    assert world.plan().close_packet == newest


def test_refusal_5_a_close_packet_merged_from_a_side_branch(tmp_path):
    world = make_world(tmp_path, close=False)
    git(world.repo, "checkout", "-q", "-b", "side")
    packet = commit(world.repo, f"close\n\nClose-Packet: {BUILD}")
    git(world.repo, "checkout", "-q", "main")
    git(world.repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")

    assert world.plan().close_packet == packet


def test_refusal_65_untracked_build_files_do_not_refuse(tmp_path):
    world = make_world(tmp_path)
    write(world.build, {"scratch.txt": "notes\n"})

    plan = world.plan()

    assert "scratch.txt" not in [*plan.added, *plan.replaced]


def test_the_carry_seam_reads_through_read_and_runs_no_layout_check(tmp_path):
    world = make_world(
        tmp_path,
        repo_files={**REPO_FILES, ".ai/_directives/Alpha.contract.md": contract(("delta_console/a.py",))},
    )

    def read(path):
        return satellite.CarryFile(path, b"from read\n", 0o100644)

    plan = plan_carry_into(
        BUILD,
        world.repo,
        world.build,
        load_satellite_manifest(world.repo),
        ["delta_console/a.py", "delta_console/unowned.py", ".claude/run.jsonl"],
        read,
    )

    assert plan.added == ["delta_console/unowned.py"]
    assert plan.replaced == ["delta_console/a.py"]
    assert plan.carried_files["delta_console/a.py"].data == b"from read\n"
    assert (plan.plan_source, plan.plan_source_why, plan.records) == (None, "", None)
    assert plan.planned_from == [("Alpha", world.source)]


# --- The layout and the seed ---------------------------------------------------------------------

ALPHA = contract(("delta_console/a.py", "tests/test_a.py"))
BETA = contract(("delta_console/b.py",))
BETA_LISTED = contract(("delta_console/b.py",), ("from delta_console.a import f",))
LAYOUT_BUILD = {
    "delta_console/a.py": "def f():\n    return 1\n",
    "delta_console/b.py": "B = 1\n",
    "tests/test_a.py": "A = 1\n",
}
IMPORTING = {**LAYOUT_BUILD, "delta_console/b.py": "from delta_console.a import f\n"}


def layout_world(tmp_path, build_files=None, beta=BETA, alpha=ALPHA, **kwargs) -> World:
    repo_files = {
        ".ai/_directives/Alpha.contract.md": alpha,
        ".ai/_directives/Beta.contract.md": beta,
    }
    return make_world(
        tmp_path, repo_files=repo_files, build_files=build_files or LAYOUT_BUILD, **kwargs
    )


def test_layout_39a_an_unowned_file(tmp_path, capsys):
    world = layout_world(tmp_path, {**LAYOUT_BUILD, "delta_console/c.py": "C = 1\n"})
    before = snapshot(world.repo)
    argv = ["promote", "satellite", "--build", BUILD, "--repo", str(world.repo), "--dry-run"]

    assert main([*argv, "--framework-root", str(world.root)]) == 2

    assert "delta_console/c.py" in capsys.readouterr().err
    with pytest.raises(ValueError, match="delta_console/c.py"):
        world.plan()
    assert snapshot(world.repo) == before


def test_layout_39b_an_unlisted_import(tmp_path):
    world = layout_world(tmp_path, IMPORTING)

    with pytest.raises(ValueError) as error:
        world.plan()

    for named in ("delta_console/b.py", "delta_console.a", " f "):
        assert named in str(error.value)


def test_layout_39c_a_listed_import(tmp_path):
    layout_world(tmp_path, IMPORTING, beta=BETA_LISTED).promote()


def test_layout_39d_an_entry_added_after_the_plan_source_admits_nothing(tmp_path):
    world = layout_world(tmp_path, IMPORTING)
    write(world.repo, {".ai/_directives/Beta.contract.md": BETA_LISTED})
    commit(world.repo, "amend Beta")

    with pytest.raises(ValueError, match=f"directives at {world.source[:12]} "):
        world.plan()


def test_layout_39e_directives_with_no_owned_block(tmp_path):
    world = layout_world(
        tmp_path,
        {**LAYOUT_BUILD, "delta_console/c.py": "C = 1\n"},
        alpha=contract(),
        beta=contract(),
    )

    world.promote()


def test_layout_39f_only_eight_findings_are_named(tmp_path):
    extra = {f"delta_console/x{n}.py": "X = 1\n" for n in range(10)}
    world = layout_world(tmp_path, {**LAYOUT_BUILD, **extra})
    findings = "; ".join(f"delta_console/x{n}.py: no directive's §8.1 owns it" for n in range(8))

    refused(
        world,
        f"the layout check fails for {BUILD} against the directives at {world.source[:12]} "
        f"(10 finding(s)): {findings}; … 2 more",
    )


def test_layout_39g_with_no_plan_source_head_is_read(tmp_path):
    world = layout_world(tmp_path, {**LAYOUT_BUILD, "delta_console/c.py": "C = 1\n"}, stems=())

    with pytest.raises(ValueError) as error:
        world.plan()

    assert f"against the directives at {head(world.repo)[:12]} " in str(error.value)
    assert "delta_console/c.py" in str(error.value)


def seeded_world(tmp_path) -> World:
    world = make_world(
        tmp_path, build_files={**BUILD_FILES, "pkg/c1.py": "one\n", "pkg/c2.py": "two\n"}
    )
    lines = "".join(
        f"{git(world.build, 'rev-parse', f'HEAD:{path}').stdout.strip()}  {path}\n"
        for path in ("pkg/c1.py", "pkg/c2.py")
    )
    write(world.build, {".ai/carried": lines})
    commit(world.build, "seed: carry 2 file(s)")
    return world


def test_seed_40a_an_edited_carried_file(tmp_path, capsys):
    world = seeded_world(tmp_path)
    write(world.build, {"pkg/c1.py": "edited\n"})
    commit(world.build, "edit")
    message = f"carried path(s) changed in {BUILD} since its seed: pkg/c1.py"
    argv = ["promote", "satellite", "--build", BUILD, "--repo", str(world.repo), "--dry-run"]

    assert main([*argv, "--framework-root", str(world.root)]) == 2

    assert capsys.readouterr().err == f"error: {message}\n"
    refused(world, message)


def test_seed_40b_a_deleted_carried_file(tmp_path):
    world = seeded_world(tmp_path)
    git(world.build, "rm", "-q", "pkg/c1.py")
    commit(world.build, "delete")

    refused(world, f"carried path(s) changed in {BUILD} since its seed: pkg/c1.py (missing)")


def test_seed_40c_unchanged_carried_files(tmp_path):
    seeded_world(tmp_path).promote()


def test_seed_40d_no_listing(tmp_path):
    world = make_world(tmp_path)

    assert not (world.build / ".ai/carried").exists()
    world.promote()


def test_seed_54_several_changed_files(tmp_path):
    world = seeded_world(tmp_path)
    write(world.build, {"pkg/c1.py": "x\n", "pkg/c2.py": "y\n"})
    commit(world.build, "edit both")

    refused(world, f"carried path(s) changed in {BUILD} since its seed: pkg/c1.py, pkg/c2.py")


# --- The plan source -----------------------------------------------------------------------------

A, B, C = "a" * 40, "b" * 40, "c" * 40


def test_plan_source_why_there_is_none():
    assert plan_source([]) == (None, "the build has no plan: commit")
    assert plan_source([("X", None), ("Y", A), ("Z", None)]) == (
        None,
        "X, Z records no Source-Commit",
    )
    assert plan_source([("X", A), ("Y", B)]) == (
        None,
        f"the plan commits read different commits (X {'a' * 12}, Y {'b' * 12})",
    )


def test_plan_source_moves_along_descending_hand_edits():
    order = [A, B, C]

    def is_ancestor(older, newer):
        return order.index(older) <= order.index(newer)

    assert plan_source([("X", A)], (("h1", B), ("h2", C)), is_ancestor) == (C, "")
    assert plan_source([("X", A)], (("h1", C), ("h2", B)), is_ancestor) == (
        None,
        f"the hand-edit h2 records Source-Commit: {'b' * 12}, which does not descend from "
        f"{'c' * 12}",
    )


def test_directives_33_a_hand_edit_with_no_trailer(tmp_path):
    world = make_world(tmp_path)
    commit(world.build, f"plan: Release, {BUILD} plan review rows R1-R10")

    assert world.plan().plan_source == world.source


def test_directives_a_hand_edit_moves_the_plan_source(tmp_path):
    world = make_world(tmp_path)
    later = commit(world.repo, "amend")
    commit(world.build, f"plan: Release, {BUILD} plan review rows\n\nSource-Commit: {later}")

    plan = world.plan()

    assert plan.plan_source == later
    assert plan.planned_from == [("Alpha", world.source)]


def test_plan_source_42_the_repositorys_log_is_never_read(tmp_path):
    world = make_world(tmp_path)
    write(world.repo, {"docs/guide.md": "amended\n"})
    later = commit(world.repo, "plan: edit the Alpha rows")
    later = commit(world.repo, f"plan: edit the Alpha rows\n\nSource-Commit: {later}")

    assert read_plan_source(world.repo, world.build) == (world.source, "")
    plan = world.plan()
    assert plan.plan_source == world.source
    assert f"Plan-Source: {world.source}" in plan.message().splitlines()
    assert later not in plan.message().split("Plan-Source: ")[1]


def off_branch(world: World) -> str:
    git(world.repo, "checkout", "-q", "-b", "side")
    write(world.repo, {"docs/side.md": "side\n"})
    sha = commit(world.repo, "side work")
    git(world.repo, "checkout", "-q", "main")
    return sha


def test_directives_35_a_hand_edit_off_the_working_branch(tmp_path):
    world = make_world(tmp_path)
    side = off_branch(world)
    edit = commit(world.build, f"plan: Release, rows\n\nSource-Commit: {side}")

    refused(
        world,
        f"the plan commit {edit[:12]} records Source-Commit: {side}, which is not an ancestor "
        f"of {world.repo}'s HEAD",
    )


def test_directives_35_a_synthesis_commit_off_the_working_branch(tmp_path):
    world = make_world(tmp_path, stems=())
    side = off_branch(world)
    commit(world.build, f"plan: Alpha\n\nSource-Commit: {side}")

    refused(
        world,
        f"the plan commit Alpha records Source-Commit: {side}, which is not an ancestor of "
        f"{world.repo}'s HEAD",
    )


# --- Triage, gates and messages ------------------------------------------------------------------


def test_triage_45_ordered_by_path(tmp_path):
    repo_files = {f"delta_console/{n}.py": "1\n" for n in "abkm"}
    build_files = {f"delta_console/{n}.py": "2\n" for n in "am"}
    plan = make_world(tmp_path, repo_files=repo_files, build_files=build_files).plan()

    assert plan.triage() == [
        "replace delta_console/a.py",
        "delete  delta_console/b.py",
        "delete  delta_console/k.py",
        "replace delta_console/m.py",
    ]


def gated(tmp_path, report: str, stems=("Alpha",)) -> World:
    world = make_world(tmp_path, stems=stems)
    write(world.repo, {f".ai/reports/GATE_{stem}_{BUILD}.md": report for stem in stems})
    write(world.repo, {".ai/reports/GATE_Alpha_other.md": report})
    commit(world.repo, "gate reports")
    return world


def test_gates_46_sorted_by_report_name(tmp_path):
    plan = gated(tmp_path, "**Overall Result:** PASS\n", stems=("Beta", "Alpha")).plan()

    assert plan.gates == [(f"GATE_Alpha_{BUILD}.md", "PASS"), (f"GATE_Beta_{BUILD}.md", "PASS")]
    assert (
        f"Gates: GATE_Alpha_{BUILD}.md PASS; GATE_Beta_{BUILD}.md PASS."
        in plan.message().splitlines()
    )


def test_gates_53_an_unaccepted_fail(tmp_path):
    plan = gated(tmp_path, "**Overall Result:** FAIL\n").plan()

    assert plan.gates == [(f"GATE_Alpha_{BUILD}.md", "FAIL")]
    assert f"Gates: GATE_Alpha_{BUILD}.md FAIL." in plan.message().splitlines()


# --- Deletions and replacements ------------------------------------------------------------------


def test_promotion_55_emptied_directories_are_removed(tmp_path):
    world = make_world(
        tmp_path,
        repo_files={**REPO_FILES, "pkg/keep.py": "k\n", "pkg/sub/deep/only.py": "o\n"},
        build_files={**BUILD_FILES, "pkg/keep.py": "k\n"},
    )

    world.promote()

    assert not (world.repo / "pkg/sub").exists()
    assert (world.repo / "pkg").is_dir()


def test_promotion_56a_a_lost_executable_bit(tmp_path):
    world = make_world(tmp_path)
    (world.repo / "delta_console/same.py").chmod(0o755)
    commit(world.repo, "executable")

    plan = world.plan()
    apply_promotion(plan)

    assert "delta_console/same.py" in plan.replaced
    listed = git(world.repo, "ls-files", "-s", "delta_console/same.py").stdout
    assert listed.split()[0] == "100644"


def linked(root: Path, target: str) -> None:
    (root / "delta_console/same.py").unlink()
    (root / "delta_console/same.py").symlink_to(target)
    commit(root, "a link")


def test_promotion_56b_a_file_replaced_by_a_link(tmp_path):
    world = make_world(tmp_path, repo_files={**REPO_FILES, "delta_console/same.py": "t"})
    linked(world.build, "t")

    plan = world.plan()
    apply_promotion(plan)

    assert "delta_console/same.py" in plan.replaced
    assert tree(world.repo)["delta_console/same.py"] == "120000"
    assert os.readlink(world.repo / "delta_console/same.py") == "t"


def test_promotion_56b_a_link_replaced_by_a_file(tmp_path):
    world = make_world(tmp_path, build_files={**BUILD_FILES, "delta_console/same.py": "t"})
    linked(world.repo, "t")
    commit(world.repo, f"close again\n\nClose-Packet: {BUILD}")

    plan = world.plan()
    apply_promotion(plan)

    assert "delta_console/same.py" in plan.replaced
    assert tree(world.repo)["delta_console/same.py"] == "100644"
    assert not (world.repo / "delta_console/same.py").is_symlink()
    assert not (world.repo / "delta_console/t").exists()


def test_nothing_is_written_through_a_linked_directory(tmp_path):
    # `docs` is the repository's own link; the build holds a build-owned path beneath it.
    linked_rules = """
[[rule]]
paths = ["docs/x/**"]
promote = "drop"
publish = true
reason = "built"

[[rule]]
paths = ["docs"]
promote = "carry"
source = "parent"
publish = false
reason = "the repository's own"
"""
    manifest = '[satellite]\nthreshold = "v1"\n' + linked_rules + OWN_RULE + BUILT_RULE
    world = make_world(
        tmp_path, manifest=manifest, build_files={**BUILD_FILES, "docs/x/new.py": "n\n"}
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.rmtree(world.repo / "docs")
    (world.repo / "docs").symlink_to(outside)
    commit(world.repo, "docs is a link")
    plan = world.plan()
    before = snapshot(world.repo)

    with pytest.raises(RuntimeError, match="is a symlink"):
        apply_promotion(plan)

    assert list(outside.iterdir()) == []
    assert snapshot(world.repo) == before
    assert (world.repo / "delta_console/old.py").exists()


def test_promotion_63_one_add_then_the_commit(tmp_path, monkeypatch):
    world = make_world(tmp_path, build_files={**BUILD_FILES, "pkg/[ab]x.py": "glob\n"})
    plan = world.plan()
    calls = []
    real = subprocess.run

    def spy(cmd, *args, **kwargs):
        calls.append((cmd, kwargs.get("input")))
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)

    apply_promotion(plan)

    add = ["git", "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"]
    commit_argv = ["git", "commit", "--allow-empty", "-F", "-"]
    argvs = [cmd for cmd, _ in calls]
    assert [cmd for cmd in argvs if cmd[1] in ("add", "commit")] == [add, commit_argv]
    assert sorted(calls[argvs.index(add)][1].split(b"\0")) == [
        b":(literal)delta_console/a.py",
        b":(literal)delta_console/new.py",
        b":(literal)delta_console/old.py",
        b":(literal)pkg/[ab]x.py",
    ]


def test_promotion_10_with_the_build_deleted_after_planning(tmp_path):
    world = make_world(tmp_path)
    plan = world.plan()
    shutil.rmtree(world.build)

    apply_promotion(plan)

    assert committed(world.repo, "delta_console/new.py") == "NEW = 1\n"


# --- The records ---------------------------------------------------------------------------------

RECORD_REPO = {"README.md": "r\n", "delta_console/a.py": "A = 1\n"}
RECORD_BUILD = {"delta_console/a.py": "A = 1\n", **MILESTONES}


def records_world(tmp_path, *, build_files=None, **kwargs) -> World:
    return make_world(
        tmp_path, repo_files=RECORD_REPO, build_files=build_files or RECORD_BUILD, **kwargs
    )


@pytest.mark.parametrize(
    ("old", "new"), [("pkg/Thing.py", "pkg/thing.py"), ("pkg/Sub/a.py", "pkg/sub/a.py")]
)
def test_a_move_that_changes_only_the_case_is_committed_under_the_new_name(tmp_path, old, new):
    world = make_world(
        tmp_path,
        repo_files={**REPO_FILES, old: "OLD = 1\n"},
        build_files={**BUILD_FILES, new: "NEW = 1\n"},
    )

    world.promote()

    held = tree(world.repo)
    assert new in held and old not in held
    assert committed(world.repo, new) == "NEW = 1\n"
    assert status(world.repo) == ""


def test_records_80a_the_records_carried(tmp_path):
    world = records_world(tmp_path)

    plan = world.plan()
    apply_promotion(plan)

    assert [file.path for file in plan.records.added] == RECORDS
    assert [path for path in tree(world.repo) if path.startswith(".ai/")] == RECORDS
    for path, source in zip(
        RECORDS,
        (
            ".ai/milestones/MILESTONE_1.md",
            ".ai/milestones/MILESTONE_PLAN_Alpha.md",
            ".ai/RETROSPECTIVE.md",
        ),
    ):
        assert committed(world.repo, path) == MILESTONES[source]
    assert f"Records: 3 file(s) under .ai/reports/builds/{BUILD}." in message_of(world.repo)


def test_records_80a_the_bytes_are_the_committed_ones(tmp_path):
    world = records_world(tmp_path)
    write(world.build, {".ai/RETROSPECTIVE.md": "an uncommitted edit\n"})

    records = plan_records(BUILD, world.repo, world.build, load_satellite_manifest(world.repo))

    assert [(file.path, file.data) for file in records.added][-1] == (RECORDS[2], b"retro\n")


def test_a_file_under_data_is_no_build(tmp_path):
    write(tmp_path, {"data/f": "x"})
    with pytest.raises(ValueError, match="no build f under"):
        build_dir_of(tmp_path, "f")


def test_records_80b_a_published_destination(tmp_path):
    published = RECORDS_RULE.replace("publish = false", "publish = true")
    manifest = '[satellite]\nthreshold = "v1"\n' + published + OWN_RULE + BUILT_RULE
    world = records_world(tmp_path, manifest=manifest)

    refused(
        world,
        f"the records of {BUILD} would not stay private: the first rule of hard-assets.toml for "
        f'{", ".join(RECORDS)} is not promote = "carry", source = "parent", publish = false',
    )


def test_records_80c_other_bytes_are_never_rewritten(tmp_path):
    world = records_world(tmp_path)
    write(world.repo, {RECORDS[0]: "other\n"})
    suffix = ": a build's records are never rewritten"

    refused(world, f"{world.repo} already holds other bytes at {RECORDS[0]}{suffix}")

    write(world.repo, {RECORDS[2]: "other\n"})
    refused(
        world, f"{world.repo} already holds other bytes at {RECORDS[0]}, {RECORDS[2]}{suffix}"
    )


def test_records_80d_one_already_there(tmp_path):
    world = records_world(tmp_path)
    write(world.repo, {RECORDS[0]: "one\n"})
    commit(world.repo, "the first record")
    write(world.repo, {RECORDS[2]: "retro\n"})

    plan = world.plan()

    assert plan.records.unchanged == [RECORDS[0]]
    assert [file.path for file in plan.records.added] == RECORDS[1:]
    assert plan.untracked == []
    assert (
        f"Records: 2 file(s) under .ai/reports/builds/{BUILD}, 1 already there."
        in plan.message().splitlines()
    )
    apply_promotion(plan)
    assert status(world.repo) == ""


def test_records_80f_no_rule_over_the_records(tmp_path):
    own = OWN_RULE.replace('".ai/**"', '".ai/source_root"')
    manifest = '[satellite]\nthreshold = "v1"\n' + own + BUILT_RULE
    world = records_world(tmp_path, manifest=manifest)
    before = snapshot(world.repo)

    with pytest.raises(ValueError, match="would not stay private") as planned:
        world.plan()
    with pytest.raises(ValueError, match="would not stay private") as recorded:
        plan_records(BUILD, world.repo, world.build, load_satellite_manifest(world.repo))

    for path in RECORDS:
        assert path in str(planned.value)
        assert path in str(recorded.value)
    assert snapshot(world.repo) == before


def test_records_80g_an_executable_is_a_record_and_a_link_is_none(tmp_path):
    world = records_world(tmp_path)
    (world.build / ".ai/milestones/MILESTONE_1.md").chmod(0o755)
    (world.build / ".ai/milestones/MILESTONE_2.md").symlink_to("MILESTONE_1.md")
    commit(world.build, "modes")

    plan = world.plan()
    apply_promotion(plan)

    assert [file.path for file in plan.records.added] == RECORDS
    assert tree(world.repo)[RECORDS[0]] == "100644"


def test_records_summary_with_none():
    assert satellite.BuildRecords(BUILD, Path("."), "d", [], []).summary() == "none"


def test_records_81a_committed_alone(tmp_path):
    world = records_world(tmp_path)
    write(world.repo, {"scripts/other.sh": "other\n"})
    git(world.repo, "add", "scripts/other.sh")

    sha = apply_records(plan_records_commit(world.root, BUILD, world.repo))

    assert sha == head(world.repo)
    assert git(world.repo, "rev-parse", "HEAD^").stdout.strip() == world.close
    changed = git(world.repo, "diff", "--name-only", "HEAD^", "HEAD").stdout.splitlines()
    assert changed == RECORDS
    assert message_of(world.repo) == f"Add the milestones and retrospective of {BUILD}"
    assert status(world.repo) == "A  scripts/other.sh\n"


def test_records_81b_a_rerun_adds_nothing(tmp_path):
    world = records_world(tmp_path)
    apply_records(plan_records_commit(world.root, BUILD, world.repo))

    with pytest.raises(ValueError, match="nothing to add"):
        plan_records_commit(world.root, BUILD, world.repo)


def test_records_81b_a_build_with_nothing_to_record(tmp_path):
    world = make_world(tmp_path)

    with pytest.raises(ValueError) as error:
        plan_records_commit(world.root, BUILD, world.repo)

    assert str(error.value) == (
        f"nothing to add: {BUILD} has no committed milestones or retrospective"
    )


def test_records_81b_no_close_packet(tmp_path):
    world = records_world(tmp_path, close=False)

    with pytest.raises(ValueError) as error:
        plan_records_commit(world.root, BUILD, world.repo)

    assert str(error.value) == f"no Close-Packet: {BUILD} commit"


def test_records_81b_another_branch(tmp_path):
    world = records_world(tmp_path)
    git(world.repo, "checkout", "-q", "-b", "feature")

    with pytest.raises(ValueError) as error:
        plan_records_commit(world.root, BUILD, world.repo)

    assert str(error.value) == "is on feature, not its working branch main"


# --- Releases: helpers ---------------------------------------------------------------------------


def rule(paths: str, publish: str, *, promote: str = "carry", docs: bool = False) -> str:
    source = "" if promote == "drop" else 'source = "parent"\n'
    return (
        f'\n[[rule]]\npaths = [{paths}]\npromote = "{promote}"\n{source}publish = {publish}\n'
        + ("docs = true\n" if docs else "")
        + 'reason = "r"\n'
    )


PRIVATE_RULE = rule('".ai/**", "docs/**", "private/**", "pages/draft.md"', "false")
PUBLIC_RULE = rule(
    '"README.md", "hard-assets.toml", "LICENSE", "pyproject.toml", "pages/**"', "true"
)
CODE_RULE = rule('"pkg/**", "delta_console/**"', "true", promote="drop")
PLAN_RULE = rule('".ai/_directives/**"', '"plan"')


def release_manifest(*first: str, table: str = "") -> str:
    """The base manifest, with `first` ahead of its rules and `table` added to [satellite]."""
    head_ = f'[satellite]\nthreshold = "v1"\n{table}'
    return head_ + "".join(first) + RECORDS_RULE + PRIVATE_RULE + PUBLIC_RULE + CODE_RULE


RELEASE_REPO = {
    "README.md": "readme\n",
    "LICENSE": "license v1\n",
    "docs/x.md": "x\n",
    "delta_console/a.py": "A = 1\n",
    ".ai/_directives/Alpha.md": "alpha v1\n",
}
RELEASE_BUILD = {"delta_console/a.py": "A = 2\n"}
ALPHA_MD = ".ai/_directives/Alpha.md"


def unpromoted(tmp_path, *, manifest=None, files=None, **kwargs) -> World:
    return make_world(
        tmp_path,
        manifest=manifest or release_manifest(),
        repo_files={**RELEASE_REPO, **(files or {})},
        build_files=RELEASE_BUILD,
        **kwargs,
    )


def promoted(tmp_path, **kwargs) -> tuple[World, str]:
    """A satellite with the build promoted into it, and the promotion."""
    world = unpromoted(tmp_path, **kwargs)
    return world, world.promote()


def change(world: World, files: dict[str, str], message: str = "repository work") -> str:
    write(world.repo, files)
    return commit(world.repo, message)


def release(world: World, tag: str, commit_: str | None = None) -> str:
    return apply_release(plan_release(world.repo, tag, commit_))


def refs(repo: Path) -> str:
    listing = git(repo, "for-each-ref", "--format=%(refname) %(objectname)").stdout
    return listing + head(repo) + status(repo)


def rev(repo: Path, name: str) -> str:
    return git(repo, "rev-parse", name).stdout.strip()


def has_ref(repo: Path, name: str) -> bool:
    return git(repo, "rev-parse", "--verify", "-q", name, check=False).returncode == 0


def parents(repo: Path, sha: str) -> list[str]:
    return git(repo, "log", "-1", "--format=%P", sha).stdout.split()


def trailer(repo: Path, sha: str, key: str) -> str:
    return git(repo, "log", "-1", f"--format=%(trailers:key={key},valueonly)", sha).stdout.strip()


def files_at(repo: Path, sha: str) -> dict[str, str]:
    """`{path: blob}` of a commit's tree."""
    listing = git(repo, "ls-tree", "-r", "-z", "--full-tree", sha).stdout.split("\0")
    return {line.split("\t", 1)[1]: line.split()[2] for line in listing if line}


def show(repo: Path, sha: str, path: str) -> str:
    return git(repo, "show", f"{sha}:{path}").stdout


def index_of(repo: Path) -> str:
    return git(repo, "ls-files", "-s").stdout


def release_refused(world: World, *expected: str, tag: str = "v9", commit_=None) -> str:
    """`plan_release` is refused naming every one of `expected`, with every ref unchanged."""
    before = refs(world.repo)
    with pytest.raises(ValueError) as error:
        plan_release(world.repo, tag, commit_)
    for part in expected:
        assert part in str(error.value)
    assert refs(world.repo) == before
    return str(error.value)


def docs_refused(world: World, *expected: str, commit_=None) -> str:
    before = refs(world.repo)
    with pytest.raises(ValueError) as error:
        plan_docs_release(world.repo, commit_)
    for part in expected:
        assert part in str(error.value)
    assert refs(world.repo) == before
    return str(error.value)


def release_argv(world: World, *argv: str) -> list[str]:
    return ["promote", "release", "--repo", str(world.repo), *argv]


def push(world: World, tmp_path: Path, remote: str, *refspecs: str) -> None:
    bare = tmp_path / f"{remote}.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(world.repo, "remote", "add", remote, str(bare))
    _REAL_RUN(
        ["git", "push", "-q", remote, *refspecs],
        cwd=world.repo, check=True, capture_output=True, timeout=10,
    )


# --- Releases: the data --------------------------------------------------------------------------


def test_release_data_renders():
    assert Claim("R.md", 3, "a/b", "home path").render() == "R.md:3: a/b (home path)"
    assert DocsChange("a", "changed", 2, 0).render() == "changed a (+2 -0)"
    assert DocsChange("a", "added").render() == "added a (binary)"
    assert (satellite.DOCS_SOURCE_TRAILER, satellite.RELEASE_SOURCE_TRAILER) == (
        "Docs-Source", "Release-Source",
    )
    assert satellite.PROMOTION_COMMIT_TRAILER == "Promotion-Commit"
    assert (satellite.DOCS_ADDED, satellite.DOCS_CHANGED, satellite.DOCS_DELETED) == (
        "added", "changed", "deleted",
    )


def test_release_messages():
    plan = Release(Path("."), "v1", "main", "release", A, B, "b1", [], None)

    assert plan.message() == (
        f"release: v1\n\nThe promotion of b1, released from {'a' * 12}.\n\n"
        f"Promotion-Commit: {B}\nRelease-Source: {A}"
    )
    assert plan.claims_summary() == "no references outside the published tree"
    plan.plan_source, plan.claims = C, [Claim("R", 1, "t", "home path")] * 2
    assert plan.message().endswith(f"Release-Source: {A}\nPlan-Source: {C}")
    assert plan.claims_summary() == "2 reference(s) outside the published tree"

    docs = DocsRelease(Path("."), "main", "release", A, B, [], [])
    assert docs.message() == (
        f"release: the docs of {'a' * 12}\n\nThe docs paths of {'a' * 12} on {'b' * 12}; no tag."
        f"\n\nDocs-Source: {A}"
    )


def test_claim_tokens():
    line = (
        "See `./docs/a.md# x` and `pkg/ b` then [t](./docs/b.md#frag \"Title\") or "
        "[u](<c d.md>), `https://x.org/p` [m](mailto:a@b.c) `docs/a.md` docs/prose.md `./` `#top`"
    )

    assert claim_tokens(line) == ["docs/a.md", "x", "pkg", "b", "docs/b.md", "c d.md"]
    assert claim_tokens("[ref]: ././docs/ref.md#part") == ["docs/ref.md"]
    for no_token in ("```", "```bash", "~~~", "# docs/x.md", "[^1]: note", "see docs/x.md"):
        assert claim_tokens(no_token) == [], no_token


# --- Releases: the tagged release ----------------------------------------------------------------


def test_release_11_the_first_release(tmp_path):
    world, promotion = promoted(tmp_path)
    before = (head(world.repo), status(world.repo), index_of(world.repo))

    sha = release(world, "v1")

    assert parents(world.repo, sha) == []
    tracked = files_at(world.repo, promotion)
    assert files_at(world.repo, sha) == {
        path: tracked[path]
        for path in ("LICENSE", "README.md", "delta_console/a.py", "hard-assets.toml")
    }
    assert trailer(world.repo, sha, "Promotion-Commit") == promotion
    assert trailer(world.repo, sha, "Release-Source") == promotion
    assert trailer(world.repo, sha, "Plan-Source") == world.source
    assert rev(world.repo, "refs/heads/release") == sha
    assert git(world.repo, "cat-file", "-t", "refs/tags/v1").stdout == "tag\n"
    assert rev(world.repo, "v1^{commit}") == sha
    assert (head(world.repo), status(world.repo), index_of(world.repo)) == before


def test_release_11_a_carry_commit_is_a_promotion_found_by_its_trailer(tmp_path):
    world, _ = promoted(tmp_path)
    carry = change(
        world,
        {"LICENSE": "carried\n"},
        "chore: carry the hard assets\n\nManifest: 1 carried.\n\n"
        "Parent wins (overwrote the build's copy):\n- LICENSE\n\nPromoted-Build: b7",
    )

    plan = plan_release(world.repo, "v1")

    assert (plan.promotion, plan.build) == (carry, "b7")


def test_release_11_a_subject_is_never_a_promotion(tmp_path):
    world, promotion = promoted(tmp_path)
    change(world, {"LICENSE": "x\n"}, "promote: b2's build-owned paths")

    assert plan_release(world.repo, "v1").promotion == promotion


def test_release_11_a_subject_alone_is_refused(tmp_path):
    world = unpromoted(tmp_path)
    change(world, {"LICENSE": "x\n"}, "promote: b2's build-owned paths")

    release_refused(world, "no promotion behind")


def test_release_12_a_second_release(tmp_path):
    world, promotion = promoted(tmp_path)
    first = release(world, "v1")
    tip = change(world, {"LICENSE": "license v2\n"})

    second = release(world, "v2")

    assert parents(world.repo, second) == [first]
    assert show(world.repo, second, "LICENSE") == "license v2\n"
    assert trailer(world.repo, second, "Promotion-Commit") == promotion
    assert trailer(world.repo, second, "Release-Source") == tip


def build_change_refused(world: World, promotion: str, owned: str, beside: str) -> None:
    message = release_refused(world, f"since the promotion {promotion} ({BUILD}): {owned}")
    assert beside not in message


def test_release_13a_a_build_owned_change(tmp_path):
    world, promotion = promoted(tmp_path)
    change(world, {"delta_console/a.py": "A = 3\n", "LICENSE": "new\n"})

    build_change_refused(world, promotion, "delta_console/a.py", "LICENSE")


def test_release_13b_reclassified_as_repository_owned(tmp_path):
    world, promotion = promoted(tmp_path)
    change(world, {"delta_console/a.py": "A = 3\n", "LICENSE": "new\n"})
    change(
        world,
        {MANIFEST_FILENAME: release_manifest(rule('"delta_console/**"', "true"))},
        "reclassify",
    )

    build_change_refused(world, promotion, "delta_console/a.py", "LICENSE")


def test_release_13c_build_owned_under_the_released_manifest_only(tmp_path):
    world, promotion = promoted(tmp_path)
    change(world, {"docs/x.md": "edited\n", "LICENSE": "new\n"})
    change(
        world,
        {MANIFEST_FILENAME: release_manifest(rule('"docs/**"', "true", promote="drop"))},
        "reclassify",
    )

    build_change_refused(world, promotion, "docs/x.md", "LICENSE")


def test_release_14_a_commit_behind_the_tip(tmp_path):
    world, promotion = promoted(tmp_path)
    change(world, {"LICENSE": "later\n"})
    release(world, "v1")

    assert release_refused(world, commit_=promotion) == "a release only moves forward"


def test_release_14_only_an_unpublished_change(tmp_path):
    world, _ = promoted(tmp_path)
    release(world, "v1")
    change(world, {"docs/x.md": "changed\n"})

    assert release_refused(world) == "nothing to release"


def test_release_15_no_promotion(tmp_path):
    release_refused(unpromoted(tmp_path), "no promotion behind")


def test_release_15_a_commit_off_the_working_branch(tmp_path):
    world, _ = promoted(tmp_path)
    side = off_branch(world)

    release_refused(world, side, "not an ancestor of refs/heads/main", commit_=side)


def test_release_15_a_commit_that_does_not_resolve(tmp_path):
    world, _ = promoted(tmp_path)

    release_refused(world, "does not resolve", commit_="nothing-here")


def test_release_15_an_already_released_commit(tmp_path):
    world, _ = promoted(tmp_path)
    release(world, "v1")

    release_refused(world, "already released")


def test_release_15_an_existing_tag(tmp_path):
    world, _ = promoted(tmp_path)
    git(world.repo, "tag", "v1")

    release_refused(world, "v1 already exists", tag="v1")


@pytest.mark.parametrize("tag", ["-v1", "v 1", "a..b", ""])
def test_release_15_an_invalid_tag(tmp_path, tag):
    world, _ = promoted(tmp_path)

    release_refused(world, "not a valid tag name", tag=tag)


def test_release_15_a_promotion_on_a_merged_side_branch(tmp_path):
    world = unpromoted(tmp_path)
    git(world.repo, "checkout", "-q", "-b", "side")
    change(world, {"LICENSE": "side\n"}, f"side\n\nPromoted-Build: {BUILD}")
    git(world.repo, "checkout", "-q", "main")
    git(world.repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")

    release_refused(world, "no promotion behind")


def test_release_15_the_release_branch_checked_out(tmp_path):
    world, _ = promoted(tmp_path)
    git(world.repo, "checkout", "-q", "-b", "release")

    release_refused(world, "has release checked out")


def test_release_15_an_unclassified_path(tmp_path):
    world, _ = promoted(tmp_path)
    change(world, {"stray.txt": "x\n"})

    release_refused(world, "classifies: stray.txt")


def test_release_16a_a_dry_run_writes_no_ref(tmp_path, capsys):
    world, _ = promoted(tmp_path)
    before = refs(world.repo)

    assert main(release_argv(world, "--tag", "v1", "--dry-run")) == 0

    assert "dry run — nothing written" in capsys.readouterr().out.splitlines()
    assert refs(world.repo) == before


def test_release_16b_no_framework_root(tmp_path, capsys):
    world, _ = promoted(tmp_path)
    assert "DELTA_FRAMEWORK_ROOT" not in os.environ

    assert main(release_argv(world, "--tag", "v1")) == 0

    sha = rev(world.repo, "refs/heads/release")
    assert f"released v1 as {sha} on release; nothing pushed" in capsys.readouterr().out


def test_release_16c_a_release_branch_made_after_the_plan(tmp_path):
    world, promotion = promoted(tmp_path)
    plan = plan_release(world.repo, "v1")
    git(world.repo, "branch", "release", promotion)

    with pytest.raises(RuntimeError, match="update-ref"):
        apply_release(plan)

    assert rev(world.repo, "refs/heads/release") == promotion
    assert not has_ref(world.repo, "refs/tags/v1")


def test_release_16d_a_release_branch_moved_after_the_plan(tmp_path):
    world, promotion = promoted(tmp_path)
    release(world, "v1")
    change(world, {"LICENSE": "two\n"})
    plan = plan_release(world.repo, "v2")
    git(world.repo, "update-ref", "refs/heads/release", promotion)

    with pytest.raises(RuntimeError, match="update-ref"):
        apply_release(plan)

    assert rev(world.repo, "refs/heads/release") == promotion
    assert not has_ref(world.repo, "refs/tags/v2")


def test_release_16e_the_working_branch_never_head(tmp_path):
    world, promotion = promoted(tmp_path)
    tip = change(world, {"LICENSE": "after\n"})
    git(world.repo, "checkout", "-q", "--detach", promotion)

    sha = release(world, "v1")

    assert trailer(world.repo, sha, "Release-Source") == tip


def test_release_16f_a_failed_tag_on_a_first_release(tmp_path):
    world, promotion = promoted(tmp_path)
    plan = plan_release(world.repo, "v1")
    git(world.repo, "tag", "v1", promotion)

    with pytest.raises(RuntimeError) as error:
        apply_release(plan)

    assert str(error.value).startswith("tag v1 failed; refs/heads/release removed: ")
    assert not has_ref(world.repo, "refs/heads/release")
    assert rev(world.repo, "refs/tags/v1") == promotion
    git(world.repo, "tag", "-d", "v1")
    sha = release(world, "v1")
    assert rev(world.repo, "v1^{commit}") == sha


def test_release_16g_a_failed_tag_on_a_later_release(tmp_path):
    world, promotion = promoted(tmp_path)
    first = release(world, "v1")
    change(world, {"LICENSE": "two\n"})
    plan = plan_release(world.repo, "v2")
    git(world.repo, "tag", "v2", promotion)

    with pytest.raises(RuntimeError) as error:
        apply_release(plan)

    assert str(error.value).startswith(
        f"tag v2 failed; refs/heads/release moved back to {first[:12]}: "
    )
    assert rev(world.repo, "refs/heads/release") == first
    git(world.repo, "tag", "-d", "v2")
    assert parents(world.repo, release(world, "v2")) == [first]


# --- Releases: the claims list -------------------------------------------------------------------


def test_claims_17_paths(tmp_path):
    readme = "\n".join(
        [
            "`docs/x.md` `LICENSE`",
            "`./private/` and `pages/`",
            "[t](./docs/y.md#frag)",
            "[ref]: docs/z.md",
            "`pages/draft.md` `pages/shown.md` docs/prose.md",
            "`docs/absent.md`",
        ]
    )
    world, _ = promoted(
        tmp_path,
        files={
            "README.md": readme + "\n",
            "private/secret.txt": "s\n",
            "docs/y.md": "y\n",
            "docs/z.md": "z\n",
            "docs/prose.md": "p\n",
            "pages/draft.md": "d\n",
            "pages/shown.md": "s\n",
        },
    )

    assert [claim.render() for claim in plan_release(world.repo, "v1").claims] == [
        "README.md:1: docs/x.md (unpublished path)",
        "README.md:2: private (unpublished path)",
        "README.md:3: docs/y.md (unpublished path)",
        "README.md:4: docs/z.md (unpublished path)",
        "README.md:5: pages/draft.md (unpublished path)",
    ]


def test_claims_17_tags(tmp_path):
    world, _ = promoted(tmp_path, files={"README.md": "`light` `heavy` `v1`\n"})
    release(world, "v1")
    git(world.repo, "tag", "light")
    git(world.repo, "tag", "-a", "heavy", "-m", "heavy")
    change(world, {"LICENSE": "two\n"})

    assert [claim.render() for claim in plan_release(world.repo, "v2").claims] == [
        "README.md:1: light (tag not on the release branch)",
        "README.md:1: heavy (tag not on the release branch)",
    ]


def test_claims_17_every_tag_before_the_first_release_but_its_own(tmp_path):
    world, _ = promoted(tmp_path, files={"README.md": "`v1` `older`\n"})
    git(world.repo, "tag", "older")

    plan = plan_release(world.repo, "v1")

    assert [(claim.token, claim.kind) for claim in plan.claims] == [
        ("older", "tag not on the release branch")
    ]


def test_claims_17_a_token_that_is_a_path_and_a_tag(tmp_path):
    world, _ = promoted(tmp_path, files={"README.md": "`docs`\n"})
    git(world.repo, "tag", "docs")

    assert [claim.kind for claim in plan_release(world.repo, "v1").claims] == [
        "unpublished path", "tag not on the release branch",
    ]


def test_claims_17_home_paths(tmp_path, monkeypatch):
    home = str(tmp_path / "home")
    monkeypatch.setenv("HOME", home)
    readme = f"run at={home}/notes.txt, then\n{home}x {home}_x ~/notes /Users/<you>/ \n"
    world, _ = promoted(tmp_path, files={"README.md": readme})

    assert [claim.render() for claim in plan_release(world.repo, "v1").claims] == [
        f"README.md:1: {home}/notes.txt (home path)"
    ]


def test_claims_17_ordered_by_start(tmp_path, monkeypatch):
    home = str(tmp_path / "home")
    monkeypatch.setenv("HOME", home)
    world, _ = promoted(tmp_path, files={"README.md": f"{home}/first `older` {home}/last\n"})
    git(world.repo, "tag", "older")

    assert [claim.render() for claim in plan_release(world.repo, "v1").claims] == [
        f"README.md:1: {home}/first (home path)",
        "README.md:1: older (tag not on the release branch)",
        f"README.md:1: {home}/last (home path)",
    ]


def test_claims_17_read_from_the_commit_and_never_refusing(tmp_path, capsys):
    world, _ = promoted(tmp_path, files={"README.md": "`docs/x.md`\n"})
    write(world.repo, {"README.md": "clean\n"})

    assert main(release_argv(world, "--tag", "v1")) == 0

    out = capsys.readouterr().out.splitlines()
    claim = out.index("README.md:1: docs/x.md (unpublished path)")
    count = out.index("1 reference(s) outside the published tree")
    released = next(i for i, line in enumerate(out) if line.startswith("released v1 as "))
    assert claim < count < released


def test_claims_17_a_clean_readme(tmp_path, capsys):
    world, _ = promoted(tmp_path)

    assert main(release_argv(world, "--tag", "v1", "--dry-run")) == 0

    assert "no references outside the published tree" in capsys.readouterr().out.splitlines()


def test_claims_17_a_named_claims_file_unpublished(tmp_path):
    manifest = release_manifest(table='claims = ["LICENSE", "docs/x.md"]\n')
    world, promotion = promoted(tmp_path, manifest=manifest)

    message = release_refused(world)

    assert message == f"claims file(s) not published at {promotion[:12]}: docs/x.md"


def test_claims_17_no_default_readme(tmp_path):
    manifest = release_manifest(rule('"README.md"', "false"))
    world, promotion = promoted(tmp_path, manifest=manifest)

    plan = plan_release(world.repo, "v1")

    assert plan.claims == []
    assert plan.claims_unread == [
        f"README.md: not in the published tree of {promotion[:12]}; no claims read"
    ]


# --- Releases: the remote-tracking refs ----------------------------------------------------------


def published(tmp_path, *, table: str = "", target: str = "release") -> tuple[World, str]:
    """v1 pushed to `origin` as `target`, then its tag and local release branch deleted."""
    world, _ = promoted(tmp_path, manifest=release_manifest(table=table))
    first = release(world, "v1")
    push(world, tmp_path, "origin", f"release:{target}", "refs/tags/v1")
    git(world.repo, "tag", "-d", "v1")
    git(world.repo, "branch", "-q", "-D", "release")
    change(world, {"LICENSE": "fixed\n"})
    return world, first


def test_release_18a_a_published_release_without_its_branch(tmp_path, capsys):
    world, first = published(tmp_path)
    before = refs(world.repo)

    release_refused(
        world,
        f"refs/remotes/origin/release is at {first}",
        "git branch release refs/remotes/origin/release",
    )
    assert main(release_argv(world, "--tag", "v2", "--dry-run")) == 2

    assert "git branch release refs/remotes/origin/release" in capsys.readouterr().err
    assert refs(world.repo) == before


def test_release_18b_restored_from_the_tracking_ref(tmp_path):
    world, first = published(tmp_path)
    git(world.repo, "branch", "release", "refs/remotes/origin/release")

    assert parents(world.repo, release(world, "v2")) == [first]


def test_release_18c_the_published_branch(tmp_path):
    world, _ = published(tmp_path, table='published_branch = "main"\n', target="main")

    release_refused(world, "refs/remotes/origin/main")


def test_release_18d_a_backup_of_the_working_branch(tmp_path):
    manifest = release_manifest(table='published_branch = "main"\n')
    world, _ = promoted(tmp_path, manifest=manifest)
    push(world, tmp_path, "backup", "main")
    assert has_ref(world.repo, "refs/remotes/backup/main")

    assert parents(world.repo, release(world, "v1")) == []


def test_release_59_a_plan_source_naming_no_commit(tmp_path):
    world, _ = promoted(tmp_path)
    bogus = "ab" * 20
    promotion = amend_plan_source(world, bogus)

    assert release_refused(world) == (
        f"the promotion {promotion[:12]} records Plan-Source: {bogus}, which is not an ancestor "
        "of it: its directives cannot be published"
    )


def test_release_60_a_path_with_a_space_and_an_accent(tmp_path):
    world, _ = promoted(tmp_path, files={"pages/a bé.md": "accented\n"})

    sha = release(world, "v1")

    assert "pages/a bé.md" in files_at(world.repo, sha)
    assert show(world.repo, sha, "pages/a bé.md") == "accented\n"


# --- Releases: the version -----------------------------------------------------------------------


def versioned(tmp_path, pyproject: str) -> World:
    return promoted(tmp_path, files={"pyproject.toml": pyproject})[0]


def test_release_79_a_version_that_differs(tmp_path):
    world = versioned(tmp_path, '[project]\nversion = "0.2.0"\n')

    release_refused(
        world,
        "the tag v0.3.0 releases version 0.3.0",
        "[project].version = '0.2.0': bump one of them",
        tag="v0.3.0",
    )


def test_release_79_a_version_that_agrees(tmp_path):
    world = versioned(tmp_path, '[project]\nversion = "0.3.0"\n')

    assert plan_release(world.repo, "0.3.0").tag == "0.3.0"
    release(world, "v0.3.0")
    assert has_ref(world.repo, "refs/tags/v0.3.0")


def test_release_79_no_pyproject(tmp_path):
    world, _ = promoted(tmp_path)

    assert plan_release(world.repo, "v9.9.9").tag == "v9.9.9"


def test_release_79_a_poetry_version_is_not_checked(tmp_path):
    world = versioned(tmp_path, '[tool.poetry]\nversion = "0.2.0"\n')

    assert plan_release(world.repo, "v9.9.9").tag == "v9.9.9"


def test_release_79_invalid_toml_names_the_file(tmp_path):
    world = versioned(tmp_path, "[project\n")

    release_refused(world, "pyproject.toml")


# --- Releases: the plan paths --------------------------------------------------------------------


def amend_plan_source(world: World, source: str) -> str:
    """Rewrite the promotion's Plan-Source; the promotion must be HEAD."""
    message = message_of(world.repo).replace(
        f"Plan-Source: {world.source}", f"Plan-Source: {source}"
    )
    git(world.repo, "commit", "-q", "--amend", "--allow-empty", "-m", message)
    return head(world.repo)


def test_directives_26_the_one_commit_every_plan_read():
    assert plan_source([("X", A), ("Y", A)]) == (A, "")
    for planned in ([("X", A), ("Y", B)], [("X", A), ("Y", None)], []):
        source, why = plan_source(planned)
        assert source is None and why


def planned_release(
    tmp_path, *, files=None, between=None, after=None, table: str = ""
) -> tuple[World, str]:
    """Promoted, then the plan rule and `after` (by default an amended Alpha) committed."""
    world = unpromoted(tmp_path, files=files)
    if between:
        change(world, between, "between the plan and the promotion")
    promotion = world.promote()
    change(
        world,
        {
            MANIFEST_FILENAME: release_manifest(PLAN_RULE, table=table),
            **({ALPHA_MD: "alpha v3\n"} if after is None else after),
        },
        "the plan rule",
    )
    return world, promotion


def test_directives_27a_classified_by_the_released_manifest(tmp_path):
    world, _ = planned_release(tmp_path)

    assert "publish = \"plan\"" not in show(world.repo, world.source, MANIFEST_FILENAME)
    assert ALPHA_MD in files_at(world.repo, release(world, "v1"))


def test_directives_27b_published_as_the_plan_read_it(tmp_path):
    world, _ = planned_release(tmp_path)

    assert show(world.repo, release(world, "v1"), ALPHA_MD) == "alpha v1\n"


def test_directives_27c_a_directive_written_after_the_plan(tmp_path):
    world, _ = planned_release(tmp_path, after={".ai/_directives/Beta.md": "beta\n"})

    tree_ = files_at(world.repo, release(world, "v1"))

    assert ALPHA_MD in tree_
    assert ".ai/_directives/Beta.md" not in tree_


def test_directives_27d_one_entry_for_each_path(tmp_path):
    world, _ = planned_release(tmp_path)

    paths = [entry[3] for entry in plan_release(world.repo, "v1").entries]

    assert paths == sorted(set(paths))
    assert ALPHA_MD in paths


def test_directives_27e_the_release_carries_the_plan_source(tmp_path):
    world, _ = planned_release(tmp_path)

    assert trailer(world.repo, release(world, "v1"), "Plan-Source") == world.source


def test_directives_27f_the_dry_run_says_how_many(tmp_path, capsys):
    world, _ = planned_release(tmp_path)

    assert main(release_argv(world, "--tag", "v1", "--dry-run")) == 0

    assert (
        f"1 of them from Plan-Source {world.source}, the commit the build was planned from"
        in capsys.readouterr().out.splitlines()
    )


def test_directives_27g_amended_before_the_promotion(tmp_path):
    world, promotion = planned_release(tmp_path, between={ALPHA_MD: "alpha v2\n"})

    assert show(world.repo, promotion, ALPHA_MD) == "alpha v2\n"
    assert show(world.repo, release(world, "v1"), ALPHA_MD) == "alpha v1\n"


def test_directives_27h_claims_read_from_the_plan_source(tmp_path):
    world, _ = planned_release(
        tmp_path,
        files={ALPHA_MD: "`docs/x.md`\n", "private/secret.txt": "s\n"},
        after={ALPHA_MD: "`private/secret.txt`\n"},
        table=f'claims = ["{ALPHA_MD}"]\n',
    )

    assert plan_release(world.repo, "v1").claims == [
        Claim(ALPHA_MD, 1, "docs/x.md", "unpublished path")
    ]


def test_directives_27i_the_count_of_plan_entries(tmp_path):
    world, _ = planned_release(
        tmp_path,
        files={".ai/_directives/Beta.md": "b\n", ".ai/_directives/Gamma.md": "g\n"},
    )

    assert plan_release(world.repo, "v1").plan_entries == 3


def test_directives_28_a_plan_source_off_the_working_branch(tmp_path):
    world, _ = promoted(tmp_path)
    side = off_branch(world)
    amend_plan_source(world, side)

    release_refused(world, f"records Plan-Source: {side}, which is not an ancestor")


def test_directives_29_no_plan_source(tmp_path, capsys):
    world = unpromoted(tmp_path)
    commit(world.build, "plan: Beta")
    change(world, {ALPHA_MD: "alpha v2\n"})
    promotion = world.promote()
    change(
        world,
        {MANIFEST_FILENAME: release_manifest(PLAN_RULE), ALPHA_MD: "alpha v3\n"},
        "the plan rule",
    )

    assert main(release_argv(world, "--tag", "v1")) == 0

    assert (
        f'the promotion {promotion[:12]} records no Plan-Source: the publish = "plan" paths are '
        "published as it holds them"
    ) in capsys.readouterr().out.splitlines()
    sha = rev(world.repo, "refs/heads/release")
    assert show(world.repo, sha, ALPHA_MD) == "alpha v2\n"
    assert trailer(world.repo, sha, "Plan-Source") == ""


def test_directives_31_hand_edits_on_one_line_and_off_it():
    order = {(A, B), (B, C), (A, C)}

    def is_ancestor(older, newer):
        return older == newer or (older, newer) in order

    assert plan_source([("X", A)], (("h1", B), ("h2", C)), is_ancestor) == (C, "")
    source, why = plan_source([("X", B)], (("h1", A),), is_ancestor)
    assert source is None and "does not descend" in why


def hand_edited(tmp_path, subject: str = "plan: edit the Alpha rows") -> tuple[World, str]:
    """A synthesis commit at the seed, and a hand-edit recording its descendant."""
    world = unpromoted(tmp_path)
    later = change(world, {ALPHA_MD: "alpha at B\n"}, "amend")
    commit(world.build, f"{subject}\n\nSource-Commit: {later}")
    return world, later


def satellite_dry_run(world: World, capsys) -> list[str]:
    argv = ["promote", "satellite", "--build", BUILD, "--repo", str(world.repo), "--dry-run"]
    assert main([*argv, "--framework-root", str(world.root)]) == 0
    return capsys.readouterr().out.splitlines()


def test_directives_32a_the_dry_run_names_the_hand_edits_source(tmp_path, capsys):
    world, later = hand_edited(tmp_path)

    assert f"plan source {later} (Plan-Source)" in satellite_dry_run(world, capsys)


def test_directives_32b_the_promotion_carries_it(tmp_path):
    world, later = hand_edited(tmp_path)

    assert trailer(world.repo, world.promote(), "Plan-Source") == later


def test_directives_32c_released_as_it_stood_there(tmp_path):
    world, _ = hand_edited(tmp_path)
    world.promote()
    change(
        world,
        {MANIFEST_FILENAME: release_manifest(PLAN_RULE), ALPHA_MD: "alpha v3\n"},
        "the plan rule",
    )

    assert show(world.repo, release(world, "v1"), ALPHA_MD) == "alpha at B\n"


def test_directives_32d_a_subject_naming_no_planned_stem(tmp_path, capsys):
    world, later = hand_edited(tmp_path, f"plan: Release, {BUILD} plan review rows R1-R10")

    assert f"plan source {later} (Plan-Source)" in satellite_dry_run(world, capsys)
    assert trailer(world.repo, world.promote(), "Plan-Source") == later


def test_directives_34_a_hand_edit_that_does_not_descend(tmp_path, capsys):
    world = unpromoted(tmp_path, stems=())
    later = change(world, {ALPHA_MD: "later\n"})
    commit(world.build, f"plan: Alpha\n\nSource-Commit: {later}")
    commit(world.build, f"plan: Release, rows\n\nSource-Commit: {world.source}")

    lines = satellite_dry_run(world, capsys)

    assert any(
        line.startswith("no Plan-Source: ") and "does not descend" in line for line in lines
    )
    assert "Plan-Source:" not in world.plan().message()


# --- Releases: the docs release ------------------------------------------------------------------


DOCS_RULE = rule('"README.md", "assets/**"', "true", docs=True)
OLD_PNG = b"\x89PNG\r\n\x1a\n\x00\x01\x02"


def docs_world(tmp_path, *, manifest=None, released: bool = True, first=None) -> World:
    """A satellite with a docs rule, released once as v1."""
    world = unpromoted(
        tmp_path,
        manifest=manifest or release_manifest(DOCS_RULE),
        files={"assets/keep.svg": "<svg/>\n", "pkg/keep.py": "keep = 1\n", **(first or {})},
    )
    write(world.build, {"pkg/keep.py": "keep = 1\n"})
    commit(world.build, "pkg")
    (world.repo / "assets/old.png").write_bytes(OLD_PNG)
    commit(world.repo, "a binary asset")
    commit(world.repo, f"close again\n\nClose-Packet: {BUILD}")
    world.promote()
    if released:
        release(world, "v1")
    return world


def docs_commit(world: World, **extra: str) -> str:
    (world.repo / "assets/old.png").unlink()
    return change(
        world,
        {
            "pkg/keep.py": "keep = 2\n",
            "LICENSE": "license v2\n",
            "docs/x.md": "changed\n",
            "README.md": "readme\nmore\n",
            "assets/new.svg": "<svg/>\n",
            **extra,
        },
        "docs and more",
    )


def test_docs_70a_the_tree(tmp_path):
    world = docs_world(tmp_path)
    first = rev(world.repo, "refs/heads/release")
    source = docs_commit(world)

    sha = apply_docs_release(plan_docs_release(world.repo))

    expected = files_at(world.repo, first)
    del expected["assets/old.png"]
    for path in ("assets/new.svg", "README.md"):
        expected[path] = files_at(world.repo, source)[path]
    assert files_at(world.repo, sha) == expected


def test_docs_70b_an_untagged_child_of_the_tip(tmp_path):
    world = docs_world(tmp_path)
    first = rev(world.repo, "refs/heads/release")
    source = docs_commit(world)
    before = (head(world.repo), status(world.repo), index_of(world.repo))

    sha = apply_docs_release(plan_docs_release(world.repo))

    assert rev(world.repo, "refs/heads/release") == sha
    assert parents(world.repo, sha) == [first]
    assert trailer(world.repo, sha, "Docs-Source") == source
    assert trailer(world.repo, sha, "Release-Source") == ""
    assert trailer(world.repo, sha, "Promotion-Commit") == ""
    assert git(world.repo, "tag").stdout == "v1\n"
    assert (head(world.repo), status(world.repo), index_of(world.repo)) == before


def test_docs_70c_the_changes_and_the_held_paths(tmp_path):
    world = docs_world(tmp_path)
    docs_commit(world)

    plan = plan_docs_release(world.repo)

    assert [change_.render() for change_ in plan.changes] == [
        "changed README.md (+1 -0)",
        "added assets/new.svg (+1 -0)",
        "deleted assets/old.png (binary)",
    ]
    assert plan.held == ["LICENSE", "pkg/keep.py"]


def test_docs_70d_a_plan_path_is_never_held(tmp_path):
    manifest = release_manifest(DOCS_RULE, rule('"LICENSE"', '"plan"'))
    world = docs_world(tmp_path, manifest=manifest)
    source = docs_commit(world)

    plan = plan_docs_release(world.repo)

    tip = files_at(world.repo, plan.tip)
    assert tip["LICENSE"] != files_at(world.repo, source)["LICENSE"]
    assert plan.held == ["pkg/keep.py"]


@pytest.mark.parametrize(
    "license_rule",
    [(rule('"LICENSE"', "false"),), ()],
    ids=["publish-false", "no-rule"],
)
def test_docs_a_path_no_longer_published_is_held_though_unchanged(tmp_path, license_rule):
    manifest = release_manifest(DOCS_RULE, rule('"LICENSE"', "true"))
    world = docs_world(tmp_path, manifest=manifest)
    later = release_manifest(DOCS_RULE, *license_rule)
    if not license_rule:
        later = later.replace('"LICENSE", ', "").replace(', "LICENSE"', "")
    change(world, {"README.md": "two\n", MANIFEST_FILENAME: later})

    plan = plan_docs_release(world.repo)

    assert "LICENSE" in files_at(world.repo, plan.tip)
    assert "LICENSE" in plan.held


def test_docs_71a_no_release_branch(tmp_path):
    world = docs_world(tmp_path, released=False)

    docs_refused(world, "has no release branch release", "promote release --tag <tag> first")


def test_docs_71b_a_tip_that_is_no_release(tmp_path):
    world = docs_world(tmp_path, released=False)
    git(world.repo, "branch", "release")

    docs_refused(world, "carries no Release-Source or Docs-Source")


def test_docs_71c_a_commit_behind_the_tips_source(tmp_path):
    world = docs_world(tmp_path)
    behind = head(world.repo)
    change(world, {"LICENSE": "two\n"})
    release(world, "v2")

    docs_refused(world, "a release only moves forward", commit_=behind)


def test_docs_71d_no_docs_rule(tmp_path):
    world = docs_world(tmp_path, manifest=release_manifest(rule('"assets/**"', "true")))

    docs_refused(world, "sets docs = true: nothing is a docs path")


def test_docs_71e_nothing_to_release(tmp_path):
    world = docs_world(tmp_path)
    tip = rev(world.repo, "refs/heads/release")
    source = change(world, {"LICENSE": "two\n"})

    assert docs_refused(world) == (
        f"nothing to release: no docs path differs between release's tip {tip[:12]} and "
        f"{source[:12]}"
    )


def test_docs_71f_a_claim_refuses(tmp_path):
    world = docs_world(tmp_path)
    change(world, {"README.md": "readme\nsee `docs/x.md`\n"})

    docs_refused(world, "1 reference(s)", "README.md:2: docs/x.md (unpublished path)")


def test_docs_71g_the_release_branch_in_a_worktree(tmp_path):
    world = docs_world(tmp_path)
    change(world, {"README.md": "two\n"})
    git(world.repo, "worktree", "add", "-q", str(tmp_path / "wt"), "release")

    docs_refused(world, "has release checked out")


def test_docs_71h_a_commit_on_a_side_branch(tmp_path):
    world = docs_world(tmp_path)
    side = off_branch(world)

    docs_refused(world, "not an ancestor of refs/heads/main", commit_=side)


def docs_released(tmp_path) -> tuple[World, str, str, str]:
    """v1, a LICENSE change B, a README change C, and the docs release of C."""
    world = docs_world(tmp_path)
    behind = change(world, {"LICENSE": "license B\n"})
    source = change(world, {"README.md": "readme C\n"})
    docs = apply_docs_release(plan_docs_release(world.repo))
    return world, behind, source, docs


def test_docs_72a_a_tagged_release_after_it(tmp_path):
    world, _, source, docs = docs_released(tmp_path)

    sha = release(world, "v2")

    assert parents(world.repo, sha) == [docs]
    assert trailer(world.repo, sha, "Release-Source") == source
    assert show(world.repo, sha, "LICENSE") == "license B\n"


def test_docs_72b_an_older_commit(tmp_path):
    world, behind, _, _ = docs_released(tmp_path)

    assert release_refused(world, commit_=behind) == "a release only moves forward"


def test_docs_72c_a_second_docs_release(tmp_path):
    world, _, _, docs = docs_released(tmp_path)
    change(world, {"README.md": "readme D\n"})

    assert parents(world.repo, apply_docs_release(plan_docs_release(world.repo))) == [docs]


def test_docs_72d_published_without_its_branch(tmp_path):
    world, _, _, _ = docs_released(tmp_path)
    push(world, tmp_path, "origin", "release")
    git(world.repo, "fetch", "-q", "origin")
    git(world.repo, "branch", "-q", "-D", "release")
    git(world.repo, "tag", "-d", "v1")

    release_refused(world, "refs/remotes/origin/release")


def test_docs_73_the_manifest_is_never_a_docs_path(tmp_path):
    manifest = release_manifest(rule('"README.md", "hard-assets.toml", "assets/**"', "true", docs=True))
    world = docs_world(tmp_path, manifest=manifest)
    first = rev(world.repo, "refs/heads/release")
    change(world, {"README.md": "two\n", MANIFEST_FILENAME: manifest + "\n# edited\n"})

    plan = plan_docs_release(world.repo)
    sha = apply_docs_release(plan)

    assert [change_.path for change_ in plan.changes] == ["README.md"]
    assert plan.held == ["hard-assets.toml"]
    assert show(world.repo, sha, MANIFEST_FILENAME) == show(world.repo, first, MANIFEST_FILENAME)


def test_docs_a_named_claims_file_absent_from_the_new_tree(tmp_path):
    manifest = release_manifest(DOCS_RULE, table='claims = ["assets/keep.svg"]\n')
    world = docs_world(tmp_path, manifest=manifest)
    git(world.repo, "rm", "-q", "assets/keep.svg")
    commit(world.repo, "drop it")

    docs_refused(world, "claims file(s) not in the docs release of", "assets/keep.svg")


def test_docs_a_branch_moved_after_the_plan(tmp_path):
    world = docs_world(tmp_path)
    change(world, {"README.md": "two\n"})
    plan = plan_docs_release(world.repo)
    git(world.repo, "update-ref", "refs/heads/release", head(world.repo))

    with pytest.raises(RuntimeError, match="update-ref"):
        apply_docs_release(plan)

    assert rev(world.repo, "refs/heads/release") == head(world.repo)


# --- Publication: helpers ------------------------------------------------------------------------


@pytest.fixture
def may_push(monkeypatch, _git_is_the_only_process):
    """A publication's tests push, to a local bare repository; git is still the only process."""

    def git_only(cmd, *args, **kwargs):
        if cmd[0] != "git":
            raise AssertionError(f"a forbidden process was started: {cmd}")
        return _REAL_RUN(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", git_only)


def bare_repo(path: Path) -> Path:
    git(path.parent, "init", "-q", "--bare", str(path))
    return path


def add_remote(world: World, tmp_path: Path, name: str = "origin") -> Path:
    bare = bare_repo(tmp_path / f"{name}.git")
    git(world.repo, "remote", "add", name, str(bare))
    return bare


def send(world: World, *refspecs: str, remote: str = "origin") -> None:
    """A push made outside the console."""
    _REAL_RUN(
        ["git", "push", "-q", remote, *refspecs],
        cwd=world.repo, check=True, capture_output=True, timeout=10,
    )


def remote_refs(bare: Path) -> dict[str, str]:
    listing = git(bare, "for-each-ref", "--format=%(refname) %(objectname)").stdout
    return dict(line.split() for line in listing.splitlines())


def released_world(tmp_path: Path, **kwargs) -> tuple[World, Path]:
    """v1 released, and an empty `origin`."""
    world, _ = promoted(tmp_path, **kwargs)
    release(world, "v1")
    return world, add_remote(world, tmp_path)


def docs_published(tmp_path: Path) -> tuple[World, Path, str, str]:
    """v1 published with its tag, and a docs release on top of it, unpublished."""
    world = docs_world(tmp_path)
    bare = add_remote(world, tmp_path)
    send(world, "release", "refs/tags/v1")
    first = rev(world.repo, "refs/heads/release")
    docs_commit(world)
    docs = apply_docs_release(plan_docs_release(world.repo))
    return world, bare, first, docs


def publish_refused(world: World, bare: Path, tag: str | None, *expected: str) -> str:
    """`plan_publish` is refused naming every one of `expected`, with no ref moved anywhere."""
    before = (refs(world.repo), remote_refs(bare))
    with pytest.raises(ValueError) as error:
        plan_publish(world.repo, tag, "origin")
    for part in expected:
        assert part in str(error.value)
    assert (refs(world.repo), remote_refs(bare)) == before
    return str(error.value)


def recorded(monkeypatch) -> list[tuple[list[str], dict]]:
    """Every process started from here on."""
    calls = []
    current = subprocess.run

    def spy(cmd, *args, **kwargs):
        calls.append((list(cmd), kwargs))
        return current(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    return calls


# --- Publication: the tagged release -------------------------------------------------------------


def test_publish_19_exactly_the_branch_and_the_tag(tmp_path, may_push):
    world, bare = released_world(tmp_path)
    tip = rev(world.repo, "refs/heads/release")
    tag_object = rev(world.repo, "refs/tags/v1")
    git(world.repo, "tag", "-a", "wip", "-m", "wip", "main")
    git(world.repo, "tag", "-a", "extra", "-m", "extra", tip)
    git(world.repo, "config", "push.followTags", "true")

    results = apply_publish(plan_publish(world.repo, "v1", "origin"))

    assert tag_object != tip
    assert remote_refs(bare) == {"refs/heads/release": tip, "refs/tags/v1": tag_object}
    assert results == [("refs/heads/release", None, tip), ("refs/tags/v1", None, tag_object)]


def test_publish_19_the_published_branch_and_never_the_working_branch(tmp_path, may_push):
    manifest = release_manifest(table='published_branch = "main"\n')
    world, bare = released_world(tmp_path, manifest=manifest)
    tip = rev(world.repo, "refs/heads/release")

    apply_publish(plan_publish(world.repo, "v1", "origin"))

    assert tip != head(world.repo)
    assert remote_refs(bare) == {
        "refs/heads/main": tip,
        "refs/tags/v1": rev(world.repo, "refs/tags/v1"),
    }


def test_publish_19_a_second_publish_is_already_published(tmp_path, may_push):
    world, _ = released_world(tmp_path)
    assert plan_publish(world.repo, "v1", "origin").published is False
    apply_publish(plan_publish(world.repo, "v1", "origin"))

    assert plan_publish(world.repo, "v1", "origin").published is True


def test_publish_19_an_older_releases_tag_is_pushed_alone(tmp_path, may_push):
    world, bare = released_world(tmp_path)
    change(world, {"LICENSE": "license v2\n"})
    release(world, "v2")
    apply_publish(plan_publish(world.repo, "v2", "origin"))
    tip = rev(world.repo, "refs/heads/release")

    plan = plan_publish(world.repo, "v1", "origin")
    results = apply_publish(plan)

    tag_object = rev(world.repo, "refs/tags/v1")
    assert results == [("refs/heads/release", tip, tip), ("refs/tags/v1", None, tag_object)]
    assert remote_refs(bare)["refs/tags/v1"] == tag_object
    assert remote_refs(bare)["refs/heads/release"] == tip


def test_publish_19_a_hook_that_rejects_tags_leaves_neither_ref(tmp_path, may_push):
    world, bare = released_world(tmp_path)
    hook = bare / "hooks" / "update"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text('#!/bin/sh\ncase "$1" in refs/tags/*) exit 1 ;; esac\n', encoding="utf-8")
    hook.chmod(0o755)
    plan = plan_publish(world.repo, "v1", "origin")

    with pytest.raises(RuntimeError) as error:
        apply_publish(plan)

    assert str(error.value) == "nothing published (the push is atomic)"
    assert remote_refs(bare) == {}


def test_publish_19_a_manifest_the_release_does_not_hold(tmp_path, may_push):
    manifest = release_manifest(rule('"hard-assets.toml"', "false"), table='published_branch = "main"\n')
    world, bare = released_world(tmp_path, manifest=manifest)
    tip = rev(world.repo, "refs/heads/release")
    assert MANIFEST_FILENAME not in files_at(world.repo, tip)

    apply_publish(plan_publish(world.repo, "v1", "origin"))

    assert remote_refs(bare)["refs/heads/main"] == tip


# --- Publication: the refusals -------------------------------------------------------------------


def test_publish_refusal_a_published_branch_that_is_no_name(tmp_path):
    manifest = release_manifest(table='published_branch = "a..b"\n')
    world, bare = released_world(tmp_path, manifest=manifest)

    publish_refused(world, bare, "v1", "a..b")


def test_publish_refusal_no_remote(tmp_path):
    world, _ = promoted(tmp_path)
    release(world, "v1")

    with pytest.raises(ValueError) as error:
        plan_publish(world.repo, "v1", "origin")

    assert "has no remote: the Operator adds the release remote" in str(error.value)
    assert "the console never does" in str(error.value)
    assert git(world.repo, "remote").stdout == ""


def test_publish_refusal_an_unknown_remote(tmp_path):
    world, bare = released_world(tmp_path)
    add_remote(world, tmp_path, "backup")
    before = remote_refs(bare)

    with pytest.raises(ValueError) as error:
        plan_publish(world.repo, "v1", "upstream")

    assert "upstream" in str(error.value)
    assert "backup, origin" in str(error.value)
    assert remote_refs(bare) == before


def test_publish_refusal_no_release_branch(tmp_path):
    world, _ = promoted(tmp_path)
    bare = add_remote(world, tmp_path)

    publish_refused(world, bare, None, "no release branch release")


def test_publish_refusal_no_such_tag(tmp_path):
    world, bare = released_world(tmp_path)

    publish_refused(world, bare, "v9", "no tag v9")


def test_publish_refusal_a_tag_off_the_release_branch(tmp_path):
    world, bare = released_world(tmp_path)
    git(world.repo, "tag", "-a", "stray", "-m", "stray", "main")

    publish_refused(world, bare, "stray", "is not on release")


def test_publish_refusal_a_tag_on_a_commit_merged_into_the_release_branch(tmp_path):
    world, bare = released_world(tmp_path)
    tip = rev(world.repo, "refs/heads/release")
    merged = git(
        world.repo, "commit-tree", f"{tip}^{{tree}}", "-p", tip, "-p", head(world.repo), "-m", "m"
    ).stdout.strip()
    git(world.repo, "update-ref", "refs/heads/release", merged)
    git(world.repo, "tag", "-a", "side", "-m", "side", head(world.repo))

    publish_refused(world, bare, "side", "is not on release")


def test_publish_refusal_the_remotes_tag_at_another_commit(tmp_path):
    world, bare = released_world(tmp_path)
    git(world.repo, "tag", "-a", "elsewhere", "-m", "elsewhere", "main")
    send(world, "refs/tags/elsewhere:refs/tags/v1")
    held = rev(world.repo, "refs/tags/elsewhere")

    publish_refused(world, bare, "v1", f"already has the tag v1 at {held}: a published tag is never moved")


def test_publish_refusal_another_tag_object_on_the_same_commit(tmp_path):
    world, bare = released_world(tmp_path)
    git(world.repo, "tag", "-a", "again", "-m", "again", "v1^{commit}")
    send(world, "release", "refs/tags/again:refs/tags/v1")
    held = rev(world.repo, "refs/tags/again")

    assert rev(world.repo, "again^{commit}") == rev(world.repo, "v1^{commit}")
    publish_refused(world, bare, "v1", f"already has the tag v1 at {held}: a published tag is never moved")


def test_publish_refusal_a_non_fast_forward(tmp_path):
    world, bare = released_world(tmp_path)
    send(world, "main:release")

    publish_refused(world, bare, "v1", "is not an ancestor of release")


def test_publish_refusal_a_remote_tip_the_repository_lacks(tmp_path):
    world, bare = released_world(tmp_path)
    send(world, "release")
    identity = ("-c", "user.name=Other", "-c", "user.email=other@example.invalid")
    theirs = git(
        bare, *identity, "commit-tree", "release^{tree}", "-p", "release", "-m", "theirs"
    ).stdout.strip()
    git(bare, "update-ref", "refs/heads/release", theirs)

    publish_refused(world, bare, "v1", f"which {world.repo} does not hold", "fetch origin and look first")


def test_publish_refusal_the_tag_without_the_branch(tmp_path):
    world, bare = released_world(tmp_path)
    send(world, "refs/tags/v1")

    publish_refused(world, bare, "v1", "publish the newest release's tag")


def test_publish_refusal_the_tag_with_the_branch_behind_the_tip(tmp_path):
    world, bare = released_world(tmp_path)
    send(world, "release")
    change(world, {"LICENSE": "license v2\n"})
    release(world, "v2")
    send(world, "refs/tags/v2")

    publish_refused(world, bare, "v2", "publish the newest release's tag")


def test_publish_refusal_the_branch_without_the_tag(tmp_path):
    world, bare = released_world(tmp_path)
    send(world, "release")

    publish_refused(world, bare, "v1", "changed outside promote publish")


# --- Publication: the module and the processes ---------------------------------------------------


def test_publish_67_the_source_renders_nothing_and_pushes_in_one_place():
    source = Path(satellite.__file__).read_text(encoding="utf-8")

    assert "import rich" not in source and "from rich" not in source
    assert source.count('"push"') == 1
    assert source.count("'push'") == 0


def test_publish_68_one_push_and_its_timeouts(tmp_path, monkeypatch, may_push):
    world, _ = released_world(tmp_path)
    plan = plan_publish(world.repo, "v1", "origin")
    calls = recorded(monkeypatch)

    apply_publish(plan)

    ((argv, options),) = [call for call in calls if "push" in call[0]]
    assert argv == plan.argv()
    assert options == {"cwd": world.repo, "stdin": subprocess.DEVNULL, "timeout": 300}
    reads = [options for argv, options in calls if argv[1] == "ls-remote"]
    assert [options["timeout"] for options in reads] == [300]
    for flag in ("--force", "--tags", "--all", "--mirror", "--follow-tags"):
        assert flag not in argv
    assert not any(part.startswith("+") for part in argv)


def test_publish_the_plans_read_of_the_remote_takes_the_long_timeout(tmp_path, monkeypatch):
    world, _ = released_world(tmp_path)
    calls = recorded(monkeypatch)

    plan_publish(world.repo, "v1", "origin")

    assert [options["timeout"] for argv, options in calls if argv[1] == "ls-remote"] == [300]


def test_publish_the_data_renders():
    plan = Publish(Path("/r"), "v1", "o", "ship", "public", "t", "g", None, None)

    assert plan.refspecs() == ["refs/heads/ship:refs/heads/public", "refs/tags/v1:refs/tags/v1"]
    assert plan.argv() == ["git", "push", "--atomic", "--no-follow-tags", "o", *plan.refspecs()]
    assert (plan.published, plan.remote_url) == (False, "")


# --- Publication: the branch alone ---------------------------------------------------------------


def test_publish_75a_a_docs_release(tmp_path, may_push):
    world, bare, first, docs = docs_published(tmp_path)
    tag_object = rev(world.repo, "refs/tags/v1")

    plan = plan_publish(world.repo, None, "origin")

    assert plan.argv() == [
        "git", "push", "--atomic", "--no-follow-tags", "origin",
        "refs/heads/release:refs/heads/release",
    ]
    assert (plan.tag, plan.tag_object, plan.remote_tag) == (None, None, None)
    assert apply_publish(plan) == [("refs/heads/release", first, docs)]
    assert remote_refs(bare) == {"refs/heads/release": docs, "refs/tags/v1": tag_object}
    assert plan_publish(world.repo, None, "origin").published is True


def test_publish_75b_no_published_branch(tmp_path):
    world, bare, first, _ = docs_published(tmp_path)
    git(bare, "update-ref", "-d", "refs/heads/release")

    message = publish_refused(world, bare, None)

    assert message == (
        f"{first[:12]} on release is a release, not a docs release, and origin lacks it: publish "
        "it with its tag (promote publish --tag v1 --remote origin)"
    )


def test_publish_75c_an_unpublished_release_under_a_docs_release(tmp_path):
    world = docs_world(tmp_path)
    bare = add_remote(world, tmp_path)
    send(world, "release", "refs/tags/v1")
    change(world, {"LICENSE": "license v2\n"})
    second = release(world, "v2")
    change(world, {"README.md": "two\n"})
    apply_docs_release(plan_docs_release(world.repo))

    publish_refused(
        world, bare, None, second[:12], "promote publish --tag v2 --remote origin"
    )


def test_publish_75d_a_remote_branch_moved_to_the_working_branch(tmp_path):
    world, bare, _, _ = docs_published(tmp_path)
    send(world, "+main:release")

    publish_refused(world, bare, None, "is not an ancestor of release")


def test_publish_a_docs_source_in_an_earlier_paragraph_does_not_count(tmp_path):
    world, bare, first, docs = docs_published(tmp_path)
    forged = git(
        world.repo, "commit-tree", f"{docs}^{{tree}}", "-p", docs,
        "-m", "s", "-m", f"Docs-Source: {first}", "-m", "the last paragraph",
    ).stdout.strip()
    git(world.repo, "update-ref", "refs/heads/release", forged)

    publish_refused(world, bare, None, forged[:12], "--tag <tag> --remote origin")


def test_publish_a_blank_docs_source_does_not_count(tmp_path):
    world, bare, _, docs = docs_published(tmp_path)
    blank = git(
        world.repo, "commit-tree", f"{docs}^{{tree}}", "-p", docs, "-m", "s", "-m", "Docs-Source: "
    ).stdout.strip()
    git(world.repo, "update-ref", "refs/heads/release", blank)

    publish_refused(world, bare, None, blank[:12], "is a release, not a docs release")


# --- Publication: the release remote -------------------------------------------------------------


def test_publish_82a_the_release_remote_is_parsed():
    named = parse_satellite_manifest(manifest_text('threshold = "v1"\nrelease_remote = "public"'))

    assert named.release_remote == "public"
    assert parse_satellite_manifest(manifest_text()).release_remote == ""


def test_publish_82b_another_remote_is_refused(tmp_path):
    manifest = release_manifest(table='release_remote = "public"\n')
    world, origin = released_world(tmp_path, manifest=manifest)
    public = add_remote(world, tmp_path, "public")

    message = publish_refused(world, origin, "v1")

    assert message == (
        "--remote origin is not this repository's release remote public "
        "([satellite] release_remote in hard-assets.toml)"
    )
    assert remote_refs(public) == {}
    assert plan_publish(world.repo, "v1", "public").remote_url == str(public)


def test_publish_82b_the_release_remote_comes_before_the_remotes(tmp_path):
    manifest = release_manifest(table='release_remote = "public"\n')
    world, _ = promoted(tmp_path, manifest=manifest)

    with pytest.raises(ValueError, match="not this repository's release remote public"):
        plan_publish(world.repo, "v1", "origin")


# --- Publication: the read-back ------------------------------------------------------------------


def after_the_push(monkeypatch, read_back) -> None:
    """`read_back(cmd)` answers every `ls-remote` made after the push."""
    current = subprocess.run
    sent = []

    def answered(cmd, *args, **kwargs):
        if sent and cmd[1] == "ls-remote":
            return read_back(cmd)
        if "push" in cmd:
            sent.append(cmd)
        return current(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", answered)


def unreachable(cmd):
    return subprocess.CompletedProcess(cmd, 128, b"", b"host unreachable\n")


def timed_out(cmd):
    raise subprocess.TimeoutExpired(cmd, 300)


def no_such_program(cmd):
    raise OSError("git cannot be run")


@pytest.mark.parametrize(
    "read_back, error",
    [
        (unreachable, "git ls-remote failed in {repo}: host unreachable"),
        (timed_out, "{timeout}"),
        (no_such_program, "git cannot be run"),
    ],
    ids=["exit_128", "timeout", "os_error"],
)
def test_publish_84_a_read_back_that_fails(tmp_path, monkeypatch, may_push, read_back, error):
    world, _ = released_world(tmp_path)
    plan = plan_publish(world.repo, "v1", "origin")
    refs_read = ["refs/heads/release", "refs/tags/v1"]
    timeout = subprocess.TimeoutExpired(["git", "ls-remote", "origin", *refs_read], 300)
    error = error.format(repo=world.repo, timeout=timeout)
    working = subprocess.run
    after_the_push(monkeypatch, read_back)

    with pytest.raises(RuntimeError) as raised:
        apply_publish(plan)

    assert str(raised.value) == (
        f"the push to origin succeeded, but reading it back failed: {error}; check it with "
        "`git ls-remote origin refs/heads/release refs/tags/v1` (a second promote publish pushes "
        "nothing once the remote holds them)"
    )
    monkeypatch.setattr(subprocess, "run", working)
    assert plan_publish(world.repo, "v1", "origin").published is True


def test_publish_a_read_back_at_another_value_raises(tmp_path, monkeypatch, may_push):
    world, _ = released_world(tmp_path)
    plan = plan_publish(world.repo, "v1", "origin")
    after_the_push(monkeypatch, lambda cmd: subprocess.CompletedProcess(cmd, 0, b"", b""))

    with pytest.raises(RuntimeError, match="refs/heads/release reads back as absent"):
        apply_publish(plan)


# --- Publication: a push URL that is not the fetch URL -------------------------------------------


def second_push_url(world: World, bare: Path, other: Path) -> str:
    git(world.repo, "remote", "set-url", "--push", "origin", str(other))
    return str(other)


def second_url(world: World, bare: Path, other: Path) -> str:
    git(world.repo, "remote", "set-url", "--add", "origin", str(other))
    return f"{bare}, {other}"


def push_instead_of(world: World, bare: Path, other: Path) -> str:
    git(world.repo, "config", f"url.{other}.pushInsteadOf", str(bare))
    return str(other)


@pytest.mark.parametrize("diverge", [second_push_url, second_url, push_instead_of])
@pytest.mark.parametrize("tag", ["v1", None], ids=["v1", "no_tag"])
def test_publish_85_an_asymmetric_remote(tmp_path, monkeypatch, tag, diverge):
    if tag:
        world, bare = released_world(tmp_path)
    else:
        world, bare, _, _ = docs_published(tmp_path)
    other = bare_repo(tmp_path / "other.git")
    pushed_to = diverge(world, bare, other)
    calls = recorded(monkeypatch)

    message = publish_refused(world, bare, tag)

    assert message == (
        f"origin is read at {bare} but pushed to {pushed_to}: the checks would not be of the "
        "repository published to; give it one URL (git remote -v shows them)"
    )
    assert not [argv for argv, _ in calls if argv[1] == "ls-remote"]


def test_publish_85_a_push_url_equal_to_the_fetch_url_is_planned(tmp_path):
    world, bare = released_world(tmp_path)
    git(world.repo, "remote", "set-url", "--push", "origin", str(bare))

    assert plan_publish(world.repo, "v1", "origin").remote_url == str(bare)
