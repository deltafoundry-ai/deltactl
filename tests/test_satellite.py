"""The satellite's manifest and `promote satellite`'s plan and carry (DeltaConsoleRelease §4.1, §4.2).

Every case runs on real git repositories under `tmp_path`: a satellite, and a closed build of it
under a framework root's `data/`. Nothing pushes, and no suite, container or venv runs.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import pytest

from delta_console.satellite import (
    CLAIM_HOME,
    CLAIM_PATH,
    CLAIM_TAG,
    PLAN_SOURCE_TRAILER,
    Claim,
    Publish,
    Release,
    SatelliteManifest,
    SatellitePromotion,
    apply_promotion,
    apply_publish,
    apply_release,
    build_dir_of,
    build_owned,
    load_satellite_manifest,
    manifest_at,
    claim_tokens,
    parse_satellite_manifest,
    plan_promotion,
    plan_publish,
    plan_release,
    plan_source,
    promotion_message,
    read_plan_source,
)
from tests.gitrepo import git, head, snapshot, status

GIT_BIN = shutil.which("git")
BUILD = "sat-1"
THRESHOLD = "the Operator's call"
FENCE = "```"


# --------------------------------------------------------------------------------------------
# Isolation
# --------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def only_git_on_path(tmp_path_factory, monkeypatch):
    """`PATH` holds `git` alone: a stray `docker`, `claude` or `poetry` call cannot start."""
    bin_dir = tmp_path_factory.mktemp("only-git-bin")
    (bin_dir / "git").symlink_to(GIT_BIN)
    monkeypatch.setenv("PATH", str(bin_dir))


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "satellite test")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "satellite@test.invalid")


# --------------------------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------------------------

REPO_OWNED = [
    "README.md",
    "hard-assets.toml",
    "tests/test_parent_only.py",
    "pkg/ax.py",
    "scripts/**",
    "docs/**",
    ".ai/**",
]
BUILD_OWNED = ["pkg/**", "tests/**", "delta_console/**"]


def manifest_text(satellite: str = f'threshold = "{THRESHOLD}"\n') -> str:
    def listed(paths: list[str]) -> str:
        return "[" + ", ".join(f'"{p}"' for p in paths) + "]"

    return (
        "[satellite]\n"
        + satellite
        + "\n[[rule]]\n"
        + f"paths = {listed(REPO_OWNED)}\n"
        + 'promote = "carry"\nsource = "parent"\npublish = false\nreason = "the repository\'s own"\n'
        + "\n[[rule]]\n"
        + f"paths = {listed(BUILD_OWNED)}\n"
        + 'promote = "drop"\nsource = "build"\npublish = true\nreason = "the build writes it"\n'
    )


REPO_FILES = {
    "README.md": "satellite readme\n",
    "tests/test_parent_only.py": "repo copy\n",
    "pkg/keep.py": "keep\n",
    "pkg/replace.py": "old\n",
    "pkg/gone.py": "gone\n",
    "docs/guide.md": "guide\n",
}
BUILD_FILES = {
    "README.md": "build readme\n",
    "tests/test_parent_only.py": "build copy\n",
    "pkg/keep.py": "keep\n",
    "pkg/replace.py": "new\n",
    "pkg/new.py": "new file\n",
    "scripts/tool.sh": "#!/bin/sh\n",
    ".ai/RETROSPECTIVE.md": "run state\n",
    ".claude/run.jsonl": "{}\n",
}

PASS_REPORT = "# Gate\n\n**Overall Result:** PASS\n"


def write(root: Path, rel: str, content: str | bytes) -> Path:
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content)
    return path


def commit_all(root: Path, message: str, *, allow_empty: bool = False) -> str:
    git(root, "add", "-A")
    args = ["commit", "-q", "-m", message]
    if allow_empty:
        args.insert(1, "--allow-empty")
    git(root, *args)
    return head(root)


def trailer_message(subject: str, **trailers: str) -> str:
    if not trailers:
        return subject
    body = "\n".join(f"{key.replace('_', '-')}: {value}" for key, value in trailers.items())
    return f"{subject}\n\n{body}"


@dataclass
class World:
    fw: Path
    repo: Path
    build_dir: Path
    build: str
    source: str
    close: str | None

    def plan(self):
        return plan_promotion(self.fw, self.build, self.repo)


def make_world(
    tmp_path: Path,
    *,
    build: str = BUILD,
    repo_files: dict | None = None,
    build_files: dict | None = None,
    plans: list[tuple[str, bool]] | None = None,
    gates: dict[str, str] | None = None,
    close: bool = True,
    manifest: str | None = None,
    repo_name: str = "sat",
) -> World:
    """A satellite at `<tmp>/<repo_name>` and its build `<tmp>/fw/data/<build>`.

    `plans` lists the build's plan commits as `(subject, records Source-Commit)`; by default one
    `plan: Alpha` recording the satellite's base commit. `gates` maps a stem to its gate report.
    """
    repo = tmp_path / repo_name
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    write(repo, "hard-assets.toml", manifest if manifest is not None else manifest_text())
    for rel, content in (REPO_FILES if repo_files is None else repo_files).items():
        write(repo, rel, content)
    source = commit_all(repo, "base")

    fw = tmp_path / "fw"
    build_dir = fw / "data" / build
    build_dir.mkdir(parents=True)
    git(build_dir, "init", "-q", "-b", "main")
    write(build_dir, "hard-assets.toml", manifest if manifest is not None else manifest_text())
    write(build_dir, ".ai/source_root", f"{repo}\n")
    for rel, content in (BUILD_FILES if build_files is None else build_files).items():
        write(build_dir, rel, content)
    commit_all(build_dir, "seed")
    for subject, records in plans if plans is not None else [("plan: Alpha", True)]:
        trailers = {"Source_Commit": source} if records else {}
        commit_all(build_dir, trailer_message(subject, **trailers), allow_empty=True)

    close_sha = None
    if close:
        for stem, report in (gates or {}).items():
            write(repo, f".ai/reports/GATE_{stem}_{build}.md", report)
        close_sha = commit_all(
            repo, trailer_message(f"close: {build}", Close_Packet=build), allow_empty=True
        )
    return World(fw=fw, repo=repo, build_dir=build_dir, build=build, source=source, close=close_sha)


def tree_of(repo: Path, rev: str = "HEAD") -> list[str]:
    return git(repo, "ls-tree", "-r", "--name-only", rev).stdout.split("\n")[:-1]


def refused(world: World, match: str) -> str:
    """`plan_promotion` raises ValueError containing `match`; the repository is unchanged."""
    before = snapshot(world.repo)
    with pytest.raises(ValueError) as caught:
        world.plan()
    assert match in str(caught.value)
    assert snapshot(world.repo) == before
    return str(caught.value)


def contract(owned: list[str] | None, consumed: list[str] | None = None) -> str:
    parts = ["# Contract\n", "## 8. Layout\n"]
    if owned is not None:
        parts.append("### 8.1 Owned files\n\n" + FENCE + "text\n" + "".join(f"{p}\n" for p in owned) + FENCE + "\n")
    if consumed is not None:
        parts.append(
            "### 8.2 Consumed names\n\n" + FENCE + "python\n" + "".join(f"{c}\n" for c in consumed) + FENCE + "\n"
        )
    parts.append("## 9. After\n")
    return "\n".join(parts)


# --------------------------------------------------------------------------------------------
# Constants and the manifest (property 1, 47)
# --------------------------------------------------------------------------------------------


def test_claim_kinds_and_plan_source_trailer():
    assert CLAIM_PATH == "unpublished path"
    assert CLAIM_TAG == "tag not on the release branch"
    assert CLAIM_HOME == "home path"
    assert PLAN_SOURCE_TRAILER == "Plan-Source"


def test_manifest_defaults_branch_release_claims_and_published_branch():
    manifest = parse_satellite_manifest(manifest_text())
    assert manifest.branch == "main"
    assert manifest.release == "release"
    assert manifest.published_branch == "release"
    assert manifest.threshold == THRESHOLD
    assert tuple(manifest.claims) == ("README.md",)
    assert [rule.promote for rule in manifest.rules] == ["carry", "drop"]


def test_manifest_keeps_named_branch_release_and_published_branch():
    manifest = parse_satellite_manifest(
        manifest_text(
            'threshold = "t"\nbranch = "dev"\nrelease = "ship"\npublished_branch = "public"\n'
            'claims = ["README.md", "docs/index.md"]\n'
        )
    )
    assert (manifest.branch, manifest.release, manifest.published_branch) == ("dev", "ship", "public")
    assert tuple(manifest.claims) == ("README.md", "docs/index.md")


def test_satellite_manifest_constructor_defaults_published_branch_to_release():
    manifest = SatelliteManifest([], "t", release="ship")
    assert manifest.published_branch == "ship"
    assert manifest.branch == "main"


def test_manifest_refuses_missing_satellite_table():
    text = manifest_text().replace("[satellite]\n", "").replace(f'threshold = "{THRESHOLD}"\n', "")
    with pytest.raises(ValueError, match="not a satellite's manifest"):
        parse_satellite_manifest(text)


def test_manifest_refuses_missing_threshold():
    with pytest.raises(ValueError, match="threshold"):
        parse_satellite_manifest(manifest_text('branch = "main"\n'))


def test_manifest_refuses_unknown_satellite_key():
    with pytest.raises(ValueError, match="colour"):
        parse_satellite_manifest(manifest_text('threshold = "t"\ncolour = "red"\n'))


def test_manifest_refuses_branch_equal_to_release():
    with pytest.raises(ValueError, match="branch and release"):
        parse_satellite_manifest(manifest_text('threshold = "t"\nbranch = "ship"\nrelease = "ship"\n'))


def test_manifest_refuses_claims_as_a_string():
    with pytest.raises(ValueError, match="claims"):
        parse_satellite_manifest(manifest_text('threshold = "t"\nclaims = "README.md"\n'))


def test_manifest_refuses_claims_as_an_empty_list():
    with pytest.raises(ValueError, match="claims"):
        parse_satellite_manifest(manifest_text('threshold = "t"\nclaims = []\n'))


def test_manifest_refuses_claims_naming_an_absolute_path():
    with pytest.raises(ValueError, match="claims"):
        parse_satellite_manifest(manifest_text('threshold = "t"\nclaims = ["/etc/passwd"]\n'))


def test_manifest_refuses_claims_with_a_dotdot_segment():
    with pytest.raises(ValueError, match="claims"):
        parse_satellite_manifest(manifest_text('threshold = "t"\nclaims = ["docs/../../x"]\n'))


def test_manifest_refuses_blank_published_branch():
    with pytest.raises(ValueError, match="published_branch"):
        parse_satellite_manifest(manifest_text('threshold = "t"\npublished_branch = " "\n'))


def test_manifest_refuses_rule_without_publish():
    text = manifest_text().replace("publish = true\n", "")
    with pytest.raises(ValueError, match="rule 2: a satellite rule must state publish"):
        parse_satellite_manifest(text)


def test_manifest_refuses_archive_rule():
    text = manifest_text().replace('promote = "drop"', 'promote = "archive"')
    with pytest.raises(ValueError, match="rule 2"):
        parse_satellite_manifest(text)


def test_manifest_refuses_exclude_rule():
    text = manifest_text().replace('promote = "drop"', 'promote = "exclude"')
    with pytest.raises(ValueError, match="rule 2"):
        parse_satellite_manifest(text)


def test_manifest_refuses_drop_with_parent_source():
    text = manifest_text().replace('source = "build"', 'source = "parent"')
    with pytest.raises(ValueError, match="rule 2"):
        parse_satellite_manifest(text)


def test_manifest_refuses_carry_with_default_source():
    text = manifest_text().replace('source = "parent"\n', "")
    with pytest.raises(ValueError, match="rule 1"):
        parse_satellite_manifest(text)


def test_manifest_accepts_publish_plan():
    text = manifest_text().replace("publish = true", 'publish = "plan"')
    assert parse_satellite_manifest(text).rules[1].publish == "plan"


def test_manifest_refuses_invalid_toml_and_unknown_top_level_key():
    with pytest.raises(ValueError, match="TOML"):
        parse_satellite_manifest("[satellite\n")
    with pytest.raises(ValueError, match="other"):
        parse_satellite_manifest(manifest_text() + '\nother = "x"\n')


def test_manifest_name_parses():
    manifest = parse_satellite_manifest(manifest_text('threshold = "t"\nname = "directive-loop"\n'))
    assert manifest.name == "directive-loop"


def test_manifest_without_name_gives_empty():
    assert parse_satellite_manifest(manifest_text()).name == ""


def test_manifest_blank_name_raises_naming_name():
    with pytest.raises(ValueError, match="name"):
        parse_satellite_manifest(manifest_text('threshold = "t"\nname = " "\n'))


def test_load_satellite_manifest_and_manifest_at(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_satellite_manifest(tmp_path)
    world = make_world(tmp_path)
    assert load_satellite_manifest(world.repo).threshold == THRESHOLD
    write(world.repo, "hard-assets.toml", manifest_text('threshold = "changed"\n'))
    assert manifest_at(world.repo, world.source).threshold == THRESHOLD
    assert load_satellite_manifest(world.repo).threshold == "changed"


def test_build_owned():
    manifest = parse_satellite_manifest(manifest_text())
    carry, drop = manifest.rules
    assert build_owned(drop) is True
    assert build_owned(carry) is False
    assert build_owned(None) is False


# --------------------------------------------------------------------------------------------
# The plan source (pure)
# --------------------------------------------------------------------------------------------


def test_plan_source_without_plan_commit():
    assert plan_source([]) == (None, "the build has no plan: commit")


def test_plan_source_with_unrecorded_synthesis_commit():
    assert plan_source([("Alpha", "a" * 40), ("Beta", None)]) == (None, "Beta records no Source-Commit")


def test_plan_source_with_differing_commits():
    source, why = plan_source([("Alpha", "a" * 40), ("Beta", "b" * 40)])
    assert source is None
    assert why == f"the plan commits read different commits (Alpha {'a' * 12}, Beta {'b' * 12})"


def test_plan_source_agreeing_commits_move_along_descending_hand_edits():
    seen = []

    def is_ancestor(old, new):
        seen.append((old, new))
        return True

    planned = [("Alpha", "a" * 40), ("Beta", "a" * 40)]
    edits = (("c" * 12, "b" * 40), ("d" * 12, "e" * 40))
    assert plan_source(planned, edits, is_ancestor) == ("e" * 40, "")
    assert seen == [("a" * 40, "b" * 40), ("b" * 40, "e" * 40)]


def test_plan_source_hand_edit_not_descending():
    planned = [("Alpha", "a" * 40)]
    edits = (("c" * 12, "b" * 40),)
    assert plan_source(planned, edits, lambda old, new: False) == (
        None,
        f"the hand-edit {'c' * 12} records Source-Commit: {'b' * 12}, which does not descend from {'a' * 12}",
    )


# --------------------------------------------------------------------------------------------
# Triage, summary and the message (properties 4, 45)
# --------------------------------------------------------------------------------------------


def promotion(**kwargs) -> SatellitePromotion:
    base = dict(
        build="b", build_head="h" * 40, repo=Path("/r"), branch="main", close_packet="c" * 40,
        threshold=THRESHOLD,
    )
    base.update(kwargs)
    return SatellitePromotion(**base)


def test_triage_orders_by_path_alone():
    plan = promotion(replaced=["m", "a"], deleted=["k", "b"])
    assert plan.triage() == ["replace a", "delete  b", "delete  k", "replace m"]


def test_triage_orders_by_path_with_the_decisive_item_last():
    plan = promotion(replaced=["z"], deleted=["y"])
    assert plan.triage() == ["delete  y", "replace z"]


def test_summary():
    plan = promotion(added=["a"], replaced=["b", "c"], deleted=[], unchanged=["d", "e", "f"])
    assert plan.summary() == "1 added, 2 replaced, 0 deleted, 3 unchanged"


def test_promotion_message_template_line_for_line():
    message = promotion_message(
        "b",
        "h" * 40,
        [("Alpha", "s" * 40), ("Beta", None)],
        [("GATE_Alpha_b.md", "PASS"), ("GATE_Beta_b.md", "FAIL (accepted by the Operator: flaky)")],
        "c" * 40,
        THRESHOLD,
        "1 added, 0 replaced, 0 deleted, 0 unchanged",
        "s" * 40,
    )
    assert message.splitlines() == [
        "promote: b's build-owned paths",
        "",
        f"Build: b, HEAD {'h' * 40}.",
        f"Planned from: Alpha {'s' * 40}, Beta not recorded.",
        "Gates: GATE_Alpha_b.md PASS; GATE_Beta_b.md FAIL (accepted by the Operator: flaky).",
        f"Close packet: {'c' * 40}.",
        f"Threshold: {THRESHOLD}.",
        "Carried: 1 added, 0 replaced, 0 deleted, 0 unchanged.",
        "",
        f"Plan-Source: {'s' * 40}",
        "Promoted-Build: b",
    ]


def test_promotion_message_without_plan_gates_or_source():
    message = promotion(threshold="t").message()
    lines = message.splitlines()
    assert "Planned from: not recorded." in lines
    assert "Gates: none recorded." in lines
    assert not any(line.startswith("Plan-Source") for line in lines)
    assert lines[-2:] == ["", "Promoted-Build: b"]


# --------------------------------------------------------------------------------------------
# The dry plan and the promotion (properties 2, 3, 6, 7)
# --------------------------------------------------------------------------------------------


def test_plan_sorts_build_owned_paths(tmp_path):
    world = make_world(tmp_path, gates={"Alpha": PASS_REPORT})
    before = snapshot(world.repo)
    plan = world.plan()
    assert plan.added == ["pkg/new.py"]
    assert plan.replaced == ["pkg/replace.py"]
    assert plan.deleted == ["pkg/gone.py"]
    assert plan.unchanged == ["pkg/keep.py"]
    assert plan.close_packet == world.close
    assert plan.build_head == head(world.build_dir)
    assert plan.planned_from == [("Alpha", world.source)]
    assert plan.plan_source == world.source
    assert plan.gates == [(f"GATE_Alpha_{BUILD}.md", "PASS")]
    assert snapshot(world.repo) == before


def test_promotion_carries_build_owned_paths_only(tmp_path):
    world = make_world(tmp_path)
    write(world.repo, "docs/with space.md", "untracked one\n")
    plan = world.plan()
    assert plan.untracked == ["docs/with space.md"]
    commit = apply_promotion(plan)

    repo = world.repo
    assert commit == head(repo)
    assert (repo / "pkg/replace.py").read_text() == "new\n"
    assert (repo / "pkg/new.py").read_text() == "new file\n"
    assert not (repo / "pkg/gone.py").exists()
    assert (repo / "README.md").read_text() == "satellite readme\n"
    assert (repo / "tests/test_parent_only.py").read_text() == "repo copy\n"
    assert not (repo / "scripts").exists()
    assert not (repo / ".ai/RETROSPECTIVE.md").exists()
    assert not (repo / ".claude").exists()
    assert git(repo, "rev-parse", "HEAD^").stdout.strip() == world.close
    assert status(repo) == "?? \"docs/with space.md\"\n"
    assert "docs/with space.md" not in tree_of(repo)
    assert (repo / "docs/with space.md").read_text() == "untracked one\n"


def test_promotion_stages_a_glob_looking_path_literally(tmp_path):
    files = dict(BUILD_FILES, **{"pkg/[ab]x.py": "glob\n"})
    world = make_world(tmp_path, build_files=files)
    write(world.repo, "pkg/ax.py", "repository's untracked\n")
    plan = world.plan()
    assert "pkg/[ab]x.py" in plan.added
    assert plan.untracked == ["pkg/ax.py"]
    apply_promotion(plan)
    tree = tree_of(world.repo)
    assert "pkg/[ab]x.py" in tree
    assert "pkg/ax.py" not in tree
    assert status(world.repo) == "?? pkg/ax.py\n"
    assert (world.repo / "pkg/ax.py").read_text() == "repository's untracked\n"


def test_tracked_run_log_is_neither_refused_nor_carried(tmp_path):
    world = make_world(tmp_path)
    assert ".claude/run.jsonl" in git(world.build_dir, "ls-files").stdout
    plan = world.plan()
    carried = [carry.path for carry in plan.carry_files]
    assert ".claude/run.jsonl" not in carried + plan.unchanged + plan.deleted
    apply_promotion(plan)
    assert ".claude/run.jsonl" not in tree_of(world.repo)


def test_identical_build_still_commits_with_trailer_and_stages_nothing(tmp_path):
    identical = {rel: text for rel, text in REPO_FILES.items()}
    world = make_world(tmp_path, build_files=identical)
    write(world.repo, "docs/notes.md", "untracked\n")
    plan = world.plan()
    assert (plan.added, plan.replaced, plan.deleted) == ([], [], [])
    apply_promotion(plan)
    assert git(world.repo, "rev-parse", "HEAD^").stdout.strip() == world.close
    assert git(world.repo, "diff", "--name-only", "HEAD^", "HEAD").stdout == ""
    trailer = git(world.repo, "log", "-1", "--format=%(trailers:key=Promoted-Build,valueonly)")
    assert trailer.stdout.strip() == BUILD
    assert status(world.repo) == "?? docs/notes.md\n"
    assert "docs/notes.md" not in tree_of(world.repo)


def test_executable_bit_and_link_travel(tmp_path):
    repo_files = dict(REPO_FILES, **{"pkg/run.sh": "#!/bin/sh\necho hi\n"})
    world = make_world(tmp_path, repo_files=repo_files, build_files=BUILD_FILES)
    (world.build_dir / "pkg/run.sh").write_text("#!/bin/sh\necho hi\n")
    os.chmod(world.build_dir / "pkg/run.sh", 0o755)
    os.symlink("keep.py", world.build_dir / "pkg/link.py")
    commit_all(world.build_dir, "exec and link")
    plan = world.plan()
    assert "pkg/run.sh" in plan.replaced
    assert "pkg/link.py" in plan.added
    apply_promotion(plan)
    listing = git(world.repo, "ls-tree", "HEAD", "pkg/run.sh", "pkg/link.py").stdout
    assert "100755 blob" in listing.splitlines()[1]
    assert listing.splitlines()[0].startswith("120000 blob")
    assert os.readlink(world.repo / "pkg/link.py") == "keep.py"


def test_link_equals_only_a_link_with_the_same_target(tmp_path):
    world = make_world(tmp_path, close=False)
    os.symlink("keep.py", world.repo / "pkg/l.py")
    os.symlink("keep.py", world.repo / "pkg/m.py")
    close = commit_all(world.repo, trailer_message(f"close: {BUILD}", Close_Packet=BUILD))
    os.symlink("replace.py", world.build_dir / "pkg/l.py")
    os.symlink("keep.py", world.build_dir / "pkg/m.py")
    commit_all(world.build_dir, "links")
    plan = world.plan()
    assert plan.close_packet == close
    assert "pkg/l.py" in plan.replaced
    assert "pkg/m.py" in plan.unchanged


def test_apply_promotion_succeeds_with_the_build_deleted(tmp_path):
    world = make_world(tmp_path)
    plan = world.plan()
    shutil.rmtree(world.build_dir)
    apply_promotion(plan)
    assert (world.repo / "pkg/replace.py").read_text() == "new\n"
    assert status(world.repo) == ""


# --------------------------------------------------------------------------------------------
# The message through git (property 4)
# --------------------------------------------------------------------------------------------


def test_promotion_commit_message_and_trailers(tmp_path):
    world = make_world(tmp_path, gates={"Alpha": PASS_REPORT})
    plan = world.plan()
    apply_promotion(plan)
    body = git(world.repo, "log", "-1", "--format=%B").stdout
    assert body.rstrip("\n").splitlines() == [
        f"promote: {BUILD}'s build-owned paths",
        "",
        f"Build: {BUILD}, HEAD {head(world.build_dir)}.",
        f"Planned from: Alpha {world.source}.",
        f"Gates: GATE_Alpha_{BUILD}.md PASS.",
        f"Close packet: {world.close}.",
        f"Threshold: {THRESHOLD}.",
        "Carried: 1 added, 1 replaced, 1 deleted, 1 unchanged.",
        "",
        f"Plan-Source: {world.source}",
        f"Promoted-Build: {BUILD}",
    ]
    read = lambda key: git(  # noqa: E731
        world.repo, "log", "-1", f"--format=%(trailers:key={key},valueonly)"
    ).stdout.strip()
    assert read("Promoted-Build") == BUILD
    assert read("Plan-Source") == world.source


def test_plan_commit_without_trailer_reads_not_recorded(tmp_path):
    world = make_world(tmp_path, plans=[("plan: Alpha", False)])
    plan = world.plan()
    assert plan.planned_from == [("Alpha", None)]
    assert plan.plan_source is None
    assert plan.plan_source_why == "Alpha records no Source-Commit"
    message = plan.message()
    assert "Planned from: Alpha not recorded." in message.splitlines()
    assert "Plan-Source" not in message


def test_accepted_fail_reads_in_gates(tmp_path):
    report = "**Overall Result:** FAIL\n**Accepted by the Operator:** flaky container\n"
    world = make_world(tmp_path, gates={"Alpha": report})
    plan = world.plan()
    assert plan.gates == [(f"GATE_Alpha_{BUILD}.md", "FAIL (accepted by the Operator: flaky container)")]
    assert f"Gates: GATE_Alpha_{BUILD}.md FAIL (accepted by the Operator: flaky container)." in plan.message()


def test_gates_sorted_by_report_name_never_plan_order(tmp_path):
    world = make_world(
        tmp_path,
        plans=[("plan: Beta", True), ("plan: Alpha", True)],
        gates={"Beta": PASS_REPORT, "Alpha": PASS_REPORT},
    )
    plan = world.plan()
    assert [stem for stem, _ in plan.planned_from] == ["Beta", "Alpha"]
    assert plan.gates == [(f"GATE_Alpha_{BUILD}.md", "PASS"), (f"GATE_Beta_{BUILD}.md", "PASS")]
    assert f"Gates: GATE_Alpha_{BUILD}.md PASS; GATE_Beta_{BUILD}.md PASS." in plan.message().splitlines()


# --------------------------------------------------------------------------------------------
# The refusals of plan_promotion (property 8)
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["", ".", "..", "data/sat-1", "../sat-1", "sat-1/"])
def test_refuses_a_path_given_for_a_name(tmp_path, name):
    world = make_world(tmp_path)
    before = snapshot(world.repo)
    with pytest.raises(ValueError, match="not a build name"):
        plan_promotion(world.fw, name, world.repo)
    assert snapshot(world.repo) == before


def test_build_dir_of_gives_the_directory_under_data(tmp_path):
    (tmp_path / "data" / "b1").mkdir(parents=True)
    assert build_dir_of(tmp_path, "b1") == tmp_path / "data" / "b1"
    with pytest.raises(ValueError):
        build_dir_of(tmp_path, "b2")


def test_refuses_no_source_record(tmp_path):
    world = make_world(tmp_path)
    (world.build_dir / ".ai/source_root").unlink()
    refused(world, "not a satellite build")


def test_refuses_another_source(tmp_path):
    world = make_world(tmp_path)
    other = tmp_path / "other-satellite"
    other.mkdir()
    write(world.build_dir, ".ai/source_root", f"{other}\n")
    commit_all(world.build_dir, "elsewhere")
    message = refused(world, "was built from")
    assert str(other) in message


def test_refuses_missing_manifest(tmp_path):
    world = make_world(tmp_path)
    git(world.repo, "rm", "-q", "hard-assets.toml")
    commit_all(world.repo, "drop manifest", allow_empty=True)
    before = snapshot(world.repo)
    with pytest.raises(FileNotFoundError):
        world.plan()
    assert snapshot(world.repo) == before


def test_refuses_another_branch(tmp_path):
    world = make_world(tmp_path)
    git(world.repo, "checkout", "-q", "-b", "feature")
    refused(world, "not its working branch main")


def test_refuses_a_modified_tracked_file(tmp_path):
    world = make_world(tmp_path)
    write(world.repo, "README.md", "edited\n")
    refused(world, "is not clean:  M README.md")


def test_refuses_a_staged_modification_by_its_xy_columns(tmp_path):
    world = make_world(tmp_path)
    write(world.repo, "README.md", "edited\n")
    git(world.repo, "add", "README.md")
    message = refused(world, "is not clean: M  README.md")
    assert message.endswith("is not clean: M  README.md")


def test_refuses_a_staged_new_file_under_a_repository_owned_path(tmp_path):
    world = make_world(tmp_path)
    write(world.repo, "docs/new.md", "staged\n")
    git(world.repo, "add", "docs/new.md")
    refused(world, "is not clean: A  docs/new.md")


def test_refuses_an_untracked_file_under_a_build_owned_path(tmp_path):
    world = make_world(tmp_path)
    write(world.repo, "pkg/stray.py", "stray\n")
    refused(world, "untracked under build-owned paths: pkg/stray.py")


def test_refuses_an_untracked_file_no_rule_classifies(tmp_path):
    world = make_world(tmp_path)
    write(world.repo, "stray.txt", "stray\n")
    refused(world, "untracked, and no rule of hard-assets.toml classifies: stray.txt")


def test_refuses_no_close_packet(tmp_path):
    world = make_world(tmp_path, close=False)
    refused(world, f"no Close-Packet: {BUILD} commit")


def test_refuses_a_superseded_build(tmp_path):
    world = make_world(tmp_path, close=False)
    commit_all(
        world.repo,
        trailer_message("close", Close_Packet=BUILD, Superseded_By="sat-2"),
        allow_empty=True,
    )
    refused(world, "sat-2")


def test_refuses_a_dirty_build(tmp_path):
    world = make_world(tmp_path)
    write(world.build_dir, "pkg/replace.py", "uncommitted\n")
    refused(world, f"the build {BUILD} has uncommitted tracked changes")


def test_refuses_an_unclassified_path_in_the_build(tmp_path):
    world = make_world(tmp_path)
    write(world.build_dir, "other/x.txt", "x\n")
    commit_all(world.build_dir, "unclassified")
    refused(world, "other/x.txt (build)")


def test_refuses_an_unclassified_path_in_the_repository(tmp_path):
    files = dict(REPO_FILES, **{"other/y.txt": "y\n"})
    world = make_world(tmp_path, repo_files=files)
    refused(world, "other/y.txt (repository)")


def test_refusals_come_in_order_repository_before_build(tmp_path):
    world = make_world(tmp_path)
    write(world.build_dir, "pkg/replace.py", "uncommitted\n")
    write(world.repo, "README.md", "edited\n")
    message = refused(world, "is not clean")
    assert "uncommitted tracked changes" not in message


# --------------------------------------------------------------------------------------------
# Refusal 8 and the plan source (properties 35, 42)
# --------------------------------------------------------------------------------------------


def _off_branch_commit(repo: Path) -> str:
    git(repo, "checkout", "-q", "-b", "side")
    sha = commit_all(repo, "side work", allow_empty=True)
    git(repo, "checkout", "-q", "main")
    return sha


def test_refusal_8_hand_edit_off_the_working_branch(tmp_path):
    world = make_world(tmp_path)
    side = _off_branch_commit(world.repo)
    edit = commit_all(
        world.build_dir,
        trailer_message(f"plan: Release, {BUILD} plan review rows R1-R10", Source_Commit=side),
        allow_empty=True,
    )
    message = refused(world, "the plan commit")
    assert message == (
        f"the plan commit {edit[:12]} records Source-Commit: {side}, "
        f"which is not an ancestor of {world.repo}'s HEAD"
    )


def test_refusal_8_synthesis_commit_off_the_working_branch(tmp_path):
    world = make_world(tmp_path, plans=[])
    side = _off_branch_commit(world.repo)
    commit_all(world.build_dir, trailer_message("plan: Alpha", Source_Commit=side), allow_empty=True)
    message = refused(world, "the plan commit Alpha")
    assert message == (
        f"the plan commit Alpha records Source-Commit: {side}, "
        f"which is not an ancestor of {world.repo}'s HEAD"
    )


def test_hand_edit_on_the_branch_moves_the_plan_source(tmp_path):
    world = make_world(tmp_path, close=False)
    later = commit_all(world.repo, "amend the directive", allow_empty=True)
    commit_all(
        world.repo, trailer_message("close", Close_Packet=BUILD), allow_empty=True
    )
    commit_all(
        world.build_dir,
        trailer_message("plan: edit the Alpha rows", Source_Commit=later),
        allow_empty=True,
    )
    assert read_plan_source(world.repo, world.build_dir) == (later, "")


def test_plan_source_read_from_the_build_log_alone(tmp_path):
    world = make_world(tmp_path, close=False)
    descendant = commit_all(world.repo, "amend the Alpha directive", allow_empty=True)
    commit_all(
        world.repo,
        trailer_message("plan: edit the Alpha rows", Source_Commit=descendant),
        allow_empty=True,
    )
    world.close = commit_all(world.repo, trailer_message("close", Close_Packet=BUILD), allow_empty=True)
    assert read_plan_source(world.repo, world.build_dir) == (world.source, "")
    plan = world.plan()
    assert plan.plan_source == world.source
    assert f"Plan-Source: {world.source}" in plan.message().splitlines()
    assert descendant not in plan.message()


# --------------------------------------------------------------------------------------------
# Refusal 9: the layout check at the plan source (property 39)
# --------------------------------------------------------------------------------------------

LAYOUT_BUILD = {
    "delta_console/a.py": "def f():\n    return 1\n",
    "delta_console/b.py": "X = 1\n",
    "tests/test_a.py": "def test_a():\n    pass\n",
}
IMPORT_F = "from delta_console.a import f"


def layout_world(tmp_path, build_files: dict, beta_consumed: list[str] | None = None, owned=True):
    repo_files = {
        "README.md": "satellite readme\n",
        ".ai/_directives/Alpha.contract.md": contract(
            ["delta_console/a.py", "tests/test_a.py"] if owned else None
        ),
        ".ai/_directives/Beta.contract.md": contract(
            ["delta_console/b.py"] if owned else None, beta_consumed
        ),
    }
    return make_world(tmp_path, repo_files=repo_files, build_files=build_files)


def test_layout_refuses_a_file_no_directive_owns(tmp_path):
    world = layout_world(tmp_path, dict(LAYOUT_BUILD, **{"delta_console/c.py": "C = 1\n"}))
    message = refused(world, f"the layout check fails for {BUILD} against the directives at {world.source[:12]}")
    assert "delta_console/c.py" in message


def test_layout_refuses_an_unlisted_import(tmp_path):
    world = layout_world(tmp_path, dict(LAYOUT_BUILD, **{"delta_console/b.py": IMPORT_F + "\n"}))
    message = refused(world, "the layout check fails")
    assert "delta_console/b.py" in message
    assert "delta_console.a" in message
    assert "import f" in message


def test_layout_admits_an_import_listed_at_the_plan_source(tmp_path):
    world = layout_world(
        tmp_path, dict(LAYOUT_BUILD, **{"delta_console/b.py": IMPORT_F + "\n"}), beta_consumed=[IMPORT_F]
    )
    apply_promotion(world.plan())
    assert (world.repo / "delta_console/b.py").read_text() == IMPORT_F + "\n"


def test_layout_reads_the_plan_source_never_the_working_tree(tmp_path):
    world = layout_world(tmp_path, dict(LAYOUT_BUILD, **{"delta_console/b.py": IMPORT_F + "\n"}))
    write(world.repo, ".ai/_directives/Beta.contract.md", contract(["delta_console/b.py"], [IMPORT_F]))
    commit_all(world.repo, "list the import after the plan source")
    message = refused(world, "the layout check fails")
    assert "delta_console/b.py" in message


def test_layout_without_owned_sections_checks_nothing(tmp_path):
    world = layout_world(tmp_path, dict(LAYOUT_BUILD, **{"delta_console/c.py": "C = 1\n"}), owned=False)
    apply_promotion(world.plan())
    assert (world.repo / "delta_console/c.py").is_file()


def test_layout_message_names_eight_findings_then_the_rest(tmp_path):
    extra = {f"delta_console/x{i}.py": "X = 1\n" for i in range(10)}
    world = layout_world(tmp_path, dict(LAYOUT_BUILD, **extra))
    message = refused(world, "the layout check fails")
    shown = "; ".join(f"delta_console/x{i}.py: no directive's §8.1 owns it" for i in range(8))
    assert message == (
        f"the layout check fails for {BUILD} against the directives at {world.source[:12]} "
        f"(10 finding(s)): {shown}; … 2 more"
    )
    assert "x8.py" not in message and "x9.py" not in message


# --------------------------------------------------------------------------------------------
# Refusal 10: the carried paths (property 40)
# --------------------------------------------------------------------------------------------


def carried_world(tmp_path) -> World:
    files = dict(BUILD_FILES, **{"pkg/c1.py": "one\n", "pkg/c2.py": "two\n"})
    world = make_world(tmp_path, build_files=files)
    blobs = [
        git(world.build_dir, "hash-object", rel).stdout.strip() for rel in ("pkg/c1.py", "pkg/c2.py")
    ]
    write(world.build_dir, ".ai/carried", f"{blobs[0]}  pkg/c1.py\n{blobs[1]}  pkg/c2.py\n")
    commit_all(world.build_dir, "carried listing")
    return world


def test_carried_path_edited_is_refused(tmp_path):
    world = carried_world(tmp_path)
    write(world.build_dir, "pkg/c1.py", "edited\n")
    commit_all(world.build_dir, "edit a carried path")
    message = refused(world, "carried path(s) changed")
    assert message == f"carried path(s) changed in {BUILD} since its seed: pkg/c1.py"


def test_carried_path_deleted_is_refused(tmp_path):
    world = carried_world(tmp_path)
    git(world.build_dir, "rm", "-q", "pkg/c2.py")
    commit_all(world.build_dir, "delete a carried path")
    message = refused(world, "carried path(s) changed")
    assert message == f"carried path(s) changed in {BUILD} since its seed: pkg/c2.py (missing)"


def test_carried_paths_unchanged_promote(tmp_path):
    world = carried_world(tmp_path)
    apply_promotion(world.plan())
    assert (world.repo / "pkg/c1.py").read_text() == "one\n"


def test_build_without_carried_listing_promotes(tmp_path):
    world = make_world(tmp_path)
    assert not (world.build_dir / ".ai/carried").exists()
    apply_promotion(world.plan())
    assert status(world.repo) == ""


# ============================================================================================
# promote release and the claims list (DeltaConsoleRelease §4.3)
# ============================================================================================

ZERO = "0" * 40
RELEASE_PUBLISHED = ["README.md", "LICENSE", "mixed/pub.md"]
RELEASE_UNPUBLISHED = [
    "hard-assets.toml",
    "tests/test_parent_only.py",
    "pkg/ax.py",
    "scripts/**",
    "docs/**",
    ".ai/**",
    "private/**",
    "mixed/**",
]
RELEASE_REPO_FILES = dict(
    REPO_FILES,
    **{"LICENSE": "license\n", "docs/x.md": "x\n", "private/secret.txt": "secret\n"},
)
PUBLISHED_AT_P = ["LICENSE", "README.md", "pkg/keep.py", "pkg/new.py", "pkg/replace.py"]
ALPHA = ".ai/_directives/Alpha.md"


def release_manifest(
    *,
    published: list[str] | None = None,
    unpublished: list[str] | None = None,
    owned: list[str] | None = None,
    plan_rule: bool = False,
    satellite: str = "",
) -> str:
    def listed(paths: list[str]) -> str:
        return "[" + ", ".join(f'"{p}"' for p in paths) + "]"

    def rule(paths: list[str], promote: str, source: str, publish: str) -> str:
        return (
            f"\n[[rule]]\npaths = {listed(paths)}\npromote = \"{promote}\"\nsource = \"{source}\"\n"
            f"publish = {publish}\nreason = \"r\"\n"
        )

    text = f'[satellite]\nthreshold = "{THRESHOLD}"\n' + satellite
    text += rule(RELEASE_PUBLISHED if published is None else published, "carry", "parent", "true")
    if plan_rule:
        text += rule([".ai/_directives/**"], "carry", "parent", '"plan"')
    text += rule(RELEASE_UNPUBLISHED if unpublished is None else unpublished, "carry", "parent", "false")
    text += rule(BUILD_OWNED if owned is None else owned, "drop", "build", "true")
    return text


def promoted(tmp_path: Path, *, manifest: str | None = None, repo_files: dict | None = None, **kwargs):
    """A satellite promoted from its closed build: `(world, P)`."""
    world = make_world(
        tmp_path,
        manifest=manifest if manifest is not None else release_manifest(),
        repo_files=RELEASE_REPO_FILES if repo_files is None else repo_files,
        **kwargs,
    )
    return world, apply_promotion(world.plan())


def refs(repo: Path) -> tuple:
    """Every ref, HEAD, status and the index's bytes: equal values mean nothing was written."""
    return (
        git(repo, "for-each-ref", "--format=%(refname) %(objectname)").stdout,
        git(repo, "symbolic-ref", "-q", "HEAD", check=False).stdout,
        head(repo),
        status(repo),
        (repo / ".git" / "index").read_bytes(),
    )


