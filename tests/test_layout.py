"""The directive layout and the gate's layout check: one test per carried case of Contract §4.8.

No test reaches `docker`, `poetry` or `claude`: refusing stubs stand first on `PATH`. `git` is
real, on throwaway repositories, except in case 11, which reads the tree the suite runs in.
"""

import inspect
import io
import os
from pathlib import Path

import pytest

from delta_console import cli
from delta_console.gate import cmd_gate_run
from delta_console.layout import (
    Layout,
    LayoutResult,
    boundary_violations,
    check_layout,
    consumed_names,
    coverage_violations,
    fenced_block,
    layout_files,
    layout_source,
    owned_paths,
    plan_source_commit,
    read_contracts,
    read_layout,
    tracked_files,
)
from tests.gitrepo import commit_file, git, init_repo

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _sealed(monkeypatch, tmp_path_factory):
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


def contract(owns: list[str] | None = None, consumes: list[str] | None = None) -> str:
    text = "# Contract\n\n## 8. Interface\n\n"
    if owns is not None:
        text += "### 8.1 Owned\n\n```text\n" + "".join(f"{line}\n" for line in owns) + "```\n\n"
    if consumes is not None:
        lines = "".join(f"{line}\n" for line in consumes)
        text += f"### 8.2 Consumed\n\n```python\n{lines}```\n"
    return text


def write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def tree_of(path: Path, files: dict[str, str]) -> list[str]:
    """A repository at `path` with `files` committed; its tracked files."""
    init_repo(path, commit=False)
    for name, text in files.items():
        write(path / name, text)
    git(path, "add", "-A")
    git(path, "commit", "-qm", "tree")
    return tracked_files(path)


def directive(repo: Path, stem: str, text: str) -> Path:
    return write(repo / ".ai" / "_directives" / f"{stem}.contract.md", text)


def gate_build(tmp_path: Path) -> tuple[Path, Path]:
    """A framework root and its build `b1`: one gate script and one subject."""
    root = tmp_path.resolve() / "root"
    build = root / "data" / "b1"
    write(
        build / "scripts" / "verify_sd01_a.py",
        "open('ran', 'w').close()\nprint('script-output')\n",
    )
    (build / "data" / "s1").mkdir(parents=True)
    return root, build


def run_gate(root: Path, **kwargs) -> tuple[int, list[str]]:
    out = io.StringIO()
    code = cmd_gate_run(root, "b1", out=out, running=lambda: [], **kwargs)
    return code, out.getvalue().splitlines()


def returning(result: LayoutResult, calls: list | None = None):
    def layout(*args):
        if calls is not None:
            calls.append(args)
        return result

    return layout


# --- Cases ---------------------------------------------------------------------------------------


def test_case_01_owned_paths():
    text = contract(owns=["delta_console/a.py  # §4.1 a", "", "tests/a#b.py", "tests/"])

    assert owned_paths(text) == ["delta_console/a.py", "tests/a#b.py", "tests/"]
    assert owned_paths("## 8. Interface\n\n```\ndelta_console/a.py\n```\n") is None
    with pytest.raises(ValueError) as refused:
        owned_paths("### 8.1 Owned\n\nprose\n")
    assert str(refused.value) == "§8.1 has no fenced block"


def test_case_02_only_the_sections_first_block_is_read():
    text = (
        "```\n### 8.1 quoted, no heading\n```\n"
        "## 8. Interface\n\n```\nbefore\n```\n\n"
        "### 8.1 Owned\n\n```\nkept\n```\n\n```\nsecond\n```\n\n"
        "### 8.2 Consumed\n\n```\nafter\n```\n"
    )

    assert fenced_block(text, "8.1") == ["kept"]
    assert fenced_block(text, "8") == ["before"]
    assert fenced_block(text, "8.3") is None
    deeper = "### 8.1 Owned\n\n#### detail\n\n```\nkept\n```\n"
    assert fenced_block(deeper, "8.1") == ["kept"]
    for heading in ("### 8.2 Consumed", "## 9. Next"):
        with pytest.raises(ValueError, match="§8.1 has no fenced block"):
            fenced_block(f"### 8.1 Owned\n\n{heading}\n\n```\nnot ours\n```\n", "8.1")


