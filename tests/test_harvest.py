"""`harvest`: the retrospective parser, the report, the cumulative backlog and the command."""

import pytest

from delta_console import harvest
from delta_console.cli import main
from delta_console.harvest import (
    KIND_DECLARATION,
    KIND_FUTURE,
    KIND_REVIEW,
    Declaration,
    _cell,
    _summary_key,
    append_backlog,
    harvest_retrospective,
    render_report,
)

ROLE_WORDS = ("Framework Architect", "Project Architect", "Integration Engineer")


def entry(n=1, title="T", assumptions="", future="", review=None):
    lines = [f"## Milestone {n} - {title}", "**Completed**: today", ""]
    lines += ["### Assumptions & Spec Gaps (REQUIRED)", assumptions, ""]
    lines += ["### Future Improvements (Optional)", future, ""]
    if review is not None:
        lines += ["### Operator Review Requested (optional — only under a trigger)", review, ""]
    return "\n".join(lines) + "\n"


FULL = """\
-   **What I did:** chose A
    continued here
-   **What the spec said:** "silent"
-   **What I inferred:** B
-   **Why I inferred it:** C
-   **Suggested spec tightening:** say D
"""


def by_kind(items, kind):
    return [item for item in items if item.kind == kind]


# --- §4.3 (1): labels, continuation, boundaries, repeats --------------------------------------


def test_a_declaration_gathers_all_five_labels_and_folds_a_continuation():
    (item,) = harvest_retrospective(entry(assumptions=FULL), "b")
    assert item.fields == {
        "What I did": "chose A continued here",
        "What the spec said": '"silent"',
        "What I inferred": "B",
        "Why I inferred it": "C",
        "Suggested spec tightening": "say D",
    }
    assert (item.build, item.milestone, item.title, item.kind) == ("b", 1, "T", KIND_DECLARATION)
    assert item.summary == "chose A continued here"
    assert item.proposal == "say D"


def test_what_i_did_opens_the_next_declaration():
    items = harvest_retrospective(entry(assumptions=FULL + FULL.replace("chose A", "chose Z")), "b")
    assert [i.summary.split()[1] for i in items] == ["A", "Z"]


def test_another_label_opens_a_declaration_with_an_empty_summary():
    text = entry(assumptions="-   **What I inferred:** only this\n")
    (item,) = harvest_retrospective(text, "b")
    assert item.summary == ""
    assert item.fields == {"What I inferred": "only this"}
    assert item.key[3] == ""


def test_a_prose_line_ends_the_label_and_a_blank_line_does_not():
    body = (
        "-   **What I did:** value\n"
        "\n"
        "    first indented\n"
        "Some prose between bullets.\n"
        "    second indented\n"
        "-   **What I inferred:** x\n"
    )
    (item,) = harvest_retrospective(entry(assumptions=body), "b")
    assert item.fields["What I did"] == "value first indented"
    assert item.fields["What I inferred"] == "x"
    assert all("second indented" not in v for v in item.fields.values())


def test_a_repeated_label_joins_both_values_earlier_first():
    body = "-   **What I did:** one\n-   **What I inferred:** x\n-   **What I inferred:** y\n"
    (item,) = harvest_retrospective(entry(assumptions=body), "b")
    assert item.fields["What I inferred"] == "x y"
    body = "-   **What I did:** one\n    more\n-   **What I did:** two\n"
    first, second = harvest_retrospective(entry(assumptions=body), "b")
    assert (first.summary, second.summary) == ("one more", "two")


def test_prose_declarations_open_nothing():
    text = entry(assumptions="> No declarations — spec carried it.\n")
    assert harvest_retrospective(text, "b") == []


# --- §4.3 (2): parent references --------------------------------------------------------------


def test_parent_refs_from_py_sites_and_sd_citations():
    d = Declaration(
        "b", 1, "T", KIND_DECLARATION,
        fields={
            "What I did": "see `modules/core/x.py:12` and SD-03 § 2.1",
            "What I inferred": "`modules/y.py::C.m` and `modules/core/x.py:12` again",
        },
        text="SD-04b § 7.2 last",
    )
    assert d.parent_refs == [
        "modules/core/x.py:12",
        "SD-03 § 2.1",
        "modules/y.py::C.m",
        "SD-04b § 7.2",
    ]


