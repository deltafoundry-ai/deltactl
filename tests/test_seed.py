"""§4.9 1–6, 14: the seed, the carried listing and `init --scope`, on git repositories the tests make."""

import os
import subprocess
from pathlib import Path

import pytest

from delta_console.cli import main
from delta_console.seed import (
    CARRIED_LISTING,
    SeedPlan,
    apply_seed,
    carried_changes,
    carried_paths,
    check_carried,
    parse_scope,
    plan_seed,
    seed_record,
)
from delta_console.workflows import cmd_init
from tests.gitrepo import commit_file, git, head, init_repo, status


def contract(owned, extra=""):
    lines = ["# Contract", "", "## 4.1 Behaviour", "", "text", "", "## 8.1 Owned files", "", "```"]
    lines += owned
    lines += ["```", ""]
    return "\n".join(lines) + extra


def make_source(tmp_path, name="src"):
    """Contracts A (`delta_console/a.py`, `tests/`) and B (`delta_console/b.py`), all committed."""
    src = init_repo((tmp_path / name).resolve(), commit=False)
    directives = src / ".ai" / "_directives"
    directives.mkdir(parents=True)
    (directives / "A.contract.md").write_text(contract(["delta_console/a.py", "tests/"]))
    (directives / "B.contract.md").write_text(contract(["delta_console/b.py"]))
    (src / "delta_console").mkdir()
    (src / "delta_console" / "a.py").write_bytes(b"a = 1\n")
    (src / "delta_console" / "b.py").write_bytes(b"b = 1\n")
    (src / "tests").mkdir()
    (src / "tests" / "test_a.py").write_bytes(b"def test_a(): pass\n")
    (src / "tests" / "sub").mkdir()
    (src / "tests" / "sub" / "run.sh").write_bytes(b"#!/bin/sh\n")
    (src / "tests" / "sub" / "run.sh").chmod(0o755)
    git(src, "add", "-A")
    git(src, "commit", "-m", "tree")
    return src


def blob_of(repo, path):
    return git(repo, "rev-parse", f"HEAD:{path}").stdout.strip()


def make_build(tmp_path, name="build"):
    return init_repo((tmp_path / name).resolve())


def seeded(tmp_path, scope=("B",)):
    src = make_source(tmp_path)
    build = make_build(tmp_path)
    apply_seed(build, plan_seed(src, list(scope)))
    return src, build


# ---- 1 ----------------------------------------------------------------------------------------


def test_1_parse_scope_dedupes_in_order_and_strips():
    assert parse_scope("Release, Cycle,,Release") == ["Release", "Cycle"]
    assert parse_scope("B") == ["B"]


def test_1_parse_scope_refuses_no_stem():
    with pytest.raises(ValueError, match="^--scope names no directive$"):
        parse_scope(" , ")
    with pytest.raises(ValueError, match="--scope names no directive"):
        parse_scope("")


# ---- 2 ----------------------------------------------------------------------------------------


def test_2_plan_carries_the_other_directives_files_with_blob_and_mode(tmp_path):
    src = make_source(tmp_path)
    plan = plan_seed(src, ["B"])
    assert plan.head == head(src) and plan.source == src and plan.scope == ["B"]
    assert plan.carried == [
        ("delta_console/a.py", "100644", blob_of(src, "delta_console/a.py")),
        ("tests/sub/run.sh", "100755", blob_of(src, "tests/sub/run.sh")),
        ("tests/test_a.py", "100644", blob_of(src, "tests/test_a.py")),
    ]
    assert "delta_console/b.py" not in [path for path, _, _ in plan.carried]


def test_2_an_uncommitted_edit_changes_nothing_in_the_plan(tmp_path):
    src = make_source(tmp_path)
    before = plan_seed(src, ["B"])
    (src / "delta_console" / "a.py").write_text("a = 'edited'\n")
    (src / "tests" / "new.py").write_text("untracked\n")
    assert plan_seed(src, ["B"]) == before


def test_2_scope_a_carries_b_instead(tmp_path):
    src = make_source(tmp_path)
    assert [path for path, _, _ in plan_seed(src, ["A"]).carried] == ["delta_console/b.py"]


# ---- 3 ----------------------------------------------------------------------------------------


