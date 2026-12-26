"""The directive layout (§4.8): contract parsing, ownership, boundaries and the gate's check.

Every repository here is one the test makes under `tmp_path`; no test reaches the real `claude`,
a git remote or a factory's Poetry environment.
"""

import io
import subprocess
import textwrap
from pathlib import Path

import pytest

from delta_console import cli, gate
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
from tests.gitrepo import commit_file, git, head, init_repo

TREE = Path(__file__).resolve().parent.parent
FENCE = "`" * 3


def contract(owned=None, consumed=None):
    """A contract's text: §8.1 and §8.2 blocks, each only when its list is given."""
    parts = ["# Contract\n"]
    if owned is not None:
        parts.append("## 8.1 Owned\n\n" + FENCE + "\n" + "".join(f"{l}\n" for l in owned) + FENCE + "\n")
    if consumed is not None:
        parts.append(
            "## 8.2 Consumed\n\n" + FENCE + "\n" + "".join(f"{l}\n" for l in consumed) + FENCE + "\n"
        )
    return "\n".join(parts)


def layout_of(contracts):
    return read_layout({stem: contract(*spec) for stem, spec in contracts.items()})


def write(root, name, text=""):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


# --- 1, 2, 12: fenced blocks and the two readers -----------------------------------------------


def test_1_owned_paths_comments_blanks_and_hash_in_a_name():
    text = contract(["delta_console/a.py  # §4.1 a", "", "tests/a#b.py", "tests/"])
    assert owned_paths(text) == ["delta_console/a.py", "tests/a#b.py", "tests/"]


def test_1_no_heading_is_none_and_no_block_names_the_section():
    assert owned_paths("# Contract\n\n## 8.2 x\n") is None
    assert owned_paths(contract(consumed=[])) is None
    with pytest.raises(ValueError) as caught:
        owned_paths("## 8.1 Owned\n\nno fence here\n\n## 9 next\n" + FENCE + "\nx\n" + FENCE + "\n")
    assert str(caught.value) == "§8.1 has no fenced block"


def test_2_only_the_first_block_under_the_heading_is_read():
    text = (
        f"## 8. Parent\n\n{FENCE}\nparent\n{FENCE}\n\n"
        f"### 8.1 Owned\n\n{FENCE}\nmine\n{FENCE}\n\nsecond\n{FENCE}\nlater\n{FENCE}\n\n"
        f"### 8.2 Consumed\n\n{FENCE}\nsibling\n{FENCE}\n"
    )
    assert fenced_block(text, "8.1") == ["mine"]
    assert fenced_block(text, "8.2") == ["sibling"]
    assert fenced_block(text, "8.3") is None


def test_2_a_deeper_heading_does_not_end_the_section():
    text = f"### 8.1 Owned\n\n#### detail\n\n{FENCE}\nkept\n{FENCE}\n"
    assert fenced_block(text, "8.1") == ["kept"]


def test_2_a_same_level_heading_ends_the_section():
    text = f"### 8.1 Owned\n\nprose\n\n### 8.2 Next\n\n{FENCE}\nx\n{FENCE}\n"
    with pytest.raises(ValueError, match="§8.1 has no fenced block"):
        fenced_block(text, "8.1")


def test_2_a_heading_inside_a_fence_is_not_a_heading():
    text = f"{FENCE}\n## 8.1 Owned\n{FENCE}\n\n## 8.1 Owned\n\n{FENCE}\nreal\n{FENCE}\n"
    assert fenced_block(text, "8.1") == ["real"]


def test_3_consumed_names_entries():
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


def test_3_empty_block_and_star_import():
    assert consumed_names(contract(consumed=[])) == []
    assert consumed_names(contract(consumed=["from m import *"])) == [("m", "*")]
    assert consumed_names("# nothing") is None


def test_3_a_line_that_is_not_one_absolute_import_names_its_number():
    with pytest.raises(ValueError) as caught:
        consumed_names(contract(consumed=["import a", "x = 1"]))
    assert str(caught.value) == "§8.2 line 2 is not one absolute import: 'x = 1'"
    with pytest.raises(ValueError) as caught:
        consumed_names(contract(consumed=["", "from .a import f"]))
    assert str(caught.value) == "§8.2 line 2 is not one absolute import: 'from .a import f'"
    with pytest.raises(ValueError, match="line 1"):
        consumed_names(contract(consumed=["import a; import b"]))