def test_a_declaration_naming_none_has_none_and_a_command_line_is_none():
    d = Declaration("b", 1, "T", KIND_DECLARATION, fields={"What I did": "ran `python modules/x/init.py`"})
    assert d.parent_refs == []
    assert Declaration("b", 1, "T", KIND_FUTURE, text="plain").parent_refs == []


def test_a_dotted_symbol_is_kept_whole():
    d = Declaration("b", 1, "T", KIND_FUTURE, text="`a/b.py::Outer.method`")
    assert d.parent_refs == ["a/b.py::Outer.method"]


# --- §4.3 (3): the other kinds, per milestone, and the closing headings ---------------------


def test_future_bullets_and_the_review_paragraph_are_their_own_kinds_per_milestone():
    future = "- first idea\n  carried on\n- second idea\n"
    review = "One line here.\n\nSecond line."
    text = entry(1, "A", future=future, review=review) + entry(2, "B", future="- other\n")
    items = harvest_retrospective(text, "b")
    futures = by_kind(items, KIND_FUTURE)
    assert [(i.milestone, i.title, i.text) for i in futures] == [
        (1, "A", "first idea carried on"),
        (1, "A", "second idea"),
        (2, "B", "other"),
    ]
    (review_item,) = by_kind(items, KIND_REVIEW)
    assert (review_item.milestone, review_item.text) == (1, "One line here. Second line.")
    assert review_item.summary == review_item.text


def test_a_label_line_with_leading_spaces_is_no_future_bullet():
    future = "-   **What I did:** not a bullet\n- real bullet\n"
    items = harvest_retrospective(entry(future=future), "b")
    assert [i.text for i in items] == ["real bullet"]


def test_a_label_line_ends_the_bullet_before_it():
    future = "- real\n-   **What I did:** no\n  stray indent\n"
    (item,) = harvest_retrospective(entry(future=future), "b")
    assert item.text == "real"


def test_a_non_milestone_heading_closes_the_entry_until_the_next_milestone():
    text = (
        "preamble\n- ignored bullet\n\n"
        + entry(1, assumptions="-   **What I did:** inside\n")
        + "## Notes\n### Future Improvements\n- orphan\n### Assumptions & Spec Gaps\n"
        "-   **What I did:** orphan decl\n\n"
        + entry(2, future="- back again\n")
    )
    items = harvest_retrospective(text, "b")
    assert [(i.milestone, i.kind, i.summary) for i in items] == [
        (1, KIND_DECLARATION, "inside"),
        (2, KIND_FUTURE, "back again"),
    ]


def test_empty_items_are_discarded():
    assert harvest_retrospective(entry(future="-   \n", review=""), "b") == []
    assert harvest_retrospective(entry(review="   \n"), "b") == []


def test_section_names_lose_trailing_parentheticals():
    assert harvest._section_name("Assumptions & Spec Gaps (REQUIRED)") == "Assumptions & Spec Gaps"
    assert harvest._section_name("Future Improvements") == "Future Improvements"


# --- §4.3 (4): the report -------------------------------------------------------------------


def sample_items():
    text = (
        entry(
            2, "Later",
            assumptions="-   **What I did:** two `modules/z.py`\n-   **Suggested spec tightening:** p\n",
            future="- f2\n", review="r2",
        )
        + entry(1, "First", assumptions="-   **What I did:** one\n", future="- f1\n")
    )
    return harvest_retrospective(text, "b")


def test_the_report_counts_each_kind_and_has_one_row_per_item():
    items = sample_items()
    report = render_report(items, "b", "some/RETRO.md")
    lines = report.splitlines()
    assert lines[0] == "# Declarations harvested — b"
    assert (
        "Source: `some/RETRO.md`. Declarations 2 · Future Improvements 2 · "
        "Operator Review Requested 1. Rows naming a parent symbol are findings already written."
    ) in lines
    assert "| M | kind | what | proposal | parent refs |" in lines
    rows = [l for l in lines if l.startswith("| ") and not l.startswith("| M ")]
    assert len(rows) == len(items) == 5
    assert [r.split(" | ")[0:2] for r in rows] == [
        ["| 1", "declaration"],
        ["| 1", "future"],
        ["| 2", "declaration"],
        ["| 2", "future"],
        ["| 2", "review"],
    ]
    assert "| 2 | declaration | two `modules/z.py` | p | modules/z.py |" in lines


