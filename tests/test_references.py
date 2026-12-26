"""The dangling-citation report: `scan_text`, `find_dangling`, `ReferenceReport` and the
`promote refs` command (Contract §7.1 References 1-7).

Git runs for real on temporary repositories. No test reaches `docker`, `poetry` or `claude`.
"""

import subprocess
from pathlib import Path

import pytest

from delta_console import references
from delta_console.cli import main
from delta_console.references import Reference, ReferenceReport, find_dangling, scan_text
from tests.gitrepo import git, init_repo

_real_run = subprocess.run


@pytest.fixture(autouse=True)
def _no_boundary(monkeypatch):
    def guarded(argv, *args, **kwargs):
        first = argv if isinstance(argv, str) else (argv[0] if argv else "")
        if str(first).split(" ")[0] in ("docker", "poetry", "claude"):
            raise AssertionError(f"a test reached the boundary: {argv!r}")
        return _real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", guarded)


@pytest.fixture(autouse=True)
def _wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.delenv("NO_COLOR", raising=False)


def scan(text, tracked=(), source="README.md"):
    tracked = set(tracked)
    return scan_text(source, text, tracked, {t.rsplit("/", 1)[-1] for t in tracked})


def pairs(refs):
    return [(r.kind, r.target) for r in refs]


def repo(tmp_path, files, *, untracked=()):
    root = init_repo(tmp_path / "tree", commit=False)
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content if isinstance(content, bytes) else content.encode())
    git(root, "add", "-A")
    git(root, "commit", "-m", "tree")
    for rel in untracked:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("untracked\n")
    return root


# --- 1: held paths, missing paths, the sentence-ending period --------------------------------


def test_refs_1_a_held_path_is_silent():
    assert scan("see docs/guide.md here", {"docs/guide.md"}) == []


def test_refs_1_the_tail_of_a_held_path_is_silent():
    assert scan("run scripts/foreman.py now", {"modules/core/scripts/foreman.py"}) == []


def test_refs_1_a_missing_path_is_a_path_and_the_period_is_not_part_of_it():
    refs = scan("see docs/missing.md.", {"docs/guide.md"})
    assert pairs(refs) == [("path", "docs/missing.md")]


def test_refs_1_a_tail_must_be_a_whole_component():
    refs = scan("see scripts/foreman.py", {"modules/core/myscripts/foreman.py"})
    assert pairs(refs) == [("path", "scripts/foreman.py")]


# --- 2: placeholders and run state -----------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "MILESTONE_N.md",
        ".ai/milestones/MILESTONE_N.md",
        "docs/SD-XX.md",
        "docs/SDxx.md",
        ".ai/_directives/...md",
        "docs/<N>.md",
        "docs/NN/a.md",
    ],
)
def test_refs_2_a_placeholder_is_never_reported(text):
    assert scan(f"see {text} here") == []


@pytest.mark.parametrize(
    "text", [".ai/RETROSPECTIVE.md", ".ai/synthesis/x.md", "MILESTONE_12.md", "MILESTONE_3.prompt.md"]
)
def test_refs_2_run_state_is_never_reported(text):
    assert scan(f"see {text} here") == []


def test_refs_2_the_gate_run_records_are_never_reported():
    assert scan("see RUNS.md") == []
    assert scan("see CLEANUP.md") == []
    assert scan("see .ai/reports/gate_runs/2026/run1.json") == []
    assert scan("see .ai/reports/gate_runs/x.md") == []


def test_refs_2_a_report_that_is_not_a_gate_run_record_is_reported():
    assert pairs(scan("see .ai/reports/other/x.md")) == [("path", ".ai/reports/other/x.md")]


# --- 3: names ---------------------------------------------------------------------------------


def test_refs_3_a_bare_name_resolves_by_basename_anywhere():
    assert scan("see CONTRACT.md", {"deep/er/CONTRACT.md"}) == []


