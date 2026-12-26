"""Prescription carry (`delta_console.anchors`): harvest, routing, offset, scoring and the record.

Pure text in, values out: every fixture is by value, nothing here reaches a boundary.
"""

import ast
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from delta_console import anchors
from delta_console.anchors import (
    CARRY_HEADING,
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

TAG = "@" + "produces:"
INCIDENT = "@" + "incident:"


def golden(*entries, global_line="**Global sections:** §9"):
    lines = [global_line] if global_line else []
    for n, (title, covers) in enumerate(entries, start=1):
        lines.append(f"{n}. **M{n} - {title} (Covers Contract {covers}).**")
    return "\n".join(lines) + "\n"


def report_of(contract, golden_text, milestones):
    return build_report(
        stem="S", contract_text=contract, golden_text=golden_text, milestones=milestones
    )


# (4)'s fixture: one tag at carry 0.5 on the first tagged line, two at 0.0 after it
WEAK_CONTRACT = (
    "## 4.1 Alpha\n"
    f"- `alpha_name` `beta_name` {TAG} X/one\n"
    "## 4.2 Bravo\n"
    f"- `gamma_name` {TAG} X/two\n"
    f"- `delta_name` {TAG} X/three\n"
)
WEAK_GOLDEN = golden(("Alphatitle", "§4.1"), ("Bravotitle", "§4.2"))
WEAK_MILESTONES = {1: "Alphatitle\nalpha_name\n", 2: "Bravotitle\n"}

# (15)'s fixture: carry 0.5 for the first tag, 1.0 for the second
CARRY_CONTRACT = (
    "## 4.1 Alpha\n"
    f"- `alpha_name` `beta_name` {TAG} X/one\n"
    "## 4.2 Bravo\n"
    f"- `gamma_name` {TAG} X/two\n"
)


# --- (1) harvest -------------------------------------------------------------------------------


def test_harvest_1_message_splits_at_its_interpolation():
    line = '`f"{a} a message between them {b}"`'
    assert harvest_anchors(line) == ["a message between them"]


def test_harvest_1_annotation_body_is_not_harvested():
    line = f"`first_name` {TAG} X/y `second_name`"
    assert harvest_anchors(line) == ["first_name"]


def test_harvest_1_words_in_a_message_are_not_symbols():
    assert harvest_anchors('`"some_word is in this message"`') == ["some_word is in this message"]


def test_harvest_1_bare_english_word_is_no_anchor_capitalized_included():
    assert harvest_anchors("`message` `Message` `word`") == []


def test_harvest_1_underscore_name_and_all_caps_are_anchors():
    assert harvest_anchors("`_HERE` `WORKDIR` `Plain`") == ["_HERE", "WORKDIR"]


def test_harvest_1_long_interpolation_yields_its_symbols_never_prose():
    assert harvest_anchors('`f"phase {p} took {type(raw).__name__} ok"`') == ["__name__"]


def test_harvest_1_name_after_a_calls_dot_is_harvested():
    assert harvest_anchors("`Path(x).write_text(content)`") == ["write_text"]


def test_harvest_1_f_r_b_leading_letters_of_identifiers_stay():
    line = "`build_report(stem)` `framework.run_script` `record_path`"
    assert harvest_anchors(line) == ["build_report", "framework.run_script", "record_path"]


def test_harvest_1_string_prefix_is_stripped_before_a_quote():
    assert harvest_anchors('`f"a long enough message"`') == ["a long enough message"]
    assert harvest_anchors('`rb"another long message"`') == ["another long message"]


def test_harvest_1_double_backtick_span_is_harvested():
    line = '`` _TAG_RE = re.compile(r"@" r"produces:x") ``'
    assert harvest_anchors(line) == ["_TAG_RE", "re.compile"]


def test_harvest_1_static_text_between_interpolations_is_a_fragment():
    line = '`f"{a} static text between {b} and more text after {c}"`'
    assert harvest_anchors(line) == ["static text between", "and more text after"]


def test_harvest_1_message_after_an_empty_literal_is_harvested():
    assert harvest_anchors('`x == "" or x == "API Overloaded now"`') == ["API Overloaded now"]


def test_harvest_1_quote_pair_in_prose_mints_nothing():
    line = 'it said "a long sentence of plain prose words" and the coder\'s note'
    assert harvest_anchors(line) == []


def test_harvest_1_units_are_distinct_in_first_seen_order():
    assert harvest_anchors("`beta_name` `alpha_name` `beta_name`") == ["beta_name", "alpha_name"]


def test_harvest_1_incident_cuts_only_its_own_line_in_the_block_above():
    contract = (
        "## 4.1 X\n"
        f"`first_name` {INCIDENT} `skipped_name`\n"
        "`second_name`\n"
        f"{TAG} X/y\n"
    )
    [p] = collect_prescriptions(contract)
    assert [a.text for a in p.anchors] == ["first_name", "second_name"]


def test_collect_block_above_stops_at_blank_heading_and_prior_tagged_line():
    contract = (
        "## 4.1 X\n"
        "`too_far`\n"
        "\n"
        "`near_name`\n"
        f"{TAG} X/a\n"
        "`after_tag`\n"
        f"{TAG} X/b\n"
    )
    first, second = collect_prescriptions(contract)
    assert [a.text for a in first.anchors] == ["near_name"]
    assert [a.text for a in second.anchors] == ["after_tag"]
    assert (first.section, first.lineno, second.lineno) == ("4.1", 5, 7)


def test_collect_a_trailing_dot_of_a_heading_section_is_stripped():
    [p] = collect_prescriptions(f"## 4.5. Title\n`some_name` {TAG} X/a\n")
    assert p.section == "4.5"


# --- (2) the coverage map -----------------------------------------------------------------------


@pytest.mark.parametrize("dash", ["-", "–", "—"])
def test_coverage_2_a_range_routes_every_section_it_spans(dash):
    cmap = parse_coverage_map(golden(("Title", f"§4.1{dash}4.3")))
    assert cmap.per_milestone == {1: ["4.1", "4.2", "4.3"]}


def test_coverage_2_a_range_with_a_far_section_sign():
    assert parse_coverage_map(golden(("Title", "§4.1-§4.3"))).per_milestone == {
        1: ["4.1", "4.2", "4.3"]
    }


def test_expand_ranges_nested_and_unexpandable():
    assert anchors._expand_ranges("§4.7.1-4.7.3") == ["4.7.1", "4.7.2", "4.7.3"]
    assert anchors._expand_ranges("§4.1-5.3") == ["4.1", "5.3"]
    assert anchors._expand_ranges("§4.3-4.1") == ["4.3", "4.1"]
    assert anchors._expand_ranges("§4.5; revises §4.3's text") == ["4.5", "4.3"]


def test_coverage_2_covering_is_by_whole_components_both_ways():
    cmap = parse_coverage_map(golden(("One", "§4.1"), ("Two", "§4.10")))
    assert cmap.route("4.10") == [2]
    assert cmap.route("4.11") == []
    assert cmap.route("4.1.2") == [1]
    assert cmap.route("4.1") == [1]
    assert cmap.route("4") == [1, 2]


def test_coverage_2_a_global_routes_by_components_to_every_file():
    cmap = parse_coverage_map(golden(("One", "§4.1"), ("Two", "§4.2"), global_line="**Global sections:** §5.2"))
    assert cmap.globals == ["5.2"]
    assert cmap.route("5.2.1") == [1, 2]
    assert cmap.route("5") == [1, 2]
    assert cmap.route("5.20") == []


def test_coverage_2_an_entry_covers_every_section_reference_in_its_text():
    text = "1. **M1 - Title (Covers Contract §4.5; revises §4.3's text).**\n"
    cmap = parse_coverage_map(text)
    assert cmap.per_milestone == {1: ["4.5", "4.3"]}
    assert cmap.route("4.5") == [1] and cmap.route("4.3") == [1]


def test_coverage_2_a_later_global_line_leaves_the_first_in_place():
    text = golden(("Title", "§4.1")) + "**Global sections:** §7\n"
    assert parse_coverage_map(text).globals == ["9"]


def test_coverage_2_a_wrapped_clause_covers_its_first_line_only():
    text = "1. **M1 - Titleword (Covers Contract §4.5;\n   §4.6 on the next line).**\n"
    cmap = parse_coverage_map(text)
    assert cmap.per_milestone == {1: ["4.5"]}
    assert cmap.titles[1] == "Titleword"


def test_coverage_a_golden_with_no_entry_raises():
    with pytest.raises(ValueError, match="no plan entry"):
        parse_coverage_map("**Global sections:** §9\n")


def test_coverage_2_covering_needs_both_non_empty():
    assert anchors._covers("", "4.1") is False
    assert anchors._covers("4.1", "") is False


# --- (3), (19) the offset -----------------------------------------------------------------------


def one_entry(title):
    return f"1. **M1 - {title} (Covers Contract §4.1).**\n"


def test_offset_3_a_golden_from_1_aligns_to_its_own_files():
    text = golden(("Firsttitle", "§4.1"), ("Secondtitle", "§4.2"))
    files = {7: "x", 8: "x", 9: "Firsttitle", 10: "Secondtitle"}
    assert resolve_offset(parse_coverage_map(text), files) == -8
    cmap = parse_coverage_map(text)
    cmap.offset = -8
    assert cmap.route("4.1") == [9] and cmap.route("4.2") == [10]


def test_offset_3_tokens_break_a_tie_and_the_lesser_offset_wins():
    text = (
        "1. **M1 - Alphabet `tokenone` `tokentwo` (Covers Contract §4.1).**\n"
        "2. **M2 - Zulu `tokenthree` (Covers Contract §4.2).**\n"
    )
    files = {1: "tokenone", 2: "tokenone tokentwo tokenthree", 3: "tokenthree"}
    assert resolve_offset(parse_coverage_map(text), files) == -1


def test_offset_3_a_token_counts_once_however_often_it_occurs():
    files = {1: "Alphaword " * 5, 2: "Alphaword Betaword"}
    assert resolve_offset(parse_coverage_map(one_entry("Alphaword Betaword")), files) == -1


def test_offset_3_a_tie_on_all_keys_goes_to_the_greater_offset():
    assert resolve_offset(parse_coverage_map(one_entry("Wordy")), {1: "Wordy", 2: "Wordy"}) == 0


def test_offset_3_an_unalignable_corpus_raises():
    with pytest.raises(ValueError, match="cannot align golden ordinals"):
        resolve_offset(parse_coverage_map(one_entry("Wordy")), {1: "nothing", 2: "else"})
    with pytest.raises(ValueError, match="cannot align golden ordinals"):
        resolve_offset(parse_coverage_map(one_entry("Wordy")), {})


def nine(matching):
    text = "".join(
        f"{n}. **M{n} - Uniqueword{n} (Covers Contract §4.{n}).**\n" for n in range(1, 10)
    )
    files = {n: (f"Uniqueword{n}" if n <= matching else "nothing") for n in range(1, 10)}
    return parse_coverage_map(text), files


def test_offset_3_nine_routable_titles_align_at_four_matched():
    cmap, files = nine(4)
    assert resolve_offset(cmap, files) == 0


def test_offset_3_nine_routable_titles_do_not_align_at_three_matched():
    cmap, files = nine(3)
    with pytest.raises(ValueError, match="cannot align golden ordinals"):
        resolve_offset(cmap, files)


def test_offset_3_one_routable_title_matching_nothing_raises():
    cmap = parse_coverage_map(one_entry("Wordy"))
    with pytest.raises(ValueError, match="cannot align golden ordinals"):
        resolve_offset(cmap, {1: "nothing"})


def test_offset_3_with_no_title_tokens_any_routable_offset_stands():
    cmap = parse_coverage_map(one_entry("Ab"))
    assert resolve_offset(cmap, {1: "x"}) == 0


def test_offset_19a_words_of_four_are_no_token():
    cmap = parse_coverage_map(one_entry("Wordy Four"))
    assert resolve_offset(cmap, {1: "Wordy", 2: "Wordy Four"}) == 0


def test_offset_19b_backticked_spans_need_four_characters():
    assert resolve_offset(parse_coverage_map(one_entry("Wordy `abc`")), {1: "Wordy", 2: "Wordy abc"}) == 0
    assert resolve_offset(parse_coverage_map(one_entry("Wordy `abcd`")), {1: "Wordy", 2: "Wordy abcd"}) == -1


def test_offset_19c_matching_is_case_sensitive():
    assert resolve_offset(parse_coverage_map(one_entry("Wordy")), {1: "wordy", 2: "Wordy"}) == -1


def test_title_tokens_spans_first_then_words_outside_them():
    assert anchors._title_tokens("Words `span_one` Another `ab`") == ["span_one", "Words", "Another"]


# --- (4) weak ordering --------------------------------------------------------------------------


def test_weak_4_removing_literals_makes_a_prescription_weak_others_stay_carried():
    milestones = {1: "Alphatitle alpha_name beta_name", 2: "Bravotitle gamma_name"}
    contract = WEAK_CONTRACT.replace(f"- `delta_name` {TAG} X/three\n", "")
    report = report_of(contract, WEAK_GOLDEN, milestones)
    assert [p.verdict for p in report.prescriptions] == ["CARRIED", "CARRIED"]
    milestones[2] = "Bravotitle"
    report = report_of(contract, WEAK_GOLDEN, milestones)
    assert [p.verdict for p in report.prescriptions] == ["CARRIED", "DARK"]
    assert [p.tag for p in report.weak] == ["X/two"]


def test_weak_4_sorted_by_carry_then_line():
    report = report_of(WEAK_CONTRACT, WEAK_GOLDEN, WEAK_MILESTONES)
    assert [p.tag for p in report.weak] == ["X/two", "X/three", "X/one"]
    assert [p.carry for p in report.weak] == [0.0, 0.0, 0.5]
    report.weak_threshold = 0.4
    assert [p.tag for p in report.weak] == ["X/two", "X/three"]


# --- (5) sharing, prose, topic ------------------------------------------------------------------


def test_scoring_5_an_anchor_on_two_tagged_lines_scores_for_neither():
    contract = (
        "## 4.1 A\n"
        f"- `shared_name` {TAG} X/a\n"
        f"- `shared_name` `own_name` {TAG} X/b\n"
    )
    report = report_of(contract, golden(("Titleword", "§4.1")), {1: "Titleword own_name"})
    first, second = report.prescriptions
    assert first.verdict == "SHARED" and first.carry is None
    assert [a.text for a in second.scoring_anchors] == ["own_name"]
    assert second.verdict == "CARRIED"
    assert all(not a.distinctive for a in first.anchors)


def test_scoring_5_a_prescription_with_no_literal_is_prose():
    report = report_of(f"## 4.1 A\n- plain words {TAG} X/p\n", golden(("Titleword", "§4.1")), {1: "Titleword"})
    assert report.prescriptions[0].verdict == "PROSE"
    assert report.mean_carry is None


def test_scoring_5_topic_presence_turns_dark_into_partial():
    contract = f"## 4.1 A\n- `missing_name` {TAG} X/LongName.contract\n"
    g = golden(("Titleword", "§4.1"))
    dark = report_of(contract, g, {1: "Titleword contract"})
    assert dark.prescriptions[0].verdict == "DARK"
    partial = report_of(contract, g, {1: "Titleword longname contract"})
    assert partial.prescriptions[0].verdict == "PARTIAL"


def test_scoring_5_topic_reads_the_whole_leaf_split_on_dots_underscores_and_hyphens():
    contract = f"## 4.1 A\n- `missing_name` {TAG} X/pref_fixed-word.tail\n"
    g = golden(("Titleword", "§4.1"))
    assert report_of(contract, g, {1: "Titleword fixed word tail"}).prescriptions[0].verdict == "DARK"
    assert report_of(contract, g, {1: "Titleword PREF FIXED WORD TAIL"}).prescriptions[0].verdict == "PARTIAL"


def test_scoring_5_two_tags_on_one_line_each_score_the_anchor():
    contract = f"## 4.1 A\n- `some_name` {TAG} X/a {TAG} X/b\n"
    report = report_of(contract, golden(("Titleword", "§4.1")), {1: "Titleword some_name"})
    assert [p.verdict for p in report.prescriptions] == ["CARRIED", "CARRIED"]
    assert report.prescriptions[0].anchors[0] is not report.prescriptions[1].anchors[0]


def test_scoring_5_uncovered_section_prose_and_shared_are_no_finding():
    contract = (
        "## 9.9 Nowhere\n"
        f"- plain words {TAG} X/p\n"
        f"- `shared_name` {TAG} X/q\n"
        f"- `shared_name` {TAG} X/r\n"
    )
    report = report_of(contract, golden(("Titleword", "§4.1"), global_line=""), {1: "Titleword"})
    assert [p.verdict for p in report.prescriptions] == ["PROSE", "SHARED", "SHARED"]
    assert report.has_findings is False


def test_scoring_5_a_distinctive_tag_in_an_uncovered_section_is_unrouted():
    contract = f"## 9.9 Nowhere\n- `lonely_name` {TAG} X/q\n"
    report = report_of(contract, golden(("Titleword", "§4.1"), global_line=""), {1: "Titleword"})
    assert report.prescriptions[0].verdict == "UNROUTED"
    assert report.has_findings is True


def test_scoring_5_a_section_routed_to_a_missing_file_is_unrouted():
    contract = (
        f"## 4.1 One\n- `one_name` {TAG} X/a\n"
        f"## 4.2 Two\n- `two_name` {TAG} X/b\n"
    )
    g = golden(("Titleword", "§4.1"), ("Otherword", "§4.2"))
    report = report_of(contract, g, {1: "Titleword one_name"})
    assert [p.verdict for p in report.prescriptions] == ["CARRIED", "UNROUTED"]


def test_scoring_scored_excludes_unrouted_so_the_mean_is_one():
    contract = (
        f"## 4.1 One\n- `one_name` {TAG} X/a\n"
        f"## 9.9 Nowhere\n- `lonely_name` {TAG} X/b\n"
    )
    report = report_of(contract, golden(("Titleword", "§4.1"), global_line=""), {1: "Titleword one_name"})
    assert [p.tag for p in report.scored] == ["X/a"]
    assert report.mean_carry == 1.0


def test_verdict_priority_prose_then_shared_then_unrouted():
    assert Prescription("t", "1", 1, [], []).verdict == "PROSE"
    shared = Prescription("t", "1", 1, [Anchor("x", distinctive=False)], [])
    assert shared.verdict == "SHARED"
    assert Prescription("t", "1", 1, [Anchor("x")], []).verdict == "UNROUTED"
    assert Prescription("t", "1", 1, [Anchor("x", found=True)], [1]).verdict == "CARRIED"
    assert Prescription("t", "1", 1, [Anchor("x"), Anchor("y", found=True)], [1]).verdict == "PARTIAL"
    assert Prescription("t", "1", 1, [Anchor("x")], [1]).verdict == "DARK"
    assert Prescription("t", "1", 1, [Anchor("x")], [1], topic_present=True).verdict == "PARTIAL"


def test_anchor_defaults_and_report_defaults():
    anchor = Anchor("text")
    assert (anchor.found, anchor.distinctive, anchor.carried) == (False, True, False)
    report = AnchorReport("S", [], 0, 0)
    assert report.weak_threshold == 0.5 and report.carried_files == 0
    assert report.mean_carry is None and report.mean_delivered is None
    assert report.has_findings is False
    assert CoverageMap(["1"], {1: ["2"]}, 0, {}).offset == 0


# --- (6) tags -----------------------------------------------------------------------------------


def test_tags_6_a_quoted_regex_mints_no_tag():
    contract = '## 4.1 A\n- `_TAG_RE = re.compile(r"@" r"produces:\\s*x")`\n'
    assert collect_prescriptions(contract) == []


def test_tags_6_a_tag_must_start_with_a_letter():
    assert collect_prescriptions(f"## 4.1 A\n`some_name` {TAG} [x]\n") == []
    [p] = collect_prescriptions(f"## 4.1 A\n`some_name` {TAG} X/y\n")
    assert p.tag == "X/y"


def test_tags_6_a_lone_incident_annotation_is_no_prescription():
    assert collect_prescriptions(f"## 4.1 A\n`some_name` {INCIDENT} foo\n") == []


# --- (8) load_and_report and the record ----------------------------------------------------------


def write_inputs(tmp_path, contract=WEAK_CONTRACT, golden_text=WEAK_GOLDEN, milestones=None):
    directives = tmp_path / "directives"
    directives.mkdir()
    (directives / "S.contract.md").write_text(contract, encoding="utf-8")
    (directives / "S.golden.md").write_text(golden_text, encoding="utf-8")
    milestone_dir = tmp_path / "milestones"
    milestone_dir.mkdir()
    for n, text in (WEAK_MILESTONES if milestones is None else milestones).items():
        (milestone_dir / f"MILESTONE_{n}.md").write_text(text, encoding="utf-8")
    (milestone_dir / "MILESTONE_PLAN_S.md").write_text("plan", encoding="utf-8")
    return directives, milestone_dir


def test_load_8_str_and_path_grade_alike(tmp_path):
    directives, milestone_dir = write_inputs(tmp_path)
    as_path = load_and_report(directives_dir=directives, stem="S", milestones_dir=milestone_dir)
    as_str = load_and_report(directives_dir=str(directives), stem="S", milestones_dir=str(milestone_dir))
    assert as_path.milestone_count == as_str.milestone_count == 2
    assert [p.verdict for p in as_path.prescriptions] == [p.verdict for p in as_str.prescriptions]
    assert as_path.mean_carry == as_str.mean_carry


def test_load_missing_sidecar_and_missing_milestones(tmp_path):
    directives, milestone_dir = write_inputs(tmp_path)
    (directives / "S.golden.md").unlink()
    with pytest.raises(FileNotFoundError, match="missing sidecar"):
        load_and_report(directives_dir=directives, stem="S", milestones_dir=milestone_dir)
    (directives / "S.golden.md").write_text(WEAK_GOLDEN, encoding="utf-8")
    for path in milestone_dir.glob("MILESTONE_[0-9]*.md"):
        path.unlink()
    with pytest.raises(FileNotFoundError):
        load_and_report(directives_dir=directives, stem="S", milestones_dir=milestone_dir)


def test_record_path_is_under_the_reports_anchors_directory():
    assert record_path(Path("/fw-root"), "b1", "S") == Path("/fw-root/.ai/reports/anchors/b1/S.json")


def test_record_8_holds_the_weak_tag_the_timestamp_and_unrouted(tmp_path):
    report = report_of(WEAK_CONTRACT, WEAK_GOLDEN, WEAK_MILESTONES)
    path = tmp_path / "deep" / "er" / "S.json"
    write_record(report, path, "b1")
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["build"] == "b1" and record["directive"] == "S"
    assert record["findings"] is True
    assert [w["tag"] for w in record["weak"]] == ["X/two", "X/three", "X/one"]
    assert record["weak"][2]["missing"] == ["beta_name"]
    assert record["weak"][2]["carry"] == 0.5 and record["weak"][2]["milestones"] == [1]
    assert record["unrouted"] == [] and record["milestone_count"] == 2
    assert record["counts"]["DARK"] == 2 and record["counts"]["PARTIAL"] == 1
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", record["recorded_at"])
    stamp = datetime.fromisoformat(record["recorded_at"])
    assert stamp.utcoffset() == timedelta(0)


def test_record_8_mean_carry_is_null_when_only_an_unrouted_tag_has_a_literal(tmp_path):
    contract = f"## 9.9 Nowhere\n- `lonely_name` {TAG} X/q\n"
    report = report_of(contract, golden(("Titleword", "§4.1"), global_line=""), {1: "Titleword"})
    write_record(report, tmp_path / "S.json", "b1")
    record = json.loads((tmp_path / "S.json").read_text(encoding="utf-8"))
    assert record["mean_carry"] is None
    assert record["unrouted"] == ["X/q"]
    assert record["findings"] is True


def test_record_8_one_routed_carried_and_one_unrouted_mean_one(tmp_path):
    contract = (
        f"## 4.1 One\n- `one_name` {TAG} X/a\n"
        f"## 9.9 Nowhere\n- `lonely_name` {TAG} X/b\n"
    )
    report = report_of(contract, golden(("Titleword", "§4.1"), global_line=""), {1: "Titleword one_name"})
    write_record(report, tmp_path / "S.json", "b1")
    assert json.loads((tmp_path / "S.json").read_text(encoding="utf-8"))["mean_carry"] == 1.0


# --- (7), (10) isolation ------------------------------------------------------------------------


def test_isolation_7_no_replay_module():
    with pytest.raises(ModuleNotFoundError):
        __import__("delta_console.replay")


def test_isolation_10_anchors_imports_no_delta_console_module():
    source = Path(anchors.__file__).read_text(encoding="utf-8")
    imported = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    assert imported
    for name in imported:
        assert "delta_console" not in name
        assert name.split(".")[0] not in {"promotion", "replay", "golden_carry"}


# --- (15) the carried section -------------------------------------------------------------------

CARRIED_FILE = f"Alphatitle\nalpha_name\n\n{CARRY_HEADING}\n\nbeta_name\n"


def test_carried_split_at_the_first_line_equal_to_the_heading():
    assert split_carried("above\n" + CARRY_HEADING + "\nbelow") == ("above", "below")
    assert split_carried("no heading here") == ("no heading here", None)
    assert split_carried(f"above\n{CARRY_HEADING} (draft)\nbelow") == (
        f"above\n{CARRY_HEADING} (draft)\nbelow",
        None,
    )


def test_carried_15_planner_carry_apart_from_delivered_carry():
    milestones = {1: CARRIED_FILE, 2: "Bravotitle gamma_name"}
    report = report_of(CARRY_CONTRACT, WEAK_GOLDEN, milestones)
    first = report.prescriptions[0]
    assert first.carry == 0.5 and first.delivered == 1.0
    beta = [a for a in first.anchors if a.text == "beta_name"][0]
    assert beta.found is False and beta.carried is True
    assert [p.tag for p in report.weak] == ["X/one"] and report.has_findings
    assert report.carried_files == 1
    assert report.mean_carry == 0.75 and report.mean_delivered == 1.0


def test_carried_15_a_draft_heading_splits_nothing():
    draft = CARRIED_FILE.replace(CARRY_HEADING, CARRY_HEADING + " (draft)")
    report = report_of(CARRY_CONTRACT, WEAK_GOLDEN, {1: draft, 2: "Bravotitle gamma_name"})
    assert report.carried_files == 0
    assert report.prescriptions[0].carry == 1.0


def test_carried_15_the_offset_is_read_above_the_heading():
    text = one_entry("Alphatoken")
    files = {1: f"x\n\n{CARRY_HEADING}\nAlphatoken\n", 2: "Alphatoken"}
    assert resolve_offset(parse_coverage_map(text), files) == -1
    assert report_of("", text, files).offset == -1


def test_carried_15_the_record_holds_the_carried_keys(tmp_path):
    report = report_of(CARRY_CONTRACT, WEAK_GOLDEN, {1: CARRIED_FILE, 2: "Bravotitle gamma_name"})
    write_record(report, tmp_path / "S.json", "b1")
    record = json.loads((tmp_path / "S.json").read_text(encoding="utf-8"))
    assert record["carried_files"] == 1 and record["delivered_carry"] == 1.0
    assert record["weak"][0]["in_carried"] == ["beta_name"]
    assert record["weak"][0]["missing"] == ["beta_name"]


def test_carried_16_no_carried_section_leaves_the_record_as_before(tmp_path):
    report = report_of(WEAK_CONTRACT, WEAK_GOLDEN, WEAK_MILESTONES)
    write_record(report, tmp_path / "S.json", "b1")
    record = json.loads((tmp_path / "S.json").read_text(encoding="utf-8"))
    assert set(record) == {
        "build", "directive", "recorded_at", "milestone_count", "counts",
        "mean_carry", "findings", "weak", "unrouted",
    }
    assert set(record["weak"][0]) == {"tag", "carry", "milestones", "missing"}


# --- (20), (21) masking -------------------------------------------------------------------------


def test_mask_20_a_coverage_map_quoted_in_code_is_no_map():
    text = (
        "**Global sections:** §8\n"
        "1. **M1 - Quoting `(Covers Contract §4.9)` first (Covers Contract §4.1).**\n"
        "```\n"
        "**Global sections:** §9\n"
        "2. **M2 - Fenced (Covers Contract §4.8).**\n"
        "```\n"
        "3. **M3 - Third (Covers Contract §4.3).**\n"
    )
    cmap = parse_coverage_map(text)
    assert cmap.globals == ["8"]
    assert cmap.per_milestone == {1: ["4.1"], 3: ["4.3"]}
    assert cmap.titles[1] == "Quoting `(Covers Contract §4.9)` first"
    assert cmap.route("4.8") == [] and cmap.route("4.9") == []


def test_mask_keeps_length_and_newlines():
    text = "a `code` b\n```\nfenced\n```\nafter `x\nrest\n"
    masked = anchors._mask_code(text)
    assert len(masked) == len(text)
    assert masked.count("\n") == text.count("\n")
    assert "code" not in masked and "fenced" not in masked
    assert "rest" in masked and "after" in masked


def test_mask_21_an_unclosed_backtick_hides_no_later_entry():
    text = (
        "1. **M1 - Odd ` tick (Covers Contract §4.1).**\n"
        "2. **M2 - Two (Covers Contract §4.2).**\n"
        "3. **M3 - Three `x` (Covers Contract §4.3).**\n"
    )
    assert sorted(parse_coverage_map(text).per_milestone) == [1, 2, 3]
