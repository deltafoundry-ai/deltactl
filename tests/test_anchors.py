"""§4.5 prescription carry: harvesting, coverage routing, offset alignment, grading and records.

Pure functions over in-memory text and `tmp_path` files: nothing here reaches a subprocess.
"""

import ast
import inspect
import json
import re
from pathlib import Path

import pytest

from delta_console.anchors import (
    CARRY_HEADING,
    VERDICTS,
    Anchor,
    AnchorReport,
    CoverageMap,
    Prescription,
    build_report,
    collect_prescriptions,
    harvest_anchors,
    load_and_report,
    parse_coverage_map,
    record_path,
    resolve_offset,
    split_carried,
    write_record,
)

GOLDEN = """**Global sections:** §9

1. **M1 - Alpha milestone (Covers Contract §4.1).**
2. **M2 - Second milestone (Covers Contract §4.2).**
"""

CONTRACT = """## 4.1 First
The pair is `alpha_name` then `beta_name`. @produces: X/first

## 4.2 Second
The call is `gamma_name`. @produces: X/second
"""


def grade(contract, golden=GOLDEN, milestones=None) -> AnchorReport:
    if milestones is None:
        milestones = {1: "milestone alpha_name beta_name", 2: "milestone gamma_name"}
    return build_report(
        stem="S", contract_text=contract, golden_text=golden, milestones=milestones
    )


def by_tag(report: AnchorReport) -> dict[str, Prescription]:
    return {p.tag: p for p in report.prescriptions}


# ---- (1) harvesting ---------------------------------------------------------------------------


def test_1_a_quoted_message_splits_at_its_interpolation():
    line = '`"could not read the file {path} because it is locked"`'
    assert harvest_anchors(line) == ["could not read the file", "because it is locked"]


def test_1_an_annotation_body_is_not_harvested():
    assert harvest_anchors("`kept_name` @produces: X/y `lost_name`") == ["kept_name"]
    assert harvest_anchors("`kept_name` @incident: `lost_name`") == ["kept_name"]


def test_1_words_inside_a_message_are_not_symbols():
    line = '`raise "the Framework build_step failed badly"`'
    assert harvest_anchors(line) == ["the Framework build_step failed badly"]


def test_1_a_bare_english_word_is_not_an_anchor():
    assert harvest_anchors("`amendment` `Amendment` `Refusal`") == []


def test_1_a_leading_underscore_name_and_an_all_caps_identifier_are_anchors():
    assert harvest_anchors("`_HERE` `WORKDIR`") == ["_HERE", "WORKDIR"]


def test_1_a_long_interpolation_body_yields_symbols_and_never_a_prose_fragment():
    assert harvest_anchors('`f"phase {p} took {type(raw).__name__} ok"`') == ["__name__"]


def test_1_a_name_after_a_call_dot_is_harvested():
    assert harvest_anchors("`Path(x).write_text(content)`") == ["write_text"]


def test_1_identifiers_starting_with_f_r_or_b_keep_those_letters():
    line = "`build_report(stem)` `framework.run_script` `record_path`"
    assert harvest_anchors(line) == ["build_report", "framework.run_script", "record_path"]


def test_1_a_double_backtick_span_is_harvested():
    line = '`` _TAG_RE = re.compile(r"@" r"produces:x") ``'
    assert harvest_anchors(line) == ["_TAG_RE", "re.compile"]


def test_1_the_text_between_two_interpolations_is_its_own_fragment():
    line = '`f"{a} stands between the two {b}"`'
    assert harvest_anchors(line) == ["stands between the two"]


def test_1_a_message_after_an_empty_string_literal_is_harvested():
    line = '`x == "" or x == "API Overloaded now"`'
    assert harvest_anchors(line) == ["API Overloaded now"]


def test_1_a_quote_pair_in_prose_mints_no_literal():
    line = 'it said "a long sentence of plain prose words" and the coder\'s note'
    assert harvest_anchors(line) == []


def test_1_an_inline_incident_cuts_only_its_own_line_in_the_block_above_a_tag():
    contract = (
        "## 4.1 S\n"
        "`first_name` @incident: X/old `lost_name`\n"
        "`second_name`\n"
        "@produces: X/y\n"
    )
    (prescription,) = collect_prescriptions(contract)
    assert [a.text for a in prescription.anchors] == ["first_name", "second_name"]


