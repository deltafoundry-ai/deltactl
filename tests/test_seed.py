"""Scoped builds (§4.9): `parse_scope`, `plan_seed`, `apply_seed`, the carried-path checks and
`init --scope`. Every repository here is one the test makes under `tmp_path`; no test reaches the
real `claude`, a git remote or a factory's Poetry environment.
"""

import os
import subprocess
from pathlib import Path

import pytest

from delta_console import cli, seed, workflows
from delta_console.commands import core
from delta_console.seed import (
    CARRIED_LISTING,
    SeedRecord,
    apply_seed,
    carried_changes,
    carried_paths,
    check_carried,
    parse_scope,
    plan_seed,
    seed_record,
)
from tests.gitrepo import commit_file, git, head, init_repo, log, status


@pytest.fixture(autouse=True)
def _cwd(monkeypatch, tmp_path_factory):
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))


def contract(owned=None, title="X"):
    """A contract: `owned` lines in §8.1, or no §8.1 at all when `owned` is None."""
    text = f"# {title}\n\n## 4. Items\n\ntext\n"
    if owned is not None:
        body = "\n".join(owned)
        text += f"\n## 8. Layout\n\n### 8.1 Owned\n\n```text\n{body}\n```\n"
    return text


def write(repo: Path, name: str, text: str, *, mode: int | None = None) -> None:
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    if mode is not None:
        target.chmod(mode)


def make_checkout(tmp_path, name="checkout"):
    """A source: A owns `delta_console/a.py` (executable) and `tests/`; B owns `delta_console/b.py`."""
    repo = init_repo(tmp_path / name)
    write(repo, ".ai/_directives/A.contract.md", contract(["delta_console/a.py", "tests/"], "A"))
    write(repo, ".ai/_directives/B.contract.md", contract(["delta_console/b.py"], "B"))
    write(repo, "delta_console/a.py", "A = 1\n", mode=0o755)
    write(repo, "delta_console/b.py", "B = 1\n")
    write(repo, "tests/test_a.py", "def test_a():\n    pass\n")
    write(repo, "scaffold/app/keep.txt", "keep\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "contracts and files")
    return repo


def make_build(tmp_path, name="build"):
    return init_repo(tmp_path / name)


def blob_of(repo: Path, path: str) -> str:
    return git(repo, "rev-parse", f"HEAD:{path}").stdout.strip()


# --- 1: parse_scope --------------------------------------------------------------------------


def test_carried_1_parse_scope_strips_dedupes_and_refuses_nothing_named():
    assert parse_scope("Release, Cycle,,Release") == ["Release", "Cycle"]
    assert parse_scope("B") == ["B"]
    with pytest.raises(ValueError) as err:
        parse_scope(" , ")
    assert str(err.value) == "--scope names no directive"
    with pytest.raises(ValueError, match="--scope names no directive"):
        parse_scope("")


# --- 2, 14: plan_seed ------------------------------------------------------------------------


def test_carried_2_plan_seed_carries_the_other_directives_files_at_head(tmp_path):
    repo = make_checkout(tmp_path)
    commit_file(repo, "tests/sub/test_x.py", "x = 1\n")
    plan = plan_seed(repo, ["B"])
    assert plan.source == repo and plan.head == head(repo) and plan.scope == ["B"]
    assert plan.carried == [
        ("delta_console/a.py", "100755", blob_of(repo, "delta_console/a.py")),
        ("tests/sub/test_x.py", "100644", blob_of(repo, "tests/sub/test_x.py")),
        ("tests/test_a.py", "100644", blob_of(repo, "tests/test_a.py")),
    ]
    assert [path for path, _, _ in plan.carried] == sorted(p for p, _, _ in plan.carried)
    assert "delta_console/b.py" not in [path for path, _, _ in plan.carried]
    # an uncommitted edit to a carried file changes nothing in the plan
    (repo / "delta_console" / "a.py").write_text("A = 2\n")
    assert plan_seed(repo, ["B"]) == plan


def test_carried_2_carries_the_scope_complement_whichever_it_is(tmp_path):
    repo = make_checkout(tmp_path)
    plan = plan_seed(repo, ["A"])
    assert [path for path, _, _ in plan.carried] == ["delta_console/b.py"]


def test_carried_14_plan_seed_reads_contracts_at_head_never_the_working_tree(tmp_path):
    repo = make_checkout(tmp_path)
    before = plan_seed(repo, ["B"])
    write(repo, ".ai/_directives/A.contract.md", contract(["delta_console/a.py"], "A"))
    write(repo, ".ai/_directives/C.contract.md", contract(["delta_console/c.py"], "C"))
    assert plan_seed(repo, ["B"]) == before
    assert any(path.startswith("tests/") for path, _, _ in before.carried)
    with pytest.raises(ValueError) as err:
        plan_seed(repo, ["C"])
    assert str(err.value) == (
        f"--scope names C, which has no contract in {repo}/.ai/_directives at "
        f"{head(repo)[:12]} (contracts: A, B)"
    )


# --- 3: the refusals -------------------------------------------------------------------------


def make_refusing_checkout(tmp_path):
    repo = make_checkout(tmp_path)
    write(
        repo,
        ".ai/_directives/A.contract.md",
        contract(["delta_console/a.py", "delta_console/gone.py", "tests/"], "A"),
    )
    write(repo, ".ai/_directives/C.contract.md", contract(None, "C"))
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "A declares a file that is gone; C declares none")
    return repo


