"""`deltactl harvest`: DeltaConsoleCycle §4.3 cases 1 to 8."""

import pytest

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

RETRO = """\
# Retrospective Log

## Milestone 2 - Second
**Completed**: 2026-01-02

### Summary
- not harvested

### Assumptions & Spec Gaps (REQUIRED)

-   **What I did:** chose `pkg/mod.py:12`
-   **What the spec said:** spec was silent
-   **What I inferred:** see SD-01 §4.2
-   **Why I inferred it:** convention
-   **Suggested spec tightening:** say so

### Operator Review Requested
The first line
and the second.

### Future Improvements (Optional)
- Do the thing
  on two lines.
- Another thing

## Milestone 1 - First

### Assumptions & Spec Gaps (REQUIRED)
-   **What I did:** first choice
"""

COUNTS = "2 declaration(s), 2 future-improvement(s), 1 operator-review request(s); 1 name a parent symbol"


def entry(body: str, milestone: int = 1) -> str:
    return f"## Milestone {milestone} - Title\n\n{body}"


def declarations(body: str) -> list[Declaration]:
    return harvest_retrospective(entry(f"### Assumptions & Spec Gaps\n{body}"), "b1")


def futures(*summaries: str) -> list[Declaration]:
    body = "### Future Improvements\n" + "".join(f"- {summary}\n" for summary in summaries)
    return harvest_retrospective(entry(body), "b1")


def rows(backlog) -> list[str]:
    lines = backlog.read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line.startswith("| ") and not line.startswith("| build ")]


# --- 1: a declaration's labels --------------------------------------------------------------------


def test_a_declaration_gathers_five_labels_and_what_i_did_opens_the_next():
    first, second = declarations(
        "-   **What I did:** a\n"
        "    continued\n"
        "-   **What the spec said:** b\n"
        "-   **What I inferred:** c\n"
        "-   **What I inferred:** c again\n"
        "-   **Why I inferred it:** d\n"
        "-   **Suggested spec tightening:** e\n"
        "-   **What I did:** next\n"
    )

    assert first.fields == {
        "What I did": "a continued",
        "What the spec said": "b",
        "What I inferred": "c c again",
        "Why I inferred it": "d",
        "Suggested spec tightening": "e",
    }
    assert (first.summary, first.proposal) == ("a continued", "e")
    assert (first.build, first.milestone, first.title) == ("b1", 1, "Title")
    assert second.fields == {"What I did": "next"}


def test_prose_ends_a_label_and_a_blank_line_does_not():
    (item,) = declarations(
        "-   **What I did:** value\n"
        "\n"
        "    first indented\n"
        "Some prose between bullets.\n"
        "    second indented\n"
        "-   **What I inferred:** inferred\n"
    )

    assert item.fields == {"What I did": "value first indented", "What I inferred": "inferred"}


def test_a_declaration_another_label_opens_has_an_empty_summary():
    (item,) = declarations("-   **What I inferred:** only this\n")

    assert (item.summary, item.proposal) == ("", "")


def test_an_item_with_nothing_in_it_is_dropped():
    assert declarations("-   **What I did:**\n") == []


# --- 2: parent references -------------------------------------------------------------------------


def test_parent_references_are_py_sites_and_section_citations():
    (item,) = declarations(
        "-   **What I did:** read `a/b.py`, `c.py:7` and `d.py::C.m`\n"
        "-   **What the spec said:** SD-02a § 3.1 and `a/b.py` again\n"
    )

    assert item.parent_refs == ["a/b.py", "c.py:7", "d.py::C.m", "SD-02a § 3.1"]


@pytest.mark.parametrize("text", ["nothing here", "ran `python modules/x/init.py` by hand"])
def test_a_command_line_or_no_site_is_no_reference(text):
    (item,) = futures(text)

    assert item.parent_refs == []


# --- 3: the kinds and the entries -----------------------------------------------------------------


def test_future_bullets_and_the_review_paragraph_are_their_own_kinds_per_milestone():
    items = harvest_retrospective(RETRO, "b1")

    assert [(item.milestone, item.kind, item.summary) for item in items] == [
        (2, KIND_DECLARATION, "chose `pkg/mod.py:12`"),
        (2, KIND_REVIEW, "The first line and the second."),
        (2, KIND_FUTURE, "Do the thing on two lines."),
        (2, KIND_FUTURE, "Another thing"),
        (1, KIND_DECLARATION, "first choice"),
    ]
    assert [item.proposal for item in items] == ["say so", "", "", "", ""]


def test_a_widely_spaced_label_line_is_no_future_bullet():
    assert harvest_retrospective(
        entry("### Future Improvements\n-   **What I did:** not a bullet\n"), "b1"
    ) == []


