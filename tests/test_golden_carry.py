"""The golden value carry evaluator (§4.6): extraction, scoring and the carried section.

Each test is named for its §4.6 case. Every fixture is by value: nothing here reads a real plan.
"""

import ast
import inspect
from pathlib import Path

import pytest

from delta_console.anchors import CARRY_HEADING
from delta_console.golden_carry import (
    GoldenCarryReport,
    ListParts,
    MilestoneCarry,
    bullet_bodies,
    clause_test_names,
    harvest_values,
    load_and_score,
    milestone_test_list,
    score,
    split_test_list,
)
# Aliased: pytest would collect the bare name as a test.
from delta_console.golden_carry import tests_clause as clause_of

POINTER_ITEMS = "- Implement tests satisfying Contract §7.1 items (7), (8), (9), (10)."
POINTER_REQUIRED = "- Implement the required properties from Contract §7.1."


def golden(*bodies: str) -> str:
    """A plan of one bullet per body. The titles hold no token, so file numbers are ordinals."""
    return "\n".join(
        f"{n}. **M{n} - Aye (Covers Contract §4.{n}).**\n   {body}"
        for n, body in enumerate(bodies, 1)
    )


def one(body: str, milestone: str, **kwargs) -> MilestoneCarry:
    return score("S", golden(body), {1: milestone}, **kwargs).milestones[0]


def clause_values(body: str) -> list[str]:
    return harvest_values(clause_of(body), min_len=2)


# ---- (1)-(2) bullets and values ---------------------------------------------------------------


def test_1_a_bullet_ends_at_a_heading_and_not_at_an_indented_issue_number():
    text = (
        "1. **M1 - Aye (Covers Contract §4.1).** `first_value`\n"
        "    #142 — NOT a stub, `kept_value`\n"
        "## Notes\n"
        "`outside_value`\n"
        "2. **M2 - Bee (Covers Contract §4.2).** `second_value`\n"
        "**[Label]** `labelled_value`\n"
    )
    bodies = bullet_bodies(text)
    assert set(bodies) == {1, 2}
    assert harvest_values(bodies[1]) == ["first_value", "kept_value"]
    assert harvest_values(bodies[2]) == ["second_value"]


def test_2_test_names_sections_annotations_and_short_spans_are_not_values():
    body = (
        "`test_reads_alpha` `TestReader` `TestReader::test_reads` `§4.6` `@produces: X/y` "
        "`@incident: z` `ab` `kept_value` `kept_value`"
    )
    assert harvest_values(body) == ["kept_value"]


# ---- (3)-(4) per-milestone presence -----------------------------------------------------------


def test_3_a_value_in_another_milestone_is_missing_from_its_own():
    text = (
        "1. **M1 - Alphatoken (Covers Contract §4.1).** `one_value` `two_value` `three_value` "
        "`four_value`\n"
        "2. **M2 - Betatoken (Covers Contract §4.2).** `five_value`\n"
    )
    milestones = {
        3: "Alphatoken one_value two_value three_value",
        4: "Betatoken four_value",
    }
    report = score("S", text, milestones)
    first, second = report.milestones
    assert report.offset == -2
    assert (first.file, second.file) == (3, 4)
    assert (first.carry, first.missing) == (0.75, ["four_value"])
    assert second.missing == ["five_value"]
    assert report.weak == [second]
    assert report.carry == 0.6


def test_4_whitespace_differences_do_not_drop_a_value():
    result = one("`alpha  beta gamma`", "it says alpha\n    beta\tgamma here")
    assert result.missing == []


# ---- (7)-(9) wraps and signatures -------------------------------------------------------------


def test_7_a_wrapped_span_is_harvested_whole_and_the_prose_after_it_is_not():
    body = "call `messages =\n   build(x)` and then some prose"
    assert harvest_values(body) == ["messages = build(x)"]


@pytest.mark.parametrize(
    ("value", "line", "carried"),
    [
        ("open_rows(path, count) -> list", "def open_rows(path: str, count: int) -> list:", True),
        ("open_rows(path, count) -> list", "def open_rows(path: str) -> list:", False),
        ("self.fetch(key, limit=None)", "def fetch(self, key, limit: int | None = None)", True),
        ("fetch(key, limit=None)", "def fetch(key: str, limit: int = 5)", False),
        (
            'open_at(p: os.PathLike, mode="rb") -> IO',
            'def open_at(p: os.PathLike, *, mode: str = "rb") -> IO:',
            True,
        ),
        (
            'open_at(p: os.PathLike, mode="rb") -> IO',
            'def open_at(p: os.Path, *, mode: str = "rb") -> IO:',
            False,
        ),
        (
            'open_at(p: os.PathLike, mode="rb") -> IO',
            "def open_at(p: os.PathLike, *, mode: str = 'r') -> IO:",
            False,
        ),
    ],
)
def test_8_a_typed_signature_carries_its_shorthand(value, line, carried):
    result = one(f"`{value}`", f"intro\n{line}\noutro")
    assert result.missing == ([] if carried else [value])


