"""`promote satellite` and `promote records`: the registration, the handlers and their output.

Real git repositories under `tmp_path`; nothing pushes and no suite, install or container runs.
"""

import importlib.abc
import shutil
import sys

import pytest

import delta_console.satellite as satellite
from delta_console.cli import build_parser, main, parse_arguments
from delta_console.commands import release
from tests.gitrepo import git, head, snapshot, status
from tests.test_inplace import CORE, fw_world, wire  # noqa: F401 - `wire` is autouse here too
from tests.test_satellite import (
    MINI_BUILD,
    MINI_REPO,
    RECORD_DIR,
    argv,
    make_world,
    record_world,
)


def run(w, capsys, *extra, command="satellite"):
    code = main(argv(w, *extra, command=command))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# ---- registration -------------------------------------------------------------------------------


def test_register_makes_the_promote_group_itself_and_adds_both_commands():
    parser, registry = build_parser()
    release.register(registry)
    group = registry.group("promote")
    assert {"records", "satellite"} <= set(group.names())
    assert group.help is None


def test_register_joins_a_group_made_first_by_another_module():
    parser, registry = build_parser()
    first = registry.group("promote", help="first")
    first.command("other", help="x", handler=lambda a: 0)
    release.register(registry)
    assert {"other", "records", "satellite"} <= set(registry.group("promote").names())


def test_the_discovered_parser_takes_the_satellite_and_records_flags():
    base = ["--framework-root", "/x", "promote"]
    args = parse_arguments([*base, "satellite", "--build", "b", "--repo", "/r", "--dry-run", "-y"])
    assert (args.build, str(args.repo), args.dry_run, args.yes) == ("b", "/r", True, True)
    assert args._handler is release._cmd_promote_satellite
    args = parse_arguments([*base, "records", "--build", "b"])
    assert (args.repo, args.dry_run) == (None, False)
    assert args._handler is release._cmd_promote_records
    with pytest.raises(SystemExit):
        parse_arguments([*base, "records", "--build", "b", "-y"])
    with pytest.raises(SystemExit):
        parse_arguments([*base, "satellite"])


def test_the_leaf_takes_a_framework_root_of_its_own():
    args = parse_arguments(["promote", "satellite", "--build", "b", "--framework-root", "/leaf-root"])
    assert args.framework_root == "/leaf-root"


# ---- the repository resolver --------------------------------------------------------------------


def test_the_resolver_resolves_a_given_repo(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    assert release._satellite_repo(tmp_path / "link") == (tmp_path / "real").resolve()


def test_the_resolver_reads_the_git_top_level_never_the_current_directory(tmp_path, monkeypatch):
    w = make_world(tmp_path)
    (w.repo / "docs/deep").mkdir(parents=True)
    monkeypatch.chdir(w.repo / "docs/deep")
    assert release._satellite_repo(None) == w.repo


def test_the_resolver_outside_a_repository_is_a_value_error(tmp_path, monkeypatch):
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.chdir(plain)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    with pytest.raises(ValueError, match="not inside a git repository"):
        release._satellite_repo(None)


# ---- promote satellite --------------------------------------------------------------------------


def test_the_dry_run_prints_the_whole_plan_and_returns_zero(tmp_path, capsys):
    w = make_world(tmp_path)
    before = (head(w.repo), status(w.repo), snapshot(w.repo))
    code, out, err = run(w, capsys, "--dry-run")
    lines = out.splitlines()
    assert code == 0 and err == ""
    assert lines[:4] == [
        "Build: b1",
        f"Repository: {w.repo}",
        "Working branch: main",
        "Threshold: v1 (the Operator's call)",
    ]
    assert f"Build HEAD: {w.build_head}" in lines
    assert f"Close packet: {w.close}" in lines
    assert "Triage: 2 file(s) the carry deletes or replaces under build-owned paths" in lines
    assert lines.index("replace delta_console/changed.py") < lines.index("delete  delta_console/old.py")
    assert "carry: 1 added, 1 replaced, 1 deleted, 1 unchanged" in lines
    assert "Records: 2 file(s) under .ai/reports/builds/b1" in lines
    assert "  record .ai/reports/builds/b1/MILESTONE_1.md" in lines
    assert "  record .ai/reports/builds/b1/RETROSPECTIVE.md" in lines
    assert lines[-1] == "dry run — nothing written"
    assert (head(w.repo), status(w.repo), snapshot(w.repo)) == before


def test_the_triage_lines_come_sorted_by_path(tmp_path, capsys):
    w = make_world(
        tmp_path,
        repo_files={**MINI_REPO, "pkg/a": "1", "pkg/b": "1", "pkg/k": "1", "pkg/m": "1"},
        build_files={**MINI_BUILD, "pkg/a": "2", "pkg/m": "2"},
    )
    code, out, _ = run(w, capsys, "--dry-run")
    lines = out.splitlines()
    start = lines.index("Triage: 4 file(s) the carry deletes or replaces under build-owned paths") + 1
    assert lines[start : start + 4] == ["replace pkg/a", "delete  pkg/b", "delete  pkg/k", "replace pkg/m"]


def test_a_refusal_in_the_dry_run_exits_two_with_an_error_line(tmp_path, capsys):
    w = make_world(tmp_path, close=False)
    code, out, err = run(w, capsys, "--dry-run")
    assert code == 2 and out == ""
    assert "error: " in err and "no Close-Packet: b1 commit" in err


def test_a_live_run_without_yes_in_a_non_interactive_environment_exits_two_and_writes_nothing(tmp_path, capsys):
    w = make_world(tmp_path)
    before = (head(w.repo), status(w.repo), snapshot(w.repo))
    code, out, err = run(w, capsys)
    assert code == 2
    assert "Refusing to promote in a non-interactive environment without -y/--yes" in err
    assert (head(w.repo), status(w.repo), snapshot(w.repo)) == before


@pytest.mark.parametrize("flag", ["-y", "--yes"])
def test_a_live_run_with_yes_promotes_and_prints_the_sha_then_the_next_step(tmp_path, capsys, flag):
    w = make_world(tmp_path)
    code, out, err = run(w, capsys, flag)
    assert code == 0 and err == ""
    lines = out.splitlines()
    assert lines[-2] == head(w.repo)
    assert lines[-1] == (
        "Next: the satellite's own check on the promoted tree (its persona names it), then "
        f"deltactl promote release --tag <tag> --repo {w.repo}"
    )
    assert git(w.repo, "log", "-1", "--format=%(trailers:key=Promoted-Build,valueonly)").stdout.strip() == "b1"
    assert status(w.repo) == ""


def test_an_interactive_run_asks_and_a_yes_promotes(tmp_path, capsys, monkeypatch):
    w = make_world(tmp_path)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    asked = []
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or "y")
    code, out, _ = run(w, capsys)
    assert code == 0
    assert asked == [f"Promote b1 into {w.repo}? [y/N] "]
    assert git(w.repo, "log", "-1", "--format=%s").stdout.strip() == "promote: b1's build-owned paths"


