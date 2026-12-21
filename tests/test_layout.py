"""§4.8 1-17 (layout cases): the directive layout, its checks and its sourcing. Git repos are made here."""

import inspect
from pathlib import Path

import pytest

from delta_console import layout as layout_module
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

ZEROS = "0" * 40


def contract(owned=None, consumes=None, indent=""):
    """A contract text as the contracts write it: §8.1 and §8.2 each a heading and a fenced block."""
    parts = ["# Contract", "", "## 8. Layout", ""]
    if owned is not None:
        parts += ["### 8.1 Owned files", "", f"{indent}```"] + [indent + x for x in owned] + [f"{indent}```", ""]
    if consumes is not None:
        parts += ["### 8.2 Consumes", "", f"{indent}```"] + [indent + x for x in consumes] + [f"{indent}```", ""]
    return "\n".join(parts) + "\n"


def make_layout(owners, consumes=None):
    return Layout(
        owners=dict(owners),
        consumes={k: frozenset(v) for k, v in (consumes or {}).items()},
    )


def make_tree(tmp_path, files, *, track=True):
    """A git repository holding `files` (path -> text); returns (root, tracked file list)."""
    root = init_repo(tmp_path / "tree")
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    if track:
        git(root, "add", "-A")
    return root, tracked_files(root)


# ---- 1 owned_paths ---------------------------------------------------------------------------


def test_1_owned_paths_comments_blanks_and_directories():
    text = contract(["delta_console/a.py  # §4.1 a", "", "tests/a#b.py", "tests/"])
    assert owned_paths(text) == ["delta_console/a.py", "tests/a#b.py", "tests/"]


def test_1_owned_paths_none_without_heading_and_error_without_block():
    assert owned_paths(contract(consumes=["import os"])) is None
    with pytest.raises(ValueError, match="§8.1 has no fenced block"):
        owned_paths("## 8.1 Owned\n\nno fence here\n\n## 9. next\n```\nx\n```\n")


# ---- 2 fenced_block --------------------------------------------------------------------------


def test_2_only_the_first_block_under_the_exact_heading():
    text = "\n".join(
        [
            "## 8. Layout", "```", "before", "```",
            "### 8.1 Owned", "```", "mine", "```", "```", "second", "```",
            "### 8.2 Consumes", "```", "after", "```",
        ]
    )
    assert fenced_block(text, "8.1") == ["mine"]
    assert fenced_block(text, "8") == ["before"]
    assert fenced_block(text, "8.3") is None


def test_2_deeper_heading_does_not_end_the_section():
    text = "### 8.1 Owned\n\n#### detail\n\n```\nkept\n```\n"
    assert fenced_block(text, "8.1") == ["kept"]


def test_2_same_or_higher_heading_ends_the_section():
    text = "### 8.1 Owned\ntext\n### 8.2 Next\n```\nnot mine\n```\n"
    with pytest.raises(ValueError, match="§8.1 has no fenced block"):
        fenced_block(text, "8.1")
    text = "### 8.1 Owned\ntext\n## 9. Higher\n```\nnot mine\n```\n"
    with pytest.raises(ValueError, match="§8.1 has no fenced block"):
        fenced_block(text, "8.1")


def test_2_heading_inside_a_fence_is_not_a_heading():
    text = "```\n### 8.1 Fake\n```\n### 8.1 Real\n```\nreal\n```\n"
    assert fenced_block(text, "8.1") == ["real"]


def test_2_a_comment_line_inside_the_block_does_not_end_it():
    text = "### 8.1 Owned\n```\n# a comment\nx.py\n```\n"
    assert fenced_block(text, "8.1") == ["# a comment", "x.py"]


# ---- 3 consumed_names ------------------------------------------------------------------------