def test_another_heading_closes_the_entry_until_the_next_milestone():
    text = (
        "### Future Improvements\n- before any milestone\n"
        "## Milestone 1 - One\n"
        "## Notes\n"
        "### Future Improvements\n- under notes\n"
        "### Assumptions & Spec Gaps\n-   **What I did:** under notes too\n"
        "## Milestone 2 - Two\n"
        "### Future Improvements\n- reopened\n"
    )

    items = harvest_retrospective(text, "b1")

    assert [(item.milestone, item.text) for item in items] == [(2, "reopened")]


# --- 4: the report --------------------------------------------------------------------------------


def test_the_report_counts_each_kind_and_has_one_row_per_item():
    report = render_report(harvest_retrospective(RETRO, "b1"), "b1", "/src/RETROSPECTIVE.md")

    lines = report.splitlines()
    assert lines[0] == "# Declarations harvested — b1"
    assert (
        "Source: `/src/RETROSPECTIVE.md`. Declarations 2 · Future Improvements 2 · "
        "Operator Review Requested 1."
    ) in report
    table = lines[lines.index("| M | kind | what | proposal | parent refs |") + 2 :]
    assert [line.split(" | ")[:2] for line in table] == [
        ["| 1", KIND_DECLARATION],
        ["| 2", KIND_DECLARATION],
        ["| 2", KIND_FUTURE],
        ["| 2", KIND_FUTURE],
        ["| 2", KIND_REVIEW],
    ]
    assert table[1].endswith("| say so | pkg/mod.py:12, SD-01 §4.2 |")


def test_cells_are_cut_to_their_limits():
    assert _cell("  a\n\t b|c  ", 80) == r"a b\|c"
    assert _cell("x" * 10, 10) == "x" * 10
    assert _cell("x" * 11, 10) == "x" * 9 + "…"


# --- 5: the backlog -------------------------------------------------------------------------------


def test_the_backlog_is_created_with_its_header_and_open_rows(tmp_path):
    backlog = tmp_path / "new" / "DECLARATION_BACKLOG.md"

    assert append_backlog(backlog, harvest_retrospective(RETRO, "b1")) == 5

    text = backlog.read_text(encoding="utf-8")
    assert text.startswith("# Declaration backlog — ")
    for literal in (
        "`deltactl harvest` appends a row",
        "amended <commit or #N>",
        "declined: interior — <why>",
        "declined: stated — <where>",
        "declined: moot — <commit>",
        "deferred: leaf — <defect>",
        "deferred: decision — <what>",
        "| build | M | kind | what | proposal | parent refs | disposition |",
    ):
        assert literal in text
    for role in ("Framework Architect", "Project Architect", "Integration Engineer"):
        assert role not in text
    assert len(rows(backlog)) == 5
    assert all(row.endswith("| open |") for row in rows(backlog))


def test_a_rerun_adds_no_row_and_another_build_adds_its_own(tmp_path):
    backlog = tmp_path / "backlog.md"
    body = "a choice | with a pipe"
    assert append_backlog(backlog, futures(body)) == 1
    before = backlog.read_text(encoding="utf-8")

    assert append_backlog(backlog, futures(body)) == 0
    assert backlog.read_text(encoding="utf-8") == before

    other = harvest_retrospective(entry(f"### Future Improvements\n- {body}\n"), "b2")
    assert append_backlog(backlog, other) == 1
    assert [row.split(" | ")[0] for row in rows(backlog)] == ["| b1", "| b2"]


@pytest.mark.parametrize("twins", [("same", "same"), ("y" * 80 + "one", "y" * 80 + "two")])
def test_two_items_of_one_harvest_with_one_key_add_one_row(tmp_path, twins):
    assert append_backlog(tmp_path / "backlog.md", futures(*twins)) == 1


@pytest.mark.parametrize("summary", ["|" * 200, ("a | b | c " * 30).strip()])
def test_a_rerun_over_a_pipe_heavy_summary_adds_nothing(tmp_path, summary):
    backlog = tmp_path / "backlog.md"

    assert append_backlog(backlog, futures(summary)) == 1
    assert append_backlog(backlog, futures(summary)) == 0


def test_a_row_is_appended_on_its_own_line_and_hand_edits_stay(tmp_path):
    backlog = tmp_path / "backlog.md"
    append_backlog(backlog, futures("one"))
    edited = backlog.read_text(encoding="utf-8").replace("| open |", "| declined: moot — abc |")
    backlog.write_text(edited.rstrip("\n"), encoding="utf-8")

    assert append_backlog(backlog, futures("one", "two")) == 1

    assert [row.split(" | ")[-1] for row in rows(backlog)] == ["declined: moot — abc |", "open |"]


# --- 8: the key -----------------------------------------------------------------------------------


def test_the_key_unescapes_before_it_cuts():
    assert _summary_key(_cell("|" * 200, 160)) == "|" * 79 + "\\"


def test_a_row_written_by_hand_keeps_its_item_from_being_added(tmp_path):
    backlog = tmp_path / "backlog.md"
    cell = r"\|" * 79 + "\\…"
    held = f"| b1 | 1 | future | {cell} | | | open |\n"
    backlog.write_text(held, encoding="utf-8")

    assert append_backlog(backlog, futures("|" * 200)) == 0
    assert backlog.read_text(encoding="utf-8") == held


