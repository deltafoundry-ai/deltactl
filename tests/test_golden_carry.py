"""Golden value carry (`delta_console.golden_carry`) and `eval anchors --golden`.

Contract §4.6's REQUIRED tests (1)–(23), each its own test, each lettered item a case of its own,
and §5.3's literal rendering. Every fixture is by value; nothing here reaches a boundary or bills.
"""

import ast
from pathlib import Path

import pytest

from delta_console import golden_carry
from delta_console.cli import main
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

CARRY_HEADING = "## Carried from the directive"
POINTER_ALL = "- Implement the required properties from Contract §7.1."
POINTER_ITEMS = "- Implement tests satisfying Contract §7.1 items (7), (8), (9), (10)."


@pytest.fixture(autouse=True)
def _terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.delenv("NO_COLOR", raising=False)


def entry(n, title, body=""):
    return f"{n}. **M{n} - {title} (Covers Contract §4.{n}).**" + (f" {body}" if body else "")


def golden(*entries):
    return "**Global sections:** §9\n" + "\n".join(entries) + "\n"


def one(body, milestone, *, title="Alphatitle", threshold=0.7):
    """Score a single bullet M1 against a single milestone file 1."""
    text = f"{title}\n{milestone}"
    report = score("S", golden(entry(1, title, body)), {1: text}, weak_threshold=threshold)
    return report.milestones[0]


def report_of(entries, milestones, threshold=0.7):
    return score("S", golden(*entries), milestones, weak_threshold=threshold)


def make_root(tmp_path, golden_text, milestones, *, build="B"):
    root = tmp_path / "fw"
    directives = root / ".ai" / "_directives"
    directives.mkdir(parents=True)
    (directives / "S.golden.md").write_text(golden_text, encoding="utf-8")
    milestone_dir = root / "data" / build / ".ai" / "milestones"
    milestone_dir.mkdir(parents=True)
    for n, text in milestones.items():
        (milestone_dir / f"MILESTONE_{n}.md").write_text(text, encoding="utf-8")
    return root


def run_golden(root, capsys, *rest, build="B"):
    argv = ["--framework-root", str(root), "eval", "anchors", "--directive", "S", "--golden"]
    if build:
        argv += ["--build", build]
    code = main([*argv, *rest])
    return code, capsys.readouterr().out.splitlines()


ALPHA_BRAVO = [entry(1, "Alphatitle"), entry(2, "Bravotitle")]


# --- (1) bullet termination ------------------------------------------------------------------


def test_4_6_1_a_bullet_ends_at_a_heading_and_an_indented_hash_digits_line_does_not_end_it():
    text = (
        "1. **M1 - Alphatitle (Covers Contract §4.1).** has `alpha_value`\n"
        "    #142 — NOT a stub `beta_value`\n"
        "## Heading\n"
        "`gamma_value`\n"
        "2. **M2 - Bravotitle (Covers Contract §4.2).** has `delta_value`\n"
    )
    bodies = bullet_bodies(text)
    assert sorted(bodies) == [1, 2]
    assert harvest_values(bodies[1]) == ["alpha_value", "beta_value"]
    assert "gamma_value" not in bodies[1] and "gamma_value" not in bodies[2]
    assert harvest_values(bodies[2]) == ["delta_value"]


def test_4_6_1_a_column_zero_bold_bracket_line_also_ends_a_bullet():
    text = (
        "1. **M1 - Alphatitle (Covers Contract §4.1).** has `alpha_value`\n"
        "**[Section]** `after_value`\n"
    )
    assert harvest_values(bullet_bodies(text)[1]) == ["alpha_value"]


# --- (2) what is not a value -----------------------------------------------------------------


def test_4_6_2_test_names_section_references_annotations_and_short_spans_are_not_values():
    body = (
        "Has `real_value`, `test_reads_alpha`, `TestAlpha::test_reads`, `TestAlpha`, `§4.6 (1)`, "
        "`@produces: X/y`, `@incident: foo`, `ab` and `x`."
    )
    assert harvest_values(body) == ["real_value"]


# --- (3) isolation and missing accounting ----------------------------------------------------


def test_4_6_3_a_value_only_in_another_milestone_is_missing_and_the_offset_is_inferred():
    entries = [
        entry(3, "Alphatitle", "`alpha_one` `alpha_two` `alpha_three` `alpha_four`"),
        entry(4, "Bravotitle", "`bravo_value`"),
    ]
    files = {
        1: "Alphatitle alpha_one alpha_two alpha_three",
        2: "Bravotitle bravo_value alpha_four",
    }
    report = report_of(entries, files)
    assert report.offset == 2
    first, second = report.milestones
    assert first.file == 1 and second.file == 2
    assert first.missing == ["alpha_four"]
    assert first.carry == 0.75
    assert first not in report.weak
    assert second.missing == [] and second.carry == 1.0


# --- (4) whitespace --------------------------------------------------------------------------


def test_4_6_4_whitespace_differences_do_not_drop_a_value():
    m = one("Calls `messages = build(x)`.", "messages   =\n    build(x)\n")
    assert m.missing == [] and m.carry == 1.0


# --- (5), (6) the CLI's weak report and exit -------------------------------------------------


