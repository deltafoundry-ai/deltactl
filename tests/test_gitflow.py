"""§7.1 [Gitflow] G1-G17, §4.5 (1)-(26), §4.5 [Scaffold commit tests] (1)-(9), [Workflows] 9, [Session] 3.

Every repository is synthetic and made by value in `tmp_path`; the factory scripts, the installs and
the compose boundary are one recorder, so no test reaches `claude`, a remote or Poetry.
"""

import json
import os
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from delta_console import cli, gitflow, workflows
from delta_console.commands import core
from delta_console.framework import FrameworkUnavailable
from delta_console.session import update_session
from tests.gitrepo import branch_of, commit_file, git, head, init_repo, log, snapshot, status

# ---- the boundary recorder and the fixtures ---------------------------------------------------


class Recorder:
    """Stands in for every factory boundary; `calls` holds `(key, args)` in call order."""

    def __init__(self):
        self.calls = []
        self.codes = {}  # key -> exit codes, consumed in order, then 0
        self.lines = {}  # key -> lines the script prints
        self.on_run = {}  # key -> callable(root, args) run when the script is
        self.write_plan = True  # a real plan writes milestone files, so a commit has content
        self.probe = None
        self.probed = []
        self.preflight_error = None
        self.installs = []  # (kind, had_commits_at_the_install)
        self.install_code = 0

    def keys(self):
        return [key for key, _ in self.calls]

    def args(self, key):
        return [args for k, args in self.calls if k == key]


@pytest.fixture(autouse=True)
def rec(monkeypatch, tmp_path):
    recorder = Recorder()

    def preflight_flag(root, key):
        if recorder.preflight_error is not None:
            raise recorder.preflight_error
        return "--build"

    def preflight(root, key):
        if recorder.preflight_error is not None:
            raise recorder.preflight_error
        return root / "script.py"

    async def run_script(root, key, args, on_line):
        recorder.calls.append((key, list(args)))
        if recorder.probe is not None:
            recorder.probed.append((key, recorder.probe()))
        hook = recorder.on_run.get(key)
        if hook is not None:
            hook(root, args)
        if key == "plan" and recorder.write_plan:
            number = len(recorder.args("plan"))
            (root / "data" / args[-1] / f"planned-{number}.txt").write_text("planned\n")
        for line in recorder.lines.get(key, []):
            on_line(line)
        codes = recorder.codes.get(key)
        return codes.pop(0) if codes else 0

    async def compose_up(target_dir, on_line):
        raise AssertionError("compose_up must not be reached")

    def installer(kind):
        async def install(target_dir, on_line):
            recorder.installs.append((kind, gitflow.has_commits(target_dir)))
            return recorder.install_code

        return install

    monkeypatch.setattr(workflows, "preflight_flag", preflight_flag)
    monkeypatch.setattr(workflows, "preflight", preflight)
    monkeypatch.setattr(workflows, "run_script", run_script)
    monkeypatch.setattr(workflows, "compose_up", compose_up)
    monkeypatch.setattr(workflows, "host_install", installer("host_install"))
    monkeypatch.setattr(workflows, "venv_install", installer("venv_install"))
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    monkeypatch.chdir(tmp_path)
    return recorder


@pytest.fixture
def fw(tmp_path):
    root = (tmp_path / "fw").resolve()
    root.mkdir()
    return root


@pytest.fixture
def target(fw):
    """`data/b1` of a framework root that is no repository: a git repo of its own, clean on main."""
    return init_repo(fw / "data" / "b1")


def delta_branches(path):
    out = git(path, "for-each-ref", "--format=%(refname:short)", "refs/heads/delta/").stdout
    return out.split()


def hook(repo, name, body):
    path = repo / ".git" / "hooks" / name
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


def on_delta_branch(target, *, dirty=False):
    branch = gitflow.create_delta_branch(target, "b1")
    commit_file(target, "work.txt", "committed\n")
    if dirty:
        (target / "wip.txt").write_text("uncommitted\n")
    return branch


def plan_commits(path):
    """`(subject, body)` of each `plan:` commit, oldest first."""
    out = git(path, "log", "--reverse", "--format=%s%x1f%b%x1e").stdout
    rows = [row.strip("\n").split("\x1f") for row in out.split("\x1e") if row.strip()]
    return [(subject, body.strip()) for subject, body in rows if subject.startswith("plan: ")]


def make_satellite(tmp_path, *stems):
    sat = init_repo((tmp_path / "sat").resolve())
    for stem in stems:
        for suffix in (".md", ".contract.md", ".golden.md"):
            (sat / f"{stem}{suffix}").write_text(f"{stem}{suffix}\n")
    git(sat, "add", "-A")
    git(sat, "commit", "-m", "directives")
    return sat


def record_satellite(target, sat):
    commit_file(target, ".ai/source_root", f"{sat}\n")


def make_root_repo(fw, *stems):
    """The framework root as its own repository, ignoring `data/`, holding each stem's files."""
    init_repo(fw)
    (fw / ".gitignore").write_text("data/\nignored/\n")
    for stem in stems:
        for suffix in (".md", ".contract.md", ".golden.md"):
            (fw / f"{stem}{suffix}").write_text(f"{stem}{suffix}\n")
    git(fw, "add", "-A")
    git(fw, "commit", "-m", "directives")
    return fw


async def plan(directives, fw, name="b1"):
    return await workflows.cmd_plan(directives, name, fw)


# ---- G1 ---------------------------------------------------------------------------------------


