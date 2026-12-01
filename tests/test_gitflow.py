"""The target's git branch lifecycle and the multi-directive plan (DeltaConsoleCore §4.5).

Every repository here is a real, synthetic one under `tmp_path`, driven through the real `git`.
Every factory boundary (`preflight_flag`, `run_script`, the installers) is a stub, and any child
other than `git` fails the test at once.
"""

import asyncio
import os
import stat
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from delta_console import build_records, cli, gitflow, workflows
from delta_console.cli import main
from delta_console.commands import core
from delta_console.framework import FrameworkUnavailable
from delta_console.gitflow import (
    SCAFFOLD_COMMIT_SUBJECT,
    abort_to_main,
    create_delta_branch,
    delta_branch_name,
    ensure_on_main_clean,
    has_commits,
    is_clean,
    merge_to_main,
    scaffold_commit,
)
from delta_console.session import save_session
from delta_console.workflows import cmd_init, cmd_plan, cmd_run, planned_source
from tests.gitrepo import branch_of, commit_file, git, head, init_repo, log, snapshot, status

NAME = "b1"
_REAL_RUN = subprocess.run


# --------------------------------------------------------------------------------------------
# Isolation
# --------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def only_git(monkeypatch):
    """`git` runs for real; any other child (`poetry`, `docker`, `claude`) fails at once."""

    def run(argv, *args, **kwargs):
        if not argv or argv[0] != "git":
            raise AssertionError(f"subprocess.run reached a non-git child: {argv!r}")
        return _REAL_RUN(argv, *args, **kwargs)

    async def refuse_spawn(*args, **kwargs):
        raise AssertionError(f"create_subprocess_exec reached: {args!r}")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse_spawn)


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    """The host's git config is unread (conftest), so each commit's identity comes from here."""
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Suite Operator")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "suite@example.invalid")


@pytest.fixture(autouse=True)
def cwd(tmp_path, monkeypatch):
    """The operator's cwd: holds the session file, and is neither the root nor a source."""
    path = tmp_path / "operator-cwd"
    path.mkdir()
    monkeypatch.chdir(path)
    return path


@pytest.fixture(autouse=True)
def no_reporter(monkeypatch):
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)


@pytest.fixture
def core_only(monkeypatch):
    """`main` discovers `delta_console.commands.core` and nothing else."""

    def discover_core(registry, package=None):
        core.register(registry)
        return ["core"]

    monkeypatch.setattr(cli, "discover_commands", discover_core)


# --------------------------------------------------------------------------------------------
# Repositories
# --------------------------------------------------------------------------------------------


@pytest.fixture
def root(tmp_path):
    """A framework root holding `data/`; not a git repository unless a test makes it one."""
    path = tmp_path / "fw-root"
    (path / "data").mkdir(parents=True)
    return path.resolve()


def make_root_repo(root: Path) -> Path:
    """Make the framework root its own repository, ignoring `data/`."""
    init_repo(root, commit=False)
    commit_file(root, ".gitignore", "data/\n", "root base")
    return root


@pytest.fixture
def target(root):
    """The build `data/b1`: its own repository on a clean `main`."""
    return init_repo(root / "data" / NAME)


def delta_branches(path: Path) -> list[str]:
    out = git(path, "branch", "--list", "delta/*", "--format=%(refname:short)").stdout
    return out.split()


def has_merge_head(path: Path) -> bool:
    return git(path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0


def plan_messages(path: Path) -> list[str]:
    """The full message of each commit on the checked-out branch past `main`, oldest first."""
    shas = git(path, "rev-list", "--reverse", "main..HEAD").stdout.split()
    return [git(path, "log", "-1", "--format=%B", sha).stdout.rstrip("\n") for sha in shas]


def write_directive(repo: Path, rel: str, *, golden: bool = True) -> None:
    """Write `<rel>.md`, `<rel>.contract.md` and (with `golden`) `<rel>.golden.md` under `repo`."""
    suffixes = (".md", ".contract.md", ".golden.md") if golden else (".md", ".contract.md")
    for suffix in suffixes:
        path = repo / f"{rel}{suffix}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{rel}{suffix} text\n")


def commit_directive(repo: Path, rel: str, *, golden: bool = True) -> str:
    write_directive(repo, rel, golden=golden)
    git(repo, "add", "-A")
    git(repo, "commit", "-m", f"directive {rel}")
    return head(repo)


def failing_pre_commit(repo: Path, text: str) -> None:
    """A `pre-commit` hook that prints `text` on stderr and refuses the commit."""
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(f"#!/bin/sh\necho '{text}' >&2\nexit 1\n")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def satellite_build(root: Path, satellite: Path) -> Path:
    """`data/b1` as a satellite build: its committed `.ai/source_root` names `satellite`."""
    target = init_repo(root / "data" / NAME)
    commit_file(target, ".ai/source_root", f"{satellite}\n", "record the source")
    return target