def test_12_indented_blocks_lose_the_fence_indentation():
    body = ["from m import a", "import n"]
    indented = (
        "1. **Names.**\n\n"
        f"   {FENCE}\n" + "".join(f"   {l}\n" for l in body) + f"   {FENCE}\n"
    )
    text = "## 8.2 Consumed\n\n" + indented
    assert fenced_block(text, "8.2") == body
    assert consumed_names(text) == consumed_names(contract(consumed=body))


def test_12_a_line_less_indented_than_its_fence_loses_only_its_whitespace():
    text = f"## 8.2 Consumed\n\n   {FENCE}\n     deep\n  shallow\n   {FENCE}\n"
    assert fenced_block(text, "8.2") == ["  deep", "shallow"]


# --- 4: ownership ------------------------------------------------------------------------------


def test_4_one_path_in_two_contracts_names_path_and_both_stems():
    with pytest.raises(ValueError) as caught:
        layout_of({"B": (["delta_console/x.py"],), "A": (["delta_console/x.py"],)})
    assert str(caught.value) == "delta_console/x.py is owned by both A and B"


@pytest.mark.parametrize("file_stem, dir_stem", [("X", "Y"), ("Y", "X")])
def test_4_a_file_under_anothers_directory_in_both_orderings(file_stem, dir_stem):
    with pytest.raises(ValueError) as caught:
        layout_of(
            {file_stem: (["delta_console/x.py"],), dir_stem: (["delta_console/"],)}
        )
    assert str(caught.value) == "delta_console/x.py is owned by both X and Y"


def test_4_a_contract_with_no_owned_block_owns_nothing_but_consumes():
    layout = layout_of({"A": (["delta_console/a.py"],), "B": (None, ["import delta_console.a"])})
    assert layout.owners == {"delta_console/a.py": "A"}
    assert layout.consumes["B"] == frozenset({("delta_console.a", None)})


def test_4_layout_lookups():
    layout = layout_of({"A": (["delta_console/a.py", "tests/"],), "B": (["README.md"],)})
    assert layout.owner_of("delta_console/a.py") == "A"
    assert layout.owner_of("tests/deep/t.py") == "A"
    assert layout.owner_of("delta_console/other.py") is None
    assert layout.roots == {"delta_console/", "tests/"}
    assert isinstance(layout, Layout)
    with pytest.raises(Exception):
        layout.owners = {}  # frozen


# --- 5: coverage -------------------------------------------------------------------------------


def test_5_a_tracked_unowned_file_is_reported_and_untracked_is_not(tmp_path):
    repo = init_repo(tmp_path / "r")
    write(repo, "delta_console/x.py")
    write(repo, "delta_console/owned/inner.py")
    write(repo, "tests/t.py")
    git(repo, "add", "delta_console/x.py", "delta_console/owned/inner.py", "tests/t.py")
    write(repo, "delta_console/untracked.py")
    layout = layout_of({"A": (["delta_console/owned/", "tests/t.py"],)})
    assert coverage_violations(layout, tracked_files(repo)) == [
        "delta_console/x.py: no directive's §8.1 owns it"
    ]
    # README.md is outside the roots and the untracked file is not listed by tracked_files
    assert "README.md" in tracked_files(repo)


def test_5_violations_are_sorted_by_path_and_absent_owned_paths_are_free():
    layout = layout_of({"A": (["tests/t.py", "delta_console/gone.py"],)})
    given = ["delta_console/z.py", "delta_console/b.py", "tests/t.py"]
    assert coverage_violations(layout, given) == [
        "delta_console/b.py: no directive's §8.1 owns it",
        "delta_console/z.py: no directive's §8.1 owns it",
    ]
    assert coverage_violations(layout, list(reversed(given))) == coverage_violations(layout, given)


# --- 6, 7, 8, 14: boundaries -------------------------------------------------------------------


def boundary(tmp_path, files, contracts):
    repo = init_repo(tmp_path / "r")
    for name, text in files.items():
        write(repo, name, text)
    git(repo, "add", "-A")
    return boundary_violations(repo, layout_of(contracts), tracked_files(repo)), repo