def make_refusing_source(tmp_path):
    """A also owns a missing `delta_console/gone.py`; C has no §8.1."""
    src = make_source(tmp_path)
    directives = src / ".ai" / "_directives"
    (directives / "A.contract.md").write_text(
        contract(["delta_console/a.py", "tests/", "delta_console/gone.py"])
    )
    (directives / "C.contract.md").write_text("# Contract\n\n## 4.1 Behaviour\n\ntext\n")
    git(src, "add", "-A")
    git(src, "commit", "-m", "more contracts")
    return src


def test_3_an_unknown_stem_lists_the_contracts(tmp_path):
    src = make_refusing_source(tmp_path)
    with pytest.raises(ValueError) as caught:
        plan_seed(src, ["B", "Zed", "C"])
    assert str(caught.value) == (
        f"--scope names Zed, which has no contract in {src}/.ai/_directives at {head(src)[:12]} "
        "(contracts: A, B, C)"
    )


def test_3_a_stem_with_no_section_8_1_is_refused(tmp_path):
    src = make_refusing_source(tmp_path)
    with pytest.raises(ValueError) as caught:
        plan_seed(src, ["B", "C"])
    assert str(caught.value) == (
        f"--scope names C, whose contract at {head(src)[:12]} declares no §8.1 owned files: "
        "a scoped build carries only declared files"
    )


def test_3_a_carried_directives_missing_file_is_refused(tmp_path):
    src = make_refusing_source(tmp_path)
    with pytest.raises(ValueError) as caught:
        plan_seed(src, ["B"])
    assert str(caught.value) == (
        f"{src} at {head(src)[:12]} lacks 1 file(s) a carried directive's §8.1 lists: "
        "delta_console/gone.py; seed from a tree that holds them"
    )


def test_3_a_declared_directory_with_nothing_under_it_is_lacking(tmp_path):
    src = make_source(tmp_path)
    git(src, "rm", "-r", "-q", "tests")
    git(src, "commit", "-m", "drop tests")
    with pytest.raises(ValueError, match=r"lacks 1 file\(s\).*: tests/;"):
        plan_seed(src, ["B"])


def test_3_a_refusal_writes_nothing(tmp_path):
    src = make_refusing_source(tmp_path)
    listing = sorted(os.listdir(src.parent))
    for scope in (["B", "Zed", "C"], ["B", "C"], ["B"]):
        with pytest.raises(ValueError):
            plan_seed(src, scope)
        assert sorted(os.listdir(src.parent)) == listing
        assert status(src) == ""


# ---- 4 ----------------------------------------------------------------------------------------


def test_4_apply_seed_writes_the_objects_modes_listing_and_one_commit(tmp_path):
    src = make_source(tmp_path)
    plan = plan_seed(src, ["B"])
    (src / "delta_console" / "a.py").write_text("a = 'uncommitted'\n")  # never copied
    build = make_build(tmp_path)
    before = head(build)
    commit = apply_seed(build, plan)
    assert (build / "delta_console" / "a.py").read_bytes() == b"a = 1\n"
    assert os.access(build / "tests" / "sub" / "run.sh", os.X_OK)
    assert not os.access(build / "tests" / "test_a.py", os.X_OK)
    assert not (build / "delta_console" / "b.py").exists()
    assert (build / CARRIED_LISTING).read_text() == (
        f"{blob_of(src, 'delta_console/a.py')}  delta_console/a.py\n"
        f"{blob_of(src, 'tests/sub/run.sh')}  tests/sub/run.sh\n"
        f"{blob_of(src, 'tests/test_a.py')}  tests/test_a.py\n"
    )
    assert commit == head(build) and git(build, "rev-list", "--count", f"{before}..HEAD").stdout.strip() == "1"
    assert git(build, "log", "-1", "--format=%s").stdout.strip() == "seed: carry 3 file(s) for B"
    trailers = git(build, "log", "-1", "--format=%(trailers:only,unfold)").stdout
    assert f"Seed-Source: {plan.head}" in trailers and "Seed-Scope: B" in trailers
    assert status(build) == ""
    assert status(src) == " M delta_console/a.py\n"  # the source holds only the test's own edit
    assert seed_record(build).commit == commit
    assert seed_record(build).source == plan.head and seed_record(build).scope == ["B"]


def test_4_apply_seed_replaces_an_existing_file(tmp_path):
    src = make_source(tmp_path)
    build = make_build(tmp_path)
    commit_file(build, "delta_console/a.py", "a = 'scaffold'\n")
    apply_seed(build, plan_seed(src, ["B"]))
    assert (build / "delta_console" / "a.py").read_bytes() == b"a = 1\n"