def test_4_6_5_the_cli_prints_a_weak_bullet_and_its_missing_values_and_exits_2(tmp_path, capsys):
    g = golden(entry(1, "Alphatitle", "`alpha_value` `beta_value`"))
    root = make_root(tmp_path, g, {1: "Alphatitle alpha_value"})
    code, lines = run_golden(root, capsys)
    assert code == 2
    assert "M1 → file 1: 50% of 2  WEAK" in lines
    assert "        missing: beta_value" in lines
    assert not any("alpha_value" in line for line in lines)


def test_4_6_6_the_cli_exits_0_when_every_bullet_carries(tmp_path, capsys):
    g = golden(entry(1, "Alphatitle", "`alpha_value`"))
    root = make_root(tmp_path, g, {1: "Alphatitle alpha_value"})
    code, lines = run_golden(root, capsys)
    assert code == 0
    assert lines == [
        "S: golden carry 100% pooled over 1 value(s) in 1 bullet(s)",
        "M1 → file 1: 100% of 1  ok",
    ]


# --- (7) wrapped spans -----------------------------------------------------------------------


def test_4_6_7_a_wrapped_span_is_harvested_whole_joined_by_one_space_and_prose_after_is_not():
    body = "Calls `messages =\n      build(x)` then trailing_prose words."
    values = harvest_values(body)
    assert values == ["messages = build(x)"]
    assert "trailing_prose" not in " ".join(values)


# --- (8) typed signatures --------------------------------------------------------------------

SIG = "`fetch(url: str, limit=None) -> Reply`"


def test_4_6_8_a_typed_signature_carries_its_shorthand():
    m = one(SIG, "fetch(url, limit=None) takes a str and returns a Reply\n")
    assert m.missing == []


def test_4_6_8_a_shorthand_missing_an_argument_does_not_carry():
    m = one(SIG, "fetch(url) takes a str and returns a Reply\n")
    assert m.missing == ["fetch(url: str, limit=None) -> Reply"]


def test_4_6_8_a_default_value_carries_only_where_the_line_holds_the_default_too():
    m = one(SIG, "fetch(url, limit=5) takes a str and returns a Reply\n")
    assert m.missing == ["fetch(url: str, limit=None) -> Reply"]


def test_4_6_8_the_shorthand_is_read_on_one_line_not_across_lines():
    m = one(SIG, "fetch(url, limit)\nNone str\nReply\n")
    assert m.missing == ["fetch(url: str, limit=None) -> Reply"]


OPEN_AT = '`open_at(p: os.PathLike, mode="rb") -> IO`'


def test_4_6_8_open_at_carries_where_the_line_holds_every_identifier_and_the_return_type():
    m = one(OPEN_AT, 'open_at(p, os.PathLike, mode, rb) IO\n')
    assert m.missing == []


def test_4_6_8_open_at_does_not_carry_where_the_line_holds_os_path():
    m = one(OPEN_AT, 'open_at(p: os.Path, mode="rb") -> IO\n')
    assert m.missing == ['open_at(p: os.PathLike, mode="rb") -> IO']


def test_4_6_8_open_at_does_not_carry_where_the_line_holds_mode_r():
    m = one(OPEN_AT, "open_at(p: os.PathLike, mode='r') -> IO\n")
    assert m.missing == ['open_at(p: os.PathLike, mode="rb") -> IO']


def test_4_6_8_a_number_among_the_arguments_is_no_identifier():
    assert one("`fetch(url, limit=5)`", "fetch(url, limit) takes two\n").missing == []
    assert one("`fetch(url, limit=5)`", "fetch(url) takes one\n").missing == ["fetch(url, limit=5)"]


def test_4_6_8_a_dotted_name_among_the_arguments_is_each_of_its_identifiers():
    m = one("`open_at(p: os.PathLike)`", "open_at(p) takes a PathLike, from the os module\n")
    assert m.missing == []


# --- (9) the wrap window ---------------------------------------------------------------------


def test_4_6_9a_a_stray_backtick_shifts_the_pairing_of_no_later_line():
    body = "stray ` here\n`kept_value` and `other_value`\n`third_value` end"
    assert harvest_values(body) == ["kept_value", "other_value", "third_value"]


def test_4_6_9a_the_very_next_line_is_included_when_it_holds_the_spans():
    assert harvest_values("stray ` here\n`kept_value` and `other_value`") == [
        "kept_value",
        "other_value",
    ]


def test_4_6_9b_a_span_closed_two_lines_after_its_opener_is_harvested_whole():
    body = "opens `wide_value\nmiddle\ncloses here` after"
    assert harvest_values(body) == ["wide_value middle closes here"]


def test_4_6_9c_a_span_closed_three_lines_after_its_opener_is_not_harvested():
    body = "opens `wide_value\nmiddle one\nmiddle two\ncloses here` after"
    assert harvest_values(body) == []


# --- (10) the threshold ----------------------------------------------------------------------

FIVE = "`value_one` `value_two` `value_three` `value_four` `value_five`"
THREE_OF_FIVE = "Alphatitle value_one value_two value_three"


def test_4_6_10_the_default_threshold_marks_a_carry_of_0_6_weak(tmp_path, capsys):
    root = make_root(tmp_path, golden(entry(1, "Alphatitle", FIVE)), {1: THREE_OF_FIVE})
    code, lines = run_golden(root, capsys)
    assert code == 2
    assert "M1 → file 1: 60% of 5  WEAK" in lines


