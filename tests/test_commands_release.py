"""The `promote satellite`, `promote records`, `promote release`, `promote publish` and `promote
framework` commands, one test per carried case.
"""

import builtins
import io
import subprocess
import sys
from pathlib import Path

import pytest

from delta_console.cli import main, parse_arguments
from delta_console.cli import build_parser, discover_commands
from delta_console.commands import release
from tests.gitrepo import git, head, init_repo, snapshot, status
from tests.test_inplace import BUILD as FRAMEWORK_BUILD
from tests.test_inplace import LAST_WIRE, make_framework, wire
from tests.test_satellite import (
    BUILD,
    BUILD_FILES,
    MANIFEST,
    RECORD_BUILD,
    RECORD_REPO,
    RECORDS,
    RELEASE_BUILD,
    RELEASE_REPO,
    REPO_FILES,
    World,
    add_remote,
    change,
    commit,
    docs_commit,
    docs_published,
    docs_world,
    make_world,
    may_push,
    promoted,
    refs,
    release_argv,
    release_manifest,
    released_world,
    remote_refs,
    rev,
    write,
)


@pytest.fixture(autouse=True)
def _plain_wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "250")
    for name in ("FORCE_COLOR", "TTY_COMPATIBLE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _git_is_the_only_process(monkeypatch):
    """No suite, install, container or push: any process but `git`, and any push, fails at once."""
    real = subprocess.run

    def guarded(cmd, *args, **kwargs):
        if cmd[0] != "git" or "push" in cmd:
            raise AssertionError(f"a forbidden process was started: {cmd}")
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", guarded)


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def run(world: World, *argv: str, command: str = "satellite") -> int:
    return main(
        [
            "promote",
            command,
            "--build",
            world.build.name,
            "--repo",
            str(world.repo),
            "--framework-root",
            str(world.root),
            *argv,
        ]
    )


def never_asked(prompt=""):
    raise AssertionError(f"a prompt was made: {prompt}")


# --- Registration and the repository -------------------------------------------------------------


def test_register_makes_the_group_when_none_exists():
    parser, registry = build_parser()

    release.register(registry)

    args = parser.parse_args(["promote", "satellite", "--build", "b9"])
    assert (args.build, args.repo, args.dry_run, args.yes) == ("b9", None, False, False)
    assert args._handler is release.handle_promote_satellite
    args = parser.parse_args(["promote", "records", "--build", "b9", "--repo", "r", "--dry-run"])
    assert (args.repo, args.dry_run) == (Path("r"), True)
    assert args._handler is release.handle_promote_records


@pytest.mark.parametrize("command", ["satellite", "records"])
def test_both_commands_take_the_framework_root_and_require_a_build(command, capsys):
    args = parse_arguments(["promote", command, "--build", "b9", "--framework-root", "/x"])
    assert args.framework_root == "/x"

    with pytest.raises(SystemExit) as exit_info:
        parse_arguments(["promote", command])
    assert exit_info.value.code == 2


def test_the_resolver_takes_a_given_path_with_no_git_call(tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("git was called")

    monkeypatch.setattr(subprocess, "run", refuse)

    assert release._satellite_repo(tmp_path / "a" / ".." / "b") == (tmp_path / "b").resolve()


def test_the_resolver_never_falls_back_to_the_current_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))

    with pytest.raises(ValueError, match="not inside a git repository"):
        release._satellite_repo(None)


def test_directives_36_satellite_from_a_subdirectory(tmp_path, monkeypatch, capsys):
    world = make_world(tmp_path)
    monkeypatch.chdir(world.repo / "docs")
    argv = ["promote", "satellite", "--build", BUILD, "--dry-run"]

    assert main([*argv, "--framework-root", str(world.root)]) == 0

    assert f"Repository: {world.repo}" in capsys.readouterr().out.splitlines()