def test_g1_the_branch_name_is_deterministic_for_a_fixed_now():
    now = datetime(2026, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
    assert gitflow.delta_branch_name("p", now=now) == "delta/20260304-050607-p"
    assert gitflow.DELTA_BRANCH_PREFIX == "delta/"


def test_g1_without_now_the_stamp_is_the_current_utc_time():
    name = gitflow.delta_branch_name("p")
    stamp = datetime.strptime(name.removeprefix("delta/").removesuffix("-p"), "%Y%m%d-%H%M%S")
    stamp = stamp.replace(tzinfo=timezone.utc)
    assert abs(datetime.now(timezone.utc) - stamp) < timedelta(minutes=1)


# ---- G2 / G15 / (12) --------------------------------------------------------------------------


def test_g2_a_clean_main_passes(target):
    assert gitflow.ensure_on_main_clean(target) is None


def test_g2_g15_another_branch_raises_with_the_exact_message(target):
    git(target, "checkout", "-b", "feature")
    with pytest.raises(RuntimeError) as info:
        gitflow.ensure_on_main_clean(target)
    assert str(info.value) == (
        f"{target} is on feature, not main: finish it or run `deltactl abort --build b1` to return to main"
    )


def test_g2_g15_a_dirty_main_raises_with_the_exact_message(target):
    (target / "dirty.txt").write_text("x")
    with pytest.raises(RuntimeError) as info:
        gitflow.ensure_on_main_clean(target)
    assert str(info.value) == (
        f"{target} has uncommitted changes on main (or git status failed): commit or clean them first; "
        "a delta branch's work returns with `deltactl abort --build b1`"
    )


def test_g2_12_a_failed_git_status_is_not_clean(target):
    (target / ".git" / "index").write_bytes(b"not an index")
    probe = git(target, "status", "--porcelain", check=False)
    assert probe.returncode != 0 and probe.stdout == ""
    assert gitflow.is_clean(target) is False
    with pytest.raises(RuntimeError, match="uncommitted changes on main"):
        gitflow.ensure_on_main_clean(target)


# ---- G3 / (7) / G12 --------------------------------------------------------------------------


def test_g3_a_dirty_delta_branch_is_pinned_then_main_is_checked_out(target):
    branch = on_delta_branch(target, dirty=True)
    assert gitflow.abort_to_main(target) == branch
    assert branch_of(target) == "main"
    assert f"WIP: aborted {branch}" in log(target)
    assert git(target, "show", f"{branch}:wip.txt").stdout == "uncommitted\n"
    assert delta_branches(target) == [branch]


def test_g3_a_clean_delta_branch_makes_no_commit(target):
    branch = on_delta_branch(target)
    tip = head(target)
    assert gitflow.abort_to_main(target) == branch
    assert branch_of(target) == "main"
    assert git(target, "rev-parse", branch).stdout.strip() == tip
    assert "WIP" not in log(target)


def failing_git(monkeypatch, subcommand, reason="fatal: refused"):
    """`gitflow._git` as is, except that `<subcommand>` fails; returns every call made."""
    real = gitflow._git
    calls = []

    def fake(project_dir, args):
        calls.append(list(args))
        if args[0] == subcommand:
            return subprocess.CompletedProcess(args, 1, stdout="", stderr=reason)
        return real(project_dir, args)

    monkeypatch.setattr(gitflow, "_git", fake)
    return calls


@pytest.mark.parametrize("step", ["add", "commit"])
def test_g12_7_a_failed_wip_step_runs_no_checkout(target, monkeypatch, step):
    branch = on_delta_branch(target, dirty=True)
    tip = head(target)
    calls = failing_git(monkeypatch, step)
    with pytest.raises(RuntimeError, match=f"git {step} failed: fatal: refused"):
        gitflow.abort_to_main(target)
    assert ["checkout", "main"] not in calls
    assert branch_of(target) == branch
    assert head(target) == tip
    assert (target / "wip.txt").read_text() == "uncommitted\n"


# ---- G4 / (9) / G6 ----------------------------------------------------------------------------


async def test_g4_a_dirty_target_raises_before_any_branch(fw, target, rec):
    (target / "dirty.txt").write_text("x")
    with pytest.raises(RuntimeError, match="uncommitted changes on main"):
        await plan(["d.md"], fw)
    assert branch_of(target) == "main" and delta_branches(target) == []
    assert "plan" not in rec.keys()


async def test_g4_a_target_on_another_branch_raises_before_any_branch(fw, target, rec):
    git(target, "checkout", "-b", "feature")
    with pytest.raises(RuntimeError, match="is on feature, not main"):
        await plan(["d.md"], fw)
    assert branch_of(target) == "feature" and delta_branches(target) == []
    assert "plan" not in rec.keys()


async def test_g6_9_a_failing_preflight_leaves_main_clean_with_no_branch(fw, target, rec):
    rec.preflight_error = FrameworkUnavailable("no poetry")
    with pytest.raises(FrameworkUnavailable):
        await plan(["d.md"], fw)
    assert branch_of(target) == "main" and status(target) == "" and delta_branches(target) == []
    assert rec.calls == []


# ---- G5 / (20) / (21) / (22) ------------------------------------------------------------------


async def test_g5_two_directives_cut_one_branch_and_commit_each(fw, target, rec):
    assert await plan(["a.md", "b.md"], fw) == 0
    assert len(delta_branches(target)) == 1
    assert branch_of(target) == delta_branches(target)[0]
    assert [subject for subject, _ in plan_commits(target)] == ["plan: a", "plan: b"]
    assert rec.args("plan") == [
        ["--directive", "a.md", "--build", "b1"],
        ["--directive", "b.md", "--build", "b1"],
    ]


def write_golden(fw, *stems):
    for stem in stems:
        (fw / f"{stem}.golden.md").write_text("golden\n")


async def test_20_check_carry_runs_for_each_in_order_before_branch_and_planner(fw, target, rec, capsys):
    write_golden(fw, "a", "b")
    rec.probe = lambda: branch_of(target)
    rec.lines["check_carry"] = ["carry line one", "carry line two"]
    assert await plan(["a.md", "b.md"], fw) == 0
    assert rec.keys() == ["check_carry", "check_carry", "plan", "plan"]
    assert rec.args("check_carry") == [["--directive", "a.md"], ["--directive", "b.md"]]
    assert [branch for key, branch in rec.probed if key == "check_carry"] == ["main", "main"]
    assert all(branch.startswith("delta/") for key, branch in rec.probed if key == "plan")
    assert capsys.readouterr().out.count("carry line one") == 2


async def test_21_a_failing_carry_check_makes_no_branch_and_runs_no_planner(fw, target, rec, capsys):
    write_golden(fw, "a", "b")
    rec.codes["check_carry"] = [0, 1]
    assert await plan(["a.md", "b.md"], fw) == 1
    assert "[deltactl plan] carry check failed for b (exit 1): no branch made, no planner run" in (
        capsys.readouterr().out
    )
    assert "plan" not in rec.keys()
    assert branch_of(target) == "main" and status(target) == "" and delta_branches(target) == []


async def test_22_a_directive_without_a_golden_runs_no_check_and_is_planned(fw, target, rec, capsys):
    write_golden(fw, "b")
    assert await plan(["a.md", "b.md"], fw) == 0
    assert rec.args("check_carry") == [["--directive", "b.md"]]
    assert "[deltactl plan] carry check skipped for a: no golden sidecar" in capsys.readouterr().out
    assert [subject for subject, _ in plan_commits(target)] == ["plan: a", "plan: b"]


async def test_20_a_golden_beside_an_absolute_directive_is_found(fw, target, rec, tmp_path):
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "a.golden.md").write_text("g\n")
    directive = str(tmp_path / "elsewhere" / "a.md")
    assert await plan([directive], fw) == 0
    assert rec.args("check_carry") == [["--directive", directive]]