def test_the_report_ordering_is_independent_of_document_order():
    items = sample_items()
    assert render_report(items, "b", "s") == render_report(list(reversed(items)), "b", "s")


def test_the_report_cuts_each_column():
    long = "w " * 300
    d = Declaration(
        "b", 1, "T", KIND_DECLARATION,
        fields={"What I did": long, "Suggested spec tightening": long, "Why I inferred it": " ".join(f"`m/f{n}.py`" for n in range(30))},
    )
    row = render_report([d], "b", "s").splitlines()[-1]
    cells = row.split(" | ")
    what, proposal, refs = cells[2], cells[3], cells[4].removesuffix(" |")
    assert len(what) == 160 and what.endswith("…")
    assert len(proposal) == 200 and proposal.endswith("…")
    assert len(refs) == 80 and refs.endswith("…")


def test_cell_collapses_whitespace_and_escapes_pipes():
    assert _cell("  a \n b\t|c ", 50) == "a b \\|c"
    assert _cell("x" * 10, 10) == "x" * 10
    assert _cell("x" * 11, 10) == "x" * 9 + "…"


# --- §4.3 (5): the backlog -------------------------------------------------------------------


def backlog_rows(path):
    return [l for l in path.read_text(encoding="utf-8").splitlines() if l.startswith("| ") and "---" not in l][1:]


def test_the_backlog_is_created_with_its_header_and_open_rows(tmp_path):
    path = tmp_path / "sub" / "BACKLOG.md"
    items = sample_items()
    assert append_backlog(path, items) == 5
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Declaration backlog — ")
    for label in (
        "amended <commit or #N>",
        "declined: interior — <why>",
        "declined: stated — <where>",
        "declined: moot — <commit>",
        "deferred: leaf — <defect>",
        "deferred: decision — <what>",
    ):
        assert label in text
    for role in ROLE_WORDS:
        assert role not in text
    assert "| build | M | kind | what | proposal | parent refs | disposition |" in text
    rows = backlog_rows(path)
    assert len(rows) == 5 and all(r.endswith("| open |") for r in rows)
    assert rows[0].startswith("| b | 1 | declaration | one |")


def test_a_second_harvest_adds_no_row_and_another_build_adds_its_own(tmp_path):
    path = tmp_path / "B.md"
    items = sample_items()
    assert append_backlog(path, items) == 5
    before = path.read_text(encoding="utf-8")
    assert append_backlog(path, sample_items()) == 0
    assert path.read_text(encoding="utf-8") == before
    other = [Declaration("c", i.milestone, i.title, i.kind, dict(i.fields), i.text) for i in items]
    assert append_backlog(path, other) == 5
    assert len(backlog_rows(path)) == 10


def test_a_summary_holding_pipes_is_not_added_again(tmp_path):
    path = tmp_path / "B.md"
    d = Declaration("b", 1, "T", KIND_DECLARATION, fields={"What I did": "left | right | end"})
    assert append_backlog(path, [d]) == 1
    assert "left \\| right \\| end" in path.read_text(encoding="utf-8")
    assert append_backlog(path, [d]) == 0


def test_two_items_with_one_key_add_one_row(tmp_path):
    path = tmp_path / "B.md"
    one = Declaration("b", 1, "T", KIND_FUTURE, text="same")
    two = Declaration("b", 1, "T", KIND_FUTURE, text="same")
    assert append_backlog(path, [one, two]) == 1
    assert len(backlog_rows(path)) == 1


@pytest.mark.parametrize("summary", ["|" * 200, "a | b | c " * 30])
def test_a_long_piped_summary_adds_no_row_on_a_rerun(tmp_path, summary):
    path = tmp_path / "B.md"
    d = Declaration("b", 1, "T", KIND_DECLARATION, fields={"What I did": summary})
    assert append_backlog(path, [d]) == 1
    assert append_backlog(path, [d]) == 0
    assert append_backlog(path, [d]) == 0
    assert len(backlog_rows(path)) == 1