def test_1_the_block_above_stops_at_a_blank_line_a_heading_and_a_tagged_line():
    contract = (
        "`far_name`\n"
        "\n"
        "`near_name`\n"
        "@produces: X/a\n"
        "@produces: X/b\n"
        "`above_heading`\n"
        "## 4.1. Heading\n"
        "@produces: X/c\n"
    )
    found = collect_prescriptions(contract)
    assert [(p.tag, p.section, p.lineno, [a.text for a in p.anchors]) for p in found] == [
        ("X/a", "", 4, ["near_name"]),
        ("X/b", "", 5, []),
        ("X/c", "4.1", 8, []),
    ]


# ---- (2) coverage routing ---------------------------------------------------------------------


def plan(*covers: str, global_sections: str = "§9") -> str:
    entries = "\n".join(
        f"{n}. **M{n} - Entry (Covers Contract {text}).**" for n, text in enumerate(covers, 1)
    )
    return f"**Global sections:** {global_sections}\n\n{entries}\n"


@pytest.mark.parametrize("span", ["§4.1-4.3", "§4.1–4.3", "§4.1—4.3", "§4.1-§4.3"])
def test_2_a_range_routes_every_section_it_spans(span):
    cmap = parse_coverage_map(plan("§7", span))
    assert [cmap.route(s) for s in ("4.1", "4.2", "4.3", "4.4")] == [[2], [2], [2], []]


def test_2_a_range_that_cannot_expand_invents_no_section():
    cmap = parse_coverage_map(plan("§4.1-5.3"))
    assert cmap.per_milestone == {1: ["4.1", "5.3"]}
    assert cmap.route("4.2") == []


def test_2_covering_runs_both_ways():
    cmap = parse_coverage_map(plan("§4", "§5.1.1"))
    assert cmap.route("4.2.1") == [1]
    assert cmap.route("5.1") == [2]


def test_2_covering_is_by_whole_components():
    cmap = parse_coverage_map(plan("§4.1", "§4.10", global_sections="§5.2"))
    assert cmap.route("4.10") == [2]
    assert cmap.route("4.11") == []
    assert cmap.route("4.1.2") == [1]
    assert cmap.route("5.20") == []


def test_2_every_section_reference_in_the_coverage_text_counts():
    cmap = parse_coverage_map(plan("§4.3", "§4.5; revises §4.3's rule"))
    assert cmap.route("4.5") == [2]
    assert cmap.route("4.3") == [1, 2]


def test_2_a_later_global_sections_line_does_not_replace_the_first():
    golden = plan("§4.1", global_sections="§9") + "\nSee **Global sections:** §8 above.\n"
    assert parse_coverage_map(golden).globals == ["9"]


def test_2_a_global_section_routes_its_descendants_and_ancestors_to_every_file():
    cmap = parse_coverage_map(plan("§4.1", "§4.2", global_sections="§5.2"))
    assert cmap.route("5.2.1") == [1, 2]
    assert cmap.route("5") == [1, 2]


def test_2_a_wrapped_covers_clause_keeps_its_first_line_only():
    golden = "1. **M1 - Wrapped entry (Covers Contract §4.1 +\n   §4.2).**\n"
    cmap = parse_coverage_map(golden)
    assert cmap.per_milestone == {1: ["4.1"]}
    assert cmap.titles == {1: "Wrapped entry"}


def test_2_a_golden_without_plan_entries_raises():
    with pytest.raises(ValueError, match="no plan entries"):
        parse_coverage_map("**Global sections:** §9\n")


def test_2_an_unclosed_backtick_hides_no_later_entry():
    # Paired over the whole text, the stray tick would close on M3's opener and mask M2.
    golden = (
        "1. **M1 - First (Covers Contract §4.1).** A stray ` tick.\n"
        "2. **M2 - Second (Covers Contract §4.2).**\n"
        "3. **M3 - Third (Covers Contract §4.3).** A `quoted` word.\n"
    )
    assert sorted(parse_coverage_map(golden).per_milestone) == [1, 2, 3]


# ---- (3) offset resolution --------------------------------------------------------------------