def test_6_undeclared_import_is_reported_and_a_listed_one_is_clean(tmp_path):
    files = {"delta_console/a.py": "def f(): pass\n", "delta_console/b.py": "from delta_console.a import f\n"}
    owned = {"A": (["delta_console/a.py"],), "B": (["delta_console/b.py"],)}
    found, _ = boundary(tmp_path, files, owned)
    assert found == ["delta_console/b.py:1: from delta_console.a import f reaches A; B's §8.2 does not list it"]
    owned["B"] = (["delta_console/b.py"], ["from delta_console.a import f"])
    found, _ = boundary(tmp_path / "again", files, owned)
    assert found == []


def test_6_a_module_import_needs_the_module_import(tmp_path):
    files = {"delta_console/a.py": "", "delta_console/b.py": "import delta_console.a\n"}
    owned = {"A": (["delta_console/a.py"],), "B": (["delta_console/b.py"],)}
    found, _ = boundary(tmp_path, files, owned)
    assert found == ["delta_console/b.py:1: import delta_console.a reaches A; B's §8.2 does not list it"]
    owned["B"] = (["delta_console/b.py"], ["import delta_console.a"])
    assert boundary(tmp_path / "again", files, owned)[0] == []


def test_6_function_local_imports_are_checked_and_own_stem_is_free(tmp_path):
    files = {
        "delta_console/a.py": "",
        "delta_console/b.py": "def go():\n    import delta_console.a\n",
        "delta_console/c.py": "from delta_console.b import go\n",
    }
    owned = {"A": (["delta_console/a.py"],), "B": (["delta_console/b.py", "delta_console/c.py"],)}
    found, _ = boundary(tmp_path, files, owned)
    assert found == ["delta_console/b.py:2: import delta_console.a reaches A; B's §8.2 does not list it"]


def test_6_a_relative_import_is_checked_as_its_absolute_module(tmp_path):
    files = {"delta_console/a.py": "", "delta_console/b.py": "from .a import f\n"}
    owned = {"A": (["delta_console/a.py"],), "B": (["delta_console/b.py"],)}
    found, _ = boundary(tmp_path, files, owned)
    assert found == ["delta_console/b.py:1: from delta_console.a import f reaches A; B's §8.2 does not list it"]
    owned["B"] = (["delta_console/b.py"], ["from delta_console.a import f"])
    assert boundary(tmp_path / "again", files, owned)[0] == []


def test_6_a_double_dot_strips_one_more_component(tmp_path):
    files = {"delta_console/a.py": "", "delta_console/sub/deep.py": "from ..a import f\n"}
    owned = {"A": (["delta_console/a.py"],), "Core": (["delta_console/sub/"],)}
    found, _ = boundary(tmp_path, files, owned)
    assert found == [
        "delta_console/sub/deep.py:1: from delta_console.a import f reaches A; Core's §8.2 does not list it"
    ]


def test_6_an_aliased_module_import_is_judged_without_its_alias(tmp_path):
    files = {
        "delta_console/a.py": "",
        "delta_console/b.py": "import delta_console.a as mod\nmod.f()\nmod.anything\n",
    }
    owned = {"A": (["delta_console/a.py"],), "B": (["delta_console/b.py"], ["import delta_console.a"])}
    assert boundary(tmp_path, files, owned)[0] == []
    owned["B"] = (["delta_console/b.py"],)
    found, _ = boundary(tmp_path / "again", files, owned)
    assert found == ["delta_console/b.py:1: import delta_console.a reaches A; B's §8.2 does not list it"]


def test_6_violations_are_sorted_by_path_then_line(tmp_path):
    files = {
        "delta_console/a.py": "",
        "delta_console/z.py": "import delta_console.a\n",
        "delta_console/m.py": "x = 1\nimport delta_console.a\nimport delta_console.a\n",
    }
    owned = {"A": (["delta_console/a.py"],), "B": (["delta_console/m.py", "delta_console/z.py"],)}
    found, _ = boundary(tmp_path, files, owned)
    assert [v.split(": ")[0] for v in found] == [
        "delta_console/m.py:2", "delta_console/m.py:3", "delta_console/z.py:1",
    ]