def test_refs_3_a_missing_bare_name_is_a_name():
    assert pairs(scan("see GONE.md")) == [("name", "GONE.md")]


def test_refs_3_a_missing_path_is_reported_once_as_path_never_also_as_name():
    refs = scan("see docs/GONE.md")
    assert pairs(refs) == [("path", "docs/GONE.md")]


# --- 4: links ---------------------------------------------------------------------------------


def test_refs_4_a_link_resolves_against_the_citing_files_directory():
    assert scan("[a](../docs/x.md)", {"docs/x.md"}, source="sub/a.md") == []
    assert pairs(scan("[a](x.md)", {"docs/x.md"}, source="sub/a.md")) == [("link", "sub/x.md")]


def test_refs_4_a_directory_target_is_held_when_the_tree_holds_files_under_it():
    assert scan("[d](docs/)", {"docs/x.md"}) == []
    assert scan("[d](../docs)", {"docs/x.md"}, source="sub/a.md") == []
    assert pairs(scan("[d](nodir/)", {"docs/x.md"})) == [("link", "nodir")]


def test_refs_4_two_spellings_of_one_missing_file_are_one_target(tmp_path):
    refs = scan("[a](./gone.md) [b](sub/../gone.md)", source="README.md")
    assert pairs(refs) == [("link", "gone.md"), ("link", "gone.md")]
    report = ReferenceReport(tmp_path, refs)
    assert report.summary().startswith("2 dangling citation(s) to 1 target(s)")


def test_refs_4_a_link_escaping_the_tree_is_reported_as_its_resolved_path():
    assert pairs(scan("[a](../../out.md)", source="sub/a.md")) == [("link", "../out.md")]


@pytest.mark.parametrize(
    "target",
    ["#anchor", "http://example.com/x.md", "https://e.com", "mailto:a@b.c", "file:///x", ""],
)
def test_refs_4_anchors_url_schemes_and_mailto_are_skipped(target):
    assert scan(f"[a]({target})") == []


def test_refs_4_an_anchor_is_stripped_before_resolving():
    assert scan("[a](x.md#top)", {"x.md"}) == []
    assert pairs(scan("[a](gone.md#top)")) == [("link", "gone.md")]


def test_refs_4_a_link_to_the_tree_root_is_held():
    assert scan("[up](..)", {"docs/x.md"}, source="docs/a.md") == []
    assert scan("[up](../)", {"docs/x.md"}, source="docs/a.md") == []
    assert scan("[here](.)", {"docs/x.md"}, source="a.md") == []
    assert scan("[here](./)", {"docs/x.md"}, source="a.md") == []


# --- 5: memory links and line numbers --------------------------------------------------------


def test_refs_5_memory_links_are_always_reported_with_one_based_lines():
    text = "first\n[[alpha]] and [[beta]]\n\nthird [[gamma]]\n"
    refs = scan(text, {"alpha", "beta"})
    assert [(r.kind, r.target, r.lineno) for r in refs] == [
        ("memory", "alpha", 2),
        ("memory", "beta", 2),
        ("memory", "gamma", 4),
    ]


def test_refs_5_a_double_bracket_opening_a_code_span_is_not_a_memory_link():
    assert scan("the `[[rule]]` tables") == []
    assert pairs(scan("the [[rule]] tables")) == [("memory", "rule")]


def test_refs_5_references_come_in_file_offset_order_across_kinds():
    text = "[[m]] docs/gone.md [l](x.md) GONE.md"
    assert [r.kind for r in scan(text)] == ["memory", "path", "link", "name"]


# --- 6: the tree scan -------------------------------------------------------------------------


def test_refs_6_the_scan_reads_tracked_md_only(tmp_path):
    root = repo(tmp_path, {"README.md": "ok\n", "tool.py": "# see docs/gone.md\n"})
    report = find_dangling(root)
    assert report.scanned == 1
    assert report.references == []