def test_case_03_consumed_names():
    text = contract(
        consumes=[
            "from delta_console.framework import run_script, preflight  # "
            "DeltaConsoleCore DeltaConsole/framework.run_script",
            "",
            "import delta_console.cli",
        ]
    )

    assert consumed_names(text) == [
        ("delta_console.framework", "run_script"),
        ("delta_console.framework", "preflight"),
        ("delta_console.cli", None),
    ]
    assert consumed_names(contract(consumes=[])) == []
    assert consumed_names(contract(owns=[])) is None
    for line in ("x = 1", "from .a import f", "from a import (", "import a; import b", "# note"):
        with pytest.raises(ValueError) as refused:
            consumed_names(contract(consumes=["import json", line]))
        assert str(refused.value) == f"§8.2 line 2 is not one absolute import: {line!r}"


def test_case_04_one_owner_per_path():
    path, directory = "delta_console/x.py", "delta_console/"

    for x, y in ((path, path), (path, directory), (directory, path)):
        with pytest.raises(ValueError) as refused:
            read_layout({"Y": contract(owns=[y]), "X": contract(owns=[x])})
        assert str(refused.value) == "delta_console/x.py is owned by both X and Y"

    layout = read_layout(
        {
            "X": contract(owns=[directory, path, "README.md"]),  # its own overlap is no conflict
            "Z": contract(consumes=["import delta_console.x"]),
        }
    )
    assert layout.owners == {directory: "X", path: "X", "README.md": "X"}
    assert layout.consumes["Z"] == frozenset({("delta_console.x", None)})
    assert layout.owner_of("delta_console/deep/y.py") == "X"
    assert layout.owner_of("delta_console.py") is None
    assert layout.roots == {"delta_console/"}


def test_case_05_coverage(tmp_path):
    repo = tmp_path / "repo"
    tree_of(repo, {"delta_console/x.py": "", "delta_console/owned/y.py": "", "README.md": ""})
    write(repo / "delta_console" / "untracked.py")
    layout = read_layout({"A": contract(owns=["delta_console/owned/"])})

    assert coverage_violations(layout, tracked_files(repo)) == [
        "delta_console/x.py: no directive's §8.1 owns it"
    ]

    layout = read_layout({"A": contract(owns=["tests/t.py", "delta_console/gone.py"])})
    given = ["delta_console/z.py", "delta_console/b.py", "tests/t.py"]
    assert coverage_violations(layout, given) == [
        "delta_console/b.py: no directive's §8.1 owns it",
        "delta_console/z.py: no directive's §8.1 owns it",
    ]


def test_case_06_the_boundary(tmp_path):
    repo = tmp_path / "repo"
    tracked = tree_of(
        repo,
        {
            "delta_console/__init__.py": "",
            "delta_console/a.py": "f = 1\n",
            "delta_console/b.py": "",
            "delta_console/b_own.py": "",
            "delta_console/sub/deep.py": "from ..a import f\n",
        },
    )

    def check(source: str, *consumes: str) -> list[str]:
        write(repo / "delta_console" / "b.py", source)
        layout = read_layout(
            {
                "A": contract(owns=["delta_console/a.py"]),
                "B": contract(
                    owns=["delta_console/b.py", "delta_console/b_own.py"],
                    consumes=list(consumes),
                ),
            }
        )
        return boundary_violations(repo, layout, tracked)

    named = "from delta_console.a import f"
    module = "import delta_console.a"
    refused = "delta_console/b.py:1: {} reaches A; B's §8.2 does not list it"

    assert check(f"{named}\n") == [refused.format(named)]
    assert check(f"{named}\n", named) == []
    assert check(f"{module}\n", named) == [refused.format(module)]
    assert check(f"{module}\n", module) == []
    assert check(f"{named}\n", module) == [refused.format(named)]
    assert check("from delta_console.b_own import g\nimport delta_console.b_own\n") == []
    assert check("from .a import f\n") == [refused.format(named)]
    assert check("from .a import f\n", named) == []
    assert check(f"{module} as mod\nmod.f()\nmod.anything\n", module) == []
    # By line, the function-local import first though the tree is walked breadth first.
    assert check(f"def g():\n    {named}\n\n\n{module}\n") == [
        f"delta_console/b.py:2: {named} reaches A; B's §8.2 does not list it",
        f"delta_console/b.py:5: {module} reaches A; B's §8.2 does not list it",
    ]

    layout = read_layout(
        {
            "A": contract(owns=["delta_console/a.py"]),
            "Core": contract(owns=["delta_console/sub/"]),
        }
    )
    assert boundary_violations(repo, layout, tracked) == [
        "delta_console/sub/deep.py:1: from delta_console.a import f reaches A; Core's §8.2 does "
        "not list it"
    ]