# ---- G7 / G8 / G16 / (10) ---------------------------------------------------------------------


async def test_g7_a_failing_first_plan_returns_its_code_with_no_commit_and_no_second_run(fw, target, rec):
    rec.codes["plan"] = [7]
    assert await plan(["a.md", "b.md"], fw) == 7
    assert len(rec.args("plan")) == 1
    assert plan_commits(target) == []


async def test_g8_a_failing_plan_commit_names_gits_stderr(fw, target, rec):
    hook(target, "pre-commit", "echo 'hook-said-no' >&2\nexit 1\n")
    with pytest.raises(RuntimeError) as info:
        await plan(["a.md"], fw)
    assert str(info.value) == f"git commit failed in {target}: hook-said-no"


def fail_workflows_git(monkeypatch, subcommand):
    real = workflows._git

    def fake(project_dir, args):
        if args[0] == subcommand:
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="fatal: refused")
        return real(project_dir, args)

    monkeypatch.setattr(workflows, "_git", fake)


async def test_g16_a_failing_add_names_the_step_and_the_build(fw, target, rec, monkeypatch):
    fail_workflows_git(monkeypatch, "add")
    with pytest.raises(RuntimeError) as info:
        await plan(["a.md"], fw)
    assert str(info.value) == f"git add -A failed in {target}: fatal: refused"


async def test_g16_a_failing_commit_names_the_step_and_the_build(fw, target, rec, monkeypatch):
    fail_workflows_git(monkeypatch, "commit")
    with pytest.raises(RuntimeError) as info:
        await plan(["a.md"], fw)
    assert str(info.value) == f"git commit failed in {target}: fatal: refused"


async def test_10_a_commit_reason_on_stdout_alone_reaches_the_error(fw, target, rec):
    rec.write_plan = False  # nothing to commit: git says so on stdout, stderr empty
    probe = git(target, "commit", "-m", "x", check=False)
    assert probe.stderr.strip() == "" and "nothing to commit" in probe.stdout
    with pytest.raises(RuntimeError, match="(?s)git commit failed in .*: .*nothing to commit"):
        await plan(["a.md"], fw)


def test_10_a_whitespace_only_stderr_gives_way_to_stdout():
    result = subprocess.CompletedProcess([], 1, stdout="nothing to commit\n", stderr="  \n")
    assert gitflow._reason(result) == "nothing to commit"
    assert gitflow._reason(subprocess.CompletedProcess([], 1, stdout="out", stderr="err")) == "err"


# ---- merge: G9 / G10 / G17 / (10) / (11) ------------------------------------------------------


def conflicting_branch(target):
    """`delta/x` and `main` both edit `f` after a shared base; leaves HEAD on `main`."""
    commit_file(target, "f", "base\n")
    git(target, "checkout", "-b", "delta/x")
    commit_file(target, "f", "branch side\n")
    git(target, "checkout", "main")
    return commit_file(target, "f", "main side\n")


def test_g9_a_checkout_that_would_overwrite_work_raises_and_stays_on_the_branch(target):
    commit_file(target, "f", "main\n")
    git(target, "checkout", "-b", "delta/x")
    commit_file(target, "f", "branch\n")
    (target / "f").write_text("uncommitted edit\n")
    with pytest.raises(RuntimeError, match="git checkout main failed"):
        gitflow.merge_to_main(target, "delta/x")
    assert branch_of(target) == "delta/x"