def test_7_from_package_import_module_is_checked_against_the_submodule_owner(tmp_path):
    files = {
        "delta_console/__init__.py": "",
        "delta_console/a.py": "",
        "delta_console/b.py": "from delta_console import a\n",
    }
    owned = {
        "A": (["delta_console/a.py"],),
        "B": (["delta_console/b.py"],),
        "Core": (["delta_console/__init__.py"],),
    }
    found, _ = boundary(tmp_path, files, owned)
    assert found == ["delta_console/b.py:1: from delta_console import a reaches A; B's §8.2 does not list it"]
    owned["B"] = (["delta_console/b.py"], ["from delta_console import a"])
    assert boundary(tmp_path / "again", files, owned)[0] == []


def test_7_beside_the_importer_is_flagged_and_stdlib_is_not(tmp_path):
    files = {
        "tests/gitrepo.py": "",
        "tests/test_b.py": "from tests.gitrepo import init_repo\nimport json\n",
        "tests/test_c.py": "from gitrepo import init_repo\n",
    }
    owned = {
        "G": (["tests/gitrepo.py"],),
        "B": (["tests/test_b.py"], ["from tests.gitrepo import init_repo"]),
        "C": (["tests/test_c.py"],),
    }
    found, _ = boundary(tmp_path, files, owned)
    assert found == ["tests/test_c.py:1: gitrepo resolves only beside the importer; import it as tests.gitrepo"]


def test_7_an_unowned_file_beside_the_importer_is_no_violation(tmp_path):
    files = {"tests/helper.py": "", "tests/test_b.py": "import helper\n"}
    found, _ = boundary(tmp_path, files, {"B": (["tests/test_b.py"],)})
    assert found == []


def test_8_a_file_that_does_not_parse_is_one_violation(tmp_path):
    files = {"delta_console/b.py": "def broken(:\n"}
    found, _ = boundary(tmp_path, files, {"B": (["delta_console/b.py"],)})
    assert len(found) == 1
    assert found[0].startswith("delta_console/b.py: does not parse: ")
    assert "Traceback" not in found[0] and "\n" not in found[0]


def test_14_a_tracked_file_deleted_from_the_tree_is_skipped(tmp_path):
    files = {"delta_console/a.py": "", "delta_console/b.py": "import delta_console.a\n"}
    owned = {"A": (["delta_console/a.py"],), "B": (["delta_console/b.py"],)}
    found, repo = boundary(tmp_path, files, owned)
    assert len(found) == 1
    (repo / "delta_console/b.py").unlink()
    assert "delta_console/b.py" in tracked_files(repo)
    assert boundary_violations(repo, layout_of(owned), tracked_files(repo)) == []


# --- 9: where the contracts come from ----------------------------------------------------------

X_CONTRACT = contract(["delta_console/x.py"], [])


def make_source(tmp_path, contracts):
    src = init_repo(tmp_path / "src")
    for stem, text in contracts.items():
        write(src, f".ai/_directives/{stem}.contract.md", text)
    write(src, ".ai/_directives/_archived/OLD.contract.md", contract(["delta_console/old.py"]))
    git(src, "add", "-A")
    git(src, "commit", "-m", "directives")
    return src


def make_satellite(tmp_path, src, plan_commit=None, files=None):
    build = init_repo(tmp_path / "build")
    write(build, ".ai/source_root", str(src))
    for name, text in (files or {"delta_console/x.py": "x = 1\n"}).items():
        write(build, name, text)
    git(build, "add", "-A")
    git(build, "commit", "-m", "work")
    if plan_commit is not None:
        git(build, "commit", "--allow-empty", "-m", "plan: p", "-m", f"Source-Commit: {plan_commit}")
    return build


def test_9_a_satellite_reads_the_contracts_at_its_plan_commit(tmp_path):
    src = make_source(tmp_path, {"X": X_CONTRACT})
    pinned = head(src)
    write(src, ".ai/_directives/X.contract.md", contract(["delta_console/elsewhere.py"], []))
    git(src, "add", "-A")
    git(src, "commit", "-m", "changed later")
    build = make_satellite(tmp_path, src, plan_commit=pinned)
    assert plan_source_commit(build) == pinned
    assert layout_source(build, tmp_path / "fw") == (src, pinned)
    result = check_layout(build, tmp_path / "fw")
    assert result.source == f"{src} at {pinned[:12]}"
    assert result.directives == ["X"] and result.owned == 1
    assert result.violations == []  # the working tree's later contract would leave x.py unowned