def test_8_the_shorthand_needs_every_part_on_one_line():
    value = "open_rows(path, count)"
    assert one(f"`{value}`", "open_rows(path: str,\ncount: int)").missing == [value]


def test_9a_a_stray_backtick_shifts_no_later_lines_pairing():
    body = "one stray ` here\n`kept_value` and `other_value`"
    assert harvest_values(body) == ["kept_value", "other_value"]


def test_9b_a_span_closed_two_lines_after_its_opener_is_whole():
    assert harvest_values("`alpha =\nbeta\ngamma`") == ["alpha = beta gamma"]


def test_9c_a_span_closed_three_lines_after_its_opener_is_not():
    body = "`alpha\nbeta\ngamma\ndelta`\nand `kept_value`"
    assert harvest_values(body) == ["kept_value"]


def test_10_the_default_threshold_is_seven_tenths():
    body = "`one_value` `two_value` `three_value` `four_value` `five_value`"
    report = score("S", golden(body), {1: "one_value two_value three_value"})
    assert report.milestones[0].carry == 0.6
    assert (report.weak_threshold, report.weak) == (0.7, report.milestones)
    report.weak_threshold = 0.5
    assert report.weak == []


# ---- (12) the Tests clause --------------------------------------------------------------------


def test_12a_a_value_restated_outside_the_test_list_is_dropped_from_it():
    body = "`dropped_value`. Tests (`dropped_value`, `listed_value`, `verified_value`)"
    milestone = (
        "### Milestone 1: Alpha Tests Reader\n"
        "The spec restates `dropped_value`.\n"
        "### Specification: Reader Unit Tests\n"
        "- `listed_value`\n"
        "### Verification:\n"
        "- `verified_value`\n"
    )
    result = one(body, milestone)
    assert result.missing == []
    assert result.tests_missing == ["dropped_value"]


def test_12b_a_milestone_with_no_test_list_drops_every_test_value():
    report = score("S", golden("Tests (`<value>`)"), {1: "the spec names <value>"})
    result = report.milestones[0]
    assert (result.tests_carry, result.tests_missing) == (0.0, ["<value>"])
    assert report.tests_dropped == [result]
    assert report.weak == []


@pytest.mark.parametrize(
    "opener",
    [
        "**Acceptance Criteria:**",
        "### Acceptance Criteria:",
        "### Specification: Automated Test Suite",
        "### Testing",
    ],
)
def test_12c_each_heading_opens_the_test_list(opener):
    text = f"intro\n{opener}\n- body"
    assert milestone_test_list(text) == f"{opener}\n- body"


def test_12d_a_bullet_with_no_tests_clause_has_no_tests_carry():
    result = one("`alpha_value`", "### Testing\nalpha_value")
    assert (result.tests_carry, result.test_values) == (None, [])


def test_12g_two_characters_make_a_test_value_and_not_a_bullet_value():
    result = one("Tests (`ab`, `c`)", "### Testing\nnothing")
    assert result.test_values == ["ab"]
    assert result.values == []


@pytest.mark.parametrize(
    "body",
    ["Tests\n   (`feed_value`)", "The Tests are `feed_value`."],
    ids=["paren-after-a-line-break", "tests-are"],
)
def test_12h_each_form_opens_the_clause(body):
    assert clause_values(body) == ["feed_value"]


def test_12i_a_verification_specification_heading_opens_the_test_list():
    heading = "### Specification: Unit and Property Verification"
    assert milestone_test_list(f"x\n{heading}\ny") == f"{heading}\ny"


def test_12j_required_tests_opens_the_clause_at_the_colon():
    body = "`before_value` REQUIRED tests: (2) `feed_value`"
    assert clause_values(body) == ["feed_value"]


def test_12k_a_quoted_opener_opens_no_clause():
    body = (
        "quotes `Tests (one test per case)` beside `other_value` here\n"
        "   Tests (`feed_value`)"
    )
    result = one(body, "### Testing\nfeed_value")
    assert result.test_values == ["feed_value"]
    assert result.tests_missing == []


def test_12k_a_span_wrapped_in_from_the_line_before_leaves_the_opener_outside():
    body = "The path is `project_dir =\n   root / name`, then Tests (`feed_value`)."
    assert clause_values(body) == ["feed_value"]