def offset_of(titles: list[str], milestones: dict[int, str]) -> int:
    cmap = CoverageMap(
        globals=[],
        per_milestone={n: [] for n in range(1, len(titles) + 1)},
        offset=0,
        titles=dict(enumerate(titles, 1)),
    )
    return resolve_offset(cmap, milestones)


def test_3_a_golden_numbered_from_one_aligns_to_its_own_files():
    milestones = {1: "another", 2: "directive", 3: "Alphatoken", 4: "Betatoken"}
    assert offset_of(["Alphatoken", "Betatoken"], milestones) == -2


def test_3_a_tie_on_matched_titles_goes_to_the_files_with_more_tokens():
    titles = ["Alphabet `tokenone` `tokentwo`", "Zulu `tokenthree`"]
    milestones = {1: "tokenone", 2: "tokenone tokentwo tokenthree", 3: "tokenthree"}
    assert offset_of(titles, milestones) == -1


def test_3_a_token_counts_once_however_often_it_occurs():
    milestones = {1: "Alphaword " * 5, 2: "Alphaword Betaword"}
    assert offset_of(["Alphaword Betaword"], milestones) == -1


def test_3_a_tie_on_every_key_goes_to_the_greater_offset():
    assert offset_of(["Alphatoken"], {1: "Alphatoken", 2: "Alphatoken"}) == 0


def test_3_an_unalignable_corpus_raises():
    with pytest.raises(ValueError, match="cannot align golden ordinals"):
        offset_of(["Alphatoken"], {})


NINE = [f"Tokens{letter * 3}" for letter in "abcdefghi"]


def test_3_nine_routable_titles_align_at_four_matched():
    milestones = {n: NINE[n - 1] if n <= 4 else "none" for n in range(1, 10)}
    assert offset_of(NINE, milestones) == 0


def test_3_nine_routable_titles_do_not_align_at_three_matched():
    milestones = {n: NINE[n - 1] if n <= 3 else "none" for n in range(1, 10)}
    with pytest.raises(ValueError, match="cannot align"):
        offset_of(NINE, milestones)


def test_3_one_routable_title_matching_nothing_raises():
    with pytest.raises(ValueError, match="cannot align"):
        offset_of(["Alphatoken"], {1: "nothing"})


# ---- (4) weak ordering ------------------------------------------------------------------------


def test_4_removing_a_prescriptions_literals_makes_it_alone_weak():
    report = grade(CONTRACT, milestones={1: "milestone only", 2: "milestone gamma_name"})
    assert [p.tag for p in report.weak] == ["X/first"]
    assert by_tag(report)["X/second"].verdict == "CARRIED"
    assert report.has_findings


def test_4_weak_is_sorted_by_carry_then_line():
    contract = (
        "## 4.1 S\n"
        "`half_one` `half_two` @produces: X/half\n"
        "`zero_one` @produces: X/zero-a\n"
        "`zero_two` @produces: X/zero-b\n"
    )
    report = grade(contract, milestones={1: "milestone half_one", 2: "milestone"})
    assert [p.tag for p in report.weak] == ["X/zero-a", "X/zero-b", "X/half"]
    report.weak_threshold = 0.4
    assert [p.tag for p in report.weak] == ["X/zero-a", "X/zero-b"]


# ---- (5) distinctive anchors and verdicts -----------------------------------------------------


def test_5_an_anchor_on_two_tagged_lines_scores_for_neither():
    contract = "## 4.1 S\n`same_name` @produces: X/a\n`same_name` @produces: X/b\n"
    report = grade(contract)
    assert [(p.verdict, p.carry) for p in report.prescriptions] == [("SHARED", None)] * 2
    assert not any(a.distinctive for p in report.prescriptions for a in p.anchors)


def test_5_a_prescription_without_a_literal_is_prose():
    report = grade("## 4.1 S\nSay it plainly. @produces: X/a\n")
    assert report.prescriptions[0].verdict == "PROSE"
    assert report.mean_carry is None


def test_5_topic_presence_turns_dark_into_partial():
    contract = "## 4.1 S\n`absent_name` @produces: X/rate_limit\n"
    dark = grade(contract, milestones={1: "milestone RATE", 2: "milestone limit"})
    assert dark.prescriptions[0].verdict == "DARK"
    partial = grade(contract, milestones={1: "milestone RATE and Limit", 2: "milestone"})
    assert partial.prescriptions[0].verdict == "PARTIAL"
    assert partial.prescriptions[0].carry == 0.0


