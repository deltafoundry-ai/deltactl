"""The git helpers on synthetic repositories: the cases of `[Gitflow]`, §4.5 and the scaffold."""

import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from delta_console import build_records, gitflow
from tests.gitrepo import branch_of, commit_file, git, head, init_repo, log, snapshot, status

DELTA = "delta/20260102-030405-p"


@pytest.fixture(autouse=True)
def _ceiling(tmp_path, monkeypatch):
    # A directory with no `.git` must be no repository, wherever the temporary tree lies.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.resolve().parent))


@pytest.fixture
def repo(tmp_path):
    return init_repo(tmp_path.resolve() / "b1")


def on_delta(repo, branch=DELTA):
    git(repo, "checkout", "-b", branch)
    return branch


def conflicting(repo, branch=DELTA):
    """`main` and `branch` change `x` differently; `HEAD` ends on the branch."""
    commit_file(repo, "x", "base\n")
    on_delta(repo, branch)
    commit_file(repo, "x", "delta\n")
    git(repo, "checkout", "main")
    commit_file(repo, "x", "main\n")
    git(repo, "checkout", branch)
    return branch


def rev(repo, name):
    return git(repo, "rev-parse", name).stdout.strip()


def mid_merge(repo):
    return git(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode == 0


def hook(repo, script):
    path = repo / ".git" / "hooks" / "pre-commit"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(0o755)


def recorded(monkeypatch):
    """Every argv the helpers hand to git, which still runs."""
    calls = []
    real = gitflow._git

    def spy(project_dir, args):
        calls.append(args)
        return real(project_dir, args)

    monkeypatch.setattr(gitflow, "_git", spy)
    return calls


def answered(monkeypatch, answer):
    """git, but where `answer(args)` gives `(code, stdout, stderr)` that is its result."""
    real = gitflow._git

    def fake(project_dir, args):
        given = answer(args)
        if given is None:
            return real(project_dir, args)
        return subprocess.CompletedProcess(args, *given)

    monkeypatch.setattr(gitflow, "_git", fake)


# --- [Gitflow] ---------------------------------------------------------------------------------


def test_g1_the_branch_name_is_deterministic_and_stamped_in_utc():
    fixed = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

    assert gitflow.delta_branch_name("p", now=fixed) == DELTA

    stamped = gitflow.delta_branch_name("p")
    stamp = datetime.strptime(stamped, "delta/%Y%m%d-%H%M%S-p").replace(tzinfo=timezone.utc)
    assert abs(datetime.now(timezone.utc) - stamp) < timedelta(minutes=1)


def test_g2_another_branch_is_refused(repo):
    git(repo, "checkout", "-b", "feature")

    with pytest.raises(RuntimeError):
        gitflow.ensure_on_main_clean(repo)


def test_g2_a_dirty_tree_is_refused(repo):
    (repo / "new").write_text("x")

    with pytest.raises(RuntimeError):
        gitflow.ensure_on_main_clean(repo)


def test_g2_a_failed_status_is_refused(repo, monkeypatch):
    answered(monkeypatch, lambda args: (1, "", "") if args[0] == "status" else None)

    with pytest.raises(RuntimeError):
        gitflow.ensure_on_main_clean(repo)


def test_g2_a_clean_main_passes(repo):
    gitflow.ensure_on_main_clean(repo)


def test_g3_abort_pins_a_dirty_delta_branch(repo):
    on_delta(repo)
    (repo / "work").write_text("w")

    assert gitflow.abort_to_main(repo) == DELTA

    assert branch_of(repo) == "main"
    assert git(repo, "log", "-1", "--format=%s", DELTA).stdout == f"WIP: aborted {DELTA}\n"
    assert git(repo, "show", f"{DELTA}:work").stdout == "w"


def test_g3_abort_of_a_clean_delta_branch_makes_no_commit(repo):
    on_delta(repo)
    tip = commit_file(repo, "done", "d")

    gitflow.abort_to_main(repo)

    assert branch_of(repo) == "main"
    assert rev(repo, DELTA) == tip
    assert "WIP" not in log(repo)


def test_g9_a_blocked_checkout_of_main_leaves_head_on_the_branch(repo):
    commit_file(repo, "x", "main\n")
    on_delta(repo)
    commit_file(repo, "x", "delta\n")
    (repo / "x").write_text("uncommitted\n")

    with pytest.raises(RuntimeError, match="git checkout main failed"):
        gitflow.merge_to_main(repo, DELTA)

    assert branch_of(repo) == DELTA
    assert (repo / "x").read_text() == "uncommitted\n"


def test_g10_a_conflict_is_named_and_undone(repo):
    conflicting(repo)
    main, tip = rev(repo, "main"), rev(repo, DELTA)

    with pytest.raises(RuntimeError) as error:
        gitflow.merge_to_main(repo, DELTA)

    assert "CONFLICT" in str(error.value)
    assert "the merge was aborted" in str(error.value)
    assert (rev(repo, "main"), status(repo), mid_merge(repo)) == (main, "", False)
    assert rev(repo, DELTA) == tip


@pytest.mark.parametrize(
    ("lock", "step"), [("HEAD.lock", "branch -M main"), ("index.lock", "add .")]
)
def test_g11_a_held_lock_stops_the_scaffold_at_its_step(tmp_path, lock, step):
    repo = init_repo(tmp_path / "p", branch="master", commit=False)
    (repo / "f").write_text("f")
    (repo / ".git" / lock).touch()

    with pytest.raises(RuntimeError, match=f"git {step} failed in "):
        gitflow.scaffold_commit(repo)

    assert log(repo) == ""


def test_g11_a_refused_scaffold_commit_gives_gits_reason(tmp_path):
    repo = init_repo(tmp_path.resolve() / "p", commit=False)
    (repo / "f").write_text("f")
    hook(repo, "echo scaffold-refused >&2\nexit 1")

    with pytest.raises(RuntimeError) as error:
        gitflow.scaffold_commit(repo)

    assert str(error.value) == f"git commit failed in {repo}: scaffold-refused"
    assert log(repo) == ""


def test_g11_a_successful_scaffold_leaves_a_clean_main(tmp_path):
    repo = init_repo(tmp_path / "p", branch="master", commit=False)
    (repo / "f").write_text("f")

    assert gitflow.scaffold_commit(repo) is True

    assert (branch_of(repo), status(repo)) == ("main", "")


@pytest.mark.parametrize("failing", ["add", "commit"])
def test_g12_a_failed_wip_step_leaves_head_on_the_branch(repo, failing):
    on_delta(repo)
    (repo / "work").write_text("w")
    if failing == "add":
        (repo / ".git" / "index.lock").touch()
    else:
        hook(repo, "exit 1")

    with pytest.raises(RuntimeError):
        gitflow.abort_to_main(repo)

    assert branch_of(repo) == DELTA


def test_g15_the_message_on_another_branch(repo):
    git(repo, "checkout", "-b", "feature")

    with pytest.raises(RuntimeError) as error:
        gitflow.ensure_on_main_clean(repo)

    assert str(error.value) == (
        f"{repo} is on feature, not main: finish it or run `deltactl abort --build b1` "
        "to return to main"
    )


def test_g15_the_message_on_a_dirty_main(repo):
    (repo / "new").write_text("x")

    with pytest.raises(RuntimeError) as error:
        gitflow.ensure_on_main_clean(repo)

    assert str(error.value) == (
        f"{repo} has uncommitted changes on main (or git status failed): commit or clean them "
        "first; a delta branch's work returns with `deltactl abort --build b1`"
    )


def test_g17_a_conflicting_merge_names_the_branch(repo):
    conflicting(repo, "delta/x")

    with pytest.raises(RuntimeError) as error:
        gitflow.merge_to_main(repo, "delta/x")

    assert str(error.value).startswith("git merge delta/x failed: ")
    assert str(error.value).endswith("; the merge was aborted, and main is unchanged")


def test_g17_an_unknown_branch_is_named_with_no_abort(repo, monkeypatch):
    calls = recorded(monkeypatch)

    with pytest.raises(RuntimeError) as error:
        gitflow.merge_to_main(repo, "no-such")

    assert str(error.value).startswith("git merge no-such failed: ")
    assert ["merge", "--abort"] not in calls


def test_g17_a_failed_abort_says_main_is_mid_merge(repo, monkeypatch):
    def answer(args):
        if args == ["merge", "--abort"]:
            return 1, "", "cannot abort\n"
        if args[0] == "merge":
            return 1, "CONFLICT in x\n", ""
        if "MERGE_HEAD" in args:
            return 0, "abc\n", ""
        return None

    answered(monkeypatch, answer)

    with pytest.raises(RuntimeError) as error:
        gitflow.merge_to_main(repo, "delta/x")

    assert str(error.value) == (
        "git merge failed: CONFLICT in x; git merge --abort failed too, so main is mid-merge: "
        "cannot abort"
    )


# --- §4.5 --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "step",
    [
        gitflow.ensure_on_main_clean,
        gitflow.scaffold_commit,
        gitflow.abort_to_main,
        lambda path: gitflow.merge_to_main(path, DELTA),
    ],
    ids=["ensure", "scaffold", "abort", "merge"],
)
def test_case_1_a_directory_with_no_git_never_reaches_the_root(tmp_path, step):
    root = init_repo(tmp_path / "root")
    on_delta(root)
    (root / "README.md").write_text("edited\n")
    (root / "data" / "x").mkdir(parents=True)
    before = snapshot(root)

    with pytest.raises(RuntimeError, match="not its own git repository"):
        step(root / "data" / "x")

    assert snapshot(root) == before