def test_a_row_is_held_when_the_same_kind_milestone_and_build_but_not_otherwise(tmp_path):
    path = tmp_path / "B.md"
    base = dict(fields={"What I did": "x"})
    assert append_backlog(path, [Declaration("b", 1, "T", KIND_DECLARATION, **base)]) == 1
    others = [
        Declaration("b", 2, "T", KIND_DECLARATION, **base),
        Declaration("b", 1, "T", KIND_FUTURE, text="x"),
        Declaration("c", 1, "T", KIND_DECLARATION, **base),
    ]
    assert append_backlog(path, others) == 3


def test_a_hand_edited_disposition_survives_and_a_file_without_a_final_newline_is_extended(tmp_path):
    path = tmp_path / "B.md"
    d = Declaration("b", 1, "T", KIND_FUTURE, text="x")
    append_backlog(path, [d])
    edited = path.read_text(encoding="utf-8").replace("| open |", "| declined: moot — abc |").rstrip("\n")
    path.write_text(edited, encoding="utf-8")
    assert append_backlog(path, [d]) == 0
    assert append_backlog(path, [Declaration("b", 2, "T", KIND_FUTURE, text="y")]) == 1
    rows = backlog_rows(path)
    assert rows[0].endswith("| declined: moot — abc |") and rows[1].endswith("| open |")


# --- §4.3 (8): the key unescapes before it cuts --------------------------------------------


def test_the_summary_key_unescapes_before_it_cuts():
    cell = _cell("|" * 200, 160)
    key = _summary_key(cell)
    assert key == "|" * 79 + "\\"
    assert key != "|" * 40


def test_a_hand_written_row_with_that_cell_keeps_a_rerun_from_adding(tmp_path):
    path = tmp_path / "B.md"
    cell = _cell("|" * 200, 160)
    path.write_text(
        "# Declaration backlog — hand\n\n"
        "| build | M | kind | what | proposal | parent refs | disposition |\n"
        "|---|---|---|---|---|---|---|\n"
        f"| b | 1 | declaration | {cell} |  |  | open |\n",
        encoding="utf-8",
    )
    d = Declaration("b", 1, "T", KIND_DECLARATION, fields={"What I did": "|" * 200})
    assert d.key == ("b", 1, "declaration", "|" * 79 + "\\")
    assert append_backlog(path, [d]) == 0


# --- §4.3 (6), (7): the command -------------------------------------------------------------

RETRO = entry(
    1, "One",
    assumptions="-   **What I did:** did `modules/a.py`\n-   **Suggested spec tightening:** tighten\n",
    future="- later\n", review="please look",
)


@pytest.fixture
def fw(tmp_path):
    root = tmp_path / "fw"
    build = root / "data" / "b1" / ".ai"
    build.mkdir(parents=True)
    (build / "RETROSPECTIVE.md").write_text(RETRO, encoding="utf-8")
    return root


def run(fw, *argv):
    return main(["--framework-root", str(fw), "harvest", *argv])


def tree(path):
    return sorted(str(p.relative_to(path)) for p in path.rglob("*"))


def test_build_writes_the_report_and_backlog_under_the_framework_root(fw, capsys):
    before = tree(fw / "data")
    assert run(fw, "--build", "b1") == 0
    retro = fw / "data" / "b1" / ".ai" / "RETROSPECTIVE.md"
    assert capsys.readouterr().out.splitlines() == [
        f"harvested 3 item(s) from {retro}: 1 declaration(s), 1 future-improvement(s), "
        "1 operator-review request(s); 1 name a parent symbol",
        f"report: {fw / '.ai' / 'reports' / 'DECLARATIONS_b1.md'}",
        f"backlog: {fw / '.ai' / 'DECLARATION_BACKLOG.md'} (+3 new row(s))",
    ]
    assert (fw / ".ai" / "reports" / "DECLARATIONS_b1.md").is_file()
    assert len(backlog_rows(fw / ".ai" / "DECLARATION_BACKLOG.md")) == 3
    assert tree(fw / "data") == before  # nothing written into the build