def test_4_6_10_the_default_is_0_7_in_the_report_and_an_override_replaces_it(tmp_path):
    root = make_root(tmp_path, golden(entry(1, "Alphatitle", FIVE)), {1: THREE_OF_FIVE})
    directives, milestones = root / ".ai" / "_directives", root / "data" / "B" / ".ai" / "milestones"
    default = load_and_score(directives_dir=directives, stem="S", milestones_dir=milestones)
    assert default.weak_threshold == 0.7 and len(default.weak) == 1
    lowered = load_and_score(
        directives_dir=directives, stem="S", milestones_dir=milestones, threshold=0.5
    )
    assert lowered.weak_threshold == 0.5 and lowered.weak == []


def test_4_6_10_a_threshold_of_0_5_marks_it_ok_and_exits_0(tmp_path, capsys):
    root = make_root(tmp_path, golden(entry(1, "Alphatitle", FIVE)), {1: THREE_OF_FIVE})
    code, lines = run_golden(root, capsys, "--threshold", "0.5")
    assert code == 0
    assert "M1 → file 1: 60% of 5  ok" in lines


# --- (11) no record --------------------------------------------------------------------------


def test_4_6_11_golden_writes_no_record_in_the_root_or_a_satellite(tmp_path, capsys):
    root = make_root(
        tmp_path, golden(entry(1, "Alphatitle", "`alpha_value` `beta_value`")),
        {1: "Alphatitle alpha_value"},
    )
    satellite = tmp_path / "satellite"
    satellite.mkdir()
    (root / "data" / "B" / ".ai" / "source_root").write_text(f"{satellite}\n", encoding="utf-8")
    code, lines = run_golden(root, capsys)
    assert code == 2
    assert not any("recorded:" in line for line in lines)
    assert not (root / ".ai" / "reports").exists()
    assert not (satellite / ".ai" / "reports").exists()


def test_4_6_11_with_findings_and_without_no_file_appears(tmp_path, capsys):
    root = make_root(tmp_path, golden(entry(1, "Alphatitle", "`alpha_value`")), {1: "Alphatitle"})
    code, lines = run_golden(root, capsys)
    assert code == 2 and any("WEAK" in line for line in lines)
    assert not (root / ".ai" / "reports").exists()
    milestone = root / "data" / "B" / ".ai" / "milestones" / "MILESTONE_1.md"
    milestone.write_text("Alphatitle alpha_value", encoding="utf-8")
    code, lines = run_golden(root, capsys)
    assert code == 0
    assert not (root / ".ai" / "reports").exists()
    assert not any("recorded:" in line for line in lines)


# --- (12) the Tests clause -------------------------------------------------------------------

CLAUSE_TWO = "Reads `alpha_value`. Tests (one per case): `case_one`, `case_two`."


def test_4_6_12a_a_value_the_spec_restates_but_the_list_lacks_is_in_tests_missing():
    milestone = (
        "alpha_value case_one case_two\n"
        "### Milestone 1: Alpha Tests Reader\n"
        "The reader restates case_one and case_two here.\n"
        "### Specification: Reader Unit Tests\n"
        "- test_reads_alpha\n"
        "### Verification\n"
        "- case_two holds\n"
    )
    m = one(CLAUSE_TWO, milestone)
    assert m.missing == []
    assert m.tests_missing == ["case_one"]
    assert m.tests_carry == 0.5


def test_4_6_12a_a_milestone_heading_opens_no_test_list():
    assert milestone_test_list("### Milestone 1: Alpha Tests Reader\ntext\n") == ""
    assert milestone_test_list("#### Milestone 2: Testing\ntext\n") == ""


def test_4_6_12a_a_value_in_the_verification_block_after_the_list_counts():
    milestone = "alpha_value case_one case_two\n### Testing\n- case_one\n### Verification\n- case_two\n"
    m = one(CLAUSE_TWO, milestone)
    assert m.tests_missing == [] and m.tests_carry == 1.0


def test_4_6_12b_a_milestone_with_no_test_list_has_tests_carry_0_and_is_dropped_not_weak():
    report = report_of(
        [entry(1, "Alphatitle", "Reads `alpha_value`. Tests (one per case): `case_one`.")],
        {1: "Alphatitle alpha_value case_one\n"},
    )
    m = report.milestones[0]
    assert m.tests_carry == 0.0 and m.tests_missing == ["case_one"]
    assert report.tests_dropped == [m] and report.weak == []


@pytest.mark.parametrize(
    "heading",
    [
        "**Acceptance Criteria:**",
        "### Acceptance Criteria:",
        "### Specification: Automated Test Suite",
        "### Testing",
    ],
)
def test_4_6_12c_each_of_these_headings_opens_the_test_list(heading):
    m = one(
        "Reads `alpha_value`. Tests (one per case): `case_one`.",
        f"alpha_value\n{heading}\n- case_one\n",
    )
    assert m.tests_missing == [] and m.tests_carry == 1.0


def test_4_6_12c_without_a_heading_the_same_value_is_missing_from_the_list():
    m = one(
        "Reads `alpha_value`. Tests (one per case): `case_one`.",
        "alpha_value\n- case_one\n",
    )
    assert m.tests_missing == ["case_one"]