def test_case_3_a_nested_repository_is_its_own(tmp_path):
    root = init_repo(tmp_path / "root")
    git(root, "checkout", "-b", "delta/root")
    (root / "README.md").write_text("edited\n")
    project = init_repo(root / "data" / "p")
    on_delta(project)
    (project / "work").write_text("w")
    before = snapshot(root)

    assert gitflow.abort_to_main(project) == DELTA

    assert branch_of(project) == "main"
    assert snapshot(root) == before


def test_case_4_an_existing_delta_branch_blocks_the_new_one(repo):
    git(repo, "branch", "delta")

    with pytest.raises(RuntimeError, match="git checkout -b delta/"):
        gitflow.create_delta_branch(repo, "b1")

    assert branch_of(repo) == "main"


def test_case_5_abort_with_no_main_stays_on_the_delta_branch(tmp_path):
    repo = init_repo(tmp_path / "p", branch=DELTA)
    # A tracked path of the name must not stand in for the branch.
    commit_file(repo, "main/file", "m")

    with pytest.raises(RuntimeError, match="git checkout main failed"):
        gitflow.abort_to_main(repo)

    assert branch_of(repo) == DELTA


@pytest.mark.parametrize(
    ("branch", "dirty"), [("main", True), ("main", False), ("feature", True)]
)
def test_case_6_abort_acts_on_a_delta_branch_only(repo, branch, dirty):
    if branch != "main":
        git(repo, "checkout", "-b", branch)
    if dirty:
        (repo / "new").write_text("x")
    before = snapshot(repo)

    with pytest.raises(ValueError) as error:
        gitflow.abort_to_main(repo)

    assert str(error.value) == f"abort acts on a delta branch only: {branch}"
    assert snapshot(repo) == before