def test_13_golden_carry_imports_anchors_and_no_other_console_module():
    tree = ast.parse(Path(inspect.getsourcefile(score)).read_text(encoding="utf-8"))
    console_imports: list[str] = []
    every_part: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            names = [f"{node.module}.{alias.name}" for alias in node.names]
        else:
            continue
        every_part.update(part for name in names for part in name.split("."))
        console_imports += [name for name in names if name.split(".")[0] == "delta_console"]
    assert console_imports == ["delta_console.anchors"]
    for forbidden in ("promotion", "replay", "cli", "build_records"):
        assert forbidden not in every_part


# ---- (15) the acceptance-criteria note --------------------------------------------------------

THREE = "Tests (`case_one`, `case_two`, `case_three`)"


def test_15a_values_only_in_the_criteria_are_ac_only_and_not_dropped():
    milestone = (
        "### Specification: Reader Unit Tests\n- names none\n"
        "**Acceptance Criteria:**\n- case_one case_two case_three\n"
    )
    report = score("S", golden(THREE), {1: milestone})
    result = report.milestones[0]
    assert result.tests_ac_only == ["case_one", "case_two", "case_three"]
    assert (result.tests_missing, result.tests_carry) == ([], 1.0)
    assert report.tests_ac_only == [result]
    assert report.tests_dropped == []


def test_15b_a_value_also_in_the_spec_or_the_verification_block_is_not_ac_only():
    milestone = (
        "### Specification: Reader Unit Tests\n- case_one\n"
        "### Verification:\n- case_two\n"
        "**Acceptance Criteria:**\n- case_one case_two case_three\n"
    )
    assert one(THREE, milestone).tests_ac_only == ["case_three"]


def test_15c_a_criteria_block_ends_at_the_next_bold_label():
    milestone = (
        "### Specification: Reader Unit Tests\n- names none\n"
        "**Acceptance Criteria:**\n- names none\n"
        "**Tests (one test per case):**\n- case_one case_two case_three\n"
    )
    result = one(THREE, milestone)
    assert (result.tests_ac_only, result.tests_missing, result.tests_carry) == ([], [], 1.0)


def test_15d_a_list_of_only_criteria_and_verification_has_no_ac_only_value():
    milestone = "### Acceptance Criteria:\n- case_one case_two\n### Verification:\n- case_three\n"
    result = one(THREE, milestone)
    assert (result.tests_ac_only, result.tests_carry) == ([], 1.0)


def test_15e_ac_only_values_are_read_beside_a_missing_one():
    milestone = (
        "### Specification: Reader Unit Tests\n- case_two\n"
        "**Acceptance Criteria:**\n- case_one\n"
    )
    result = one(THREE, milestone)
    assert result.tests_missing == ["case_three"]
    assert result.tests_ac_only == ["case_one"]


def test_15_split_test_list_separates_the_three_parts():
    text = (
        "### Testing\nspec line\n### Acceptance Criteria:\nac line\n"
        "### Verification:\ncheck line\n**Tests:**\nlast line"
    )
    assert split_test_list(text) == ListParts(
        spec="### Testing\nspec line\n**Tests:**\nlast line",
        acceptance="### Acceptance Criteria:\nac line",
        verification="### Verification:\ncheck line",
    )


# ---- (16)-(17) pointer and unscored -----------------------------------------------------------


@pytest.mark.parametrize("pointer", [POINTER_ITEMS, POINTER_REQUIRED], ids=["items", "required"])
def test_16a_a_test_spec_pointing_at_the_contract_is_a_pointer(pointer):
    milestone = f"### Specification: Reader Unit Tests\n{pointer}\n### Verification:\n- case_one\n"
    report = score("S", golden("Tests (`case_one`)"), {1: milestone})
    result = report.milestones[0]
    assert result.tests_pointer == pointer
    assert report.tests_pointer == [result]
    assert report.tests_dropped == []


def test_16b_a_pointer_beside_one_of_the_values_is_none():
    milestone = f"### Specification: Reader Unit Tests\n{POINTER_ITEMS}\n- case_one\n"
    assert one("Tests (`case_one`, `case_two`)", milestone).tests_pointer is None


@pytest.mark.parametrize(
    ("body", "unscored"),
    [
        ("REQUIRED tests (2)–(4).", True),
        ("Tests (`test_reads_alpha`)", False),
        ("No clause here.", False),
    ],
    ids=["numbers-only", "a-test-name", "no-clause"],
)
def test_17_a_clause_naming_nothing_is_unscored(body, unscored):
    assert one(body, "### Testing\n- x").tests_unscored is unscored


def test_17_clause_test_names_reads_the_test_names_alone():
    assert clause_test_names("Tests (`test_reads_alpha`, `TestB`, `value`)") == [
        "test_reads_alpha",
        "TestB",
    ]


