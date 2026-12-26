"""The git branch lifecycle and the multi-directive `plan`, on synthetic repositories and stubs.

Nothing here reaches the framework's Poetry environment: `preflight_flag` and `run_script` are
replaced, and every repository is built in `tmp_path`.
"""

import asyncio
import re
import stat
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from delta_console import build_records, cli, gitflow, workflows
from delta_console.framework import FrameworkUnavailable
from delta_console.session import save_session, update_session
from tests.gitrepo import (
    branch_of,
    commit_file,
    git,
    head,
    init_repo,
    log,
    snapshot,
    status,
)


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path_factory):
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    monkeypatch.setenv("GIT_AUTHOR_NAME", "T")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@example.invalid")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "T")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@example.invalid")


def run(coro):
    return asyncio.run(coro)


def done(args, rc=0, out="", err=""):
    return subprocess.CompletedProcess(["git", *args], rc, out, err)


def stub_git(monkeypatch, module, handlers):
    """Replace `module._git`: `handlers` maps an argv prefix tuple to a CompletedProcess."""
    real = module._git

    def fake(project_dir, args):
        for prefix, result in handlers.items():
            if tuple(args[: len(prefix)]) == prefix:
                return result
        return real(project_dir, args)

    monkeypatch.setattr(module, "_git", fake)


# --- fixtures: targets, sources, the stubbed factory ---------------------------------------------


def make_target(tmp_path, build="b1", *, satellite=None, root_repo=True, compose=False):
    """`<root>/data/<build>`, its own committed repository on `main`; the root a repo or not."""
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    if root_repo and not (root / ".git").exists():
        init_repo(root, commit=False)
        (root / ".gitignore").write_text("data/\n")
        git(root, "add", ".gitignore")
        git(root, "commit", "-m", "root base")
    target = root / "data" / build
    target.mkdir(parents=True)
    (target / ".gitignore").write_text(".env\n.venv/\n")
    if satellite is not None:
        (target / ".ai").mkdir()
        (target / ".ai" / "source_root").write_text(str(satellite))
    if compose:
        (target / "docker-compose.yml").write_text("services: {}\n")
    init_repo(target, commit=False)
    git(target, "add", "-A")
    git(target, "commit", "-m", "chore: initial project scaffold")
    return root, target


def make_satellite(tmp_path, stems=("SD_01_Web",), name="sat"):
    sat = init_repo(tmp_path / name)
    for stem in stems:
        for suffix in (".md", ".contract.md", ".golden.md"):
            commit_file(sat, f".ai/_directives/{stem}{suffix}", f"{stem}{suffix}\n")
    return sat


class Factory:
    """`preflight_flag` and `run_script` replaced; `calls` holds each script run in order."""

    def __init__(self, monkeypatch, root, build="b1", *, plan_rc=None, carry_rc=None,
                 threads=None, flag="--build", on_plan=None):
        self.root, self.build = root, build
        self.calls: list[tuple[str, list[str]]] = []
        self.preflights: list[str] = []
        self.plan_rc = plan_rc or {}
        self.carry_rc = carry_rc or {}
        self.threads = threads or {}
        self.on_plan = on_plan
        self.flag = flag

        def preflight_flag(root_, key):
            self.preflights.append(key)
            return self.flag

        async def run_script(root_, key, args, on_line):
            self.calls.append((key, list(args)))
            stem = Path(args[1]).stem
            if key == "check_carry":
                on_line(f"carry-line {stem}")
                return self.carry_rc.get(stem, 0)
            if key == "plan":
                for thread in self.threads.get(stem, []):
                    on_line(f"Thread: {thread}")
                if self.on_plan is not None:
                    self.on_plan(stem, args)
                else:
                    out = root / "data" / build / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md"
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text(f"plan of {stem}\n")
                return self.plan_rc.get(stem, 0)
            return 0

        monkeypatch.setattr(workflows, "preflight_flag", preflight_flag)
        monkeypatch.setattr(workflows, "run_script", run_script)

    def keys(self):
        return [key for key, _ in self.calls]

    def args(self, key):
        return [args for k, args in self.calls if k == key]


def plan(root, directives, build="b1"):
    return run(workflows.cmd_plan(list(directives), build, root))


def delta_branches(path):
    return git(path, "branch", "--list", "delta/*", "--format=%(refname:short)").stdout.split()


def make_factory_directives(root, stems=("d",), folder=".ai/_directives", golden=True):
    for stem in stems:
        commit_file(root, f"{folder}/{stem}.md", f"{stem}\n")
        commit_file(root, f"{folder}/{stem}.contract.md", f"{stem} contract\n")
        if golden:
            commit_file(root, f"{folder}/{stem}.golden.md", f"{stem} golden\n")


def assert_untouched(target):
    assert branch_of(target) == "main"
    assert status(target) == ""
    assert delta_branches(target) == []


# --- G1: the branch name -------------------------------------------------------------------------