def test_4_a_build_with_no_seed_commit_has_no_record(tmp_path):
    build = make_build(tmp_path)
    commit_file(build, "seed.txt", "x\n", "seed-ish but no prefix")
    assert seed_record(build) is None


def test_4_a_second_seed_gives_the_newer_commit_and_scope(tmp_path):
    src = make_source(tmp_path)
    build = make_build(tmp_path)
    first = apply_seed(build, plan_seed(src, ["B"]))
    commit_file(build, "work.txt", "later\n")
    second = apply_seed(build, plan_seed(src, ["A"]))
    record = seed_record(build)
    assert record.commit == second != first and record.scope == ["A"]
    commit_file(build, "after.txt", "x\n")
    assert seed_record(build).commit == second


def test_4_the_seed_writes_nothing_into_the_source(tmp_path):
    src = make_source(tmp_path)
    log_before = git(src, "log", "--all", "--format=%H").stdout
    apply_seed(make_build(tmp_path), plan_seed(src, ["B"]))
    assert status(src) == ""
    assert git(src, "log", "--all", "--format=%H").stdout == log_before
    assert not (src / CARRIED_LISTING).exists()


def test_4_a_failed_add_names_git_and_the_build(tmp_path):
    src = make_source(tmp_path)
    plan = plan_seed(src, ["B"])
    build = make_build(tmp_path)
    (build / ".git" / "index.lock").write_text("")
    with pytest.raises(RuntimeError, match=r"^git add failed in .*build: "):
        apply_seed(build, plan)


# ---- 5 ----------------------------------------------------------------------------------------


def test_5_a_clean_seeded_build_has_no_changes(tmp_path):
    _, build = seeded(tmp_path)
    assert carried_changes(build) == []
    assert check_carried(build) == (3, [])
    assert carried_paths(build)[0][1] == "delta_console/a.py"


def test_5_an_edit_and_a_removal_are_listed_sorted(tmp_path):
    _, build = seeded(tmp_path)
    (build / "tests" / "test_a.py").write_text("changed\n")
    (build / "delta_console" / "a.py").unlink()
    assert carried_changes(build) == ["delta_console/a.py (missing)", "tests/test_a.py"]
    assert check_carried(build) == (3, ["delta_console/a.py (missing)", "tests/test_a.py"])
    (build / "tests" / "test_a.py").write_bytes(b"def test_a(): pass\n")
    assert carried_changes(build) == ["delta_console/a.py (missing)"]


def test_5_a_build_with_no_listing_checks_nothing(tmp_path):
    build = make_build(tmp_path)
    assert carried_paths(build) == [] and carried_changes(build) == []
    assert check_carried(build) == (0, [])


def test_5_the_check_runs_one_hash_object_for_all_paths(tmp_path, monkeypatch):
    _, build = seeded(tmp_path)
    calls = []
    real = subprocess.run

    def spy(args, *a, **kw):
        calls.append(list(args))
        return real(args, *a, **kw)

    monkeypatch.setattr("delta_console.seed.subprocess.run", spy)
    assert carried_changes(build) == []
    assert calls == [["git", "hash-object", "--stdin-paths"]]


def test_5_missing_files_alone_run_no_hash_object(tmp_path, monkeypatch):
    _, build = seeded(tmp_path)
    for _, path in carried_paths(build):
        (build / path).unlink()
    calls = []
    monkeypatch.setattr("delta_console.seed.subprocess.run", lambda *a, **k: calls.append(a))
    assert len(carried_changes(build)) == 3 and calls == []


# ---- 6 ----------------------------------------------------------------------------------------


class Boundary:
    def __init__(self):
        self.events = []
        self.seen_at_install = None


@pytest.fixture
def boundary(monkeypatch, tmp_path):
    spy = Boundary()

    def preflight(root, key):
        spy.events.append("preflight")
        return root / "script.py"

    async def run_script(root, key, args, on_line):
        spy.events.append("script")
        target = root / "data" / args[args.index("--name") + 1]
        init_repo(target, commit=False)
        (target / "scaffold.txt").write_text("scaffold\n")
        return 0

    async def venv_install(target_dir, on_line):
        spy.events.append("install")
        spy.seen_at_install = git(target_dir, "log", "--format=%s").stdout.splitlines()
        return 0

    monkeypatch.setattr("delta_console.workflows.preflight", preflight)
    monkeypatch.setattr("delta_console.workflows.run_script", run_script)
    monkeypatch.setattr("delta_console.workflows.venv_install", venv_install)
    monkeypatch.setattr("delta_console.workflows.host_direct", lambda target: True)
    monkeypatch.chdir(tmp_path)
    return spy