def test_refs_6_a_file_on_disk_but_untracked_dangles_when_cited(tmp_path):
    root = repo(tmp_path, {"README.md": "see docs/extra.md\n"}, untracked=["docs/extra.md"])
    report = find_dangling(root)
    assert pairs(report.references) == [("path", "docs/extra.md")]
    assert (report.references[0].source_file, report.references[0].lineno) == ("README.md", 1)


def test_refs_6_a_tracked_md_missing_from_disk_is_not_scanned_or_counted(tmp_path):
    root = repo(tmp_path, {"README.md": "see docs/gone.md\n", "other.md": "x\n"})
    (root / "README.md").unlink()
    report = find_dangling(root)
    assert report.scanned == 1
    assert report.references == []


def test_refs_6_a_tracked_md_with_an_undecodable_byte_is_scanned(tmp_path):
    root = repo(tmp_path, {"README.md": b"bad \xff byte\nsee docs/gone.md\n"})
    report = find_dangling(root)
    assert report.scanned == 1
    assert [(r.kind, r.target, r.lineno) for r in report.references] == [("path", "docs/gone.md", 2)]


def test_refs_6_the_summary_is_exact(tmp_path):
    refs = [
        Reference("a.md", 1, "path", "docs/x.md"),
        Reference("b.md", 2, "path", "docs/x.md"),
        Reference("b.md", 3, "name", "X.md"),
        Reference("a.md", 4, "memory", "m"),
        Reference("a.md", 5, "memory", "n"),
        Reference("c.md", 6, "memory", "o"),
    ]
    report = ReferenceReport(tmp_path, refs)
    assert report.summary() == (
        "3 dangling citation(s) to 2 target(s) in 2 file(s); 3 memory link(s) in 2 file(s)"
    )
    assert ReferenceReport(tmp_path).summary() == (
        "0 dangling citation(s) to 0 target(s) in 0 file(s); 0 memory link(s) in 0 file(s)"
    )


def test_refs_6_of_kind_filters_and_the_default_list_is_not_shared(tmp_path):
    a, b = ReferenceReport(tmp_path), ReferenceReport(tmp_path)
    a.references.append(Reference("a.md", 1, "memory", "m"))
    assert b.references == []
    assert a.of_kind("path") == []
    assert len(a.of_kind("path", "memory")) == 1


def test_refs_6_find_dangling_scans_in_tracked_order(tmp_path):
    root = repo(tmp_path, {"b.md": "docs/b-gone.md\n", "a.md": "docs/a-gone.md\n"})
    targets = [r.target for r in find_dangling(root).references]
    assert targets == ["docs/a-gone.md", "docs/b-gone.md"]


def test_refs_6_the_module_is_rich_free():
    import ast

    tree = ast.parse(Path(references.__file__).read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert "rich" not in imported


# --- 7: the command ---------------------------------------------------------------------------


def test_refs_7_promote_refs_exits_0_and_names_the_target_and_file_line(tmp_path, capsys):
    root = repo(tmp_path, {"README.md": "line one\nsee docs/gone.md\n"})
    assert main(["promote", "refs", "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "docs/gone.md" in out
    assert "README.md:2" in out
    assert "1 dangling citation(s) to 1 target(s) in 1 file(s); 0 memory link(s) in 0 file(s)" in out


def test_refs_7_promote_refs_over_a_clean_tree_prints_only_the_summary_and_exits_0(tmp_path, capsys):
    root = repo(tmp_path, {"README.md": "clean\n"})
    assert main(["promote", "refs", "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "Kind" not in out
    assert "0 dangling citation(s)" in out


def test_refs_7_promote_refs_over_a_directory_with_no_git_exits_2_through_main(tmp_path, capsys):
    bare = tmp_path / "nogit"
    bare.mkdir()
    (bare / "README.md").write_text("see docs/gone.md\n")
    assert main(["promote", "refs", "--framework-root", str(bare)]) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("error: ")
    assert "gone.md" not in captured.out