def test_directives_36_records_from_a_subdirectory(tmp_path, monkeypatch, capsys):
    world = make_world(
        tmp_path, repo_files={**RECORD_REPO, "docs/g.md": "g\n"}, build_files=RECORD_BUILD
    )
    monkeypatch.chdir(world.repo / "docs")
    argv = ["promote", "records", "--build", BUILD, "--dry-run"]

    assert main([*argv, "--framework-root", str(world.root)]) == 0

    assert f"Repository: {world.repo}" in capsys.readouterr().out.splitlines()


# --- The dry run ---------------------------------------------------------------------------------


def test_promotion_2_the_dry_run(tmp_path, capsys):
    world = make_world(tmp_path)
    write(world.repo, {"scripts/two words.sh": "x\n", "docs/loose.md": "y\n"})
    before = snapshot(world.repo)

    assert run(world, "--dry-run") == 0

    assert capsys.readouterr().out.splitlines() == [
        f"Build: {BUILD}",
        f"Repository: {world.repo}",
        "Branch: main",
        "Threshold: v1 (the Operator's call)",
        f"Build HEAD: {head(world.build)}",
        f"Close packet: {world.close}",
        f"plan source {world.source} (Plan-Source)",
        "Triage: 2 file(s) the carry deletes or replaces under build-owned paths",
        "replace delta_console/a.py",
        "delete  delta_console/old.py",
        "2 untracked file(s) under repository-owned paths, never staged:",
        "left untracked docs/loose.md",
        "left untracked scripts/two words.sh",
        "carry: 1 added, 1 replaced, 1 deleted, 1 unchanged",
        "Records: none",
        "dry run — nothing written",
    ]
    assert snapshot(world.repo) == before
    assert (world.repo / "delta_console/old.py").exists()


def test_promotion_49_the_threshold_line(tmp_path, capsys):
    world = make_world(tmp_path)

    assert run(world, "--dry-run") == 0

    assert "Threshold: v1 (the Operator's call)" in capsys.readouterr().out.splitlines()


def test_dry_run_with_no_plan_source_says_why(tmp_path, capsys):
    world = make_world(tmp_path, stems=())

    assert run(world, "--dry-run") == 0

    assert (
        "no Plan-Source: the build has no plan: commit; a release publishes the publish = "
        '"plan" paths as the promotion holds them'
    ) in capsys.readouterr().out.splitlines()


def test_records_80e_the_dry_run_lists_the_records(tmp_path, capsys):
    world = make_world(
        tmp_path,
        repo_files=RECORD_REPO,
        build_files={"delta_console/a.py": "A = 1\n", ".ai/RETROSPECTIVE.md": "retro\n"},
    )

    assert run(world, "--dry-run") == 0

    lines = capsys.readouterr().out.splitlines()
    assert f"Records: 1 file(s) under .ai/reports/builds/{BUILD}" in lines
    assert f"  record .ai/reports/builds/{BUILD}/RETROSPECTIVE.md" in lines


def test_literal_37_markup_and_globs_render_as_given(tmp_path, capsys):
    name = "b[abc]*[bold]x"
    threshold = "docs/[abc]*.md [bold]x[/bold]"
    triaged = ["delta_console/[abc]*.py", "delta_console/[bold]x[/bold].py"]
    manifest = MANIFEST.replace('threshold = "v1"', f'threshold = "{threshold}"\nbranch = "wip]x"')
    repo = init_repo(tmp_path / "sat[abc]*[bold]x[" / "bold]", branch="wip]x", commit=False)
    world = make_world(
        tmp_path,
        manifest=manifest,
        repo_files={path: "1\n" for path in triaged},
        build_files={triaged[0]: "2\n"},
        name=name,
        repo=repo,
    )

    assert run(world, "--dry-run") == 0

    lines = capsys.readouterr().out.splitlines()
    assert f"Build: {name}" in lines
    assert f"Repository: {repo}" in lines
    assert "[bold]x[/bold]" in str(repo)
    assert "Branch: wip]x" in lines
    assert f"Threshold: {threshold} (the Operator's call)" in lines
    assert f"replace {triaged[0]}" in lines
    assert f"delete  {triaged[1]}" in lines


# --- The live run --------------------------------------------------------------------------------


