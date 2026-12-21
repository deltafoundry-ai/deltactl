"""§4.3: retrospective parsing, the report, the backlog and where `harvest` writes them."""

import pytest

from delta_console.cli import main
from delta_console.harvest import (
    KIND_DECLARATION,
    KIND_FUTURE,
    KIND_REVIEW,
    Declaration,
    _cell,
    _section_name,
    _summary_key,
    append_backlog,
    harvest_retrospective,
    render_report,
)

DISPOSITIONS = (
    "`amended <commit or #N>`",
    "`declined: interior — <why>`",
    "`declined: stated — <where>`",
    "`declined: moot — <commit>`",
    "`deferred: leaf — <defect>`",
    "`deferred: decision — <what>`",
)

# One item of each kind over two milestones, newest first and out of report order.
MIXED = """\
# Retrospective Log

## Milestone 2 - Second
### Operator Review Requested
The seam
needs a look.

### Future Improvements (Optional)
- Tidy the `pkg/a.py` reader.

### Assumptions & Spec Gaps (REQUIRED)
-   **What I did:** chose a | b
-   **Suggested spec tightening:** say which

## Milestone 1 - First
### Future Improvements
- Add a fixture.
"""


def _decl(summary, build="b1", milestone=1):
    return Declaration(build, milestone, "T", KIND_DECLARATION, {"What I did": summary})


def _rows(path):
    """The backlog's item rows: what follows the table's separator."""
    lines = path.read_text(encoding="utf-8").splitlines()
    start = lines.index("|---|---|---|---|---|---|---|") + 1
    return [line for line in lines[start:] if line]


def _tree(directory):
    return {
        str(p.relative_to(directory)): p.read_bytes() if p.is_file() else None
        for p in sorted(directory.rglob("*"))
    }


def _build(root, name, text):
    build = root / "data" / name
    (build / ".ai").mkdir(parents=True)
    (build / ".ai" / "RETROSPECTIVE.md").write_text(text, encoding="utf-8")
    return build


# ---- §4.3 1: the five labels --------------------------------------------------------------------


def test_4_3_1_labels_continuations_repeats_and_what_ends_a_label():
    text = """\
## Milestone 3 - Widget
### Assumptions & Spec Gaps (REQUIRED)
Base-case evaluation:
-   **What I did:** first choice
    folded in
-   **What the spec said:** silent
-   **What I inferred:** earlier
-   **Why I inferred it:** because
-   **Suggested spec tightening:** say so
-   **What I inferred:** later
-   **What I did:** second choice

    indented after blank
Some prose between bullets.
    second indented
-   **What I inferred:** after the prose
"""
    first, second = harvest_retrospective(text, "b1")
    assert (first.build, first.milestone, first.title, first.kind) == (
        "b1",
        3,
        "Widget",
        KIND_DECLARATION,
    )
    assert first.fields == {
        "What I did": "first choice folded in",
        "What the spec said": "silent",
        "What I inferred": "earlier later",
        "Why I inferred it": "because",
        "Suggested spec tightening": "say so",
    }
    assert first.summary == "first choice folded in"
    assert first.proposal == "say so"
    assert second.fields == {
        "What I did": "second choice indented after blank",
        "What I inferred": "after the prose",
    }
    assert second.proposal == ""


def test_4_3_1_a_declaration_another_label_opens_has_an_empty_summary():
    text = """\
## Milestone 1 - T
### Assumptions & Spec Gaps
-   **What the spec said:** nothing
"""
    (item,) = harvest_retrospective(text, "b1")
    assert item.summary == ""
    assert item.key == ("b1", 1, KIND_DECLARATION, "")


def test_an_item_with_no_value_and_no_text_is_discarded():
    text = """\
## Milestone 1 - T
### Assumptions & Spec Gaps
-   **What I did:**
### Future Improvements
-
- kept
"""
    assert [(i.kind, i.summary) for i in harvest_retrospective(text, "b1")] == [
        (KIND_FUTURE, "kept")
    ]