def rev(repo: Path, name: str) -> str | None:
    result = git(repo, "rev-parse", "--verify", "--quiet", name, check=False)
    return result.stdout.strip() or None


def trailer(repo: Path, commit: str, key: str) -> str:
    return git(repo, "log", "-1", f"--format=%(trailers:key={key},valueonly)", commit).stdout.strip()


def blob(repo: Path, commit: str, path: str) -> str:
    return git(repo, "show", f"{commit}:{path}").stdout


def release(repo: Path, tag: str, commit: str | None = None) -> str:
    return apply_release(plan_release(repo, tag, commit=commit))


def release_refused(repo: Path, tag: str, match: str, commit: str | None = None) -> str:
    """`plan_release` raises ValueError containing `match`; no ref, HEAD, status or index moved."""
    before = refs(repo)
    with pytest.raises(ValueError) as caught:
        plan_release(repo, tag, commit=commit)
    assert match in str(caught.value)
    assert refs(repo) == before
    return str(caught.value)


# --------------------------------------------------------------------------------------------
# claim_tokens, Claim and Release (pure)
# --------------------------------------------------------------------------------------------


def test_claim_tokens_splits_a_backtick_span_into_words():
    assert claim_tokens("run `foo bar` then `baz`") == ["foo", "bar", "baz"]