def test_g10_11_10_a_conflict_is_aborted_and_main_is_left_as_it_was(target):
    main_tip = conflicting_branch(target)
    branch_tip = git(target, "rev-parse", "delta/x").stdout.strip()
    with pytest.raises(RuntimeError) as info:
        gitflow.merge_to_main(target, "delta/x")
    message = str(info.value)
    assert "CONFLICT" in message and "f" in message and "the merge was aborted" in message
    assert branch_of(target) == "main" and head(target) == main_tip
    assert status(target) == ""
    assert git(target, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode != 0
    assert (target / "f").read_bytes() == b"main side\n"
    assert git(target, "rev-parse", "delta/x").stdout.strip() == branch_tip
    assert gitflow.ensure_on_main_clean(target) is None


def test_g17_a_conflict_message_names_the_branch_and_ends_with_the_abort_notice(target):
    conflicting_branch(target)
    with pytest.raises(RuntimeError) as info:
        gitflow.merge_to_main(target, "delta/x")
    message = str(info.value)
    assert message.startswith("git merge delta/x failed: ")
    assert message.endswith("; the merge was aborted, and main is unchanged")


def test_g17_an_unknown_branch_names_it_and_attempts_no_abort(target, monkeypatch):
    calls = []
    real = gitflow._git

    def spy(project_dir, args):
        calls.append(list(args))
        return real(project_dir, args)

    monkeypatch.setattr(gitflow, "_git", spy)
    with pytest.raises(RuntimeError) as info:
        gitflow.merge_to_main(target, "no-such")
    assert str(info.value).startswith("git merge no-such failed: ")
    assert "aborted" not in str(info.value)
    assert ["merge", "--abort"] not in calls


def test_g17_a_merge_that_cannot_be_aborted_says_main_is_mid_merge(target, monkeypatch):
    def fake(project_dir, args):
        if args[:1] == ["merge"] and "--abort" in args:
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="cannot abort")
        if args[:1] == ["merge"]:
            return subprocess.CompletedProcess(args, 1, stdout="CONFLICT in x", stderr="")
        if args[:1] == ["rev-parse"] and "MERGE_HEAD" in args:
            return subprocess.CompletedProcess(args, 0, stdout="abc\n", stderr="")
        return real(project_dir, args)

    real = gitflow._git
    monkeypatch.setattr(gitflow, "_git", fake)
    with pytest.raises(RuntimeError) as info:
        gitflow.merge_to_main(target, "delta/x")
    assert str(info.value) == (
        "git merge failed: CONFLICT in x; git merge --abort failed too, so main is mid-merge: "
        "cannot abort"
    )


def test_merge_to_main_fast_forwards_a_clean_branch(target):
    git(target, "checkout", "-b", "delta/x")
    tip = commit_file(target, "g", "g\n")
    gitflow.merge_to_main(target, "delta/x")
    assert branch_of(target) == "main" and head(target) == tip


# ---- scaffold commit tests (1)-(9) ------------------------------------------------------------


@pytest.fixture
def fresh(tmp_path):
    repo = init_repo((tmp_path / "fresh").resolve(), branch="master", commit=False)
    (repo / "app.py").write_text("print('hi')\n")
    return repo


def test_s1_creates_the_commit_on_a_fresh_repo(fresh):
    assert gitflow.scaffold_commit(fresh) is True
    assert gitflow.has_commits(fresh)
    assert git(fresh, "log", "-1", "--format=%s").stdout.strip() == "chore: initial project scaffold"
    assert git(fresh, "show", "--stat", "--format=", "HEAD").stdout.count("app.py") == 1


def test_s2_returns_false_on_a_repo_with_a_commit(target):
    before = snapshot(target)
    assert gitflow.scaffold_commit(target) is False
    assert snapshot(target) == before


def test_s3_a_master_default_is_renamed_to_main(fresh):
    assert git(fresh, "symbolic-ref", "--short", "HEAD").stdout.strip() == "master"
    gitflow.scaffold_commit(fresh)
    assert branch_of(fresh) == "main"


def test_s4_a_held_head_lock_fails_the_rename_with_no_commit(fresh):
    (fresh / ".git" / "HEAD.lock").write_text("")
    with pytest.raises(RuntimeError, match=f"git branch -M main failed in {fresh}: "):
        gitflow.scaffold_commit(fresh)
    assert not gitflow.has_commits(fresh)


def test_s4_a_held_index_lock_fails_the_add_with_no_commit(fresh):
    (fresh / ".git" / "index.lock").write_text("")
    with pytest.raises(RuntimeError, match=f"git add \\. failed in {fresh}: "):
        gitflow.scaffold_commit(fresh)
    assert not gitflow.has_commits(fresh)


def test_s4_g11_a_refusing_pre_commit_hook_names_its_reason(fresh):
    hook(fresh, "pre-commit", "echo scaffold-refused >&2\nexit 1\n")
    with pytest.raises(RuntimeError) as info:
        gitflow.scaffold_commit(fresh)
    assert str(info.value) == f"git commit failed in {fresh}: scaffold-refused"
    assert not gitflow.has_commits(fresh)


def test_s5_leaves_the_repo_clean_on_main(fresh):
    gitflow.scaffold_commit(fresh)
    assert status(fresh) == "" and branch_of(fresh) == "main"
    assert gitflow.ensure_on_main_clean(fresh) is None


async def test_s6_init_on_a_target_with_no_git_makes_no_commit(fw, rec):
    (fw / "data" / "b1").mkdir(parents=True)
    assert await workflows.cmd_init("b1", fw) == 0
    assert not (fw / "data" / "b1" / ".git").exists()