def make_root(tmp_path):
    root = (tmp_path / "fw").resolve()
    (root / "data").mkdir(parents=True)
    return root


def test_6_scope_without_source_is_refused_before_preflight(boundary, tmp_path, capsys):
    root = make_root(tmp_path)
    code = main(["--framework-root", str(root), "init", "b1", "--scope", "B"])
    assert code == 2
    assert "--scope needs --source: a scoped build is seeded from a checkout" in capsys.readouterr().err
    assert boundary.events == [] and not (root / "data" / "b1").exists()


def test_6_an_unknown_stem_runs_no_script_and_makes_no_build(boundary, tmp_path, capsys):
    root = make_root(tmp_path)
    src = make_source(tmp_path)
    (src / "scaffold" / "t").mkdir(parents=True)
    (src / "scaffold" / "t" / "x.txt").write_text("x")
    code = main(["--framework-root", str(root), "init", "b1", "--source", str(src), "--scope", "Zed"])
    assert code == 2
    assert "--scope names Zed, which has no contract" in capsys.readouterr().err
    assert boundary.events == [] and not (root / "data" / "b1").exists()


async def test_6_the_seed_follows_the_scaffold_commit_and_precedes_the_install(boundary, tmp_path, capsys):
    root = make_root(tmp_path)
    src = make_source(tmp_path)
    (src / "scaffold" / "t").mkdir(parents=True)
    (src / "scaffold" / "t" / "x.txt").write_text("x")  # untracked: the source's HEAD is unchanged
    code = await cmd_init("b1", root, source=str(src), scope="B")
    assert code == 0
    assert boundary.events == ["preflight", "script", "install"]
    target = root / "data" / "b1"
    assert boundary.seen_at_install == ["seed: carry 3 file(s) for B", "chore: initial project scaffold"]
    commit = head(target)
    expected = f"seeded 3 carried file(s) for B from {src} at {head(src)[:12]}: {commit[:12]}"
    assert expected in capsys.readouterr().out.splitlines()
    assert (target / "delta_console" / "a.py").read_bytes() == b"a = 1\n"
    assert check_carried(target) == (3, [])


async def test_6_a_target_with_no_git_directory_refuses_before_the_install(boundary, tmp_path, monkeypatch):
    root = make_root(tmp_path)
    src = make_source(tmp_path)
    (src / "scaffold" / "t").mkdir(parents=True)
    (src / "scaffold" / "t" / "x.txt").write_text("x")

    async def bare_script(root, key, args, on_line):
        boundary.events.append("script")
        (root / "data" / "b1").mkdir(parents=True)
        return 0

    monkeypatch.setattr("delta_console.workflows.run_script", bare_script)
    with pytest.raises(RuntimeError, match="is not a git repository: a scoped build needs its seed commit"):
        await cmd_init("b1", root, source=str(src), scope="B")
    assert "install" not in boundary.events


def test_6_the_init_leaf_has_a_scope_option():
    from delta_console.cli import parse_arguments

    assert parse_arguments(["init", "b1", "--source", "s", "--scope", "A,B"]).scope == "A,B"
    assert parse_arguments(["init", "b1"]).scope is None


# ---- 14 ---------------------------------------------------------------------------------------


def test_14_the_plan_reads_contracts_at_head_never_the_working_tree(tmp_path):
    src = make_source(tmp_path)
    before = plan_seed(src, ["B"])
    directives = src / ".ai" / "_directives"
    (directives / "A.contract.md").write_text(contract(["delta_console/a.py"]))
    (directives / "C.contract.md").write_text(contract(["delta_console/c.py"]))
    assert plan_seed(src, ["B"]) == before
    assert any(path.startswith("tests/") for path, _, _ in before.carried)
    with pytest.raises(ValueError) as caught:
        plan_seed(src, ["C"])
    assert str(caught.value) == (
        f"--scope names C, which has no contract in {src}/.ai/_directives at {head(src)[:12]} "
        "(contracts: A, B)"
    )


def test_14_a_seed_plan_is_a_value(tmp_path):
    plan = plan_seed(make_source(tmp_path), ["B"])
    assert isinstance(plan, SeedPlan) and isinstance(plan.carried, list)
    assert Path(plan.source).is_dir() and len(plan.head) == 40