def test_an_interactive_run_that_declines_aborts_and_writes_nothing(tmp_path, capsys, monkeypatch):
    w = make_world(tmp_path)
    before = (head(w.repo), status(w.repo), snapshot(w.repo))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    code, out, err = run(w, capsys)
    assert code == 2 and "Aborted by user" in err
    assert (head(w.repo), status(w.repo), snapshot(w.repo)) == before


def test_a_dry_run_never_prompts_or_needs_yes(tmp_path, capsys, monkeypatch):
    w = make_world(tmp_path)
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("a dry run asked"))
    assert run(w, capsys, "--dry-run")[0] == 0


def test_the_command_exits_zero_and_commits_with_no_console_module_importable_from_apply_on(
    tmp_path, capsys, monkeypatch
):
    w = make_world(tmp_path)
    real = satellite.apply_promotion
    saved = {}

    class Refuse(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path=None, target=None):
            if name == "delta_console" or name.startswith("delta_console."):
                raise ImportError(f"{name} imported after apply_promotion began")
            return None

    finder = Refuse()

    def guarded(plan):
        shutil.rmtree(plan.build_dir)
        for name in [k for k in sys.modules if k == "delta_console" or k.startswith("delta_console.")]:
            saved[name] = sys.modules.pop(name)
        sys.meta_path.insert(0, finder)
        return real(plan)

    monkeypatch.setattr(satellite, "apply_promotion", guarded)
    try:
        code = main(argv(w, "-y"))
    finally:
        if finder in sys.meta_path:
            sys.meta_path.remove(finder)
        sys.modules.update(saved)
    out = capsys.readouterr().out
    assert code == 0
    assert saved, "the guard ran"
    assert out.splitlines()[-2] == head(w.repo)
    assert git(w.repo, "log", "-1", "--format=%(trailers:key=Promoted-Build,valueonly)").stdout.strip() == "b1"


def test_the_untracked_block_lists_each_file_and_the_dry_run_leaves_them(tmp_path, capsys):
    w = make_world(tmp_path)
    (w.repo / "docs").mkdir()
    (w.repo / "docs/with space.md").write_text("x")
    code, out, _ = run(w, capsys, "--dry-run")
    assert "1 untracked file(s) under repository-owned paths, never staged:" in out.splitlines()
    assert "left untracked docs/with space.md" in out.splitlines()


def test_no_untracked_block_when_nothing_is_untracked(tmp_path, capsys):
    w = make_world(tmp_path)
    lines = run(w, capsys, "--dry-run")[1].splitlines()
    assert not [line for line in lines if line.startswith("left untracked")]
    assert not [line for line in lines if "file(s) under repository-owned paths" in line]


def test_a_missing_build_is_exit_two(tmp_path, capsys):
    w = make_world(tmp_path)
    w.build = "ghost"
    code, out, err = run(w, capsys, "--dry-run")
    assert code == 2 and f"no build ghost under {w.root}/data/" in err


# ---- promote records ----------------------------------------------------------------------------


def test_81a_the_records_commit_alone_on_the_tip_and_another_staged_file_stays_staged(tmp_path, capsys):
    w = record_world(tmp_path)
    (w.repo / "docs").mkdir()
    (w.repo / "docs/staged.md").write_text("staged\n")
    git(w.repo, "add", "docs/staged.md")
    code, out, err = run(w, capsys, command="records")
    assert code == 0, err
    sha = head(w.repo)
    assert out.splitlines()[-1] == f"Committed: {sha}"
    assert git(w.repo, "log", "-1", "--format=%s").stdout.strip() == "Add the milestones and retrospective of b1"
    assert git(w.repo, "rev-parse", "HEAD^").stdout.strip() == w.close
    assert git(w.repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").stdout.split() == [
        f"{RECORD_DIR}/MILESTONE_1.md",
        f"{RECORD_DIR}/MILESTONE_PLAN_Alpha.md",
        f"{RECORD_DIR}/RETROSPECTIVE.md",
    ]
    assert git(w.repo, "diff", "--cached", "--name-only").stdout.split() == ["docs/staged.md"]


