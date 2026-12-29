"""The golden value carry grader, one test per carried §4.6 case. It reads text and starts nothing."""

import ast
from pathlib import Path

import pytest

from delta_console import golden_carry
from delta_console.golden_carry import (
    bullet_bodies,
    clause_test_names,
    harvest_values,
    load_and_score,
    milestone_test_list,
    score,
    split_test_list,
    tests_clause as clause_of,
)

STEM = "S"
HEADING = "## Carried from the directive"


def entry(body="", ordinal=1, title="Alpha Reader"):
    return f"{ordinal}. **M{ordinal} - {title} (Covers Contract §4.{ordinal}).** {body}\n"


def milestone(body="", number=1, title="Alpha Reader"):
    return f"### Milestone {number}: {title}\n{body}\n"


def bullet_of(body, text="", **options):
    """The one bullet of a one-milestone plan, scored against `text`."""
    report = score(STEM, entry(body), {1: milestone(text)}, **options)
    return report.milestones[1], report


# --- (1) Where a bullet ends ---------------------------------------------------------------------


def test_case_01_a_bullet_ends_at_a_heading():
    golden = entry("`kept_value`") + "# Notes\n`later_value`\n"

    assert harvest_values(bullet_bodies(golden)[1]) == ["kept_value"]


def test_case_01_a_bullet_ends_at_a_bold_bracket_line():
    golden = entry("`kept_value`") + "**[Notes]**\n`later_value`\n"

    assert harvest_values(bullet_bodies(golden)[1]) == ["kept_value"]


def test_case_01_an_indented_number_does_not_end_a_bullet():
    golden = entry("`kept_value`") + "    #142 — NOT a stub `later_value`\n"

    assert harvest_values(bullet_bodies(golden)[1]) == ["kept_value", "later_value"]


def test_case_01_a_bullet_ends_at_the_next_entry():
    golden = entry("`one_value`") + "  more\n" + entry("`two_value`", ordinal=2)

    bodies = bullet_bodies(golden)

    assert sorted(bodies) == [1, 2]
    assert harvest_values(bodies[1]) == ["one_value"]
    assert bodies[1].endswith("  more")


def test_case_01_the_first_entry_of_a_repeated_number_holds():
    golden = entry("`one_value`") + entry("`two_value`")

    assert harvest_values(bullet_bodies(golden)[1]) == ["one_value"]


# --- (2)-(4) Values ------------------------------------------------------------------------------


def test_case_02_names_references_annotations_and_short_spans_are_not_values():
    body = (
        "`test_reads_alpha` `TestReader::test_reads` `TestReader` `§4.6` `@produces:S/x` "
        "`@incident:12` `ab` `abc` `abc`"
    )

    assert harvest_values(body) == ["abc"]


def test_case_02_a_span_with_a_blank_on_one_side_is_the_same_value_without_it():
    body = "` (rerun)` then `(rerun)`, `(rerun) `, ` (rerun) `; and `  x  ` is too short\n"

    assert harvest_values(body) == ["(rerun)"]


def test_case_03_a_value_in_another_milestone_is_missing_from_its_own():
    golden = entry("`one_value` `two_value`", 3, "Alphatoken") + entry(
        "`three_value`", 4, "Betatoken"
    )
    files = {
        1: milestone("`one_value` `three_value`", 1, "Alphatoken"),
        2: milestone("`two_value`", 2, "Betatoken"),
    }

    report = score(STEM, golden, files)

    assert report.offset == 2
    assert [(m.ordinal, m.file, m.missing) for m in report.milestones.values()] == [
        (3, 1, ["two_value"]),
        (4, 2, ["three_value"]),
    ]


def test_case_03_a_bullet_that_is_not_weak_lists_its_missing_value():
    bullet, report = bullet_of("`aaa` `bbb` `ccc` `ddd`", "`aaa` `bbb` `ccc`")

    assert (bullet.carry, bullet.missing) == (0.75, ["ddd"])
    assert report.weak == []
    assert report.scored == [bullet]
    assert report.carry == 0.75


def test_case_04_whitespace_differences_do_not_drop_a_value():
    bullet, _ = bullet_of("`alpha   beta gamma`", "alpha beta\n   gamma")

    assert bullet.missing == []


# --- (7)-(9) Wrapped spans and signatures --------------------------------------------------------