def test_4_6_12d_a_bullet_with_no_tests_clause_has_tests_carry_none():
    m = one("Reads `alpha_value`.", "alpha_value\n")
    assert m.tests_carry is None and m.test_values == [] and m.tests_missing == []


def test_4_6_12e_the_cli_prints_the_tests_line_and_the_missing_test_value(tmp_path, capsys):
    body = "Reads `alpha_value`. Tests (one per case): `case_one`, `case_two`, `case_three`."
    milestone = "Alphatitle alpha_value case_one case_two case_three\n### Testing\n- case_one\n"
    root = make_root(tmp_path, golden(entry(1, "Alphatitle", body)), {1: milestone})
    code, lines = run_golden(root, capsys)
    assert code == 2
    assert "M1 → file 1: 100% of 4  ok" in lines
    assert "      tests: 33% of 3  DROPPED" in lines
    assert "        not in the test list: case_two" in lines
    assert "        not in the test list: case_three" in lines
    assert lines[-1] == (
        "golden carry FINDINGS — 0 weak, 1 tests dropped, 0 unrouted, 0 pointer-only, 0 unscored."
    )


def test_4_6_12f_five_values_dropping_m2_print_80_percent_without_all(tmp_path, capsys):
    body = (
        "Tests (one per case): `case_one`, `case_two`, `case_three`, `case_four`, `M2`."
    )
    milestone = (
        "Alphatitle case_one case_two case_three case_four M2\n"
        "### Testing\n- case_one case_two case_three case_four\n"
    )
    root = make_root(tmp_path, golden(entry(1, "Alphatitle", body)), {1: milestone})
    report = score("S", golden(entry(1, "Alphatitle", body)), {1: milestone})
    m = report.milestones[0]
    assert m.tests_carry == 0.8 and m.tests_missing == ["M2"] and report.tests_dropped == [m]
    code, lines = run_golden(root, capsys)
    assert code == 2
    assert "      tests: 80% of 5  DROPPED" in lines
    assert "        not in the test list: M2" in lines


def test_4_6_12g_a_two_character_span_is_a_test_value_and_a_one_character_span_is_neither():
    m = one("Reads `alpha_value`. Tests (one per case): `ab`, `x`, `case_one`.", "alpha_value\n")
    assert m.test_values == ["ab", "case_one"]
    assert "ab" not in m.values and "x" not in m.values
    assert m.values == ["alpha_value", "case_one"]
    assert harvest_values("`ab` `x` `abc`") == ["abc"]
    assert harvest_values("`ab` `x` `abc`", min_len=2) == ["ab", "abc"]


def test_4_6_12h_a_tests_whose_paren_follows_a_line_break_opens_the_clause():
    clause = golden_carry.tests_clause("Reads `alpha_value`. Tests\n   (one per case): `case_one`")
    assert clause is not None and clause.startswith("Tests\n")
    assert harvest_values(clause, min_len=2) == ["case_one"]


def test_4_6_12h_a_prose_tests_are_opens_the_clause():
    clause = golden_carry.tests_clause("Reads `alpha_value`. The Tests are `case_one`.")
    assert clause is not None and clause.startswith("Tests are")
    assert harvest_values(clause, min_len=2) == ["case_one"]


def test_4_6_12h_no_opener_no_clause():
    assert golden_carry.tests_clause("Reads `alpha_value`. A Tests mention without a paren.") is None


def test_4_6_12i_a_unit_and_property_verification_heading_opens_the_test_list():
    text = "head\n### Specification: Unit and Property Verification\n- case_one\n"
    assert milestone_test_list(text) == (
        "### Specification: Unit and Property Verification\n- case_one\n"
    )
    m = one(
        "Reads `alpha_value`. Tests (one per case): `case_one`.",
        "alpha_value\n### Specification: Unit and Property Verification\n- case_one\n",
    )
    assert m.tests_missing == []


def test_4_6_12j_required_tests_colon_opens_the_clause_at_the_colon():
    body = "Reads things. REQUIRED tests: (2) `feed_value`"
    clause = golden_carry.tests_clause(body)
    assert clause == "REQUIRED tests: (2) `feed_value`"
    assert harvest_values(clause, min_len=2) == ["feed_value"]
    m = one(body, "alpha\n")
    assert m.test_values == ["feed_value"]


def test_4_6_12k_a_quoted_tests_span_does_not_open_the_clause():
    body = (
        "Quotes `Tests (one test per case)` here.\n"
        "   Tests (one test per case): `feed_value`"
    )
    clause = golden_carry.tests_clause(body)
    assert clause == "Tests (one test per case): `feed_value`"
    m = one(body, "### Testing\nfeed_value\n")
    assert m.test_values == ["feed_value"] and m.tests_missing == []


def test_4_6_12k_a_span_wrapped_from_the_line_before_leaves_the_real_opener_outside():
    body = (
        "Sets `project_dir =\n"
        "   root / name`; Tests (one test per case): `feed_value`"
    )
    clause = golden_carry.tests_clause(body)
    assert clause == "Tests (one test per case): `feed_value`"
    m = one(body, "### Testing\nfeed_value\n")
    assert m.test_values == ["feed_value"]
    assert "project_dir = root / name" in m.values


