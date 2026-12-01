"""DeltaConsoleCycle §4.3: the retrospective harvest (`delta_console/harvest.py`, `deltactl harvest`)."""

import asyncio
import subprocess
from pathlib import Path

import pytest

from delta_console import workflows
from delta_console.cli import main
from delta_console.harvest import (
    DISPOSITIONS,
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

BUILD = "hb-7"


@pytest.fixture(autouse=True)
def no_live_boundary(monkeypatch):
    def refuse_run(*args, **kwargs):
        raise AssertionError(f"subprocess.run reached: {args!r}")

    async def refuse_spawn(*args, **kwargs):
        raise AssertionError(f"create_subprocess_exec reached: {args!r}")

    monkeypatch.setattr(subprocess, "run", refuse_run)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse_spawn)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)


def _declarations(items):
    return [item for item in items if item.kind == KIND_DECLARATION]


# --------------------------------------------------------------------------------------------
# Property 1: labels, continuations, the next declaration, repeated labels
# --------------------------------------------------------------------------------------------

FIVE_LABELS = """\
## Milestone 3 - Labels

### Assumptions & Spec Gaps (REQUIRED)

-   **What I did:** chose the first path
    and folded this continuation
-   **What the spec said:** "spec was silent on paths"
-   **What I inferred:** the first is canonical
-   **Why I inferred it:** the examples use it
-   **Suggested spec tightening:** name the path
-   **What I did:** chose a second thing
-   **What I inferred:** earlier inference
-   **What I inferred:** later inference
"""


def test_a_declaration_gathers_five_labels_and_what_i_did_opens_the_next():
    first, second = _declarations(harvest_retrospective(FIVE_LABELS, BUILD))
    assert first.fields == {
        "What I did": "chose the first path and folded this continuation",
        "What the spec said": '"spec was silent on paths"',
        "What I inferred": "the first is canonical",
        "Why I inferred it": "the examples use it",
        "Suggested spec tightening": "name the path",
    }
    assert (first.build, first.milestone, first.title) == (BUILD, 3, "Labels")
    assert first.summary == "chose the first path and folded this continuation"
    assert first.proposal == "name the path"
    assert second.fields["What I did"] == "chose a second thing"
    assert second.fields["What I inferred"] == "earlier inference later inference"
    assert second.proposal == ""


def test_prose_ends_a_label_and_a_blank_line_ends_nothing():
    text = (
        "## Milestone 1 - Prose\n"
        "### Assumptions & Spec Gaps\n"
        "-   **What I did:** kept value\n"
        "\n"
        "    first indented line\n"
        "Some prose between bullets.\n"
        "    second indented line\n"
        "-   **What I inferred:** an inference\n"
    )
    (decl,) = _declarations(harvest_retrospective(text, BUILD))
    assert decl.fields == {
        "What I did": "kept value first indented line",
        "What I inferred": "an inference",
    }
    assert "second indented line" not in " ".join(decl.fields.values())
    assert "Some prose" not in " ".join(decl.fields.values()) + decl.text


def test_a_declaration_another_label_opened_has_an_empty_summary():
    text = (
        "## Milestone 2 - No did\n"
        "### Assumptions & Spec Gaps\n"
        "-   **What I inferred:** only an inference\n"
    )
    (decl,) = _declarations(harvest_retrospective(text, BUILD))
    assert decl.summary == ""
    assert decl.fields == {"What I inferred": "only an inference"}


def test_a_base_case_section_harvests_no_declaration():
    text = (
        "## Milestone 2 - Base\n"
        "### Assumptions & Spec Gaps (REQUIRED)\n"
        "> No declarations — §3 carried every name.\n"
        "### Phase 1 Execution Analysis\n"
        "None.\n"
    )
    assert harvest_retrospective(text, BUILD) == []


# --------------------------------------------------------------------------------------------
# Property 2: parent references
# --------------------------------------------------------------------------------------------


def test_parent_refs_from_backticked_py_sites_and_sd_citations():
    decl = Declaration(
        BUILD,
        1,
        "t",
        KIND_DECLARATION,
        fields={
            "What I did": "followed `modules/core/x.py:42` and SD-03 § 4.2",
            "Why I inferred it": "see `modules/core/x.py:42` again and `pkg/m.py::C.m`",
            "What I inferred": "and SD-04b §7.1 and `plain.py`",
        },
    )
    assert decl.parent_refs == [
        "modules/core/x.py:42",
        "SD-03 § 4.2",
        "pkg/m.py::C.m",
        "SD-04b §7.1",
        "plain.py",
    ]


def test_a_declaration_that_names_none_has_none():
    decl = Declaration(BUILD, 1, "t", KIND_DECLARATION, fields={"What I did": "chose `x` over y"})
    assert decl.parent_refs == []