@pytest.mark.parametrize("compose, installer", [(True, "host_install"), (False, "venv_install")])
async def test_s7_a_failed_install_leaves_the_scaffold_commit_on_main(fw, rec, compose, installer):
    target = fw / "data" / "b1"

    def made(root, args):
        init_repo(target, branch="master", commit=False)
        (target / "app.py").write_text("x\n")
        if compose:
            (target / "docker-compose.yml").write_text("services: {}\n")

    rec.on_run["init"] = made
    rec.install_code = 6
    assert await workflows.cmd_init("b1", fw) == 6
    assert rec.installs == [(installer, True)]  # the commit existed when the install ran
    assert branch_of(target) == "main" and gitflow.has_commits(target)
    assert git(target, "log", "-1", "--format=%s").stdout.strip() == "chore: initial project scaffold"


async def test_s7_the_seeded_env_is_never_committed_by_init(fw, rec):
    target = fw / "data" / "b1"
    def made(root, args):
        init_repo(target, branch="master", commit=False)
        (target / "app.py").write_text("x\n")

    rec.on_run["init"] = made
    assert await workflows.cmd_init("b1", fw) == 0
    assert (target / ".env").is_file()
    assert ".env" not in git(target, "ls-files").stdout.split()


def test_s8_the_env_is_never_tracked_whatever_the_gitignore_says(fresh):
    (fresh / ".env").write_text("SECRET=1\n")
    (fresh / ".gitignore").write_text("*.log\n")
    gitflow.scaffold_commit(fresh)
    assert ".env" not in git(fresh, "ls-files").stdout.split()
    assert status(fresh) == ""
    branch = gitflow.create_delta_branch(fresh, "b1")
    (fresh / "wip.txt").write_text("w\n")
    gitflow.abort_to_main(fresh)
    assert ".env" not in git(fresh, "ls-tree", "-r", "--name-only", branch).stdout.split()
    assert "wip.txt" in git(fresh, "ls-tree", "-r", "--name-only", branch).stdout.split()


@pytest.mark.parametrize("existing", ["a\nb\n", "a\nb"])
def test_s8_existing_exclude_lines_are_kept_with_the_env_on_its_own_line(fresh, existing):
    exclude = fresh / ".git" / "info" / "exclude"
    exclude.write_text(existing)
    gitflow.exclude_seeded_env(fresh)
    assert exclude.read_text() == "a\nb\n/.env\n"
    gitflow.exclude_seeded_env(fresh)
    assert exclude.read_text() == "a\nb\n/.env\n"  # already there: nothing written


def test_s8_no_exclude_file_is_created_holding_exactly_the_env(fresh):
    info = fresh / ".git" / "info"
    for entry in info.iterdir():
        entry.unlink()
    info.rmdir()
    gitflow.exclude_seeded_env(fresh)
    assert (info / "exclude").read_text() == "/.env\n"


def test_s9_no_repository_raises_and_writes_nothing(tmp_path):
    plain = (tmp_path / "plain").resolve()
    plain.mkdir()
    with pytest.raises(RuntimeError) as info:
        gitflow.exclude_seeded_env(plain)
    assert str(info.value).startswith("git rev-parse --git-path info/exclude failed in ")
    assert list(plain.iterdir()) == []


# ---- (1)-(8): the repository is the target's own ---------------------------------------------


@pytest.fixture
def rooted(fw):
    """A framework root that is a repository on a branch with an uncommitted edit, and `data/x`
    holding no `.git`."""
    init_repo(fw)
    git(fw, "checkout", "-b", "feature")
    (fw / "README.md").write_text("edited\n")
    (fw / "data" / "x").mkdir(parents=True)
    (fw / "data" / "x" / "f.txt").write_text("f\n")
    return fw


def test_1_a_directory_with_no_git_is_refused_by_each_operation_and_the_root_is_untouched(rooted):
    child = rooted / "data" / "x"
    before = snapshot(rooted)
    operations = [
        gitflow.ensure_on_main_clean,
        gitflow.scaffold_commit,
        gitflow.abort_to_main,
        lambda path: gitflow.merge_to_main(path, "feature"),
        lambda path: gitflow.require_delta_branch(path, "finish"),
    ]
    for operation in operations:
        with pytest.raises(RuntimeError, match="not its own git repository"):
            operation(child)
    assert snapshot(rooted) == before


@pytest.mark.parametrize("on_main", [False, True])
def test_2_abort_and_finish_exit_2_there_and_leave_the_root_unchanged(rooted, capsys, on_main):
    if on_main:
        git(rooted, "stash")
        git(rooted, "checkout", "main")
    before = snapshot(rooted)
    for command in ("abort", "finish"):
        assert cli.main(["--framework-root", str(rooted), command, "--build", "x"]) == 2
        assert "not its own git repository" in capsys.readouterr().err
    assert snapshot(rooted) == before


def test_3_a_nested_repository_is_its_own_and_abort_acts_on_it_alone(fw):
    outer = init_repo(fw)
    (fw / ".gitignore").write_text("data/\n")
    git(outer, "add", "-A")
    git(outer, "commit", "-m", "ignore data")
    inner = init_repo(fw / "data" / "x")
    branch = on_delta_branch(inner, dirty=True)
    outer_before = snapshot(outer)
    assert gitflow.abort_to_main(inner) == branch
    assert branch_of(inner) == "main" and snapshot(outer) == outer_before


def test_4_a_branch_named_delta_blocks_the_new_branch_and_head_stays_on_main(target):
    git(target, "branch", "delta")
    with pytest.raises(RuntimeError, match="git checkout -b delta/"):
        gitflow.create_delta_branch(target, "b1")
    assert branch_of(target) == "main"