class GitRecorder:
    """Wraps `gitflow._git`, recording each argv it is given."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self._real = gitflow._git

    def __call__(self, project_dir, args):
        self.calls.append(list(args))
        return self._real(project_dir, args)


# --------------------------------------------------------------------------------------------
# The factory's stand-in for plan
# --------------------------------------------------------------------------------------------


class Factory:
    """Stub `preflight_flag` and `run_script`: a `plan` writes a milestone into the target."""

    def __init__(self, target: Path) -> None:
        self.target = target
        self.events: list[tuple] = []
        self.preflight_error: Exception | None = None
        self.carry_rc: dict[str, int] = {}
        self.carry_lines: dict[str, list[str]] = {}
        self.plan_rc: dict[str, int] = {}
        self.during_plan: dict[str, object] = {}

    def preflight_flag(self, root, key):
        self.events.append(("preflight_flag", key))
        if self.preflight_error is not None:
            raise self.preflight_error
        return "--build"

    async def run_script(self, root, key, script_args, on_line):
        self.events.append((key, list(script_args)))
        directive = script_args[1]
        if key == "check_carry":
            for line in self.carry_lines.get(directive, []):
                on_line(line)
            return self.carry_rc.get(directive, 0)
        if key != "plan":
            raise AssertionError(f"unexpected factory script {key}")
        hook = self.during_plan.get(directive)
        if hook is not None:
            hook()
        rc = self.plan_rc.get(directive, 0)
        if rc == 0:
            stem = Path(directive).stem
            milestone = self.target / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md"
            milestone.parent.mkdir(parents=True, exist_ok=True)
            milestone.write_text(f"plan of {stem}\n")
            on_line(f"Thread: thread-{stem}")
        return rc

    def keys(self) -> list[str]:
        return [event[0] for event in self.events]

    def planned(self) -> list[list[str]]:
        return [event[1] for event in self.events if event[0] == "plan"]


@pytest.fixture
def factory(root, monkeypatch):
    f = Factory(root / "data" / NAME)
    monkeypatch.setattr(workflows, "preflight_flag", f.preflight_flag)
    monkeypatch.setattr(workflows, "run_script", f.run_script)
    real_create = gitflow.create_delta_branch

    def recording_create(project_dir, project, **kwargs):
        f.events.append(("create_delta_branch", project))
        return real_create(project_dir, project, **kwargs)

    monkeypatch.setattr(workflows, "create_delta_branch", recording_create)
    return f


def assert_untouched_main(target: Path) -> None:
    assert branch_of(target) == "main"
    assert status(target) == ""
    assert delta_branches(target) == []


# --------------------------------------------------------------------------------------------
# §7.1 [Gitflow] G1–G14
# --------------------------------------------------------------------------------------------


def test_g1_delta_branch_name_is_deterministic():
    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert delta_branch_name("p", now=fixed) == "delta/20260102-030405-p"
    assert delta_branch_name("p", now=fixed) == delta_branch_name("p", now=fixed)
    east = fixed.astimezone(timezone(timedelta(hours=5)))
    assert delta_branch_name("p", now=east) == "delta/20260102-030405-p"


@pytest.mark.parametrize("state", ["other-branch", "dirty", "status-fails"])
def test_g2_ensure_on_main_clean_raises(target, state):
    if state == "other-branch":
        git(target, "checkout", "-b", "feature")
    elif state == "dirty":
        (target / "stray.txt").write_text("stray\n")
    else:
        (target / ".git" / "index").write_bytes(b"not an index")
    with pytest.raises(RuntimeError):
        ensure_on_main_clean(target)


def test_g2_ensure_on_main_clean_passes_on_clean_main(target):
    ensure_on_main_clean(target)


def test_g3_abort_pins_dirty_work_and_returns_to_main(target):
    git(target, "checkout", "-b", "delta/20260101-000000-b1")
    (target / "work.txt").write_text("unfinished\n")
    assert abort_to_main(target) == "delta/20260101-000000-b1"
    assert branch_of(target) == "main"
    assert status(target) == ""
    subject = git(target, "log", "-1", "--format=%s", "delta/20260101-000000-b1").stdout.strip()
    assert subject == "WIP: aborted delta/20260101-000000-b1"
    shown = git(target, "show", "delta/20260101-000000-b1:work.txt").stdout
    assert shown == "unfinished\n"


@pytest.mark.parametrize("state", ["dirty", "other-branch"])
async def test_g4_plan_refuses_before_any_branch(root, target, factory, state):
    if state == "dirty":
        (target / "stray.txt").write_text("stray\n")
        expected_branch = "main"
    else:
        git(target, "checkout", "-b", "feature")
        expected_branch = "feature"
    with pytest.raises(RuntimeError):
        await cmd_plan(["d1.md"], NAME, root)
    assert branch_of(target) == expected_branch
    assert delta_branches(target) == []
    assert factory.keys() == ["preflight_flag"]


async def test_g5_plan_two_directives_one_branch_one_commit_each(root, target, factory):
    assert await cmd_plan(["dirs/d1.md", "d2.md"], NAME, root) == 0
    assert len(delta_branches(target)) == 1
    assert branch_of(target) == delta_branches(target)[0]
    assert plan_messages(target) == ["plan: d1", "plan: d2"]
    assert factory.planned() == [
        ["--directive", "dirs/d1.md", "--build", NAME],
        ["--directive", "d2.md", "--build", NAME],
    ]


async def test_g6_plan_preflight_failure_leaves_main_with_no_branch(root, target, factory):
    factory.preflight_error = FrameworkUnavailable("plan.py --help exited 1")
    with pytest.raises(FrameworkUnavailable):
        await cmd_plan(["d1.md"], NAME, root)
    assert branch_of(target) == "main"
    assert delta_branches(target) == []


async def test_g7_failing_plan_script_returns_its_code_with_no_commit(root, target, factory):
    factory.plan_rc["d1.md"] = 3
    assert await cmd_plan(["d1.md", "d2.md"], NAME, root) == 3
    assert "plan:" not in log(target)
    assert factory.planned() == [["--directive", "d1.md", "--build", NAME]]


async def test_g8_failing_plan_commit_raises_naming_git_stderr(root, target, factory):
    failing_pre_commit(target, "hook refused the plan commit")
    with pytest.raises(RuntimeError, match="hook refused the plan commit"):
        await cmd_plan(["d1.md"], NAME, root)


def test_g9_merge_with_a_blocked_checkout_raises_and_stays_on_the_branch(target):
    git(target, "checkout", "-b", "delta/x")
    git(target, "checkout", "main")
    commit_file(target, "blocker.txt", "main's\n")
    git(target, "checkout", "delta/x")
    (target / "blocker.txt").write_text("the branch's untracked file\n")
    with pytest.raises(RuntimeError, match="git checkout main failed"):
        merge_to_main(target, "delta/x")
    assert branch_of(target) == "delta/x"
    assert "merge" not in log(target).lower()


def conflicted(target: Path) -> tuple[str, str]:
    """`main` and `delta/x` each change `shared.txt`; return their commits. HEAD on the branch."""
    commit_file(target, "shared.txt", "base\n")
    git(target, "checkout", "-b", "delta/x")
    branch_sha = commit_file(target, "shared.txt", "branch's line\n")
    git(target, "checkout", "main")
    main_sha = commit_file(target, "shared.txt", "main's line\n")
    git(target, "checkout", "delta/x")
    return main_sha, branch_sha


def test_g10_conflicting_merge_is_aborted_before_the_raise(target):
    main_sha, branch_sha = conflicted(target)
    with pytest.raises(RuntimeError) as exc:
        merge_to_main(target, "delta/x")
    assert "CONFLICT" in str(exc.value)
    assert "the merge was aborted" in str(exc.value)
    assert branch_of(target) == "main"
    assert head(target) == main_sha
    assert status(target) == ""
    assert not has_merge_head(target)
    assert git(target, "rev-parse", "delta/x").stdout.strip() == branch_sha


@pytest.mark.parametrize("lock,step", [("HEAD.lock", "git branch -M main"), ("index.lock", "git add .")])
def test_g11_scaffold_commit_failed_step_raises_with_no_commit(tmp_path, lock, step):
    repo = init_repo(tmp_path / "scaffolded", branch="master", commit=False)
    (repo / "app.py").write_text("print('app')\n")
    (repo / ".git" / lock).write_text("")
    with pytest.raises(RuntimeError, match=f"^{step} failed in "):
        scaffold_commit(repo)
    assert not has_commits(repo)


def test_g11_scaffold_commit_success_leaves_clean_main(tmp_path):
    repo = init_repo(tmp_path / "scaffolded", commit=False)
    (repo / "app.py").write_text("print('app')\n")
    assert scaffold_commit(repo) is True
    assert branch_of(repo) == "main"
    assert status(repo) == ""


@pytest.mark.parametrize("step", ["add", "commit"])
def test_g12_abort_stops_on_a_failed_wip_step(target, step):
    git(target, "checkout", "-b", "delta/x")
    (target / "work.txt").write_text("unfinished\n")
    if step == "add":
        (target / ".git" / "index.lock").write_text("")
    else:
        failing_pre_commit(target, "hook refused the WIP")
    with pytest.raises(RuntimeError, match=f"^git {step} failed"):
        abort_to_main(target)
    assert branch_of(target) == "delta/x"


def test_g13_finish_off_a_delta_branch_exits_two_with_main_unchanged(
    root, target, core_only, capsys
):
    before = snapshot(target)
    main_sha = head(target)
    assert main(["finish", "--build", NAME, "--framework-root", str(root)]) == 2
    assert "finish acts on a delta branch only: main" in capsys.readouterr().err
    assert snapshot(target) == before
    assert head(target) == main_sha


class RunFactory:
    def __init__(self):
        self.foreman: list[list[str]] = []

    def preflight_flag(self, root, key):
        return "--build"

    async def run_script(self, root, key, script_args, on_line):
        assert key == "foreman"
        self.foreman.append(list(script_args))
        return 0


@pytest.fixture
def run_factory(root, monkeypatch):
    f = RunFactory()
    monkeypatch.setattr(workflows, "preflight_flag", f.preflight_flag)
    monkeypatch.setattr(workflows, "run_script", f.run_script)
    (root / "data" / NAME).mkdir(exist_ok=True)
    return f


def test_g14_run_resolves_build_from_the_session(root, run_factory, core_only, cwd, capsys):
    assert main(["run", "--framework-root", str(root)]) == 2
    assert "no project" in capsys.readouterr().err
    assert run_factory.foreman == []
    save_session({"project": NAME, "thread": "session-thread", "directive": "d1.md"})
    assert main(["run", "--framework-root", str(root)]) == 0
    assert run_factory.foreman == [["--thread", "session-thread", "--build", NAME]]


# --------------------------------------------------------------------------------------------
# §4.5 (1)–(24)
# --------------------------------------------------------------------------------------------


@pytest.fixture
def root_on_a_branch(root):
    """A root repository on a branch with an uncommitted edit, and a `data/x` with no `.git`."""
    make_root_repo(root)
    git(root, "checkout", "-b", "root-feature")
    (root / ".gitignore").write_text("data/\nedited\n")
    (root / "data" / "x").mkdir()
    (root / "data" / "x" / "file.txt").write_text("not a repository\n")
    return root


@pytest.mark.parametrize(
    "call",
    [
        lambda p: ensure_on_main_clean(p),
        lambda p: scaffold_commit(p),
        lambda p: abort_to_main(p),
        lambda p: merge_to_main(p, "delta/x"),
    ],
    ids=["ensure_on_main_clean", "scaffold_commit", "abort_to_main", "merge_to_main"],
)
def test_case_1_a_build_without_its_own_repository_never_reaches_the_root(root_on_a_branch, call):
    root = root_on_a_branch
    before = snapshot(root)
    with pytest.raises(RuntimeError, match="not its own git repository"):
        call(root / "data" / "x")
    assert snapshot(root) == before


@pytest.mark.parametrize("command", ["abort", "finish"])
@pytest.mark.parametrize("root_branch", ["root-feature", "main"])
def test_case_2_abort_and_finish_refuse_a_build_without_its_own_repository(
    root, core_only, capsys, command, root_branch
):
    make_root_repo(root)
    if root_branch != "main":
        git(root, "checkout", "-b", root_branch)
    (root / ".gitignore").write_text("data/\nedited\n")
    (root / "data" / "x").mkdir()
    before = snapshot(root)
    assert main([command, "--build", "x", "--framework-root", str(root)]) == 2
    assert "not its own git repository" in capsys.readouterr().err
    assert snapshot(root) == before


def test_case_3_a_nested_repository_is_its_own(tmp_path):
    outer = init_repo(tmp_path / "outer")
    inner = init_repo(outer / "inner")
    git(inner, "checkout", "-b", "delta/x")
    (inner / "work.txt").write_text("unfinished\n")
    before = snapshot(outer)
    assert abort_to_main(inner) == "delta/x"
    assert branch_of(inner) == "main"
    assert "WIP: aborted delta/x" in log(inner)
    assert snapshot(outer) == before


def test_case_4_create_delta_branch_where_a_branch_named_delta_exists(target):
    git(target, "branch", "delta")
    with pytest.raises(RuntimeError, match="git checkout -b delta/"):
        create_delta_branch(target, NAME)
    assert branch_of(target) == "main"


def test_case_5_abort_with_no_main_raises_on_the_branch(tmp_path):
    repo = init_repo(tmp_path / "trunk-only", branch="trunk")
    git(repo, "checkout", "-b", "delta/x")
    with pytest.raises(RuntimeError, match="git checkout main failed"):
        abort_to_main(repo)
    assert branch_of(repo) == "delta/x"


@pytest.mark.parametrize("state", ["main-dirty", "main-clean", "other-branch-dirty"])
def test_case_6_abort_refuses_a_branch_that_is_not_a_delta_branch(target, state):
    branch = "main"
    if state == "other-branch-dirty":
        branch = "feature"
        git(target, "checkout", "-b", branch)
    if state != "main-clean":
        (target / "work.txt").write_text("unfinished\n")
    before = snapshot(target)
    with pytest.raises(ValueError, match=f"abort acts on a delta branch only: {branch}$"):
        abort_to_main(target)
    assert snapshot(target) == before


def test_case_6_cli_abort_on_dirty_main_exits_two_and_commits_nothing(
    root, target, core_only, capsys
):
    (target / "work.txt").write_text("unfinished\n")
    before = snapshot(target)
    assert main(["abort", "--build", NAME, "--framework-root", str(root)]) == 2
    assert "abort acts on a delta branch only: main" in capsys.readouterr().err
    assert snapshot(target) == before


@pytest.mark.parametrize("step", ["add", "commit"])
def test_case_7_failed_wip_step_runs_no_checkout(target, monkeypatch, step):
    git(target, "checkout", "-b", "delta/x")
    (target / "work.txt").write_text("unfinished\n")
    branch_head = head(target)
    if step == "add":
        (target / ".git" / "index.lock").write_text("")
    else:
        failing_pre_commit(target, "hook refused the WIP")
    recorder = GitRecorder()
    monkeypatch.setattr(gitflow, "_git", recorder)
    with pytest.raises(RuntimeError, match=f"^git {step} failed"):
        abort_to_main(target)
    assert not any(call[0] == "checkout" for call in recorder.calls)
    (target / ".git" / "index.lock").unlink(missing_ok=True)
    assert branch_of(target) == "delta/x"
    assert head(target) == branch_head
    assert (target / "work.txt").read_text() == "unfinished\n"


@pytest.mark.parametrize("branch", ["main", "feature"])
def test_case_8_finish_refuses_a_branch_that_is_not_a_delta_branch(
    root, target, core_only, capsys, branch
):
    if branch != "main":
        git(target, "checkout", "-b", branch)
        commit_file(target, "feature.txt", "feature work\n")
    before = snapshot(target)
    main_sha = git(target, "rev-parse", "main").stdout.strip()
    assert main(["finish", "--build", NAME, "--framework-root", str(root)]) == 2
    assert f"finish acts on a delta branch only: {branch}" in capsys.readouterr().err
    assert snapshot(target) == before
    assert git(target, "rev-parse", "main").stdout.strip() == main_sha


async def test_case_9_plan_preflight_unavailable_propagates_leaving_clean_main(
    root, target, factory
):
    factory.preflight_error = FrameworkUnavailable("factory script not found: plan.py")
    with pytest.raises(FrameworkUnavailable, match="plan.py"):
        await cmd_plan(["d1.md"], NAME, root)
    assert_untouched_main(target)
    assert factory.keys() == ["preflight_flag"]


def test_case_10_merge_conflict_reason_from_stdout_names_the_file(target):
    conflicted(target)
    with pytest.raises(RuntimeError) as exc:
        merge_to_main(target, "delta/x")
    assert "CONFLICT" in str(exc.value)
    assert "shared.txt" in str(exc.value)


@pytest.mark.parametrize("stderr", ["", "  \n"])
async def test_case_10_plan_commit_reason_from_stdout(root, target, factory, monkeypatch, stderr):
    real = gitflow._git

    def git_with_a_stdout_only_commit_failure(project_dir, args):
        if args[0] == "commit":
            return subprocess.CompletedProcess(
                ["git", *args], 1, stdout="nothing to commit, working tree clean\n", stderr=stderr
            )
        return real(project_dir, args)

    monkeypatch.setattr(workflows, "_git", git_with_a_stdout_only_commit_failure)
    with pytest.raises(RuntimeError, match="nothing to commit"):
        await cmd_plan(["d1.md"], NAME, root)


def test_case_11_conflicting_merge_never_leaves_main_mid_merge(target):
    main_sha, branch_sha = conflicted(target)
    main_bytes = git(target, "show", "main:shared.txt").stdout.encode()
    with pytest.raises(RuntimeError, match="the merge was aborted, and main is unchanged"):
        merge_to_main(target, "delta/x")
    assert head(target) == main_sha
    assert status(target) == ""
    assert not has_merge_head(target)
    assert (target / "shared.txt").read_bytes() == main_bytes == b"main's line\n"
    assert git(target, "rev-parse", "delta/x").stdout.strip() == branch_sha
    ensure_on_main_clean(target)


def test_case_12_corrupt_index_is_not_clean(target):
    (target / ".git" / "index").write_bytes(b"corrupt index bytes")
    result = git(target, "status", "--porcelain", check=False)
    assert result.returncode != 0 and result.stdout == ""
    assert is_clean(target) is False
    with pytest.raises(RuntimeError):
        ensure_on_main_clean(target)


@pytest.fixture
def satellite(tmp_path):
    """A satellite checkout outside the root, holding two committed directives `s1`, `s2`."""
    sat = init_repo(tmp_path / "satellite")
    commit_directive(sat, "directives/s1")
    commit_directive(sat, "directives/s2")
    return sat


async def test_case_13_satellite_commits_carry_the_satellite_head(
    root, satellite, factory, capsys
):
    target = satellite_build(root, satellite)
    (satellite / "notes.txt").write_text("uncommitted, elsewhere\n")
    sha = head(satellite)
    directives = [str(satellite / "directives/s1.md"), str(satellite / "directives/s2.md")]
    assert await cmd_plan(directives, NAME, root) == 0
    assert plan_messages(target) == [
        f"plan: s1\n\nSource-Commit: {sha}",
        f"plan: s2\n\nSource-Commit: {sha}",
    ]
    assert [args[1] for args in factory.planned()] == directives


@pytest.mark.parametrize("scenario", ["satellite-outside", "root-not-a-repo", "outside-root"])
async def test_case_14_no_source_means_no_trailer_and_no_refusal(
    root, tmp_path, satellite, factory, scenario
):
    elsewhere = tmp_path / "elsewhere"
    write_directive(elsewhere, "loose")
    if scenario == "satellite-outside":
        target = satellite_build(root, satellite)
        directive = str(elsewhere / "loose.md")
    elif scenario == "root-not-a-repo":
        target = init_repo(root / "data" / NAME)
        write_directive(root, "directives/loose")
        directive = "directives/loose.md"
    else:
        make_root_repo(root)
        target = init_repo(root / "data" / NAME)
        directive = str(elsewhere / "loose.md")
    assert await cmd_plan([directive], NAME, root) == 0
    assert plan_messages(target) == ["plan: loose"]


@pytest.fixture
def factory_root(root):
    """The root as its own repository (ignoring `data/`) with committed directives `d1`, `d2`."""
    make_root_repo(root)
    commit_directive(root, "directives/d1")
    commit_directive(root, "directives/d2")
    return root


async def test_case_15_relative_directive_is_located_against_the_root(
    factory_root, target, factory, cwd
):
    write_directive(cwd, "directives/d1")  # a decoy at the same relative path under the cwd
    assert await cmd_plan(["directives/d1.md"], NAME, factory_root) == 0
    assert plan_messages(target) == [f"plan: d1\n\nSource-Commit: {head(factory_root)}"]


def _modify_front_door(root):
    (root / "directives/d2.md").write_text("edited front door\n")
    return "directives/d2.md"


def _stage_contract(root):
    (root / "directives/d2.contract.md").write_text("edited contract\n")
    git(root, "add", "directives/d2.contract.md")
    return "directives/d2.contract.md"


def _untracked_golden(root):
    git(root, "rm", "-q", "--cached", "directives/d2.golden.md")
    git(root, "commit", "-q", "-m", "untrack the golden")
    return "directives/d2.golden.md"


def _delete_golden(root):
    (root / "directives/d2.golden.md").unlink()
    return "directives/d2.golden.md"


@pytest.mark.parametrize(
    "change", [_modify_front_door, _stage_contract, _untracked_golden, _delete_golden]
)
async def test_case_16_second_directive_not_committed_is_refused(
    factory_root, target, factory, change
):
    named = change(factory_root)
    with pytest.raises(RuntimeError) as exc:
        await cmd_plan(["directives/d1.md", "directives/d2.md"], NAME, factory_root)
    assert named in str(exc.value)
    assert str(exc.value).endswith("commit it before planning")
    assert "plan" not in factory.keys()
    assert "check_carry" not in factory.keys()
    assert_untouched_main(target)


async def test_case_16_second_directive_absent_from_tree_and_head_is_refused(
    factory_root, target, factory
):
    with pytest.raises(RuntimeError) as exc:
        await cmd_plan(["directives/d1.md", "directives/ghost.md"], NAME, factory_root)
    message = str(exc.value)
    assert "HEAD holds no directives/ghost.md" in message
    assert message.endswith("commit it before planning")
    assert "plan" not in factory.keys()
    assert_untouched_main(target)


async def test_case_16_directive_with_no_golden_anywhere_is_planned(factory_root, target, factory):
    commit_directive(factory_root, "directives/d3", golden=False)
    assert await cmd_plan(["directives/d1.md", "directives/d3.md"], NAME, factory_root) == 0
    sha = head(factory_root)
    assert plan_messages(target) == [
        f"plan: d1\n\nSource-Commit: {sha}",
        f"plan: d3\n\nSource-Commit: {sha}",
    ]


@pytest.mark.parametrize("change", ["new-commit", "uncommitted-contract"])
async def test_case_17_source_changed_during_a_plan_records_no_trailer(
    root, satellite, factory, capsys, change
):
    target = satellite_build(root, satellite)
    s1 = str(satellite / "directives/s1.md")
    s2 = str(satellite / "directives/s2.md")
    if change == "new-commit":
        factory.during_plan[s1] = lambda: commit_file(satellite, "elsewhere.txt", "moved\n")
    else:
        factory.during_plan[s1] = lambda: (
            (satellite / "directives/s1.contract.md").write_text("edited mid-plan\n")
        )
    assert await cmd_plan([s1, s2], NAME, root) == 0
    assert plan_messages(target) == ["plan: s1", f"plan: s2\n\nSource-Commit: {head(satellite)}"]
    assert "changed during the plan of s1" in capsys.readouterr().out


async def test_case_18_factory_build_trailer_is_the_root_head(factory_root, target, factory):
    (factory_root / "scratch.txt").write_text("uncommitted, elsewhere in the root\n")
    assert await cmd_plan(["directives/d2.md"], NAME, factory_root) == 0
    assert plan_messages(target) == [f"plan: d2\n\nSource-Commit: {head(factory_root)}"]


def _modified_contract(root):
    (root / "directives/d2.contract.md").write_text("edited contract\n")
    return "directives/d2.md", "directives/d2.contract.md"


def _ignored_directive(root):
    (root / ".gitignore").write_text("data/\nignored/\n")
    git(root, "commit", "-q", "-am", "ignore ignored/")
    write_directive(root, "ignored/d9")
    # HEAD holds the front door (force-added): only `--ignored` sees the ignored contract.
    git(root, "add", "-f", "ignored/d9.md")
    git(root, "commit", "-q", "-m", "force-add the front door")
    return "ignored/d9.md", "ignored/d9.contract.md"


@pytest.mark.parametrize("change", [_modified_contract, _ignored_directive])
async def test_case_19_factory_build_refuses_an_uncommitted_directive(
    factory_root, target, factory, change
):
    directive, named = change(factory_root)
    with pytest.raises(RuntimeError) as exc:
        await cmd_plan([directive], NAME, factory_root)
    assert named in str(exc.value)
    assert "plan" not in factory.keys()
    assert_untouched_main(target)


async def test_case_20_carry_checks_run_in_order_before_the_branch_and_planner(
    root, target, factory, capsys
):
    write_directive(root, "directives/d1")
    write_directive(root, "directives/d2")
    factory.carry_lines["directives/d1.md"] = ["carry line of d1"]
    factory.carry_lines["directives/d2.md"] = ["carry line of d2"]
    assert await cmd_plan(["directives/d1.md", "directives/d2.md"], NAME, root) == 0
    assert factory.events[:4] == [
        ("preflight_flag", "plan"),
        ("check_carry", ["--directive", "directives/d1.md"]),
        ("check_carry", ["--directive", "directives/d2.md"]),
        ("create_delta_branch", NAME),
    ]
    assert factory.keys()[4:] == ["plan", "plan"]
    out = capsys.readouterr().out
    assert "carry line of d1\n" in out and "carry line of d2\n" in out


async def test_case_21_failed_carry_check_makes_no_branch(root, target, factory, capsys):
    write_directive(root, "directives/d1")
    write_directive(root, "directives/d2")
    factory.carry_rc["directives/d2.md"] = 1
    assert await cmd_plan(["directives/d1.md", "directives/d2.md"], NAME, root) == 1
    assert (
        "[deltactl plan] carry check failed for d2 (exit 1): no branch made, no planner run"
        in capsys.readouterr().out
    )
    assert "plan" not in factory.keys()
    assert_untouched_main(target)


async def test_case_22_directive_without_golden_skips_its_carry_check(
    root, target, factory, capsys
):
    write_directive(root, "directives/d1", golden=False)
    write_directive(root, "directives/d2")
    assert await cmd_plan(["directives/d1.md", "directives/d2.md"], NAME, root) == 0
    carried = [event[1] for event in factory.events if event[0] == "check_carry"]
    assert carried == [["--directive", "directives/d2.md"]]
    assert (
        "[deltactl plan] carry check skipped for d1: no golden sidecar" in capsys.readouterr().out
    )
    assert plan_messages(target) == ["plan: d1", "plan: d2"]


def test_case_23_pre_record_console_build_plans_from_the_console_checkout(
    root, tmp_path, monkeypatch
):
    make_root_repo(root)
    checkout = init_repo(tmp_path / "console-checkout")
    commit_directive(checkout, "directives/c1")
    monkeypatch.setattr(build_records, "console_root", lambda: checkout)
    project_dir = root / "data" / NAME
    persona = project_dir / "blueprints" / "personas" / "CONSOLE_ARCHITECT.md"
    persona.parent.mkdir(parents=True)
    persona.write_text("persona\n")
    found = planned_source(root, project_dir, str(checkout / "directives/c1.md"))
    assert found == (
        checkout.resolve(),
        ["directives/c1.md", "directives/c1.contract.md", "directives/c1.golden.md"],
    )
    assert found[0] != root


@pytest.mark.parametrize(
    "argv", [["plan", "--directive", "d.md"], ["abort"], ["finish"]], ids=["plan", "abort", "finish"]
)
def test_case_24_only_run_takes_its_build_from_the_session(
    root, core_only, monkeypatch, capsys, argv
):
    save_session({"project": NAME, "thread": "session-thread", "directive": "d.md"})
    (root / "data" / NAME).mkdir()

    def refuse(*args, **kwargs):
        raise AssertionError("a handler ran")

    for name in ("cmd_plan", "abort_to_main", "require_delta_branch", "merge_to_main"):
        monkeypatch.setattr(core, name, refuse)
    assert main([*argv, "--framework-root", str(root)]) == 2
    assert "--build <name> is required" in capsys.readouterr().err


# --------------------------------------------------------------------------------------------
# §4.5 [Scaffold commit tests] (1)–(8)
# --------------------------------------------------------------------------------------------


def fresh(tmp_path: Path, branch: str = "main") -> Path:
    repo = init_repo(tmp_path / "scaffolded", branch=branch, commit=False)
    (repo / "app.py").write_text("print('app')\n")
    return repo


def test_scaffold_1_creates_the_commit_on_a_fresh_repo(tmp_path):
    repo = fresh(tmp_path)
    assert scaffold_commit(repo) is True
    assert git(repo, "log", "--format=%s").stdout == f"{SCAFFOLD_COMMIT_SUBJECT}\n"
    assert "app.py" in git(repo, "ls-files").stdout.split()


def test_scaffold_2_returns_false_on_a_repo_with_a_commit(tmp_path):
    repo = init_repo(tmp_path / "committed")
    (repo / "later.txt").write_text("later\n")
    before = snapshot(repo)
    assert scaffold_commit(repo) is False
    assert snapshot(repo) == before


def test_scaffold_3_renames_a_master_default_to_main(tmp_path):
    repo = fresh(tmp_path, branch="master")
    scaffold_commit(repo)
    assert branch_of(repo) == "main"
    assert git(repo, "branch", "--list", "master").stdout == ""


@pytest.mark.parametrize("lock,step", [("HEAD.lock", "branch -M main"), ("index.lock", "add .")])
def test_scaffold_4_failed_step_raises_naming_it_with_no_commit(tmp_path, lock, step):
    repo = fresh(tmp_path, branch="master")
    (repo / ".git" / lock).write_text("")
    with pytest.raises(RuntimeError, match=f"git {step} failed in {repo}"):
        scaffold_commit(repo)
    assert not has_commits(repo)


def test_scaffold_5_leaves_the_repo_clean_on_main(tmp_path):
    repo = fresh(tmp_path, branch="master")
    (repo / "pkg").mkdir()
    (repo / "pkg" / "mod.py").write_text("x = 1\n")
    scaffold_commit(repo)
    assert branch_of(repo) == "main"
    assert status(repo) == ""


class InitFactory:
    """Stub init boundaries: the factory's `init` makes the target, optionally a git one."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.git_target = True
        self.containerised = True
        self.install_rc = 0
        self.installs: list[tuple[str, bool]] = []

    def target(self) -> Path:
        return self.root / "data" / NAME

    def preflight(self, root, key):
        return root

    async def run_script(self, root, key, script_args, on_line):
        assert key == "init"
        target = self.target()
        target.mkdir(parents=True)
        if self.git_target:
            init_repo(target, branch="master", commit=False)
        (target / "app.py").write_text("print('app')\n")
        if self.containerised:
            (target / "docker-compose.yml").write_text("services: {}\n")
        return 0

    async def host_install(self, target_dir, on_line):
        self.installs.append(("host_install", has_commits(target_dir)))
        return self.install_rc

    async def venv_install(self, target_dir, on_line):
        self.installs.append(("venv_install", has_commits(target_dir)))
        return self.install_rc