def test_a_backticked_command_line_ending_in_a_py_path_is_no_ref():
    decl = Declaration(
        BUILD, 1, "t", KIND_FUTURE, text="run `python modules/x/init.py` first"
    )
    assert decl.parent_refs == []


# --------------------------------------------------------------------------------------------
# Property 3: future bullets, review paragraphs, non-milestone headings
# --------------------------------------------------------------------------------------------

KINDS = """\
# Retrospective

-   **What I did:** before any milestone

## Milestone 4 - Four

### Summary
Did things.

### Assumptions & Spec Gaps
-   **What I did:** a four declaration

### Operator Review Requested
The first review line
continues here.

### Future Improvements
- improve four
  with more words
-   **What I did:** not a bullet
- second four idea

## Milestone 5 - Five

### Future Improvements
- improve five

## Notes

### Future Improvements
- orphan bullet

### Assumptions & Spec Gaps
-   **What I did:** orphan declaration

## Milestone 6 - Six

### Future Improvements
- improve six
"""


def test_future_bullets_and_the_review_paragraph_are_their_own_kinds_per_milestone():
    items = harvest_retrospective(KINDS, BUILD)
    got = [(item.milestone, item.kind, item.summary) for item in items]
    assert (4, KIND_REVIEW, "The first review line continues here.") in got
    assert (4, KIND_FUTURE, "improve four with more words") in got
    assert (4, KIND_FUTURE, "second four idea") in got
    assert (5, KIND_FUTURE, "improve five") in got
    assert (4, KIND_DECLARATION, "a four declaration") in got


def test_a_label_line_under_future_improvements_is_no_item():
    items = harvest_retrospective(KINDS, BUILD)
    assert all("not a bullet" not in item.summary for item in items)
    assert [i.summary for i in items if i.kind == KIND_FUTURE and i.milestone == 4] == [
        "improve four with more words",
        "second four idea",
    ]


def test_a_non_milestone_heading_closes_the_entry_until_the_next_milestone():
    items = harvest_retrospective(KINDS, BUILD)
    summaries = [item.summary for item in items]
    assert "orphan bullet" not in summaries
    assert "orphan declaration" not in summaries
    assert "before any milestone" not in summaries
    assert (6, KIND_FUTURE, "improve six") in [(i.milestone, i.kind, i.summary) for i in items]
    assert len(items) == 6


# --------------------------------------------------------------------------------------------
# Property 4: the report
# --------------------------------------------------------------------------------------------


def test_the_report_counts_each_kind_and_has_one_row_per_item():
    items = harvest_retrospective(KINDS, BUILD)
    report = render_report(items, BUILD, "/src/RETRO.md")
    assert report.startswith(f"# Declarations harvested — {BUILD}\n")
    assert (
        "Source: `/src/RETRO.md`. Declarations 1 · Future Improvements 4 · "
        "Operator Review Requested 1." in report
    )
    assert "| M | kind | what | proposal | parent refs |" in report
    rows = [line for line in report.splitlines() if line[:3] in ("| 4", "| 5", "| 6")]
    assert len(rows) == len(items)
    assert rows[0].startswith("| 4 | declaration | a four declaration |")
    assert rows[-1].startswith("| 6 | future | improve six |")


def test_the_report_orders_by_milestone_then_kind():
    items = [
        Declaration(BUILD, 2, "t", KIND_REVIEW, text="r2"),
        Declaration(BUILD, 1, "t", KIND_FUTURE, text="f1"),
        Declaration(BUILD, 2, "t", KIND_DECLARATION, fields={"What I did": "d2"}),
    ]
    report = render_report(items, BUILD, "s")
    rows = [line for line in report.splitlines() if line.startswith(("| 1 ", "| 2 "))]
    assert [row.split(" | ")[2] for row in rows] == ["f1", "d2", "r2"]
    rows_reversed = [
        line
        for line in render_report(list(reversed(items)), BUILD, "s").splitlines()
        if line.startswith(("| 1 ", "| 2 "))
    ]
    assert rows_reversed == rows


# --------------------------------------------------------------------------------------------
# Property 5: the backlog
# --------------------------------------------------------------------------------------------


def _rows(path: Path) -> list[str]:
    return [line for line in path.read_text().splitlines() if line.startswith(f"| {BUILD} ")]


def test_the_backlog_header_names_six_labels_and_no_role(tmp_path):
    backlog = tmp_path / "BACKLOG.md"
    items = harvest_retrospective(FIVE_LABELS, BUILD)
    assert append_backlog(backlog, items) == 2
    text = backlog.read_text()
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
    assert len(DISPOSITIONS) == 6
    for role in ("Framework Architect", "Project Architect", "Integration Engineer"):
        assert role not in text
    assert "| build | M | kind | what | proposal | parent refs | disposition |" in text
    rows = _rows(backlog)
    assert len(rows) == 2
    assert all(row.endswith("| open |") for row in rows)


