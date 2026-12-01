"""Scoped builds: the seed and the carried paths (DeltaConsoleCore §4.9, REQUIRED 1–6, 12, 14, 17)."""

from __future__ import annotations

import io
import os
import shutil
from pathlib import Path

import pytest

from delta_console import workflows
from delta_console.cli import main
from delta_console.gate import ARCHIVE_DIR, RUNS_DIR, cmd_gate_run
from delta_console.gitflow import SCAFFOLD_COMMIT_SUBJECT
from delta_console.layout import LayoutResult
from delta_console.seed import (
    CARRIED_LISTING,
    SeedPlan,
    SeedRecord,
    apply_seed,
    carried_changes,
    carried_paths,
    check_carried,
    parse_scope,
    plan_seed,
    seed_record,
)
from tests.gitrepo import commit_file, git, head, init_repo, status

GIT_BIN = shutil.which("git")
FENCE = "```"
NAME = "b1"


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
        monkeypatch.setenv(key, "seed test")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "seed@test.invalid")


# --------------------------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------------------------


def contract(owned: list[str] | None = None) -> str:
    """A contract whose §8.1 holds `owned` (None: no §8.1)."""
    parts = ["# Contract\n", "## 8. Layout\n"]
    if owned is not None:
        parts.append(
            "### 8.1 Owned files\n\n" + FENCE + "text\n" + "".join(f"{p}\n" for p in owned) + FENCE + "\n"
        )
    parts.append("## 9. After\n")
    return "\n".join(parts)


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


A_OWNS = ["delta_console/a.py", "tests/"]
B_OWNS = ["delta_console/b.py"]


def make_checkout(tmp_path: Path, *, a_owns: list[str] = A_OWNS, extra: dict[str, str] | None = None) -> Path:
    """A checkout with contracts A and B, their files committed; `tests/run.sh` is executable."""
    source = init_repo(tmp_path / "checkout")
    write(source, ".ai/_directives/A.contract.md", contract(a_owns))
    write(source, ".ai/_directives/B.contract.md", contract(B_OWNS))
    write(source, "delta_console/a.py", "A = 'committed'\n")
    write(source, "delta_console/b.py", "B = 'committed'\n")
    run = write(source, "tests/run.sh", "#!/bin/sh\necho run\n")
    run.chmod(0o755)
    for rel, text in (extra or {}).items():
        write(source, rel, text)
    git(source, "add", "-A")
    git(source, "commit", "-m", "the checkout")
    return source


def blob_of(repo: Path, rel: str, commit: str = "HEAD") -> str:
    return git(repo, "rev-parse", f"{commit}:{rel}").stdout.strip()


def subjects(repo: Path) -> list[str]:
    return git(repo, "log", "--format=%s").stdout.splitlines()


# --------------------------------------------------------------------------------------------
# 1: parse_scope
# --------------------------------------------------------------------------------------------


def test_01_parse_scope():
    assert parse_scope("Release, Cycle,,Release") == ["Release", "Cycle"]
    assert parse_scope("Cycle,Release") == ["Cycle", "Release"]
    with pytest.raises(ValueError) as caught:
        parse_scope(" , ")
    assert str(caught.value) == "--scope names no directive"


# --------------------------------------------------------------------------------------------
# 2, 3, 14: plan_seed
# --------------------------------------------------------------------------------------------


def test_02_plan_seed_carries_the_other_directives_files(tmp_path):
    source = make_checkout(tmp_path, extra={"tests/sub/test_a.py": "x = 1\n", "README2.md": "free\n"})
    plan = plan_seed(source, ["B"])
    assert plan.source == source
    assert plan.head == head(source)
    assert plan.scope == ["B"]
    assert plan.carried == [
        ("delta_console/a.py", "100644", blob_of(source, "delta_console/a.py")),
        ("tests/run.sh", "100755", blob_of(source, "tests/run.sh")),
        ("tests/sub/test_a.py", "100644", blob_of(source, "tests/sub/test_a.py")),
    ]
    assert all(path != "delta_console/b.py" for path, _, _ in plan.carried)

    write(source, "delta_console/a.py", "A = 'uncommitted'\n")
    assert plan_seed(source, ["B"]) == plan


def test_03_unknown_stem_is_refused_listing_the_contracts(tmp_path):
    source = make_checkout(tmp_path)
    with pytest.raises(ValueError) as caught:
        plan_seed(source, ["B", "Zed"])
    assert str(caught.value) == (
        f"--scope names Zed, which has no contract in {source}/.ai/_directives at "
        f"{head(source)[:12]} (contracts: A, B)"
    )