@pytest.mark.parametrize(("failing", "step"), [("add", "add -A"), ("commit", "commit")])
def test_case_7_a_failed_wip_step_runs_no_checkout(repo, monkeypatch, failing, step):
    on_delta(repo)
    (repo / "work").write_text("w")
    if failing == "add":
        (repo / ".git" / "index.lock").touch()
    else:
        hook(repo, "exit 1")
    tip = head(repo)
    calls = recorded(monkeypatch)

    with pytest.raises(RuntimeError, match=f"git {step} failed: "):
        gitflow.abort_to_main(repo)

    assert not [args for args in calls if args[0] == "checkout"]
    assert (branch_of(repo), head(repo)) == (DELTA, tip)
    assert (repo / "work").read_text() == "w"


def test_case_10_a_conflict_written_to_stdout_reaches_the_error(repo):
    conflicting(repo)

    with pytest.raises(RuntimeError) as error:
        gitflow.merge_to_main(repo, DELTA)

    assert "CONFLICT" in str(error.value)
    assert "Merge conflict in x" in str(error.value)


def test_case_11_a_conflict_never_leaves_main_mid_merge(repo):
    conflicting(repo)
    main, tip = rev(repo, "main"), rev(repo, DELTA)

    with pytest.raises(RuntimeError, match="the merge was aborted"):
        gitflow.merge_to_main(repo, DELTA)

    assert (rev(repo, "main"), status(repo), mid_merge(repo)) == (main, "", False)
    assert (repo / "x").read_bytes() == b"main\n"
    assert rev(repo, DELTA) == tip
    gitflow.ensure_on_main_clean(repo)


def test_case_12_a_corrupt_index_is_not_clean(repo):
    (repo / ".git" / "index").write_text("not an index")
    failed = git(repo, "status", "--porcelain", check=False)
    assert failed.returncode != 0 and failed.stdout == ""

    assert gitflow.is_clean(repo) is False
    with pytest.raises(RuntimeError):
        gitflow.ensure_on_main_clean(repo)


def test_case_23_a_console_build_from_before_the_record_has_its_checkout(tmp_path, monkeypatch):
    checkout = tmp_path.resolve() / "checkout"
    (checkout / ".ai" / "_directives").mkdir(parents=True)
    monkeypatch.setattr(build_records, "console_root", lambda: checkout)
    root = init_repo(tmp_path.resolve() / "root")
    build = root / "data" / "b"
    (build / "blueprints" / "personas").mkdir(parents=True)
    (build / "blueprints" / "personas" / "CONSOLE_ARCHITECT.md").write_text("persona\n")
    directive = str(checkout / ".ai" / "_directives" / "SD.md")

    assert gitflow.planned_source(root, build, directive) == (
        checkout,
        [
            ".ai/_directives/SD.md",
            ".ai/_directives/SD.contract.md",
            ".ai/_directives/SD.golden.md",
        ],
    )