@pytest.fixture
def init_factory(root, monkeypatch):
    f = InitFactory(root)
    for name in ("preflight", "run_script", "host_install", "venv_install"):
        monkeypatch.setattr(workflows, name, getattr(f, name))
    return f


async def test_scaffold_6_init_on_a_target_with_no_git_commits_nothing(root, init_factory):
    make_root_repo(root)
    before = snapshot(root)
    init_factory.git_target = False
    assert await cmd_init(NAME, root) == 0
    assert not (root / "data" / NAME / ".git").exists()
    assert snapshot(root) == before


@pytest.mark.parametrize("containerised,install", [(True, "host_install"), (False, "venv_install")])
async def test_scaffold_7_failed_install_still_leaves_the_scaffold_commit(
    root, init_factory, containerised, install
):
    init_factory.containerised = containerised
    init_factory.install_rc = 9
    assert await cmd_init(NAME, root) == 9
    target = init_factory.target()
    assert init_factory.installs == [(install, True)]
    assert branch_of(target) == "main"
    assert git(target, "log", "--format=%s").stdout == f"{SCAFFOLD_COMMIT_SUBJECT}\n"
    assert ".env" not in git(target, "ls-files").stdout.split()


def test_scaffold_8_seeded_env_is_never_committed(tmp_path):
    repo = fresh(tmp_path)
    (repo / ".env").write_text("API_KEY=secret-value\n")
    (repo / ".gitignore").write_text("__pycache__/\n")
    scaffold_commit(repo)
    assert ".env" not in git(repo, "ls-files").stdout.split()
    assert status(repo) == ""
    git(repo, "checkout", "-b", "delta/x")
    (repo / "app.py").write_text("print('changed')\n")
    abort_to_main(repo)
    pinned = git(repo, "ls-tree", "-r", "--name-only", "delta/x").stdout.split()
    assert "app.py" in pinned and ".env" not in pinned