def test_case_07_a_wrapped_span_is_harvested_whole():
    body = "call `messages =\n    build(x)` and then the prose"

    assert harvest_values(body) == ["messages = build(x)"]


@pytest.mark.parametrize(
    ("value", "line", "carried"),
    [
        ("load(path: str) -> dict", "def load(path: str) -> dict:", True),
        ("load(path: str) -> dict", "load(path) takes a str and gives a dict", True),
        ("load(path: str) -> dict", "load(path) gives a dict", False),
        ("load(path: str) -> dict", "load(path) takes a str", False),
        ("self.load(path)", "load(the path)", True),
        ("fetch(url, limit=None)", "fetch(url, limit) defaults to None", True),
        ("fetch(url, limit=None)", "fetch(url, limit) takes two", False),
        ('open_at(p: os.PathLike, mode="rb") -> IO', "open_at(p: os.PathLike, mode='rb') -> IO", True),
        ('open_at(p: os.PathLike, mode="rb") -> IO', "open_at(p: os.Path, mode='rb') -> IO", False),
        ('open_at(p: os.PathLike, mode="rb") -> IO', "open_at(p: os.PathLike, mode='r') -> IO", False),
        ("open_at(p: os.PathLike)", "open_at(p) takes a PathLike, from the os module", True),
        ("fetch(url, limit=5)", "fetch(url, limit) takes two", True),
        ("fetch(url, limit=5)", "fetch(url) takes one", False),
    ],
)
def test_case_08_a_signature_carries_its_shorthand(value, line, carried):
    bullet, _ = bullet_of(f"`{value}`", line)

    assert bullet.missing == ([] if carried else [value])


def test_case_08_the_shorthand_holds_on_one_line_only():
    bullet, _ = bullet_of("`fetch(url, limit)`", "fetch(url)\nand a limit")

    assert bullet.missing == ["fetch(url, limit)"]


def test_case_09a_a_stray_backtick_shifts_no_later_line():
    body = "a stray ` here\nthen `kept_value` and `other_value`"

    assert harvest_values(body) == ["kept_value", "other_value"]


def test_case_09b_a_span_closed_two_lines_on_is_whole():
    assert harvest_values("`first\nsecond\nthird` tail") == ["first second third"]


def test_case_09c_a_span_closed_three_lines_on_is_not_joined():
    assert harvest_values("`first\nsecond\nthird\nfourth` tail") == []


# --- (12) The Tests clause and the test list -----------------------------------------------------


def test_case_12a_a_value_restated_only_in_the_spec_is_dropped_from_the_test_list():
    text = (
        "### Milestone 1: Alpha Tests Reader\nThe reader returns `spec_value`.\n"
        "#### Tests\n- reads\n#### Verification\n`checked_value`\n"
    )
    golden = entry("Tests: `spec_value` `checked_value`", title="Alpha Tests Reader")

    bullet = score(STEM, golden, {1: text}).milestones[1]

    assert bullet.missing == []
    assert bullet.tests_missing == ["spec_value"]
    assert bullet.tests_carry == 0.5


def test_case_12b_a_milestone_with_no_test_list_drops_every_test_value():
    bullet, report = bullet_of("Tests: `lone_value`", "`lone_value`")

    assert (bullet.tests_carry, bullet.tests_missing) == (0.0, ["lone_value"])
    assert report.tests_dropped == [bullet]
    assert report.weak == []


@pytest.mark.parametrize(
    "opening",
    [
        "**Acceptance Criteria:**",
        "### Acceptance Criteria:",
        "### Specification: Automated Test Suite",
        "### Testing",
    ],
)
def test_case_12c_each_heading_or_label_opens_the_test_list(opening):
    text = f"### Milestone 1: Alpha Tests\nprose\n{opening}\n- `a_value`\n"

    assert milestone_test_list(text) == f"{opening}\n- `a_value`\n"


def test_case_12d_a_bullet_with_no_tests_clause_has_no_tests_carry():
    bullet, _ = bullet_of("`a_value`", "#### Tests\n`a_value`")

    assert bullet.tests_carry is None
    assert bullet.test_values == []


def test_case_12f_one_dropped_value_of_five_is_a_finding():
    body = "Tests: `M1` `M2` `M3` `M4` `M5`"

    bullet, report = bullet_of(body, "#### Tests\nM1 M3 M4 M5")

    assert (bullet.tests_carry, bullet.tests_missing) == (0.8, ["M2"])
    assert report.tests_dropped == [bullet]