def test_18_a_run_of_backticks_closes_only_at_an_equal_run():
    assert harvest_values("pins `` `+x` `` and `[[rule]]` here") == ["`+x`", "[[rule]]"]


# ---- (19) the carried section -----------------------------------------------------------------

CARRIED_BODY = "`kept_value` `lost_value` Tests (`case_one`, `case_two`)"
ABOVE = "kept_value\n### Testing\n- case_one\n"
BELOW = "lost_value\n### Testing\n- case_two\n"


def test_19_the_carried_section_is_scored_apart():
    report = score("S", golden(CARRIED_BODY), {1: f"{ABOVE}\n{CARRY_HEADING}\n\n{BELOW}"})
    result = report.milestones[0]
    assert result.missing == result.in_carried == ["lost_value", "case_two"]
    assert (result.carry, result.delivered, report.delivered) == (0.5, 1.0, 1.0)
    assert result.tests_missing == result.tests_in_carried == ["case_two"]
    assert result.has_carried
    assert report.carried_files == 1
    assert report.weak == [result]
    assert report.tests_dropped == [result]


def test_19_a_test_list_opened_only_below_the_heading_is_none():
    milestone = f"kept_value\n\n{CARRY_HEADING}\n\n### Testing\n- case_one case_two\n"
    result = one(CARRIED_BODY, milestone)
    assert result.tests_carry == 0.0
    assert result.tests_in_carried == ["case_one", "case_two"]


def test_19_a_longer_heading_splits_nothing():
    report = score("S", golden(CARRIED_BODY), {1: f"{ABOVE}\n{CARRY_HEADING} (draft)\n{BELOW}"})
    assert report.milestones[0].missing == []
    assert report.carried_files == 0
    assert report.delivered is None
    assert report.milestones[0].delivered is None


def test_19_the_offset_is_read_above_the_heading():
    text = "1. **M1 - Alphatoken (Covers Contract §4.1).**\n"
    milestones = {1: f"body\n{CARRY_HEADING}\nAlphatoken\n", 2: "Alphatoken"}
    report = score("S", text, milestones)
    assert report.milestones[0].file == 2


# ---- (21) the *Carry:* line -------------------------------------------------------------------


def test_21_a_carry_line_is_never_unscored_while_prose_numbers_are():
    assert not one("Tests (cases):\n   *Carry:* §4.1 (1)–(3)", "x").tests_unscored
    assert one("Tests (cases): (1)–(3)", "x").tests_unscored


@pytest.mark.parametrize(
    ("carry_line", "carried_section", "pointer"),
    [
        ("\n   *Carry:* §4.1 (1)", True, None),
        ("\n   *Carry:* §4.1 (1)", False, POINTER_REQUIRED),
        ("", True, POINTER_REQUIRED),
    ],
    ids=["carry-line-and-section", "carry-line-without-section", "section-without-carry-line"],
)
def test_21_the_pointer_beside_a_carry_line(carry_line, carried_section, pointer):
    milestone = f"### Specification: Reader Unit Tests\n{POINTER_REQUIRED}\n"
    if carried_section:
        milestone += f"\n{CARRY_HEADING}\n\ntext\n"
    assert one(f"Tests (`case_one`){carry_line}", milestone).tests_pointer == pointer


# ---- unrouted and loading ---------------------------------------------------------------------


def test_a_bullet_with_no_milestone_file_is_unrouted_and_unscored_for_carry():
    report = score("S", golden("`alpha_value`", "`beta_value` Tests (`case_one`)"), {1: "x"})
    second = report.milestones[1]
    assert (second.file, second.carry, second.tests_carry) == (None, None, None)
    assert report.unrouted == [second]
    assert report.scored == [report.milestones[0]]
    assert report.tests_dropped == []


def test_load_and_score_reads_the_golden_and_the_milestones(tmp_path):
    (tmp_path / "S.golden.md").write_text(golden("`alpha_value`"), encoding="utf-8")
    (tmp_path / "MILESTONE_1.md").write_text("alpha_value", encoding="utf-8")
    report = load_and_score(directives_dir=tmp_path, stem="S", milestones_dir=tmp_path)
    assert isinstance(report, GoldenCarryReport)
    assert (report.stem, report.carry, report.weak_threshold) == ("S", 1.0, 0.7)


@pytest.mark.parametrize("present", ["S.golden.md", "MILESTONE_1.md"])
def test_load_and_score_needs_both_inputs(tmp_path, present):
    (tmp_path / present).write_text(golden("`alpha_value`"), encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="missing sidecar: "):
        load_and_score(directives_dir=tmp_path, stem="S", milestones_dir=tmp_path)
