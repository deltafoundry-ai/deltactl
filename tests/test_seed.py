"""§4.9's seed, the carried paths, and their place in `init` and `gate run`.

Each `test_case_NN` is the carried case of that number; the rest of the 26 are in `test_scope`.
"""

import inspect
import io
import os
import subprocess
from pathlib import Path

import pytest

from delta_console import cli, framework, workflows
from delta_console.gate import cmd_gate_run
from delta_console.layout import LayoutResult, check_layout
from delta_console.scope import scope_check
from delta_console.seed import (
    SeedRecord,
    apply_seed,
    carried_changes,
    check_carried,
    parse_scope,
    plan_seed,
    seed_record,
)
from tests.gitrepo import commit_file, git, head, init_repo, status


def refuse(*args, **kwargs):
    raise AssertionError(f"a real boundary was reached: {args}")


@pytest.fixture(autouse=True)
def _sealed(monkeypatch, tmp_path_factory, tmp_path):
    """No real `docker`, `poetry` or `claude`, no factory script, and a cwd of the test's own."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(framework, "_probe", refuse)
    monkeypatch.setattr(framework, "_stream", refuse)
    stubs = tmp_path_factory.mktemp("refusing")
    reached = stubs / "reached"
    for name in ("docker", "poetry", "claude"):
        stub = stubs / name
        stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "{reached}"\nexit 97\n')
        stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stubs}{os.pathsep}{os.environ['PATH']}")
    yield
    assert not reached.exists(), reached.read_text()


# --- Helpers -------------------------------------------------------------------------------------


def contract(*owns: str) -> str:
    """A contract whose §8.1 lists `owns`; with none given, it has no §8.1."""
    text = "# Contract\n\n## 8. Interface\n"
    if owns:
        text += "\n### 8.1 Owned\n\n```text\n" + "".join(f"{path}\n" for path in owns) + "```\n"
    return text


def write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def commit_all(repo: Path, message: str = "tree") -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)
    return head(repo)


def directive(repo: Path, stem: str, text: str) -> Path:
    return write(repo / ".ai" / "_directives" / f"{stem}.contract.md", text)


def checkout(path: Path) -> Path:
    """A owns `delta_console/a.py` and `tests/`, B owns `delta_console/b.py`; one test file runs."""
    init_repo(path, commit=False)
    directive(path, "A", contract("delta_console/a.py", "tests/"))
    directive(path, "B", contract("delta_console/b.py"))
    write(path / "delta_console" / "a.py", "A = 'committed'\n")
    write(path / "delta_console" / "b.py", "B = 1\n")
    write(path / "tests" / "test_a.py", "def test_a():\n    pass\n")
    write(path / "tests" / "deep" / "run.sh", "#!/bin/sh\n").chmod(0o755)
    write(path / "scaffold" / "console" / "README.md", "template\n")
    commit_all(path)
    return path


@pytest.fixture
def source(tmp_path):
    return checkout(tmp_path.resolve() / "checkouts" / "source")


def blob_of(repo: Path, path: str) -> str:
    return git(repo, "rev-parse", f"HEAD:{path}").stdout.strip()


def new_build(path: Path) -> Path:
    """A build as the scaffold leaves it, with a template file the seed replaces."""
    init_repo(path)
    commit_file(path, "delta_console/a.py", "A = 'template'\n")
    return path


def seeded_build(tmp_path: Path, source: Path) -> Path:
    build = new_build(tmp_path / "build")
    apply_seed(build, plan_seed(source, ["B"]))
    return build


# --- Seed parsing and planning -------------------------------------------------------------------


def test_case_01_parse_scope():
    assert parse_scope("Release, Cycle,,Release") == ["Release", "Cycle"]
    with pytest.raises(ValueError) as error:
        parse_scope(" , ")
    assert str(error.value) == "--scope names no directive"


def test_case_02_the_plan_carries_the_other_directives_files_at_head(source):
    write(source / "delta_console" / "a.py", "A = 'uncommitted'\n")

    plan = plan_seed(source, ["B"])

    assert (plan.source, plan.head, plan.scope) == (source, head(source), ["B"])
    assert plan.carried == [
        ("delta_console/a.py", "100644", blob_of(source, "delta_console/a.py")),
        ("tests/deep/run.sh", "100755", blob_of(source, "tests/deep/run.sh")),
        ("tests/test_a.py", "100644", blob_of(source, "tests/test_a.py")),
    ]
    git(source, "checkout", "--", "delta_console/a.py")
    assert plan_seed(source, ["B"]) == plan


def test_case_03_the_refusals_in_their_order(source):
    directive(source, "A", contract("delta_console/a.py", "tests/", "delta_console/gone.py"))
    directive(source, "C", contract())
    commit_all(source, "A owns a missing file, C declares none")
    at = head(source)[:12]
    listed = sorted(path.name for path in source.parent.iterdir())

    def refusal(*scope: str) -> str:
        with pytest.raises(ValueError) as error:
            plan_seed(source, list(scope))
        assert sorted(path.name for path in source.parent.iterdir()) == listed
        assert status(source) == ""
        return str(error.value)

    assert refusal("B", "Zed", "C") == (
        f"--scope names Zed, which has no contract in {source}/.ai/_directives at {at} "
        "(contracts: A, B, C)"
    )
    assert refusal("B", "C") == (
        f"--scope names C, whose contract at {at} declares no §8.1 owned files: a scoped build "
        "carries only declared files"
    )
    assert refusal("B") == (
        f"{source} at {at} lacks 1 file(s) a carried directive's §8.1 lists: "
        "delta_console/gone.py; seed from a tree that holds them"
    )


def test_case_04_the_seed_commit_and_its_record(tmp_path, source):
    build = new_build(tmp_path / "build")
    assert seed_record(build) is None
    git(source, "rm", "-q", "tests/test_a.py")  # two files to carry
    commit_all(source)
    plan = plan_seed(source, ["B"])
    write(source / "delta_console" / "a.py", "A = 'uncommitted'\n")
    before = int(git(build, "rev-list", "--count", "HEAD").stdout)

    sha = apply_seed(build, plan)

    assert (build / "delta_console" / "a.py").read_bytes() == b"A = 'committed'\n"
    assert os.access(build / "tests" / "deep" / "run.sh", os.X_OK)
    assert not os.access(build / "delta_console" / "a.py", os.X_OK)
    assert (build / ".ai" / "carried").read_text() == (
        f"{blob_of(source, 'delta_console/a.py')}  delta_console/a.py\n"
        f"{blob_of(source, 'tests/deep/run.sh')}  tests/deep/run.sh\n"
    )
    assert sha == head(build) and status(build) == ""
    assert int(git(build, "rev-list", "--count", "HEAD").stdout) == before + 1
    assert git(build, "log", "-1", "--format=%B").stdout.rstrip("\n") == (
        f"seed: carry 2 file(s) for B\n\nSeed-Source: {plan.head}\nSeed-Scope: B"
    )
    assert seed_record(build) == SeedRecord(commit=sha, source=plan.head, scope=["B"])

    git(source, "checkout", "--", "delta_console/a.py")
    later = commit_file(source, "delta_console/b.py", "B = 2\n")
    commit_file(build, "notes", "a later milestone\n")
    newer = apply_seed(build, plan_seed(source, ["A"]))

    assert seed_record(build) == SeedRecord(commit=newer, source=later, scope=["A"])


# --- Carried paths -------------------------------------------------------------------------------


def test_case_05_carried_changes(tmp_path, source, monkeypatch):
    build = new_build(tmp_path / "build")
    git(source, "rm", "-q", "tests/deep/run.sh")  # two files to carry
    commit_all(source)
    apply_seed(build, plan_seed(source, ["B"]))

    calls = []
    real = subprocess.run

    def recording(argv, *args, **kwargs):
        calls.append(argv)
        return real(argv, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(subprocess, "run", recording)
        assert carried_changes(build) == []
    assert calls == [["git", "hash-object", "--stdin-paths"]]
    assert check_carried(build) == (2, [])

    write(build / "delta_console" / "a.py", "A = 'edited'\n")
    (build / "tests" / "test_a.py").unlink()

    expected = ["delta_console/a.py", "tests/test_a.py (missing)"]
    assert carried_changes(build) == expected
    assert check_carried(build) == (2, expected)
    (build / ".ai" / "carried").unlink()
    assert carried_changes(build) == []
    assert check_carried(build) == (0, [])


# --- init ----------------------------------------------------------------------------------------


def test_case_06_init_with_a_scope(tmp_path, source, monkeypatch, capsys):
    root = tmp_path.resolve() / "root"
    root.mkdir()
    build = root / "data" / "b1"
    events = []

    def preflight(at, key):
        events.append("preflight")

    async def run_script(at, key, args, on_line):
        events.append(key)
        init_repo(build, commit=False)  # what init.py leaves: a repository with no commit
        write(build / "delta_console" / "a.py", "A = 'template'\n")
        return 0

    async def install(target, on_line):
        events.append(("install", git(target, "log", "--format=%s").stdout.splitlines()))
        return 0

    monkeypatch.setattr(workflows, "preflight", preflight)
    monkeypatch.setattr(workflows, "run_script", run_script)
    monkeypatch.setattr(workflows, "venv_install", install)
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(root))

    assert cli.main(["init", "b1", "--scope", "B"]) == 2
    assert "--scope needs --source: a scoped build is seeded from a checkout" in (
        capsys.readouterr().err
    )
    assert events == []

    assert cli.main(["init", "b1", "--source", str(source), "--scope", "Zed"]) == 2
    assert "--scope names Zed, which has no contract" in capsys.readouterr().err
    assert events == [] and not build.exists()

    assert cli.main(["init", "b1", "--source", str(source), "--scope", "B"]) == 0

    subjects = ["seed: carry 3 file(s) for B", "chore: initial project scaffold"]
    assert events == ["preflight", "init", ("install", subjects)]
    assert (
        f"seeded 3 carried file(s) for B from {source} at {head(source)[:12]}: {head(build)[:12]}"
    ) in capsys.readouterr().out.splitlines()
    assert (build / "delta_console" / "a.py").read_text() == "A = 'committed'\n"
    assert status(build) == ""


# --- The gate ------------------------------------------------------------------------------------


def gate_build(tmp_path: Path) -> tuple[Path, Path]:
    """A framework root and its build `b1`: one gate script and one subject."""
    root = tmp_path.resolve() / "root"
    build = root / "data" / "b1"
    write(build / "scripts" / "verify_sd01_a.py", "open('ran', 'w').close()\n")
    (build / "data" / "s1").mkdir(parents=True)
    return root, build


def run_gate(root: Path, **kwargs) -> tuple[int, list[str]]:
    out = io.StringIO()
    kwargs.setdefault("layout", lambda *_: LayoutResult("S", [], 0, []))
    code = cmd_gate_run(root, "b1", out=out, running=lambda: [], **kwargs)
    return code, out.getvalue().splitlines()


def test_case_12_the_gate_follows_the_carried_check(tmp_path):
    root, build = gate_build(tmp_path)
    index = build / ".ai" / "reports" / "gate_runs" / "RUNS.md"
    asked = []

    def carried(result):
        return lambda at: asked.append(at) or result

    code, lines = run_gate(root, carried=carried((2, ["delta_console/a.py"])))

    assert code == 1 and asked == [build]
    assert "[deltactl gate] carried: delta_console/a.py" in lines
    assert lines[-1] == (
        "[deltactl gate] FAILED carried check: 1 path(s) changed; no gate script run"
    )
    assert not (build / "ran").exists() and (build / "data" / "s1").is_dir()
    assert not (build / "data" / ".gate-archive").exists() and not index.exists()

    code, lines = run_gate(root, carried=carried((2, [])))

    assert code == 0 and (build / "ran").exists()
    assert "[deltactl gate] carried: 2 carried path(s) unchanged since the seed" in lines

    (build / "ran").unlink()
    code, lines = run_gate(root, carried=carried((0, [])))

    assert code == 0 and (build / "ran").exists()
    assert "[deltactl gate] carried: not a seeded build; nothing checked" in lines


def test_case_14_the_plan_reads_the_contracts_at_head(source):
    before = plan_seed(source, ["B"])
    directive(source, "A", contract("delta_console/a.py"))
    directive(source, "C", contract("delta_console/c.py"))

    assert plan_seed(source, ["B"]) == before
    assert "tests/test_a.py" in [path for path, _, _ in before.carried]
    with pytest.raises(ValueError) as error:
        plan_seed(source, ["C"])
    assert "has no contract" in str(error.value)
    assert str(error.value).endswith("(contracts: A, B)")


def test_case_16_each_check_hook_defaults_to_its_check():
    gate = inspect.signature(cmd_gate_run).parameters

    assert gate["layout"].default is check_layout
    assert gate["carried"].default is check_carried
    assert inspect.signature(workflows.cmd_plan).parameters["scope"].default is scope_check


def test_case_17_the_run_lock_comes_before_both_checks(tmp_path):
    root, build = gate_build(tmp_path)
    lock = write(build / ".ai" / "reports" / "gate_runs" / "RUNNING", "424242\n")
    calls, out = [], io.StringIO()

    def layout(*args):
        calls.append("layout")
        return LayoutResult("S", ["X"], 1, ["v: bad"])

    def carried(at):
        calls.append("carried")
        return 1, ["delta_console/a.py"]

    with pytest.raises(RuntimeError, match="pid 424242"):
        cmd_gate_run(
            root, "b1", out=out, alive=lambda pid: True, layout=layout, carried=carried
        )

    assert calls == []
    assert "layout" not in out.getvalue() and "carried" not in out.getvalue()
    assert lock.read_text() == "424242\n"
    assert not (build / "ran").exists()


def test_a_failing_git_step_of_the_seed_is_named(tmp_path):
    source = init_repo(tmp_path / "source")
    write(source / ".ai/_directives/B.contract.md", contract("b.py"))
    write(source / "b.py", "B = 1\n")
    commit_all(source)
    plain = tmp_path / "plain"
    plain.mkdir()

    with pytest.raises(RuntimeError, match="^git add failed in "):
        apply_seed(plain, plan_seed(source, ["B"]))