@pytest.mark.parametrize(
    "raw, name",
    [
        ("Assumptions & Spec Gaps (REQUIRED)", "Assumptions & Spec Gaps"),
        ("Operator Review Requested (optional — only under a trigger)", "Operator Review Requested"),
        ("Future Improvements", "Future Improvements"),
    ],
)
def test_a_section_name_loses_its_trailing_parenthetical(raw, name):
    assert _section_name(raw) == name


# ---- §4.3 2: parent references ------------------------------------------------------------------


def test_4_3_2_parent_references():
    text = """\
## Milestone 1 - T
### Assumptions & Spec Gaps
-   **What I did:** ran `python modules/x/init.py` then read `modules/core/a.py:12`
-   **What the spec said:** SD-01a § 4.3 and `modules/b.py::C.m`
-   **Why I inferred it:** `modules/core/a.py:12` again, `modules/z.py`, SD-02 §5.1.
-   **What I did:** named nothing, only `notes.md` and `python modules/x/init.py`
"""
    named, unnamed = harvest_retrospective(text, "b1")
    assert named.parent_refs == [
        "modules/core/a.py:12",
        "SD-01a § 4.3",
        "modules/b.py::C.m",
        "modules/z.py",
        "SD-02 §5.1",
    ]
    assert unnamed.parent_refs == []


def test_parent_references_are_read_from_the_text_of_the_other_kinds():
    item = Declaration("b1", 1, "T", KIND_FUTURE, text="Split `pkg/last.py::Last`")
    assert item.parent_refs == ["pkg/last.py::Last"]


# ---- §4.3 3: the other kinds and the headings ---------------------------------------------------


def test_4_3_3_future_and_review_items_and_a_heading_that_closes_the_entry():
    text = """\
- before any milestone
## Milestone 2 - Second
### Future Improvements (Optional)
-   **What I did:** not a bullet
- one bullet
  carried on
- another

### Operator Review Requested
The first line
and the second.

## Notes
### Future Improvements
- under notes
### Assumptions & Spec Gaps
-   **What I did:** under notes
## Milestone 1 - First
### Future Improvements
- reopened
"""
    items = harvest_retrospective(text, "b1")
    assert [(i.milestone, i.kind, i.text) for i in items] == [
        (2, KIND_FUTURE, "one bullet carried on"),
        (2, KIND_FUTURE, "another"),
        (2, KIND_REVIEW, "The first line and the second."),
        (1, KIND_FUTURE, "reopened"),
    ]
    assert [i.summary for i in items] == [i.text for i in items]
    assert {i.proposal for i in items} == {""}


def test_a_prose_line_ends_a_future_bullet():
    text = """\
## Milestone 1 - T
### Future Improvements
- the bullet

  still the bullet
Prose between.
  joins nothing
"""
    (item,) = harvest_retrospective(text, "b1")
    assert item.text == "the bullet still the bullet"


# ---- §4.3 4: the report -------------------------------------------------------------------------


def test_4_3_4_the_report_counts_each_kind_and_has_one_row_per_item():
    report = render_report(harvest_retrospective(MIXED, "b1"), "b1", "/src-x/R.md")
    lines = report.splitlines()
    assert lines[0] == "# Declarations harvested — b1"
    assert lines[2].startswith(
        "Source: `/src-x/R.md`. Declarations 1 · Future Improvements 2 · "
        "Operator Review Requested 1."
    )
    assert "parent symbol" in lines[2]
    assert lines[4:] == [
        "| M | kind | what | proposal | parent refs |",
        "|---|---|---|---|---|",
        "| 1 | future | Add a fixture. |  |  |",
        "| 2 | declaration | chose a \\| b | say which |  |",
        "| 2 | future | Tidy the `pkg/a.py` reader. |  | pkg/a.py |",
        "| 2 | review | The seam needs a look. |  |  |",
    ]