def test_carried_3_unknown_stem_lists_the_contracts(tmp_path):
    repo = make_refusing_checkout(tmp_path)
    with pytest.raises(ValueError) as err:
        plan_seed(repo, ["B", "Zed", "C"])
    assert str(err.value) == (
        f"--scope names Zed, which has no contract in {repo}/.ai/_directives at "
        f"{head(repo)[:12]} (contracts: A, B, C)"
    )


def test_carried_3_no_contracts_at_all_says_none(tmp_path):
    repo = init_repo(tmp_path / "bare")
    with pytest.raises(ValueError, match=r"\(contracts: none\)"):
        plan_seed(repo, ["B"])


def test_carried_3_a_stem_with_no_section_8_1_is_refused(tmp_path):
    repo = make_refusing_checkout(tmp_path)
    with pytest.raises(ValueError) as err:
        plan_seed(repo, ["B", "C"])
    assert str(err.value) == (
        f"--scope names C, whose contract at {head(repo)[:12]} declares no §8.1 owned files: "
        f"a scoped build carries only declared files"
    )


def test_carried_3_a_carried_directives_missing_file_is_refused(tmp_path):
    repo = make_refusing_checkout(tmp_path)
    with pytest.raises(ValueError) as err:
        plan_seed(repo, ["B"])
    assert str(err.value) == (
        f"{repo} at {head(repo)[:12]} lacks 1 file(s) a carried directive's §8.1 lists: "
        f"delta_console/gone.py; seed from a tree that holds them"
    )


def test_carried_3_a_directory_with_no_entry_is_lacking(tmp_path):
    repo = make_checkout(tmp_path)
    write(repo, ".ai/_directives/A.contract.md", contract(["delta_console/a.py", "docs/"], "A"))
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "A declares an empty directory")
    with pytest.raises(ValueError, match=r"lacks 1 file\(s\).*: docs/;"):
        plan_seed(repo, ["B"])


def test_carried_3_refusals_come_in_order_and_write_nothing(tmp_path):
    repo = make_refusing_checkout(tmp_path)
    entries = sorted(os.listdir(tmp_path))
    for scope, text in ((["B", "Zed", "C"], "has no contract"), (["B", "C"], "declares no §8.1"),
                        (["B"], "lacks 1 file(s)")):
        with pytest.raises(ValueError, match=text.replace("(", r"\(").replace(")", r"\)")):
            plan_seed(repo, scope)
        assert sorted(os.listdir(tmp_path)) == entries
        assert status(repo) == ""


# --- 4: apply_seed and seed_record -----------------------------------------------------------


def test_carried_4_apply_seed_writes_blobs_modes_listing_and_one_commit(tmp_path):
    repo = make_checkout(tmp_path)
    build = make_build(tmp_path)
    plan = plan_seed(repo, ["B"])
    (repo / "delta_console" / "a.py").write_text("A = 'uncommitted'\n")
    before = len(log(build).splitlines())

    commit = apply_seed(build, plan)

    assert (build / "delta_console/a.py").read_text() == "A = 1\n"
    assert (build / "tests/test_a.py").read_text() == "def test_a():\n    pass\n"
    assert os.access(build / "delta_console/a.py", os.X_OK)
    assert not os.access(build / "tests/test_a.py", os.X_OK)
    assert not (build / "delta_console/b.py").exists()
    assert (build / CARRIED_LISTING).read_text() == (
        f"{blob_of(repo, 'delta_console/a.py')}  delta_console/a.py\n"
        f"{blob_of(repo, 'tests/test_a.py')}  tests/test_a.py\n"
    )
    assert commit == head(build)
    assert len(log(build).splitlines()) == before + 1
    assert git(build, "log", "-1", "--format=%s").stdout.strip() == "seed: carry 2 file(s) for B"
    trailers = git(build, "log", "-1", "--format=%(trailers:only,unfold)").stdout
    assert f"Seed-Source: {head(repo)}\n" in trailers and "Seed-Scope: B\n" in trailers
    assert status(build) == ""
    assert git(build, "ls-tree", "HEAD", "delta_console/a.py").stdout.startswith("100755")
    assert seed_record(build) == SeedRecord(commit=commit, source=head(repo), scope=["B"])