def test_03_stem_whose_contract_has_no_owned_files_is_refused(tmp_path):
    source = make_checkout(tmp_path, extra={".ai/_directives/C.contract.md": contract(None)})
    with pytest.raises(ValueError) as caught:
        plan_seed(source, ["C"])
    assert str(caught.value) == (
        f"--scope names C, whose contract at {head(source)[:12]} declares no §8.1 owned files: "
        "a scoped build carries only declared files"
    )


def test_03_carried_directive_missing_a_declared_file_is_refused(tmp_path):
    source = make_checkout(tmp_path, a_owns=["delta_console/a.py", "tests/", "docs/", "delta_console/gone.py"])
    with pytest.raises(ValueError) as caught:
        plan_seed(source, ["B"])
    assert str(caught.value) == (
        f"{source} at {head(source)[:12]} lacks 2 file(s) a carried directive's §8.1 lists: "
        "delta_console/gone.py, docs/; seed from a tree that holds them"
    )
    # B's own declared files are rebuilt, not carried: B lacking one is no refusal.
    assert plan_seed(source, ["A", "B"]).carried == []


def test_14_plan_seed_reads_contracts_at_head_never_the_working_tree(tmp_path):
    source = make_checkout(tmp_path)
    before = plan_seed(source, ["B"])
    write(source, ".ai/_directives/A.contract.md", contract(["delta_console/a.py"]))
    write(source, ".ai/_directives/C.contract.md", contract(["delta_console/c.py"]))
    write(source, "delta_console/c.py", "C = 1\n")
    after = plan_seed(source, ["B"])
    assert after == before
    assert ("tests/run.sh", "100755", blob_of(source, "tests/run.sh")) in after.carried
    with pytest.raises(ValueError) as caught:
        plan_seed(source, ["C"])
    assert str(caught.value) == (
        f"--scope names C, which has no contract in {source}/.ai/_directives at "
        f"{head(source)[:12]} (contracts: A, B)"
    )


# --------------------------------------------------------------------------------------------
# 4, 5: apply_seed, seed_record, carried_changes
# --------------------------------------------------------------------------------------------


def seeded_build(tmp_path: Path) -> tuple[Path, Path, SeedPlan, str]:
    """A checkout, a build seeded from it for scope B, the plan and the seed commit."""
    source = make_checkout(tmp_path)
    build = init_repo(tmp_path / "build")
    commit_file(build, "delta_console/a.py", "A = 'template'\n", "template")
    plan = plan_seed(source, ["B"])
    write(source, "delta_console/a.py", "A = 'uncommitted in the checkout'\n")
    commit = apply_seed(build, plan)
    return source, build, plan, commit


def test_04_apply_seed_writes_from_the_objects_and_commits_once(tmp_path):
    source, build, plan, commit = seeded_build(tmp_path)
    assert commit == head(build)
    assert (build / "delta_console/a.py").read_text() == "A = 'committed'\n"
    assert (build / "tests/run.sh").read_text() == "#!/bin/sh\necho run\n"
    assert os.access(build / "tests/run.sh", os.X_OK)
    assert not os.access(build / "delta_console/a.py", os.X_OK)
    assert not (build / "delta_console/b.py").exists()
    assert (build / CARRIED_LISTING).read_text() == (
        f"{blob_of(source, 'delta_console/a.py')}  delta_console/a.py\n"
        f"{blob_of(source, 'tests/run.sh')}  tests/run.sh\n"
    )
    assert subjects(build) == ["seed: carry 2 file(s) for B", "template", "base"]
    body = git(build, "log", "-1", "--format=%B").stdout
    assert f"Seed-Source: {plan.head}\nSeed-Scope: B" in body
    trailer = git(build, "log", "-1", "--format=%(trailers:key=Seed-Source,valueonly)").stdout.strip()
    assert trailer == plan.head
    assert status(build) == ""
    assert git(build, "ls-files", "-s", "tests/run.sh").stdout.startswith("100755 ")

    assert seed_record(build) == SeedRecord(commit=commit, source=plan.head, scope=["B"])
    commit_file(build, "later.txt", "later\n", "a later commit")
    git(build, "commit", "--allow-empty", "-m", "seed: not a seed", "-m", "Other: x")
    assert seed_record(build) == SeedRecord(commit=commit, source=plan.head, scope=["B"])


def test_04_seed_record_is_none_without_a_seed_commit(tmp_path):
    build = init_repo(tmp_path / "build")
    git(build, "commit", "--allow-empty", "-m", "seed: no trailer")
    commit_file(build, "x.txt", "x\n", "plain")
    assert seed_record(build) is None


