"""`promote satellite`, `promote release`, `promote publish` and `promote framework`: registration,
rendering, the prompt, the carry and the release (DeltaConsoleRelease §4.2–§4.5, §5.1, §5.4).

Every case runs `main(argv=…)` in-process on real git repositories under `tmp_path`; nothing
pushes, and `PATH` holds `git` alone.
"""

from __future__ import annotations

import importlib.abc
import io
import os
import shutil
import sys
from pathlib import Path

import pytest

from delta_console.cli import build_parser, main, parse_arguments
from delta_console.commands import release
from delta_console.satellite import CLAIM_PATH, Claim, Publish, Release, SatellitePromotion
from tests.gitrepo import git, head, snapshot, status
from tests.test_inplace import BUILD as FW_BUILD
from tests.test_inplace import ROOT_ENV, STEP_NAMES, make_framework, stub_wire
from tests.test_satellite import (
    BUILD,
    BUILD_FILES,
    SHA_A,
    SHA_B,
    THRESHOLD,
    World,
    claims_world,
    commit_all,
    directive_world,
    fake_home,
    hand_edit_world,
    make_world,
    manifest_text,
    promoted,
    publish_record,
    pushed,
    refs,
    released,
    remote_refs,
    rev,
    trailer,
    trailer_message,
    write,
)

GIT_BIN = shutil.which("git")
STYLE = "[bold]x[/bold]"
GLOB = "docs/[abc]*.md"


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
        monkeypatch.setenv(key, "release test")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "release@test.invalid")


@pytest.fixture(autouse=True)
def non_interactive(monkeypatch):
    """stdin is not a terminal unless a case says otherwise."""
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))


def satellite(world: World, *extra: str, repo: bool = True) -> int:
    argv = ["promote", "satellite", "--build", world.build, "--framework-root", str(world.fw)]
    if repo:
        argv += ["--repo", str(world.repo)]
    return main([*argv, *extra])


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


# --------------------------------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------------------------------


def test_promote_satellite_flags_parse():
    args = parse_arguments(
        ["promote", "satellite", "--build", "b", "--repo", "/r", "--dry-run", "-y", "--framework-root", "/f"]
    )
    assert args.build == "b"
    assert args.repo == Path("/r")
    assert args.dry_run is True and args.yes is True
    assert args.framework_root == "/f"
    args = parse_arguments(["promote", "satellite", "--build", "b"])
    assert args.repo is None and args.dry_run is False and args.yes is False


def test_58_the_satellite_leaf_takes_the_long_yes_flag():
    assert parse_arguments(["promote", "satellite", "--build", "b", "--yes"]).yes is True


def test_register_needs_no_promote_group_made_first():
    parser, registry = build_parser()
    release.register(registry)
    group = registry.group("promote")
    assert "satellite" in group.names()
    assert group.help is None
    group = registry.group("promote", help="promotion")
    assert group.help == "promotion"


def test_register_keeps_the_promote_group_help(capsys):
    with pytest.raises(SystemExit):
        main(["promote", "--help"])
    out = capsys.readouterr().out
    assert "promotion: the gap report" in out
    assert "satellite" in out


def test_missing_build_exits_2(tmp_path, capsys):
    assert main(["promote", "satellite", "--framework-root", str(tmp_path)]) == 2
    assert "--build" in capsys.readouterr().err


# --------------------------------------------------------------------------------------------
# The dry run (property 2)
# --------------------------------------------------------------------------------------------


def test_dry_run_lists_triage_summary_threshold_and_writes_nothing(tmp_path, capsys):
    world = make_world(tmp_path)
    write(world.repo, "docs/with space.md", "one\n")
    write(world.repo, "docs/other.md", "two\n")
    before = snapshot(world.repo)
    assert satellite(world, "--dry-run") == 0
    lines = capsys.readouterr().out.splitlines()
    assert snapshot(world.repo) == before
    assert f"Threshold: {THRESHOLD} (the Operator's call)" in lines
    assert "Triage: 2 file(s) the carry deletes or replaces under build-owned paths" in lines
    assert "  delete  pkg/gone.py" in lines
    assert "  replace pkg/replace.py" in lines
    out = "\n".join(lines)
    for absent in ("pkg/new.py", "pkg/keep.py", "README.md", "tests/test_parent_only.py"):
        assert absent not in out
    assert "2 untracked file(s) under repository-owned paths, never staged:" in lines
    assert "  left untracked docs/with space.md" in lines
    assert "  left untracked docs/other.md" in lines
    assert "carry: 1 added, 1 replaced, 1 deleted, 1 unchanged" in lines
    assert f"plan source {world.source} (Plan-Source)" in lines
    assert lines[-1] == "dry run — nothing written"


def test_dry_run_without_plan_source_says_why(tmp_path, capsys):
    world = make_world(tmp_path, plans=[])
    assert satellite(world, "--dry-run") == 0
    out = capsys.readouterr().out
    assert (
        'no Plan-Source: the build has no plan: commit; a release publishes the publish = "plan" '
        "paths as the promotion holds them"
    ) in out