def test_scaffold_8_existing_exclude_lines_are_kept_in_order(tmp_path):
    repo = fresh(tmp_path)
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text("# kept comment\nbuild/\n*.log")
    scaffold_commit(repo)
    assert exclude.read_text() == "# kept comment\nbuild/\n*.log\n/.env\n"
    gitflow.exclude_seeded_env(repo)
    assert exclude.read_text().count("/.env") == 1


# --------------------------------------------------------------------------------------------
# §7.1 [Workflows] 9 and [Session] 3
# --------------------------------------------------------------------------------------------


async def test_workflows_9_session_default(root, run_factory, cwd):
    with pytest.raises(ValueError, match="no project"):
        await cmd_run(None, None, root)
    save_session({"project": NAME, "thread": "session-thread", "directive": "d.md"})
    assert await cmd_run("", "given-thread", root) == 0
    assert await cmd_run(NAME, "", root) == 0
    assert run_factory.foreman == [
        ["--thread", "given-thread", "--build", NAME],
        ["--thread", "session-thread", "--build", NAME],
    ]


def test_session_3_run_over_a_non_object_session_names_the_project(
    root, run_factory, core_only, cwd, capsys
):
    (cwd / ".delta").mkdir()
    (cwd / ".delta" / "session.json").write_text('["b1", "session-thread"]\n')
    assert main(["run", "--framework-root", str(root)]) == 2
    assert "no project" in capsys.readouterr().err
    assert run_factory.foreman == []