def test_promotion_9_no_terminal_without_yes(tmp_path, monkeypatch, capsys):
    world = make_world(tmp_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    monkeypatch.setattr(builtins, "input", never_asked)
    before = snapshot(world.repo)

    assert run(world) == 2

    assert capsys.readouterr().err == (
        "error: Refusing to promote in a non-interactive environment without -y/--yes\n"
    )
    assert snapshot(world.repo) == before
    assert (world.repo / "delta_console/old.py").exists()


def test_promotion_58_yes_on_a_terminal_asks_nothing(tmp_path, monkeypatch, capsys):
    world = make_world(tmp_path)
    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr(builtins, "input", never_asked)

    assert run(world, "-y") == 0

    out = capsys.readouterr().out.splitlines()
    assert f"Committed: {head(world.repo)}" in out
    assert out[-1] == (
        "Next: the satellite's own check on the promoted tree (its persona names it), then "
        f"deltactl promote release --tag <tag> --repo {world.repo}"
    )


def test_promotion_58_the_long_flag(tmp_path, monkeypatch):
    world = make_world(tmp_path)
    monkeypatch.setattr(builtins, "input", never_asked)

    assert parse_arguments(["promote", "satellite", "--build", BUILD, "--yes"]).yes is True
    assert run(world, "--yes") == 0
    assert head(world.repo) != world.close


@pytest.mark.parametrize("answer", ["y", "yes"])
def test_a_terminal_is_asked_and_may_confirm(tmp_path, monkeypatch, answer):
    world = make_world(tmp_path)
    prompts = []
    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr(builtins, "input", lambda prompt: prompts.append(prompt) or answer)

    assert run(world) == 0

    assert [p.strip() for p in prompts] == [f"Promote {BUILD} into {world.repo}? [y/N]"]
    assert head(world.repo) != world.close


@pytest.mark.parametrize("answer", ["", "n", "yess", EOFError])
def test_anything_else_aborts(tmp_path, monkeypatch, capsys, answer):
    world = make_world(tmp_path)

    def reply(prompt):
        if answer is EOFError:
            raise EOFError
        return answer

    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr(builtins, "input", reply)
    before = snapshot(world.repo)

    assert run(world) == 2

    assert capsys.readouterr().err == "error: Aborted by user\n"
    assert snapshot(world.repo) == before


class _NoConsole:
    """An import finder that refuses every `delta_console` module."""

    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] == "delta_console":
            raise ImportError(f"{name} was imported after the plan")
        return None


def test_promotion_10_no_console_module_after_the_plan(tmp_path, monkeypatch, capsys):
    world = make_world(tmp_path)
    real = release.apply_promotion
    removed = []

    def unmounted(plan):
        for name in [n for n in sys.modules if n.split(".")[0] == "delta_console"]:
            monkeypatch.delitem(sys.modules, name)
            removed.append(name)
        monkeypatch.setattr(sys, "meta_path", [_NoConsole(), *sys.meta_path])
        return real(plan)

    monkeypatch.setattr(release, "apply_promotion", unmounted)

    code = run(world, "-y")
    monkeypatch.undo()

    assert code == 0
    assert "delta_console.satellite" in removed
    assert f"Committed: {head(world.repo)}" in capsys.readouterr().out.splitlines()
    assert head(world.repo) != world.close


def test_a_refusal_is_made_before_the_prompt(tmp_path, monkeypatch, capsys):
    world = make_world(tmp_path, close=False)
    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr(builtins, "input", never_asked)

    assert run(world) == 2

    assert capsys.readouterr().err == f"error: no Close-Packet: {BUILD} commit\n"


# --- promote records -----------------------------------------------------------------------------


def record_world(tmp_path) -> World:
    return make_world(tmp_path, repo_files=RECORD_REPO, build_files=RECORD_BUILD)


def test_records_81c_the_dry_run(tmp_path, capsys):
    world = record_world(tmp_path)
    before = snapshot(world.repo)

    assert run(world, "--dry-run", command="records") == 0

    assert capsys.readouterr().out.splitlines() == [
        f"Build: {BUILD}",
        f"Repository: {world.repo}",
        "Working branch: main",
        f"Close packet: {world.close}",
        f"Records: 3 file(s) under .ai/reports/builds/{BUILD}",
        *(f"  record {path}" for path in RECORDS),
        "dry run — nothing written",
    ]
    assert snapshot(world.repo) == before
    assert not (world.repo / RECORDS[0]).exists()