def test_g1_delta_branch_name_is_deterministic():
    now = datetime(2026, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
    assert gitflow.delta_branch_name("p", now=now) == "delta/20260304-050607-p"
    assert gitflow.delta_branch_name("p", now=now) == gitflow.delta_branch_name("p", now=now)


def test_g1_without_now_the_stamp_is_the_current_utc_time():
    name = gitflow.delta_branch_name("p")
    match = re.fullmatch(r"delta/(\d{8}-\d{6})-p", name)
    assert match
    stamp = datetime.strptime(match.group(1), "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
    assert abs((datetime.now(timezone.utc) - stamp).total_seconds()) < 60


def test_constants_by_value():
    assert gitflow.DELTA_BRANCH_PREFIX == "delta/"
    assert gitflow.SCAFFOLD_COMMIT_SUBJECT == "chore: initial project scaffold"
    assert gitflow.SEEDED_ENV_EXCLUDE == "/.env"
    assert gitflow.PLAN_THREAD_TRAILER == "Plan-Thread"


# --- G2, G15, 4.5 (12): ensure_on_main_clean -----------------------------------------------------


def test_g2_passes_on_clean_main(tmp_path):
    _, target = make_target(tmp_path)
    gitflow.ensure_on_main_clean(target)


def test_g2_raises_on_another_branch(tmp_path):
    _, target = make_target(tmp_path)
    git(target, "checkout", "-b", "feature")
    with pytest.raises(RuntimeError, match="is on feature, not main"):
        gitflow.ensure_on_main_clean(target)


def test_g2_raises_on_a_dirty_tree(tmp_path):
    _, target = make_target(tmp_path)
    (target / "x.txt").write_text("x")
    with pytest.raises(RuntimeError, match="uncommitted changes on main"):
        gitflow.ensure_on_main_clean(target)


def test_g2_and_4_5_12_a_failed_status_is_not_clean(tmp_path):
    _, target = make_target(tmp_path)
    (target / ".git" / "index").write_bytes(b"not an index at all")
    assert git(target, "status", "--porcelain", check=False).returncode != 0
    assert gitflow.is_clean(target) is False
    with pytest.raises(RuntimeError, match="uncommitted changes on main"):
        gitflow.ensure_on_main_clean(target)


def test_g15_branch_message_by_value(tmp_path):
    _, target = make_target(tmp_path)
    git(target, "checkout", "-b", "feature")
    with pytest.raises(RuntimeError) as info:
        gitflow.ensure_on_main_clean(target)
    assert str(info.value) == (
        f"{target} is on feature, not main: finish it or run "
        f"`deltactl abort --build b1` to return to main"
    )


def test_g15_dirty_message_by_value(tmp_path):
    _, target = make_target(tmp_path)
    (target / "x.txt").write_text("x")
    with pytest.raises(RuntimeError) as info:
        gitflow.ensure_on_main_clean(target)
    assert str(info.value) == (
        f"{target} has uncommitted changes on main (or git status failed): commit or clean them "
        f"first; a delta branch's work returns with `deltactl abort --build b1`"
    )


# --- 4.5 (1)-(3): a directory that is not its own repository -------------------------------------


@pytest.mark.parametrize(
    "call",
    [
        gitflow.ensure_on_main_clean,
        gitflow.scaffold_commit,
        gitflow.abort_to_main,
        lambda p: gitflow.merge_to_main(p, "main"),
        lambda p: gitflow.require_delta_branch(p, "finish"),
    ],
)
def test_4_5_1_a_directory_inside_another_repository_is_refused(tmp_path, call):
    root, _ = make_target(tmp_path)
    git(root, "checkout", "-b", "delta/in-flight")
    (root / "edit.txt").write_text("uncommitted")
    bare = root / "data" / "x"
    bare.mkdir()
    before = snapshot(root)
    with pytest.raises(RuntimeError, match="not its own git repository"):
        call(bare)
    assert snapshot(root) == before


@pytest.mark.parametrize("command", ["abort", "finish"])
@pytest.mark.parametrize("on_branch", [True, False])
def test_4_5_2_abort_and_finish_exit_2_on_a_directory_with_no_repository(
    tmp_path, capsys, command, on_branch
):
    root, _ = make_target(tmp_path)
    if on_branch:
        git(root, "checkout", "-b", "delta/in-flight")
    (root / "data" / "x").mkdir()
    before = snapshot(root)
    rc = cli.main([command, "--build", "x", "--framework-root", str(root)])
    assert rc == 2
    assert "not its own git repository" in capsys.readouterr().err
    assert snapshot(root) == before


def test_4_5_3_a_nested_repository_is_its_own(tmp_path):
    root, target = make_target(tmp_path)
    git(root, "checkout", "-b", "delta/outer")
    git(target, "checkout", "-b", "delta/inner")
    (target / "wip.txt").write_text("w")
    outer = snapshot(root)
    assert gitflow.abort_to_main(target) == "delta/inner"
    assert branch_of(target) == "main"
    assert snapshot(root) == outer


# --- 4.5 (4), (5), (6): create and abort refusals ------------------------------------------------


def test_4_5_4_create_delta_branch_where_delta_exists_raises(tmp_path):
    _, target = make_target(tmp_path)
    git(target, "branch", "delta")
    with pytest.raises(RuntimeError, match=r"git checkout -b delta/\d{8}-\d{6}-b1 failed"):
        gitflow.create_delta_branch(target, "b1")
    assert branch_of(target) == "main"


def test_create_delta_branch_returns_the_name_and_checks_it_out(tmp_path):
    _, target = make_target(tmp_path)
    now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert gitflow.create_delta_branch(target, "b1", now=now) == "delta/20260102-030405-b1"
    assert branch_of(target) == "delta/20260102-030405-b1"


def test_4_5_5_abort_with_no_main_raises_and_stays_on_the_branch(tmp_path):
    target = init_repo(tmp_path / "t", branch="trunk")
    git(target, "checkout", "-b", "delta/x")
    with pytest.raises(RuntimeError, match="git checkout main failed"):
        gitflow.abort_to_main(target)
    assert branch_of(target) == "delta/x"


@pytest.mark.parametrize("dirty", [True, False])
@pytest.mark.parametrize("branch", ["main", "feature"])
def test_4_5_6_abort_off_a_delta_branch_raises_and_changes_nothing(tmp_path, branch, dirty):
    _, target = make_target(tmp_path)
    if branch != "main":
        git(target, "checkout", "-b", branch)
    if dirty:
        (target / "wip.txt").write_text("w")
    before = snapshot(target)
    with pytest.raises(ValueError, match=f"abort acts on a delta branch only: {branch}"):
        gitflow.abort_to_main(target)
    assert snapshot(target) == before


def test_4_5_6_abort_through_the_cli_on_a_dirty_main_exits_2(tmp_path, capsys):
    root, target = make_target(tmp_path)
    (target / "wip.txt").write_text("w")
    before = snapshot(target)
    assert cli.main(["abort", "--build", "b1", "--framework-root", str(root)]) == 2
    assert "abort acts on a delta branch only: main" in capsys.readouterr().err
    assert snapshot(target) == before


def test_require_delta_branch_refuses_a_detached_head(tmp_path):
    _, target = make_target(tmp_path)
    git(target, "checkout", "--detach")
    with pytest.raises(ValueError, match="finish acts on a delta branch only: HEAD"):
        gitflow.require_delta_branch(target, "finish")


def test_require_delta_branch_returns_the_branch(tmp_path):
    _, target = make_target(tmp_path)
    git(target, "checkout", "-b", "delta/z")
    assert gitflow.require_delta_branch(target, "finish") == "delta/z"


# --- G3, G12, 4.5 (7): abort_to_main -------------------------------------------------------------


def test_g3_abort_pins_a_dirty_branch_and_returns_to_main(tmp_path):
    _, target = make_target(tmp_path)
    git(target, "checkout", "-b", "delta/w")
    (target / "wip.txt").write_text("w")
    main_sha = git(target, "rev-parse", "main").stdout.strip()
    assert gitflow.abort_to_main(target) == "delta/w"
    assert branch_of(target) == "main"
    assert git(target, "rev-parse", "main").stdout.strip() == main_sha
    assert git(target, "log", "delta/w", "-1", "--format=%s").stdout.strip() == "WIP: aborted delta/w"
    assert git(target, "show", "delta/w:wip.txt").stdout == "w"
    assert status(target) == ""


def test_g3_abort_on_a_clean_branch_makes_no_commit(tmp_path):
    _, target = make_target(tmp_path)
    git(target, "checkout", "-b", "delta/c")
    tip = head(target)
    assert gitflow.abort_to_main(target) == "delta/c"
    assert branch_of(target) == "main"
    assert git(target, "rev-parse", "delta/c").stdout.strip() == tip
    assert "WIP" not in log(target)


@pytest.mark.parametrize("step", ["add", "commit"])
def test_g12_and_4_5_7_a_failed_wip_step_runs_no_checkout(tmp_path, monkeypatch, step):
    _, target = make_target(tmp_path)
    git(target, "checkout", "-b", "delta/w")
    (target / "wip.txt").write_text("w")
    tip = head(target)
    stub_git(monkeypatch, gitflow, {(step,): done([step], 128, "", "fatal: refused")})
    seen = []
    real = gitflow._git

    def spy(project_dir, args):
        seen.append(args[0])
        return real(project_dir, args)

    monkeypatch.setattr(gitflow, "_git", spy)
    with pytest.raises(RuntimeError, match=f"git {'add -A' if step == 'add' else 'commit'} failed: fatal: refused"):
        gitflow.abort_to_main(target)
    assert "checkout" not in seen
    assert branch_of(target) == "delta/w"
    assert head(target) == tip
    assert (target / "wip.txt").read_text() == "w"


# --- merge_to_main: G9, G10, G17, 4.5 (10), (11) -------------------------------------------------


def conflicted(tmp_path):
    _, target = make_target(tmp_path)
    commit_file(target, "f.txt", "base\n")
    git(target, "checkout", "-b", "delta/x")
    commit_file(target, "f.txt", "branch side\n")
    git(target, "checkout", "main")
    commit_file(target, "f.txt", "main side\n")
    git(target, "checkout", "delta/x")
    return target


def test_merge_to_main_merges_cleanly(tmp_path):
    _, target = make_target(tmp_path)
    git(target, "checkout", "-b", "delta/ok")
    commit_file(target, "new.txt", "n\n")
    gitflow.merge_to_main(target, "delta/ok")
    assert branch_of(target) == "main"
    assert (target / "new.txt").read_text() == "n\n"
    assert status(target) == ""


def test_g9_a_checkout_blocked_by_the_tree_raises_and_stays_on_the_branch(tmp_path):
    _, target = make_target(tmp_path)
    commit_file(target, "f.txt", "main\n")
    git(target, "checkout", "-b", "delta/x")
    commit_file(target, "f.txt", "branch\n")
    (target / "f.txt").write_text("uncommitted\n")
    with pytest.raises(RuntimeError, match="git checkout main failed"):
        gitflow.merge_to_main(target, "delta/x")
    assert branch_of(target) == "delta/x"


def test_g10_and_4_5_11_a_conflict_is_aborted_and_main_is_unchanged(tmp_path):
    target = conflicted(tmp_path)
    branch_tip = head(target)
    git(target, "checkout", "main")
    main_tip = head(target)
    with pytest.raises(RuntimeError) as info:
        gitflow.merge_to_main(target, "delta/x")
    assert "CONFLICT" in str(info.value) and "f.txt" in str(info.value)
    assert "the merge was aborted, and main is unchanged" in str(info.value)
    assert branch_of(target) == "main"
    assert head(target) == main_tip
    assert status(target) == ""
    assert not (target / ".git" / "MERGE_HEAD").exists()
    assert (target / "f.txt").read_bytes() == b"main side\n"
    assert git(target, "rev-parse", "delta/x").stdout.strip() == branch_tip
    gitflow.ensure_on_main_clean(target)


def test_g17_a_conflicting_branch_message(tmp_path):
    target = conflicted(tmp_path)
    with pytest.raises(RuntimeError) as info:
        gitflow.merge_to_main(target, "delta/x")
    message = str(info.value)
    assert message.startswith("git merge delta/x failed: ")
    assert message.endswith("; the merge was aborted, and main is unchanged")


def test_g17_an_unknown_branch_message_has_no_abort(tmp_path, monkeypatch):
    _, target = make_target(tmp_path)
    aborts = []
    real = gitflow._git

    def spy(project_dir, args):
        aborts.append(args)
        return real(project_dir, args)

    monkeypatch.setattr(gitflow, "_git", spy)
    with pytest.raises(RuntimeError) as info:
        gitflow.merge_to_main(target, "no-such")
    assert str(info.value).startswith("git merge no-such failed: ")
    assert "aborted" not in str(info.value)
    assert ["merge", "--abort"] not in aborts


def test_g17_a_failed_abort_leaves_the_exact_message(tmp_path, monkeypatch):
    _, target = make_target(tmp_path)
    stub_git(
        monkeypatch,
        gitflow,
        {
            ("merge", "--abort"): done(["merge", "--abort"], 1, "", "cannot abort"),
            ("merge",): done(["merge"], 1, "CONFLICT in x", ""),
            ("rev-parse", "-q", "--verify", "MERGE_HEAD"): done([], 0, "abc\n"),
        },
    )
    with pytest.raises(RuntimeError) as info:
        gitflow.merge_to_main(target, "delta/x")
    assert str(info.value) == (
        "git merge failed: CONFLICT in x; git merge --abort failed too, so main is mid-merge: "
        "cannot abort"
    )


def test_4_5_10_a_reason_on_stdout_alone_reaches_the_error(tmp_path, monkeypatch):
    _, target = make_target(tmp_path)
    stub_git(monkeypatch, gitflow, {("merge",): done(["merge"], 1, "stdout-only reason", "")})
    with pytest.raises(RuntimeError, match="stdout-only reason"):
        gitflow.merge_to_main(target, "delta/x")


# --- scaffold commit: G11 and the scaffold tests (1)-(9) -----------------------------------------


def fresh_tree(tmp_path, branch="main"):
    target = init_repo(tmp_path / "fresh", branch=branch, commit=False)
    (target / "app.py").write_text("x = 1\n")
    (target / ".gitignore").write_text(".venv/\n")
    return target


def test_scaffold_1_creates_the_commit_on_a_fresh_repo(tmp_path):
    target = fresh_tree(tmp_path)
    assert gitflow.scaffold_commit(target) is True
    assert git(target, "log", "-1", "--format=%s").stdout.strip() == "chore: initial project scaffold"
    assert "app.py" in git(target, "ls-files").stdout


def test_scaffold_2_returns_false_on_a_repo_with_a_commit(tmp_path):
    _, target = make_target(tmp_path)
    (target / "late.txt").write_text("l")
    before = log(target)
    assert gitflow.scaffold_commit(target) is False
    assert log(target) == before
    assert status(target) == "?? late.txt\n"


def test_scaffold_3_renames_a_master_default_to_main(tmp_path):
    target = fresh_tree(tmp_path, branch="master")
    assert gitflow.scaffold_commit(target) is True
    assert branch_of(target) == "main"
    assert git(target, "branch", "--list", "master").stdout.strip() == ""


def test_g11_and_scaffold_4_a_held_head_lock_fails_the_rename(tmp_path):
    target = fresh_tree(tmp_path, branch="master")
    (target / ".git" / "HEAD.lock").write_text("")
    with pytest.raises(RuntimeError, match=f"git branch -M main failed in {target}"):
        gitflow.scaffold_commit(target)
    assert gitflow.has_commits(target) is False


def test_g11_and_scaffold_4_a_held_index_lock_fails_the_add(tmp_path):
    target = fresh_tree(tmp_path, branch="master")
    (target / ".git" / "index.lock").write_text("")
    with pytest.raises(RuntimeError, match=f"git add . failed in {target}"):
        gitflow.scaffold_commit(target)
    assert gitflow.has_commits(target) is False


def test_g11_a_refusing_pre_commit_hook_names_its_reason(tmp_path):
    target = fresh_tree(tmp_path)
    hook = target / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho scaffold-refused >&2\nexit 1\n")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR)
    with pytest.raises(RuntimeError) as info:
        gitflow.scaffold_commit(target)
    assert str(info.value) == f"git commit failed in {target}: scaffold-refused"
    assert gitflow.has_commits(target) is False


def test_g11_and_scaffold_5_a_successful_scaffold_is_clean_on_main(tmp_path):
    target = fresh_tree(tmp_path, branch="master")
    gitflow.scaffold_commit(target)
    assert branch_of(target) == "main"
    assert status(target) == ""


def test_scaffold_8_the_seeded_env_is_never_tracked(tmp_path):
    target = fresh_tree(tmp_path)
    (target / ".env").write_text("SECRET=1\n")
    gitflow.scaffold_commit(target)
    assert ".env" not in git(target, "ls-files").stdout.split()
    assert status(target) == ""
    git(target, "checkout", "-b", "delta/p")
    (target / "more.txt").write_text("m")
    gitflow.abort_to_main(target)
    assert ".env" not in git(target, "ls-tree", "-r", "--name-only", "delta/p").stdout.split()
    assert "more.txt" in git(target, "ls-tree", "-r", "--name-only", "delta/p").stdout


def test_scaffold_8_an_existing_exclude_keeps_its_lines_in_order(tmp_path):
    target = fresh_tree(tmp_path)
    exclude = target / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text("# keep\nfirst\nsecond")
    gitflow.exclude_seeded_env(target)
    assert exclude.read_text() == "# keep\nfirst\nsecond\n/.env\n"
    gitflow.exclude_seeded_env(target)
    assert exclude.read_text() == "# keep\nfirst\nsecond\n/.env\n"


def test_scaffold_8_a_missing_exclude_is_created_holding_only_the_line(tmp_path):
    target = fresh_tree(tmp_path)
    exclude = target / ".git" / "info" / "exclude"
    if exclude.exists():
        exclude.unlink()
    (target / ".git" / "info").rmdir() if (target / ".git" / "info").exists() else None
    gitflow.exclude_seeded_env(target)
    assert exclude.read_text() == "/.env\n"


def test_scaffold_9_exclude_on_a_non_repository_raises_and_writes_nothing(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(RuntimeError) as info:
        gitflow.exclude_seeded_env(plain)
    assert str(info.value).startswith("git rev-parse --git-path info/exclude failed in ")
    assert list(plain.iterdir()) == []


def init_workflow(monkeypatch, root, *, install_rc=0, venv_rc=0):
    calls = []

    async def run_script(root_, key, args, on_line):
        # init.py's own work: leave a fresh repository with a tree and no commit.
        target = root / "data" / "b1"
        if not (target / ".git").exists() and (target / "make_repo").exists():
            init_repo(target, branch="master", commit=False)
        return 0

    async def host_install(target, on_line):
        calls.append(("host_install", has_commit_now(target)))
        return install_rc

    async def venv_install(target, on_line):
        calls.append(("venv_install", has_commit_now(target)))
        return venv_rc

    monkeypatch.setattr(workflows, "preflight", lambda r, k: Path(r) / "s.py")
    monkeypatch.setattr(workflows, "run_script", run_script)
    monkeypatch.setattr(workflows, "host_install", host_install)
    monkeypatch.setattr(workflows, "venv_install", venv_install)
    return calls


def has_commit_now(target):
    return git(target, "rev-parse", "--verify", "HEAD", check=False).returncode == 0


def init_root(tmp_path, *, git_dir, compose):
    root = tmp_path / "root"
    target = root / "data" / "b1"
    target.mkdir(parents=True)
    (target / "app.py").write_text("x = 1\n")
    (target / ".gitignore").write_text(".env\n")
    if compose:
        (target / "docker-compose.yml").write_text("services: {}\n")
    if git_dir:
        (target / "make_repo").write_text("")
    return root, target


def test_scaffold_6_init_on_a_target_with_no_git_makes_no_commit(tmp_path, monkeypatch):
    root, target = init_root(tmp_path, git_dir=False, compose=False)
    calls = init_workflow(monkeypatch, root)
    assert run(workflows.cmd_init("b1", root)) == 0
    assert not (target / ".git").exists()
    assert calls == [("venv_install", False)]


@pytest.mark.parametrize("compose, installer", [(True, "host_install"), (False, "venv_install")])
def test_scaffold_7_a_failed_install_leaves_the_scaffold_commit(tmp_path, monkeypatch, compose, installer):
    root, target = init_root(tmp_path, git_dir=True, compose=compose)
    calls = init_workflow(monkeypatch, root, install_rc=6, venv_rc=6)
    assert run(workflows.cmd_init("b1", root)) == 6
    assert calls == [(installer, True)]
    assert branch_of(target) == "main"
    assert git(target, "log", "-1", "--format=%s").stdout.strip() == "chore: initial project scaffold"


def test_init_seeds_before_the_scaffold_commit_and_never_tracks_the_env(tmp_path, monkeypatch):
    root, target = init_root(tmp_path, git_dir=True, compose=False)
    (root / ".env").write_text("SECRET=1\n")
    (target / ".gitignore").write_text("")
    init_workflow(monkeypatch, root)
    assert run(workflows.cmd_init("b1", root)) == 0
    assert (target / ".env").is_file()
    assert ".env" not in git(target, "ls-files").stdout.split()
    assert status(target) == ""


# --- plan: G4-G8, G16, 4.5 (9) -------------------------------------------------------------------


def test_g4_plan_on_a_dirty_target_raises_before_any_branch(tmp_path, monkeypatch):
    root, target = make_target(tmp_path)
    (target / "x.txt").write_text("x")
    factory = Factory(monkeypatch, root)
    with pytest.raises(RuntimeError, match="uncommitted changes on main"):
        plan(root, ["d.md"])
    assert branch_of(target) == "main" and delta_branches(target) == []
    assert factory.args("plan") == []


def test_g4_plan_on_another_branch_raises_before_any_branch(tmp_path, monkeypatch):
    root, target = make_target(tmp_path)
    git(target, "checkout", "-b", "feature")
    factory = Factory(monkeypatch, root)
    with pytest.raises(RuntimeError, match="is on feature, not main"):
        plan(root, ["d.md"])
    assert branch_of(target) == "feature" and delta_branches(target) == []
    assert factory.args("plan") == []


def test_g6_and_4_5_9_a_failing_preflight_leaves_main_untouched(tmp_path, monkeypatch):
    root, target = make_target(tmp_path)
    make_factory_directives(root)
    Factory(monkeypatch, root)

    def unavailable(root_, key):
        raise FrameworkUnavailable("broken factory")

    monkeypatch.setattr(workflows, "preflight_flag", unavailable)
    with pytest.raises(FrameworkUnavailable):
        plan(root, [".ai/_directives/d.md"])
    assert_untouched(target)


def test_preflight_runs_before_the_branch_check(tmp_path, monkeypatch):
    root, target = make_target(tmp_path)
    git(target, "checkout", "-b", "feature")
    Factory(monkeypatch, root)

    def unavailable(root_, key):
        raise FrameworkUnavailable("broken factory")

    monkeypatch.setattr(workflows, "preflight_flag", unavailable)
    with pytest.raises(FrameworkUnavailable):
        plan(root, ["d.md"])


def test_g5_two_directives_cut_one_branch_and_commit_each(tmp_path, monkeypatch, capsys):
    root, target = make_target(tmp_path)
    make_factory_directives(root, ("a", "b"))
    factory = Factory(monkeypatch, root)
    assert plan(root, [".ai/_directives/a.md", ".ai/_directives/b.md"]) == 0
    assert len(delta_branches(target)) == 1
    assert branch_of(target) == delta_branches(target)[0]
    subjects = git(target, "log", "--format=%s", "-3").stdout.splitlines()
    assert subjects == ["plan: b", "plan: a", "chore: initial project scaffold"]
    assert factory.args("plan") == [
        ["--directive", ".ai/_directives/a.md", "--build", "b1"],
        ["--directive", ".ai/_directives/b.md", "--build", "b1"],
    ]
    assert status(target) == ""
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == "Next: deltactl run --build b1"
    assert f"{target}/.ai/milestones" in out


def test_plan_uses_the_probed_flag(tmp_path, monkeypatch):
    root, target = make_target(tmp_path)
    make_factory_directives(root)
    factory = Factory(monkeypatch, root, flag="--project")
    plan(root, [".ai/_directives/d.md"])
    assert factory.args("plan") == [["--directive", ".ai/_directives/d.md", "--project", "b1"]]
    assert factory.preflights == ["plan"]


def test_g7_a_failing_first_plan_returns_its_code_with_no_commit_and_no_second_run(tmp_path, monkeypatch):
    root, target = make_target(tmp_path)
    make_factory_directives(root, ("a", "b"))
    factory = Factory(monkeypatch, root, plan_rc={"a": 4})
    assert plan(root, [".ai/_directives/a.md", ".ai/_directives/b.md"]) == 4
    assert len(factory.args("plan")) == 1
    assert "plan:" not in log(target)


def test_g8_a_failing_commit_names_gits_stderr(tmp_path, monkeypatch):
    root, target = make_target(tmp_path)
    make_factory_directives(root)
    Factory(monkeypatch, root)
    hook = target / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho hook-says-no >&2\nexit 1\n")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR)
    with pytest.raises(RuntimeError, match="hook-says-no"):
        plan(root, [".ai/_directives/d.md"])


@pytest.mark.parametrize("step, label", [("add", "add -A"), ("commit", "commit")])
def test_g16_a_failed_plan_step_names_the_step_and_the_build(tmp_path, monkeypatch, step, label):
    root, target = make_target(tmp_path)
    make_factory_directives(root)
    Factory(monkeypatch, root)
    stub_git(monkeypatch, workflows, {(step,): done([step], 128, "", "fatal: refused")})
    with pytest.raises(RuntimeError) as info:
        plan(root, [".ai/_directives/d.md"])
    assert str(info.value) == f"git {label} failed in {target}: fatal: refused"


def test_4_5_10_a_commit_failing_on_stdout_alone_names_it(tmp_path, monkeypatch):
    root, target = make_target(tmp_path)
    make_factory_directives(root)
    Factory(monkeypatch, root)
    stub_git(monkeypatch, workflows, {("commit",): done(["commit"], 1, "nothing to commit", "")})
    with pytest.raises(RuntimeError, match="nothing to commit"):
        plan(root, [".ai/_directives/d.md"])


def test_4_5_10_a_whitespace_only_stderr_falls_back_to_stdout(tmp_path, monkeypatch):
    root, target = make_target(tmp_path)
    make_factory_directives(root)
    Factory(monkeypatch, root)
    stub_git(monkeypatch, workflows, {("commit",): done(["commit"], 1, "nothing to commit", "  \n")})
    with pytest.raises(RuntimeError) as info:
        plan(root, [".ai/_directives/d.md"])
    assert str(info.value) == f"git commit failed in {target}: nothing to commit"


def test_plan_commit_with_no_source_has_no_trailer(tmp_path, monkeypatch):
    root, target = make_target(tmp_path, root_repo=False)
    (root / ".ai" / "_directives").mkdir(parents=True)
    (root / ".ai" / "_directives" / "d.md").write_text("d")
    Factory(monkeypatch, root)
    assert plan(root, [".ai/_directives/d.md"]) == 0
    assert git(target, "log", "-1", "--format=%B").stdout.strip() == "plan: d"


# --- Source-Commit: 4.5 (13)-(19), (23), (25), (26) ----------------------------------------------


def message(path, rev="HEAD"):
    return git(path, "log", "-1", "--format=%B", rev).stdout.strip("\n")


def test_4_5_13_a_satellite_plan_records_the_satellite_head(tmp_path, monkeypatch):
    sat = make_satellite(tmp_path, ("SD_01", "SD_02"))
    root, target = make_target(tmp_path, satellite=sat)
    (sat / "unrelated.txt").write_text("uncommitted elsewhere")
    factory = Factory(monkeypatch, root)
    one = str(sat / ".ai/_directives/SD_01.md")
    two = str(sat / ".ai/_directives/SD_02.md")
    assert plan(root, [one, two]) == 0
    sha = head(sat)
    assert message(target) == f"plan: SD_02\n\nSource-Commit: {sha}"
    assert message(target, "HEAD~1") == f"plan: SD_01\n\nSource-Commit: {sha}"
    assert [a[1] for a in factory.args("plan")] == [one, two]


def test_4_5_14_outside_the_source_means_no_trailer_and_no_refusal(tmp_path, monkeypatch):
    sat = make_satellite(tmp_path)
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "x.md").write_text("x")
    root, target = make_target(tmp_path, satellite=sat)
    Factory(monkeypatch, root)
    assert plan(root, [str(other / "x.md")]) == 0
    assert message(target) == "plan: x"


def test_4_5_14_a_factory_root_that_is_no_repository_means_no_trailer(tmp_path, monkeypatch):
    root, target = make_target(tmp_path, root_repo=False)
    (root / "d.md").write_text("d")
    Factory(monkeypatch, root)
    assert plan(root, ["d.md"]) == 0
    assert message(target) == "plan: d"


def test_4_5_14_a_factory_directive_outside_the_root_means_no_trailer(tmp_path, monkeypatch):
    root, target = make_target(tmp_path)
    other = tmp_path / "outside"
    other.mkdir()
    (other / "x.md").write_text("x")
    Factory(monkeypatch, root)
    assert plan(root, [str(other / "x.md")]) == 0
    assert message(target) == "plan: x"


def test_4_5_15_and_18_a_factory_relative_directive_is_located_against_the_root(tmp_path, monkeypatch):
    root, target = make_target(tmp_path)
    make_factory_directives(root)
    (root / "uncommitted.txt").write_text("elsewhere in the root")
    monkeypatch.chdir(tmp_path)
    factory = Factory(monkeypatch, root)
    assert plan(root, [".ai/_directives/d.md"]) == 0
    assert message(target) == f"plan: d\n\nSource-Commit: {head(root)}"
    assert factory.args("plan")[0][1] == ".ai/_directives/d.md"


@pytest.mark.parametrize("setup", ["modify-front", "stage-contract", "untracked-golden", "delete-golden"])
def test_4_5_16_an_uncommitted_file_of_the_second_directive_refuses_the_batch(tmp_path, monkeypatch, setup):
    sat = make_satellite(tmp_path, ("SD_01", "SD_02"))
    root, target = make_target(tmp_path, satellite=sat)
    d = sat / ".ai" / "_directives"
    if setup == "modify-front":
        (d / "SD_02.md").write_text("changed\n")
        culprit = "SD_02.md"
    elif setup == "stage-contract":
        (d / "SD_02.contract.md").write_text("changed\n")
        git(sat, "add", "-A")
        culprit = "SD_02.contract.md"
    elif setup == "untracked-golden":
        git(sat, "rm", "-q", "--cached", ".ai/_directives/SD_02.golden.md")
        git(sat, "commit", "-m", "untrack golden")
        culprit = "SD_02.golden.md"
    else:
        (d / "SD_02.golden.md").unlink()
        culprit = "SD_02.golden.md"
    factory = Factory(monkeypatch, root)
    with pytest.raises(RuntimeError) as info:
        plan(root, [str(d / "SD_01.md"), str(d / "SD_02.md")])
    assert culprit in str(info.value)
    assert str(info.value).endswith("commit it before planning")
    assert factory.calls == []
    assert_untouched(target)


def test_4_5_16_a_front_door_in_a_submodule_is_refused(tmp_path, monkeypatch):
    inner = init_repo(tmp_path / "inner")
    commit_file(inner, "SD_03.md", "x\n")
    sat = make_satellite(tmp_path)
    git(sat, "-c", "protocol.file.allow=always", "submodule", "add", str(inner), "sub")
    git(sat, "commit", "-m", "add submodule")
    root, target = make_target(tmp_path, satellite=sat)
    factory = Factory(monkeypatch, root)
    with pytest.raises(RuntimeError) as info:
        plan(root, [str(sat / "sub" / "SD_03.md")])
    assert "HEAD holds no sub/SD_03.md" in str(info.value)
    assert str(info.value).endswith("commit it before planning")
    assert factory.calls == []
    assert_untouched(target)


def test_4_5_16_a_source_that_is_no_repository_is_refused(tmp_path, monkeypatch):
    sat = tmp_path / "satdir"
    (sat / ".ai" / "_directives").mkdir(parents=True)
    (sat / ".ai" / "_directives" / "SD_01.md").write_text("x")
    root, target = make_target(tmp_path, satellite=sat)
    factory = Factory(monkeypatch, root)
    with pytest.raises(RuntimeError) as info:
        plan(root, [str(sat / ".ai/_directives/SD_01.md")])
    assert "git found no commit there" in str(info.value)
    assert str(info.value).endswith("commit it before planning")
    assert factory.calls == []
    assert_untouched(target)


def test_4_5_16_a_golden_in_neither_tree_nor_head_is_planned(tmp_path, monkeypatch, capsys):
    sat = make_satellite(tmp_path, ())
    commit_file(sat, ".ai/_directives/SD_01.md", "x\n")
    commit_file(sat, ".ai/_directives/SD_01.contract.md", "c\n")
    root, target = make_target(tmp_path, satellite=sat)
    Factory(monkeypatch, root)
    assert plan(root, [str(sat / ".ai/_directives/SD_01.md")]) == 0
    assert message(target) == f"plan: SD_01\n\nSource-Commit: {head(sat)}"
    assert "carry check skipped for SD_01: no golden sidecar" in capsys.readouterr().out


def test_4_5_17_a_source_that_moves_during_a_plan_gets_no_trailer(tmp_path, monkeypatch, capsys):
    sat = make_satellite(tmp_path, ("SD_01", "SD_02"))
    root, target = make_target(tmp_path, satellite=sat)
    first_head = head(sat)
    moved = {}

    def on_plan(stem, args):
        out = target / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(stem)
        if stem == "SD_01":
            moved["sha"] = commit_file(sat, "new.txt", "n\n")

    Factory(monkeypatch, root, on_plan=on_plan)
    d = sat / ".ai" / "_directives"
    assert plan(root, [str(d / "SD_01.md"), str(d / "SD_02.md")]) == 0
    assert message(target, "HEAD~1") == "plan: SD_01"
    assert message(target) == f"plan: SD_02\n\nSource-Commit: {moved['sha']}"
    out = capsys.readouterr().out
    assert f"changed during the plan of SD_01 ({first_head[:7]} -> {moved['sha'][:7]})" in out
    assert "no Source-Commit recorded" in out


def test_4_5_17_an_edit_to_the_directive_during_its_plan_gets_no_trailer(tmp_path, monkeypatch, capsys):
    sat = make_satellite(tmp_path, ("SD_01", "SD_02"))
    root, target = make_target(tmp_path, satellite=sat)
    d = sat / ".ai" / "_directives"

    def on_plan(stem, args):
        out = target / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(stem)
        if stem == "SD_01":
            (d / "SD_01.contract.md").write_text("edited during the plan\n")
            git(sat, "checkout", "--", ".ai/_directives/SD_01.contract.md")
            (d / "SD_01.contract.md").write_text("edited again\n")

    Factory(monkeypatch, root, on_plan=on_plan)
    # SD_02 is clean throughout; SD_01's contract is dirty at the end of its plan.
    assert plan(root, [str(d / "SD_01.md"), str(d / "SD_02.md")]) == 0
    assert message(target, "HEAD~1") == "plan: SD_01"
    assert message(target) == f"plan: SD_02\n\nSource-Commit: {head(sat)}"
    out = capsys.readouterr().out
    assert "changed during the plan of SD_01 (" in out and "-> uncommitted changes)" in out


def test_4_5_19_a_modified_contract_in_a_factory_root_refuses(tmp_path, monkeypatch):
    root, target = make_target(tmp_path)
    make_factory_directives(root)
    (root / ".ai/_directives/d.contract.md").write_text("changed\n")
    factory = Factory(monkeypatch, root)
    with pytest.raises(RuntimeError, match=r"d\.contract\.md"):
        plan(root, [".ai/_directives/d.md"])
    assert factory.calls == []
    assert_untouched(target)


def test_4_5_19_a_directive_under_an_ignored_path_refuses(tmp_path, monkeypatch):
    root, target = make_target(tmp_path)
    (root / "scratch").mkdir()
    (root / ".gitignore").write_text("data/\nscratch/\n")
    git(root, "add", ".gitignore")
    git(root, "commit", "-m", "ignore scratch")
    (root / "scratch" / "i.md").write_text("ignored")
    factory = Factory(monkeypatch, root)
    with pytest.raises(RuntimeError, match=r"scratch/i\.md"):
        plan(root, ["scratch/i.md"])
    assert factory.calls == []
    assert_untouched(target)


def test_4_5_23_a_pre_record_console_build_has_the_console_checkout_as_source(tmp_path, monkeypatch):
    checkout = make_satellite(tmp_path, ("SD_01",), name="console-checkout")
    monkeypatch.setattr(build_records, "console_root", lambda: checkout)
    root, target = make_target(tmp_path)
    persona = target / "blueprints" / "personas" / "CONSOLE_ARCHITECT.md"
    persona.parent.mkdir(parents=True)
    persona.write_text("p")
    directive = str(checkout / ".ai/_directives/SD_01.md")
    assert not (target / ".ai" / "source_root").exists()
    source = gitflow.planned_source(root, target, directive)
    assert source == (
        checkout,
        [".ai/_directives/SD_01.md", ".ai/_directives/SD_01.contract.md", ".ai/_directives/SD_01.golden.md"],
    )


def test_4_5_25_a_git_file_makes_the_root_the_source(tmp_path):
    root = tmp_path / "root"
    (root / "data" / "b").mkdir(parents=True)
    (root / ".git").write_text("gitdir: elsewhere\n")
    assert gitflow.planned_source(root, root / "data" / "b", "d.md") == (
        root,
        ["d.md", "d.contract.md", "d.golden.md"],
    )


def test_planned_source_none_with_no_root_repository(tmp_path):
    root = tmp_path / "root"
    (root / "data" / "b").mkdir(parents=True)
    assert gitflow.planned_source(root, root / "data" / "b", "d.md") is None


def test_4_5_26_source_commit_of_a_non_repository_is_none(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "d.md").write_text("x")
    assert gitflow.source_commit(plain, ["d.md"]) is None


def test_source_commit_and_has_commit(tmp_path):
    sat = make_satellite(tmp_path)
    files = [f".ai/_directives/SD_01_Web{s}" for s in (".md", ".contract.md", ".golden.md")]
    assert gitflow.source_has_commit(sat) is True
    assert gitflow.source_commit(sat, files) == head(sat)
    (sat / files[1]).write_text("dirty")
    assert gitflow.source_commit(sat, files) is None
    empty = init_repo(tmp_path / "empty", commit=False)
    assert gitflow.source_has_commit(empty) is False


# --- carry checks: 4.5 (20)-(22) -----------------------------------------------------------------


def test_4_5_20_carry_checks_run_in_order_before_the_branch_and_the_planner(tmp_path, monkeypatch, capsys):
    root, target = make_target(tmp_path)
    make_factory_directives(root, ("a", "b"))
    seen_branch = []
    factory = Factory(monkeypatch, root)
    real_run = workflows.run_script

    async def spy(root_, key, args, on_line):
        seen_branch.append((key, branch_of(target)))
        return await real_run(root_, key, args, on_line)

    monkeypatch.setattr(workflows, "run_script", spy)
    assert plan(root, [".ai/_directives/a.md", ".ai/_directives/b.md"]) == 0
    assert factory.keys() == ["check_carry", "check_carry", "plan", "plan"]
    assert factory.args("check_carry") == [
        ["--directive", ".ai/_directives/a.md"],
        ["--directive", ".ai/_directives/b.md"],
    ]
    assert [b for k, b in seen_branch if k == "check_carry"] == ["main", "main"]
    assert all(b.startswith("delta/") for k, b in seen_branch if k == "plan")
    out = capsys.readouterr().out
    assert "carry-line a" in out and "carry-line b" in out


def test_4_5_21_a_failing_carry_check_stops_the_plan(tmp_path, monkeypatch, capsys):
    root, target = make_target(tmp_path)
    make_factory_directives(root, ("a", "b"))
    factory = Factory(monkeypatch, root, carry_rc={"b": 1})
    assert plan(root, [".ai/_directives/a.md", ".ai/_directives/b.md"]) == 1
    assert (
        "[deltactl plan] carry check failed for b (exit 1): no branch made, no planner run"
        in capsys.readouterr().out
    )
    assert factory.args("plan") == []
    assert_untouched(target)


def test_4_5_22_a_directive_with_no_golden_runs_no_check(tmp_path, monkeypatch, capsys):
    root, target = make_target(tmp_path)
    make_factory_directives(root, ("first",), golden=False)
    make_factory_directives(root, ("second",))
    factory = Factory(monkeypatch, root)
    assert plan(root, [".ai/_directives/first.md", ".ai/_directives/second.md"]) == 0
    assert factory.args("check_carry") == [["--directive", ".ai/_directives/second.md"]]
    assert "[deltactl plan] carry check skipped for first: no golden sidecar" in capsys.readouterr().out
    assert len(factory.args("plan")) == 2


# --- satellite directive location: 4.5 (27), (28), (29) ------------------------------------------


@pytest.mark.parametrize("spelling", ["SD_01_Web", ".ai/_directives/SD_01_Web.md"])
def test_4_5_27_a_satellite_resolves_bare_and_relative_names_against_itself(
    tmp_path, monkeypatch, capsys, spelling
):
    sat = make_satellite(tmp_path, ("SD_01_Web", "SD_02_Api"))
    root, target = make_target(tmp_path, satellite=sat)
    # Decoys of each spelling in the framework root and in the cwd.
    cwd = tmp_path / "cwd-decoy"
    (cwd / ".ai" / "_directives").mkdir(parents=True)
    monkeypatch.chdir(cwd)
    for base in (root, cwd):
        (base / "SD_01_Web").write_text("decoy")
        (base / ".ai" / "_directives").mkdir(parents=True, exist_ok=True)
        (base / ".ai" / "_directives" / "SD_01_Web.md").write_text("decoy")
        (base / "SD_01_Web.md").write_text("decoy")
    located = str(sat / ".ai" / "_directives" / "SD_01_Web.md")
    factory = Factory(monkeypatch, root)
    second = str(sat / ".ai" / "_directives" / "SD_02_Api.md")
    assert plan(root, [spelling, second]) == 0
    assert factory.args("check_carry")[0] == ["--directive", located]
    assert factory.args("plan")[0][1] == located
    assert "carry check skipped" not in capsys.readouterr().out
    assert message(target, "HEAD~1") == f"plan: SD_01_Web\n\nSource-Commit: {head(sat)}"


@pytest.mark.parametrize(
    "given, shown",
    [
        ("SD_09_None", ".ai/_directives/SD_09_None.md"),
        ("SD_09_None.md", "SD_09_None.md"),
        ("docs/x.md", "docs/x.md"),
        (".ai/_directives", ".ai/_directives"),
    ],
)
def test_4_5_28_a_missing_satellite_directive_is_refused_before_anything_runs(
    tmp_path, monkeypatch, given, shown
):
    sat = make_satellite(tmp_path, ("SD_01",))
    root, target = make_target(tmp_path, satellite=sat)
    factory = Factory(monkeypatch, root)
    with pytest.raises(FileNotFoundError) as info:
        plan(root, [str(sat / ".ai/_directives/SD_01.md"), given])
    assert str(info.value) == (
        f"no directive file {sat}/{shown}: nothing planned (a relative --directive resolves "
        f"against the satellite {sat}, and a bare name against its .ai/_directives/)"
    )
    assert factory.calls == []
    assert_untouched(target)


def test_4_5_28_a_missing_absolute_path_is_refused_the_same_way(tmp_path, monkeypatch):
    sat = make_satellite(tmp_path)
    root, target = make_target(tmp_path, satellite=sat)
    factory = Factory(monkeypatch, root)
    missing = tmp_path / "nowhere" / "x.md"
    with pytest.raises(FileNotFoundError, match=f"no directive file {missing}: nothing planned"):
        plan(root, [str(missing)])
    assert factory.calls == []
    assert_untouched(target)


@pytest.mark.parametrize("root_repo", [True, False])
def test_4_5_29_a_missing_factory_directive_exits_2_by_value(tmp_path, monkeypatch, capsys, root_repo):
    root, target = make_target(tmp_path, root_repo=root_repo)
    factory = Factory(monkeypatch, root)
    rc = cli.main(
        ["plan", "--directive", "SD_01_Core", "--build", "b1", "--framework-root", str(root)]
    )
    assert rc == 2
    captured = capsys.readouterr()
    resolved = root.resolve()
    assert captured.err == (
        f"error: no directive file {resolved}/SD_01_Core: nothing planned (a relative "
        f"--directive resolves against the framework root {resolved})\n"
    )
    assert "carry check" not in captured.out
    assert factory.calls == []
    assert_untouched(target)


def test_locate_directive_returns_absolute_unchanged_and_factory_relative_unchanged(tmp_path):
    root, target = make_target(tmp_path)
    make_factory_directives(root)
    absolute = str(root / ".ai/_directives/d.md")
    assert gitflow.locate_directive(root, target, absolute) == absolute
    assert gitflow.locate_directive(root, target, ".ai/_directives/d.md") == ".ai/_directives/d.md"


# --- 4.5 (24): only run takes its build from the session -----------------------------------------


@pytest.mark.parametrize(
    "argv",
    [["plan", "--directive", "d"], ["abort"], ["finish"]],
)
def test_4_5_24_no_build_is_exit_2_whatever_the_session_holds(tmp_path, monkeypatch, capsys, argv):
    root, target = make_target(tmp_path)
    update_session(project="b1")
    ran = []
    monkeypatch.setattr(workflows, "preflight_flag", lambda *a: ran.append("pf"))
    monkeypatch.setattr(gitflow, "_git", lambda *a: ran.append("git"))
    assert cli.main(argv + ["--framework-root", str(root)]) == 2
    assert "--build <name> is required" in capsys.readouterr().err
    assert ran == []


def test_a_bare_run_build_flag_stays_an_argparse_error(capsys):
    with pytest.raises(SystemExit) as info:
        cli.parse_arguments(["run", "--build"])
    assert info.value.code == 2


# --- G13: finish --------------------------------------------------------------------------------


def test_g13_finish_off_a_delta_branch_exits_2_and_changes_nothing(tmp_path, capsys):
    root, target = make_target(tmp_path)
    before = snapshot(target)
    assert cli.main(["finish", "--build", "b1", "--framework-root", str(root)]) == 2
    assert "finish acts on a delta branch only: main" in capsys.readouterr().err
    assert snapshot(target) == before


def test_4_5_8_finish_on_another_branch_with_a_commit_changes_nothing(tmp_path, capsys):
    root, target = make_target(tmp_path)
    main_tip = head(target)
    git(target, "checkout", "-b", "feature")
    commit_file(target, "f.txt", "f\n")
    before = snapshot(target)
    assert cli.main(["finish", "--build", "b1", "--framework-root", str(root)]) == 2
    assert "finish acts on a delta branch only: feature" in capsys.readouterr().err
    assert snapshot(target) == before
    assert git(target, "rev-parse", "main").stdout.strip() == main_tip


def test_finish_merges_a_delta_branch_and_prints_it(tmp_path, capsys):
    root, target = make_target(tmp_path)
    git(target, "checkout", "-b", "delta/ok")
    commit_file(target, "n.txt", "n\n")
    assert cli.main(["finish", "--build", "b1", "--framework-root", str(root)]) == 0
    assert capsys.readouterr().out == "delta/ok merged to main; branch may now be deleted\n"
    assert branch_of(target) == "main" and (target / "n.txt").is_file()


def test_abort_through_the_cli_prints_and_exits_0(tmp_path, capsys):
    root, target = make_target(tmp_path)
    git(target, "checkout", "-b", "delta/w")
    (target / "w.txt").write_text("w")
    assert cli.main(["abort", "--build", "b1", "--framework-root", str(root)]) == 0
    assert capsys.readouterr().out == "aborted delta/w — WIP pinned (if any); now on main\n"
    assert branch_of(target) == "main"


# --- G14, Workflows 9, Session 3: run's defaults --------------------------------------------------


class Foreman:
    def __init__(self, monkeypatch):
        self.calls = []

        async def run_script(root, key, args, on_line):
            self.calls.append((key, list(args)))
            return 0

        monkeypatch.setattr(workflows, "preflight_flag", lambda r, k: "--build")
        monkeypatch.setattr(workflows, "run_script", run_script)

    def argv(self):
        return [args for key, args in self.calls if key == "foreman"][0]


def test_g14_run_resolves_the_build_from_the_session(tmp_path, monkeypatch):
    root, _ = make_target(tmp_path)
    foreman = Foreman(monkeypatch)
    save_session({"project": "b1", "thread": "t-s", "directive": None})
    assert run(workflows.cmd_run(None, None, root)) == 0
    assert foreman.argv() == ["--thread", "t-s", "--build", "b1"]


def test_g14_run_raises_when_neither_names_a_project(tmp_path, monkeypatch):
    root, _ = make_target(tmp_path)
    foreman = Foreman(monkeypatch)
    with pytest.raises(ValueError, match="^no project$"):
        run(workflows.cmd_run(None, None, root))
    assert foreman.calls == []


def test_g14_a_given_build_and_thread_win_over_the_session(tmp_path, monkeypatch):
    root, _ = make_target(tmp_path)
    foreman = Foreman(monkeypatch)
    save_session({"project": "other", "thread": "t-other", "directive": None})
    assert run(workflows.cmd_run("b1", "t-given", root)) == 0
    assert foreman.argv() == ["--thread", "t-given", "--build", "b1"]


def test_workflows_9_empty_project_and_thread_resolve_from_the_session(tmp_path, monkeypatch):
    root, _ = make_target(tmp_path)
    foreman = Foreman(monkeypatch)
    save_session({"project": "b1", "thread": "t-s", "directive": None})
    run(workflows.cmd_run("", "", root))
    assert foreman.argv() == ["--thread", "t-s", "--build", "b1"]


def test_workflows_9_an_empty_session_names_the_project(tmp_path, monkeypatch):
    root, _ = make_target(tmp_path)
    Foreman(monkeypatch)
    with pytest.raises(ValueError) as info:
        run(workflows.cmd_run(None, None, root))
    assert str(info.value) == "no project"


def test_session_3_a_session_file_that_is_not_an_object_names_the_missing_project(tmp_path, monkeypatch, capsys):
    root, _ = make_target(tmp_path)
    Foreman(monkeypatch)
    (Path.cwd() / ".delta").mkdir()
    (Path.cwd() / ".delta" / "session.json").write_text("[1, 2]")
    assert cli.main(["run", "--framework-root", str(root)]) == 2
    assert "no project" in capsys.readouterr().err


# --- G18: the build's own thread -----------------------------------------------------------------


def planned_b1(tmp_path, monkeypatch, threads):
    root, target = make_target(tmp_path)
    make_factory_directives(root, tuple(threads))
    Factory(monkeypatch, root, threads=threads)
    plan(root, [f".ai/_directives/{stem}.md" for stem in threads])
    return root, target


def test_g18a_the_commit_records_the_last_thread_the_planner_printed(tmp_path, monkeypatch):
    root, target = make_target(tmp_path, root_repo=False)
    (root / "d.md").write_text("d")
    Factory(monkeypatch, root, threads={"d": ["t-first", "t-b1"]})
    plan(root, ["d.md"])
    assert message(target) == "plan: d\n\nPlan-Thread: t-b1"
    assert status(target) == ""


def test_g18a_run_takes_the_planned_thread_from_the_build(tmp_path, monkeypatch):
    root, target = make_target(tmp_path, root_repo=False)
    (root / "d.md").write_text("d")
    Factory(monkeypatch, root, threads={"d": ["t-first", "t-b1"]})
    plan(root, ["d.md"])
    commit_file(target, "hand.txt", "edit", "plan: hand edit")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    foreman = Foreman(monkeypatch)
    assert run(workflows.cmd_run("b1", None, root)) == 0
    assert foreman.argv() == ["--thread", "t-b1", "--build", "b1"]
    for session in (
        {"project": "other", "thread": "t-other", "directive": None},
        {"project": "b1", "thread": "t-stale", "directive": None},
    ):
        save_session(session)
        foreman = Foreman(monkeypatch)
        run(workflows.cmd_run("b1", None, root))
        assert foreman.argv() == ["--thread", "t-b1", "--build", "b1"]
    foreman = Foreman(monkeypatch)
    run(workflows.cmd_run("b1", "t-given", root))
    assert foreman.argv() == ["--thread", "t-given", "--build", "b1"]


def test_g18b_two_directives_leave_the_second_ones_thread(tmp_path, monkeypatch):
    root, target = make_target(tmp_path, root_repo=False)
    (root / "a.md").write_text("a")
    (root / "b.md").write_text("b")
    Factory(monkeypatch, root, threads={"a": ["t-a"], "b": ["t-b"]})
    plan(root, ["a.md", "b.md"])
    assert gitflow.planned_thread(target) == "t-b"


def test_g18c_a_build_with_no_git_never_reads_the_enclosing_repository(tmp_path):
    root = init_repo(tmp_path / "root", commit=False)
    (root / "x").write_text("x")
    git(root, "add", "-A")
    git(root, "commit", "-m", "plan: x", "-m", "Plan-Thread: t-root")
    build = root / "data" / "b1"
    build.mkdir(parents=True)
    assert gitflow.planned_thread(build) is None


def test_g18d_a_repository_with_no_trailer_gives_none(tmp_path):
    _, target = make_target(tmp_path)
    assert gitflow.planned_thread(target) is None


def test_the_plan_thread_trailer_goes_in_the_same_paragraph_as_source_commit(tmp_path, monkeypatch):
    root, target = make_target(tmp_path)
    make_factory_directives(root)
    Factory(monkeypatch, root, threads={"d": ["t-1"]})
    plan(root, [".ai/_directives/d.md"])
    assert message(target) == f"plan: d\n\nSource-Commit: {head(root)}\nPlan-Thread: t-1"
    assert gitflow.planned_thread(target) == "t-1"


# --- plan keeps its session capture and Next hook ------------------------------------------------


def test_plan_captures_the_thread_into_the_session(tmp_path, monkeypatch):
    root, target = make_target(tmp_path, root_repo=False)
    (root / "d.md").write_text("d")
    Factory(monkeypatch, root, threads={"d": ["abc-123"]})
    plan(root, ["d.md"])
    from delta_console.session import load_session

    assert load_session() == {"project": "b1", "thread": "abc-123", "directive": "d.md"}


def test_plan_prints_the_reporter_when_one_is_installed(tmp_path, monkeypatch, capsys):
    root, target = make_target(tmp_path, root_repo=False)
    (root / "d.md").write_text("d")
    Factory(monkeypatch, root)
    monkeypatch.setattr(workflows, "NEXT_REPORT", lambda r, p: [f"report for {p}"])
    plan(root, ["d.md"])
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == "report for b1"
    assert "Next: deltactl run --build b1" not in out