def test_harvesting_again_adds_no_row_a_piped_summary_included(tmp_path):
    backlog = tmp_path / "BACKLOG.md"
    items = [
        Declaration(BUILD, 1, "t", KIND_DECLARATION, fields={"What I did": "chose a | b"}),
        Declaration(BUILD, 1, "t", KIND_FUTURE, text="plain idea"),
    ]
    assert append_backlog(backlog, items) == 2
    before = backlog.read_text()
    assert append_backlog(backlog, items) == 0
    assert backlog.read_text() == before
    assert "chose a \\| b" in before


def test_another_builds_rows_are_added(tmp_path):
    backlog = tmp_path / "BACKLOG.md"
    item = Declaration(BUILD, 1, "t", KIND_FUTURE, text="same idea")
    assert append_backlog(backlog, [item]) == 1
    other = Declaration("other-build", 1, "t", KIND_FUTURE, text="same idea")
    assert append_backlog(backlog, [other]) == 1
    assert "| other-build | 1 | future | same idea |" in backlog.read_text()


def test_two_items_of_one_harvest_with_the_same_key_add_one_row(tmp_path):
    backlog = tmp_path / "BACKLOG.md"
    items = [
        Declaration(BUILD, 1, "t", KIND_FUTURE, text="twin idea"),
        Declaration(BUILD, 1, "t", KIND_FUTURE, text="twin   idea"),
    ]
    assert append_backlog(backlog, items) == 1
    assert len(_rows(backlog)) == 1


def test_rerun_adds_no_row_for_two_hundred_pipes(tmp_path):
    backlog = tmp_path / "BACKLOG.md"
    item = Declaration(BUILD, 1, "t", KIND_FUTURE, text="|" * 200)
    assert append_backlog(backlog, [item]) == 1
    assert append_backlog(backlog, [item]) == 0
    assert len(_rows(backlog)) == 1


def test_rerun_adds_no_row_for_a_repeated_piped_phrase(tmp_path):
    backlog = tmp_path / "BACKLOG.md"
    item = Declaration(BUILD, 1, "t", KIND_FUTURE, text="a | b | c " * 30)
    assert append_backlog(backlog, [item]) == 1
    assert append_backlog(backlog, [item]) == 0
    assert len(_rows(backlog)) == 1


# --------------------------------------------------------------------------------------------
# Property 8: the key unescapes before it cuts
# --------------------------------------------------------------------------------------------


def test_summary_key_unescapes_before_it_cuts():
    key = _summary_key(_cell("|" * 200, 160))
    assert key == "|" * 79 + "\\"
    assert key != "|" * 40


def test_cell_escapes_and_cuts_to_its_limit():
    cell = _cell("|" * 200, 160)
    assert len(cell) == 160
    assert cell.endswith("…")
    assert _cell("a  b\n c", 160) == "a b c"


def test_a_hand_written_held_row_keeps_a_rerun_from_adding_the_item(tmp_path):
    backlog = tmp_path / "BACKLOG.md"
    cell = _cell("|" * 200, 160)
    backlog.write_text(
        "# Declaration backlog — by hand\n\n"
        "| build | M | kind | what | proposal | parent refs | disposition |\n"
        "|---|---|---|---|---|---|---|\n"
        f"| {BUILD} | 1 | future | {cell} |  |  | declined: interior — by hand |\n"
    )
    item = Declaration(BUILD, 1, "t", KIND_FUTURE, text="|" * 200)
    assert append_backlog(backlog, [item]) == 0
    fresh = Declaration(BUILD, 1, "t", KIND_FUTURE, text="a fresh idea")
    assert append_backlog(backlog, [item, fresh]) == 1


# --------------------------------------------------------------------------------------------
# Property 6: `deltactl harvest --build` under the framework root
# --------------------------------------------------------------------------------------------

RETRO = """\
## Milestone 1 - One

### Assumptions & Spec Gaps
-   **What I did:** used `modules/core/a.py:3`
-   **Suggested spec tightening:** say so

### Future Improvements
- a later idea

### Operator Review Requested
Look at the seam.
"""


def _fw(tmp_path: Path, build: str = BUILD) -> Path:
    root = (tmp_path / "fw-root").resolve()
    (root / "data" / build / ".ai").mkdir(parents=True)
    (root / "data" / build / ".ai" / "RETROSPECTIVE.md").write_text(RETRO)
    return root