def test_3_consumed_names_entries():
    text = contract(
        consumes=[
            "from delta_console.framework import run_script, preflight  # DeltaConsoleCore DeltaConsole/framework.run_script",
            "import delta_console.cli",
            "",
            "from delta_console.x import *",
        ]
    )
    assert consumed_names(text) == [
        ("delta_console.framework", "run_script"),
        ("delta_console.framework", "preflight"),
        ("delta_console.cli", None),
        ("delta_console.x", "*"),
    ]


def test_3_empty_block_and_missing_section():
    assert consumed_names(contract(consumes=[])) == []
    assert consumed_names(contract(owned=["a.py"])) is None


@pytest.mark.parametrize("line", ["x = 1", "from .a import f", "import a; import b", "from a import (", "def f(): pass"])
def test_3_a_line_that_is_not_one_absolute_import(line):
    text = contract(consumes=["import ok", line])
    with pytest.raises(ValueError, match=r"§8.2 line 2 is not one absolute import") as caught:
        consumed_names(text)
    assert repr(line) in str(caught.value)


def test_3_comment_is_not_inspected():
    assert consumed_names(contract(consumes=["import a  # x = 1; syntax ( error"])) == [("a", None)]


# ---- 4 read_layout ---------------------------------------------------------------------------


def test_4_same_path_in_two_contracts():
    contracts = {"B": contract(["delta_console/x.py"]), "A": contract(["delta_console/x.py"])}
    with pytest.raises(ValueError, match="delta_console/x.py is owned by both A and B"):
        read_layout(contracts)


def test_4_file_under_a_directory_another_owns_in_either_order():
    contracts = {"X": contract(["delta_console/x.py"]), "Y": contract(["delta_console/"])}
    with pytest.raises(ValueError, match="^delta_console/x.py is owned by both X and Y$"):
        read_layout(contracts)
    contracts = {"X": contract(["delta_console/"]), "Y": contract(["delta_console/x.py"])}
    with pytest.raises(ValueError, match="^delta_console/x.py is owned by both X and Y$"):
        read_layout(contracts)


def test_4_contract_without_8_1_owns_nothing_but_consumes():
    layout = read_layout(
        {"A": contract(["delta_console/a.py"]), "N": contract(consumes=["import json", "from a import b"])}
    )
    assert layout.owners == {"delta_console/a.py": "A"}
    assert layout.consumes["N"] == frozenset({("json", None), ("a", "b")})


def test_4_layout_owner_of_and_roots():
    layout = make_layout({"delta_console/": "Core", "delta_console/sub/": "Sub", "tests/t.py": "T", "README.md": "R"})
    assert layout.owner_of("delta_console/x.py") == "Core"
    assert layout.owner_of("delta_console/sub/y.py") == "Sub"
    assert layout.owner_of("tests/t.py") == "T"
    assert layout.owner_of("tests/other.py") is None
    assert layout.owner_of("README.md") == "R"
    assert layout.roots == {"delta_console/", "tests/"}
    with pytest.raises(Exception):
        layout.owners = {}  # frozen


# ---- 5 coverage ------------------------------------------------------------------------------


def test_5_tracked_unowned_is_reported_untracked_and_outside_are_not(tmp_path):
    root, tracked = make_tree(
        tmp_path,
        {"delta_console/x.py": "", "delta_console/dir/y.py": "", "scripts/s.py": ""},
    )
    (root / "delta_console" / "untracked.py").write_text("")
    layout = make_layout({"delta_console/dir/": "D", "tests/t.py": "T"})
    assert "README.md" in tracked
    assert coverage_violations(layout, tracked) == [
        "delta_console/x.py: no directive's §8.1 owns it",
    ]
    assert coverage_violations(layout, tracked_files(root)) == coverage_violations(layout, tracked)


def test_5_violations_are_sorted_and_owned_absent_paths_are_free():
    layout = make_layout({"tests/t.py": "T", "delta_console/gone.py": "G"})
    given = ["delta_console/z.py", "delta_console/b.py", "tests/t.py"]
    expected = [
        "delta_console/b.py: no directive's §8.1 owns it",
        "delta_console/z.py: no directive's §8.1 owns it",
    ]
    assert coverage_violations(layout, given) == expected
    assert coverage_violations(layout, list(reversed(given))) == expected