def test_carried_4_apply_seed_overwrites_what_the_template_placed(tmp_path):
    repo = make_checkout(tmp_path)
    build = make_build(tmp_path)
    commit_file(build, "tests/test_a.py", "template placeholder\n")
    apply_seed(build, plan_seed(repo, ["B"]))
    assert (build / "tests/test_a.py").read_text() == "def test_a():\n    pass\n"


def test_carried_4_seed_record_is_none_without_a_seed_commit(tmp_path):
    assert seed_record(make_build(tmp_path)) is None


def test_carried_4_a_later_seed_wins_over_the_first(tmp_path):
    repo = make_checkout(tmp_path)
    build = make_build(tmp_path)
    first = apply_seed(build, plan_seed(repo, ["B"]))
    newer = commit_file(repo, "delta_console/b.py", "B = 2\n")
    second = apply_seed(build, plan_seed(repo, ["A"]))
    record = seed_record(build)
    assert second != first
    assert record == SeedRecord(commit=second, source=newer, scope=["A"])


def test_carried_4_a_failing_git_step_names_the_step(tmp_path):
    repo = make_checkout(tmp_path)
    plan = plan_seed(repo, ["B"])
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    with pytest.raises(RuntimeError, match="git add failed in"):
        apply_seed(not_a_repo, plan)


# --- 5: carried_changes ----------------------------------------------------------------------


def seeded_build(tmp_path):
    repo = make_checkout(tmp_path)
    build = make_build(tmp_path)
    apply_seed(build, plan_seed(repo, ["B"]))
    return build


def test_carried_5_carried_changes_reports_edits_and_removals_sorted(tmp_path):
    build = seeded_build(tmp_path)
    assert carried_changes(build) == []
    assert check_carried(build) == (2, [])
    (build / "delta_console/a.py").write_text("A = 'edited'\n")
    (build / "tests/test_a.py").unlink()
    assert carried_changes(build) == ["delta_console/a.py", "tests/test_a.py (missing)"]
    assert check_carried(build) == (2, ["delta_console/a.py", "tests/test_a.py (missing)"])


def test_carried_5_a_build_with_no_listing_has_no_changes(tmp_path):
    build = make_build(tmp_path)
    assert carried_paths(build) == []
    assert carried_changes(build) == []
    assert check_carried(build) == (0, [])


def test_carried_5_carried_paths_splits_at_the_first_two_spaces(tmp_path):
    build = make_build(tmp_path)
    (build / ".ai").mkdir()
    (build / CARRIED_LISTING).write_text("abc  dir/with space.txt\n\n def  x.py \n")
    assert carried_paths(build) == [("abc", "dir/with space.txt"), ("def", "x.py")]


def test_carried_5_one_hash_object_for_all_paths(tmp_path, monkeypatch):
    build = seeded_build(tmp_path)
    real = subprocess.run
    calls = []

    def spy(argv, *args, **kwargs):
        calls.append(list(argv))
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(seed.subprocess, "run", spy)
    assert carried_changes(build) == []
    assert calls == [["git", "hash-object", "--stdin-paths"]]


def test_carried_5_every_path_missing_runs_no_hash_object(tmp_path, monkeypatch):
    build = seeded_build(tmp_path)
    (build / "delta_console/a.py").unlink()
    (build / "tests/test_a.py").unlink()
    real = subprocess.run
    calls = []
    monkeypatch.setattr(
        seed.subprocess, "run", lambda argv, *a, **k: calls.append(argv) or real(argv, *a, **k)
    )
    assert carried_changes(build) == ["delta_console/a.py (missing)", "tests/test_a.py (missing)"]
    assert calls == []