def test_81b_a_rerun_is_refused_naming_nothing_to_add(tmp_path, capsys):
    w = record_world(tmp_path)
    assert run(w, capsys, command="records")[0] == 0
    code, out, err = run(w, capsys, command="records")
    assert code == 2 and "nothing to add" in err
    assert f"already holds the records of b1 under {RECORD_DIR}" in err


def test_81b_a_build_with_no_close_packet_is_refused(tmp_path, capsys):
    w = record_world(tmp_path, close=False)
    code, out, err = run(w, capsys, command="records")
    assert code == 2 and "no Close-Packet: b1 commit" in err


def test_81b_another_branch_is_refused(tmp_path, capsys):
    w = record_world(tmp_path)
    git(w.repo, "checkout", "-b", "feature")
    before = head(w.repo)
    code, out, err = run(w, capsys, command="records")
    assert code == 2 and "is on feature, not its working branch main" in err
    assert head(w.repo) == before


def test_81_a_build_with_no_records_is_nothing_to_add(tmp_path, capsys):
    w = make_world(tmp_path, repo_files=MINI_REPO, build_files=MINI_BUILD)
    code, out, err = run(w, capsys, command="records")
    assert code == 2 and "nothing to add: b1 has no committed milestones or retrospective" in err


def test_81c_the_dry_run_prints_the_build_the_close_packet_and_the_records_and_changes_nothing(tmp_path, capsys):
    w = record_world(tmp_path)
    before = (head(w.repo), status(w.repo), snapshot(w.repo))
    code, out, _ = run(w, capsys, "--dry-run", command="records")
    lines = out.splitlines()
    assert code == 0
    assert lines[:4] == ["Build: b1", f"Repository: {w.repo}", "Working branch: main", f"Close packet: {w.close}"]
    assert f"Records: 3 file(s) under {RECORD_DIR}" in lines
    assert f"  record {RECORD_DIR}/RETROSPECTIVE.md" in lines
    assert lines[-1] == "dry run — nothing written"
    assert (head(w.repo), status(w.repo), snapshot(w.repo)) == before


def test_81c_a_live_run_ends_committed_head_and_a_rerun_exits_two(tmp_path, capsys):
    w = record_world(tmp_path)
    code, out, _ = run(w, capsys, command="records")
    assert code == 0 and out.splitlines()[-1] == f"Committed: {head(w.repo)}"
    assert run(w, capsys, command="records")[0] == 2


def test_80e_the_dry_run_of_promote_satellite_prints_one_record(tmp_path, capsys):
    w = make_world(
        tmp_path, repo_files=MINI_REPO, build_files={**MINI_BUILD, ".ai/RETROSPECTIVE.md": "retro\n"}
    )
    code, out, _ = run(w, capsys, "--dry-run")
    lines = out.splitlines()
    assert code == 0
    assert f"Records: 1 file(s) under {RECORD_DIR}" in lines
    assert f"  record {RECORD_DIR}/RETROSPECTIVE.md" in lines


def test_records_renders_a_name_with_markup_literally(tmp_path, capsys):
    w = make_world(
        tmp_path, build="b[bold]x", repo_files=MINI_REPO, build_files={**MINI_BUILD, ".ai/RETROSPECTIVE.md": "r\n"}
    )
    code, out, _ = run(w, capsys, "--dry-run", command="records")
    assert code == 0
    assert "Build: b[bold]x" in out.splitlines()
    assert "  record .ai/reports/builds/b[bold]x/RETROSPECTIVE.md" in out.splitlines()


def test_records_commit_is_unaffected_by_a_dirty_tracked_file_elsewhere(tmp_path, capsys):
    w = record_world(tmp_path)
    (w.repo / "README.md").write_text("edited\n")
    code, out, err = run(w, capsys, command="records")
    assert code == 0, err
    assert git(w.repo, "status", "--porcelain").stdout == " M README.md\n"


# ======================================================================================================
# M17: promote release
# ======================================================================================================

from tests.test_satellite import (  # noqa: E402
    DOCS_MANIFEST,
    DOCS_REPO,
    REL_MANIFEST,
    REL_REPO,
    commit_files,
    docs_world,
    push_and_forget,
    refs,
    rel_world,
    release_it,
    tags,
)


def release_run(w, capsys, *extra):
    code = main(["promote", "release", "--repo", str(w.repo), *extra])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_the_release_leaf_is_registered_with_its_flags():
    args = parse_arguments(["promote", "release", "--tag", "v1", "--repo", "/r", "--commit", "abc", "--dry-run"])
    assert (args.tag, str(args.repo), args.commit, args.dry_run, args.docs) == ("v1", "/r", "abc", True, False)
    assert args._handler is release._cmd_promote_release
    args = parse_arguments(["promote", "release", "--docs"])
    assert (args.tag, args.docs, args.repo, args.commit, args.dry_run) == (None, True, None, None, False)
    args = parse_arguments(["promote", "release", "--tag", "v1", "--framework-root", "/leaf-root"])
    assert args.framework_root == "/leaf-root"


def test_74_neither_tag_nor_docs_exits_2_naming_both(capsys):
    with pytest.raises(SystemExit) as caught:
        main(["promote", "release"])
    assert caught.value.code == 2
    err = capsys.readouterr().err
    assert "--tag" in err and "--docs" in err


def test_74_both_tag_and_docs_exit_2(capsys):
    with pytest.raises(SystemExit) as caught:
        main(["promote", "release", "--tag", "v1", "--docs"])
    assert caught.value.code == 2