# ---- 6, 7, 14 boundary -----------------------------------------------------------------------

OWNERS = {
    "delta_console/__init__.py": "Core",
    "delta_console/a.py": "A",
    "delta_console/b.py": "B",
    "delta_console/b2.py": "B",
    "delta_console/sub/deep.py": "Core",
    "tests/gitrepo.py": "Git",
    "tests/test_b.py": "B",
}


def check(tmp_path, files, consumes=None, owners=None):
    root, tracked = make_tree(tmp_path, files)
    layout = make_layout(owners or OWNERS, consumes)
    return boundary_violations(root, layout, tracked)


def test_6_from_import_reported_unless_listed(tmp_path):
    files = {"delta_console/a.py": "def f(): pass\n", "delta_console/b.py": "from delta_console.a import f\n"}
    assert check(tmp_path, files) == [
        "delta_console/b.py:1: from delta_console.a import f reaches A; B's §8.2 does not list it"
    ]


def test_6_listed_import_is_clean(tmp_path):
    files = {"delta_console/a.py": "", "delta_console/b.py": "from delta_console.a import f\n"}
    assert check(tmp_path, files, {"B": {("delta_console.a", "f")}}) == []


def test_6_plain_import_needs_plain_listing(tmp_path):
    files = {"delta_console/a.py": "", "delta_console/b.py": "import delta_console.a\n"}
    assert check(tmp_path, files) == [
        "delta_console/b.py:1: import delta_console.a reaches A; B's §8.2 does not list it"
    ]
    assert check(tmp_path / "ok", files, {"B": {("delta_console.a", None)}}) == []


def test_6_function_local_import_is_checked(tmp_path):
    files = {
        "delta_console/a.py": "",
        "delta_console/b.py": "def g():\n    if True:\n        from delta_console.a import f\n",
    }
    assert check(tmp_path, files) == [
        "delta_console/b.py:3: from delta_console.a import f reaches A; B's §8.2 does not list it"
    ]


def test_6_own_stem_is_free(tmp_path):
    files = {"delta_console/b.py": "from delta_console.b2 import q\nimport delta_console.b2\n", "delta_console/b2.py": ""}
    assert check(tmp_path, files) == []


def test_6_relative_import_is_made_absolute(tmp_path):
    files = {"delta_console/a.py": "", "delta_console/b.py": "from .a import f\n"}
    assert check(tmp_path, files) == [
        "delta_console/b.py:1: from delta_console.a import f reaches A; B's §8.2 does not list it"
    ]
    assert check(tmp_path / "ok", files, {"B": {("delta_console.a", "f")}}) == []


def test_6_relative_import_two_levels_strips_one_more(tmp_path):
    files = {"delta_console/a.py": "", "delta_console/sub/deep.py": "from ..a import f\n"}
    assert check(tmp_path, files) == [
        "delta_console/sub/deep.py:1: from delta_console.a import f reaches A; Core's §8.2 does not list it"
    ]


def test_6_aliased_module_import_is_judged_without_its_alias(tmp_path):
    files = {
        "delta_console/a.py": "",
        "delta_console/b.py": "import delta_console.a as mod\nmod.f()\nmod.anything\n",
    }
    assert check(tmp_path, files, {"B": {("delta_console.a", None)}}) == []
    assert check(tmp_path / "bad", files) == [
        "delta_console/b.py:1: import delta_console.a reaches A; B's §8.2 does not list it"
    ]


def test_7_package_submodule_routing(tmp_path):
    files = {
        "delta_console/__init__.py": "",
        "delta_console/a.py": "",
        "delta_console/b.py": "from delta_console import a\n",
    }
    assert check(tmp_path, files) == [
        "delta_console/b.py:1: from delta_console import a reaches A; B's §8.2 does not list it"
    ]
    assert check(tmp_path / "ok", files, {"B": {("delta_console", "a")}}) == []