def test_clause_test_names_extracts_only_test_identifiers():
    clause = "Tests (one per case): `test_reads_alpha`, `TestAlpha::test_x`, `case_one`"
    assert clause_test_names(clause) == ["test_reads_alpha", "TestAlpha::test_x"]


# --- (13) the import boundary ----------------------------------------------------------------


def test_4_6_13_golden_carry_imports_anchors_and_no_other_delta_console_module():
    source = Path(golden_carry.__file__).read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "delta_console":
                imported.update(f"delta_console.{alias.name}" for alias in node.names)
            elif module.startswith("delta_console"):
                imported.add(module)
        elif isinstance(node, ast.Import):
            imported.update(a.name for a in node.names if a.name.startswith("delta_console"))
    assert imported == {"delta_console.anchors"}
    for banned in ("cli", "cycle", "harvest", "roles", "promotion", "replay", "workflows", "commands"):
        assert f"delta_console.{banned}" not in imported


# --- (14) §5.3 literal rendering -------------------------------------------------------------


def test_4_6_14_markup_in_missing_values_prints_as_given(tmp_path, capsys):
    body = "Needs `[bold]x[/bold]`, `[a-b]` and `[/app]`."
    root = make_root(tmp_path, golden(entry(1, "Alphatitle", body)), {1: "Alphatitle"})
    code, lines = run_golden(root, capsys)
    assert code == 2
    assert "        missing: [bold]x[/bold]" in lines
    assert "        missing: [a-b]" in lines
    assert "        missing: [/app]" in lines


def test_4_6_14_markup_in_a_test_value_and_a_pointer_line_prints_as_given(tmp_path, capsys):
    body = "Tests (one per case): `[/app]`."
    milestone = (
        "Alphatitle [/app]\n### Specification: Unit Tests\n- see [bold]x[/bold] only\n"
        "- Implement the required properties from Contract §7.1 [a-b]\n"
    )
    root = make_root(tmp_path, golden(entry(1, "Alphatitle", body)), {1: milestone})
    code, lines = run_golden(root, capsys)
    assert code == 2
    assert "        not in the test list: [/app]" in lines
    assert any(
        line.endswith("points at the contract: - Implement the required properties from "
                      "Contract §7.1 [a-b]")
        for line in lines
    )


# --- (15) the acceptance-criteria note -------------------------------------------------------

THREE = "Tests (one per case): `case_one`, `case_two`, `case_three`."
HEAD = "Alphatitle case_one case_two case_three\n"


def test_4_6_15a_values_only_in_the_criteria_beside_a_spec_are_ac_only(tmp_path, capsys):
    milestone = (
        HEAD + "### Specification: Reader Unit Tests\n- test_reads_alpha\n\n"
        "**Acceptance Criteria:**\n- case_one case_two case_three\n"
    )
    report = score("S", golden(entry(1, "Alphatitle", THREE)), {1: milestone})
    m = report.milestones[0]
    assert m.tests_ac_only == ["case_one", "case_two", "case_three"]
    assert m.tests_missing == [] and m.tests_carry == 1.0
    assert report.tests_ac_only == [m] and report.tests_dropped == []
    root = make_root(tmp_path, golden(entry(1, "Alphatitle", THREE)), {1: milestone})
    code, lines = run_golden(root, capsys)
    assert code == 0
    assert "      tests: 100% of 3  AC-ONLY" in lines
    assert "        only in the acceptance criteria: case_one" in lines
    assert (
        "note — 1 bullet(s) with Tests-clause values only in the acceptance criteria." in lines
    )
    assert not any("FINDINGS" in line for line in lines)


def test_4_6_15b_a_value_also_in_the_spec_or_the_verification_is_not_ac_only():
    milestone = (
        HEAD + "### Specification: Reader Unit Tests\n- covers case_two\n\n"
        "**Acceptance Criteria:**\n- case_one case_two case_three\n"
        "### Verification\n- case_three checked\n"
    )
    m = one(THREE, milestone)
    assert m.tests_ac_only == ["case_one"]
    assert m.tests_missing == []


def test_4_6_15c_an_acceptance_block_ends_at_the_next_bold_label():
    milestone = (
        HEAD + "### Specification: Reader Unit Tests\n- test_reads_alpha\n\n"
        "**Acceptance Criteria:**\n- nothing named here\n\n"
        "**Tests (one test per case):**\n- case_one case_two case_three\n"
    )
    m = one(THREE, milestone)
    assert m.tests_ac_only == [] and m.tests_missing == [] and m.tests_carry == 1.0
    parts = split_test_list(milestone_test_list(milestone))
    assert parts.spec != "" and "case_one" in parts.spec and "case_one" not in parts.acceptance


def test_4_6_15d_a_list_of_only_criteria_and_verification_has_no_ac_only_value():
    milestone = (
        "Alphatitle case_one case_two\n### Acceptance Criteria:\n- case_one\n"
        "### Verification:\n- case_two\n"
    )
    parts = split_test_list(milestone_test_list(milestone))
    assert parts.spec == ""
    m = one("Tests (one per case): `case_one`, `case_two`.", milestone)
    assert m.tests_ac_only == [] and m.tests_carry == 1.0