def test_a_second_run_adds_no_row_and_says_so(fw, capsys):
    run(fw, "--build", "b1")
    capsys.readouterr()
    assert run(fw, "--build", "b1") == 0
    assert capsys.readouterr().out.splitlines()[-1].endswith("(+0 new row(s))")


def test_no_backlog_writes_none_and_prints_no_backlog_line(fw, capsys):
    assert run(fw, "--build", "b1", "--no-backlog") == 0
    assert "backlog:" not in capsys.readouterr().out
    assert not (fw / ".ai" / "DECLARATION_BACKLOG.md").exists()
    assert (fw / ".ai" / "reports" / "DECLARATIONS_b1.md").is_file()


def test_out_and_backlog_paths_are_honoured(fw, tmp_path):
    out, log = tmp_path / "o" / "r.md", tmp_path / "l" / "b.md"
    assert run(fw, "--build", "b1", "--out", str(out), "--backlog", str(log)) == 0
    assert out.is_file() and log.is_file()
    assert not (fw / ".ai").exists()


def test_neither_build_nor_retrospective_exits_2_naming_both(fw, capsys):
    assert run(fw) == 2
    captured = capsys.readouterr()
    assert "harvest needs --build or --retrospective" in captured.err
    assert captured.out == ""
    assert not (fw / ".ai").exists()


@pytest.mark.parametrize("flag", ["--project", "-p"])
def test_the_retired_project_flags_exit_2_with_the_hint_and_write_nothing(fw, capsys, flag):
    assert run(fw, flag, "b1") == 2
    assert "did you mean --build b1?" in capsys.readouterr().err
    assert not (fw / ".ai").exists()


def test_a_missing_retrospective_is_named(fw, capsys):
    assert run(fw, "--build", "ghost") == 2
    assert f"no retrospective at {fw / 'data' / 'ghost' / '.ai' / 'RETROSPECTIVE.md'}" in capsys.readouterr().err


def test_a_relative_retrospective_names_the_build_it_sits_in(fw, monkeypatch, capsys):
    monkeypatch.chdir(fw / "data" / "b1")
    assert run(fw, "--retrospective", ".ai/RETROSPECTIVE.md") == 0
    assert (fw / ".ai" / "reports" / "DECLARATIONS_b1.md").is_file()
    assert "# Declarations harvested — b1" in (fw / ".ai" / "reports" / "DECLARATIONS_b1.md").read_text()


def test_an_explicit_build_names_a_retrospective_elsewhere(fw, tmp_path):
    elsewhere = tmp_path / "x" / "y" / "R.md"
    elsewhere.parent.mkdir(parents=True)
    elsewhere.write_text(RETRO, encoding="utf-8")
    assert run(fw, "--retrospective", str(elsewhere), "--build", "named") == 0
    assert (fw / ".ai" / "reports" / "DECLARATIONS_named.md").is_file()
    assert run(fw, "--retrospective", str(elsewhere)) == 0
    assert (fw / ".ai" / "reports" / "DECLARATIONS_x.md").is_file()


def test_a_satellite_build_writes_under_the_satellite_alone(fw, tmp_path, capsys):
    sat = tmp_path / "sat"
    sat.mkdir()
    (fw / "data" / "b1" / ".ai" / "source_root").write_text(str(sat), encoding="utf-8")
    assert run(fw, "--build", "b1") == 0
    assert (sat / ".ai" / "reports" / "DECLARATIONS_b1.md").is_file()
    assert (sat / ".ai" / "DECLARATION_BACKLOG.md").is_file()
    assert not (fw / ".ai").exists()


def test_a_satellite_build_with_an_explicit_out_still_writes_there(fw, tmp_path):
    sat = tmp_path / "sat"
    sat.mkdir()
    (fw / "data" / "b1" / ".ai" / "source_root").write_text(str(sat), encoding="utf-8")
    out = tmp_path / "chosen.md"
    assert run(fw, "--build", "b1", "--out", str(out)) == 0
    assert out.is_file()
    assert not (sat / ".ai" / "reports").exists()
    assert (sat / ".ai" / "DECLARATION_BACKLOG.md").is_file()
    assert not (fw / ".ai").exists()