def test_case_07_submodules_and_modules_beside_the_importer(tmp_path):
    repo = tmp_path / "repo"
    tracked = tree_of(
        repo,
        {
            "delta_console/__init__.py": "",
            "delta_console/a.py": "",
            "delta_console/b.py": "from delta_console import a\n",
            "tests/gitrepo.py": "",
            "tests/helper.py": "",
            "tests/test_b.py": "",
        },
    )

    def check(test_source: str, *consumes: str) -> list[str]:
        write(repo / "tests" / "test_b.py", test_source)
        layout = read_layout(
            {
                "A": contract(owns=["delta_console/a.py", "tests/gitrepo.py"]),
                "B": contract(
                    owns=["delta_console/b.py", "tests/test_b.py"], consumes=list(consumes)
                ),
                "Core": contract(owns=["delta_console/__init__.py"]),
            }
        )
        return boundary_violations(repo, layout, tracked)

    submodule = "from delta_console import a"
    rooted = "from tests.gitrepo import init_repo"
    reaches_a = f"delta_console/b.py:1: {submodule} reaches A; B's §8.2 does not list it"

    assert check("") == [reaches_a]
    assert check("", submodule) == []
    assert check(f"{rooted}\n", submodule) == [
        f"tests/test_b.py:1: {rooted} reaches A; B's §8.2 does not list it"
    ]
    assert check(f"{rooted}\n", submodule, rooted) == []
    assert check("from gitrepo import init_repo\n", submodule, rooted) == [
        "tests/test_b.py:1: gitrepo resolves only beside the importer; import it as tests.gitrepo"
    ]
    assert check("import json\nimport helper\nimport no_such_module\n", submodule) == []


def test_case_08_a_file_that_does_not_parse(tmp_path):
    repo = tmp_path / "repo"
    tracked = tree_of(repo, {"delta_console/b.py": "def (:\n"})
    layout = read_layout({"B": contract(owns=["delta_console/"])})

    [violation] = boundary_violations(repo, layout, tracked)

    assert violation.startswith("delta_console/b.py: does not parse: ")