def test_5_abort_in_a_repository_with_no_main_raises_and_stays_on_the_branch(tmp_path):
    repo = init_repo((tmp_path / "trunk").resolve(), branch="trunk")
    branch = on_delta_branch(repo)
    with pytest.raises(RuntimeError, match="git checkout main failed"):
        gitflow.abort_to_main(repo)
    assert branch_of(repo) == branch


@pytest.mark.parametrize("case", ["main-dirty", "main-clean", "other-dirty"])
def test_6_abort_off_a_delta_branch_raises_naming_it_and_changes_nothing(target, case):
    if case == "other-dirty":
        git(target, "checkout", "-b", "other")
        expected = "other"
    else:
        expected = "main"
    if case != "main-clean":
        (target / "dirty.txt").write_text("x")
    before = snapshot(target)
    with pytest.raises(ValueError) as info:
        gitflow.abort_to_main(target)
    assert str(info.value) == f"abort acts on a delta branch only: {expected}"
    assert snapshot(target) == before


def test_6_the_abort_command_on_a_dirty_main_exits_2_and_commits_nothing(fw, target, capsys):
    (target / "dirty.txt").write_text("x")
    before = snapshot(target)
    assert cli.main(["--framework-root", str(fw), "abort", "--build", "b1"]) == 2
    assert "abort acts on a delta branch only: main" in capsys.readouterr().err
    assert snapshot(target) == before


@pytest.mark.parametrize("case", ["main", "other"])
def test_8_and_g13_finish_off_a_delta_branch_exits_2_and_changes_nothing(fw, target, capsys, case):
    if case == "other":
        git(target, "checkout", "-b", "other")
        commit_file(target, "o.txt", "o\n")
    before = snapshot(target)
    main_tip = git(target, "rev-parse", "main").stdout
    assert cli.main(["--framework-root", str(fw), "finish", "--build", "b1"]) == 2
    assert f"finish acts on a delta branch only: {case if case == 'main' else 'other'}" in (
        capsys.readouterr().err
    )
    assert snapshot(target) == before
    assert git(target, "rev-parse", "main").stdout == main_tip


def test_abort_command_reports_the_branch_and_returns_to_main(fw, target, capsys):
    branch = on_delta_branch(target, dirty=True)
    assert cli.main(["--framework-root", str(fw), "abort", "--build", "b1"]) == 0
    assert capsys.readouterr().out == f"aborted {branch} — WIP pinned (if any); now on main\n"
    assert branch_of(target) == "main"


def test_finish_command_merges_the_delta_branch_into_main(fw, target, capsys):
    branch = gitflow.create_delta_branch(target, "b1")
    tip = commit_file(target, "m.txt", "m\n")
    assert cli.main(["--framework-root", str(fw), "finish", "--build", "b1"]) == 0
    out = capsys.readouterr().out
    assert branch in out and "main" in out
    assert branch_of(target) == "main" and head(target) == tip


# ---- (13)-(19): the Source-Commit trailer -----------------------------------------------------


async def test_13_a_satellite_commit_carries_the_satellites_head_for_each_directive(fw, target, rec, tmp_path):
    sat = make_satellite(tmp_path, "a", "b")
    record_satellite(target, sat)
    (sat / "elsewhere.txt").write_text("uncommitted\n")
    sat_head = head(sat)
    directives = [str(sat / "a.md"), str(sat / "b.md")]
    assert await plan(directives, fw) == 0
    assert plan_commits(target) == [
        ("plan: a", f"Source-Commit: {sat_head}"),
        ("plan: b", f"Source-Commit: {sat_head}"),
    ]
    assert rec.args("plan") == [
        ["--directive", directives[0], "--build", "b1"],
        ["--directive", directives[1], "--build", "b1"],
    ]


async def test_14_a_directive_outside_its_satellite_is_planned_with_no_trailer(fw, target, rec, tmp_path):
    sat = make_satellite(tmp_path, "a")
    record_satellite(target, sat)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "d.md").write_text("d\n")
    assert await plan([str(outside / "d.md")], fw) == 0
    assert plan_commits(target) == [("plan: d", "")]


async def test_14_a_factory_build_whose_root_is_no_repository_is_planned_with_no_trailer(fw, target, rec):
    assert await plan(["d.md"], fw) == 0
    assert plan_commits(target) == [("plan: d", "")]


async def test_14_a_directive_outside_the_framework_root_is_planned_with_no_trailer(fw, target, rec, tmp_path):
    make_root_repo(fw)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "d.md").write_text("d\n")
    assert await plan([str(outside / "d.md")], fw) == 0
    assert plan_commits(target) == [("plan: d", "")]


async def test_15_a_relative_directive_is_located_against_the_root_not_the_cwd(fw, target, rec, tmp_path):
    make_root_repo(fw, "d")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.chdir(elsewhere)
    assert await plan(["d.md"], fw) == 0
    assert plan_commits(target) == [("plan: d", f"Source-Commit: {head(fw)}")]


async def test_17_a_new_source_commit_during_the_plan_records_no_trailer_for_that_plan(
    fw, target, rec, tmp_path, capsys
):
    sat = make_satellite(tmp_path, "a", "b")
    record_satellite(target, sat)
    first = head(sat)
    rec.on_run["plan"] = lambda root, args: (
        commit_file(sat, "new.txt", "n\n") if args[1].endswith("a.md") else None
    )
    assert await plan([str(sat / "a.md"), str(sat / "b.md")], fw) == 0
    assert plan_commits(target) == [("plan: a", ""), ("plan: b", f"Source-Commit: {head(sat)}")]
    assert head(sat) != first
    out = capsys.readouterr().out
    assert f"{sat} changed during the plan of a ({first[:7]} -> {head(sat)[:7]}): no Source-Commit recorded" in out