def test_records_81c_a_live_run_then_a_rerun(tmp_path, monkeypatch, capsys):
    world = record_world(tmp_path)
    monkeypatch.setattr(builtins, "input", never_asked)

    assert run(world, command="records") == 0

    assert capsys.readouterr().out.splitlines()[-1] == f"Committed: {head(world.repo)}"
    assert status(world.repo) == ""
    assert git(world.repo, "rev-parse", "HEAD^").stdout.strip() == world.close

    assert run(world, command="records") == 2

    assert "nothing to add" in capsys.readouterr().err


def test_records_with_a_build_named_in_no_directory(tmp_path, capsys):
    world = make_world(tmp_path)
    argv = ["promote", "records", "--build", "nope", "--repo", str(world.repo)]

    assert main([*argv, "--framework-root", str(world.root)]) == 2

    assert capsys.readouterr().err == f"error: no build nope under {world.root}/data/\n"


def test_an_unchanged_world_is_carried_by_the_command(tmp_path):
    world = make_world(tmp_path, repo_files=REPO_FILES, build_files=BUILD_FILES)
    write(world.repo, {"docs/guide.md": "newer\n"})
    commit(world.repo, "repository work after the close packet")

    assert run(world, "-y") == 0

    assert (world.repo / "docs/guide.md").read_text() == "newer\n"


# --- promote release -----------------------------------------------------------------------------


def test_release_74_neither_tag_nor_docs(capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["promote", "release"])

    assert exit_info.value.code == 2
    error = capsys.readouterr().err
    assert "--tag" in error and "--docs" in error


def test_release_74_both_tag_and_docs(capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["promote", "release", "--tag", "v1", "--docs"])

    assert exit_info.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


def test_release_the_arguments():
    args = parse_arguments(["promote", "release", "--tag", "v1", "--framework-root", "/x"])

    assert (args.tag, args.docs, args.repo, args.commit, args.dry_run) == (
        "v1", False, None, None, False,
    )
    assert args.framework_root == "/x"
    args = parse_arguments(["promote", "release", "--docs", "--repo", "r", "--commit", "c"])
    assert (args.tag, args.docs, args.repo, args.commit) == (None, True, Path("r"), "c")


def test_release_74_the_docs_dry_run(tmp_path, capsys):
    world = docs_world(tmp_path)
    source = docs_commit(world)
    tip = rev(world.repo, "refs/heads/release")
    before = refs(world.repo)

    assert main(release_argv(world, "--docs", "--dry-run")) == 0

    assert capsys.readouterr().out.splitlines() == [
        f"Repository: {world.repo}",
        "Tag: none: a docs release",
        "Working branch: main",
        "Release branch: release",
        f"Commit: {source}",
        f"Release tip: {tip}",
        "Docs paths changed: 3",
        "  changed README.md (+1 -0)",
        "  added assets/new.svg (+1 -0)",
        "  deleted assets/old.png (binary)",
        "Held for the next release: 2",
        "  LICENSE",
        "  pkg/keep.py",
        "Claims:",
        "no references outside the published tree",
        "dry run — nothing written",
    ]
    assert refs(world.repo) == before


def test_release_74_a_live_docs_run(tmp_path, capsys):
    world = docs_world(tmp_path)
    source = change(world, {"README.md": "two\n"})

    assert main(release_argv(world, "--docs")) == 0

    lines = capsys.readouterr().out.splitlines()
    sha = rev(world.repo, "refs/heads/release")
    assert "Held for the next release: none" in lines
    assert lines[-1] == (
        f"released the docs of {source[:12]} as {sha} on release; no tag; nothing pushed"
    )


def test_release_a_refusal_is_an_error_line(tmp_path, capsys):
    world = docs_world(tmp_path, released=False)

    assert main(release_argv(world, "--docs")) == 2

    assert capsys.readouterr().err.startswith("error: ")