def test_4_6_15e_a_missing_value_beside_an_ac_only_one_populates_both(tmp_path, capsys):
    milestone = (
        "Alphatitle case_one case_two case_three\n"
        "### Specification: Reader Unit Tests\n- covers case_two\n\n"
        "**Acceptance Criteria:**\n- case_one\n"
    )
    root = make_root(tmp_path, golden(entry(1, "Alphatitle", THREE)), {1: milestone})
    m = score("S", golden(entry(1, "Alphatitle", THREE)), {1: milestone}).milestones[0]
    assert m.tests_missing == ["case_three"] and m.tests_ac_only == ["case_one"]
    code, lines = run_golden(root, capsys)
    assert code == 2
    dropped = lines.index("      tests: 67% of 3  DROPPED")
    assert lines[dropped + 1] == "        not in the test list: case_three"
    assert lines[dropped + 2] == "        only in the acceptance criteria: case_one"


def test_4_6_15f_one_ac_only_value_with_none_missing_is_a_note_not_a_finding():
    milestone = (
        "Alphatitle case_one case_two case_three\n"
        "### Specification: Reader Unit Tests\n- covers case_two and case_three\n\n"
        "**Acceptance Criteria:**\n- case_one\n"
    )
    report = score("S", golden(entry(1, "Alphatitle", THREE)), {1: milestone})
    m = report.milestones[0]
    assert m.tests_missing == [] and m.tests_ac_only == ["case_one"]
    assert report.tests_ac_only == [m] and report.tests_dropped == []
    assert not report.has_findings


# --- (16) the contract pointer ---------------------------------------------------------------

NAMES_ONLY = "Reads `alpha_value`. Tests (one per case): `test_reads_alpha`."


@pytest.mark.parametrize("pointer", [POINTER_ITEMS, POINTER_ALL])
def test_4_6_16a_a_contract_pointer_without_a_clause_value_is_a_finding(tmp_path, capsys, pointer):
    milestone = f"Alphatitle alpha_value\n### Specification: Reader Unit Tests\n{pointer}\n"
    root = make_root(tmp_path, golden(entry(1, "Alphatitle", NAMES_ONLY)), {1: milestone})
    m = score("S", golden(entry(1, "Alphatitle", NAMES_ONLY)), {1: milestone}).milestones[0]
    assert m.tests_pointer == pointer
    code, lines = run_golden(root, capsys)
    assert code == 2
    assert f"      tests: POINTER — the test spec points at the contract: {pointer}" in lines
    assert lines[-1] == (
        "golden carry FINDINGS — 0 weak, 0 tests dropped, 0 unrouted, 1 pointer-only, 0 unscored."
    )


def test_4_6_16b_the_same_pointer_beside_a_clause_value_is_none():
    milestone = (
        f"alpha_value case_one\n### Specification: Reader Unit Tests\n{POINTER_ALL}\n- case_one\n"
    )
    m = one("Tests (one per case): `case_one`.", milestone)
    assert m.tests_pointer is None


# --- (17) the unscored clause ----------------------------------------------------------------


def test_4_6_17_a_clause_naming_no_value_and_no_test_is_unscored(tmp_path, capsys):
    body = "REQUIRED tests (2)–(4)."
    root = make_root(tmp_path, golden(entry(1, "Alphatitle", body)), {1: "Alphatitle"})
    m = one(body, "")
    assert m.tests_unscored is True
    code, lines = run_golden(root, capsys)
    assert code == 2
    at = lines.index("M1 → file 1: — of 0  ok")
    assert lines[at + 1] == "      tests: UNSCORED — the Tests clause names no value and no test"
    assert lines[-1] == (
        "golden carry FINDINGS — 0 weak, 0 tests dropped, 0 unrouted, 0 pointer-only, 1 unscored."
    )


def test_4_6_17_a_clause_naming_only_a_test_is_not_unscored_nor_is_a_bullet_with_no_clause():
    assert one("Tests (one per case): `test_reads_alpha`.", "").tests_unscored is False
    assert one("Reads `alpha_value`.", "alpha_value").tests_unscored is False


# --- (18) equal backtick runs ----------------------------------------------------------------


def test_4_6_18_a_run_of_backticks_closes_only_at_an_equal_run():
    line = "pins `` `+x` `` and `[[rule]]` here"
    assert harvest_values(line) == ["`+x`", "[[rule]]"]


# --- (19) the carried section ----------------------------------------------------------------

CARRIED_BODY = (
    "Keeps `kept_value` and `lost_value`. Tests (one per case): `case_one`, `case_two`."
)
CARRIED_FILE = (
    "Alphatitle kept_value\n### Testing\n- case_one\n\n"
    f"{CARRY_HEADING}\nlost_value\n### Testing\n- case_two\n"
)


def test_4_6_19_the_carried_section_is_read_apart_from_the_synthesized_part():
    report = score("S", golden(entry(1, "Alphatitle", CARRIED_BODY)), {1: CARRIED_FILE})
    m = report.milestones[0]
    assert m.values == ["kept_value", "lost_value", "case_one", "case_two"]
    assert m.missing == ["lost_value", "case_two"] and m.in_carried == ["lost_value", "case_two"]
    assert m.carry == 0.5 and m.delivered == 1.0 and report.delivered == 1.0
    assert m.tests_missing == ["case_two"] and m.tests_in_carried == ["case_two"]
    assert m.has_carried is True and report.carried_files == 1
    assert report.weak == [m] and report.tests_dropped == [m]