def test_case_09_the_contracts_of_the_planned_source_commit(tmp_path):
    satellite = init_repo(tmp_path / "satellite")
    directive(satellite, "X", contract(owns=["delta_console/a.py"]))
    # Never read: it would make the path doubly owned.
    write(
        satellite / ".ai" / "_directives" / "_archived" / "Old.contract.md",
        contract(owns=["delta_console/a.py"]),
    )
    git(satellite, "add", "-A")
    git(satellite, "commit", "-qm", "directives")
    planned = git(satellite, "rev-parse", "HEAD").stdout.strip()
    directive(satellite, "X", contract(owns=["delta_console/"]))  # changed after the plan

    build = tmp_path / "build"
    record = {".ai/source_root": f"{satellite}\n"}
    tree_of(build, {**record, "delta_console/a.py": "", "delta_console/b.py": ""})
    framework_root = tmp_path / "framework"

    assert plan_source_commit(build) is None
    result = check_layout(build, framework_root)
    assert result == LayoutResult(f"{satellite} (working tree)", ["X"], 1, [])

    git(build, "commit", "--allow-empty", "-qm", f"plan: X\n\nSource-Commit: {planned}")
    git(build, "commit", "--allow-empty", "-qm", f"feat: later\n\nSource-Commit: {'f' * 40}")
    assert plan_source_commit(build) == planned
    assert layout_source(build, framework_root) == (satellite, planned)
    assert check_layout(build, framework_root) == LayoutResult(
        f"{satellite} at {planned[:12]}",
        ["X"],
        1,
        ["delta_console/b.py: no directive's §8.1 owns it"],
    )

    git(build, "commit", "--allow-empty", "-qm", "plan: by hand")  # the newest, with no trailer
    assert plan_source_commit(build) == planned
    assert layout_source(build, framework_root) == (satellite, planned)
    assert check_layout(build, framework_root).source == f"{satellite} at {planned[:12]}"

    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(RuntimeError, match="not a git repository"):
        plan_source_commit(outside)

    zeros = "0" * 40
    with pytest.raises(RuntimeError):
        read_contracts(satellite, zeros)
    git(build, "commit", "--allow-empty", "-qm", f"plan: X\n\nSource-Commit: {zeros}")
    with pytest.raises(RuntimeError):
        check_layout(build, framework_root)

    factory = tmp_path / "factory-build"
    tree_of(factory, {"docker-compose.yml": ""})
    directive(framework_root, "X", contract(owns=["delta_console/x.py"]))
    directive(framework_root, "Y", contract(owns=["delta_console/"]))
    with pytest.raises(ValueError, match="is owned by both X and Y"):
        check_layout(factory, framework_root)


def test_case_10_the_gate_follows_the_check(tmp_path):
    root, build = gate_build(tmp_path)
    index = build / ".ai" / "reports" / "gate_runs" / "RUNS.md"
    calls = []

    code, lines = run_gate(root, layout=returning(LayoutResult("S", ["X"], 1, ["v: bad"]), calls))

    assert code == 1
    assert calls == [(build, root)]
    assert lines[1:] == [
        "[deltactl gate] layout: v: bad",
        "[deltactl gate] FAILED layout check: 1 violation(s); no gate script run",
    ]
    assert not (build / "ran").exists() and (build / "data" / "s1").is_dir()
    assert not (build / "data" / ".gate-archive").exists()
    assert not index.exists() and not (index.parent / "RUNNING").exists()

    code, lines = run_gate(root, layout=returning(LayoutResult("S", ["X", "Y"], 3, [])))

    assert code == 0
    clean = "[deltactl gate] layout: 2 directive(s), 3 owned path(s) from S: clean"
    assert lines.index(clean) < lines.index("script-output")
    assert (build / "ran").exists() and index.is_file()

    (build / "ran").unlink()
    code, lines = run_gate(root, layout=returning(LayoutResult("S", [], 0, [])))

    assert code == 0
    assert (
        "[deltactl gate] layout: no directive in S declares §8.1 owned files; nothing checked"
        in lines
    )
    assert (build / "ran").exists()


def test_case_11_this_tree_keeps_the_layout():
    if not (ROOT / ".git").exists():
        pytest.skip("not a git work tree")
    # A satellite build answers to the source it was planned from; the source, to itself.
    if (ROOT / ".ai" / "source_root").is_file():
        repo, commit = layout_source(ROOT, ROOT)
    else:
        repo, commit = ROOT, None
    contracts = read_contracts(repo, commit)
    if all(owned_paths(text) is None for text in contracts.values()):
        pytest.skip("no contract declares §8.1 owned files")
    layout: Layout = read_layout(contracts)

    files = layout_files(ROOT)

    assert boundary_violations(ROOT, layout, files) == []
    package = [path for path in files if path.startswith("delta_console/")]
    assert coverage_violations(layout, package) == []