def test_74_the_docs_dry_run_prints_the_plan_and_writes_nothing(tmp_path, capsys):
    w = docs_world(tmp_path)
    before = (refs(w), head(w.repo), status(w.repo))
    code, out, err = release_run(w, capsys, "--docs", "--dry-run")
    lines = out.splitlines()
    assert code == 0 and err == ""
    assert "Tag: none: a docs release" in lines
    assert f"Commit: {w.c}" in lines and f"Release tip: {w.v1}" in lines
    assert "Docs paths changed: 3" in lines
    at = lines.index("Docs paths changed: 3")
    assert lines[at + 1 : at + 4] == [
        "  changed README.md (+1 -0)",
        "  added assets/new.svg (+1 -0)",
        "  deleted assets/old.png (binary)",
    ]
    held = lines.index("Held for the next release: 2")
    assert lines[held + 1 : held + 3] == ["  LICENSE", "  pkg/keep.py"]
    assert "no references outside the published tree" in lines
    assert lines[-1] == "dry run — nothing written"
    assert (refs(w), head(w.repo), status(w.repo)) == before


def test_74_a_live_docs_run_ends_with_the_released_line(tmp_path, capsys):
    w = docs_world(tmp_path)
    code, out, _ = release_run(w, capsys, "--docs")
    sha = git(w.repo, "rev-parse", "release").stdout.strip()
    assert code == 0
    assert out.splitlines()[-1] == f"released the docs of {w.c[:12]} as {sha} on release; no tag; nothing pushed"
    assert tags(w) == ["v1"]


def test_74_a_docs_run_with_nothing_held_says_none(tmp_path, capsys):
    w = docs_world(tmp_path, change=False)
    commit_files(w.repo, {"README.md": "readme\nmore\n"})
    code, out, _ = release_run(w, capsys, "--docs", "--dry-run")
    lines = out.splitlines()
    assert code == 0
    assert lines[lines.index("Held for the next release: 0") + 1] == "  none"


def test_the_tagged_dry_run_prints_the_plan_the_claims_and_writes_nothing(tmp_path, capsys):
    w = rel_world(tmp_path, repo_files={**REL_REPO, "README.md": "`docs/x.md`\n"})
    before = (refs(w), head(w.repo), status(w.repo))
    code, out, err = release_run(w, capsys, "--tag", "v1", "--dry-run")
    lines = out.splitlines()
    assert code == 0 and err == ""
    assert "Tag: v1" in lines and f"Commit: {w.p}" in lines and f"Promotion: {w.p} (b1)" in lines
    assert "Published: 5 path(s)" in lines
    assert "Release tip: none: the first release" in lines
    assert lines[lines.index("Claims:") + 1 :] == [
        "README.md:1: docs/x.md (unpublished path)",
        "1 reference(s) outside the published tree",
        "dry run — nothing written",
    ]
    assert (refs(w), head(w.repo), status(w.repo)) == before and tags(w) == []


def test_a_live_run_prints_its_claims_before_released_and_makes_the_release(tmp_path, capsys):
    w = rel_world(tmp_path)
    code, out, _ = release_run(w, capsys, "--tag", "v1")
    lines = out.splitlines()
    sha = git(w.repo, "rev-parse", "release").stdout.strip()
    assert code == 0
    assert lines.index("no references outside the published tree") < len(lines) - 1
    assert lines[-1] == f"released v1 as {sha} on release; nothing pushed"
    assert tags(w) == ["v1"]


def test_16b_a_release_runs_with_no_framework_root_set(tmp_path, capsys, monkeypatch):
    w = rel_world(tmp_path)
    monkeypatch.delenv("DELTA_FRAMEWORK_ROOT", raising=False)
    code, _, err = release_run(w, capsys, "--tag", "v1")
    assert code == 0 and err == ""


def test_the_commit_flag_picks_the_commit_and_no_flag_means_the_working_branch_tip(tmp_path, capsys):
    w = rel_world(tmp_path)
    c = commit_files(w.repo, {"LICENSE": "mit v2\n"})
    code, out, _ = release_run(w, capsys, "--tag", "v1", "--dry-run")
    assert f"Commit: {c}" in out.splitlines()
    code, out, _ = release_run(w, capsys, "--tag", "v1", "--dry-run", "--commit", w.p)
    assert f"Commit: {w.p}" in out.splitlines()


def test_18a_the_dry_run_of_a_pushed_release_exits_2_naming_the_ref(tmp_path, capsys):
    w = rel_world(tmp_path)
    release_it(w, "v1")
    push_and_forget(w, tmp_path)
    before = refs(w)
    code, out, err = release_run(w, capsys, "--tag", "v1", "--dry-run")
    assert code == 2 and out == ""
    assert "refs/remotes/origin/release" in err and "git branch release refs/remotes/origin/release" in err
    assert refs(w) == before


def test_a_refusal_exits_2_and_prints_nothing_on_stdout(tmp_path, capsys):
    w = rel_world(tmp_path)
    git(w.repo, "tag", "v1", w.p)
    code, out, err = release_run(w, capsys, "--tag", "v1")
    assert code == 2 and out == "" and "already exists" in err