def test_cells_are_one_line_escaped_and_cut_to_their_limit():
    assert _cell("a\n  b |  c", 160) == "a b \\| c"
    assert _cell("x" * 10, 10) == "x" * 10
    assert _cell("x" * 11, 10) == "x" * 9 + "…"
    item = Declaration(
        "b1",
        1,
        "T",
        KIND_DECLARATION,
        {
            "What I did": "w" * 300,
            "Suggested spec tightening": "p" * 300,
            "Why I inferred it": " ".join(f"`pkg/module_{n}.py`" for n in range(20)),
        },
    )
    row = render_report([item], "b1", "s").splitlines()[-1]
    cells = [cell.strip() for cell in row.split("|")][1:-1]
    assert [len(cell) for cell in cells[2:]] == [160, 200, 80]


# ---- §4.3 5 and 8: the backlog ------------------------------------------------------------------


def test_4_3_5_the_header_names_the_six_dispositions_and_no_role(tmp_path):
    path = tmp_path / "new-dir" / "BACKLOG.md"
    items = harvest_retrospective(MIXED, "b1")
    assert append_backlog(path, items) == 4

    content = path.read_text(encoding="utf-8")
    header = content.split("| build |")[0]
    assert content.startswith("# Declaration backlog — ")
    for disposition in DISPOSITIONS:
        assert disposition in header
    for role in ("Architect", "Integration Engineer", "Reviewer", "Operator", "Coding Agent"):
        assert role not in content
    assert "| build | M | kind | what | proposal | parent refs | disposition |" in content
    assert _rows(path) == [
        "| b1 | 1 | future | Add a fixture. |  |  | open |",
        "| b1 | 2 | declaration | chose a \\| b | say which |  | open |",
        "| b1 | 2 | future | Tidy the `pkg/a.py` reader. |  | pkg/a.py | open |",
        "| b1 | 2 | review | The seam needs a look. |  |  | open |",
    ]


def test_4_3_5_a_rerun_adds_nothing_and_keeps_what_was_settled(tmp_path):
    path = tmp_path / "BACKLOG.md"
    append_backlog(path, harvest_retrospective(MIXED, "b1"))
    settled = path.read_text(encoding="utf-8").replace("say which |  | open |", "say which |  | amended #7 |")
    path.write_text(settled.rstrip("\n"), encoding="utf-8")  # and no final newline

    assert append_backlog(path, harvest_retrospective(MIXED, "b1")) == 0
    assert path.read_text(encoding="utf-8") == settled.rstrip("\n")

    assert append_backlog(path, harvest_retrospective(MIXED, "b2")) == 4
    rows = _rows(path)
    assert len(rows) == 8
    assert sum(row.startswith("| b2 |") for row in rows) == 4
    assert "amended #7" in rows[1]


def test_4_3_5_two_items_of_one_harvest_with_one_key_add_one_row(tmp_path):
    path = tmp_path / "BACKLOG.md"
    items = [_decl("s" * 80 + " one tail"), _decl("s" * 80 + " another")]
    assert append_backlog(path, items) == 1
    assert len(_rows(path)) == 1


@pytest.mark.parametrize(
    "summary",
    ["|" * 200, "a | b | c " * 30, "a \\| b", "ends in a backslash \\"],
    ids=["200-pipes", "a-b-c-repeated", "written-escape", "trailing-backslash"],
)
def test_4_3_5_a_rerun_over_pipes_adds_nothing(tmp_path, summary):
    path = tmp_path / "BACKLOG.md"
    assert append_backlog(path, [_decl(summary)]) == 1
    assert append_backlog(path, [_decl(summary)]) == 0
    assert len(_rows(path)) == 1


def test_4_3_8_the_key_unescapes_before_it_cuts(tmp_path):
    key = _summary_key(_cell("|" * 200, 160))
    assert key == "|" * 79 + "\\"
    assert _decl("|" * 200).key == ("b1", 1, KIND_DECLARATION, key)

    path = tmp_path / "BACKLOG.md"
    held = "| b1 | 1 | declaration | " + "\\|" * 79 + "\\… |  |  | declined: moot — abc |\n"
    path.write_text(held, encoding="utf-8")
    assert append_backlog(path, [_decl("|" * 200)]) == 0
    assert path.read_text(encoding="utf-8") == held


# ---- §4.3 6 and 7: where `harvest` writes -------------------------------------------------------