def test_case_12g_two_characters_make_a_test_value_and_not_a_bullet_value():
    bullet, _ = bullet_of("Tests: `ab` `c`", "#### Tests\nab c")

    assert bullet.test_values == ["ab"]
    assert bullet.values == []


@pytest.mark.parametrize("opener", ["Tests\n   (one test per case)", "Tests are written for"])
def test_case_12h_each_opener_starts_the_clause(opener):
    bullet, _ = bullet_of(f"`before_value` {opener} `feed_value`")

    assert bullet.test_values == ["feed_value"]


def test_case_12i_a_verification_specification_opens_the_test_list():
    text = "prose\n### Specification: Unit and Property Verification\n`a_value`"

    assert milestone_test_list(text).startswith("### Specification: Unit and Property")


def test_case_12j_a_colon_opens_the_clause():
    bullet, _ = bullet_of("`before_value` REQUIRED tests: (2) and `feed_value`")

    assert bullet.test_values == ["feed_value"]


def test_case_12k_a_quoted_opener_is_no_clause():
    body = "quotes `Tests (one test per case)` here\nTests (all of them): `feed_value`"

    bullet, _ = bullet_of(body, "#### Tests\n`feed_value`")

    assert (bullet.test_values, bullet.tests_missing) == (["feed_value"], [])


def test_case_12k_a_span_wrapped_from_the_line_before_closes_before_the_opener():
    body = "with `project_dir =\n   root / name` Tests (one): `feed_value`"

    bullet, _ = bullet_of(body)

    assert bullet.test_values == ["feed_value"]
    assert clause_of(body) == "Tests (one): `feed_value`"


def test_case_12k_an_opener_inside_a_wrapped_span_is_no_clause():
    assert clause_of("a `span that\nholds Tests (x)` only") is None


# --- (13) The import boundary --------------------------------------------------------------------