def test_5_the_whole_leaf_is_the_topic_not_its_last_dotted_segment():
    contract = "## 4.1 S\n`absent_name` @produces: X/LongName.contract\n"
    report = grade(contract, milestones={1: "milestone contract", 2: "milestone"})
    assert report.prescriptions[0].verdict == "DARK"


def test_5_two_tags_on_one_line_each_score_its_anchor():
    contract = "## 4.1 S\n`only_name` @produces: X/a @produces: X/b\n"
    report = grade(contract, milestones={1: "milestone only_name", 2: "milestone"})
    assert [(p.tag, p.verdict) for p in report.prescriptions] == [
        ("X/a", "CARRIED"),
        ("X/b", "CARRIED"),
    ]


def test_5_an_uncovered_section_keeps_prose_and_shared_and_has_no_finding():
    contract = (
        "## 7 Uncovered\n"
        "Say it. @produces: X/prose\n"
        "`same_name` @produces: X/a\n"
        "`same_name` @produces: X/b\n"
    )
    report = grade(contract)
    assert [p.verdict for p in report.prescriptions] == ["PROSE", "SHARED", "SHARED"]
    assert not report.has_findings


def test_5_verdicts_and_anchor_defaults():
    assert VERDICTS == ("CARRIED", "PARTIAL", "DARK", "SHARED", "PROSE", "UNROUTED")
    anchor = Anchor("name_x")
    assert (anchor.found, anchor.distinctive, anchor.carried) == (False, True, False)


# ---- (6) tag line syntax ----------------------------------------------------------------------


def test_6_a_quoted_regex_mints_no_tag():
    line = '`_TAG_RE = re.compile(r"@produces:\\s*([A-Za-z])")`'
    assert collect_prescriptions(line) == []


def test_6_a_tag_line_is_a_prescription_tagged_by_its_name():
    assert [p.tag for p in collect_prescriptions("@produces: X/y")] == ["X/y"]


def test_6_an_incident_line_is_no_prescription():
    assert collect_prescriptions("@incident: X/y `some_name`") == []


# ---- (8) scoring and serialization ------------------------------------------------------------


def test_8_scored_counts_routed_tags_alone():
    contract = "## 4.1 S\n`alpha_name` @produces: X/a\n## 7 U\n`lost_name` @produces: X/u\n"
    report = grade(contract)
    assert [p.verdict for p in report.prescriptions] == ["CARRIED", "UNROUTED"]
    assert report.mean_carry == 1.0
    assert report.has_findings


def test_8_an_unrouted_only_literal_records_a_null_mean_carry(tmp_path):
    report = grade("## 7 U\n`lost_name` @produces: X/u\n")
    path = tmp_path / "deep" / "er" / "S.json"
    write_record(report, path, "B")
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["mean_carry"] is None
    assert record["unrouted"] == ["X/u"]
    assert record["findings"] is True
    assert record["build"] == "B"
    assert record["directive"] == "S"
    assert record["milestone_count"] == 2
    assert record["counts"]["UNROUTED"] == 1
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", record["recorded_at"])


def test_8_load_and_report_takes_str_or_path_directories(tmp_path):
    directives, milestones = tmp_path / "d", tmp_path / "m"
    directives.mkdir()
    milestones.mkdir()
    (directives / "S.contract.md").write_text(CONTRACT, encoding="utf-8")
    (directives / "S.golden.md").write_text(GOLDEN, encoding="utf-8")
    (milestones / "MILESTONE_1.md").write_text("milestone alpha_name", encoding="utf-8")
    (milestones / "MILESTONE_2.md").write_text("milestone gamma_name", encoding="utf-8")
    (milestones / "MILESTONE_PLAN_S.md").write_text("beta_name", encoding="utf-8")

    from_str = load_and_report(directives_dir=str(directives), stem="S", milestones_dir=str(milestones))
    from_path = load_and_report(directives_dir=directives, stem="S", milestones_dir=milestones)

    assert from_str == from_path
    assert from_str.milestone_count == 2
    assert by_tag(from_str)["X/first"].carry == 0.5