# --------------------------------------------------------------------------------------------
# Mode 2 ports (console-54-1): CO-3a14, CO-3w06; the rename's abort hints
# --------------------------------------------------------------------------------------------


def test_planned_source_takes_a_git_file_as_the_roots_repository(tmp_path):
    fw = tmp_path / "fw"
    (fw / "data" / "b").mkdir(parents=True)
    (fw / ".git").write_text("gitdir: elsewhere\n")
    assert planned_source(fw, fw / "data" / "b", "d.md") == (
        fw.resolve(),
        ["d.md", "d.contract.md", "d.golden.md"],
    )


def test_exclude_seeded_env_names_a_failed_rev_parse_and_writes_nothing(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(RuntimeError, match=r"^git rev-parse --git-path info/exclude failed in "):
        gitflow.exclude_seeded_env(plain)
    assert list(plain.iterdir()) == []


def test_ensure_on_main_clean_names_deltactl_abort_by_value(target):
    git(target, "checkout", "-q", "-b", "feature")
    with pytest.raises(RuntimeError) as off_main:
        ensure_on_main_clean(target)
    assert str(off_main.value) == (
        f"{target} is on feature, not main: finish it or run "
        f"`deltactl abort --build {NAME}` to return to main"
    )
    git(target, "checkout", "-q", "main")
    (target / "stray.txt").write_text("stray\n")
    with pytest.raises(RuntimeError) as dirty:
        ensure_on_main_clean(target)
    assert str(dirty.value) == (
        f"{target} has uncommitted changes on main (or git status failed): commit or clean them "
        f"first; a delta branch's work returns with `deltactl abort --build {NAME}`"
    )