def test_case_13_the_module_imports_anchors_alone_of_the_console():
    tree = ast.parse(Path(golden_carry.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            names = [f"{node.module}.{alias.name}" for alias in node.names]
        else:
            continue
        imported |= {name.split(".")[1] for name in names if name.startswith("delta_console.")}

    assert imported == {"anchors"}
    for name in ("promotion", "replay", "cli", "session", "workflows"):
        assert name not in imported


# --- (15)-(18) Notes, pointers, unscored clauses and runs ----------------------------------------

_THREE = "Tests: `case_one` `case_two` `case_three`"


def test_case_15a_values_only_in_the_criteria_are_ac_only():
    text = (
        "### Specification: Reader Unit Tests\nreads\n"
        "**Acceptance Criteria:**\ncase_one case_two case_three"
    )

    bullet, report = bullet_of(_THREE, text)

    assert bullet.tests_ac_only == ["case_one", "case_two", "case_three"]
    assert (bullet.tests_missing, bullet.tests_carry) == ([], 1.0)
    assert report.tests_ac_only == [bullet]
    assert report.tests_dropped == []


def test_case_15b_a_value_in_the_spec_or_the_verification_is_not_ac_only():
    text = (
        "### Specification: Reader Unit Tests\ncase_one\n"
        "**Acceptance Criteria:**\ncase_one case_two case_three\n"
        "### Verification:\ncase_two"
    )

    bullet, _ = bullet_of(_THREE, text)

    assert bullet.tests_ac_only == ["case_three"]


def test_case_15c_the_criteria_end_at_the_next_bold_label():
    text = (
        "### Specification: Reader Unit Tests\nreads\n**Acceptance Criteria:**\nnone\n"
        "**Tests (one test per case):**\ncase_one case_two case_three"
    )

    bullet, _ = bullet_of(_THREE, text)

    assert (bullet.tests_ac_only, bullet.tests_missing, bullet.tests_carry) == ([], [], 1.0)
    assert "case_one" not in split_test_list(milestone_test_list(text)).acceptance


def test_case_15d_criteria_and_verification_alone_have_no_ac_only_value():
    text = "### Acceptance Criteria:\ncase_one case_two\n### Verification:\ncase_three"

    bullet, _ = bullet_of(_THREE, text)

    assert split_test_list(milestone_test_list(text)).spec == ""
    assert (bullet.tests_ac_only, bullet.tests_carry) == ([], 1.0)


def test_case_15e_ac_only_values_are_read_beside_missing_ones():
    text = "### Unit Tests\ncase_two\n**Acceptance Criteria:**\ncase_one"

    bullet, _ = bullet_of(_THREE, text)

    assert bullet.tests_missing == ["case_three"]
    assert bullet.tests_ac_only == ["case_one"]


def test_case_15f_one_ac_only_value_with_none_missing():
    text = "### Unit Tests\ncase_two case_three\n**Acceptance Criteria:**\ncase_one"

    bullet, report = bullet_of(_THREE, text)

    assert (bullet.tests_missing, bullet.tests_ac_only) == ([], ["case_one"])
    assert report.tests_ac_only == [bullet]
    assert report.tests_dropped == []


@pytest.mark.parametrize(
    "line",
    [
        "- Implement tests satisfying Contract §7.1 items (7), (8), (9), (10).",
        "- Implement the required properties from Contract §7.1.",
    ],
)
def test_case_16a_a_test_spec_pointing_at_the_contract_is_a_finding(line):
    bullet, report = bullet_of("Tests: `case_one`", f"### Unit Tests\n{line}")

    assert bullet.tests_pointer == line
    assert report.tests_pointer == [bullet]


def test_case_16b_a_pointer_beside_a_clause_value_is_none():
    text = "### Unit Tests\n- Implement the required properties from Contract §7.1.\ncase_one"

    bullet, report = bullet_of("Tests: `case_one`", text)

    assert bullet.tests_pointer is None
    assert report.tests_pointer == []


@pytest.mark.parametrize(
    ("body", "unscored"),
    [
        ("REQUIRED tests (2)–(4).", True),
        ("REQUIRED tests (2): `test_reads_alpha`", False),
        ("`a_value` and no clause", False),
    ],
)
def test_case_17_a_clause_with_no_value_and_no_name_is_unscored(body, unscored):
    bullet, report = bullet_of(body, "#### Tests\n`a_value`")

    assert bullet.tests_unscored is unscored
    assert report.tests_unscored == ([bullet] if unscored else [])


def test_case_17_the_clause_names_its_tests():
    assert clause_test_names("Tests: `test_reads_alpha` `a_value` `TestA::test_b`") == [
        "test_reads_alpha",
        "TestA::test_b",
    ]


def test_case_18_a_run_closes_only_at_an_equal_run():
    assert harvest_values("pins `` `+x` `` and `[[rule]]` here") == ["`+x`", "[[rule]]"]


# --- (19)-(23) The carried section and the report ------------------------------------------------

_CARRIED_BODY = "`kept_value` `lost_value` Tests (one test per case): `case_one`, `case_two`"
_ABOVE = "`kept_value`\n#### Tests\n- case_one"
_BELOW = "`lost_value`\n#### Tests\n- case_two"


def with_carried(above, below, heading=HEADING):
    return milestone(f"{above}\n\n{heading}\n\n{below}")


def test_case_19_the_carried_section_is_scored_apart():
    report = score(STEM, entry(_CARRIED_BODY), {1: with_carried(_ABOVE, _BELOW)})

    bullet = report.milestones[1]
    assert bullet.missing == bullet.in_carried == ["lost_value", "case_two"]
    assert (bullet.carry, bullet.delivered, report.delivered) == (0.5, 1.0, 1.0)
    assert bullet.tests_missing == bullet.tests_in_carried == ["case_two"]
    assert (bullet.has_carried, report.carried_files) == (True, 1)
    assert report.weak == report.tests_dropped == [bullet]


def test_case_19_a_test_list_below_the_heading_is_none():
    text = with_carried("`kept_value`", "#### Tests\ncase_one case_two")

    bullet = score(STEM, entry(_CARRIED_BODY), {1: text}).milestones[1]

    assert bullet.tests_carry == 0.0
    assert bullet.tests_in_carried == ["case_one", "case_two"]


def test_case_19_only_the_exact_heading_splits():
    text = with_carried(_ABOVE, _BELOW, heading=f"{HEADING} (draft)")

    report = score(STEM, entry(_CARRIED_BODY), {1: text})

    assert report.carried_files == 0
    assert report.milestones[1].missing == []


def test_case_19_the_offset_is_read_above_the_heading():
    files = {1: f"# Other\n\n{HEADING}\nAlphatoken\n", 2: "# Alphatoken\n"}

    report = score(STEM, entry("`a_value`", title="Alphatoken"), files)

    assert (report.offset, report.milestones[1].file) == (-1, 2)


def test_case_19_with_no_carried_section_delivered_is_carry():
    golden = entry("`a_value` `b_value`") + entry("prose", 2, "Beta Writer")
    files = {1: milestone("`a_value`"), 2: milestone("x", 2, "Beta Writer")}

    report = score(STEM, golden, files)

    assert report.milestones[1].delivered == report.milestones[1].carry == 0.5
    assert report.milestones[2].delivered is None
    assert report.delivered is None


def test_case_19_carried_files_counts_routed_milestones_alone():
    files = {n: with_carried("Alpha Reader", "x") for n in (1, 2, 3)}

    report = score(STEM, entry("`a_value`"), files)

    assert report.carried_files == 1


@pytest.mark.parametrize(
    ("body", "unscored"),
    [
        ("REQUIRED tests (1)–(3):\n   *Carry:* §4.1 (1)–(3)", False),
        ("REQUIRED tests (1)–(3).", True),
    ],
)
def test_case_21_a_carry_line_is_never_unscored(body, unscored):
    bullet, _ = bullet_of(body)

    assert bullet.tests_unscored is unscored


_POINTER = "- Implement the required properties from Contract §7.1."
_POINTING = f"### Unit Tests\n{_POINTER}"


@pytest.mark.parametrize(
    ("body", "text", "pointer"),
    [
        ("Tests: `case_one`\n*Carry:* §4.1", with_carried(_POINTING, "x"), None),
        ("Tests: `case_one`\n*Carry:* §4.1", milestone(_POINTING), _POINTER),
        ("Tests: `case_one`", with_carried(_POINTING, "x"), _POINTER),
    ],
)
def test_case_21_a_carry_line_suppresses_the_pointer_beside_a_carried_section(body, text, pointer):
    bullet = score(STEM, entry(body), {1: text}).milestones[1]

    assert bullet.tests_pointer == pointer


def test_the_threshold_is_exclusive_and_recorded():
    body = " ".join(f"`value_{n}`" for n in range(10))
    text = " ".join(f"value_{n}" for n in range(7))

    bullet, report = bullet_of(body, text)

    assert (report.weak_threshold, bullet.carry, report.weak) == (0.7, 0.7, [])


def test_a_bullet_with_no_milestone_file_is_unrouted():
    golden = entry("`a_value`") + entry("`b_value`", 2, "Beta Writer")

    report = score(STEM, golden, {1: milestone("`a_value`")})

    unrouted = report.milestones[2]
    assert (unrouted.file, unrouted.carry, unrouted.title) == (None, None, "Beta Writer")
    assert report.unrouted == [unrouted]
    assert report.scored == [report.milestones[1]]
    assert report.carry == 1.0


# --- Loading -------------------------------------------------------------------------------------


def test_load_and_score_reads_the_golden_and_the_numbered_files(tmp_path):
    (tmp_path / "S.golden.md").write_text(entry("`a_value`"), encoding="utf-8")
    (tmp_path / "MILESTONE_1.md").write_text(milestone("`a_value`"), encoding="utf-8")
    (tmp_path / "MILESTONE_1.notes.md").write_text("other", encoding="utf-8")

    report = load_and_score(
        directives_dir=tmp_path, stem=STEM, milestones_dir=str(tmp_path), weak_threshold=0.2
    )

    assert (report.stem, report.carry, report.weak_threshold) == (STEM, 1.0, 0.2)


@pytest.mark.parametrize("missing", ["golden", "directory", "files"])
def test_load_and_score_refuses_what_is_not_there(tmp_path, missing):
    folder = tmp_path / "milestones"
    if missing != "directory":
        folder.mkdir()
    if missing != "files" and folder.is_dir():
        (folder / "MILESTONE_1.md").write_text(milestone(), encoding="utf-8")
    if missing != "golden":
        (tmp_path / "S.golden.md").write_text(entry("`a_value`"), encoding="utf-8")

    with pytest.raises(FileNotFoundError):
        load_and_score(directives_dir=tmp_path, stem=STEM, milestones_dir=folder)