def test_05_carried_changes(tmp_path):
    _, build, _, _ = seeded_build(tmp_path)
    assert carried_changes(build) == []
    assert check_carried(build) == (2, [])
    assert carried_paths(build)[1][1] == "tests/run.sh"

    (build / "delta_console/a.py").write_text("A = 'edited'\n")
    (build / "tests/run.sh").unlink()
    assert carried_changes(build) == ["delta_console/a.py", "tests/run.sh (missing)"]
    assert check_carried(build) == (2, ["delta_console/a.py", "tests/run.sh (missing)"])

    git(build, "checkout", "--", "delta_console/a.py", "tests/run.sh")
    (build / "delta_console/a.py").unlink()
    (build / "tests/run.sh").write_text("#!/bin/sh\necho edited\n")
    assert carried_changes(build) == ["delta_console/a.py (missing)", "tests/run.sh"]


def test_05_no_listing_carries_nothing(tmp_path):
    build = init_repo(tmp_path / "build")
    commit_file(build, "delta_console/a.py", "A = 1\n", "files")
    (build / "delta_console/a.py").write_text("A = 2\n")
    assert carried_paths(build) == []
    assert carried_changes(build) == []
    assert check_carried(build) == (0, [])


# --------------------------------------------------------------------------------------------
# 6: init --scope
# --------------------------------------------------------------------------------------------