def test_case_25_a_git_file_makes_the_root_the_source(tmp_path):
    root = tmp_path.resolve() / "root"
    (root / "data" / "b").mkdir(parents=True)
    (root / ".git").write_text("gitdir: elsewhere\n")

    assert gitflow.planned_source(root, root / "data" / "b", "d.md") == (
        root,
        ["d.md", "d.contract.md", "d.golden.md"],
    )


def test_case_26_no_repository_has_no_source_commit(tmp_path):
    (tmp_path / "d.md").write_text("d")

    assert gitflow.source_commit(tmp_path, ["d.md"]) is None


# --- The scaffold commit -----------------------------------------------------------------------


def fresh(tmp_path, branch="main"):
    repo = init_repo(tmp_path / "p", branch=branch, commit=False)
    (repo / "app.py").write_text("app\n")
    return repo


def tracked(repo):
    return git(repo, "log", "--all", "--name-only", "--format=").stdout.split()


def test_scaffold_1_a_fresh_repository_gets_the_commit(tmp_path):
    repo = fresh(tmp_path)

    assert gitflow.scaffold_commit(repo) is True

    assert git(repo, "log", "--format=%s").stdout == "chore: initial project scaffold\n"
    assert tracked(repo) == ["app.py"]


def test_scaffold_2_a_repository_with_a_commit_is_left_alone(repo):
    (repo / "new").write_text("x")
    before = snapshot(repo)

    assert gitflow.scaffold_commit(repo) is False

    assert snapshot(repo) == before


def test_scaffold_3_a_master_default_is_renamed(tmp_path):
    repo = fresh(tmp_path, branch="master")

    gitflow.scaffold_commit(repo)

    assert branch_of(repo) == "main"
    assert git(repo, "branch", "--format=%(refname:short)").stdout == "main\n"


@pytest.mark.parametrize(
    ("lock", "step"), [("HEAD.lock", "branch -M main"), ("index.lock", "add .")]
)
def test_scaffold_4_a_failed_step_is_named_and_commits_nothing(tmp_path, monkeypatch, lock, step):
    repo = fresh(tmp_path, branch="master")
    (repo / ".git" / lock).touch()
    calls = recorded(monkeypatch)

    with pytest.raises(RuntimeError, match=f"git {step} failed in "):
        gitflow.scaffold_commit(repo)

    assert not [args for args in calls if args[0] == "commit"]
    assert log(repo) == ""


def test_scaffold_5_the_repository_is_left_clean_on_main(tmp_path):
    repo = fresh(tmp_path)

    gitflow.scaffold_commit(repo)

    assert (branch_of(repo), status(repo)) == ("main", "")


def test_scaffold_8_no_commit_tracks_the_seeded_env(tmp_path):
    repo = fresh(tmp_path)
    (repo / ".gitignore").write_text("*.pyc\n")
    (repo / ".env").write_text("KEY=s3cret\n")

    gitflow.scaffold_commit(repo)

    assert ".env" not in tracked(repo)
    assert status(repo) == ""
    on_delta(repo)
    (repo / "work").write_text("w")
    (repo / ".env").write_text("KEY=other\n")
    gitflow.abort_to_main(repo)
    assert "work" in tracked(repo)
    assert ".env" not in tracked(repo)


@pytest.mark.parametrize("existing", ["# mine\n*.log\n", "# mine\n*.log"])
def test_scaffold_8_the_lines_of_an_exclude_file_are_kept(tmp_path, existing):
    repo = fresh(tmp_path)
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text(existing)

    gitflow.exclude_seeded_env(repo)
    gitflow.exclude_seeded_env(repo)

    assert exclude.read_text() == "# mine\n*.log\n/.env\n"


def test_scaffold_8_a_missing_exclude_file_is_created(tmp_path):
    repo = fresh(tmp_path)
    info = repo / ".git" / "info"
    if info.exists():
        (info / "exclude").unlink(missing_ok=True)
        info.rmdir()

    gitflow.exclude_seeded_env(repo)

    assert (info / "exclude").read_bytes() == b"/.env\n"


def test_scaffold_9_exclude_refuses_a_directory_that_is_no_repository(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()

    with pytest.raises(RuntimeError) as error:
        gitflow.exclude_seeded_env(plain)

    assert str(error.value).startswith("git rev-parse --git-path info/exclude failed in ")
    assert list(plain.iterdir()) == []


@pytest.mark.parametrize("command", ["abort", "finish"])
def test_a_detached_head_is_no_delta_branch(repo, command):
    git(repo, "checkout", "--detach")
    with pytest.raises(ValueError, match=f"{command} acts on a delta branch only: HEAD"):
        gitflow.require_delta_branch(repo, command)