async def test_17_an_uncommitted_edit_to_the_contract_during_the_plan_records_no_trailer(
    fw, target, rec, tmp_path, capsys
):
    sat = make_satellite(tmp_path, "a", "b")
    record_satellite(target, sat)
    sat_head = head(sat)
    rec.on_run["plan"] = lambda root, args: (
        (sat / "a.contract.md").write_text("edited\n") if args[1].endswith("a.md") else None
    )
    assert await plan([str(sat / "a.md"), str(sat / "b.md")], fw) == 0
    assert plan_commits(target) == [("plan: a", ""), ("plan: b", f"Source-Commit: {sat_head}")]
    assert f"changed during the plan of a ({sat_head[:7]} -> uncommitted changes)" in capsys.readouterr().out


async def test_18_a_factory_build_records_the_roots_head_with_an_uncommitted_file_elsewhere(fw, target, rec):
    make_root_repo(fw, "d")
    (fw / "elsewhere.txt").write_text("u\n")
    assert await plan(["d.md"], fw) == 0
    assert plan_commits(target) == [("plan: d", f"Source-Commit: {head(fw)}")]


def assert_refused_clean(fw, target, rec):
    assert rec.calls == []
    assert branch_of(target) == "main" and status(target) == "" and delta_branches(target) == []


def edit_front_door(root):
    (root / "b.md").write_text("modified\n")


def stage_contract(root):
    (root / "b.contract.md").write_text("staged\n")
    git(root, "add", "b.contract.md")


def untrack_golden(root):
    git(root, "rm", "--cached", "-q", "b.golden.md")
    git(root, "commit", "-m", "drop golden from HEAD")


def delete_golden(root):
    (root / "b.golden.md").unlink()


@pytest.mark.parametrize(
    "mutate, named",
    [
        (edit_front_door, "b.md"),
        (stage_contract, "b.contract.md"),
        (untrack_golden, "b.golden.md"),
        (delete_golden, "b.golden.md"),
    ],
)
@pytest.mark.parametrize("kind", ["satellite", "factory"])
async def test_16_19_a_dirty_file_of_the_second_directive_refuses_the_batch(
    fw, target, rec, tmp_path, kind, mutate, named
):
    if kind == "satellite":
        source = make_satellite(tmp_path, "a", "b")
        record_satellite(target, source)
        directives = [str(source / "a.md"), str(source / "b.md")]
    else:
        source = make_root_repo(fw, "a", "b")
        directives = ["a.md", "b.md"]
    mutate(source)
    with pytest.raises(RuntimeError) as info:
        await plan(directives, fw)
    assert named in str(info.value) and str(info.value).endswith("commit it before planning")
    assert_refused_clean(fw, target, rec)


async def test_16_an_untracked_golden_refuses_the_batch(fw, target, rec, tmp_path):
    sat = make_satellite(tmp_path, "a", "b")
    record_satellite(target, sat)
    (sat / "b.golden.md").unlink()
    git(sat, "commit", "-am", "drop golden")
    (sat / "b.golden.md").write_text("untracked\n")
    with pytest.raises(RuntimeError, match=r"\?\? b\.golden\.md.*commit it before planning"):
        await plan([str(sat / "a.md"), str(sat / "b.md")], fw)
    assert_refused_clean(fw, target, rec)


async def test_16_a_front_door_in_neither_tree_nor_head_names_head_holds_no_front_door(
    fw, target, rec, tmp_path
):
    sat = make_satellite(tmp_path, "a")
    record_satellite(target, sat)
    with pytest.raises(RuntimeError) as info:
        await plan([str(sat / "a.md"), str(sat / "b.md")], fw)
    assert "HEAD holds no b.md" in str(info.value)
    assert str(info.value).endswith("commit it before planning")
    assert_refused_clean(fw, target, rec)


async def test_16_a_golden_in_neither_tree_nor_head_is_planned(fw, target, rec, tmp_path):
    sat = make_satellite(tmp_path, "a", "b")
    record_satellite(target, sat)
    (sat / "b.golden.md").unlink()
    git(sat, "commit", "-am", "no golden for b")
    sat_head = head(sat)
    assert await plan([str(sat / "a.md"), str(sat / "b.md")], fw) == 0
    assert plan_commits(target) == [
        ("plan: a", f"Source-Commit: {sat_head}"),
        ("plan: b", f"Source-Commit: {sat_head}"),
    ]


async def test_16_a_source_with_no_commit_is_refused_naming_it(fw, target, rec, tmp_path):
    sat = init_repo((tmp_path / "sat").resolve(), commit=False)
    record_satellite(target, sat)
    with pytest.raises(RuntimeError) as info:
        await plan([str(sat / "a.md")], fw)
    assert "git found no commit there" in str(info.value)
    assert str(info.value).endswith("commit it before planning")
    assert_refused_clean(fw, target, rec)


async def test_19_a_directive_under_an_ignored_path_of_the_root_is_refused(fw, target, rec):
    make_root_repo(fw, "d")
    (fw / "ignored").mkdir()
    (fw / "ignored" / "x.md").write_text("x\n")
    with pytest.raises(RuntimeError, match=r"ignored/x\.md.*commit it before planning"):
        await plan(["ignored/x.md"], fw)
    assert_refused_clean(fw, target, rec)