def test_4_6_19_the_count_is_this_directives_milestones_never_every_file():
    other = f"Another directive's\n\n{CARRY_HEADING}\nlost_value\n"
    report = score(
        "S", golden(entry(1, "Alphatitle", CARRIED_BODY)), {1: CARRIED_FILE, 2: other, 3: other}
    )
    assert report.carried_files == 1 and report.delivered == 1.0


def test_4_6_19_the_cli_prints_the_delivered_line_and_the_markers(tmp_path, capsys):
    root = make_root(tmp_path, golden(entry(1, "Alphatitle", CARRIED_BODY)), {1: CARRIED_FILE})
    code, lines = run_golden(root, capsys)
    assert code == 2
    assert "S: delivered carry 100% with the carried section of 1 milestone file(s)" in lines
    assert "        missing: lost_value  (in the carried section)" in lines
    assert "        not in the test list: case_two  (in the carried section)" in lines
    assert lines[-1].startswith("golden carry FINDINGS — 1 weak, 1 tests dropped")


def test_4_6_19_a_test_list_opened_only_below_the_heading_is_no_test_list():
    body = "Tests (one per case): `case_one`, `case_two`."
    m = one(body, f"\n{CARRY_HEADING}\n### Testing\n- case_one case_two\n")
    assert m.tests_carry == 0.0
    assert m.tests_missing == ["case_one", "case_two"]
    assert m.tests_in_carried == ["case_one", "case_two"]


def test_4_6_19_a_draft_heading_splits_nothing():
    draft = CARRIED_FILE.replace(CARRY_HEADING, CARRY_HEADING + " (draft)")
    report = score("S", golden(entry(1, "Alphatitle", CARRIED_BODY)), {1: draft})
    assert report.carried_files == 0 and report.milestones[0].has_carried is False


def test_4_6_19_the_offset_is_read_above_the_heading():
    text = golden(entry(1, "Alphatoken", "Holds `alpha_value`."))
    files = {1: f"x\n\n{CARRY_HEADING}\nAlphatoken\n", 2: "Alphatoken alpha_value"}
    report = score("S", text, files)
    assert report.offset == -1
    assert report.milestones[0].file == 2 and report.milestones[0].missing == []


def test_4_6_19_without_a_carried_section_delivered_equals_carry_and_an_unscored_one_is_none():
    entries = [
        entry(1, "Alphatitle", "Has `kept_value` `lost_value`."),
        entry(2, "Bravotitle", "Plain prose, nothing prescribed."),
    ]
    report = report_of(entries, {1: "Alphatitle kept_value", 2: "Bravotitle"})
    first, second = report.milestones
    assert first.carry == 0.5 and first.delivered == 0.5
    assert second.carry is None and second.delivered is None
    assert report.delivered is None and report.carried_files == 0


# --- (20) the output with no carried section -------------------------------------------------


def test_4_6_20_without_a_carried_section_the_whole_output_is_exactly_this(tmp_path, capsys):
    body = "Has `alpha_value` `beta_value`. Tests (one per case): `case_one`."
    root = make_root(tmp_path, golden(entry(1, "Alphatitle", body)), {1: "Alphatitle alpha_value"})
    code, lines = run_golden(root, capsys)
    assert code == 2
    assert lines == [
        "S: golden carry 33% pooled over 3 value(s) in 1 bullet(s)",
        "M1 → file 1: 33% of 3  WEAK",
        "        missing: beta_value",
        "        missing: case_one",
        "      tests: 0% of 1  DROPPED",
        "        not in the test list: case_one",
        "golden carry FINDINGS — 1 weak, 1 tests dropped, 0 unrouted, 0 pointer-only, 0 unscored.",
    ]


# --- (21) the `*Carry:*` line ----------------------------------------------------------------


def test_4_6_21_a_carry_line_makes_a_clause_naming_no_value_not_unscored():
    carry = "Tests (one per case):\n   *Carry:* §4.1 (1)–(3)"
    assert one(carry, "").tests_unscored is False


def test_4_6_21_the_same_numbers_as_prose_are_unscored():
    assert one("Tests (one per case):\n   (1)–(3) as prose", "").tests_unscored is True


POINTER_CLAUSE = "Tests (one per case): `case_one`"
POINTER_FILE = (
    "Alphatitle case_one\n### Specification: Reader Unit Tests\n" + POINTER_ALL + "\n"
)


def test_4_6_21_a_carry_line_suppresses_the_pointer_beside_a_carried_section():
    body = POINTER_CLAUSE + "\n   *Carry:* §7.1 (1)"
    carried = POINTER_FILE + f"\n{CARRY_HEADING}\nmore\n"
    assert one(body, carried).tests_pointer is None


def test_4_6_21_a_carry_line_keeps_the_pointer_without_a_carried_section():
    body = POINTER_CLAUSE + "\n   *Carry:* §7.1 (1)"
    assert one(body, POINTER_FILE).tests_pointer == POINTER_ALL