def test_9_the_newest_plan_commit_wins_and_other_commits_are_ignored(tmp_path):
    src = make_source(tmp_path, {"X": X_CONTRACT})
    first = head(src)
    build = make_satellite(tmp_path, src, plan_commit=first)
    second = commit_file(src, "note.txt", "n")
    git(build, "commit", "--allow-empty", "-m", "plan: q", "-m", f"Source-Commit: {second}")
    git(build, "commit", "--allow-empty", "-m", "feat: later", "-m", "Source-Commit: " + "f" * 40)
    assert plan_source_commit(build) == second


def test_9_with_no_plan_commit_the_working_tree_is_read_and_said(tmp_path):
    src = make_source(tmp_path, {"X": X_CONTRACT})
    build = make_satellite(tmp_path, src)
    assert plan_source_commit(build) is None
    write(src, ".ai/_directives/X.contract.md", contract(["delta_console/other.py"], []))  # unstaged
    result = check_layout(build, tmp_path / "fw")
    assert result.source == f"{src} (working tree)"
    assert result.violations == ["delta_console/x.py: no directive's §8.1 owns it"]


def test_9_a_build_that_is_no_satellite_reads_the_framework_root(tmp_path):
    framework = make_source(tmp_path, {"X": X_CONTRACT})
    build = init_repo(tmp_path / "build2")
    write(build, "delta_console/x.py", "")
    git(build, "add", "-A")
    assert layout_source(build, framework) == (framework, None)
    assert check_layout(build, framework).violations == []


def test_9_read_contracts_skips_archived_and_non_contracts(tmp_path):
    src = make_source(tmp_path, {"X": X_CONTRACT, "Y": contract(["tests/"])})
    write(src, ".ai/_directives/X.md", "front door")
    git(src, "add", "-A")
    git(src, "commit", "-m", "more")
    for commit in (None, head(src)):
        assert sorted(read_contracts(src, commit)) == ["X", "Y"]