def test_38_the_values_render_literally(tmp_path, capsys, monkeypatch):
    from delta_console import satellite
    from delta_console.satellite import Claim, Release

    odd = "docs/[abc]*.md [bold]x[/bold]"
    plan = Release(
        repo=tmp_path / "r[abc]",
        tag="v[bold]x[/bold]",
        branch="b[abc]*[bold]x[/bold]",
        release="rel[abc]*[bold]x[/bold]",
        commit="c[bold]x[/bold]",
        promotion="p[bold]x[/bold]",
        build="build[abc]*[bold]x[/bold]",
        entries=[],
        tip="t[bold]x[/bold]",
        claims=[Claim("README.md", 1, odd, "unpublished path")],
        claims_unread=["u[bold]x[/bold]"],
        plan_source="s[bold]x[/bold]",
        plan_entries=2,
        plan_note="n[bold]x[/bold]",
    )
    monkeypatch.setattr(satellite, "plan_release", lambda repo, tag, commit=None: plan)
    monkeypatch.setattr(satellite, "apply_release", lambda p: "sha[bold]x[/bold]")
    code = main(["promote", "release", "--tag", "x", "--repo", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0
    for value in (plan.tag, plan.branch, plan.release, plan.commit, plan.promotion, plan.build, odd, "u[bold]x[/bold]", "n[bold]x[/bold]"):
        assert value in out
    assert f"released {plan.tag} as sha[bold]x[/bold] on {plan.release}; nothing pushed" in out.splitlines()


def test_38_a_docs_release_renders_its_values_literally(tmp_path, capsys, monkeypatch):
    from delta_console import satellite
    from delta_console.satellite import DocsChange, DocsRelease

    plan = DocsRelease(
        repo=tmp_path,
        branch="b[bold]x[/bold]",
        release="rel[abc]*[bold]x[/bold]",
        commit="c[bold]x[/bold]" + "0" * 12,
        tip="t[bold]x[/bold]",
        entries=[],
        changes=[DocsChange("docs/[abc]*.md", "changed", 1, 0)],
        held=["h[bold]x[/bold].md"],
    )
    monkeypatch.setattr(satellite, "plan_docs_release", lambda repo, commit=None: plan)
    assert main(["promote", "release", "--docs", "--repo", str(tmp_path), "--dry-run"]) == 0
    out = capsys.readouterr().out
    for value in (plan.branch, plan.release, plan.commit, plan.tip, "changed docs/[abc]*.md (+1 -0)", "h[bold]x[/bold].md"):
        assert value in out


def test_38_a_build_name_with_a_glob_class_and_a_style_tag_is_printed_as_given(tmp_path, capsys):
    from tests.test_satellite import REL_BUILD, make_world, promote

    build = "b[abc]*[bold]x"
    w = make_world(tmp_path, build=build, manifest=REL_MANIFEST, repo_files=dict(REL_REPO), build_files=dict(REL_BUILD), repo_name="sat[abc]")
    promote(w)
    code, out, _ = release_run(w, capsys, "--tag", "v1", "--dry-run")
    assert code == 0
    assert f"({build})" in out and str(w.repo) in out


# ======================================================================================================
# M18: promote publish
# ======================================================================================================

from tests.test_satellite import (  # noqa: E402
    add_docs_release,
    docs_on_top,
    pub_world,
    remote_refs,
    rel_manifest,
    two_remotes,
    v1_object,
)


def publish_run(w, capsys, *extra, remote="origin"):
    code = main(["promote", "publish", "--repo", str(w.repo), "--remote", remote, *extra])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_the_publish_leaf_is_registered_with_its_flags_and_remote_is_required():
    args = parse_arguments(["promote", "publish", "--tag", "v1", "--remote", "o", "--repo", "/r", "--dry-run"])
    assert (args.tag, args.remote, str(args.repo), args.dry_run) == ("v1", "o", "/r", True)
    assert args._handler is release.publish_handler
    args = parse_arguments(["promote", "publish", "--remote", "o"])
    assert (args.tag, args.repo, args.dry_run) == (None, None, False)
    with pytest.raises(SystemExit):
        parse_arguments(["promote", "publish", "--tag", "v1"])


def test_the_publish_leaf_carries_the_framework_root_and_never_resolves_it(tmp_path, capsys, monkeypatch):
    w = pub_world(tmp_path)
    args = parse_arguments(["promote", "publish", "--remote", "o", "--framework-root", "/leaf-root"])
    assert str(args.framework_root) == "/leaf-root"
    monkeypatch.setattr(release, "resolve_framework_root", lambda *a, **k: pytest.fail("resolved"))
    code, out, err = publish_run(w, capsys, "--tag", "v1", "--dry-run")
    assert code == 0, err


def test_the_tagged_dry_run_prints_the_plan_both_refspecs_and_pushes_nothing(tmp_path, capsys):
    w = pub_world(tmp_path)
    code, out, err = publish_run(w, capsys, "--tag", "v1", "--dry-run")
    assert code == 0 and err == ""
    assert out.splitlines() == [
        "Tag: v1",
        f"Repository: {w.repo}",
        f"Remote: origin ({w.bare})",
        f"Release tip: {w.v1}",
        "Remote branch: now absent",
        f"Tag object: {v1_object(w)}",
        "Remote tag: absent",
        "push: git push --atomic --no-follow-tags origin refs/heads/release:refs/heads/release refs/tags/v1:refs/tags/v1",
        "dry run — nothing pushed",
    ]
    assert remote_refs(w.bare) == ""


def test_a_live_tagged_run_prints_old_and_new_for_each_ref_then_published(tmp_path, capsys):
    w = pub_world(tmp_path)
    code, out, err = publish_run(w, capsys, "--tag", "v1")
    lines = out.splitlines()
    assert code == 0, err
    assert lines[-3:] == [
        f"refs/heads/release: (none) → {w.v1}",
        f"refs/tags/v1: (none) → {v1_object(w)}",
        "published v1 to origin",
    ]
    assert f"{w.v1} refs/heads/release" in remote_refs(w.bare)


def test_a_rerun_says_already_published_and_pushes_nothing(tmp_path, capsys):
    w = pub_world(tmp_path)
    publish_run(w, capsys, "--tag", "v1")
    before = remote_refs(w.bare)
    code, out, _ = publish_run(w, capsys, "--tag", "v1")
    lines = out.splitlines()
    assert code == 0
    assert lines[-1] == "already published: origin holds both refs; nothing pushed"
    assert not any(line.startswith("push: ") for line in lines)
    assert f"Remote branch: now {w.v1}" in lines and f"Remote tag: {v1_object(w)}" in lines
    assert remote_refs(w.bare) == before


def test_a_dry_run_of_an_already_published_tag_says_already_published_not_dry_run(tmp_path, capsys):
    w = pub_world(tmp_path)
    publish_run(w, capsys, "--tag", "v1")
    code, out, _ = publish_run(w, capsys, "--tag", "v1", "--dry-run")
    assert code == 0 and "dry run — nothing pushed" not in out
    assert out.splitlines()[-1] == "already published: origin holds both refs; nothing pushed"


def test_a_published_branch_prints_its_name_in_the_old_new_line_and_the_final_line(tmp_path, capsys):
    w = pub_world(tmp_path, manifest=rel_manifest(header='published_branch = "main"'))
    code, out, _ = publish_run(w, capsys, "--tag", "v1")
    assert code == 0
    assert f"refs/heads/main: (none) → {w.v1}" in out.splitlines()


def test_75e_the_branch_only_dry_run_a_live_run_and_a_rerun(tmp_path, capsys):
    w = docs_on_top(tmp_path)
    publish_run(w, capsys, "--tag", "v1")
    add_docs_release(w)
    code, out, _ = publish_run(w, capsys, "--dry-run")
    lines = out.splitlines()
    assert code == 0
    assert lines[0] == "Tag: none: the release branch alone"
    assert not any(line.startswith(("Tag object", "Remote tag")) for line in lines)
    assert lines[-2:] == [
        "push: git push --atomic --no-follow-tags origin refs/heads/release:refs/heads/release",
        "dry run — nothing pushed",
    ]
    assert f"Remote branch: now {w.v1}" in lines
    code, out, _ = publish_run(w, capsys)
    assert code == 0
    assert out.splitlines()[-2:] == [f"refs/heads/release: {w.v1} → {w.docs}", "published release to origin; no tag"]
    code, out, _ = publish_run(w, capsys)
    assert out.splitlines()[-1] == "already published: origin holds the release branch; nothing pushed"


def test_75e_a_branch_only_refusal_exits_2_naming_the_tag(tmp_path, capsys):
    w = docs_on_top(tmp_path)
    add_docs_release(w)
    code, out, err = publish_run(w, capsys)
    assert code == 2 and out == ""
    assert "promote publish --tag v1 --remote origin" in err
    assert remote_refs(w.bare) == ""


def test_a_refusal_exits_2_prints_nothing_on_stdout_and_pushes_nothing(tmp_path, capsys):
    w = pub_world(tmp_path)
    code, out, err = publish_run(w, capsys, "--tag", "v1", remote="elsewhere")
    assert code == 2 and out == "" and "no remote elsewhere" in err
    assert remote_refs(w.bare) == ""


def test_a_rejected_push_exits_2_and_prints_no_old_new_lines(tmp_path, capsys):
    w = pub_world(tmp_path)
    hook = w.bare / "hooks" / "update"
    hook.write_text('#!/bin/sh\ncase "$1" in refs/tags/*) exit 1;; esac\nexit 0\n')
    hook.chmod(0o755)
    code, out, err = publish_run(w, capsys, "--tag", "v1")
    assert code == 2 and "nothing published (the push is atomic)" in err
    assert "→" not in out and "published v1" not in out
    assert remote_refs(w.bare) == ""


def test_82b_the_dry_run_prints_the_remote_and_its_url(tmp_path, capsys):
    w = two_remotes(tmp_path, header='release_remote = "origin"')
    code, out, _ = publish_run(w, capsys, "--tag", "v1", "--dry-run")
    assert code == 0 and f"Remote: origin ({w.bare})" in out.splitlines()
    code, out, err = publish_run(w, capsys, "--tag", "v1", "--dry-run", remote="public")
    assert code == 2 and "--remote public is not this repository's release remote origin" in err


def test_82b_another_remote_exits_2_and_moves_neither_repository(tmp_path, capsys):
    w = two_remotes(tmp_path)
    code, out, err = publish_run(w, capsys, "--tag", "v1")
    assert code == 2 and out == ""
    assert "--remote origin is not this repository's release remote public" in err
    assert remote_refs(w.bare) == "" and remote_refs(w.public) == ""


def test_36_the_publish_leaf_run_from_docs_with_no_repo_prints_the_top_level(tmp_path, monkeypatch, capsys):
    w = pub_world(tmp_path)
    monkeypatch.chdir(w.repo / "docs")
    assert main(["promote", "publish", "--remote", "origin", "--tag", "v1", "--dry-run"]) == 0
    assert f"Repository: {w.repo}" in capsys.readouterr().out.splitlines()


def test_38_the_publish_values_render_literally(tmp_path, capsys, monkeypatch):
    from delta_console import satellite
    from delta_console.satellite import Publish

    plan = Publish(
        repo=tmp_path / "r[abc]",
        tag="v[bold]x[/bold]",
        remote="o[bold]x[/bold]",
        release="rel[abc]*",
        published_branch="pub[bold]x[/bold]",
        tip="t[bold]x[/bold]",
        tag_object="obj[bold]x[/bold]",
        remote_branch="rb[bold]x[/bold]",
        remote_tag=None,
        remote_url="url[bold]x[/bold]",
    )
    monkeypatch.setattr(satellite, "plan_publish", lambda repo, tag, remote: plan)
    monkeypatch.setattr(satellite, "apply_publish", lambda p: [("refs/heads/p[bold]x[/bold]", None, "n[bold]x[/bold]")])
    code = main(["promote", "publish", "--remote", "x", "--repo", str(tmp_path)])
    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    for value in (
        "Tag: v[bold]x[/bold]",
        f"Repository: {plan.repo}",
        "Remote: o[bold]x[/bold] (url[bold]x[/bold])",
        "Remote branch: now rb[bold]x[/bold]",
        "Tag object: obj[bold]x[/bold]",
        "Remote tag: absent",
        "refs/heads/p[bold]x[/bold]: (none) → n[bold]x[/bold]",
        "published v[bold]x[/bold] to o[bold]x[/bold]",
    ):
        assert value in lines


# ---- promote framework --------------------------------------------------------------------------

LEAVES = ["framework", "publish", "records", "release", "satellite"]


def framework(w, capsys, *extra):
    code = main(["--framework-root", str(w.root), "promote", "framework", "--build", "b1", *extra])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def state(w):
    return (head(w.root), snapshot(w.root), (w.root / "pyproject.toml").read_text())


def test_25_the_dry_run_prints_the_triage_and_every_step_planned_and_writes_nothing(tmp_path, capsys, wire):
    w = fw_world(tmp_path)
    before = state(w)
    code, out, err = framework(w, capsys, "--dry-run")
    lines = out.splitlines()
    assert code == 0 and err == ""
    assert lines[:4] == ["Build: b1", f"Root: {w.root}", "Working branch: main", "Threshold: v1 (the Operator's call)"]
    assert f"Build HEAD: {w.build_head}" in lines
    assert f"Close packet: {w.close}" in lines
    assert f"plan source {w.base} (Plan-Source)" in lines
    assert f"replace {CORE}/src/app/x.py" in lines
    assert f"delete  {CORE}/src/app/repo_only.py" in lines
    assert "carry: 1 added, 4 replaced, 1 deleted, 2 unchanged" in lines
    steps = [line.split() for line in lines if line.startswith("PLANNED")]
    assert [name for _, name in steps] == [
        "carve:write",
        "carve:verify_namespace",
        "wire:host_poetry_install",
        "wire:docker_rebuild",
        "wire:container_poetry_core",
        "wire:container_poetry_orchestrator",
        "wire:verify_host_import",
        "wire:verify_container_import",
        "seal:commit",
    ]
    assert lines[-1] == "dry run — nothing written"
    assert state(w) == before and wire.calls == []


def test_the_dry_run_lists_the_untracked_files_it_leaves(tmp_path, capsys):
    w = fw_world(tmp_path)
    (w.root / "docs").mkdir()
    (w.root / "docs/local.md").write_text("x")
    assert "left untracked docs/local.md" in framework(w, capsys, "--dry-run")[1].splitlines()


def test_25_a_live_run_without_yes_off_a_terminal_exits_two_and_writes_nothing(tmp_path, capsys, wire):
    w = fw_world(tmp_path)
    before = state(w)
    code, out, err = framework(w, capsys)
    assert code == 2
    assert err == "error: Refusing to promote in a non-interactive environment without -y\n"
    assert state(w) == before and wire.calls == []


def test_25_a_resumed_live_run_without_yes_off_a_terminal_exits_two_and_commits_nothing(tmp_path, capsys):
    w = fw_world(tmp_path)
    code, out, err = framework(w, capsys, "-y", "--stop-after", "wire:verify_container_import")
    assert code == 0, out + err
    assert head(w.root) == w.close
    code, out, err = framework(w, capsys, "--resume-from", "seal:commit")
    assert code == 2
    assert err == "error: Refusing to promote in a non-interactive environment without -y\n"
    assert head(w.root) == w.close
    assert "Promoted-Build" not in git(w.root, "log", "-1", "--format=%B").stdout


def test_a_declined_prompt_aborts_and_writes_nothing(tmp_path, capsys, monkeypatch, wire):
    w = fw_world(tmp_path)
    before = state(w)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    asked = []
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or "n")
    code, out, err = framework(w, capsys)
    assert code == 2 and "Aborted by user" in err
    assert asked == [f"Promote b1 into {w.root}? [y/N] "]
    assert state(w) == before and wire.calls == []


def test_a_live_run_with_yes_promotes_and_prints_the_next_step(tmp_path, capsys):
    w = fw_world(tmp_path)
    code, out, err = framework(w, capsys, "-y")
    lines = out.splitlines()
    assert code == 0 and err == ""
    assert any(line.startswith("PASS    seal:commit  committed ") for line in lines)
    assert lines[-2:] == [
        f"promoted b1 into {w.root} (trailer Promoted-Build: b1)",
        "Next: the framework's own check on the promoted tree, then "
        f"deltactl promote release --tag <tag> --repo {w.root}",
    ]
    assert git(w.root, "rev-parse", "HEAD^").stdout.strip() == w.close


def test_44a_a_build_commit_made_while_the_prompt_is_open_never_reaches_the_root(tmp_path, capsys, monkeypatch):
    w = fw_world(tmp_path, delta=True)

    def answer(prompt=""):
        (w.build_dir / CORE / "src/delta/late.py").write_text("LATE = 1\n")
        git(w.build_dir, "add", "-A")
        git(w.build_dir, "commit", "-m", "late")
        return "y"

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", answer)
    code, out, err = framework(w, capsys)
    assert code == 0, out + err
    assert head(w.build_dir) != w.build_head
    assert not (w.root / CORE / "src/app/late.py").exists()
    assert f"{CORE}/src/app/late.py" not in git(w.root, "ls-files").stdout.splitlines()
    assert git(w.root, "rev-parse", "HEAD^").stdout.strip() == w.close


def test_a_failed_step_says_how_to_resume_and_the_resume_reads_no_plan(tmp_path, capsys, wire):
    w = fw_world(tmp_path)
    wire.fail_on = "compose up"
    code, out, _ = framework(w, capsys, "-y")
    assert code == 2
    assert out.splitlines()[-1] == (
        "promote FAILED at wire:docker_rebuild. Nothing is committed until seal:commit. Fix the cause, "
        "then re-enter with --resume-from wire:docker_rebuild"
    )
    assert head(w.root) == w.close

    wire.fail_on = None
    code, out, err = framework(w, capsys, "--resume-from", "wire", "-y")
    lines = out.splitlines()
    assert code == 0, out + err
    assert lines[0] == "resuming at wire: the plan and the refusals are not re-read"
    assert not [line for line in lines if line.startswith(("Build:", "carry:"))]
    assert lines[-2] == f"promoted b1 into {w.root} (trailer Promoted-Build: b1)"
    assert git(w.root, "rev-parse", "HEAD^").stdout.strip() == w.close


def test_a_resume_reaching_carve_write_says_it_cannot_resume_there(tmp_path, capsys):
    w = fw_world(tmp_path)
    code, out, _ = framework(w, capsys, "--resume-from", "carve", "-y")
    assert code == 2
    assert "carve:write needs the plan" in out
    assert "run without --resume-from" in out.splitlines()[-1]


def test_a_run_stopped_before_the_seal_claims_no_promotion(tmp_path, capsys):
    w = fw_world(tmp_path)
    code, out, _ = framework(w, capsys, "-y", "--stop-after", "wire")
    assert code == 0
    assert "promoted b1" not in out
    assert head(w.root) == w.close


def test_61_a_refusal_reaches_the_operator_through_main(tmp_path, capsys, wire):
    w = fw_world(tmp_path, close=False)
    before = state(w)
    code, out, err = framework(w, capsys, "-y")
    assert code == 2 and out == ""
    assert err.startswith("error: ") and "no Close-Packet: b1 commit" in err
    assert state(w) == before and wire.calls == []


def _registry_with(promote_help=None):
    parser, registry = build_parser()
    if promote_help is not None:
        registry.group("promote", help=promote_help)
    release.register(registry)
    return parser, registry


def test_41a_register_makes_the_group_and_adds_exactly_the_five_leaves():
    _, registry = _registry_with()
    assert registry.names() == ["promote"]
    assert registry.group("promote").names() == LEAVES


def test_41b_register_keeps_the_help_of_a_group_made_first():
    _, registry = _registry_with("the test's own help")
    assert registry.group("promote").names() == LEAVES
    assert registry.group("promote").help == "the test's own help"


REQUIRED_ARGS = {
    "satellite": (["--build", "b"], "_cmd_promote_satellite"),
    "records": (["--build", "b"], "_cmd_promote_records"),
    "release": (["--docs"], "_cmd_promote_release"),
    "publish": (["--remote", "r"], "publish_handler"),
    "framework": (["--build", "b"], "_handle_promote_framework"),
}


@pytest.mark.parametrize("leaf", LEAVES)
def test_41c_each_leaf_parses_the_framework_root_and_dispatches_to_its_own_handler(leaf):
    parser, _ = _registry_with()
    flags, handler = REQUIRED_ARGS[leaf]
    args = parser.parse_args(["promote", leaf, *flags, "--framework-root", "/leaf-root-x"])
    assert args.framework_root == "/leaf-root-x"
    assert args._handler is getattr(release, handler)


@pytest.mark.parametrize("leaf", LEAVES)
def test_the_framework_root_resolves_in_order_on_every_leaf(leaf):
    flags, _ = REQUIRED_ARGS[leaf]
    top = parse_arguments(["--framework-root", "/top-x", "promote", leaf, *flags])
    both = parse_arguments(["--framework-root", "/top-x", "promote", leaf, *flags, "--framework-root", "/leaf-x"])
    neither = parse_arguments(["promote", leaf, *flags])
    assert (top.framework_root, both.framework_root, neither.framework_root) == ("/top-x", "/leaf-x", None)


def test_the_framework_leaf_takes_its_flags():
    base = ["promote", "framework", "--build", "b"]
    args = parse_arguments([*base, "--dry-run", "--yes", "--stop-after", "carve", "--resume-from", "wire"])
    assert (args.dry_run, args.yes, args.stop_after, args.resume_from) == (True, True, "carve", "wire")
    args = parse_arguments(base)
    assert (args.dry_run, args.yes, args.stop_after, args.resume_from) == (False, False, None, None)
    with pytest.raises(SystemExit):
        parse_arguments(["promote", "framework"])


def test_83_the_group_help_names_the_framework_promotion_and_never_the_factory(monkeypatch):
    monkeypatch.setenv("COLUMNS", "300")
    _, registry = _registry_with()
    text = registry.group("promote").parser.format_help()
    assert "promote a closed framework build in place into the framework root and commit it once" in text
    assert "factory" not in text