@pytest.mark.parametrize("absent", ["S.contract.md", "S.golden.md", "MILESTONE_1.md"])
def test_8_a_missing_input_raises(tmp_path, absent):
    for name, text in (("S.contract.md", CONTRACT), ("S.golden.md", GOLDEN), ("MILESTONE_1.md", "x")):
        if name != absent:
            (tmp_path / name).write_text(text, encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="missing sidecar: "):
        load_and_report(directives_dir=tmp_path, stem="S", milestones_dir=tmp_path)


def test_record_path_is_under_the_roots_anchor_reports():
    expected = Path("/r/.ai/reports/anchors/B/S.json")
    assert record_path("/r", "B", "S") == expected
    assert record_path(Path("/r"), "B", "S") == expected


# ---- (10) import isolation --------------------------------------------------------------------


def test_10_anchors_imports_no_delta_console_module():
    tree = ast.parse(Path(inspect.getsourcefile(build_report)).read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            names.append(node.module)
            names.extend(alias.name for alias in node.names)
    assert "re" in names
    parts = {part for name in names for part in name.split(".")}
    for forbidden in ("delta_console", "promotion", "replay", "golden_carry"):
        assert forbidden not in parts


# ---- (15) the carried section -----------------------------------------------------------------


def carried_corpus(heading: str = CARRY_HEADING) -> dict[int, str]:
    return {1: f"milestone alpha_name\n\n{heading}\n\nbeta_name\n", 2: "milestone gamma_name"}


def test_15_the_carried_section_is_scored_apart():
    report = grade(CONTRACT, milestones=carried_corpus())
    first = by_tag(report)["X/first"]
    assert (first.carry, first.delivered) == (0.5, 1.0)
    beta = first.anchors[1]
    assert (beta.text, beta.found, beta.carried) == ("beta_name", False, True)
    assert [p.tag for p in report.weak] == ["X/first"]
    assert report.has_findings
    assert (report.carried_files, report.mean_carry, report.mean_delivered) == (1, 0.75, 1.0)


def test_15_a_draft_heading_splits_nothing():
    report = grade(CONTRACT, milestones=carried_corpus("## Carried from the directive (draft)"))
    assert report.carried_files == 0
    assert by_tag(report)["X/first"].carry == 1.0


def test_15_the_offset_is_read_above_the_heading():
    golden = "1. **M1 - Alphatoken (Covers Contract §4.1).**\n"
    milestones = {1: f"body\n{CARRY_HEADING}\nAlphatoken\n", 2: "Alphatoken"}
    assert grade(CONTRACT, golden, milestones).offset == -1


def test_split_carried_partitions_at_the_heading_line():
    assert split_carried(f"head\n{CARRY_HEADING}\ntail") == ("head", "tail")
    assert split_carried("head only") == ("head only", None)


# ---- (19) title tokens ------------------------------------------------------------------------


def test_19a_a_four_letter_word_is_no_token():
    assert offset_of(["Wordy Four"], {1: "Wordy", 2: "Wordy Four"}) == 0


def test_19b_a_span_of_three_is_no_token():
    assert offset_of(["Wordy `abc`"], {1: "Wordy", 2: "Wordy abc"}) == 0


def test_19b_a_span_of_four_is_a_token():
    assert offset_of(["Wordy `abcd`"], {1: "Wordy", 2: "Wordy abcd"}) == -1


def test_19c_tokens_match_case_as_written():
    assert offset_of(["Wordy"], {1: "wordy", 2: "Wordy"}) == -1


# ---- (20) code-masked coverage maps -----------------------------------------------------------


def test_20_a_coverage_map_quoted_in_code_is_no_map():
    golden = (
        "**Global sections:** §8\n"
        "1. **M1 - Quoting `(Covers Contract §4.9)` first (Covers Contract §4.1).**\n"
        "```\n"
        "**Global sections:** §9\n"
        "2. **M2 - Fenced (Covers Contract §4.8).**\n"
        "```\n"
        "3. **M3 - Third (Covers Contract §4.3).**\n"
    )
    cmap = parse_coverage_map(golden)
    assert cmap.globals == ["8"]
    assert cmap.per_milestone == {1: ["4.1"], 3: ["4.3"]}
    assert cmap.titles[1] == "Quoting `(Covers Contract §4.9)` first"
    assert cmap.route("4.8") == []
    assert cmap.route("4.9") == []