def _tree(path: Path) -> dict[str, bytes]:
    return {str(p.relative_to(path)): p.read_bytes() for p in path.rglob("*") if p.is_file()}


def test_harvest_build_writes_report_and_backlog_under_the_framework_root(tmp_path, capsys):
    root = _fw(tmp_path)
    build_dir = root / "data" / BUILD
    before = _tree(build_dir)
    assert main(["harvest", "--build", BUILD, "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out.splitlines()
    retro = build_dir / ".ai" / "RETROSPECTIVE.md"
    report = root / ".ai" / "reports" / f"DECLARATIONS_{BUILD}.md"
    backlog = root / ".ai" / "DECLARATION_BACKLOG.md"
    assert out == [
        f"harvested 3 item(s) from {retro}: 1 declaration(s), 1 future-improvement(s), "
        "1 operator-review request(s); 1 name a parent symbol",
        f"report: {report}",
        f"backlog: {backlog} (+3 new row(s))",
    ]
    assert report.is_file()
    assert "used `modules/core/a.py:3`" in report.read_text()
    assert len(_rows(backlog)) == 3
    assert _tree(build_dir) == before


def test_harvest_no_backlog_writes_no_backlog(tmp_path, capsys):
    root = _fw(tmp_path)
    assert main(["harvest", "--build", BUILD, "--no-backlog", "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert (root / ".ai" / "reports" / f"DECLARATIONS_{BUILD}.md").is_file()
    assert not (root / ".ai" / "DECLARATION_BACKLOG.md").exists()
    assert "backlog:" not in out


def test_harvest_with_no_source_exits_2_naming_both(tmp_path, capsys):
    root = _fw(tmp_path)
    assert main(["harvest", "--framework-root", str(root)]) == 2
    err = capsys.readouterr().err
    assert "--build" in err and "--retrospective" in err
    assert not (root / ".ai").exists()


def test_harvest_with_no_retrospective_file_exits_2(tmp_path, capsys):
    root = _fw(tmp_path)
    (root / "data" / "empty-b").mkdir()
    assert main(["harvest", "--build", "empty-b", "--framework-root", str(root)]) == 2
    assert "no retrospective at" in capsys.readouterr().err
    assert not (root / ".ai").exists()


@pytest.mark.parametrize("flag", ["--project", "-p"])
def test_harvest_retired_project_exits_2_and_writes_nothing(tmp_path, capsys, flag):
    root = _fw(tmp_path)
    assert main(["harvest", flag, BUILD, "--framework-root", str(root)]) == 2
    assert f"did you mean --build {BUILD}?" in capsys.readouterr().err
    assert not (root / ".ai").exists()


def test_harvest_relative_retrospective_names_its_build(tmp_path, monkeypatch, capsys):
    root = _fw(tmp_path)
    monkeypatch.chdir(root / "data" / BUILD)
    assert main(
        ["harvest", "--retrospective", ".ai/RETROSPECTIVE.md", "--framework-root", str(root)]
    ) == 0
    assert (root / ".ai" / "reports" / f"DECLARATIONS_{BUILD}.md").is_file()
    assert "| hb-7 | 1 | declaration |" in (root / ".ai" / "DECLARATION_BACKLOG.md").read_text()


# --------------------------------------------------------------------------------------------
# Property 7: a satellite build's records go under the satellite
# --------------------------------------------------------------------------------------------


def _satellite_build(tmp_path: Path) -> tuple[Path, Path]:
    root = _fw(tmp_path)
    satellite = (tmp_path / "satellite-checkout").resolve()
    satellite.mkdir()
    (root / "data" / BUILD / ".ai" / "source_root").write_text(f"{satellite}\n")
    return root, satellite


def test_satellite_build_writes_under_the_satellite_and_nothing_under_the_root(tmp_path, capsys):
    root, satellite = _satellite_build(tmp_path)
    assert main(["harvest", "--build", BUILD, "--framework-root", str(root)]) == 0
    assert (satellite / ".ai" / "reports" / f"DECLARATIONS_{BUILD}.md").is_file()
    assert (satellite / ".ai" / "DECLARATION_BACKLOG.md").is_file()
    assert not (root / ".ai").exists()


def test_satellite_build_explicit_out_still_wins(tmp_path, capsys):
    root, satellite = _satellite_build(tmp_path)
    out = tmp_path / "elsewhere" / "report.md"
    assert main(
        ["harvest", "--build", BUILD, "--out", str(out), "--framework-root", str(root)]
    ) == 0
    assert out.is_file()
    assert not (satellite / ".ai" / "reports" / f"DECLARATIONS_{BUILD}.md").exists()
    assert (satellite / ".ai" / "DECLARATION_BACKLOG.md").is_file()
    assert not (root / ".ai").exists()