# --- 6: init --scope -------------------------------------------------------------------------


class Boundary:
    """`preflight`, `run_script` and the installs replaced; `calls` holds them in order."""

    def __init__(self, monkeypatch):
        self.calls: list[tuple] = []
        self.log_at_install: list[str] | None = None

        def preflight(root, key):
            self.calls.append(("preflight", key))

        async def run_script(root, key, args, on_line):
            self.calls.append(("run_script", key))
            target = Path(root) / "data" / args[1]
            target.mkdir(parents=True)
            (target / "scaffolded.txt").write_text("scaffold\n")
            init_repo(target, commit=False)
            return 0

        async def venv_install(target, on_line):
            self.calls.append(("venv_install", Path(target)))
            self.log_at_install = git(target, "log", "--format=%s").stdout.splitlines()
            return 0

        monkeypatch.setattr(workflows, "preflight", preflight)
        monkeypatch.setattr(workflows, "run_script", run_script)
        monkeypatch.setattr(workflows, "venv_install", venv_install)


def make_root(tmp_path):
    root = tmp_path / "root"
    (root / "data").mkdir(parents=True)
    return root


def run_init(root, **kwargs):
    import asyncio

    return asyncio.run(workflows.cmd_init("b1", root, **kwargs))


def test_carried_6_scope_without_source_is_refused_before_preflight_through_main(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(
        cli, "discover_commands", lambda registry, package=None: core.register(registry) or ["core"]
    )
    root = make_root(tmp_path)
    spy = Boundary(monkeypatch)
    rc = cli.main(["init", "b1", "--scope", "B", "--framework-root", str(root)])
    assert rc == 2
    assert (
        "error: --scope needs --source: a scoped build is seeded from a checkout"
        in capsys.readouterr().err
    )
    assert spy.calls == []
    assert not (root / "data" / "b1").exists()


def test_carried_6_the_init_leaf_passes_scope_through(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cli, "discover_commands", lambda registry, package=None: core.register(registry) or ["core"]
    )
    seen = []

    async def fake_init(*args, **kwargs):
        seen.append(kwargs)
        return 0

    monkeypatch.setattr(core, "cmd_init", fake_init)
    root = make_root(tmp_path)
    cli.main(["init", "b1", "--source", "s", "--scope", "B,C", "--framework-root", str(root)])
    assert seen[0]["scope"] == "B,C"


def test_carried_6_an_unknown_stem_runs_no_script_and_makes_no_build(tmp_path, monkeypatch):
    repo = make_checkout(tmp_path)
    root = make_root(tmp_path)
    spy = Boundary(monkeypatch)
    with pytest.raises(ValueError, match="--scope names Zed, which has no contract"):
        run_init(root, source=str(repo), scope="B,Zed")
    assert spy.calls == []
    assert not (root / "data" / "b1").exists()


def test_carried_6_the_seed_follows_the_scaffold_commit_and_precedes_the_install(
    tmp_path, monkeypatch, capsys
):
    repo = make_checkout(tmp_path)
    root = make_root(tmp_path)
    spy = Boundary(monkeypatch)
    assert run_init(root, source=str(repo), scope="B") == 0
    target = root / "data" / "b1"
    assert [call[0] for call in spy.calls] == ["preflight", "run_script", "venv_install"]
    assert spy.log_at_install == ["seed: carry 2 file(s) for B", "chore: initial project scaffold"]
    out = capsys.readouterr().out
    line = (
        f"seeded 2 carried file(s) for B from {repo.resolve()} at {head(repo)[:12]}: "
        f"{head(target)[:12]}"
    )
    assert line in out.splitlines()
    assert (target / "delta_console/a.py").read_text() == "A = 1\n"
    assert out.rstrip().endswith("Next: deltactl plan")


def test_carried_6_a_build_that_is_no_repository_refuses_the_seed(tmp_path, monkeypatch):
    repo = make_checkout(tmp_path)
    root = make_root(tmp_path)
    Boundary(monkeypatch)
    plain = []

    async def run_script(root_, key, args, on_line):
        target = Path(root_) / "data" / args[1]
        target.mkdir(parents=True)
        plain.append(target)
        return 0

    monkeypatch.setattr(workflows, "run_script", run_script)
    with pytest.raises(RuntimeError, match="is not a git repository: a scoped build needs"):
        run_init(root, source=str(repo), scope="B")
    assert not (plain[0] / "delta_console").exists()
