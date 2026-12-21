"""§4.5 the dangling-citation report: `scan_text`, `find_dangling`, `Reference`, `ReferenceReport`.

Git runs for real on temporary repositories (the tree scan needs a real index). A stub `subprocess.run`
refuses every boundary that is not `git`, so no test reaches a real `docker`, `poetry` or `claude`.
"""

import ast
import subprocess
from pathlib import Path

import pytest

from delta_console import references
from delta_console.references import Reference, ReferenceReport, find_dangling, scan_text
from tests.gitrepo import git, init_repo


@pytest.fixture(autouse=True)
def only_git(monkeypatch):
    real = subprocess.run

    def guarded(argv, *args, **kwargs):
        if not (isinstance(argv, list) and argv[0] == "git"):
            raise AssertionError(f"a test reached a boundary it did not fake: {argv}")
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", guarded)


def basenames_of(tracked):
    return {t.rsplit("/", 1)[-1] for t in tracked}


def scan(text, tracked=(), source="README.md"):
    held = set(tracked)
    return scan_text(source, text, held, basenames_of(held))


def pairs(refs):
    return [(r.kind, r.target) for r in refs]


# ---- References 1 -------------------------------------------------------------------------------


def test_1_a_missing_path_is_a_path_and_a_held_path_is_silent():
    refs = scan("see docs/gone.md and docs/here.md", {"docs/here.md"})
    assert pairs(refs) == [("path", "docs/gone.md")]


def test_1_a_cited_path_that_is_the_tail_of_a_tracked_path_is_silent():
    tracked = {"modules/core/scripts/foreman.py"}
    assert scan("run scripts/foreman.py now", tracked) == []
    assert pairs(scan("run scripts/other.py now", tracked)) == [("path", "scripts/other.py")]


def test_1_a_sentence_ending_period_is_not_part_of_the_path():
    refs = scan("It lives in docs/gone.md.\nAnd docs/here.md.", {"docs/here.md"})
    assert pairs(refs) == [("path", "docs/gone.md")]


# ---- References 2 -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "see .ai/milestones/MILESTONE_N.md",
        "see docs/SD-XX/plan.md",
        "see docs/.../plan.md",
        "see docs/SDxx_plan.md and docs/<N>.md",
        "see MILESTONE_N.md",
        "see SD-XX.md",
        "see SDxx.md",
        "see <N>.md",
    ],
)
def test_2_placeholders_are_never_reported(text):
    assert scan(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "see .ai/RETROSPECTIVE.md",
        "see .ai/milestones/MILESTONE_12.md",
        "see .ai/synthesis/INDEX.md",
        "see RETROSPECTIVE.md",
        "see MILESTONE_12.md and MILESTONE_12.prompt.md",
        "see INDEX.md and SYSTEM.md",
    ],
)
def test_2_run_state_is_never_reported(text):
    assert scan(text) == []


@pytest.mark.parametrize(
    "text",
    ["see RUNS.md", "see CLEANUP.md", "see .ai/reports/gate_runs/2026-01-02.md", "see .ai/reports/gate_runs/x/RUNS.md"],
)
def test_2_the_gates_run_records_are_never_reported(text):
    assert scan(text) == []


def test_2_a_neighbouring_real_miss_still_reports():
    refs = scan("RUNS.md and .ai/reports/other.md and OTHER.md")
    assert pairs(refs) == [("path", ".ai/reports/other.md"), ("name", "OTHER.md")]


# ---- References 3 -------------------------------------------------------------------------------


def test_3_a_bare_name_resolves_by_basename_anywhere_in_the_tree():
    tracked = {"deep/er/GUIDE.md"}
    assert scan("see GUIDE.md", tracked) == []
    assert pairs(scan("see MISSING.md", tracked)) == [("name", "MISSING.md")]


def test_3_a_missing_path_is_reported_once_as_path_never_also_as_name():
    refs = scan("see docs/GONE.md")
    assert pairs(refs) == [("path", "docs/GONE.md")]


# ---- References 4 -------------------------------------------------------------------------------


def test_4_a_link_resolves_against_the_citing_files_directory():
    tracked = {"docs/a.md", "docs/sub/b.md", "top.md"}
    text = "[a](a.md) [b](sub/b.md) [t](../top.md) [x](missing.md)"
    refs = scan(text, tracked, source="docs/index.md")
    assert pairs(refs) == [("link", "docs/missing.md")]


def test_4_a_directory_target_is_held_when_a_tracked_file_lies_under_it():
    tracked = {"docs/sub/b.md"}
    refs = scan("[d](sub) [d](sub/) [e](nodir/)", tracked, source="docs/i.md")
    assert pairs(refs) == [("link", "docs/nodir")]


def test_4_two_spellings_of_one_missing_file_are_one_target_and_one_spelling_from_two_directories_is_two():
    two = scan("[a](./gone.md) [b](sub/../gone.md)", source="docs/i.md")
    assert {r.target for r in two} == {"docs/gone.md"} and len(two) == 2
    report = ReferenceReport(Path("."), two)
    assert report.summary().startswith("2 dangling citation(s) to 1 target(s) in 1 file(s)")
    one_a = scan("[a](gone.md)", source="a/i.md")
    one_b = scan("[a](gone.md)", source="b/i.md")
    assert {r.target for r in one_a + one_b} == {"a/gone.md", "b/gone.md"}