def test_claim_tokens_reads_inline_link_targets_without_fragment_or_dot_slash():
    assert claim_tokens('see [g](./docs/g.md#usage "title") and [d](././docs/)') == ["docs/g.md", "docs"]


def test_claim_tokens_reads_a_reference_definition():
    assert claim_tokens("[guide]: ./docs/guide.md#top") == ["docs/guide.md"]


def test_claim_tokens_discards_a_url_whole_never_stripping_its_scheme():
    line = "`https://example.com/docs/x.md` [m](mailto:docs/x.md) [w](http://h/docs/y.md)"
    assert claim_tokens(line) == []


def test_claim_tokens_drops_a_bare_fragment_and_empty_tokens():
    assert claim_tokens("[top](#top) and `./` and `/`") == []


def test_claim_tokens_counts_a_repeated_token_once_in_discovery_order():
    assert claim_tokens("`b/c.md` [x](a.md) `a.md` [y](./b/c.md)") == ["b/c.md", "a.md"]


def test_claim_tokens_ignores_prose_headings_and_fence_lines():
    assert claim_tokens("Plain docs/x.md prose") == []
    assert claim_tokens("# Heading docs/x.md") == []
    assert claim_tokens("```python") == []
    assert claim_tokens("import docs.x") == []


def test_claim_renders_file_line_token_and_kind():
    assert Claim("README.md", 3, "docs/x.md", CLAIM_PATH).render() == "README.md:3: docs/x.md (unpublished path)"