def test_directives_36_release_from_a_subdirectory(tmp_path, monkeypatch, capsys):
    world, _ = promoted(tmp_path)
    monkeypatch.chdir(world.repo / "docs")

    assert main(["promote", "release", "--tag", "v1", "--dry-run"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert f"Repository: {world.repo}" in lines
    assert "dry run — nothing written" in lines


def test_literal_38_release_values_render_as_given(tmp_path, capsys):
    build = "docs/[abc]*.md [bold]x[/bold]"
    tag, branch, shipped = "v1]x", "wip]x", "ship]x"
    repo = init_repo(tmp_path / "sat[abc]*[bold]x[" / "bold]", branch=branch, commit=False)
    world = make_world(
        tmp_path,
        manifest=release_manifest(table=f'branch = "{branch}"\nrelease = "{shipped}"\n'),
        repo_files=RELEASE_REPO,
        build_files=RELEASE_BUILD,
        repo=repo,
    )
    world.promote()
    named = change(world, {"README.md": "`docs/x.md`\n"}, f"carry\n\nPromoted-Build: {build}")

    assert main(release_argv(world, "--tag", tag)) == 0

    lines = capsys.readouterr().out.splitlines()
    sha = rev(world.repo, f"refs/heads/{shipped}")
    for line in (
        f"Repository: {repo}",
        f"Tag: {tag}",
        f"Working branch: {branch}",
        f"Release branch: {shipped}",
        f"Commit: {named}",
        f"Promotion commit: {named} (build {build})",
        f"released {tag} as {sha} on {shipped}; nothing pushed",
    ):
        assert line in lines


# --- promote publish -----------------------------------------------------------------------------


def publish_argv(world: World, *argv: str) -> list[str]:
    return ["promote", "publish", "--repo", str(world.repo), "--remote", "origin", *argv]


def test_publish_the_arguments():
    args = parse_arguments(["promote", "publish", "--remote", "o", "--framework-root", "/x"])

    assert (args.tag, args.remote, args.repo, args.dry_run) == (None, "o", None, False)
    assert args.framework_root == "/x"
    args = parse_arguments(
        ["promote", "publish", "--remote", "o", "--tag", "v1", "--repo", "r", "--dry-run"]
    )
    assert (args.tag, args.repo, args.dry_run) == ("v1", "r", True)


def test_publish_a_remote_is_required(capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["promote", "publish", "--tag", "v1"])

    assert exit_info.value.code == 2
    assert "--remote" in capsys.readouterr().err


def test_publish_the_tagged_dry_run(tmp_path, capsys):
    world, bare = released_world(tmp_path)
    tip = rev(world.repo, "refs/heads/release")

    assert main(publish_argv(world, "--tag", "v1", "--dry-run")) == 0

    assert capsys.readouterr().out.splitlines() == [
        f"Repository: {world.repo}",
        f"Remote: origin ({bare})",
        "Tag: v1",
        f"Release tip: {tip}",
        "Remote branch release: now absent",
        f"Tag object: {rev(world.repo, 'refs/tags/v1')}",
        "Remote tag: absent",
        "push: git push --atomic --no-follow-tags origin "
        "refs/heads/release:refs/heads/release refs/tags/v1:refs/tags/v1",
        "dry run — nothing pushed",
    ]
    assert remote_refs(bare) == {}


def test_publish_a_tagged_live_run_then_a_rerun(tmp_path, capsys, may_push):
    world, bare = released_world(tmp_path)
    tip = rev(world.repo, "refs/heads/release")
    tag_object = rev(world.repo, "refs/tags/v1")

    assert main(publish_argv(world, "--tag", "v1")) == 0

    assert capsys.readouterr().out.splitlines()[-3:] == [
        f"refs/heads/release: (none) → {tip}",
        f"refs/tags/v1: (none) → {tag_object}",
        "published v1 to origin",
    ]
    assert remote_refs(bare) == {"refs/heads/release": tip, "refs/tags/v1": tag_object}

    assert main(publish_argv(world, "--tag", "v1")) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[-1] == "already published: origin holds both refs; nothing pushed"
    assert not [line for line in lines if line.startswith("push:")]


def test_publish_75e_the_branch_alone_dry_run(tmp_path, capsys):
    world, bare, first, docs = docs_published(tmp_path)
    before = remote_refs(bare)

    assert main(publish_argv(world, "--dry-run")) == 0

    assert capsys.readouterr().out.splitlines() == [
        f"Repository: {world.repo}",
        f"Remote: origin ({bare})",
        "Tag: none: the release branch alone",
        f"Release tip: {docs}",
        f"Remote branch release: now {first}",
        "push: git push --atomic --no-follow-tags origin refs/heads/release:refs/heads/release",
        "dry run — nothing pushed",
    ]
    assert remote_refs(bare) == before


def test_publish_75e_the_branch_alone_live_run_then_a_rerun(tmp_path, capsys, may_push):
    world, _, first, docs = docs_published(tmp_path)

    assert main(publish_argv(world)) == 0

    assert capsys.readouterr().out.splitlines()[-2:] == [
        f"refs/heads/release: {first} → {docs}",
        "published release to origin; no tag",
    ]

    assert main(publish_argv(world)) == 0

    assert capsys.readouterr().out.splitlines()[-1] == (
        "already published: origin holds the release branch; nothing pushed"
    )


def test_publish_82b_the_dry_run_names_the_release_remote(tmp_path, capsys):
    manifest = release_manifest(table='release_remote = "public"\n')
    world, _ = released_world(tmp_path, manifest=manifest)
    public = add_remote(world, tmp_path, "public")
    argv = ["promote", "publish", "--repo", str(world.repo), "--tag", "v1", "--dry-run"]

    assert main([*argv, "--remote", "public"]) == 0

    assert f"Remote: public ({public})" in capsys.readouterr().out.splitlines()


def test_publish_a_refusal_is_an_error_line(tmp_path, capsys):
    world, _ = released_world(tmp_path)

    assert main(publish_argv(world, "--tag", "v9")) == 2

    assert capsys.readouterr().err == f"error: {world.repo} has no tag v9\n"


def test_publish_values_render_as_given(tmp_path, capsys):
    world, _ = released_world(tmp_path / "s[bold]x")

    assert main(publish_argv(world, "--tag", "v1", "--dry-run")) == 0

    lines = capsys.readouterr().out.splitlines()
    assert "[bold]x" in str(world.repo)
    assert f"Repository: {world.repo}" in lines
    assert f"Remote: origin ({tmp_path / 's[bold]x' / 'origin.git'})" in lines


def test_directives_36_publish_from_a_subdirectory(tmp_path, monkeypatch, capsys):
    world, _ = released_world(tmp_path)
    monkeypatch.chdir(world.repo / "docs")

    assert main(["promote", "publish", "--tag", "v1", "--remote", "origin", "--dry-run"]) == 0

    assert f"Repository: {world.repo}" in capsys.readouterr().out.splitlines()


# --- promote framework ---------------------------------------------------------------------------


def framework_argv(world, *argv: str) -> list[str]:
    root = ["--framework-root", str(world.root)]
    return ["promote", "framework", "--build", FRAMEWORK_BUILD, *root, *argv]


NON_INTERACTIVE = "error: Refusing to promote in a non-interactive environment without -y\n"
LEAVES = {
    "satellite": (["--build", "b9"], release.handle_promote_satellite),
    "records": (["--build", "b9"], release.handle_promote_records),
    "release": (["--tag", "v1"], release.handle_release),
    "publish": (["--remote", "o"], release._handle_publish),
    "framework": (["--build", "b9"], release.handle_promote_framework),
}


def test_framework_the_arguments():
    args = parse_arguments(["promote", "framework", "--build", "b9"])
    assert (args.dry_run, args.yes, args.stop_after, args.resume_from) == (False, False, None, None)
    window = ["--stop-after", "wire", "--resume-from", "carve", "--dry-run", "--yes"]
    args = parse_arguments(["promote", "framework", "--build", "b9", *window])
    assert (args.dry_run, args.yes, args.stop_after, args.resume_from) == (
        True, True, "wire", "carve",
    )

    with pytest.raises(SystemExit) as exit_info:
        parse_arguments(["promote", "framework"])
    assert exit_info.value.code == 2


def test_module_41a_register_creates_the_group_and_five_leaves():
    _, registry = build_parser()

    release.register(registry)

    assert registry.names() == ["promote"]
    assert registry.group("promote").names() == sorted(LEAVES)


def test_module_41b_an_existing_group_keeps_its_help():
    parser, registry = build_parser()
    registry.group("promote", help="the test's own help")

    release.register(registry)

    assert registry.group("promote").names() == sorted(LEAVES)
    assert registry.group("promote").help == "the test's own help"
    assert "the test's own help" in parser.format_help()


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_module_41c_each_leaf_takes_the_root_and_has_its_handler(leaf):
    parser, registry = build_parser()
    release.register(registry)
    required, handler = LEAVES[leaf]

    args = parser.parse_args(["promote", leaf, *required, "--framework-root", "/x"])

    assert args.framework_root == "/x"
    assert args._handler is handler


def test_module_41d_every_promote_leaf():
    _, registry = build_parser()

    discover_commands(registry)

    assert registry.group("promote").names() == [
        "assets", "build", "check", "framework", "gaps", "publish", "records", "refs",
        "release", "satellite", "tests",
    ]


def test_module_83_the_groups_help(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "300")

    with pytest.raises(SystemExit) as exit_info:
        main(["promote", "--help"])

    assert exit_info.value.code == 0
    out = capsys.readouterr().out
    assert (
        "promote a closed framework build in place into the framework root and commit it once"
    ) in out
    assert "factory" not in out


@pytest.mark.parametrize("leaf", sorted(LEAVES))
def test_core_flag_1_the_framework_root_on_each_leaf(leaf):
    argv = ["promote", leaf, *LEAVES[leaf][0]]
    top = ["--framework-root", "/top"]

    assert parse_arguments([*top, *argv]).framework_root == "/top"
    assert parse_arguments([*top, *argv, "--framework-root", "/leaf"]).framework_root == "/leaf"
    assert parse_arguments(argv).framework_root is None


def test_framework_25_the_dry_run(tmp_path, wire, capsys):
    world = make_framework(tmp_path)
    before = (head(world.root), snapshot(world.root))

    assert main(framework_argv(world, "--dry-run")) == 0

    lines = capsys.readouterr().out.splitlines()
    for line in (
        f"Build: {FRAMEWORK_BUILD}",
        f"Repository: {world.root}",
        "Branch: main",
        "Threshold: v1 (the Operator's call)",
        f"Build HEAD: {head(world.build)}",
        f"Close packet: {world.close}",
        f"plan source {world.source} (Plan-Source)",
        "replace pyproject.toml",
        "delete  modules/core/src/app/core/old.py",
        "carry: 1 added, 3 replaced, 1 deleted, 4 unchanged",
        "PLANNED carve:write",
        "PLANNED seal:commit",
    ):
        assert line in lines
    assert len([line for line in lines if line.startswith("PLANNED ")]) == 9
    assert lines[-1] == "dry run — nothing written"
    assert (head(world.root), snapshot(world.root)) == before
    assert (world.root / "modules/core/src/app/core/old.py").exists()
    assert wire.calls == []


def test_framework_25_the_dry_run_with_no_plan_source(tmp_path, wire, capsys):
    world = make_framework(tmp_path)
    commit(world.build, "plan: Beta")

    assert main(framework_argv(world, "--dry-run")) == 0

    assert (
        "no Plan-Source: Beta records no Source-Commit; a release publishes the publish = "
        '"plan" paths as the promotion holds them'
    ) in capsys.readouterr().out.splitlines()


def test_framework_25_no_terminal_without_yes(tmp_path, wire, monkeypatch, capsys):
    world = make_framework(tmp_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    monkeypatch.setattr(builtins, "input", never_asked)
    before = (head(world.root), snapshot(world.root))

    assert main(framework_argv(world)) == 2

    assert capsys.readouterr().err == NON_INTERACTIVE
    assert (head(world.root), snapshot(world.root)) == before
    assert (world.root / "modules/core/src/app/core/old.py").exists()
    assert wire.calls == []


def test_framework_25_a_resumed_run_still_asks(tmp_path, wire, monkeypatch, capsys):
    world = make_framework(tmp_path)
    assert main(framework_argv(world, "-y", "--stop-after", LAST_WIRE)) == 0
    assert head(world.root) == world.close
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    monkeypatch.setattr(builtins, "input", never_asked)

    assert main(framework_argv(world, "--resume-from", "seal:commit")) == 2

    assert capsys.readouterr().err == NON_INTERACTIVE
    assert head(world.root) == world.close


def test_framework_25_yes_on_a_terminal_asks_nothing(tmp_path, wire, monkeypatch, capsys):
    world = make_framework(tmp_path)
    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr(builtins, "input", never_asked)

    assert main(framework_argv(world, "-y")) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[-2:] == [
        f"promoted {FRAMEWORK_BUILD} into {world.root} (trailer Promoted-Build: "
        f"{FRAMEWORK_BUILD})",
        "Next: the framework's own check on the promoted tree, then deltactl promote release "
        f"--tag <tag> --repo {world.root}",
    ]
    assert [line for line in lines if line.startswith("PASS seal:commit")]
    assert head(world.root) != world.close


@pytest.mark.parametrize("answer", ["y", "Y"])
def test_framework_a_terminal_may_confirm(tmp_path, wire, monkeypatch, answer):
    world = make_framework(tmp_path)
    prompts = []
    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr(builtins, "input", lambda prompt: prompts.append(prompt) or answer)

    assert main(framework_argv(world)) == 0

    assert [p.strip() for p in prompts] == [
        f"Promote {FRAMEWORK_BUILD} into {world.root}? [y/N]"
    ]
    assert head(world.root) != world.close


@pytest.mark.parametrize("answer", ["", "n", "yes", EOFError])
def test_framework_anything_else_aborts(tmp_path, wire, monkeypatch, capsys, answer):
    world = make_framework(tmp_path)

    def reply(prompt):
        if answer is EOFError:
            raise EOFError
        return answer

    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr(builtins, "input", reply)
    before = (head(world.root), snapshot(world.root))

    assert main(framework_argv(world)) == 2

    assert capsys.readouterr().err == "error: Aborted by user\n"
    assert (head(world.root), snapshot(world.root)) == before
    assert wire.calls == []


def test_framework_a_failed_step_and_its_resume(tmp_path, wire, capsys):
    world = make_framework(tmp_path)
    wire.fail = "compose up"

    assert main(framework_argv(world, "-y")) == 2

    out = capsys.readouterr().out
    assert "FAIL wire:docker_rebuild" in out
    assert "promote FAILED" in out
    assert "nothing is committed until seal:commit" in out
    assert "--resume-from wire:docker_rebuild" in out
    assert head(world.root) == world.close

    wire.fail = None
    assert main(framework_argv(world, "-y", "--resume-from", "wire:docker_rebuild")) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == (
        "resuming from wire:docker_rebuild: the plan and the refusals are not read again"
    )
    assert git(world.root, "rev-parse", "HEAD^").stdout.strip() == world.close


def test_framework_a_stop_before_the_seal_claims_no_promotion(tmp_path, wire, capsys):
    world = make_framework(tmp_path)

    assert main(framework_argv(world, "-y", "--stop-after", "carve")) == 0

    out = capsys.readouterr().out
    assert "stopped after carve: nothing committed yet" in out
    assert "Promoted-Build" not in out
    assert head(world.root) == world.close
    assert wire.calls == []


def test_framework_an_unknown_selector_is_an_error(tmp_path, wire, capsys):
    world = make_framework(tmp_path)

    assert main(framework_argv(world, "-y", "--resume-from", "nope")) == 2

    assert capsys.readouterr().err.startswith("error: unknown step selector 'nope'")
    assert head(world.root) == world.close