def test_case_12_an_indented_block():
    lines = ["from a.b import c, d  # P tag", "import e.f"]
    indented = (
        "### 8.2 Consumed\n\n1. **Names.**\n   ```python\n"
        + "".join(f"   {line}\n" for line in lines)
        + "   ```\n"
    )

    assert fenced_block(indented, "8.2") == lines
    assert consumed_names(indented) == consumed_names(contract(consumes=lines))
    assert consumed_names(indented) == [("a.b", "c"), ("a.b", "d"), ("e.f", None)]
    ragged = "### 8.1 Owned\n\n   ```\n  two\n     five\n   ```\n"
    assert fenced_block(ragged, "8.1") == ["two", "  five"]


def test_case_13_layout_files_respects_gitignore(tmp_path):
    repo = tmp_path / "repo"
    tree_of(repo, {".gitignore": "ignored.py\nskipped/\n", "tracked.py": ""})
    for name in ("untracked.py", "ignored.py", "skipped/inside.py"):
        write(repo / name)

    assert layout_files(repo) == [".gitignore", "tracked.py", "untracked.py"]
    assert tracked_files(repo) == [".gitignore", "tracked.py"]

    outside = tmp_path / "outside"
    outside.mkdir()
    for listing in (layout_files, tracked_files):
        with pytest.raises(RuntimeError, match="git ls-files failed in"):
            listing(outside)


def test_case_14_a_deleted_file_is_skipped(tmp_path):
    repo = tmp_path / "repo"
    tracked = tree_of(
        repo, {"delta_console/a.py": "", "delta_console/b.py": "import delta_console.a\n"}
    )
    layout = read_layout(
        {
            "A": contract(owns=["delta_console/a.py"]),
            "B": contract(owns=["delta_console/b.py"]),
        }
    )
    assert len(boundary_violations(repo, layout, tracked)) == 1

    (repo / "delta_console" / "b.py").unlink()

    assert boundary_violations(repo, layout, tracked) == []


def test_case_15_the_run_lock_comes_before_the_check(tmp_path):
    root, build = gate_build(tmp_path)
    lock = write(build / ".ai" / "reports" / "gate_runs" / "RUNNING", "424242\n")
    calls, out = [], io.StringIO()

    with pytest.raises(RuntimeError, match="pid 424242"):
        cmd_gate_run(
            root,
            "b1",
            out=out,
            alive=lambda pid: True,
            layout=returning(LayoutResult("S", ["X"], 1, ["v: bad"]), calls),
        )

    assert calls == []
    assert "layout" not in out.getvalue()
    assert lock.read_text() == "424242\n"


def test_case_16_no_directive_outranks_violations(tmp_path):
    root, build = gate_build(tmp_path)

    code, lines = run_gate(root, layout=returning(LayoutResult("S", [], 0, ["x: stray"])))

    assert code == 0
    assert (
        "[deltactl gate] layout: no directive in S declares §8.1 owned files; nothing checked"
        in lines
    )
    assert not any("x: stray" in line for line in lines)
    assert (build / "ran").exists()


def test_case_17_no_flag_skips_the_check(tmp_path, capsys):
    assert inspect.signature(cmd_gate_run).parameters["layout"].default is check_layout

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["gate", "run", "--help"])

    assert exit_info.value.code == 0
    text = capsys.readouterr().out.lower()
    assert "--build" in text
    assert "layout" not in text and "skip" not in text

    # A call that passes no `layout` runs the real check.
    root, build = gate_build(tmp_path)
    tree_of(build, {"docker-compose.yml": "", "delta_console/stray.py": ""})
    directive(root, "X", contract(owns=["delta_console/x.py"]))

    code, lines = run_gate(root)

    assert code == 1
    assert "[deltactl gate] layout: delta_console/stray.py: no directive's §8.1 owns it" in lines
    assert not (build / "ran").exists()