def release_record(**kwargs) -> Release:
    values = dict(
        repo=Path("/r"),
        tag="v1",
        branch="main",
        release="release",
        commit="c" * 40,
        promotion="p" * 40,
        build="b-1",
        entries=[],
        tip=None,
    )
    values.update(kwargs)
    return Release(**values)


def test_release_claims_summary():
    assert release_record().claims_summary() == "no references outside the published tree"
    claims = [Claim("README.md", 1, "x", CLAIM_PATH), Claim("README.md", 2, "y", CLAIM_TAG)]
    assert release_record(claims=claims).claims_summary() == "2 reference(s) outside the published tree"


def test_release_message_template():
    assert release_record().message().splitlines() == [
        "release: v1",
        "",
        f"The promotion of b-1, released from {'c' * 12}.",
        "",
        f"Promotion-Commit: {'p' * 40}",
        f"Release-Source: {'c' * 40}",
    ]
    lines = release_record(plan_source="s" * 40).message().splitlines()
    assert lines[-1] == f"Plan-Source: {'s' * 40}"


def test_release_lists_default_to_fresh_lists():
    one, two = release_record(), release_record()
    one.claims.append(Claim("a", 1, "b", CLAIM_PATH))
    one.claims_unread.append("x")
    assert two.claims == [] and two.claims_unread == []
    assert (two.plan_source, two.plan_entries, two.plan_note) == (None, 0, "")


# --------------------------------------------------------------------------------------------
# Property 11: the first release
# --------------------------------------------------------------------------------------------