# --- 6 and 7: the command -------------------------------------------------------------------------


@pytest.fixture
def root(tmp_path, monkeypatch):
    path = (tmp_path / "root").resolve()
    records = path / "data" / "b1" / ".ai"
    records.mkdir(parents=True)
    (records / "RETROSPECTIVE.md").write_text(RETRO, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return path


def harvest_cli(root, *argv):
    return main(["harvest", *argv, "--framework-root", str(root)])


def files(directory) -> set[str]:
    return {str(path.relative_to(directory)) for path in directory.rglob("*") if path.is_file()}


BUILD_FILE = "data/b1/.ai/RETROSPECTIVE.md"


def test_harvest_writes_under_the_framework_root_and_prints_the_status(root, capsys):
    assert harvest_cli(root, "--build", "b1") == 0

    report = root / ".ai" / "reports" / "DECLARATIONS_b1.md"
    backlog = root / ".ai" / "DECLARATION_BACKLOG.md"
    assert capsys.readouterr().out.splitlines() == [
        f"harvested 5 item(s) from {root / BUILD_FILE}: {COUNTS}",
        f"report: {report}",
        f"backlog: {backlog} (+5 new row(s))",
    ]
    assert files(root) == {
        BUILD_FILE,
        ".ai/reports/DECLARATIONS_b1.md",
        ".ai/DECLARATION_BACKLOG.md",
    }
    assert harvest_cli(root, "--build", "b1") == 0
    assert f"backlog: {backlog} (+0 new row(s))" in capsys.readouterr().out


def test_no_backlog_writes_none(root, capsys):
    assert harvest_cli(root, "--build", "b1", "--no-backlog") == 0

    assert "backlog:" not in capsys.readouterr().out
    assert files(root) == {BUILD_FILE, ".ai/reports/DECLARATIONS_b1.md"}


def test_neither_build_nor_retrospective_is_refused(root, capsys):
    assert harvest_cli(root) == 2

    assert capsys.readouterr().err == "error: harvest needs --build or --retrospective\n"


def test_a_missing_retrospective_is_refused(root, capsys):
    assert harvest_cli(root, "--build", "b9") == 2

    expected = root / "data" / "b9" / ".ai" / "RETROSPECTIVE.md"
    assert capsys.readouterr().err == f"error: no retrospective at {expected}\n"
    assert files(root) == {BUILD_FILE}


@pytest.mark.parametrize("flag", ["--project", "-p"])
def test_the_retired_flags_name_the_build_flag_and_write_nothing(root, capsys, flag):
    assert harvest_cli(root, flag, "b1") == 2

    assert "did you mean --build b1?" in capsys.readouterr().err
    assert files(root) == {BUILD_FILE}


def test_a_relative_retrospective_names_its_build(root, monkeypatch, capsys):
    monkeypatch.chdir(root / "data" / "b1")

    assert harvest_cli(root, "--retrospective", ".ai/RETROSPECTIVE.md") == 0

    assert f"from {root / BUILD_FILE}: " in capsys.readouterr().out
    assert (root / ".ai" / "reports" / "DECLARATIONS_b1.md").is_file()


def test_named_out_and_backlog_paths_are_used(root, tmp_path):
    out, backlog = tmp_path / "o" / "report.md", tmp_path / "l" / "backlog.md"

    assert harvest_cli(root, "--build", "b1", "--out", str(out), "--backlog", str(backlog)) == 0

    assert out.is_file() and backlog.is_file()
    assert files(root) == {BUILD_FILE}


@pytest.mark.parametrize("flag", ["--out", "--backlog"])
def test_a_named_path_inside_the_build_is_refused_before_any_write(root, capsys, flag):
    inside = root / "data" / "b1" / "written.md"

    assert harvest_cli(root, "--build", "b1", flag, str(inside)) == 2

    assert "writes nothing into the build" in capsys.readouterr().err
    assert files(root) == {BUILD_FILE}


@pytest.fixture
def satellite(root, tmp_path):
    path = tmp_path / "satellite"
    path.mkdir()
    (root / "data" / "b1" / ".ai" / "source_root").write_text(f"{path}\n", encoding="utf-8")
    return path


def test_a_satellite_build_is_recorded_under_the_satellite(root, satellite):
    before = files(root)

    assert harvest_cli(root, "--build", "b1") == 0

    assert files(satellite) == {
        ".ai/reports/DECLARATIONS_b1.md",
        ".ai/DECLARATION_BACKLOG.md",
    }
    assert files(root) == before


def test_an_explicit_out_wins_over_the_satellite(root, satellite, tmp_path):
    out = tmp_path / "report.md"

    assert harvest_cli(root, "--build", "b1", "--out", str(out)) == 0

    assert out.is_file()
    assert files(satellite) == {".ai/DECLARATION_BACKLOG.md"}