class InitStubs:
    """The factory's preflight, init script and installers, recorded into one list."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.events: list[tuple] = []

    def target(self) -> Path:
        return self.root / "data" / NAME

    def preflight(self, root, key):
        self.events.append(("preflight", key))
        return root / "init.py"

    async def run_script(self, root, key, script_args, on_line):
        self.events.append(("run_script", key))
        target = self.target()
        init_repo(target, commit=False)
        write(target, "delta_console/a.py", "A = 'template'\n")
        write(target, "pyproject.toml", "[project]\nname = 'b1'\n")
        return 0

    async def venv_install(self, target_dir, on_line):
        self.events.append(("venv_install", subjects(target_dir), status(target_dir)))
        return 0

    async def host_install(self, target_dir, on_line):
        raise AssertionError("a host-direct build installs its venv")


@pytest.fixture
def stubs(tmp_path, monkeypatch):
    root = (tmp_path / "fw-root").resolve()
    (root / "data").mkdir(parents=True)
    s = InitStubs(root)
    for name in ("preflight", "run_script", "venv_install", "host_install"):
        monkeypatch.setattr(workflows, name, getattr(s, name))
    return s


def test_06_scope_without_source_exits_two_before_preflight(stubs, capsys):
    rc = main(["init", NAME, "--scope", "B", "--framework-root", str(stubs.root)])
    assert rc == 2
    assert "--scope needs --source: a scoped build is seeded from a checkout" in capsys.readouterr().err
    assert stubs.events == []


async def test_06_unknown_stem_runs_no_script_and_makes_no_build(stubs, tmp_path):
    source = make_checkout(tmp_path, extra={"scaffold/console/README.md": "template\n"})
    with pytest.raises(ValueError, match="--scope names Zed, which has no contract"):
        await workflows.cmd_init(NAME, stubs.root, source=str(source), scope="Zed")
    assert stubs.events == []
    assert not stubs.target().exists()


async def test_06_seed_commit_follows_the_scaffold_and_precedes_the_install(stubs, tmp_path, capsys):
    source = make_checkout(tmp_path, extra={"scaffold/console/README.md": "template\n"})
    rc = await workflows.cmd_init(NAME, stubs.root, source=str(source), scope="B")
    assert rc == 0
    target = stubs.target()
    seed_subject = "seed: carry 2 file(s) for B"
    assert [event[0] for event in stubs.events] == ["preflight", "run_script", "venv_install"]
    assert stubs.events[2][1] == [seed_subject, SCAFFOLD_COMMIT_SUBJECT]
    assert stubs.events[2][2] == ""
    assert subjects(target) == [seed_subject, SCAFFOLD_COMMIT_SUBJECT]
    assert (target / "delta_console/a.py").read_text() == "A = 'committed'\n"
    seed = head(target)
    line = f"seeded 2 carried file(s) for B from {source} at {head(source)[:12]}: {seed[:12]}"
    assert line in capsys.readouterr().out.splitlines()


async def test_06_seed_needs_a_repository(stubs, tmp_path, monkeypatch):
    source = make_checkout(tmp_path, extra={"scaffold/console/README.md": "template\n"})

    async def no_git_init(root, key, script_args, on_line):
        stubs.events.append(("run_script", key))
        stubs.target().mkdir(parents=True)
        return 0

    monkeypatch.setattr(workflows, "run_script", no_git_init)
    with pytest.raises(RuntimeError) as caught:
        await workflows.cmd_init(NAME, stubs.root, source=str(source), scope="B")
    assert str(caught.value) == (
        f"{stubs.target()} is not a git repository: a scoped build needs its seed commit"
    )
    assert [event[0] for event in stubs.events] == ["preflight", "run_script"]


# --------------------------------------------------------------------------------------------
# 12, 17: the gate's carried step
# --------------------------------------------------------------------------------------------


RAN = "open('ran.marker', 'w').close()\nprint('script output line')\n"


def gate_build(tmp_path: Path) -> tuple[Path, Path]:
    root = (tmp_path / "fw-root").resolve()
    build = root / "data" / NAME
    (build / "scripts").mkdir(parents=True)
    (build / "scripts" / "verify_sd01_a.py").write_text(RAN)
    (build / "data" / "subj").mkdir(parents=True)
    return root, build


class Recorder:
    def __init__(self, result):
        self.result = result
        self.calls: list[tuple] = []

    def __call__(self, *args):
        self.calls.append(args)
        return self.result


def clean_layout() -> Recorder:
    return Recorder(LayoutResult(source="S at 0123456789ab", directives=["Core"], owned=1, violations=[]))


def test_12_gate_run_carried_change_runs_no_script(tmp_path):
    root, build = gate_build(tmp_path)
    changed = Recorder((2, ["delta_console/a.py"]))
    out = io.StringIO()
    assert cmd_gate_run(root, NAME, out=out, running=lambda: [], layout=clean_layout(), carried=changed) == 1
    assert changed.calls == [(build,)]
    lines = out.getvalue().splitlines()
    assert lines[-2:] == [
        "[deltactl gate] carried: delta_console/a.py",
        "[deltactl gate] FAILED carried check: 1 path(s) changed; no gate script run",
    ]
    assert not (build / "ran.marker").exists()
    assert (build / "data" / "subj").is_dir() and not (build / "data" / ARCHIVE_DIR).exists()
    assert not (build / RUNS_DIR / "RUNS.md").exists()
    assert not (build / RUNS_DIR / "RUNNING").exists()


def test_12_gate_run_unchanged_and_unseeded_builds_run_the_scripts(tmp_path):
    root, build = gate_build(tmp_path)
    out = io.StringIO()
    rc = cmd_gate_run(
        root, NAME, out=out, running=lambda: [], archive=False, layout=clean_layout(), carried=Recorder((2, []))
    )
    assert rc == 0
    lines = out.getvalue().splitlines()
    unchanged = "[deltactl gate] carried: 2 carried path(s) unchanged since the seed"
    assert unchanged in lines
    assert lines.index(unchanged) < lines.index("script output line")
    assert (build / "ran.marker").exists()

    (build / "ran.marker").unlink()
    out = io.StringIO()
    rc = cmd_gate_run(
        root, NAME, out=out, running=lambda: [], archive=False, layout=clean_layout(), carried=Recorder((0, []))
    )
    assert rc == 0
    lines = out.getvalue().splitlines()
    nothing = "[deltactl gate] carried: not a seeded build; nothing checked"
    assert nothing in lines
    assert lines.index(nothing) < lines.index("script output line")
    assert (build / "ran.marker").exists()


def test_12_layout_failure_comes_before_the_carried_step(tmp_path):
    root, build = gate_build(tmp_path)
    failing = Recorder(LayoutResult(source="S", directives=["Core"], owned=1, violations=["x: v"]))
    changed = Recorder((1, ["delta_console/a.py"]))
    out = io.StringIO()
    assert cmd_gate_run(root, NAME, out=out, running=lambda: [], layout=failing, carried=changed) == 1
    assert changed.calls == []
    assert "carried" not in out.getvalue()


def test_17_run_lock_comes_before_both_checks(tmp_path):
    root, build = gate_build(tmp_path)
    lock = build / RUNS_DIR / "RUNNING"
    lock.parent.mkdir(parents=True)
    lock.write_text("4242\n")
    failing = Recorder(LayoutResult(source="S", directives=["Core"], owned=1, violations=["x: v"]))
    changed = Recorder((1, ["delta_console/a.py"]))
    out = io.StringIO()
    with pytest.raises(RuntimeError, match="4242"):
        cmd_gate_run(
            root, NAME, out=out, running=lambda: [], alive=lambda pid: True, layout=failing, carried=changed
        )
    assert failing.calls == [] and changed.calls == []
    assert "layout" not in out.getvalue() and "carried" not in out.getvalue()
    assert lock.read_text() == "4242\n"
    assert not (build / "ran.marker").exists()