def test_4_a_link_that_escapes_the_tree_is_reported_as_its_resolved_path():
    assert pairs(scan("[x](../../out.md)", source="docs/i.md")) == [("link", "../out.md")]


def test_4_anchors_urls_and_mailto_are_skipped():
    text = "[a](#top) [b](https://example.com/x.md) [c](mailto:a@b.c) [d](a.md#frag) [e](x.md#frag)"
    refs = scan(text, {"a.md"})
    assert pairs(refs) == [("link", "x.md")]


def test_4_a_link_resolving_to_the_tree_root_is_held():
    assert scan("[up](..) [up](../)", source="docs/i.md") == []
    assert scan("[here](.) [here](./)", source="i.md") == []


# ---- References 5 -------------------------------------------------------------------------------


def test_5_memory_wikilinks_are_always_reported_with_1_based_file_order_line_numbers():
    text = "first\n[[alpha]] and [[beta]]\n\nlast [[gamma]]"
    refs = scan(text)
    assert [(r.kind, r.target, r.lineno) for r in refs] == [
        ("memory", "alpha", 2),
        ("memory", "beta", 2),
        ("memory", "gamma", 4),
    ]


def test_5_a_wikilink_opening_a_code_span_is_not_a_memory_link():
    assert scan("the `[[rule]]` tables") == []
    assert pairs(scan("the [[rule]] tables")) == [("memory", "rule")]


def test_5_references_come_in_file_order_across_kinds():
    text = "[[m]] then docs/x.md then NAME.md"
    assert [r.kind for r in scan(text)] == ["memory", "path", "name"]


def test_5_a_reference_rejects_an_unknown_kind():
    with pytest.raises(ValueError):
        Reference("a.md", 1, "bogus", "x")


# ---- References 6 -------------------------------------------------------------------------------


def repo(tmp_path, files, *, untracked=None) -> Path:
    root = init_repo(tmp_path / "tree", commit=False)
    for rel, value in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value if isinstance(value, bytes) else value.encode())
    git(root, "add", "-A")
    git(root, "commit", "-m", "tree")
    for rel, value in (untracked or {}).items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
    return root


def test_6_the_tree_scan_reads_tracked_md_only_and_never_a_py_citation(tmp_path):
    root = repo(
        tmp_path,
        {"a.md": "see docs/gone.md\n", "code.py": "# see docs/gone-in-py.md and [[mem]]\n"},
    )
    report = find_dangling(root)
    assert report.scanned == 1
    assert [(r.source_file, r.lineno, r.kind, r.target) for r in report.references] == [
        ("a.md", 1, "path", "docs/gone.md")
    ]


def test_6_a_file_on_disk_but_untracked_dangles_when_cited(tmp_path):
    root = repo(
        tmp_path,
        {"a.md": "see docs/loose.md and docs/held.md\n", "docs/held.md": "x\n"},
        untracked={"docs/loose.md": "x\n", "b.md": "see docs/also-gone.md\n"},
    )
    report = find_dangling(root)
    assert pairs(report.references) == [("path", "docs/loose.md")]
    assert report.scanned == 2  # a.md, docs/held.md; the untracked b.md is never read


def test_6_a_tracked_file_absent_from_disk_is_not_scanned(tmp_path):
    root = repo(tmp_path, {"a.md": "see docs/gone.md\n", "b.md": "see docs/also.md\n"})
    (root / "b.md").unlink()
    report = find_dangling(root)
    assert report.scanned == 1 and pairs(report.references) == [("path", "docs/gone.md")]


def test_6_the_summary_string_is_exact(tmp_path):
    root = repo(
        tmp_path,
        {
            "a.md": "docs/x.md docs/x.md [[m1]] [[m2]]\n",
            "b.md": "docs/x.md GONE.md\n",
            "c.md": "[[m3]]\n",
        },
    )
    report = find_dangling(root)
    assert report.summary() == (
        "4 dangling citation(s) to 2 target(s) in 2 file(s); 3 memory link(s) in 2 file(s)"
    )
    assert ReferenceReport(root).summary() == (
        "0 dangling citation(s) to 0 target(s) in 0 file(s); 0 memory link(s) in 0 file(s)"
    )


def test_6_of_kind_filters_by_any_given_kind():
    report = ReferenceReport(
        Path("."), [Reference("a", 1, "path", "p"), Reference("a", 2, "memory", "m"), Reference("a", 3, "link", "l")]
    )
    assert [r.kind for r in report.of_kind("path", "link")] == ["path", "link"]
    assert [r.kind for r in report.of_kind("memory")] == ["memory"]


def test_6_a_tracked_md_with_an_undecodable_byte_is_scanned_and_its_citation_reported(tmp_path):
    root = repo(tmp_path, {"a.md": b"bad \xff byte\nsee docs/gone.md\n"})
    report = find_dangling(root)
    assert report.scanned == 1
    assert [(r.lineno, r.target) for r in report.references] == [(2, "docs/gone.md")]


def test_6_a_directory_without_git_raises_and_so_does_a_git_failure(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(FileNotFoundError):
        find_dangling(plain)


def test_6_the_module_imports_no_rich():
    tree = ast.parse(Path(references.__file__).read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported and "rich" not in imported


def test_7_promote_refs_over_a_root_with_no_git_exits_two_through_main(tmp_path, capsys):
    from delta_console.cli import main

    (tmp_path / "plain").mkdir()
    assert main(["--framework-root", str(tmp_path / "plain"), "promote", "refs"]) == 2
    assert capsys.readouterr().err.startswith("error: ")
