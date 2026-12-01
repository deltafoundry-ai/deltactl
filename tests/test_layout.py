"""The directive layout and the gate's layout check (DeltaConsoleCore §4.8, REQUIRED 1–15)."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from delta_console.build_records import satellite_root
from delta_console.gate import ARCHIVE_DIR, RUNS_DIR, cmd_gate_run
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
    read_contracts,
    read_layout,
    tracked_files,
)
from tests.gitrepo import commit_file, git, head, init_repo

GIT_BIN = shutil.which("git")
SUITE_ROOT = Path(__file__).resolve().parent.parent
FENCE = "```"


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
        monkeypatch.setenv(key, "layout test")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "layout@test.invalid")


# --------------------------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------------------------


def contract(owned: list[str] | None = None, consumed: list[str] | None = None) -> str:
    """A contract whose §8.1 holds `owned` and whose §8.2 holds `consumed` (None: no section)."""
    parts = ["# Contract\n", "## 8. Layout\n"]
    if owned is not None:
        parts.append("### 8.1 Owned files\n\n" + FENCE + "text\n" + "".join(f"{p}\n" for p in owned) + FENCE + "\n")
    if consumed is not None:
        parts.append(
            "### 8.2 Consumed names\n\n" + FENCE + "python\n" + "".join(f"{c}\n" for c in consumed) + FENCE + "\n"
        )
    parts.append("## 9. After\n")
    return "\n".join(parts)


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def repo_with(tmp_path: Path, files: dict[str, str], name: str = "tree") -> Path:
    """A repository at `tmp_path/name` with `files` committed."""
    tree = init_repo(tmp_path / name)
    for rel, text in files.items():
        write(tree, rel, text)
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "files")
    return tree


# --------------------------------------------------------------------------------------------
# 1–4: the contract's declarations
# --------------------------------------------------------------------------------------------


def test_01_owned_paths():
    text = (
        "## 8. Layout\n\n### 8.1 Owned files\n\n"
        f"{FENCE}text\n"
        "delta_console/a.py  # §4.1 a\n"
        "\n"
        "tests/a#b.py\n"
        "tests/\n"
        f"{FENCE}\n"
    )
    assert owned_paths(text) == ["delta_console/a.py", "tests/a#b.py", "tests/"]
    assert owned_paths("## 8. Layout\n\n### 8.2 Consumed\n\n```\nimport json\n```\n") is None
    with pytest.raises(ValueError, match="^§8.1 has no fenced block$"):
        owned_paths("## 8. Layout\n\n### 8.1 Owned files\n\nprose only\n\n### 8.2 Next\n\n```\nx\n```\n")


def test_02_only_the_first_block_under_8_1():
    text = (
        "## 8. Layout\n\n"
        f"{FENCE}text\n"
        "### 8.1 a heading inside a fence\n"
        "delta_console/under-8.py\n"
        f"{FENCE}\n\n"
        "### 8.1 Owned files\n\n"
        f"{FENCE}text\n"
        "delta_console/right.py\n"
        f"{FENCE}\n\n"
        f"{FENCE}text\n"
        "delta_console/second-block.py\n"
        f"{FENCE}\n\n"
        "### 8.2 Consumed names\n\n"
        f"{FENCE}text\n"
        "delta_console/under-8-2.py\n"
        f"{FENCE}\n"
    )
    assert owned_paths(text) == ["delta_console/right.py"]
    # The heading's id must equal the section: `8.10` and `8.1.1` are not `8.1`.
    other = (
        "### 8.10 Not it\n\n```\ndelta_console/ten.py\n```\n\n"
        "#### 8.1.1 Not it either\n\n```\ndelta_console/eleven.py\n```\n"
    )
    assert owned_paths(other) is None


def test_03_consumed_names():
    text = contract(
        consumed=[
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
    assert consumed_names(contract(consumed=[])) == []
    assert consumed_names(contract(owned=["delta_console/a.py"])) is None
    with pytest.raises(ValueError) as raised:
        consumed_names(contract(consumed=["import json", "x = 1"]))
    assert str(raised.value) == "§8.2 line 2 is not one absolute import: 'x = 1'"
    with pytest.raises(ValueError) as raised:
        consumed_names(contract(consumed=["from .a import f"]))
    assert str(raised.value) == "§8.2 line 1 is not one absolute import: 'from .a import f'"


def test_04_read_layout_one_owner_per_path():
    same = contract(owned=["delta_console/a.py"])
    for order in (("Zeta", "Alpha"), ("Alpha", "Zeta")):
        with pytest.raises(ValueError) as raised:
            read_layout({stem: same for stem in order})
        assert str(raised.value) == "delta_console/a.py is owned by both Alpha and Zeta"

    # A file under a directory another contract owns, whichever stem sorts first.
    with pytest.raises(ValueError) as raised:
        read_layout(
            {"Beta": contract(owned=["delta_console/sub/x.py"]), "Alpha": contract(owned=["delta_console/sub/"])}
        )
    assert str(raised.value) == "delta_console/sub/x.py is owned by both Alpha and Beta"
    with pytest.raises(ValueError) as raised:
        read_layout(
            {"Beta": contract(owned=["delta_console/sub/"]), "Alpha": contract(owned=["delta_console/sub/x.py"])}
        )
    assert str(raised.value) == "delta_console/sub/x.py is owned by both Alpha and Beta"

    layout = read_layout(
        {
            "A": contract(owned=["delta_console/a.py", "tests/"]),
            "B": contract(consumed=["from delta_console.a import f"]),
        }
    )
    assert layout.owners == {"delta_console/a.py": "A", "tests/": "A"}
    assert "B" not in layout.owners.values()
    assert layout.consumes["B"] == frozenset({("delta_console.a", "f")})
    assert layout.owner_of("tests/deep/t.py") == "A"
    assert layout.owner_of("delta_console/b.py") is None
    assert layout.roots == {"delta_console/", "tests/"}


# --------------------------------------------------------------------------------------------
# 5–8, 13, 14: the build's files, coverage and the boundary
# --------------------------------------------------------------------------------------------


def test_05_coverage(tmp_path):
    layout = read_layout({"Core": contract(owned=["delta_console/__init__.py", "delta_console/commands/"])})
    tree = repo_with(
        tmp_path,
        {
            "delta_console/__init__.py": "",
            "delta_console/x.py": "",
            "delta_console/commands/core.py": "",
        },
    )
    write(tree, "delta_console/untracked.py", "")
    tracked = tracked_files(tree)
    assert "README.md" in tracked and "delta_console/untracked.py" not in tracked
    assert coverage_violations(layout, tracked) == ["delta_console/x.py: no directive's §8.1 owns it"]

    # The same file untracked is not reported.
    git(tree, "rm", "--cached", "-q", "delta_console/x.py")
    assert coverage_violations(layout, tracked_files(tree)) == []


A_AND_B = {
    "delta_console/__init__.py": "",
    "delta_console/a.py": "def f():\n    return 1\n",
    "delta_console/b.py": "",
    "delta_console/b2.py": "def h():\n    return 2\n",
}


def ab_layout(consumed: list[str]) -> Layout:
    return read_layout(
        {
            "A": contract(owned=["delta_console/a.py"]),
            "B": contract(owned=["delta_console/b.py", "delta_console/b2.py"], consumed=consumed),
            "Core": contract(owned=["delta_console/__init__.py"]),
        }
    )


def test_06_boundary(tmp_path):
    tree = repo_with(tmp_path, A_AND_B)
    tracked = tracked_files(tree)

    def violations(body: str, consumed: list[str]) -> list[str]:
        (tree / "delta_console" / "b.py").write_text(body)
        return boundary_violations(tree, ab_layout(consumed), tracked)

    unlisted = "delta_console/b.py:1: from delta_console.a import f reaches A; B's §8.2 does not list it"
    assert violations("from delta_console.a import f\n", []) == [unlisted]
    assert violations("from delta_console.a import f\n", ["from delta_console.a import f"]) == []

    plain = "delta_console/b.py:1: import delta_console.a reaches A; B's §8.2 does not list it"
    assert violations("import delta_console.a\n", ["from delta_console.a import f"]) == [plain]
    assert violations("import delta_console.a\nx = delta_console.a.f()\n", ["import delta_console.a"]) == []

    local = "def g():\n    from delta_console.a import f\n    return f()\n"
    assert violations(local, []) == [
        "delta_console/b.py:2: from delta_console.a import f reaches A; B's §8.2 does not list it"
    ]

    assert violations("from delta_console.b2 import h\n", []) == []

    assert violations("from .a import f\n", []) == [unlisted]
    assert violations("from .a import f\n", ["from delta_console.a import f"]) == []

    # Violations come sorted by line, whichever the walk meets first.
    two = "def g():\n    import delta_console.a\n\nfrom delta_console.a import f\n"
    assert violations(two, []) == [
        "delta_console/b.py:2: import delta_console.a reaches A; B's §8.2 does not list it",
        "delta_console/b.py:4: from delta_console.a import f reaches A; B's §8.2 does not list it",
    ]


def test_07_submodule_beside_and_stdlib(tmp_path):
    files = dict(A_AND_B)
    files["tests/gitrepo.py"] = "def init_repo():\n    return None\n"
    files["tests/test_b.py"] = ""
    tree = repo_with(tmp_path, files)
    tracked = tracked_files(tree)

    def layout(consumed: list[str]) -> Layout:
        return read_layout(
            {
                "A": contract(owned=["delta_console/a.py"]),
                "B": contract(owned=["delta_console/b.py", "tests/test_b.py"], consumed=consumed),
                "Core": contract(owned=["delta_console/__init__.py", "tests/gitrepo.py"]),
            }
        )

    (tree / "delta_console" / "b.py").write_text("from delta_console import a\n")
    assert boundary_violations(tree, layout([]), tracked) == [
        "delta_console/b.py:1: from delta_console import a reaches A; B's §8.2 does not list it"
    ]
    assert boundary_violations(tree, layout(["from delta_console import a"]), tracked) == []
    # The package's own `__init__.py` (Core's) is not what `from delta_console import a` reaches.
    assert boundary_violations(tree, layout(["from delta_console import a", "import json"]), tracked) == []

    (tree / "delta_console" / "b.py").write_text("")
    (tree / "tests" / "test_b.py").write_text("import json\nfrom tests.gitrepo import init_repo\n")
    assert boundary_violations(tree, layout([]), tracked) == [
        "tests/test_b.py:2: from tests.gitrepo import init_repo reaches Core; B's §8.2 does not list it"
    ]
    assert boundary_violations(tree, layout(["from tests.gitrepo import init_repo"]), tracked) == []

    (tree / "tests" / "test_b.py").write_text("import json\nfrom gitrepo import init_repo\n")
    assert boundary_violations(tree, layout(["from tests.gitrepo import init_repo"]), tracked) == [
        "tests/test_b.py:2: gitrepo resolves only beside the importer; import it as tests.gitrepo"
    ]

    (tree / "tests" / "test_b.py").write_text("import json\nimport rich\nfrom os import path\n")
    assert boundary_violations(tree, layout([]), tracked) == []


def test_08_unparseable_file_is_one_violation(tmp_path):
    files = dict(A_AND_B)
    files["delta_console/b.py"] = "def broken(:\n    pass\n"
    tree = repo_with(tmp_path, files)
    violations = boundary_violations(tree, ab_layout([]), tracked_files(tree))
    assert len(violations) == 1
    assert violations[0].startswith("delta_console/b.py: does not parse: ")


def test_13_layout_files(tmp_path, monkeypatch):
    tree = repo_with(
        tmp_path,
        {".gitignore": "ignored.txt\nbuilt/\n", "tracked.txt": "t\n"},
    )
    write(tree, "untracked.txt", "u\n")
    write(tree, "ignored.txt", "i\n")
    write(tree, "built/inside.txt", "b\n")

    listed = layout_files(tree)
    assert "tracked.txt" in listed and "untracked.txt" in listed
    assert "ignored.txt" not in listed and "built/inside.txt" not in listed
    assert listed == sorted(set(listed))
    tracked = tracked_files(tree)
    assert "tracked.txt" in tracked and "untracked.txt" not in tracked

    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    with pytest.raises(RuntimeError, match="git ls-files failed in"):
        layout_files(outside)
    with pytest.raises(RuntimeError, match="git ls-files failed in"):
        tracked_files(outside)


def test_14_deleted_tracked_file_is_skipped(tmp_path):
    files = dict(A_AND_B)
    files["delta_console/b.py"] = "from delta_console.a import f\n"
    tree = repo_with(tmp_path, files)
    tracked = tracked_files(tree)
    # Present, it is a violation: the deletion is what makes it none.
    assert len(boundary_violations(tree, ab_layout([]), tracked)) == 1
    (tree / "delta_console" / "b.py").unlink()
    assert "delta_console/b.py" in tracked_files(tree)
    assert boundary_violations(tree, ab_layout([]), tracked_files(tree)) == []


# --------------------------------------------------------------------------------------------
# 9: where the contracts come from
# --------------------------------------------------------------------------------------------


def test_09_satellite_contracts_at_the_plan_source(tmp_path):
    satellite = init_repo(tmp_path / "satellite")
    old = commit_file(
        satellite, ".ai/_directives/Core.contract.md", contract(owned=["delta_console/x.py"]), "old"
    )
    write(satellite, ".ai/_directives/_archived/Old.contract.md", contract(owned=["delta_console/x.py"]))
    source = commit_file(
        satellite, ".ai/_directives/Core.contract.md", contract(owned=["delta_console/a.py"]), "source"
    )
    # After the source commit: the working tree changes Core and adds New.
    write(satellite, ".ai/_directives/Core.contract.md", contract(owned=["delta_console/"]))
    write(satellite, ".ai/_directives/New.contract.md", contract(owned=["scripts/"]))

    build = repo_with(
        tmp_path,
        {".ai/source_root": f"{satellite}\n", "delta_console/a.py": "", "delta_console/x.py": ""},
        name="build",
    )
    git(build, "commit", "--allow-empty", "-m", f"plan: Core\n\nSource-Commit: {old}")
    git(build, "commit", "--allow-empty", "-m", f"plan: Core\n\nSource-Commit: {source}")
    git(build, "commit", "--allow-empty", "-m", "plan: Release, a warning with no trailer")
    git(build, "commit", "--allow-empty", "-m", "feat: MILESTONE_1")

    framework = tmp_path / "framework"
    assert layout_source(build, framework) == (satellite, source)
    contracts = read_contracts(satellite, source)
    assert sorted(contracts) == ["Core"]
    result = check_layout(build, framework)
    assert result.source == f"{satellite} at {source[:12]}"
    assert result.directives == ["Core"]
    assert result.owned == 1
    assert result.violations == ["delta_console/x.py: no directive's §8.1 owns it"]

    # With no `plan: ` commit carrying a Source-Commit: the working tree, and it says so.
    bare = repo_with(
        tmp_path,
        {".ai/source_root": f"{satellite}\n", "delta_console/a.py": "", "delta_console/x.py": ""},
        name="bare",
    )
    git(bare, "commit", "--allow-empty", "-m", "plan: Core")
    result = check_layout(bare, framework)
    assert result.source == f"{satellite} (working tree)"
    assert result.directives == ["Core", "New"]
    assert result.owned == 2
    assert result.violations == []

    # A factory build (no source record) reads the framework root's directives.
    factory = repo_with(tmp_path, {"modules/core/x.py": ""}, name="factory")
    assert layout_source(factory, framework) == (framework, None)


# --------------------------------------------------------------------------------------------
# 10, 15: through the gate
# --------------------------------------------------------------------------------------------

NAME = "b1"
RAN = "open('ran.marker', 'w').close()\nprint('script output line')\n"


def gate_build(tmp_path: Path) -> tuple[Path, Path]:
    root = (tmp_path / "fw-root").resolve()
    build = root / "data" / NAME
    (build / "scripts").mkdir(parents=True)
    (build / "scripts" / "verify_sd01_a.py").write_text(RAN)
    (build / "data" / "subj").mkdir(parents=True)
    return root, build


class FakeLayout:
    def __init__(self, result: LayoutResult):
        self.result = result
        self.calls: list[tuple[Path, Path]] = []

    def __call__(self, build_dir, framework_root):
        self.calls.append((build_dir, framework_root))
        return self.result


def test_10_gate_run_layout_lines(tmp_path):
    root, build = gate_build(tmp_path)
    failing = FakeLayout(
        LayoutResult(
            source="S at 0123456789ab",
            directives=["Core"],
            owned=3,
            violations=["delta_console/x.py: no directive's §8.1 owns it"],
        )
    )
    out = io.StringIO()
    assert cmd_gate_run(root, NAME, out=out, running=lambda: [], layout=failing) == 1
    assert failing.calls == [(build, root)]
    assert out.getvalue().splitlines() == [
        "[deltactl gate] layout: delta_console/x.py: no directive's §8.1 owns it",
        "[deltactl gate] FAILED layout check: 1 violation(s); no gate script run",
    ]
    assert not (build / "ran.marker").exists()
    assert (build / "data" / "subj").is_dir() and not (build / "data" / ARCHIVE_DIR).exists()
    assert not (build / RUNS_DIR / "RUNS.md").exists()
    assert not (build / RUNS_DIR / "RUNNING").exists()

    clean = FakeLayout(LayoutResult(source="S at 0123456789ab", directives=["A", "Core"], owned=3, violations=[]))
    out = io.StringIO()
    assert cmd_gate_run(root, NAME, out=out, running=lambda: [], archive=False, layout=clean) == 0
    lines = out.getvalue().splitlines()
    clean_line = "[deltactl gate] layout: 2 directive(s), 3 owned path(s) from S at 0123456789ab: clean"
    assert clean_line in lines
    assert lines.index(clean_line) < lines.index("script output line")
    assert (build / "ran.marker").exists()

    (build / "ran.marker").unlink()
    none = FakeLayout(LayoutResult(source="F (working tree)", directives=[], owned=0, violations=[]))
    out = io.StringIO()
    assert cmd_gate_run(root, NAME, out=out, running=lambda: [], archive=False, layout=none) == 0
    lines = out.getvalue().splitlines()
    nothing = (
        "[deltactl gate] layout: no directive in F (working tree) declares §8.1 owned files; "
        "nothing checked"
    )
    assert nothing in lines
    assert lines.index(nothing) < lines.index("script output line")
    assert (build / "ran.marker").exists()


def test_15_run_lock_comes_before_the_layout_check(tmp_path):
    root, build = gate_build(tmp_path)
    lock = build / RUNS_DIR / "RUNNING"
    lock.parent.mkdir(parents=True)
    lock.write_text("4242\n")
    failing = FakeLayout(
        LayoutResult(source="S", directives=["Core"], owned=1, violations=["delta_console/x.py: v"])
    )
    out = io.StringIO()
    with pytest.raises(RuntimeError, match="pid 4242"):
        cmd_gate_run(root, NAME, out=out, running=lambda: [], alive=lambda pid: True, layout=failing)
    assert failing.calls == []
    assert "layout" not in out.getvalue()
    assert lock.read_text() == "4242\n"
    assert not (build / "ran.marker").exists()


# --------------------------------------------------------------------------------------------
# 11: the suite holds its own tree to the layout
# --------------------------------------------------------------------------------------------


def test_11_own_tree_holds_to_its_layout():
    probe = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=SUITE_ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        pytest.skip(f"{SUITE_ROOT} is no git work tree")
    satellite = satellite_root(SUITE_ROOT)
    if satellite is not None and Path(satellite).resolve() != SUITE_ROOT:
        repo, commit = layout_source(SUITE_ROOT, SUITE_ROOT)
    else:
        repo, commit = SUITE_ROOT, None
    layout = read_layout(read_contracts(repo, commit))
    if not layout.owners:
        pytest.skip(f"no directive in {repo} declares §8.1 owned files")
    files = layout_files(SUITE_ROOT)
    assert boundary_violations(SUITE_ROOT, layout, files) == []
    assert coverage_violations(layout, [f for f in files if f.startswith("delta_console/")]) == []


# --------------------------------------------------------------------------------------------
# 12: a block indented as the contracts write it
# --------------------------------------------------------------------------------------------


def test_12_indented_block():
    lines = [
        "from delta_console.framework import run_script  # DeltaConsoleCore DeltaConsole/framework",
        "import delta_console.cli",
    ]
    indented = (
        "## 8. Layout\n\n### 8.2 Consumed names\n\n"
        "1. **Names.**\n\n"
        f"   {FENCE}python\n" + "".join(f"   {line}\n" for line in lines) + f"   {FENCE}\n"
    )
    flat = contract(consumed=lines)
    assert fenced_block(indented, "8.2") == lines
    assert consumed_names(indented) == consumed_names(flat)
    assert consumed_names(indented) == [
        ("delta_console.framework", "run_script"),
        ("delta_console.cli", None),
    ]

    shallow = (
        "### 8.1 Owned files\n\n"
        f"   {FENCE}text\n"
        "   delta_console/a.py\n"
        "  delta_console/two.py\n"
        "     delta_console/five.py\n"
        f"   {FENCE}\n"
    )
    assert fenced_block(shallow, "8.1") == ["delta_console/a.py", "delta_console/two.py", "  delta_console/five.py"]


# Mode 2 port (console-54-1): CO-3w18


def test_10_no_directive_outranks_violations(tmp_path):
    root, build = gate_build(tmp_path)
    stray = FakeLayout(LayoutResult(source="S", directives=[], owned=0, violations=["x: stray"]))
    out = io.StringIO()
    assert cmd_gate_run(root, NAME, out=out, running=lambda: [], archive=False, layout=stray) == 0
    lines = out.getvalue().splitlines()
    assert "[deltactl gate] layout: no directive in S declares §8.1 owned files; nothing checked" in lines
    assert not any(line.startswith("[deltactl gate] layout: x") for line in lines)
    assert (build / "ran.marker").exists()