def test_7_package_attribute_targets_the_package(tmp_path):
    files = {"delta_console/__init__.py": "x = 1\n", "delta_console/b.py": "from delta_console import x\n"}
    assert check(tmp_path, files) == [
        "delta_console/b.py:1: from delta_console import x reaches Core; B's §8.2 does not list it"
    ]


def test_7_tests_module_and_beside_importer(tmp_path):
    files = {
        "tests/gitrepo.py": "",
        "tests/test_b.py": "from tests.gitrepo import init_repo\nfrom gitrepo import init_repo\nimport json\n",
    }
    assert check(tmp_path, files, {"B": {("tests.gitrepo", "init_repo")}}) == [
        "tests/test_b.py:2: gitrepo resolves only beside the importer; import it as tests.gitrepo"
    ]
    assert check(tmp_path / "bare", files) == [
        "tests/test_b.py:1: from tests.gitrepo import init_repo reaches Git; B's §8.2 does not list it",
        "tests/test_b.py:2: gitrepo resolves only beside the importer; import it as tests.gitrepo",
    ]


def test_7_unowned_file_beside_the_importer_is_no_violation(tmp_path):
    files = {"tests/helper.py": "", "tests/test_b.py": "import helper\n"}
    assert check(tmp_path, files) == []


def test_7_standard_library_and_third_party_are_not_checked(tmp_path):
    files = {"delta_console/b.py": "import json\nimport pytest\nfrom os import path\nfrom collections.abc import Callable\n"}
    assert check(tmp_path, files) == []


def test_7_violations_are_sorted_by_path_then_line(tmp_path):
    files = {
        "delta_console/a.py": "",
        "delta_console/b.py": "def g():\n    import delta_console.a\nimport delta_console.a\n",
        "delta_console/sub/deep.py": "import delta_console.a\n",
    }
    got = check(tmp_path, files)
    assert [v.split(" ")[0] for v in got] == [
        "delta_console/b.py:2:",
        "delta_console/b.py:3:",
        "delta_console/sub/deep.py:1:",
    ]


def test_8_a_file_that_does_not_parse_is_one_violation(tmp_path):
    files = {"delta_console/b.py": "def (:\n", "delta_console/a.py": ""}
    got = check(tmp_path, files)
    assert len(got) == 1 and got[0].startswith("delta_console/b.py: does not parse: ")


def test_8_unowned_unparsable_file_is_ignored_here(tmp_path):
    assert check(tmp_path, {"scripts/x.py": "def (:\n"}) == []


def test_14_a_tracked_file_deleted_from_the_tree(tmp_path):
    root, tracked = make_tree(tmp_path, {"delta_console/b.py": "import delta_console.a\n", "delta_console/a.py": ""})
    (root / "delta_console" / "b.py").unlink()
    assert "delta_console/b.py" in tracked
    assert boundary_violations(root, make_layout(OWNERS), tracked) == []


# ---- 12 indented blocks ----------------------------------------------------------------------


def test_12_indented_fence_loses_its_indentation():
    lines = ["from a import b  # x", "import c.d"]
    plain = contract(consumes=lines)
    nested = "1. **Names.**\n\n" + contract(consumes=lines, indent="   ").replace("### 8.2 Consumes\n\n   ", "### 8.2 Consumes\n\n1. **Names.**\n\n   ", 1)
    assert "   ```" in nested
    assert fenced_block(nested, "8.2") == lines
    assert consumed_names(nested) == consumed_names(plain) == [("a", "b"), ("c.d", None)]


def test_12_a_line_indented_less_than_the_fence_loses_only_its_whitespace():
    text = "### 8.2 C\n\n   ```\n   keep\n  less\n       more\n   ```\n"
    assert fenced_block(text, "8.2") == ["keep", "less", "    more"]