# ---- (23) / (25) / (26): the helpers ----------------------------------------------------------


def test_23_a_pre_record_console_build_is_planned_from_the_console_checkout(
    fw, tmp_path, monkeypatch
):
    make_root_repo(fw)
    console = make_satellite(tmp_path, "d")
    monkeypatch.setattr("delta_console.build_records.console_root", lambda: console)
    build = init_repo(fw / "data" / "legacy")
    (build / "blueprints" / "personas").mkdir(parents=True)
    commit_file(build, "blueprints/personas/CONSOLE_ARCHITECT.md", "persona\n")
    found = gitflow.planned_source(fw, build, str(console / "d.md"))
    assert found == (console, ["d.md", "d.contract.md", "d.golden.md"])
    assert found[0] != fw


def test_25_a_git_file_makes_the_root_the_source(tmp_path):
    root = (tmp_path / "r").resolve()
    (root / "data" / "b").mkdir(parents=True)
    (root / ".git").write_text("gitdir: elsewhere\n")
    assert gitflow.planned_source(root, root / "data" / "b", "d.md") == (
        root,
        ["d.md", "d.contract.md", "d.golden.md"],
    )


def test_planned_source_keeps_a_directive_subdirectory_in_each_path(tmp_path):
    root = (tmp_path / "r").resolve()
    (root / ".git").mkdir(parents=True)
    found = gitflow.planned_source(root, root / "data" / "b", "dir/d.md")
    assert found == (root, ["dir/d.md", "dir/d.contract.md", "dir/d.golden.md"])


def test_26_a_directory_that_is_no_repository_has_no_source_commit(tmp_path):
    plain = (tmp_path / "plain").resolve()
    plain.mkdir()
    assert git(plain, "status", "--porcelain", check=False).returncode != 0
    assert gitflow.source_commit(plain, ["d.md"]) is None
    assert gitflow.source_has_commit(plain) is False


def test_source_commit_is_the_head_of_a_clean_committed_front_door(tmp_path):
    sat = make_satellite(tmp_path, "d")
    assert gitflow.source_commit(sat, ["d.md", "d.contract.md", "d.golden.md"]) == head(sat)
    assert gitflow.source_has_commit(sat) is True


# ---- (24): only `run` takes its build from the session ----------------------------------------


@pytest.mark.parametrize("argv", [["plan", "--directive", "d"], ["abort"], ["finish"]])
def test_24_no_build_exits_2_naming_it_even_with_a_session_and_runs_no_handler(
    fw, target, monkeypatch, capsys, argv
):
    update_session(project="b1")

    def unreachable(*args, **kwargs):
        raise AssertionError("a handler ran")

    for name in ("cmd_plan", "abort_to_main", "merge_to_main", "require_delta_branch"):
        monkeypatch.setattr(core, name, unreachable)
    assert cli.main(["--framework-root", str(fw), *argv]) == 2
    assert "--build <name> is required" in capsys.readouterr().err


def test_a_bare_build_flag_on_run_stays_an_argparse_error(fw, capsys):
    with pytest.raises(SystemExit) as info:
        cli.parse_arguments(["--framework-root", str(fw), "run", "--build"])
    assert info.value.code == 2


# ---- G14 / [Workflows] 9 / [Session] 3 --------------------------------------------------------


@pytest.fixture
def run_root(fw):
    (fw / "data" / "b1").mkdir(parents=True)
    return fw


def test_g14_run_resolves_the_build_from_the_session_when_omitted(run_root, rec):
    update_session(project="b1", thread="t-1")
    assert cli.main(["--framework-root", str(run_root), "run"]) == 0
    assert rec.args("foreman") == [["--thread", "t-1", "--build", "b1"]]


def test_g14_a_given_build_wins_over_the_session(run_root, rec):
    (run_root / "data" / "other").mkdir()
    update_session(project="other", thread="t-1")
    assert cli.main(["--framework-root", str(run_root), "run", "--build", "b1"]) == 0
    assert rec.args("foreman") == [["--thread", "t-1", "--build", "b1"]]


def test_g14_neither_a_build_nor_a_session_raises(run_root, rec, capsys):
    assert cli.main(["--framework-root", str(run_root), "run", "--thread", "t"]) == 2
    assert "no project" in capsys.readouterr().err
    assert rec.calls == []


async def test_w9_an_empty_session_names_the_project_before_the_thread(run_root, rec):
    with pytest.raises(ValueError, match="^no project$"):
        await workflows.cmd_run(None, None, run_root)
    assert rec.calls == []


async def test_w9_a_project_given_and_no_thread_keeps_the_full_thread_message(run_root, rec):
    with pytest.raises(ValueError) as info:
        await workflows.cmd_run("b1", None, run_root)
    assert str(info.value) == "no thread — run `deltactl plan` first or pass --thread"


async def test_w9_an_empty_project_and_an_empty_thread_each_resolve_from_the_session(run_root, rec):
    update_session(project="b1", thread="t-9")
    assert await workflows.cmd_run("", "", run_root) == 0
    assert rec.args("foreman") == [["--thread", "t-9", "--build", "b1"]]


@pytest.mark.parametrize("content", ["[]", "null", "42", '"s"'])
def test_session_3_run_over_a_session_that_is_not_an_object_exits_2_naming_the_project(
    run_root, rec, capsys, tmp_path, content
):
    (tmp_path / ".delta").mkdir()
    (tmp_path / ".delta" / "session.json").write_text(content)
    assert json.loads(content) != {}
    assert cli.main(["--framework-root", str(run_root), "run"]) == 2
    assert "no project" in capsys.readouterr().err
    assert rec.calls == []