def test_9_errors_propagate(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(RuntimeError, match="not a git repository"):
        plan_source_commit(outside)
    src = make_source(tmp_path, {"X": X_CONTRACT})
    with pytest.raises(RuntimeError):
        read_contracts(src, "0" * 40)
    build = make_satellite(tmp_path, src, plan_commit="0" * 40)
    with pytest.raises(RuntimeError):
        check_layout(build, tmp_path / "fw")


def test_9_conflicting_contracts_raise_never_an_empty_layout(tmp_path):
    src = make_source(
        tmp_path, {"X": contract(["delta_console/x.py"]), "Y": contract(["delta_console/"])}
    )
    build = make_satellite(tmp_path, src)
    with pytest.raises(ValueError, match="is owned by both X and Y"):
        check_layout(build, tmp_path / "fw")


# --- 13: the file queries ----------------------------------------------------------------------


def test_13_layout_files_lists_unignored_untracked_files(tmp_path):
    repo = init_repo(tmp_path / "r")
    write(repo, ".gitignore", "ignored.py\nbuild/\n")
    write(repo, "tracked.py")
    git(repo, "add", ".gitignore", "tracked.py")
    write(repo, "untracked.py")
    write(repo, "ignored.py")
    write(repo, "build/inside.py")
    assert layout_files(repo) == [".gitignore", "README.md", "tracked.py", "untracked.py"]
    assert "untracked.py" not in tracked_files(repo)
    assert "tracked.py" in tracked_files(repo)


def test_13_outside_a_repository_both_raise(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    for query in (layout_files, tracked_files):
        with pytest.raises(RuntimeError, match="git ls-files failed in"):
            query(outside)


# --- 10, 15, 16, 17: the gate -----------------------------------------------------------------


def gate_build(tmp_path):
    root = tmp_path / "root"
    build = root / "data" / "b1"
    (build / "scripts").mkdir(parents=True)
    (build / "data" / "subject").mkdir(parents=True)
    (build / "scripts" / "verify_sd01_a.py").write_text("print('SCRIPT RAN')\n")
    return root, build


def run_gate(root, layout, **kw):
    out = io.StringIO()
    code = gate.cmd_gate_run(root, "b1", out=out, running=lambda: [], layout=layout, **kw)
    return code, out.getvalue()


def test_10_a_violation_halts_before_any_script_archive_or_row(tmp_path):
    root, build = gate_build(tmp_path)
    seen = []

    def layout(build_dir, framework_root):
        seen.append((build_dir, framework_root))
        return LayoutResult("S", ["A"], 3, ["x.py: stray"])

    code, text = run_gate(root, layout)
    assert code == 1
    assert "[deltactl gate] layout: x.py: stray\n" in text
    assert text.endswith("[deltactl gate] FAILED layout check: 1 violation(s); no gate script run\n")
    assert "SCRIPT RAN" not in text
    assert seen == [(build, root)]
    assert (build / "data" / "subject").is_dir()
    assert not (build / "data" / ".gate-archive").exists()
    assert not (build / ".ai" / "reports" / "gate_runs").exists()  # no RUNS.md, no stale lock


def test_10_several_violations_print_one_line_each_then_the_count(tmp_path):
    root, _ = gate_build(tmp_path)
    code, text = run_gate(root, lambda b, f: LayoutResult("S", ["A"], 3, ["one", "two"]))
    assert code == 1
    assert text.index("layout: one\n") < text.index("layout: two\n")
    assert "FAILED layout check: 2 violation(s); no gate script run" in text


def test_10_a_clean_result_prints_its_line_before_the_scripts_output(tmp_path):
    root, build = gate_build(tmp_path)
    code, text = run_gate(root, lambda b, f: LayoutResult("S", ["A", "B"], 5, []))
    clean = "[deltactl gate] layout: 2 directive(s), 5 owned path(s) from S: clean\n"
    assert code == 0 and clean in text
    assert text.index(clean) < text.index("SCRIPT RAN")
    assert (build / ".ai" / "reports" / "gate_runs" / "RUNS.md").is_file()


def test_10_no_directive_prints_nothing_checked_and_the_scripts_run(tmp_path):
    root, _ = gate_build(tmp_path)
    code, text = run_gate(root, lambda b, f: LayoutResult("S", [], 0, []))
    line = "[deltactl gate] layout: no directive in S declares §8.1 owned files; nothing checked\n"
    assert code == 0 and text.index(line) < text.index("SCRIPT RAN")


def test_15_the_run_lock_comes_before_the_layout_check(tmp_path):
    root, build = gate_build(tmp_path)
    lock = build / ".ai" / "reports" / "gate_runs" / "RUNNING"
    lock.parent.mkdir(parents=True)
    lock.write_text("4242\n")
    called = []

    def layout(b, f):
        called.append(1)
        return LayoutResult("S", ["A"], 1, ["x: stray"])

    out = io.StringIO()
    with pytest.raises(RuntimeError, match="4242"):
        gate.cmd_gate_run(
            root, "b1", out=out, running=lambda: [], layout=layout, alive=lambda pid: True
        )
    assert called == []
    assert "layout" not in out.getvalue()
    assert lock.read_text() == "4242\n"


def test_16_no_directive_outranks_a_violation(tmp_path):
    root, _ = gate_build(tmp_path)
    code, text = run_gate(
        root, lambda b, f: LayoutResult(source="S", directives=[], owned=0, violations=["x: stray"])
    )
    assert code == 0
    assert "[deltactl gate] layout: no directive in S declares §8.1 owned files; nothing checked" in text
    assert "x: stray" not in text and "FAILED" not in text
    assert "SCRIPT RAN" in text


def test_17_the_default_is_the_real_check_and_no_flag_skips_it(capsys):
    import inspect

    assert inspect.signature(gate.cmd_gate_run).parameters["layout"].default is check_layout
    with pytest.raises(SystemExit) as caught:
        cli.main(["gate", "run", "--help"])
    assert caught.value.code == 0
    text = capsys.readouterr().out.lower()
    assert "--build" in text and "layout" not in text and "skip" not in text


# --- 11: the suite holds its own tree to the layout -------------------------------------------


def test_11_this_tree_answers_to_its_contracts():
    inside = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=TREE, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )
    if inside.returncode != 0:
        pytest.skip("not a git work tree")
    from delta_console.build_records import satellite_root

    if satellite_root(TREE) is not None:
        repo, commit = layout_source(TREE, TREE)
    else:
        repo, commit = TREE, None
    contracts = read_contracts(repo, commit)
    layout = read_layout(contracts)
    if not any(owned_paths(text) is not None for text in contracts.values()):
        pytest.skip("no contract declares §8.1 owned files")
    files = layout_files(TREE)
    assert boundary_violations(TREE, layout, files) == []
    assert coverage_violations(layout, [f for f in files if f.startswith("delta_console/")]) == []