def test_4_6_21_without_the_carry_line_the_pointer_stays_beside_a_carried_section():
    carried = POINTER_FILE + f"\n{CARRY_HEADING}\nmore\n"
    assert one(POINTER_CLAUSE, carried).tests_pointer == POINTER_ALL


# --- (22) the printed bullets ----------------------------------------------------------------


def test_4_6_22a_a_prose_bullet_is_not_printed(tmp_path, capsys):
    entries = [
        entry(1, "Alphatitle", "Has `alpha_value`."),
        entry(2, "Bravotitle", "Plain prose, no value."),
    ]
    root = make_root(
        tmp_path, golden(*entries), {1: "Alphatitle alpha_value", 2: "Bravotitle"}
    )
    code, lines = run_golden(root, capsys)
    assert code == 0
    assert lines == [
        "S: golden carry 100% pooled over 1 value(s) in 1 bullet(s)",
        "M1 → file 1: 100% of 1  ok",
    ]


def test_4_6_22b_a_bullet_whose_only_value_is_a_missing_two_character_test_value(tmp_path, capsys):
    entries = [
        entry(1, "Alphatitle", "Has `alpha_value`."),
        entry(2, "Bravotitle", "Tests (one per case): `ab`."),
    ]
    root = make_root(
        tmp_path, golden(*entries), {1: "Alphatitle alpha_value", 2: "Bravotitle"}
    )
    code, lines = run_golden(root, capsys)
    assert code == 2
    at = lines.index("M2 → file 2: — of 0  ok")
    assert lines[at + 1] == "      tests: 0% of 1  DROPPED"
    assert lines[at + 2] == "        not in the test list: ab"


# --- (23) the default directives directory ---------------------------------------------------


def test_4_6_23_the_default_directives_dir_is_under_the_framework_root(tmp_path, capsys):
    root = make_root(
        tmp_path, golden(entry(1, "Alphatitle", "Has `alpha_value`.")), {1: "Alphatitle alpha_value"}
    )
    assert not (root / "data" / "directives").exists()
    code, lines = run_golden(root, capsys)
    assert code == 0
    assert "M1 → file 1: 100% of 1  ok" in lines


def test_4_6_23_a_directives_dir_flag_overrides_the_default(tmp_path, capsys):
    root = make_root(
        tmp_path, golden(entry(1, "Alphatitle", "Has `alpha_value`.")), {1: "Alphatitle"}
    )
    other = tmp_path / "other"
    other.mkdir()
    (other / "S.golden.md").write_text(
        golden(entry(1, "Alphatitle", "Has nothing.")), encoding="utf-8"
    )
    code, lines = run_golden(root, capsys, "--directives-dir", str(other))
    assert code == 0 and lines == ["S: golden carry n/a pooled over 0 value(s) in 0 bullet(s)"]


# --- the loader, the unrouted bullet, and the data -------------------------------------------


def test_load_and_score_raises_for_a_missing_golden_or_directory(tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "m").mkdir()
    with pytest.raises(FileNotFoundError):
        load_and_score(directives_dir=tmp_path / "d", stem="S", milestones_dir=tmp_path / "m")
    (tmp_path / "d" / "S.golden.md").write_text(golden(entry(1, "Alphatitle")), encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        load_and_score(directives_dir=tmp_path / "d", stem="S", milestones_dir=tmp_path / "none")


def test_an_unrouted_bullet_has_file_none_and_is_a_finding(tmp_path, capsys):
    entries = [entry(1, "Alphatitle", "Has `alpha_value`."), entry(5, "Bravotitle", "Has `lone_value`.")]
    report = report_of(entries, {1: "Alphatitle alpha_value", 2: "Bravotitle"})
    lone = report.milestones[1]
    assert lone.file is None and lone.carry is None
    assert report.unrouted == [lone] and report.has_findings
    root = make_root(tmp_path, golden(*entries), {1: "Alphatitle alpha_value", 2: "Bravotitle"})
    code, lines = run_golden(root, capsys)
    assert code == 2
    assert "M5 → file —: — of 1  UNROUTED" in lines
    assert lines[-1].endswith("0 weak, 0 tests dropped, 1 unrouted, 0 pointer-only, 0 unscored.")


def test_all_prints_the_missing_values_of_a_bullet_that_is_not_weak(tmp_path, capsys):
    body = "Has `v_one` `v_two` `v_three` `v_four`."
    root = make_root(
        tmp_path, golden(entry(1, "Alphatitle", body)), {1: "Alphatitle v_one v_two v_three"}
    )
    _, lines = run_golden(root, capsys)
    assert "M1 → file 1: 75% of 4  ok" in lines and "        missing: v_four" not in lines
    _, lines = run_golden(root, capsys, "--all")
    assert "        missing: v_four" in lines


def test_the_data_shapes():
    assert ListParts("a", "b", "c") == ("a", "b", "c")
    m = MilestoneCarry(ordinal=1, file=None, title="t", values=[], missing=[], carry=None)
    other = MilestoneCarry(ordinal=2, file=None, title="t", values=[], missing=[], carry=None)
    m.test_values.append("x")
    assert other.test_values == [] and m.tests_carry is None and m.delivered is None
    report = GoldenCarryReport(stem="S", offset=0, milestones=[m])
    assert report.weak_threshold == 0.7 and report.carry is None and report.scored == []