# ---- 13 file listings ------------------------------------------------------------------------


def test_13_layout_files_lists_tracked_and_untracked_unignored(tmp_path):
    root, _ = make_tree(tmp_path, {"delta_console/t.py": "", ".gitignore": "ignored.py\nbuild/\n"})
    (root / "delta_console" / "new.py").write_text("")
    (root / "ignored.py").write_text("")
    (root / "build").mkdir()
    (root / "build" / "x.py").write_text("")
    listed = layout_files(root)
    assert "delta_console/t.py" in listed and "delta_console/new.py" in listed
    assert "ignored.py" not in listed and "build/x.py" not in listed
    assert listed == sorted(set(listed))
    assert "delta_console/new.py" not in tracked_files(root)
    assert "delta_console/t.py" in tracked_files(root)


def test_13_outside_a_repository_raises(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    for fn in (layout_files, tracked_files):
        with pytest.raises(RuntimeError, match="git ls-files failed in"):
            fn(plain)


def test_13_tracked_files_runs_git_with_the_given_controls(tmp_path, monkeypatch):
    seen = {}

    class Done:
        returncode = 0
        stdout = b"a.py\0\0b.py\0"
        stderr = b""

    def fake(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        return Done()

    monkeypatch.setattr(layout_module.subprocess, "run", fake)
    assert tracked_files(tmp_path) == ["a.py", "b.py"]
    assert seen["argv"] == ["git", "ls-files", "-z"]
    kw = seen["kwargs"]
    assert kw["cwd"] == tmp_path and kw["timeout"] == 30 and kw["capture_output"] is True
    assert kw["stdin"] is layout_module.subprocess.DEVNULL
    layout_files(tmp_path)
    assert seen["argv"] == ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]


# ---- 9 sourcing ------------------------------------------------------------------------------


def make_source(tmp_path):
    """A source repository whose first commit's contract owns delta_console/a.py; returns (repo, commit)."""
    repo = init_repo(tmp_path / "src")
    first = commit_file(repo, ".ai/_directives/A.contract.md", contract(["delta_console/a.py"], ["import json"]))
    commit_file(repo, ".ai/_directives/_archived/Old.contract.md", contract(["delta_console/old.py"]))
    commit_file(repo, ".ai/_directives/A.md", "front door")
    return repo, first


def make_satellite(tmp_path, repo, source_commit=None):
    build = init_repo(tmp_path / "build")
    (build / ".ai").mkdir()
    (build / ".ai" / "source_root").write_text(str(repo))
    commit_file(build, "delta_console/a.py", "")
    if source_commit is not None:
        commit_file(build, "plan.txt", "p", f"plan: some plan\n\nSource-Commit: {source_commit}")
    return build


def test_9_reads_contracts_at_the_source_commit(tmp_path):
    repo, first = make_source(tmp_path)
    # the source's working tree moves on after `first`
    (repo / ".ai/_directives/A.contract.md").write_text(contract(["delta_console/elsewhere.py", "tests/"]))
    commit_file(repo, ".ai/_directives/B.contract.md", contract(["delta_console/b.py"]))
    build = make_satellite(tmp_path, repo, first)
    result = check_layout(build, tmp_path / "unused-fw")
    assert isinstance(result, LayoutResult)
    assert result.source == f"{repo} at {first[:12]}"
    assert result.directives == ["A"] and result.owned == 1
    assert result.violations == []
    assert layout_source(build, tmp_path / "unused-fw") == (repo, first)


def test_9_newest_plan_commit_with_a_trailer_wins(tmp_path):
    repo, first = make_source(tmp_path)
    second = commit_file(repo, ".ai/_directives/B.contract.md", contract(["delta_console/b.py"]))
    build = make_satellite(tmp_path, repo, first)
    commit_file(build, "p2.txt", "p", f"plan: newer\n\nSource-Commit: {second}")
    commit_file(build, "p3.txt", "p", "feat: not a plan\n\nSource-Commit: " + ZEROS)
    commit_file(build, "p4.txt", "p", "plan: no trailer")
    assert plan_source_commit(build) == second
    assert check_layout(build, tmp_path / "fw").directives == ["A", "B"]


def test_9_no_plan_commit_reads_the_working_tree_and_says_so(tmp_path):
    repo, first = make_source(tmp_path)
    (repo / ".ai/_directives/A.contract.md").write_text(contract(["delta_console/a.py", "delta_console/c.py"]))
    build = make_satellite(tmp_path, repo)
    assert plan_source_commit(build) is None
    result = check_layout(build, tmp_path / "fw")
    assert result.source == f"{repo} (working tree)"
    assert result.owned == 2 and result.directives == ["A"]


def test_9_framework_root_is_the_repo_without_a_satellite_record(tmp_path):
    fw = init_repo(tmp_path / "fw")
    commit_file(fw, ".ai/_directives/Z.contract.md", contract(["delta_console/z.py"]))
    build = init_repo(tmp_path / "plain-build")
    assert layout_source(build, fw) == (fw, None)
    result = check_layout(build, fw)
    assert result.directives == ["Z"] and result.source == f"{fw} (working tree)"
    assert result.violations == []


def test_9_violations_come_coverage_then_boundary(tmp_path):
    repo = init_repo(tmp_path / "src")
    commit_file(
        repo,
        ".ai/_directives/A.contract.md",
        contract(["delta_console/a.py", "delta_console/b.py", "delta_console/c.py"], ["import json"]),
    )
    build = init_repo(tmp_path / "build")
    (build / ".ai").mkdir()
    (build / ".ai" / "source_root").write_text(str(repo))
    commit_file(build, "delta_console/a.py", "")
    commit_file(build, "delta_console/zz.py", "")
    result = check_layout(build, tmp_path / "fw")
    assert result.violations == ["delta_console/zz.py: no directive's §8.1 owns it"]


def test_9_plan_source_commit_outside_a_repository_raises(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(RuntimeError, match="not a git repository"):
        plan_source_commit(plain)


def test_9_reader_errors_reach_the_caller(tmp_path):
    repo, _ = make_source(tmp_path)
    with pytest.raises(RuntimeError):
        read_contracts(repo, ZEROS)

    fw = init_repo(tmp_path / "fw")
    commit_file(fw, ".ai/_directives/X.contract.md", contract(["delta_console/x.py"]))
    commit_file(fw, ".ai/_directives/Y.contract.md", contract(["delta_console/"]))
    build = init_repo(tmp_path / "build")
    with pytest.raises(ValueError, match="is owned by both X and Y"):
        check_layout(build, fw)


def test_9_read_contracts_skips_archived_and_non_contracts(tmp_path):
    repo, first = make_source(tmp_path)
    head_commit = head(repo)
    for commit in (None, head_commit):
        got = read_contracts(repo, commit)
        assert sorted(got) == ["A"] and got["A"].startswith("# Contract")
    assert read_contracts(repo, first).keys() == {"A"}


# ---- 11 the suite holds its own tree to the layout -------------------------------------------


def test_11_this_tree_keeps_to_its_directives_layout():
    tree = Path(__file__).resolve().parent.parent
    try:
        files = layout_files(tree)
    except RuntimeError:
        pytest.skip("not a git work tree")
    repo, commit = layout_source(tree, tree)
    layout = read_layout(read_contracts(repo, commit))
    if not layout.owners:
        pytest.skip("its contracts declare no §8.1 owned files")
    assert boundary_violations(tree, layout, files) == []
    inside = [f for f in files if f.startswith("delta_console/")]
    assert coverage_violations(layout, inside) == []


def test_layout_signature_defaults():
    from delta_console import gate

    assert inspect.signature(gate.cmd_gate_run).parameters["layout"].default is check_layout