def test_first_release_is_a_root_commit_of_the_published_paths(tmp_path):
    world, promotion = promoted(tmp_path)
    before = (head(world.repo), status(world.repo), (world.repo / ".git/index").read_bytes())
    plan = plan_release(world.repo, "v1")
    assert (plan.commit, plan.promotion, plan.build, plan.tip) == (promotion, promotion, BUILD, None)
    sha = apply_release(plan)
    assert git(world.repo, "log", "-1", "--format=%B", sha).stdout.rstrip("\n") == plan.message().rstrip("\n")
    assert git(world.repo, "rev-list", "--parents", "-n", "1", sha).stdout.split() == [sha]
    assert tree_of(world.repo, sha) == PUBLISHED_AT_P
    assert blob(world.repo, sha, "pkg/replace.py") == "new\n"
    assert trailer(world.repo, sha, "Promotion-Commit") == promotion
    assert trailer(world.repo, sha, "Release-Source") == promotion
    assert rev(world.repo, "refs/heads/release") == sha
    assert git(world.repo, "cat-file", "-t", "refs/tags/v1").stdout.strip() == "tag"
    assert rev(world.repo, "v1^{commit}") == sha
    assert (head(world.repo), status(world.repo), (world.repo / ".git/index").read_bytes()) == before
    assert git(world.repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == "main"


def test_a_carry_commit_laid_out_like_promote_build_is_found_as_the_promotion(tmp_path):
    world = make_world(tmp_path, manifest=release_manifest(), repo_files=RELEASE_REPO_FILES)
    message = (
        "promote: build-x into the framework\n\n"
        "2 added, 1 replaced, 0 deleted\n\n"
        "- pkg/new.py\n- pkg/keep.py\n\n"
        "Promoted-Build: build-x\n"
    )
    write(world.repo, "pkg/new.py", "carried\n")
    git(world.repo, "add", "-A")
    git(world.repo, "commit", "-q", "-m", message)
    carry = head(world.repo)
    plan = plan_release(world.repo, "v1")
    assert (plan.promotion, plan.build) == (carry, "build-x")
    sha = apply_release(plan)
    assert trailer(world.repo, sha, "Promotion-Commit") == carry
    assert "The promotion of build-x, released from" in git(world.repo, "log", "-1", "--format=%B", sha).stdout


# --------------------------------------------------------------------------------------------
# Property 12: a second release
# --------------------------------------------------------------------------------------------


def test_second_release_is_the_first_releases_child_with_the_change(tmp_path):
    world, promotion = promoted(tmp_path)
    first = release(world.repo, "v1")
    change = commit_all(world.repo if write(world.repo, "LICENSE", "license v2\n") else None, "license")
    second = release(world.repo, "v2")
    assert git(world.repo, "rev-parse", f"{second}^").stdout.strip() == first
    assert blob(world.repo, second, "LICENSE") == "license v2\n"
    assert trailer(world.repo, second, "Promotion-Commit") == promotion
    assert trailer(world.repo, second, "Release-Source") == change
    assert rev(world.repo, "refs/heads/release") == second
    assert rev(world.repo, "v2^{commit}") == second


# --------------------------------------------------------------------------------------------
# Property 13: build-owned changes since the promotion
# --------------------------------------------------------------------------------------------


def test_13a_a_build_owned_change_after_the_promotion_is_refused(tmp_path):
    world, promotion = promoted(tmp_path)
    write(world.repo, "pkg/keep.py", "hand edit\n")
    write(world.repo, "README.md", "repository edit\n")
    commit_all(world.repo, "edit")
    message = release_refused(world.repo, "v1", "build-owned path(s) changed")
    assert message == f"build-owned path(s) changed since the promotion {promotion} ({BUILD}): pkg/keep.py"


def test_13b_a_manifest_reclassifying_the_path_after_the_promotion_is_refused(tmp_path):
    world, promotion = promoted(tmp_path)
    write(world.repo, "pkg/keep.py", "hand edit\n")
    write(world.repo, "README.md", "repository edit\n")
    write(world.repo, "hard-assets.toml", release_manifest(unpublished=RELEASE_UNPUBLISHED + ["pkg/keep.py"]))
    commit_all(world.repo, "edit and reclassify")
    assert manifest_at(world.repo, "HEAD").rules[1].paths[-1] == "pkg/keep.py"
    message = release_refused(world.repo, "v1", "build-owned path(s) changed")
    assert message.endswith(f"({BUILD}): pkg/keep.py")


def test_13c_a_path_only_the_commits_manifest_makes_build_owned_is_refused(tmp_path):
    world, promotion = promoted(tmp_path)
    write(world.repo, "docs/x.md", "edited after the promotion\n")
    write(world.repo, "README.md", "repository edit\n")
    unpublished = [p for p in RELEASE_UNPUBLISHED if p != "docs/**"]
    write(world.repo, "hard-assets.toml", release_manifest(unpublished=unpublished, owned=BUILD_OWNED + ["docs/**"]))
    commit_all(world.repo, "edit and own docs")
    message = release_refused(world.repo, "v1", "build-owned path(s) changed")
    assert message.endswith(f"({BUILD}): docs/x.md")
    assert "README.md" not in message and "hard-assets.toml" not in message


def test_a_rename_is_judged_on_both_paths(tmp_path):
    world, promotion = promoted(tmp_path)
    git(world.repo, "mv", "pkg/keep.py", "docs/kept.md")
    commit_all(world.repo, "rename a build-owned file into docs")
    message = release_refused(world.repo, "v1", "build-owned path(s) changed")
    assert message.endswith(": pkg/keep.py")


# --------------------------------------------------------------------------------------------
# Property 14: a release only moves forward, and an unpublished change is nothing to release
# --------------------------------------------------------------------------------------------


def test_releasing_the_promotion_after_a_later_release_is_refused(tmp_path):
    world, promotion = promoted(tmp_path)
    write(world.repo, "LICENSE", "license v2\n")
    later = commit_all(world.repo, "license")
    release(world.repo, "v1", commit=later)
    message = release_refused(world.repo, "v0", "a release only moves forward", commit=promotion)
    assert later[:12] in message and promotion[:12] in message


def test_a_release_whose_only_change_is_unpublished_is_nothing_to_release(tmp_path):
    world, promotion = promoted(tmp_path)
    release(world.repo, "v1")
    write(world.repo, "docs/x.md", "unpublished edit\n")
    commit_all(world.repo, "docs")
    release_refused(world.repo, "v2", "nothing to release")


def test_a_release_with_no_published_path_is_nothing_to_release(tmp_path):
    manifest = release_manifest(published=["nothing/**"], unpublished=RELEASE_UNPUBLISHED + ["README.md", "LICENSE"])
    manifest = manifest.replace("publish = true", "publish = false")
    world, promotion = promoted(tmp_path, manifest=manifest)
    release_refused(world.repo, "v1", "nothing to release")


def test_a_release_tip_with_no_release_source_is_refused(tmp_path):
    world, promotion = promoted(tmp_path)
    git(world.repo, "branch", "release", promotion)
    release_refused(world.repo, "v1", "carries no Release-Source")


# --------------------------------------------------------------------------------------------
# Property 15: each other refusal, every ref unchanged
# --------------------------------------------------------------------------------------------


def test_refuses_no_promotion(tmp_path):
    world = make_world(tmp_path, manifest=release_manifest(), repo_files=RELEASE_REPO_FILES)
    message = release_refused(world.repo, "v1", "no promotion behind")
    assert "Promoted-Build" in message


def test_refuses_a_commit_off_the_working_branch(tmp_path):
    world, promotion = promoted(tmp_path)
    side = _off_branch_commit(world.repo)
    release_refused(world.repo, "v1", "is not in the history of", commit=side)


def test_refuses_a_commit_that_does_not_resolve(tmp_path):
    world, promotion = promoted(tmp_path)
    release_refused(world.repo, "v1", "does not resolve", commit="no-such-commit")


def test_refuses_an_already_released_commit(tmp_path):
    world, promotion = promoted(tmp_path)
    first = release(world.repo, "v1")
    message = release_refused(world.repo, "v2", "is already released on release")
    assert first[:12] in message


def test_refuses_an_existing_tag(tmp_path):
    world, promotion = promoted(tmp_path)
    git(world.repo, "tag", "v1")
    release_refused(world.repo, "v1", "the tag v1 already exists")


@pytest.mark.parametrize("tag", ["-v1", "v 1", "v1..2", "v1~", ""])
def test_refuses_a_malformed_tag(tmp_path, tag):
    world, promotion = promoted(tmp_path)
    release_refused(world.repo, tag, "is not a valid tag name")


def test_refuses_a_promotion_trailer_only_on_a_merged_side_branch(tmp_path):
    world = make_world(tmp_path, manifest=release_manifest(), repo_files=RELEASE_REPO_FILES)
    git(world.repo, "checkout", "-q", "-b", "side")
    commit_all(world.repo, trailer_message("side promotion", Promoted_Build=BUILD), allow_empty=True)
    git(world.repo, "checkout", "-q", "main")
    git(world.repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")
    release_refused(world.repo, "v1", "no promotion behind")


def test_refuses_the_release_branch_checked_out(tmp_path):
    world, promotion = promoted(tmp_path)
    release(world.repo, "v1")
    write(world.repo, "LICENSE", "license v2\n")
    commit_all(world.repo, "license")
    git(world.repo, "worktree", "add", "-q", str(tmp_path / "release-wt"), "release")
    release_refused(world.repo, "v2", "has release checked out")


def test_refuses_an_unclassified_path(tmp_path):
    world, promotion = promoted(tmp_path)
    write(world.repo, "stray/file.txt", "no rule\n")
    commit_all(world.repo, "stray")
    message = release_refused(world.repo, "v1", "classifies")
    assert message.endswith("stray/file.txt")


def test_the_tag_refusal_comes_before_the_promotion_refusal(tmp_path):
    world = make_world(tmp_path, manifest=release_manifest(), repo_files=RELEASE_REPO_FILES)
    git(world.repo, "tag", "v1")
    release_refused(world.repo, "v1", "already exists")
    release_refused(world.repo, "v2", "no promotion behind")


# --------------------------------------------------------------------------------------------
# Property 16 (c)-(g): the apply's races, the default commit and the failed tag
# --------------------------------------------------------------------------------------------


def test_16c_a_release_ref_made_after_a_first_plan_fails_the_apply(tmp_path):
    world, promotion = promoted(tmp_path)
    plan = plan_release(world.repo, "v1")
    assert plan.tip is None
    git(world.repo, "branch", "release", world.source)
    with pytest.raises(ValueError):
        apply_release(plan)
    assert rev(world.repo, "refs/heads/release") == world.source
    assert rev(world.repo, "refs/tags/v1") is None


def test_16d_a_release_ref_moved_after_a_later_plan_fails_the_apply(tmp_path):
    world, promotion = promoted(tmp_path)
    first = release(world.repo, "v1")
    write(world.repo, "LICENSE", "license v2\n")
    commit_all(world.repo, "license")
    plan = plan_release(world.repo, "v2")
    assert plan.tip == first
    git(world.repo, "update-ref", "refs/heads/release", world.source)
    with pytest.raises(ValueError):
        apply_release(plan)
    assert rev(world.repo, "refs/heads/release") == world.source
    assert rev(world.repo, "refs/tags/v2") is None


def test_16e_with_no_commit_a_detached_head_releases_the_working_branch_tip(tmp_path):
    world, promotion = promoted(tmp_path)
    write(world.repo, "LICENSE", "license v2\n")
    tip = commit_all(world.repo, "license")
    git(world.repo, "checkout", "-q", "--detach", promotion)
    sha = release(world.repo, "v1")
    assert trailer(world.repo, sha, "Release-Source") == tip
    assert trailer(world.repo, sha, "Release-Source") != promotion
    assert head(world.repo) == promotion


def test_16f_a_first_release_whose_tag_appears_after_the_plan_removes_the_ref(tmp_path):
    world, promotion = promoted(tmp_path)
    plan = plan_release(world.repo, "v1")
    git(world.repo, "tag", "v1", world.source)
    with pytest.raises(ValueError) as caught:
        apply_release(plan)
    assert str(caught.value).startswith("tag v1 failed; refs/heads/release removed: ")
    assert rev(world.repo, "refs/heads/release") is None
    assert rev(world.repo, "refs/tags/v1") == world.source
    git(world.repo, "tag", "-d", "v1")
    sha = release(world.repo, "v1")
    assert rev(world.repo, "refs/heads/release") == sha
    assert rev(world.repo, "v1^{commit}") == sha


def test_16g_a_later_release_whose_tag_appears_after_the_plan_moves_the_ref_back(tmp_path):
    world, promotion = promoted(tmp_path)
    first = release(world.repo, "v1")
    write(world.repo, "LICENSE", "license v2\n")
    commit_all(world.repo, "license")
    plan = plan_release(world.repo, "v2")
    git(world.repo, "tag", "v2", world.source)
    with pytest.raises(ValueError) as caught:
        apply_release(plan)
    assert str(caught.value).startswith(f"tag v2 failed; refs/heads/release moved back to {first[:12]}: ")
    assert rev(world.repo, "refs/heads/release") == first
    assert rev(world.repo, "refs/tags/v2") == world.source
    git(world.repo, "tag", "-d", "v2")
    second = release(world.repo, "v2")
    assert git(world.repo, "rev-parse", f"{second}^").stdout.strip() == first


def test_apply_release_leaves_the_working_tree_index_and_branch_untouched(tmp_path):
    world, promotion = promoted(tmp_path)
    write(world.repo, "docs/untracked.md", "untracked\n")
    before = refs(world.repo)
    sha = apply_release(plan_release(world.repo, "v1"))
    after = refs(world.repo)
    assert after[1:] == before[1:]
    assert f"refs/heads/release {sha}" in after[0]
    assert (world.repo / "docs/untracked.md").read_text() == "untracked\n"


# --------------------------------------------------------------------------------------------
# Property 17: the claims list
# --------------------------------------------------------------------------------------------


@pytest.fixture
def fake_home(tmp_path, monkeypatch) -> str:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    assert str(Path.home()) == str(home)
    return str(home)


def claims_world(tmp_path: Path, home: str):
    """A first release `v1`, then a README full of references and two working-branch tags."""
    repo_files = dict(
        RELEASE_REPO_FILES,
        **{"docs/secret.md": "s\n", "mixed/pub.md": "pub\n", "mixed/priv.md": "priv\n"},
    )
    world, promotion = promoted(tmp_path, repo_files=repo_files)
    release(world.repo, "v1")
    readme = "\n".join(
        [
            "Tags `v-work` and `v-ann`, and the earlier release `v1`.",
            f"Unpublished `docs/guide.md` beside published `pkg/keep.py`, and {home}/b.txt",
            "The directory `./docs/` is unpublished.",
            "See [the guide](./docs/guide.md#usage) for more.",
            "[secret]: docs/secret.md",
            "In `mixed/` only `mixed/priv.md` is unpublished, not `mixed/pub.md`.",
            "Plain prose naming docs/guide.md and v-work is no claim.",
            f"Logs at {home}/logs/run.txt, then `docs/secret.md`; not {home}2/x, ~/notes or /Users/<you>/notes.",
            "Also `https://example.com/docs/guide.md` and [m](mailto:docs/guide.md).",
            "",
        ]
    )
    write(world.repo, "README.md", readme)
    commit = commit_all(world.repo, "readme")
    git(world.repo, "tag", "v-work")
    git(world.repo, "tag", "-a", "v-ann", "-m", "annotated")
    return world, commit


def test_17_the_claims_list(tmp_path, fake_home):
    world, commit = claims_world(tmp_path, fake_home)
    plan = plan_release(world.repo, "v2")
    assert [claim.render() for claim in plan.claims] == [
        "README.md:1: v-work (tag not on the release branch)",
        "README.md:1: v-ann (tag not on the release branch)",
        "README.md:2: docs/guide.md (unpublished path)",
        f"README.md:2: {fake_home}/b.txt (home path)",
        "README.md:3: docs (unpublished path)",
        "README.md:4: docs/guide.md (unpublished path)",
        "README.md:5: docs/secret.md (unpublished path)",
        "README.md:6: mixed/priv.md (unpublished path)",
        f"README.md:8: {fake_home}/logs/run.txt (home path)",
        "README.md:8: docs/secret.md (unpublished path)",
    ]
    assert plan.claims_unread == []
    assert plan.claims_summary() == "10 reference(s) outside the published tree"


def test_17_claims_never_refuse_and_the_release_is_made(tmp_path, fake_home):
    world, commit = claims_world(tmp_path, fake_home)
    sha = release(world.repo, "v2")
    assert trailer(world.repo, sha, "Release-Source") == commit


def test_17_the_claims_file_is_read_from_the_commit_never_the_working_tree(tmp_path, fake_home):
    world, promotion = promoted(tmp_path)
    write(world.repo, "README.md", "edited in the working tree: `docs/x.md`\n")
    plan = plan_release(world.repo, "v1")
    assert plan.claims == []
    assert plan.claims_summary() == "no references outside the published tree"


def test_17_a_tag_is_listed_unless_in_the_release_tips_history(tmp_path, fake_home):
    world, promotion = promoted(tmp_path)
    git(world.repo, "tag", "early", world.source)
    write(world.repo, "README.md", "`early` `v1`\n")
    commit_all(world.repo, "readme")
    plan = plan_release(world.repo, "v1")
    assert [claim.render() for claim in plan.claims] == ["README.md:1: early (tag not on the release branch)"]


def test_17_an_unpublished_claims_file_is_refused(tmp_path):
    manifest = release_manifest(satellite='claims = ["README.md", "docs/x.md"]\n')
    world, promotion = promoted(tmp_path, manifest=manifest)
    message = release_refused(world.repo, "v1", "claims file(s) not published")
    assert message == f"claims file(s) not published at {promotion[:12]}: docs/x.md"


def test_17_an_explicit_published_claims_file_is_read(tmp_path, fake_home):
    manifest = release_manifest(satellite='claims = ["LICENSE"]\n')
    world, promotion = promoted(tmp_path, manifest=manifest)
    write(world.repo, "LICENSE", "see `docs/x.md`\n")
    write(world.repo, "README.md", "see `private/secret.txt`\n")
    commit_all(world.repo, "cite")
    plan = plan_release(world.repo, "v1")
    assert [claim.render() for claim in plan.claims] == ["LICENSE:1: docs/x.md (unpublished path)"]


def test_17_a_default_readme_absent_from_the_published_tree_is_one_line(tmp_path, fake_home):
    published = [p for p in RELEASE_PUBLISHED if p != "README.md"]
    manifest = release_manifest(published=published, unpublished=RELEASE_UNPUBLISHED + ["README.md"])
    world, promotion = promoted(tmp_path, manifest=manifest)
    plan = plan_release(world.repo, "v1")
    assert plan.claims_unread == [f"README.md: not in the published tree of {promotion[:12]}; no claims read"]
    assert plan.claims == []
    apply_release(plan)


# --------------------------------------------------------------------------------------------
# Property 18: a published release branch
# --------------------------------------------------------------------------------------------


def pushed(tmp_path: Path, manifest: str | None = None, published_branch: str = "release"):
    """A first release pushed to a bare remote, its local tag and release branch then deleted."""
    world, promotion = promoted(tmp_path, manifest=manifest)
    first = release(world.repo, "v1")
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(world.repo, "remote", "add", "origin", str(bare))
    git(world.repo, "push", "-q", "origin", f"release:{published_branch}", "v1")
    assert rev(world.repo, f"refs/remotes/origin/{published_branch}") == first
    git(world.repo, "tag", "-d", "v1")
    git(world.repo, "branch", "-D", "release")
    write(world.repo, "LICENSE", "the fix\n")
    commit_all(world.repo, "fix")
    return world, first


def test_18a_a_published_release_with_no_local_branch_is_refused(tmp_path):
    world, first = pushed(tmp_path)
    message = release_refused(world.repo, "v2", "release has been published")
    assert f"refs/remotes/origin/release is at {first}, a release commit" in message
    assert "git branch release refs/remotes/origin/release" in message


def test_18b_with_the_branch_restored_the_fix_is_released_as_its_child(tmp_path):
    world, first = pushed(tmp_path)
    git(world.repo, "branch", "release", "refs/remotes/origin/release")
    sha = release(world.repo, "v2")
    assert git(world.repo, "rev-parse", f"{sha}^").stdout.strip() == first
    assert blob(world.repo, sha, "LICENSE") == "the fix\n"


def test_18c_the_published_branch_names_the_remote_tracking_ref(tmp_path):
    manifest = release_manifest(satellite='published_branch = "main"\n')
    world, first = pushed(tmp_path, manifest=manifest, published_branch="main")
    message = release_refused(world.repo, "v2", "release has been published")
    assert f"refs/remotes/origin/main is at {first}" in message


def test_18d_a_backup_of_the_working_branch_never_blocks_a_first_release(tmp_path):
    manifest = release_manifest(satellite='published_branch = "main"\n')
    world, promotion = promoted(tmp_path, manifest=manifest)
    bare = tmp_path / "backup.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(world.repo, "remote", "add", "backup", str(bare))
    git(world.repo, "push", "-q", "backup", "main:main")
    assert rev(world.repo, "refs/remotes/backup/main") == promotion
    sha = release(world.repo, "v1")
    assert rev(world.repo, "refs/heads/release") == sha


# --------------------------------------------------------------------------------------------
# Directives from the plan commit (properties 26-29, 31-34)
# --------------------------------------------------------------------------------------------


def directive_world(
    tmp_path: Path,
    *,
    amend_before_promotion: bool = False,
    plans: list[tuple[str, bool]] | None = None,
    s_text: str = "alpha v1\n",
    c_text: str = "alpha v3\n",
    claims: str = "",
):
    """S holds `alpha v1`; optionally P `alpha v2`; after P, the plan rule and `alpha v3` at C."""
    repo_files = dict(RELEASE_REPO_FILES, **{ALPHA: s_text})
    world = make_world(
        tmp_path, manifest=release_manifest(), repo_files=repo_files, plans=plans, close=False
    )
    if amend_before_promotion:
        write(world.repo, ALPHA, "alpha v2\n")
        commit_all(world.repo, "amend the directive before the promotion")
    world.close = commit_all(world.repo, trailer_message("close", Close_Packet=BUILD), allow_empty=True)
    promotion = apply_promotion(world.plan())
    write(world.repo, "hard-assets.toml", release_manifest(plan_rule=True, satellite=claims))
    write(world.repo, ALPHA, c_text)
    write(world.repo, ".ai/_directives/Beta.md", "beta, written after the plan\n")
    commit = commit_all(world.repo, "the plan rule, an amended directive and a new one")
    return world, promotion, commit


def test_27a_plan_entries_are_classified_by_the_commits_manifest(tmp_path):
    world, promotion, commit = directive_world(tmp_path)
    assert "plan" not in blob(world.repo, world.source, "hard-assets.toml")
    assert "plan" not in blob(world.repo, promotion, "hard-assets.toml")
    sha = release(world.repo, "v1")
    assert ALPHA in tree_of(world.repo, sha)


def test_27b_the_directive_is_published_as_the_plan_read_it(tmp_path):
    world, promotion, commit = directive_world(tmp_path)
    sha = release(world.repo, "v1")
    assert blob(world.repo, sha, ALPHA) == "alpha v1\n"


def test_27c_a_directive_written_after_the_plan_is_not_published(tmp_path):
    world, promotion, commit = directive_world(tmp_path)
    sha = release(world.repo, "v1")
    assert ".ai/_directives/Beta.md" not in tree_of(world.repo, sha)
    assert ".ai/_directives/Beta.md" in tree_of(world.repo, commit)


def test_27d_each_published_path_is_one_entry(tmp_path):
    world, promotion, commit = directive_world(tmp_path)
    plan = plan_release(world.repo, "v1")
    paths = [path for _, _, path in plan.entries]
    assert len(paths) == len(set(paths))
    assert paths == sorted(PUBLISHED_AT_P + [ALPHA])
    assert plan.plan_entries == 1


def test_27e_the_release_commit_carries_plan_source(tmp_path):
    world, promotion, commit = directive_world(tmp_path)
    assert trailer(world.repo, promotion, "Plan-Source") == world.source
    sha = release(world.repo, "v1")
    assert trailer(world.repo, sha, "Plan-Source") == world.source
    assert trailer(world.repo, sha, "Release-Source") == commit


def test_27g_a_directive_amended_before_the_promotion_is_published_as_s_holds_it(tmp_path):
    world, promotion, commit = directive_world(tmp_path, amend_before_promotion=True)
    assert blob(world.repo, promotion, ALPHA) == "alpha v2\n"
    sha = release(world.repo, "v1")
    assert blob(world.repo, sha, ALPHA) == "alpha v1\n"


def test_27h_the_claims_are_read_as_s_holds_the_directive(tmp_path, fake_home):
    world, promotion, commit = directive_world(
        tmp_path,
        s_text="cites `docs/x.md`\n",
        c_text="cites `private/secret.txt`\n",
        claims=f'claims = ["{ALPHA}"]\n',
    )
    plan = plan_release(world.repo, "v1")
    assert [claim.render() for claim in plan.claims] == [f"{ALPHA}:1: docs/x.md (unpublished path)"]


def test_28_a_plan_source_off_the_working_branch_is_refused(tmp_path):
    world = make_world(tmp_path, manifest=release_manifest(), repo_files=RELEASE_REPO_FILES)
    side = _off_branch_commit(world.repo)
    promotion = commit_all(
        world.repo,
        trailer_message("promote: by hand", Plan_Source=side, Promoted_Build=BUILD),
        allow_empty=True,
    )
    message = release_refused(world.repo, "v1", "which is not an ancestor of it")
    assert message == (
        f"the promotion {promotion[:12]} records Plan-Source: {side}, which is not an ancestor "
        "of it: its directives cannot be published"
    )


def test_29_a_promotion_with_no_plan_source_publishes_the_directive_as_it_holds_it(tmp_path):
    world, promotion, commit = directive_world(
        tmp_path, amend_before_promotion=True, plans=[("plan: Alpha", True), ("plan: Beta", False)]
    )
    assert trailer(world.repo, promotion, "Plan-Source") == ""
    plan = plan_release(world.repo, "v1")
    assert plan.plan_source is None
    assert plan.plan_note == (
        f"the promotion {promotion[:12]} records no Plan-Source: the publish = \"plan\" paths "
        "are published as it holds them"
    )
    sha = apply_release(plan)
    assert blob(world.repo, sha, ALPHA) == "alpha v2\n"
    assert trailer(world.repo, sha, "Plan-Source") == ""


def test_26_read_plan_source_one_commit_when_every_plan_commit_read_it(tmp_path):
    world = make_world(tmp_path, plans=[("plan: Alpha", True), ("plan: Beta", True)])
    assert read_plan_source(world.repo, world.build_dir) == (world.source, "")


def test_26_read_plan_source_two_that_differ(tmp_path):
    world = make_world(tmp_path, plans=[("plan: Alpha", True)], close=False)
    later = commit_all(world.repo, "later", allow_empty=True)
    commit_all(world.build_dir, trailer_message("plan: Beta", Source_Commit=later), allow_empty=True)
    source, why = read_plan_source(world.repo, world.build_dir)
    assert source is None
    assert why == f"the plan commits read different commits (Alpha {world.source[:12]}, Beta {later[:12]})"


def test_26_read_plan_source_one_with_no_source_commit(tmp_path):
    world = make_world(tmp_path, plans=[("plan: Alpha", True), ("plan: Beta", False)])
    assert read_plan_source(world.repo, world.build_dir) == (None, "Beta records no Source-Commit")


def test_26_read_plan_source_none(tmp_path):
    world = make_world(tmp_path, plans=[])
    assert read_plan_source(world.repo, world.build_dir) == (None, "the build has no plan: commit")


def hand_edit_world(tmp_path: Path, subject: str | None = None, record: str = "descendant"):
    """A synthesis commit recording A, then a hand-edit recording B (a descendant of A by default)."""
    world = make_world(tmp_path, close=False)
    a = world.source
    b = commit_all(world.repo, "amend after A", allow_empty=True)
    c = commit_all(world.repo, "amend after B", allow_empty=True)
    recorded = {"descendant": b, "none": None}.get(record, record)
    trailers = {"Source_Commit": recorded} if recorded else {}
    commit_all(
        world.build_dir,
        trailer_message(subject or "plan: edit the Alpha rows", **trailers),
        allow_empty=True,
    )
    world.close = commit_all(world.repo, trailer_message("close", Close_Packet=BUILD), allow_empty=True)
    return world, a, b, c


def test_31_the_source_moves_along_hand_edits_that_form_one_line(tmp_path):
    world, a, b, c = hand_edit_world(tmp_path)
    commit_all(world.build_dir, trailer_message("plan: edit again", Source_Commit=c), allow_empty=True)
    assert read_plan_source(world.repo, world.build_dir) == (c, "")


def test_31_a_hand_edit_not_descending_from_the_source_gives_none(tmp_path):
    world, a, b, c = hand_edit_world(tmp_path)
    commit_all(world.build_dir, trailer_message("plan: edit back", Source_Commit=a), allow_empty=True)
    source, why = read_plan_source(world.repo, world.build_dir)
    assert source is None
    assert f"does not descend from {b[:12]}" in why


def test_32b_the_promotion_carries_the_hand_edits_plan_source(tmp_path):
    world, a, b, c = hand_edit_world(tmp_path)
    promotion = apply_promotion(world.plan())
    assert trailer(world.repo, promotion, "Plan-Source") == b


def test_32c_a_directive_amended_after_b_is_released_as_it_stood_at_b(tmp_path):
    world = make_world(
        tmp_path,
        manifest=release_manifest(plan_rule=True),
        repo_files=dict(RELEASE_REPO_FILES, **{ALPHA: "alpha at A\n"}),
        close=False,
    )
    write(world.repo, ALPHA, "alpha at B\n")
    b = commit_all(world.repo, "amend at B")
    commit_all(world.build_dir, trailer_message("plan: edit the Alpha rows", Source_Commit=b), allow_empty=True)
    write(world.repo, ALPHA, "alpha after B\n")
    commit_all(world.repo, "amend after B")
    world.close = commit_all(world.repo, trailer_message("close", Close_Packet=BUILD), allow_empty=True)
    promotion = apply_promotion(world.plan())
    assert trailer(world.repo, promotion, "Plan-Source") == b
    sha = release(world.repo, "v1")
    assert blob(world.repo, sha, ALPHA) == "alpha at B\n"


def test_32d_a_hand_edit_subject_with_no_planned_stem_carries_plan_source(tmp_path):
    world, a, b, c = hand_edit_world(tmp_path, subject=f"plan: Release, {BUILD} plan review rows R1-R10")
    promotion = apply_promotion(world.plan())
    assert trailer(world.repo, promotion, "Plan-Source") == b


def test_33_a_hand_edit_with_no_trailer_leaves_the_synthesis_source(tmp_path):
    world, a, b, c = hand_edit_world(tmp_path, record="none")
    assert read_plan_source(world.repo, world.build_dir) == (a, "")
    promotion = apply_promotion(world.plan())
    assert trailer(world.repo, promotion, "Plan-Source") == a


def test_34_a_hand_edit_behind_head_not_descending_from_the_synthesis_source(tmp_path):
    world = make_world(tmp_path, plans=[], close=False)
    a = commit_all(world.repo, "A", allow_empty=True)
    commit_all(world.build_dir, trailer_message("plan: Alpha", Source_Commit=a), allow_empty=True)
    commit_all(
        world.build_dir,
        trailer_message("plan: edit the Alpha rows", Source_Commit=world.source),
        allow_empty=True,
    )
    world.close = commit_all(world.repo, trailer_message("close", Close_Packet=BUILD), allow_empty=True)
    plan = world.plan()
    assert plan.plan_source is None
    assert f"which does not descend from {a[:12]}" in plan.plan_source_why
    assert "Plan-Source" not in plan.message()


# ============================================================================================
# promote publish (§4.4): property 19
# ============================================================================================

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40


def publish_record(**kwargs) -> Publish:
    values = dict(
        repo=Path("/sat"),
        tag="v1",
        remote="origin",
        release="release",
        published_branch="public",
        tip=SHA_A,
        tag_object=SHA_B,
        remote_branch=None,
        remote_tag=None,
    )
    values.update(kwargs)
    return Publish(**values)


def test_publish_refspecs_and_argv():
    plan = publish_record()
    assert plan.refspecs() == ["refs/heads/release:refs/heads/public", "refs/tags/v1:refs/tags/v1"]
    assert plan.argv() == [
        "git",
        "push",
        "--atomic",
        "--no-follow-tags",
        "origin",
        "refs/heads/release:refs/heads/public",
        "refs/tags/v1:refs/tags/v1",
    ]


def test_publish_published_needs_both_refs_at_the_pushed_values():
    assert publish_record(remote_branch=SHA_A, remote_tag=SHA_B).published is True
    assert publish_record(remote_branch=SHA_A, remote_tag=None).published is False
    assert publish_record(remote_branch=None, remote_tag=SHA_B).published is False
    assert publish_record(remote_branch=SHA_A, remote_tag=SHA_A).published is False
    assert publish_record(remote_branch=SHA_C, remote_tag=SHA_B).published is False


def bare_remote(tmp_path: Path, repo: Path, name: str = "origin") -> Path:
    bare = tmp_path / f"{name}.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(repo, "remote", "add", name, str(bare))
    return bare


def released(tmp_path: Path, *, manifest: str | None = None, tags: tuple[str, ...] = ("v1",)):
    """A promoted satellite released once per tag, with an empty bare remote `origin`: `(world, bare)`."""
    world, _ = promoted(tmp_path, manifest=manifest)
    for index, tag in enumerate(tags):
        if index:
            write(world.repo, "LICENSE", f"license {tag}\n")
            commit_all(world.repo, f"license {tag}")
        release(world.repo, tag)
    return world, bare_remote(tmp_path, world.repo)


def remote_refs(bare: Path) -> dict[str, str]:
    output = git(bare, "for-each-ref", "--format=%(refname) %(objectname)").stdout
    return dict(line.split(" ", 1) for line in output.splitlines())


def publish_refused(repo: Path, tag: str, remote: str, match: str, bare: Path | None = None) -> str:
    """`plan_publish` raises ValueError containing `match`; neither repository's refs moved."""
    before = (refs(repo), remote_refs(bare) if bare is not None else None)
    with pytest.raises(ValueError) as caught:
        plan_publish(repo, tag, remote)
    assert match in str(caught.value)
    assert (refs(repo), remote_refs(bare) if bare is not None else None) == before
    return str(caught.value)


def test_19_publish_puts_exactly_the_release_branch_and_tag_on_the_remote(tmp_path):
    world, bare = released(tmp_path)
    tip, tag_object = rev(world.repo, "refs/heads/release"), rev(world.repo, "refs/tags/v1")
    assert tag_object != tip  # an annotated tag: its object, never the commit
    git(world.repo, "tag", "wip", "main")  # a tag on the working branch
    git(world.repo, "tag", "-a", "follow", "-m", "follow", "release")  # annotated, on release
    git(world.repo, "config", "push.followTags", "true")
    plan = plan_publish(world.repo, "v1", "origin")
    assert (plan.release, plan.published_branch, plan.tip, plan.tag_object) == (
        "release",
        "release",
        tip,
        tag_object,
    )
    assert (plan.remote_branch, plan.remote_tag, plan.published) == (None, None, False)
    results = apply_publish(plan)
    assert remote_refs(bare) == {"refs/heads/release": tip, "refs/tags/v1": tag_object}
    assert results == [("refs/heads/release", None, tip), ("refs/tags/v1", None, tag_object)]


def test_19_published_branch_main_puts_the_release_tip_at_the_remotes_main(tmp_path):
    manifest = release_manifest(satellite='published_branch = "main"\n')
    world, bare = released(tmp_path, manifest=manifest)
    tip, tag_object = rev(world.repo, "refs/heads/release"), rev(world.repo, "refs/tags/v1")
    assert rev(world.repo, "refs/heads/main") != tip
    results = apply_publish(plan_publish(world.repo, "v1", "origin"))
    assert remote_refs(bare) == {"refs/heads/main": tip, "refs/tags/v1": tag_object}
    assert results[0] == ("refs/heads/main", None, tip)


def test_19_a_second_publish_of_the_same_tag_is_already_published(tmp_path):
    world, bare = released(tmp_path)
    apply_publish(plan_publish(world.repo, "v1", "origin"))
    after = remote_refs(bare)
    plan = plan_publish(world.repo, "v1", "origin")
    assert plan.published is True
    assert (plan.remote_branch, plan.remote_tag) == (plan.tip, plan.tag_object)
    assert remote_refs(bare) == after


def test_19_an_older_releases_tag_is_pushed_alone_to_a_remote_at_the_tip(tmp_path):
    world, bare = released(tmp_path, tags=("v1", "v2"))
    apply_publish(plan_publish(world.repo, "v2", "origin"))
    tip = rev(world.repo, "refs/heads/release")
    v1 = rev(world.repo, "refs/tags/v1")
    assert rev(world.repo, "v1^{commit}") != tip
    plan = plan_publish(world.repo, "v1", "origin")
    assert (plan.remote_branch, plan.remote_tag, plan.published) == (tip, None, False)
    results = apply_publish(plan)
    assert results == [("refs/heads/release", tip, tip), ("refs/tags/v1", None, v1)]
    assert remote_refs(bare) == {
        "refs/heads/release": tip,
        "refs/tags/v1": v1,
        "refs/tags/v2": rev(world.repo, "refs/tags/v2"),
    }


def test_19_a_remote_whose_update_hook_rejects_tags_receives_neither_ref(tmp_path):
    world, bare = released(tmp_path)
    hook = bare / "hooks" / "update"
    hook.write_text('#!/bin/sh\ncase "$1" in refs/tags/*) exit 1 ;; esac\nexit 0\n')
    hook.chmod(0o755)
    plan = plan_publish(world.repo, "v1", "origin")
    with pytest.raises(RuntimeError, match=r"nothing published \(the push is atomic\)"):
        apply_publish(plan)
    assert remote_refs(bare) == {}


def test_19_a_remote_that_does_not_hold_the_pushed_refs_after_the_push_fails_the_read_back(tmp_path):
    world, bare = released(tmp_path)
    hook = bare / "hooks" / "post-receive"
    hook.write_text("#!/bin/sh\n/bin/rm -f refs/tags/v1\nexit 0\n")
    hook.chmod(0o755)
    plan = plan_publish(world.repo, "v1", "origin")
    with pytest.raises(RuntimeError, match="reading it back gives"):
        apply_publish(plan)
    assert "refs/tags/v1" not in remote_refs(bare)


def test_19_a_publish_false_manifest_publishes_with_the_working_trees_branch_names(tmp_path):
    manifest = release_manifest(satellite='release = "shipped"\npublished_branch = "public"\n')
    world, bare = released(tmp_path, manifest=manifest)
    tip = rev(world.repo, "refs/heads/shipped")
    assert "hard-assets.toml" not in tree_of(world.repo, tip)
    results = apply_publish(plan_publish(world.repo, "v1", "origin"))
    assert remote_refs(bare) == {"refs/heads/public": tip, "refs/tags/v1": rev(world.repo, "refs/tags/v1")}
    assert results[0] == ("refs/heads/public", None, tip)


# --------------------------------------------------------------------------------------------
# Property 19: each refusal of plan_publish
# --------------------------------------------------------------------------------------------


def test_19_refuses_a_repository_with_no_remote(tmp_path):
    world, _ = promoted(tmp_path)
    release(world.repo, "v1")
    message = publish_refused(world.repo, "v1", "origin", "has no remote")
    assert "the console never does" in message


def test_19_refuses_an_unknown_remote_naming_the_remotes_it_has(tmp_path):
    world, bare = released(tmp_path)
    bare_remote(tmp_path, world.repo, name="backup")
    message = publish_refused(world.repo, "v1", "upstream", "has no remote 'upstream'", bare)
    assert "backup, origin" in message


def test_19_refuses_a_tag_off_the_release_branch(tmp_path):
    world, bare = released(tmp_path)
    git(world.repo, "tag", "-a", "off", "-m", "off", "main")
    publish_refused(world.repo, "off", "origin", "is not on release", bare)


def test_19_refuses_the_remotes_tag_at_another_commit(tmp_path):
    world, bare = released(tmp_path)
    git(world.repo, "tag", "-a", "other", "-m", "other", "main")
    git(world.repo, "push", "-q", "origin", "refs/tags/other:refs/tags/v1")
    message = publish_refused(world.repo, "v1", "origin", "a published tag is never moved", bare)
    assert f"already has the tag v1 at {rev(world.repo, 'refs/tags/other')}" in message


def test_19_refuses_the_remotes_tag_at_another_annotated_object_on_the_same_commit(tmp_path):
    world, bare = released(tmp_path)
    git(world.repo, "tag", "-a", "twin", "-m", "twin", "v1^{commit}")
    assert rev(world.repo, "twin^{commit}") == rev(world.repo, "v1^{commit}")
    assert rev(world.repo, "refs/tags/twin") != rev(world.repo, "refs/tags/v1")
    git(world.repo, "push", "-q", "origin", "refs/tags/twin:refs/tags/v1")
    message = publish_refused(world.repo, "v1", "origin", "a published tag is never moved", bare)
    assert f"already has the tag v1 at {rev(world.repo, 'refs/tags/twin')}" in message


def test_19_refuses_a_non_fast_forward(tmp_path):
    world, bare = released(tmp_path)
    git(world.repo, "push", "-q", "origin", "refs/heads/main:refs/heads/release")
    publish_refused(world.repo, "v1", "origin", "is not an ancestor of release", bare)


def test_19_refuses_a_remote_tip_this_repository_lacks(tmp_path):
    world, bare = released(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    git(elsewhere, "init", "-q", "-b", "main")
    write(elsewhere, "other.md", "elsewhere\n")
    lacked = commit_all(elsewhere, "elsewhere")
    git(elsewhere, "push", "-q", str(bare), "HEAD:refs/heads/release")
    message = publish_refused(world.repo, "v1", "origin", "fetch origin and look first", bare)
    assert f"is at {lacked}, which {world.repo} does not hold" in message


def test_19_refuses_the_tag_published_without_the_branch(tmp_path):
    world, bare = released(tmp_path)
    git(world.repo, "push", "-q", "origin", "refs/tags/v1:refs/tags/v1")
    publish_refused(world.repo, "v1", "origin", "publish the newest release's tag", bare)


def test_19_refuses_the_branch_published_without_the_tag(tmp_path):
    world, bare = released(tmp_path)
    git(world.repo, "push", "-q", "origin", "refs/heads/release:refs/heads/release")
    publish_refused(world.repo, "v1", "origin", "changed outside promote publish", bare)


def test_19_refuses_a_missing_release_branch(tmp_path):
    world, _ = promoted(tmp_path)
    bare = bare_remote(tmp_path, world.repo)
    git(world.repo, "tag", "-a", "v1", "-m", "v1", "main")
    publish_refused(world.repo, "v1", "origin", "has no release branch release", bare)


def test_19_refuses_a_missing_tag(tmp_path):
    world, bare = released(tmp_path)
    publish_refused(world.repo, "v9", "origin", "has no tag v9", bare)


def test_19_refuses_an_invalid_published_branch(tmp_path):
    manifest = release_manifest(satellite='published_branch = "bad..name"\n')
    world, bare = released(tmp_path, manifest=manifest)
    publish_refused(world.repo, "v1", "origin", "is not a valid branch name", bare)


# --------------------------------------------------------------------------------------------
# Refusal order, close packet, gates, carry details and release paths (properties 51–57, 59–60)
# --------------------------------------------------------------------------------------------


def test_59_a_plan_source_that_names_no_commit_is_refused(tmp_path):
    world = make_world(tmp_path, manifest=release_manifest(), repo_files=RELEASE_REPO_FILES)
    bogus = "ab" * 20
    promotion = commit_all(
        world.repo,
        trailer_message("promote: by hand", Plan_Source=bogus, Promoted_Build=BUILD),
        allow_empty=True,
    )
    message = release_refused(world.repo, "v1", "which is not an ancestor of it")
    assert message == (
        f"the promotion {promotion[:12]} records Plan-Source: {bogus}, which is not an ancestor "
        "of it: its directives cannot be published"
    )


def test_51_only_a_close_packet_naming_the_build_counts(tmp_path):
    world = make_world(tmp_path, close=False)
    commit_all(world.repo, trailer_message("close: other", Close_Packet="other"), allow_empty=True)
    refused(world, f"no Close-Packet: {BUILD} commit")


def test_52a_the_branch_refusal_comes_before_the_close_packet_refusal(tmp_path):
    world = make_world(tmp_path, close=False)
    git(world.repo, "checkout", "-q", "-b", "feature")
    message = refused(world, "is on feature, not its working branch main")
    assert "Close-Packet" not in message


def test_52b_a_named_working_branch_is_the_one_required(tmp_path):
    manifest = manifest_text(f'threshold = "{THRESHOLD}"\nbranch = "trunk"\n')
    world = make_world(tmp_path, manifest=manifest)
    refused(world, "is on main, not its working branch trunk")


def test_52c_the_close_packet_refusal_comes_before_classification(tmp_path):
    world = make_world(tmp_path, close=False)
    write(world.build_dir, "other/x.txt", "x\n")
    commit_all(world.build_dir, "unclassified")
    message = refused(world, f"no Close-Packet: {BUILD} commit")
    assert "classifies" not in message


def test_53_an_unaccepted_fail_reads_plain_fail(tmp_path):
    world = make_world(tmp_path, gates={"Alpha": "**Overall Result:** FAIL\n"})
    plan = world.plan()
    assert plan.gates == [(f"GATE_Alpha_{BUILD}.md", "FAIL")]
    assert f"Gates: GATE_Alpha_{BUILD}.md FAIL." in plan.message().splitlines()


def test_54_several_changed_carried_paths_join_with_a_comma_and_space(tmp_path):
    world = carried_world(tmp_path)
    write(world.build_dir, "pkg/c1.py", "edited\n")
    write(world.build_dir, "pkg/c2.py", "edited\n")
    commit_all(world.build_dir, "edit both carried paths")
    message = refused(world, "carried path(s) changed")
    assert message == f"carried path(s) changed in {BUILD} since its seed: pkg/c1.py, pkg/c2.py"


def test_55_a_deletion_removes_the_directories_it_leaves_empty(tmp_path):
    repo_files = dict(REPO_FILES, **{"pkg/sub/deep/only.py": "x\n"})
    world = make_world(tmp_path, repo_files=repo_files)
    plan = world.plan()
    assert "pkg/sub/deep/only.py" in plan.deleted
    apply_promotion(plan)
    assert not (world.repo / "pkg/sub").exists()
    assert (world.repo / "pkg").is_dir()


def test_56a_a_dropped_executable_bit_is_replaced(tmp_path):
    repo_files = dict(REPO_FILES, **{"pkg/run.sh": "#!/bin/sh\n"})
    world = make_world(tmp_path, close=False, repo_files=repo_files)
    os.chmod(world.repo / "pkg/run.sh", 0o755)
    git(world.repo, "add", "pkg/run.sh")
    commit_all(world.repo, trailer_message(f"close: {BUILD}", Close_Packet=BUILD), allow_empty=True)
    write(world.build_dir, "pkg/run.sh", "#!/bin/sh\n")
    commit_all(world.build_dir, "the same script, not executable")
    plan = world.plan()
    assert "pkg/run.sh" in plan.replaced
    apply_promotion(plan)
    assert git(world.repo, "ls-files", "-s", "pkg/run.sh").stdout.startswith("100644 ")


def test_56b_a_link_equals_only_a_link_with_the_same_target_text(tmp_path):
    world = make_world(tmp_path, close=False)
    write(world.repo, "pkg/file.py", "t")
    os.symlink("t", world.repo / "pkg/was_link.py")
    close = commit_all(world.repo, trailer_message(f"close: {BUILD}", Close_Packet=BUILD))
    os.symlink("t", world.build_dir / "pkg/file.py")
    write(world.build_dir, "pkg/was_link.py", "t")
    commit_all(world.build_dir, "a link where a file was, and a file where a link was")
    plan = world.plan()
    assert plan.close_packet == close
    assert {"pkg/file.py", "pkg/was_link.py"} <= set(plan.replaced)
    apply_promotion(plan)
    assert os.path.islink(world.repo / "pkg/file.py")
    assert not os.path.islink(world.repo / "pkg/was_link.py")


def test_57_manifest_at_a_commit_without_the_manifest_raises_file_not_found(tmp_path):
    world = make_world(tmp_path)
    git(world.repo, "rm", "-q", "hard-assets.toml")
    bare = commit_all(world.repo, "no manifest")
    with pytest.raises(FileNotFoundError, match="no hard-assets.toml at"):
        manifest_at(world.repo, bare)


def test_60_a_published_path_with_non_ascii_characters_is_released_as_it_is(tmp_path):
    name = "pages/a bé.md"
    manifest = release_manifest(published=RELEASE_PUBLISHED + ["pages/**"])
    world, promotion = promoted(
        tmp_path, manifest=manifest, repo_files=dict(RELEASE_REPO_FILES, **{name: "x\n"})
    )
    sha = release(world.repo, "v1")
    names = git(world.repo, "-c", "core.quotepath=off", "ls-tree", "-r", "--name-only", sha).stdout.splitlines()
    assert name in names
    assert blob(world.repo, sha, name) == "x\n"
