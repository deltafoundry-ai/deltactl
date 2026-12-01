"""Golden value carry (DeltaConsoleCycle §4.6): the grader's own cases, every fixture by value.

The cases that run the command (`eval anchors --golden`) are in `tests/test_commands_eval.py`.
`eval anchors` is `$0`: an autouse fixture makes any `claude`/`docker`/`poetry` subprocess fail.
"""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path

import pytest

from delta_console.anchors import CARRY_HEADING
from delta_console.golden_carry import (
    _MAX_WRAP,
    _MIN_TEST_VALUE_LEN,
    _MIN_VALUE_LEN,
    GoldenCarryReport,
    ListParts,
    MilestoneCarry,
    _present,
    bullet_bodies,
    clause_test_names,
    harvest_values,
    load_and_score,
    milestone_test_list,
    score,
    split_test_list,
)
from delta_console.golden_carry import tests_clause as clause_of  # `tests_*` would be collected

_BOUNDARIES = ("claude", "docker", "poetry")
STEM = "S"
ENTRY = "1. **M1 - Alphapart (Covers Contract §4.1).**"


@pytest.fixture(autouse=True)
def _no_boundaries(monkeypatch):
    """A stray `claude`/`docker`/`poetry` subprocess fails at once."""
    real = subprocess.Popen.__init__

    def guarded(self, args, *rest, **kwargs):
        argv0 = args[0] if isinstance(args, (list, tuple)) else str(args).split()[0]
        if Path(str(argv0)).name in _BOUNDARIES:
            raise AssertionError(f"test reached the {argv0} boundary")
        return real(self, args, *rest, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", guarded)


def _one(golden_tail: str, milestone: str) -> MilestoneCarry:
    """Score a one-bullet golden (`ENTRY` + `golden_tail`) over file 1 alone."""
    report = score(STEM, f"{ENTRY} {golden_tail}\n", {1: milestone})
    assert report.offset == 0
    (entry,) = report.milestones
    assert entry.file == 1
    return entry


def test_constants_by_value():
    assert (_MAX_WRAP, _MIN_VALUE_LEN, _MIN_TEST_VALUE_LEN) == (3, 3, 2)


# (1) ----------------------------------------------------------------------------------------


def test_bullet_ends_at_a_heading_and_not_at_an_indented_digits_continuation():
    golden = (
        "**Global sections:** §9\n\n"
        f"{ENTRY} Build `alpha_value`.\n"
        "    #142 — NOT a stub, keep `beta_value`.\n"
        "# Heading\n"
        "Outside `gamma_value`.\n"
    )
    bodies = bullet_bodies(golden)
    assert list(bodies) == [1]
    assert bodies[1].startswith(ENTRY)
    assert harvest_values(bodies[1]) == ["alpha_value", "beta_value"]


def test_bullet_ends_at_the_next_entry_and_at_a_column_0_bold_bracket_line():
    golden = (
        f"{ENTRY} Build `alpha_value`.\n"
        "2. **M2 - Betapart (Covers Contract §4.2).** Build `beta_value`.\n"
        "**[note]** `gamma_value`\n"
    )
    bodies = bullet_bodies(golden)
    assert harvest_values(bodies[1]) == ["alpha_value"]
    assert harvest_values(bodies[2]) == ["beta_value"]


# (2) ----------------------------------------------------------------------------------------


def test_test_names_section_refs_annotations_and_short_spans_are_not_values():
    body = (
        f"{ENTRY} `real_value`, `test_reads_alpha`, `TestReader`, `TestReader::test_x`, "
        "`§4.1`, `@produces: X/y`, `@incident: X/z`, `ab`, `x`."
    )
    assert harvest_values(body) == ["real_value"]


# (3) ----------------------------------------------------------------------------------------


def test_value_only_in_another_milestone_is_missing_from_its_own_and_offset_is_inferred():
    golden = (
        "1. **M1 - Alphapart (Covers Contract §4.1).** `alpha_one` `alpha_two` `alpha_three` "
        "`alpha_four`.\n"
        "2. **M2 - Betapart (Covers Contract §4.2).** `beta_value`.\n"
    )
    files = {
        1: "another directive's first",
        2: "another directive's second",
        5: "Alphapart: alpha_one alpha_two alpha_three, and beta_value here by mistake.\n",
        6: "Betapart: alpha_four.\n",
    }
    report = score(STEM, golden, files)
    assert report.offset == -4
    first, second = report.milestones
    assert (first.ordinal, first.file, second.ordinal, second.file) == (1, 5, 2, 6)
    assert first.missing == ["alpha_four"]
    assert first.carry == 0.75
    assert second.missing == ["beta_value"]
    assert second.carry == 0.0
    assert report.weak == [second]
    assert report.carry == 0.6


# (4) ----------------------------------------------------------------------------------------


def test_whitespace_differences_do_not_drop_a_value():
    entry = _one("`fetch_all(limit,  offset)`.", "Alphapart calls fetch_all(limit,\n    offset).\n")
    assert entry.missing == []
    assert entry.carry == 1.0


# (7) ----------------------------------------------------------------------------------------


def test_span_wrapped_across_lines_is_harvested_whole_and_prose_after_it_is_not():
    golden = f"{ENTRY} Build `messages =\n   build(x)` then trailing `prose` words.\n"
    body = bullet_bodies(golden)[1]
    assert harvest_values(body)[0] == "messages = build(x)"
    assert harvest_values(body) == ["messages = build(x)", "prose"]


# (8) ----------------------------------------------------------------------------------------

_TYPED = "render(report: Report, show_all: bool) -> str"


def test_typed_signature_carries_its_shorthand():
    line = "- `render(report, show_all)` takes a `Report` and a `bool` and returns `str`.\n"
    assert _one(f"`{_TYPED}`.", f"Alphapart\n{line}").missing == []


def test_typed_signature_missing_an_argument_does_not_carry():
    line = "- `render(report) -> str` takes a `Report` and a `bool`.\n"
    assert _one(f"`{_TYPED}`.", f"Alphapart\n{line}").missing == [_TYPED]


def test_shorthand_with_a_default_carries_only_where_the_line_holds_the_default():
    assert _present("fetch(limit=None)", "fetch(limit = None) returns rows")
    assert not _present("fetch(limit=None)", "fetch(limit) returns rows")


@pytest.mark.parametrize(
    "line",
    ['open_at(p: os.Path, mode="rb") -> IO', "open_at(p: os.PathLike, mode='r') -> IO"],
)
def test_signature_with_a_dotted_type_and_a_quoted_default_does_not_carry_a_near_miss(line):
    value = 'open_at(p: os.PathLike, mode="rb") -> IO'
    assert not _present(value, line)
    assert _present(value, 'open_at(p, mode) takes an os.PathLike and mode "rb", returns IO')


# (9) ----------------------------------------------------------------------------------------


def test_9a_stray_backtick_shifts_the_pairing_of_no_later_line():
    body = (
        f"{ENTRY} a stray ` backtick here\n"
        "   then `kept_value` and `other_value`\n"
        "   more prose.\n"
    )
    assert harvest_values(body) == ["kept_value", "other_value"]


def test_9b_span_closed_two_lines_after_its_opener_is_harvested_whole():
    body = f"{ENTRY} Build `first_part\n   second_part\n   third_part` done.\n"
    assert harvest_values(body) == ["first_part second_part third_part"]


def test_9c_span_closed_three_lines_after_its_opener_is_not_harvested():
    body = f"{ENTRY} Build `first_part\n   second_part\n   third_part\n   fourth_part` done.\n"
    assert harvest_values(body) == []


# (12) ---------------------------------------------------------------------------------------


def test_12a_value_the_spec_restates_but_the_test_list_lacks_is_tests_missing():
    milestone = (
        "### Milestone 1: Alpha Tests Reader\n\n"
        "Alphapart restates feed_value and verify_value.\n\n"
        "### Specification: Reader Unit Tests\n"
        "- covers another_case\n\n"
        "**Verification:**\n"
        "- verify_value is checked\n"
    )
    entry = _one("Tests (one test per case): `feed_value`, `verify_value`.", milestone)
    assert entry.missing == []
    assert entry.test_values == ["feed_value", "verify_value"]
    assert entry.tests_missing == ["feed_value"]
    assert entry.tests_carry == 0.5


def test_12b_milestone_with_no_test_list_drops_every_test_value():
    golden = f"{ENTRY} Tests (one test per case): `feed_value`.\n"
    report = score(STEM, golden, {1: "Alphapart builds feed_value.\n"})
    (entry,) = report.milestones
    assert entry.tests_carry == 0.0
    assert entry.tests_missing == ["feed_value"]
    assert report.tests_dropped == [entry]
    assert report.weak == []


@pytest.mark.parametrize(
    "heading",
    [
        "**Acceptance Criteria:**",
        "### Acceptance Criteria:",
        "### Specification: Automated Test Suite",
        "### Testing",
    ],
)
def test_12c_heading_opens_the_test_list(heading):
    milestone = f"Alphapart feed_value in prose.\n\n{heading}\n- feed_value\n"
    assert milestone_test_list(milestone) == f"{heading}\n- feed_value\n"
    entry = _one("Tests (one test per case): `feed_value`.", milestone)
    assert entry.tests_missing == []
    assert entry.tests_carry == 1.0


def test_12d_bullet_with_no_tests_clause_has_no_tests_carry():
    entry = _one("Build `feed_value`.", "Alphapart feed_value\n\n### Tests\n- feed_value\n")
    assert entry.test_values == []
    assert entry.tests_carry is None


def test_12g_two_character_span_is_a_test_value_only_and_one_character_span_is_neither():
    entry = _one("Build `xy` and `z`. Tests (one test per case): `ab`, `c`.", "Alphapart\n")
    assert entry.values == []
    assert entry.test_values == ["ab"]
    assert harvest_values("`ab` `c`", 2) == ["ab"]


@pytest.mark.parametrize(
    "tail",
    ["Builds it. Tests\n   (one test per case): `feed_value`.", "Builds it. Tests are `feed_value`."],
)
def test_12h_parenthesis_after_a_line_break_and_prose_tests_are_open_the_clause(tail):
    body = bullet_bodies(f"{ENTRY} {tail}\n")[1]
    clause = clause_of(body)
    assert clause is not None and clause.startswith("Tests")
    entry = _one(tail, "Alphapart feed_value\n\n### Tests\n- feed_value\n")
    assert entry.test_values == ["feed_value"]


def test_12i_unit_and_property_verification_heading_opens_the_test_list():
    heading = "### Specification: Unit and Property Verification"
    milestone = f"Alphapart\n\n{heading}\n- feed_value\n"
    assert milestone_test_list(milestone).startswith(heading)
    assert _one("Tests (one test per case): `feed_value`.", milestone).tests_missing == []


def test_12j_required_tests_colon_opens_the_clause():
    body = f"{ENTRY} Builds the feed. REQUIRED tests: (2) and `feed_value`.\n"
    clause = clause_of(body)
    assert clause is not None and clause.startswith("REQUIRED tests:")
    assert harvest_values(clause, 2) == ["feed_value"]


def test_12k_quoted_tests_opener_inside_a_span_opens_no_clause():
    tail = "Its tests quote `Tests (one test per case)` here,\n   then Tests (one test per case): `feed_value`."
    body = bullet_bodies(f"{ENTRY} {tail}\n")[1]
    assert clause_of(body).startswith("Tests (one test per case): `feed_value`")
    milestone = "Alphapart: Tests (one test per case).\n\n### Tests\n- feed_value\n"
    entry = _one(tail, milestone)
    assert entry.test_values == ["feed_value"]
    assert entry.tests_missing == []
    assert entry.missing == []


def test_12k_span_wrapped_in_from_the_line_before_leaves_the_real_opener_outside():
    tail = "Builds `project_dir =\n   root / name` first. Tests (one test per case): `feed_value`."
    body = bullet_bodies(f"{ENTRY} {tail}\n")[1]
    assert clause_of(body) == "Tests (one test per case): `feed_value`."
    entry = _one(tail, "Alphapart project_dir = root / name\n\n### Tests\n- feed_value\n")
    assert entry.test_values == ["feed_value"]


# (13) ---------------------------------------------------------------------------------------


def test_golden_carry_imports_anchors_and_no_other_delta_console_module():
    import delta_console.golden_carry as module

    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * node.level + (node.module or "")
            imported.extend(f"{prefix}.{alias.name}" for alias in node.names)
    assert "delta_console.anchors" in imported
    ours = [name for name in imported if name.startswith(("delta_console", "."))]
    assert ours == ["delta_console.anchors"]
    for name in ("promotion", "replay", "cli", "session"):
        assert not [i for i in imported if name in i.split(".")], name


# (15) ---------------------------------------------------------------------------------------

_THREE = "Tests (one test per case): `case_one`, `case_two`, `case_three`."


def test_15b_value_in_the_spec_or_the_verification_block_is_not_ac_only():
    milestone = (
        "Alphapart\n\n"
        "### Specification: Reader Unit Tests\n- case_one\n\n"
        "**Acceptance Criteria:**\n- case_one, case_two, case_three\n\n"
        "**Verification:**\n- case_two\n"
    )
    entry = _one(_THREE, milestone)
    assert entry.tests_ac_only == ["case_three"]
    assert entry.tests_missing == []


def test_15c_acceptance_criteria_block_ends_at_the_next_bold_label():
    milestone = (
        "Alphapart\n\n"
        "### Specification: Reader Unit Tests\n- the reader parses its input\n\n"
        "**Acceptance Criteria:**\n- the reader works\n\n"
        "**Tests (one test per case):**\n- case_one\n- case_two\n- case_three\n"
    )
    parts = split_test_list(milestone_test_list(milestone))
    assert "case_one" in parts.spec and "case_one" not in parts.acceptance
    entry = _one(_THREE, milestone)
    assert entry.tests_ac_only == []
    assert entry.tests_missing == []
    assert entry.tests_carry == 1.0


def test_15d_list_of_only_acceptance_and_verification_has_no_ac_only_value():
    milestone = (
        "Alphapart\n\n"
        "### Acceptance Criteria:\n- case_one\n- case_two\n"
        "### Verification:\n- case_three\n"
    )
    parts = split_test_list(milestone_test_list(milestone))
    assert parts == ListParts(
        "", "### Acceptance Criteria:\n- case_one\n- case_two\n", "### Verification:\n- case_three\n"
    )
    entry = _one(_THREE, milestone)
    assert entry.tests_ac_only == []
    assert entry.tests_carry == 1.0


# (16) ---------------------------------------------------------------------------------------


def test_16b_pointer_in_a_spec_holding_a_clause_value_is_none():
    milestone = (
        "Alphapart\n\n"
        "### Specification: Reader Unit Tests\n"
        "- Implement tests satisfying Contract §7.1 items (7), (8), (9), (10).\n"
        "- case_one\n"
    )
    entry = _one("Tests (one test per case): `case_one`.", milestone)
    assert entry.tests_pointer is None


# (17) ---------------------------------------------------------------------------------------


def test_17_clause_with_no_value_and_no_test_name_is_unscored():
    milestone = "Alphapart\n"
    assert _one("Builds the reader. REQUIRED tests (2)–(4).", milestone).tests_unscored
    named = _one("Builds the reader. Tests (one test per case): `test_reads_alpha`.", milestone)
    assert not named.tests_unscored
    assert named.test_values == []
    assert clause_test_names(clause_of(f"{ENTRY} Tests are `test_reads_alpha`.")) == [
        "test_reads_alpha"
    ]
    assert not _one("Builds the reader.", milestone).tests_unscored


# (18) ---------------------------------------------------------------------------------------


def test_18_run_of_backticks_closes_only_at_an_equal_run():
    assert harvest_values("pins `` `+x` `` and `[[rule]]` here") == ["`+x`", "[[rule]]"]


# (19) ---------------------------------------------------------------------------------------

_CARRIED_GOLDEN = (
    f"{ENTRY} Builds `kept_value` and `lost_value`. "
    "Tests (one test per case): `case_one`, `case_two`.\n"
)


def test_19_carried_section_is_scored_apart_and_delivered():
    milestone = (
        "Alphapart builds kept_value.\n\n### Tests\n- case_one\n"
        f"\n{CARRY_HEADING}\n\nThe directive's lost_value.\n\n### Tests\n- case_two\n"
    )
    report = score(STEM, _CARRIED_GOLDEN, {1: milestone})
    (entry,) = report.milestones
    assert entry.missing == ["lost_value", "case_two"]
    assert entry.in_carried == ["lost_value", "case_two"]
    assert entry.carry == 0.5
    assert entry.delivered == 1.0
    assert report.carry == 0.5
    assert report.delivered == 1.0
    assert entry.tests_missing == ["case_two"]
    assert entry.tests_in_carried == ["case_two"]
    assert entry.has_carried
    assert report.carried_files == 1
    assert report.weak == [entry]
    assert report.tests_dropped == [entry]


def test_19_test_list_opened_only_below_the_heading_is_no_test_list():
    milestone = (
        "Alphapart builds kept_value, lost_value, case_one and case_two.\n"
        f"\n{CARRY_HEADING}\n\n### Tests\n- case_one\n- case_two\n"
    )
    (entry,) = score(STEM, _CARRIED_GOLDEN, {1: milestone}).milestones
    assert entry.tests_carry == 0.0
    assert entry.tests_in_carried == ["case_one", "case_two"]
    assert entry.missing == []


def test_19_draft_carried_heading_splits_nothing():
    milestone = (
        "Alphapart builds kept_value.\n\n### Tests\n- case_one\n"
        "\n## Carried from the directive (draft)\n\nlost_value\n- case_two\n"
    )
    report = score(STEM, _CARRIED_GOLDEN, {1: milestone})
    (entry,) = report.milestones
    assert not entry.has_carried
    assert report.carried_files == 0
    assert entry.missing == []
    assert entry.in_carried == []


def test_19_offset_is_read_above_the_carried_heading():
    golden = "1. **M1 - Alphatoken (Covers Contract §4.1).** Build `some_value`.\n"
    files = {
        1: f"nothing above\n{CARRY_HEADING}\nAlphatoken below\n",
        2: "Alphatoken above\n",
    }
    report = score(STEM, golden, files)
    assert report.offset == -1
    assert report.milestones[0].file == 2


# (21) ---------------------------------------------------------------------------------------


def test_21_carry_line_keeps_a_clause_from_being_unscored():
    carry = _one("Builds the reader. Tests (one test per case):\n   *Carry:* §4.1 (1)–(3)", "Alphapart\n")
    assert not carry.tests_unscored
    prose = _one("Builds the reader. Tests (one test per case): (1)–(3).", "Alphapart\n")
    assert prose.tests_unscored


_POINTER_LINE = "- Implement the required properties from Contract §7.1."
_POINTER_SPEC = (
    "Alphapart\n\n### Specification: Reader Unit Tests\n"
    f"{_POINTER_LINE}\n\n**Verification:**\n- case_one is checked\n"
)
_WITH_CARRY = "Builds the reader. Tests (one test per case): `case_one`.\n   *Carry:* §4.1 (1)–(3)"


def test_21_carry_line_suppresses_the_pointer_beside_a_carried_section_alone():
    carried = f"{_POINTER_SPEC}\n{CARRY_HEADING}\n\nThe directive's text.\n"
    assert _one(_WITH_CARRY, carried).tests_pointer is None
    assert _one(_WITH_CARRY, _POINTER_SPEC).tests_pointer == _POINTER_LINE.strip()


def test_21_clause_without_a_carry_line_keeps_the_pointer_beside_a_carried_section():
    carried = f"{_POINTER_SPEC}\n{CARRY_HEADING}\n\nThe directive's text.\n"
    entry = _one("Builds the reader. Tests (one test per case): `case_one`.", carried)
    assert entry.has_carried
    assert entry.tests_pointer == _POINTER_LINE


# load_and_score ------------------------------------------------------------------------------


def test_load_and_score_reads_the_golden_and_the_milestone_files(tmp_path):
    directives, milestones = tmp_path / "d", tmp_path / "m"
    directives.mkdir()
    milestones.mkdir()
    (directives / "S.golden.md").write_text(f"{ENTRY} Build `alpha_value`.\n", encoding="utf-8")
    (milestones / "MILESTONE_1.md").write_text("Alphapart\n", encoding="utf-8")
    (milestones / "notes.md").write_text("alpha_value\n", encoding="utf-8")
    report = load_and_score(
        directives_dir=str(directives), stem="S", milestones_dir=str(milestones), weak_threshold=0.4
    )
    assert isinstance(report, GoldenCarryReport)
    assert report.weak_threshold == 0.4
    assert report.milestones[0].missing == ["alpha_value"]


def test_load_and_score_raises_on_a_missing_golden_or_milestones_dir(tmp_path):
    (tmp_path / "m").mkdir()
    with pytest.raises(FileNotFoundError, match="S.golden.md"):
        load_and_score(directives_dir=tmp_path, stem="S", milestones_dir=tmp_path / "m")
    with pytest.raises(FileNotFoundError, match="absent"):
        load_and_score(directives_dir=tmp_path, stem="S", milestones_dir=tmp_path / "absent")