# --------------------------------------------------------------------------------------------
# The live run (properties 3, 9, 10)
# --------------------------------------------------------------------------------------------


def test_live_run_with_yes_commits_and_advises(tmp_path, capsys):
    world = make_world(tmp_path)
    assert satellite(world, "-y") == 0
    out = capsys.readouterr().out.splitlines()
    commit = head(world.repo)
    assert f"Promoted: {commit}" in out
    assert out[-1] == (
        "Next: the satellite's own check on the promoted tree (its persona names it), then "
        f"deltactl promote release --tag <tag> --repo {world.repo.resolve()}"
    )
    assert git(world.repo, "rev-parse", "HEAD^").stdout.strip() == world.close
    assert (world.repo / "pkg/replace.py").read_text() == "new\n"
    assert status(world.repo) == ""


def test_live_run_without_yes_non_interactive_exits_2_and_writes_nothing(tmp_path, capsys):
    world = make_world(tmp_path)
    before = snapshot(world.repo)
    assert satellite(world) == 2
    err = capsys.readouterr().err
    assert "Refusing to promote in a non-interactive environment without -y/--yes" in err
    assert snapshot(world.repo) == before
    assert (world.repo / "pkg/replace.py").read_text() == "old\n"


def test_live_run_declined_at_the_prompt_writes_nothing(tmp_path, capsys, monkeypatch):
    world = make_world(tmp_path)
    monkeypatch.setattr(sys, "stdin", _Tty(""))
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt="": prompts.append(prompt) or "n")
    before = snapshot(world.repo)
    assert satellite(world) == 2
    assert "Aborted by user" in capsys.readouterr().err
    assert prompts == [f"Promote {BUILD} into {world.repo.resolve()}? [y/N] "]
    assert snapshot(world.repo) == before


def test_live_run_accepted_at_the_prompt_commits(tmp_path, monkeypatch):
    world = make_world(tmp_path)
    monkeypatch.setattr(sys, "stdin", _Tty(""))
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    assert satellite(world) == 0
    assert git(world.repo, "rev-parse", "HEAD^").stdout.strip() == world.close


class _RefuseConsole(importlib.abc.MetaPathFinder):
    def __init__(self) -> None:
        self.attempts: list[str] = []

    def find_spec(self, name, path=None, target=None):
        if name == "delta_console" or name.startswith("delta_console."):
            self.attempts.append(name)
            raise ImportError(f"refused import of {name} after apply_promotion began")
        return None


def test_live_run_with_every_console_module_purged(tmp_path, monkeypatch, capsys):
    world = make_world(tmp_path)
    real = release.apply_promotion
    blocker = _RefuseConsole()
    saved: dict = {}

    def purged(plan):
        for name in list(sys.modules):
            if name == "delta_console" or name.startswith("delta_console."):
                saved[name] = sys.modules.pop(name)
        sys.meta_path.insert(0, blocker)
        return real(plan)

    monkeypatch.setattr(release, "apply_promotion", purged)
    try:
        code = satellite(world, "-y")
    finally:
        if blocker in sys.meta_path:
            sys.meta_path.remove(blocker)
        sys.modules.update(saved)
    assert code == 0
    assert "delta_console.satellite" in saved
    assert blocker.attempts == []
    trailer = git(world.repo, "log", "-1", "--format=%(trailers:key=Promoted-Build,valueonly)")
    assert trailer.stdout.strip() == BUILD


# --------------------------------------------------------------------------------------------
# The repository resolver (property 36)
# --------------------------------------------------------------------------------------------


def test_satellite_run_from_a_subdirectory_reads_the_git_top_level(tmp_path, monkeypatch, capsys):
    world = make_world(tmp_path)
    monkeypatch.chdir(world.repo / "docs")
    assert satellite(world, "--dry-run", repo=False) == 0
    out = capsys.readouterr().out.splitlines()
    assert f"Repository: {world.repo.resolve()}" in out


def test_satellite_repo_resolves_a_given_path(tmp_path):
    (tmp_path / "r").mkdir()
    assert release._satellite_repo(tmp_path / "r" / ".." / "r") == (tmp_path / "r").resolve()


def test_satellite_repo_outside_git_is_refused(tmp_path, monkeypatch):
    outside = tmp_path / "plain"
    outside.mkdir()
    monkeypatch.chdir(outside)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    with pytest.raises(ValueError, match="not inside a git repository"):
        release._satellite_repo(None)


# --------------------------------------------------------------------------------------------
# Literal rendering (property 37)
# --------------------------------------------------------------------------------------------