def test_4_3_6_a_factory_build_writes_under_the_framework_root(tmp_path, capsys):
    root = tmp_path.resolve() / "fw"
    build = _build(root, "b1", MIXED)
    before = _tree(build)

    assert main(["--framework-root", str(root), "harvest", "--build", "b1"]) == 0

    source = build / ".ai" / "RETROSPECTIVE.md"
    report = root / ".ai" / "reports" / "DECLARATIONS_b1.md"
    backlog = root / ".ai" / "DECLARATION_BACKLOG.md"
    assert capsys.readouterr().out.splitlines() == [
        f"harvested 4 item(s) from {source}: 1 declaration(s), 2 future-improvement(s), "
        "1 operator-review request(s); 1 name a parent symbol",
        f"report: {report}",
        f"backlog: {backlog} (+4 new row(s))",
    ]
    assert f"Source: `{source}`." in report.read_text(encoding="utf-8")
    assert len(_rows(backlog)) == 4
    assert _tree(build) == before


def test_4_3_6_no_backlog_writes_the_report_alone(tmp_path, capsys):
    root = tmp_path.resolve() / "fw"
    _build(root, "b1", MIXED)

    assert main(["--framework-root", str(root), "harvest", "--build", "b1", "--no-backlog"]) == 0

    assert (root / ".ai" / "reports" / "DECLARATIONS_b1.md").is_file()
    assert not (root / ".ai" / "DECLARATION_BACKLOG.md").exists()
    assert "backlog:" not in capsys.readouterr().out


def test_4_3_6_a_relative_retrospective_path_names_its_build(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "fw"
    build = _build(root, "b7", MIXED)
    before = _tree(build)
    monkeypatch.chdir(build)

    argv = ["--framework-root", str(root), "harvest", "--retrospective", ".ai/RETROSPECTIVE.md"]
    assert main(argv) == 0

    assert (root / ".ai" / "reports" / "DECLARATIONS_b7.md").is_file()
    assert _rows(root / ".ai" / "DECLARATION_BACKLOG.md")[0].startswith("| b7 |")
    assert _tree(build) == before


def test_4_3_6_build_names_the_rows_of_an_explicit_retrospective(tmp_path):
    root = tmp_path.resolve() / "fw"
    _build(root, "other", MIXED)
    source = root / "data" / "other" / ".ai" / "RETROSPECTIVE.md"

    argv = ["--framework-root", str(root), "harvest", "--retrospective", str(source)]
    assert main([*argv, "--build", "named"]) == 0

    assert (root / ".ai" / "reports" / "DECLARATIONS_named.md").is_file()
    assert not (root / ".ai" / "reports" / "DECLARATIONS_other.md").exists()


def test_4_3_7_a_satellite_build_writes_under_the_satellite(tmp_path, capsys):
    root = tmp_path.resolve() / "fw"
    satellite = tmp_path.resolve() / "satellite"
    satellite.mkdir()
    build = _build(root, "s1", MIXED)
    (build / ".ai" / "source_root").write_text(f"{satellite}\n", encoding="utf-8")
    before = _tree(root)

    assert main(["--framework-root", str(root), "harvest", "--build", "s1"]) == 0

    assert (satellite / ".ai" / "reports" / "DECLARATIONS_s1.md").is_file()
    assert len(_rows(satellite / ".ai" / "DECLARATION_BACKLOG.md")) == 4
    assert _tree(root) == before

    out = tmp_path / "chosen" / "report.md"
    backlog = tmp_path / "chosen" / "backlog.md"
    argv = ["--framework-root", str(root), "harvest", "--build", "s1"]
    (satellite / ".ai" / "reports" / "DECLARATIONS_s1.md").unlink()
    capsys.readouterr()
    assert main([*argv, "--out", str(out), "--backlog", str(backlog)]) == 0

    assert out.is_file()
    assert len(_rows(backlog)) == 4
    assert not (satellite / ".ai" / "reports" / "DECLARATIONS_s1.md").exists()
    assert f"report: {out}" in capsys.readouterr().out.splitlines()
    assert _tree(root) == before