def test_satellite_renders_data_values_literally(tmp_path, capsys):
    threshold = f"{STYLE} {GLOB}"
    build = "b[abc]*"
    manifest = manifest_text(f'threshold = "{threshold}"\n')
    repo_files = {"README.md": "r\n", "pkg/[abc]*.py": "old\n", "pkg/[bold]x.py": "gone\n"}
    build_files = dict(BUILD_FILES, **{"pkg/[abc]*.py": "new\n"})
    world = make_world(
        tmp_path,
        build=build,
        manifest=manifest,
        repo_files=repo_files,
        build_files=build_files,
        repo_name="sat[bold]x[abc]*",
    )
    assert satellite(world, "--dry-run") == 0
    lines = capsys.readouterr().out.splitlines()
    assert f"Build: {build}" in lines
    assert f"Repository: {world.repo.resolve()}" in lines
    assert f"Threshold: {threshold} (the Operator's call)" in lines
    assert "  replace pkg/[abc]*.py" in lines
    assert "  delete  pkg/[bold]x.py" in lines


def test_satellite_renders_a_branch_literally(tmp_path, monkeypatch, capsys):
    plan = SatellitePromotion(
        build=f"b{STYLE}",
        build_head="h" * 40,
        repo=tmp_path / "repo",
        branch=f"{STYLE}{GLOB}",
        close_packet="c" * 40,
        threshold=f"{STYLE} {GLOB}",
        replaced=[GLOB],
        deleted=[f"docs/{STYLE}.md"],
        untracked=[f"docs/{STYLE}{GLOB}"],
    )
    monkeypatch.setattr(release, "plan_promotion", lambda root, build, repo: plan)
    (tmp_path / "fw").mkdir()
    argv = ["promote", "satellite", "--build", "b", "--repo", str(tmp_path), "--dry-run"]
    assert main([*argv, "--framework-root", str(tmp_path / "fw")]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert f"Build: b{STYLE}" in lines
    assert f"Repository: {tmp_path / 'repo'}" in lines
    assert f"Working branch: {STYLE}{GLOB}" in lines
    assert f"Threshold: {STYLE} {GLOB} (the Operator's call)" in lines
    assert f"  replace {GLOB}" in lines
    assert f"  delete  docs/{STYLE}.md" in lines
    assert f"  left untracked docs/{STYLE}{GLOB}" in lines


def test_refusal_reaches_main_as_exit_2(tmp_path, capsys):
    world = make_world(tmp_path)
    write(world.repo, "README.md", "edited\n")
    before = snapshot(world.repo)
    assert satellite(world, "--dry-run") == 2
    assert "is not clean" in capsys.readouterr().err
    assert snapshot(world.repo) == before


def test_layout_refusal_in_the_dry_run_exits_2(tmp_path, capsys):
    from tests.test_satellite import LAYOUT_BUILD, layout_world

    world = layout_world(tmp_path, dict(LAYOUT_BUILD, **{"delta_console/c.py": "C = 1\n"}))
    before = snapshot(world.repo)
    assert satellite(world, "--dry-run") == 2
    err = capsys.readouterr().err
    assert "the layout check fails" in err and "delta_console/c.py" in err
    assert snapshot(world.repo) == before


def test_carried_refusal_in_the_dry_run_exits_2(tmp_path, capsys):
    from tests.test_satellite import carried_world

    world = carried_world(tmp_path)
    write(world.build_dir, "pkg/c1.py", "edited\n")
    commit_all(world.build_dir, "edit a carried path")
    before = snapshot(world.repo)
    assert satellite(world, "--dry-run") == 2
    assert f"carried path(s) changed in {BUILD} since its seed: pkg/c1.py" in capsys.readouterr().err
    assert snapshot(world.repo) == before
    assert os.path.isdir(world.build_dir)


# ============================================================================================
# promote release (§4.3)
# ============================================================================================


def release_cli(repo: Path | None, *extra: str, tag: str = "v1") -> int:
    argv = ["promote", "release", "--tag", tag]
    if repo is not None:
        argv += ["--repo", str(repo)]
    return main([*argv, *extra])


def test_promote_release_flags_parse():
    args = parse_arguments(
        ["promote", "release", "--tag", "v1", "--repo", "/r", "--commit", "abc", "--dry-run", "--framework-root", "/f"]
    )
    assert (args.tag, args.repo, args.commit, args.dry_run) == ("v1", Path("/r"), "abc", True)
    assert args.framework_root == "/f"
    args = parse_arguments(["promote", "release", "--tag", "v1"])
    assert (args.repo, args.commit, args.dry_run) == (None, None, False)


def test_promote_release_requires_a_tag(capsys):
    with pytest.raises(SystemExit) as caught:
        main(["promote", "release"])
    assert caught.value.code == 2
    assert "--tag" in capsys.readouterr().err


def test_register_adds_release_beside_satellite():
    parser, registry = build_parser()
    release.register(registry)
    assert {"satellite", "release"} <= set(registry.group("promote").names())


def test_16a_a_release_dry_run_writes_no_ref(tmp_path, capsys):
    world, promotion = promoted(tmp_path)
    before = refs(world.repo)
    assert release_cli(world.repo, "--dry-run") == 0
    lines = capsys.readouterr().out.splitlines()
    assert refs(world.repo) == before
    assert rev(world.repo, "refs/heads/release") is None and rev(world.repo, "refs/tags/v1") is None
    assert f"Commit: {promotion}" in lines
    assert f"Promotion: {promotion} ({BUILD})" in lines
    assert "Published paths: 5" in lines
    assert "Release tip: none; the first release is a root commit on release" in lines
    assert lines[-1] == "dry run — nothing written"


def test_16b_a_release_runs_with_no_framework_root_set(tmp_path, monkeypatch, capsys):
    world, promotion = promoted(tmp_path)
    monkeypatch.delenv("DELTA_FRAMEWORK_ROOT", raising=False)

    def never(arg):
        raise AssertionError("promote release resolved the framework root")

    monkeypatch.setattr(release, "resolve_framework_root", never)
    assert release_cli(world.repo) == 0
    sha = rev(world.repo, "refs/heads/release")
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == f"released v1 as {sha} on release; nothing pushed"
    assert rev(world.repo, "v1^{commit}") == sha
    assert release_cli(world.repo, "--framework-root", str(tmp_path / "no-such-root"), tag="v2") == 2
    assert "already released" in capsys.readouterr().err


def test_release_commit_flag_releases_that_commit(tmp_path, capsys):
    world, promotion = promoted(tmp_path)
    write(world.repo, "LICENSE", "license v2\n")
    commit_all(world.repo, "license")
    assert release_cli(world.repo, "--commit", promotion) == 0
    sha = rev(world.repo, "refs/heads/release")
    assert trailer(world.repo, sha, "Release-Source") == promotion


def test_17_a_clean_readme_prints_no_references(tmp_path, fake_home, capsys):
    world, promotion = promoted(tmp_path)
    assert release_cli(world.repo, "--dry-run") == 0
    lines = capsys.readouterr().out.splitlines()
    claims = lines.index("Claims:")
    assert lines[claims + 1] == "  no references outside the published tree"


def test_17_a_listed_claim_is_printed_before_released_and_the_release_is_made(tmp_path, fake_home, capsys):
    world, commit = claims_world(tmp_path, fake_home)
    assert release_cli(world.repo, tag="v2") == 0
    lines = capsys.readouterr().out.splitlines()
    sha = rev(world.repo, "refs/heads/release")
    released = lines.index(f"released v2 as {sha} on release; nothing pushed")
    listed = lines.index("  README.md:1: v-work (tag not on the release branch)")
    summary = lines.index("  10 reference(s) outside the published tree")
    assert listed < summary < released
    assert trailer(world.repo, sha, "Release-Source") == commit


def test_17_a_missing_default_readme_prints_its_one_line(tmp_path, fake_home, capsys):
    from tests.test_satellite import RELEASE_PUBLISHED, RELEASE_UNPUBLISHED, release_manifest

    published = [p for p in RELEASE_PUBLISHED if p != "README.md"]
    manifest = release_manifest(published=published, unpublished=RELEASE_UNPUBLISHED + ["README.md"])
    world, promotion = promoted(tmp_path, manifest=manifest)
    assert release_cli(world.repo, "--dry-run") == 0
    lines = capsys.readouterr().out.splitlines()
    claims = lines.index("Claims:")
    assert lines[claims + 1 : claims + 3] == [
        f"  README.md: not in the published tree of {promotion[:12]}; no claims read",
        "  no references outside the published tree",
    ]


def test_18a_a_published_release_is_refused_in_the_dry_run(tmp_path, capsys):
    world, first = pushed(tmp_path)
    before = refs(world.repo)
    assert release_cli(world.repo, "--dry-run", tag="v2") == 2
    err = capsys.readouterr().err
    assert f"refs/remotes/origin/release is at {first}, a release commit" in err
    assert "git branch release refs/remotes/origin/release" in err
    assert refs(world.repo) == before


def test_27f_the_dry_run_prints_the_plan_source_count(tmp_path, capsys):
    world, promotion, commit = directive_world(tmp_path)
    assert release_cli(world.repo, "--dry-run") == 0
    lines = capsys.readouterr().out.splitlines()
    assert (
        f"1 of them from Plan-Source {world.source}, the commit the build was planned from" in lines
    )


def test_29_the_dry_run_prints_the_plan_note(tmp_path, capsys):
    world, promotion, commit = directive_world(
        tmp_path, plans=[("plan: Alpha", True), ("plan: Beta", False)]
    )
    assert release_cli(world.repo, "--dry-run") == 0
    lines = capsys.readouterr().out.splitlines()
    assert (
        f"the promotion {promotion[:12]} records no Plan-Source: the publish = \"plan\" paths are "
        "published as it holds them"
    ) in lines
    assert not any("of them from Plan-Source" in line for line in lines)


def test_32a_the_satellite_dry_run_prints_the_hand_edits_plan_source(tmp_path, capsys):
    world, a, b, c = hand_edit_world(tmp_path)
    assert satellite(world, "--dry-run") == 0
    assert f"plan source {b} (Plan-Source)" in capsys.readouterr().out.splitlines()


def test_32d_a_hand_edit_subject_with_no_planned_stem_in_the_dry_run(tmp_path, capsys):
    world, a, b, c = hand_edit_world(tmp_path, subject=f"plan: Release, {BUILD} plan review rows R1-R10")
    assert satellite(world, "--dry-run") == 0
    assert f"plan source {b} (Plan-Source)" in capsys.readouterr().out.splitlines()


def test_34_the_satellite_dry_run_says_why_there_is_no_plan_source(tmp_path, capsys):
    world = make_world(tmp_path, plans=[], close=False)
    a = commit_all(world.repo, "A", allow_empty=True)
    commit_all(world.build_dir, trailer_message("plan: Alpha", Source_Commit=a), allow_empty=True)
    edit = commit_all(
        world.build_dir,
        trailer_message("plan: edit the Alpha rows", Source_Commit=world.source),
        allow_empty=True,
    )
    commit_all(world.repo, trailer_message("close", Close_Packet=BUILD), allow_empty=True)
    assert satellite(world, "--dry-run") == 0
    out = capsys.readouterr().out
    assert (
        f"no Plan-Source: the hand-edit {edit[:12]} records Source-Commit: {world.source[:12]}, "
        f"which does not descend from {a[:12]}"
    ) in out


def test_36_release_dry_run_from_a_subdirectory_reads_the_git_top_level(tmp_path, monkeypatch, capsys):
    world, promotion = promoted(tmp_path)
    monkeypatch.chdir(world.repo / "docs")
    assert release_cli(None, "--dry-run") == 0
    lines = capsys.readouterr().out.splitlines()
    assert f"Repository: {world.repo.resolve()}" in lines
    assert lines[-1] == "dry run — nothing written"


def test_38_release_renders_data_values_literally(tmp_path, monkeypatch, capsys):
    value = f"{STYLE}{GLOB}"
    plan = Release(
        repo=tmp_path,
        tag=f"t{value}",
        branch=f"b{value}",
        release=f"r{value}",
        commit=f"c{value}",
        promotion=f"p{value}",
        build=f"build{value}",
        entries=[("100644", "0" * 40, GLOB)],
        tip=f"tip{value}",
        claims=[Claim(GLOB, 1, STYLE, CLAIM_PATH)],
        claims_unread=[f"{STYLE}: unread"],
        plan_source=f"s{value}",
        plan_entries=1,
    )
    seen = []
    monkeypatch.setattr(release, "plan_release", lambda repo, tag, commit=None: seen.append(tag) or plan)
    assert main(["promote", "release", "--tag", "t", "--repo", str(tmp_path), "--dry-run"]) == 0
    assert seen == ["t"]
    lines = capsys.readouterr().out.splitlines()
    assert f"Tag: t{value}" in lines
    assert f"Working branch: b{value}" in lines
    assert f"Release branch: r{value}" in lines
    assert f"Commit: c{value}" in lines
    assert f"Promotion: p{value} (build{value})" in lines
    assert f"Release tip: tip{value}" in lines
    assert f"1 of them from Plan-Source s{value}, the commit the build was planned from" in lines
    assert f"  {STYLE}: unread" in lines
    assert f"  {GLOB}:1: {STYLE} (unpublished path)" in lines


def test_38_the_live_release_line_renders_literally(tmp_path, monkeypatch, capsys):
    value = f"{STYLE}{GLOB}"
    plan = Release(
        repo=tmp_path,
        tag=f"t{value}",
        branch="main",
        release=f"r{value}",
        commit="c" * 40,
        promotion="p" * 40,
        build="b",
        entries=[],
        tip=None,
    )
    monkeypatch.setattr(release, "plan_release", lambda repo, tag, commit=None: plan)
    monkeypatch.setattr(release, "apply_release", lambda p: f"sha{value}")
    assert main(["promote", "release", "--tag", "t", "--repo", str(tmp_path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-1] == f"released t{value} as sha{value} on r{value}; nothing pushed"


# ============================================================================================
# promote publish (§4.4)
# ============================================================================================


def publish_cli(repo: Path | None, *extra: str, tag: str = "v1", remote: str = "origin") -> int:
    argv = ["promote", "publish", "--tag", tag, "--remote", remote]
    if repo is not None:
        argv += ["--repo", str(repo)]
    return main([*argv, *extra])


def test_promote_publish_flags_parse():
    args = parse_arguments(
        ["promote", "publish", "--tag", "v1", "--remote", "origin", "--repo", "/r", "--dry-run", "--framework-root", "/f"]
    )
    assert (args.tag, args.remote, args.repo, args.dry_run) == ("v1", "origin", Path("/r"), True)
    assert args.framework_root == "/f"
    args = parse_arguments(["promote", "publish", "--tag", "v1", "--remote", "origin"])
    assert (args.repo, args.dry_run) == (None, False)


@pytest.mark.parametrize("missing", ["--tag", "--remote"])
def test_promote_publish_requires_tag_and_remote(capsys, missing):
    argv = {"--tag": ["--remote", "origin"], "--remote": ["--tag", "v1"]}[missing]
    with pytest.raises(SystemExit) as caught:
        main(["promote", "publish", *argv])
    assert caught.value.code == 2
    assert missing in capsys.readouterr().err


def test_register_adds_publish_beside_satellite_and_release():
    parser, registry = build_parser()
    release.register(registry)
    assert {"satellite", "release", "publish"} <= set(registry.group("promote").names())


def test_19_the_dry_run_prints_both_refspecs_and_pushes_nothing(tmp_path, capsys):
    world, bare = released(tmp_path)
    tip, tag_object = rev(world.repo, "refs/heads/release"), rev(world.repo, "refs/tags/v1")
    before = refs(world.repo)
    assert publish_cli(world.repo, "--dry-run") == 0
    lines = capsys.readouterr().out.splitlines()
    assert remote_refs(bare) == {}
    assert refs(world.repo) == before
    assert "Tag: v1" in lines
    assert f"Repository: {world.repo}" in lines
    assert "Remote: origin" in lines
    assert f"Release tip: release at {tip}" in lines
    assert "Published branch: origin release now absent" in lines
    assert f"Tag object: {tag_object}" in lines
    assert "Remote tag: origin v1 now absent" in lines
    assert (
        "push: git push --atomic --no-follow-tags origin "
        "refs/heads/release:refs/heads/release refs/tags/v1:refs/tags/v1"
    ) in lines
    assert lines[-1] == "dry run — nothing pushed"


def test_19_a_live_publish_prints_each_refs_old_and_new_value(tmp_path, monkeypatch, capsys):
    world, bare = released(tmp_path)
    tip, tag_object = rev(world.repo, "refs/heads/release"), rev(world.repo, "refs/tags/v1")
    monkeypatch.delenv("DELTA_FRAMEWORK_ROOT", raising=False)

    def never(arg):
        raise AssertionError("promote publish resolved the framework root")

    monkeypatch.setattr(release, "resolve_framework_root", never)
    assert publish_cli(world.repo, "--framework-root", str(tmp_path / "no-such-root")) == 0
    lines = capsys.readouterr().out.splitlines()
    assert remote_refs(bare) == {"refs/heads/release": tip, "refs/tags/v1": tag_object}
    assert f"refs/heads/release: (none) → {tip}" in lines
    assert f"refs/tags/v1: (none) → {tag_object}" in lines
    assert lines[-1] == "published v1 to origin"


def test_19_an_older_tag_pushed_alone_prints_the_branch_unchanged(tmp_path, capsys):
    world, bare = released(tmp_path, tags=("v1", "v2"))
    assert publish_cli(world.repo, tag="v2") == 0
    capsys.readouterr()
    tip, v1 = rev(world.repo, "refs/heads/release"), rev(world.repo, "refs/tags/v1")
    assert publish_cli(world.repo, tag="v1") == 0
    lines = capsys.readouterr().out.splitlines()
    assert f"Published branch: origin release now {tip}" in lines
    assert f"refs/heads/release: {tip} → {tip}" in lines
    assert f"refs/tags/v1: (none) → {v1}" in lines
    assert remote_refs(bare)["refs/tags/v1"] == v1


def test_19_a_second_publish_prints_already_published_and_changes_nothing(tmp_path, capsys):
    world, bare = released(tmp_path)
    assert publish_cli(world.repo) == 0
    after = remote_refs(bare)
    capsys.readouterr()
    assert publish_cli(world.repo) == 0
    lines = capsys.readouterr().out.splitlines()
    assert remote_refs(bare) == after
    assert lines[-1] == "already published: origin holds both refs; nothing pushed"
    assert not any(line.startswith("push: ") for line in lines)


def test_19_a_refusal_reaches_main_as_exit_2_and_pushes_nothing(tmp_path, capsys):
    world, bare = released(tmp_path)
    git(world.repo, "push", "-q", "origin", "refs/heads/release:refs/heads/release")
    before = remote_refs(bare)
    assert publish_cli(world.repo) == 2
    assert "changed outside promote publish" in capsys.readouterr().err
    assert remote_refs(bare) == before


def test_19_a_rejected_push_reaches_main_as_exit_2(tmp_path, capsys):
    world, bare = released(tmp_path)
    hook = bare / "hooks" / "update"
    hook.write_text('#!/bin/sh\ncase "$1" in refs/tags/*) exit 1 ;; esac\nexit 0\n')
    hook.chmod(0o755)
    assert publish_cli(world.repo) == 2
    assert "nothing published (the push is atomic)" in capsys.readouterr().err
    assert remote_refs(bare) == {}


def test_36_publish_dry_run_from_a_subdirectory_reads_the_git_top_level(tmp_path, monkeypatch, capsys):
    world, bare = released(tmp_path)
    monkeypatch.chdir(world.repo / "docs")
    assert publish_cli(None, "--dry-run") == 0
    lines = capsys.readouterr().out.splitlines()
    assert f"Repository: {world.repo.resolve()}" in lines
    assert lines[-1] == "dry run — nothing pushed"
    assert remote_refs(bare) == {}


def test_38_publish_renders_data_values_literally(tmp_path, monkeypatch, capsys):
    value = f"{STYLE}{GLOB}"
    plan = publish_record(
        repo=tmp_path, tag=f"t{value}", remote=f"o{value}", release=f"r{value}", published_branch=f"p{value}"
    )
    monkeypatch.setattr(release, "plan_publish", lambda repo, tag, remote: plan)
    monkeypatch.setattr(release, "apply_publish", lambda p: [(f"refs/x{value}", None, SHA_A)])
    assert main(["promote", "publish", "--tag", "t", "--remote", "o", "--repo", str(tmp_path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert f"Tag: t{value}" in lines
    assert f"Remote: o{value}" in lines
    assert f"Release tip: r{value} at {SHA_A}" in lines
    assert f"Published branch: o{value} p{value} now absent" in lines
    assert f"Tag object: {SHA_B}" in lines
    assert f"refs/x{value}: (none) → {SHA_A}" in lines
    assert lines[-1] == f"published t{value} to o{value}"


# --------------------------------------------------------------------------------------------
# promote framework (§4.5): properties 25 and 44 (a)
# --------------------------------------------------------------------------------------------

@pytest.fixture
def fw_wire(monkeypatch):
    """Promote's `run` replaced for every command but `git`, and `poll_container_up` answering Up."""
    return stub_wire(monkeypatch)


def framework_cli(root: Path, *extra: str) -> int:
    return main(["promote", "framework", "--build", FW_BUILD, "--framework-root", str(root), *extra])


def test_promote_framework_flags_parse():
    args = parse_arguments(
        [
            "promote", "framework", "--build", "b", "--dry-run", "-y",
            "--stop-after", "wire", "--resume-from", "carve:verify_namespace", "--framework-root", "/f",
        ]
    )
    assert (args.build, args.dry_run, args.yes) == ("b", True, True)
    assert (args.stop_after, args.resume_from, args.framework_root) == ("wire", "carve:verify_namespace", "/f")
    args = parse_arguments(["promote", "framework", "--build", "b"])
    assert (args.dry_run, args.yes, args.stop_after, args.resume_from) == (False, False, None, None)


def test_61_a_framework_plan_refusal_prints_error_and_exits_2(tmp_path, fw_wire, capsys):
    fw = make_framework(tmp_path, close=False)
    before = snapshot(fw.root)
    assert framework_cli(fw.root, "-y") == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("error: ")
    assert f"no Close-Packet: {FW_BUILD} commit" in captured.err
    assert snapshot(fw.root) == before
    assert fw_wire.calls == []


def test_promote_framework_missing_build_exits_2(tmp_path, capsys):
    assert main(["promote", "framework", "--framework-root", str(tmp_path)]) == 2
    assert "--build" in capsys.readouterr().err


def test_25_the_dry_run_prints_the_triage_and_every_step_planned_and_writes_nothing(tmp_path, fw_wire, capsys):
    fw = make_framework(tmp_path, root_extra={"modules/core/src/app/[x].py": "x = 1\n"})
    before = snapshot(fw.root)
    assert framework_cli(fw.root, "--dry-run") == 0
    lines = capsys.readouterr().out.splitlines()
    assert "  replace modules/core/src/app/engine.py" in lines
    assert "  delete  modules/core/src/app/[x].py" in lines
    assert "  delete  modules/core/src/app/root_only.py" in lines
    assert "  left untracked docs/scratch.txt" in lines
    for name in STEP_NAMES:
        assert f"PLANNED {name}" in lines
    assert lines[-1] == "dry run — nothing written"
    assert snapshot(fw.root) == before
    assert fw_wire.calls == []
    assert (fw.root / "modules/core/src/app/engine.py").read_text() == "from app.core import util\nold = 1\n"


def test_25_a_live_run_without_y_non_interactive_exits_2_and_writes_nothing(tmp_path, fw_wire, capsys):
    fw = make_framework(tmp_path)
    before = snapshot(fw.root)
    assert framework_cli(fw.root) == 2
    assert "non-interactive environment without -y" in capsys.readouterr().err
    assert snapshot(fw.root) == before
    assert fw_wire.calls == []
    assert (fw.root / "modules/core/src/app/engine.py").read_text() == "from app.core import util\nold = 1\n"


def test_framework_live_run_with_y_commits_and_advises(tmp_path, fw_wire, capsys):
    fw = make_framework(tmp_path)
    assert framework_cli(fw.root, "-y") == 0
    lines = capsys.readouterr().out.splitlines()
    assert git(fw.root, "rev-parse", "HEAD^").stdout.strip() == fw.close
    root = fw.root.resolve()
    assert lines[-2] == f"promoted {FW_BUILD} into {root} (trailer Promoted-Build: {FW_BUILD})"
    assert lines[-1] == (
        "Next: the framework's own check on the promoted tree, then "
        f"deltactl promote release --tag <tag> --repo {root}"
    )
    assert (fw.root / ".env").read_text() == ROOT_ENV


def test_framework_declined_at_the_prompt_writes_nothing(tmp_path, fw_wire, capsys, monkeypatch):
    fw = make_framework(tmp_path)
    monkeypatch.setattr(sys, "stdin", _Tty(""))
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt="": prompts.append(prompt) or "n")
    before = snapshot(fw.root)
    assert framework_cli(fw.root) == 2
    assert prompts == [f"Promote {FW_BUILD} into {fw.root.resolve()}? [y/N] "]
    assert snapshot(fw.root) == before
    assert fw_wire.calls == []


def test_framework_failure_names_the_step_to_resume_from_and_resume_commits(tmp_path, fw_wire, capsys):
    fw = make_framework(tmp_path)
    fw_wire.fail = "docker compose down"
    assert framework_cli(fw.root, "-y") == 2
    lines = capsys.readouterr().out.splitlines()
    assert any(line.startswith("promote FAILED at wire:docker_rebuild: ") for line in lines)
    assert "nothing is committed until seal:commit" in lines
    assert "fix the cause, then re-enter with --resume-from wire:docker_rebuild" in lines
    assert git(fw.root, "rev-parse", "HEAD").stdout.strip() == fw.close

    fw_wire.fail = None
    assert framework_cli(fw.root, "-y", "--resume-from", "wire:docker_rebuild") == 0
    out = capsys.readouterr().out
    assert "the plan and its refusals are not re-read" in out
    assert "Triage:" not in out
    assert git(fw.root, "rev-parse", "HEAD^").stdout.strip() == fw.close
    assert trailer(fw.root, "HEAD", "Promoted-Build") == FW_BUILD


def test_framework_stop_after_says_nothing_is_committed(tmp_path, fw_wire, capsys):
    fw = make_framework(tmp_path)
    assert framework_cli(fw.root, "-y", "--stop-after", "wire") == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-1] == "stopped after wire: nothing committed until seal:commit"
    assert git(fw.root, "rev-parse", "HEAD").stdout.strip() == fw.close


def test_44a_the_plan_confirmed_at_the_prompt_is_the_plan_that_runs(tmp_path, fw_wire, monkeypatch):
    fw = make_framework(tmp_path)
    monkeypatch.setattr(sys, "stdin", _Tty(""))

    def answer(prompt: str = "") -> str:
        write(fw.build_dir, "modules/core/src/delta/late.py", "late = 1\n")
        commit_all(fw.build_dir, "a late commit while the prompt is open")
        return "y"

    monkeypatch.setattr("builtins.input", answer)
    assert framework_cli(fw.root) == 0
    assert git(fw.root, "rev-parse", "HEAD^").stdout.strip() == fw.close
    assert (fw.build_dir / "modules/core/src/delta/late.py").is_file()
    assert not (fw.root / "modules/core/src/app/late.py").exists()
    assert "modules/core/src/app/late.py" not in git(fw.root, "ls-files").stdout.split()


# --------------------------------------------------------------------------------------------
# The command module (property 41) and the subcommand flag case (Core §4.1 case 1)
# --------------------------------------------------------------------------------------------

LEAVES = {
    "satellite": (["--build", "b"], "_cmd_promote_satellite"),
    "release": (["--tag", "v1"], "_handle_release"),
    "publish": (["--tag", "v1", "--remote", "origin"], "_handle_publish"),
    "framework": (["--build", "b"], "_handle_framework"),
}


def test_41a_register_creates_the_promote_group_with_exactly_the_four_leaves():
    parser, registry = build_parser()
    release.register(registry)
    assert registry.names() == ["promote"]
    assert registry.group("promote").names() == sorted(LEAVES)


def test_41b_register_keeps_a_promote_group_made_first_and_its_help():
    parser, registry = build_parser()
    registry.group("promote", help="the test's own help")
    release.register(registry)
    assert registry.names() == ["promote"]
    group = registry.group("promote")
    assert group.help == "the test's own help"
    assert group.names() == sorted(LEAVES)


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_41c_each_leaf_parses_framework_root_and_dispatches_to_its_own_handler(leaf):
    parser, registry = build_parser()
    release.register(registry)
    extra, handler = LEAVES[leaf]
    args = parser.parse_args(["promote", leaf, *extra, "--framework-root", "/f"])
    assert args.framework_root == "/f"
    assert args._handler is getattr(release, handler)


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_core_case_1_a_top_level_framework_root_survives_and_a_leaf_one_wins(leaf):
    extra, _ = LEAVES[leaf]
    args = parse_arguments(["--framework-root", "/top", "promote", leaf, *extra])
    assert args.framework_root == "/top"
    args = parse_arguments(["--framework-root", "/top", "promote", leaf, *extra, "--framework-root", "/leaf"])
    assert args.framework_root == "/leaf"
