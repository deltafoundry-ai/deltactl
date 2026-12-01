"""Prescription carry and the anchors record (DeltaConsoleCycle §4.5, REQUIRED (1)–(18)).

Every fixture is given by value. `eval anchors` is `$0`: no test reaches `claude`, `docker` or
`poetry`, and an autouse fixture makes any subprocess to one of them fail at once.
"""

from __future__ import annotations

import ast
import io
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

import pytest
from rich.console import Console

from delta_console.anchors import (
    _WEAK_CARRY,
    Anchor,
    AnchorReport,
    CARRY_HEADING,
    VERDICTS,
    Prescription,
    _covers,
    _expand_ranges,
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
from delta_console.cli import main, parse_arguments
from delta_console.commands.eval import _render_report

_BOUNDARIES = ("claude", "docker", "poetry")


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


# --------------------------------------------------------------------------------------------
# Fixtures, by value
# --------------------------------------------------------------------------------------------

# (4)'s fixture: §4.1's prescription holds two literals, §4.2's one.
CONTRACT = """\
# Contract

## 4. Bounding Box

### 4.1 First

The grader keeps `alpha_name` and `beta_name`. @produces: Demo/first

### 4.2 Second

The other keeps `gamma_name`. @produces: Demo/second
"""

GOLDEN = """\
**Global sections:** §9

1. **M1 - Firstpart grading (Covers Contract §4.1).**
2. **M2 - Secondpart grading (Covers Contract §4.2).**
"""

MILESTONES = {
    1: "# Firstpart\n\nBuild alpha_name and beta_name.\n",
    2: "# Secondpart\n\nBuild gamma_name.\n",
}

STEM = "S"


def _report(contract=CONTRACT, golden=GOLDEN, milestones=None, **kwargs) -> AnchorReport:
    return build_report(
        stem=STEM,
        contract_text=contract,
        golden_text=golden,
        milestones=dict(MILESTONES if milestones is None else milestones),
        **kwargs,
    )


def _by_tag(report: AnchorReport) -> dict[str, Prescription]:
    return {p.tag: p for p in report.prescriptions}


def _world(
    tmp_path: Path,
    *,
    contract: str = CONTRACT,
    golden: str = GOLDEN,
    milestones: dict[int, str] | None = None,
    build: str | None = "B",
    stem: str = STEM,
) -> Path:
    """A framework root: the directive under `.ai/_directives`, the milestones under the build."""
    root = tmp_path / "fw"
    directives = root / ".ai" / "_directives"
    directives.mkdir(parents=True)
    (directives / f"{stem}.contract.md").write_text(contract, encoding="utf-8")
    (directives / f"{stem}.golden.md").write_text(golden, encoding="utf-8")
    if build is not None:
        target = root / "data" / build / ".ai" / "milestones"
        target.mkdir(parents=True)
        for number, text in (MILESTONES if milestones is None else milestones).items():
            (target / f"MILESTONE_{number}.md").write_text(text, encoding="utf-8")
    return root


def _eval(root: Path, *extra: str) -> int:
    return main(["--framework-root", str(root), "eval", "anchors", "--directive", STEM, *extra])


# --------------------------------------------------------------------------------------------
# (1) Harvest
# --------------------------------------------------------------------------------------------


def test_quoted_message_splits_at_its_interpolation():
    line = '`f"the first static part {value} the second static part"`'
    assert harvest_anchors(line) == ["the first static part", "the second static part"]


def test_static_text_between_two_interpolations_is_a_fragment_of_its_own():
    line = '`f"{alpha} the middle static text {beta}"`'
    assert harvest_anchors(line) == ["the middle static text"]


def test_annotation_body_is_not_harvested():
    line = "`kept_name` @produces: X/y `annotation_name`"
    assert harvest_anchors(line) == ["kept_name"]


def test_words_inside_a_message_are_not_symbols():
    line = '`raise ValueError("missing Some_thing in CamelWord here")`'
    assert harvest_anchors(line) == ["missing Some_thing in CamelWord here", "ValueError"]


def test_bare_english_words_are_never_anchors():
    assert harvest_anchors("`Amendment` `amendment` `Directive` `review`") == []


def test_leading_underscore_name_and_all_caps_identifier_are_anchors():
    assert harvest_anchors("`_HERE` `WORKDIR`") == ["_HERE", "WORKDIR"]


def test_long_interpolation_body_yields_its_symbols_never_a_prose_fragment():
    assert harvest_anchors('`f"phase {p} took {type(raw).__name__} ok"`') == ["__name__"]


def test_name_after_a_call_dot_is_harvested():
    assert harvest_anchors("`Path(x).write_text(content)`") == ["write_text"]


def test_identifier_leading_prefix_letters_are_kept():
    line = "`build_report(stem)` `framework.run_script` `record_path`"
    assert harvest_anchors(line) == ["build_report", "framework.run_script", "record_path"]


def test_double_backtick_span_is_harvested():
    line = '`` _TAG_RE = re.compile(r"@" r"produces:x") ``'
    assert harvest_anchors(line) == ["_TAG_RE", "re.compile"]


def test_message_after_an_empty_string_literal_is_harvested():
    assert harvest_anchors('`x == "" or x == "API Overloaded now"`') == ["API Overloaded now"]


def test_quote_pair_in_prose_outside_any_span_mints_no_literal():
    line = "it said \"a long sentence of plain prose words\" and the coder's note"
    assert harvest_anchors(line) == []


def test_incident_in_the_block_above_a_standalone_tag_cuts_only_its_own_line():
    contract = (
        "### 4.1 Block\n"
        "\n"
        "`alpha_name` @incident: `beta_name` the incident\n"
        "`gamma_name` stays\n"
        "@produces: X/block\n"
    )
    (p,) = collect_prescriptions(contract)
    assert [a.text for a in p.anchors] == ["alpha_name", "gamma_name"]


# --------------------------------------------------------------------------------------------
# (2) Routing
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("written", ["§4.1-4.3", "§4.1–4.3", "§4.1—4.3", "§4.1-§4.3"])
def test_coverage_range_routes_every_section_it_spans(written):
    golden = f"1. **M1 - Ranged (Covers Contract {written}).**\n"
    cmap = parse_coverage_map(golden)
    assert cmap.per_milestone[1] == ["4.1", "4.2", "4.3"]
    for section in ("4.1", "4.2", "4.3"):
        assert cmap.route(section) == [1]
    assert cmap.route("4.4") == []


def test_expand_ranges_by_value():
    assert _expand_ranges("§2 + §4.1-4.4") == ["2", "4.1", "4.2", "4.3", "4.4"]
    assert _expand_ranges("§4.7.1-4.7.3") == ["4.7.1", "4.7.2", "4.7.3"]


def test_range_that_cannot_expand_invents_none():
    assert _expand_ranges("§4.1-5.2") == ["4.1", "5.2"]
    cmap = parse_coverage_map("1. **M1 - Wide (Covers Contract §4.1-5.2).**\n")
    assert cmap.route("4.2") == []
    assert cmap.route("5.1") == []
    assert cmap.route("5.2") == [1]


def test_covering_runs_both_ways():
    assert _covers("4.1", "4.1.2")
    assert _covers("4.1.2", "4.1")
    assert _covers("4", "4.1")
    assert not _covers("", "4.1")
    assert not _covers("4.1", "")


def test_covering_is_by_whole_components():
    golden = (
        "**Global sections:** §5.2\n"
        "\n"
        "1. **M1 - One (Covers Contract §4.1).**\n"
        "2. **M2 - Ten (Covers Contract §4.10).**\n"
    )
    cmap = parse_coverage_map(golden)
    assert cmap.route("4.10") == [2]
    assert cmap.route("4.11") == []
    assert cmap.route("4.1.2") == [1]
    assert cmap.route("5.20") == []
    assert not _covers("4.1", "4.10")


def test_coverage_entry_sections_are_every_section_reference():
    golden = (
        "1. **M1 - Base (Covers Contract §4.3).**\n"
        "2. **M2 - Revision (Covers Contract §4.5; revises §4.3's message).**\n"
    )
    cmap = parse_coverage_map(golden)
    assert cmap.route("4.5") == [2]
    assert cmap.route("4.3") == [1, 2]


def test_later_global_sections_mention_leaves_the_first_globals():
    golden = (
        "**Global sections:** §5.2\n"
        "\n"
        "1. **M1 - One (Covers Contract §4.1).**\n"
        "2. **M2 - Two (Covers Contract §4.2).**\n"
        "\n"
        "A note naming **Global sections:** §8 again.\n"
    )
    cmap = parse_coverage_map(golden)
    assert cmap.globals == ["5.2"]
    assert cmap.route("8") == []
    assert cmap.route("5.2.1") == [1, 2]
    assert cmap.route("5") == [1, 2]


def test_wrapped_covers_clause_covers_its_first_line_only():
    golden = (
        "1. **M1 - Wrapped `wrap_name` title (Covers Contract §4.1 +\n"
        "   §4.2).**\n"
        "2. **M2 - Other (Covers Contract §4.3).**\n"
    )
    cmap = parse_coverage_map(golden)
    assert cmap.per_milestone[1] == ["4.1"]
    assert cmap.route("4.2") == []
    title = cmap.titles[1]
    assert "Covers" not in title
    assert "§" not in title
    assert "wrap_name" in title


def test_golden_without_a_plan_entry_raises():
    with pytest.raises(ValueError):
        parse_coverage_map("**Global sections:** §5\n\nno entries here\n")


# --------------------------------------------------------------------------------------------
# (3) The offset
# --------------------------------------------------------------------------------------------


def test_offset_aligns_a_golden_numbered_from_one_to_its_own_later_files():
    golden = (
        "1. **M1 - Alphaword start (Covers Contract §4.1).**\n"
        "2. **M2 - Betaword finish (Covers Contract §4.2).**\n"
    )
    files = {
        1: "another directive's first",
        2: "another directive's second",
        5: "Alphaword lives here",
        6: "Betaword lives here",
    }
    cmap = parse_coverage_map(golden)
    offset = resolve_offset(cmap, files)
    assert offset == -4
    cmap.offset = offset
    assert cmap.route("4.1") == [5]
    assert cmap.route("4.2") == [6]


def test_title_tie_is_broken_by_tokens_matched_toward_the_lesser_offset():
    golden = (
        "1. **M1 - Alphabet `tokenone` `tokentwo` (Covers Contract §4.1).**\n"
        "2. **M2 - Zulu `tokenthree` (Covers Contract §4.2).**\n"
    )
    files = {1: "tokenone", 2: "tokenone tokentwo tokenthree", 3: "tokenthree"}
    assert resolve_offset(parse_coverage_map(golden), files) == -1


def test_tokens_criterion_counts_each_token_present_once():
    golden = "1. **M1 - Alphaword Betaword (Covers Contract §4.1).**\n"
    files = {1: "Alphaword " * 5, 2: "Alphaword Betaword"}
    assert resolve_offset(parse_coverage_map(golden), files) == -1


def test_tie_on_all_three_keys_goes_to_the_greater_offset():
    golden = "1. **M1 - One (Covers Contract §4.1).**\n"
    files = {1: "nothing", 2: "nothing"}
    assert resolve_offset(parse_coverage_map(golden), files) == 0


def test_unalignable_corpus_raises():
    golden = "1. **M1 - One (Covers Contract §4.1).**\n"
    with pytest.raises(ValueError, match="cannot align"):
        resolve_offset(parse_coverage_map(golden), {})


_NINE = ["Topicalpha", "Topicbravo", "Topiccharlie", "Topicdelta", "Topicecho",
         "Topicfoxtrot", "Topicgolf", "Topichotel", "Topicindia"]  # fmt: skip


def _nine(matched: int) -> tuple[str, dict[int, str]]:
    golden = "".join(
        f"{n}. **M{n} - {word} (Covers Contract §4.{n}).**\n" for n, word in enumerate(_NINE, 1)
    )
    files = {n: (word if n <= matched else "plain") for n, word in enumerate(_NINE, 1)}
    return golden, files


def test_nine_routable_titles_align_at_four_matched():
    golden, files = _nine(4)
    assert resolve_offset(parse_coverage_map(golden), files) == 0


def test_nine_routable_titles_do_not_align_at_three_matched():
    golden, files = _nine(3)
    with pytest.raises(ValueError, match="cannot align"):
        resolve_offset(parse_coverage_map(golden), files)


def test_one_routable_title_matching_nothing_raises():
    golden = "1. **M1 - Something `tok_name` (Covers Contract §4.1).**\n"
    with pytest.raises(ValueError, match="cannot align"):
        resolve_offset(parse_coverage_map(golden), {1: "nothing at all"})


# --------------------------------------------------------------------------------------------
# (4) Weak prescriptions
# --------------------------------------------------------------------------------------------


def test_removed_literals_make_a_prescription_weak_while_another_section_stays_carried():
    whole = _by_tag(_report())
    assert whole["Demo/first"].verdict == "CARRIED"
    assert whole["Demo/second"].verdict == "CARRIED"

    stripped = {**MILESTONES, 1: "# Firstpart\n\nBuild nothing named.\n"}
    report = _report(milestones=stripped)
    tags = _by_tag(report)
    assert tags["Demo/first"].carry == 0.0
    assert tags["Demo/second"].verdict == "CARRIED"
    assert [p.tag for p in report.weak] == ["Demo/first"]
    assert report.has_findings


_WEAK_LINES = {
    "one": "`one_alpha` `one_beta` @produces: T/one",
    "two": "`two_alpha` @produces: T/two",
    "three": "`three_alpha` @produces: T/three",
}


def _weak_report(order: list[str], **kwargs) -> AnchorReport:
    contract = "### 4.1 Weak\n\n" + "\n".join(_WEAK_LINES[name] for name in order) + "\n"
    golden = "1. **M1 - Firstpart (Covers Contract §4.1).**\n"
    report = _report(contract=contract, golden=golden, milestones={1: "Firstpart one_alpha"})
    for key, value in kwargs.items():
        setattr(report, key, value)
    return report


@pytest.mark.parametrize("order", [["one", "two", "three"], ["two", "three", "one"]])
def test_weak_is_sorted_by_carry_then_line(order):
    report = _weak_report(order)
    assert _by_tag(report)["T/one"].carry == 0.5
    assert [p.tag for p in report.weak] == ["T/two", "T/three", "T/one"]


def test_weak_with_a_lower_threshold_lists_the_zero_carries_alone():
    report = _weak_report(["one", "two", "three"], weak_threshold=0.4)
    assert [p.tag for p in report.weak] == ["T/two", "T/three"]


# --------------------------------------------------------------------------------------------
# (5) Sharing, prose and topic presence
# --------------------------------------------------------------------------------------------


def test_anchor_on_two_tagged_lines_scores_for_neither():
    contract = (
        "### 4.1 Shared\n\n"
        "`shared_name` `own_one` @produces: T/one\n"
        "`shared_name` `own_two` @produces: T/two\n"
    )
    golden = "1. **M1 - Firstpart (Covers Contract §4.1).**\n"
    report = _report(contract=contract, golden=golden, milestones={1: "Firstpart own_one"})
    tags = _by_tag(report)
    for tag, own in (("T/one", "own_one"), ("T/two", "own_two")):
        assert [a.text for a in tags[tag].scoring_anchors] == [own]
        shared = next(a for a in tags[tag].anchors if a.text == "shared_name")
        assert not shared.distinctive
    assert tags["T/one"].verdict == "CARRIED"
    assert tags["T/two"].verdict == "DARK"


def test_prescription_with_no_literal_is_prose():
    contract = "### 4.1 Prose\n\nPlain words only. @produces: T/prose\n"
    golden = "1. **M1 - Firstpart (Covers Contract §4.1).**\n"
    (p,) = _report(contract=contract, golden=golden, milestones={1: "Firstpart"}).prescriptions
    assert p.verdict == "PROSE"


def test_topic_presence_turns_dark_into_partial():
    contract = "### 4.1 Topic\n\n`absent_name` @produces: X/SuperWidget.render\n"
    golden = "1. **M1 - Firstpart (Covers Contract §4.1).**\n"
    milestone = {1: "Firstpart: the superwidget will RENDER its view"}
    (p,) = _report(contract=contract, golden=golden, milestones=milestone).prescriptions
    assert p.topic_present
    assert p.verdict == "PARTIAL"


def test_tag_matching_only_its_last_dotted_segment_stays_dark():
    contract = "### 4.1 Topic\n\n`absent_name` @produces: X/LongName.contract\n"
    golden = "1. **M1 - Firstpart (Covers Contract §4.1).**\n"
    milestone = {1: "Firstpart: the contract only"}
    (p,) = _report(contract=contract, golden=golden, milestones=milestone).prescriptions
    assert not p.topic_present
    assert p.verdict == "DARK"


def test_two_tags_on_one_line_each_score_its_anchor():
    contract = "### 4.1 Two\n\n`pair_name` @produces: T/left @produces: T/right\n"
    golden = "1. **M1 - Firstpart (Covers Contract §4.1).**\n"
    report = _report(contract=contract, golden=golden, milestones={1: "Firstpart pair_name"})
    tags = _by_tag(report)
    assert tags["T/left"].verdict == "CARRIED"
    assert tags["T/right"].verdict == "CARRIED"
    assert tags["T/left"].anchors[0].distinctive


def test_uncovered_section_prose_and_shared_are_never_unrouted():
    contract = (
        "### 4.1 Covered\n\n`covered_name` @produces: T/covered\n\n"
        "### 7.3 Uncovered\n\n"
        "No literal here. @produces: T/prose\n"
        "`twin_name` @produces: T/twin_a\n"
        "`twin_name` @produces: T/twin_b\n"
    )
    golden = "1. **M1 - Firstpart (Covers Contract §4.1).**\n"
    report = _report(contract=contract, golden=golden, milestones={1: "Firstpart covered_name"})
    tags = _by_tag(report)
    assert tags["T/prose"].verdict == "PROSE"
    assert tags["T/twin_a"].verdict == "SHARED"
    assert tags["T/twin_b"].verdict == "SHARED"
    assert report.counts["UNROUTED"] == 0
    assert not report.has_findings


# --------------------------------------------------------------------------------------------
# (6) Tags
# --------------------------------------------------------------------------------------------


def test_regex_literal_the_contract_quotes_mints_no_tag():
    contract = '### 4.5 Harvest\n\n`_TAG_RE = re.compile(r"@produces:\\s*([A-Za-z][^\\s]*)")`\n'
    assert collect_prescriptions(contract) == []


def test_tag_line_naming_x_slash_y_is_a_prescription_tagged_so():
    (p,) = collect_prescriptions("### 4.7. Module\n\n`some_name` @produces: X/y\n")
    assert p.tag == "X/y"
    assert p.section == "4.7"
    assert p.lineno == 3
    assert isinstance(p.anchors[0], Anchor)


def test_line_holding_only_an_incident_annotation_is_no_prescription():
    assert collect_prescriptions("### 4.1 Incident\n\n`some_name` @incident: X/z\n") == []


# --------------------------------------------------------------------------------------------
# (7) No billing
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("flag", [["--replay"], ["-k", "3"], ["--keep"], ["-y"]])
def test_billing_flag_is_an_argparse_error(flag, capsys):
    with pytest.raises(SystemExit) as raised:
        main(["eval", "anchors", "--directive", STEM, *flag])
    assert raised.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err


def test_replay_module_does_not_import():
    with pytest.raises(ModuleNotFoundError):
        import delta_console.replay  # noqa: F401


# --------------------------------------------------------------------------------------------
# (8) The record
# --------------------------------------------------------------------------------------------


def test_build_records_even_with_findings(tmp_path, capsys):
    stripped = {**MILESTONES, 1: "# Firstpart\n\nBuild alpha_name only.\n"}
    root = _world(tmp_path, milestones=stripped)
    assert _eval(root, "--build", "B") == 2
    record = json.loads(record_path(root, "B", STEM).read_text(encoding="utf-8"))
    assert record["build"] == "B"
    assert record["directive"] == STEM
    assert record["findings"] is True
    assert [entry["tag"] for entry in record["weak"]] == ["Demo/first"]
    assert record["weak"][0]["missing"] == ["beta_name"]


def test_satellite_build_record_is_in_its_satellite_and_none_in_the_framework_root(tmp_path):
    root = _world(tmp_path)
    satellite = tmp_path / "satellite"
    satellite.mkdir()
    (root / "data" / "B" / ".ai" / "source_root").write_text(f"{satellite}\n", encoding="utf-8")
    assert _eval(root, "--build", "B") == 0
    assert record_path(satellite, "B", STEM).is_file()
    assert not record_path(root, "B", STEM).exists()


def test_record_recorded_at_is_iso_seconds_utc(tmp_path):
    path = tmp_path / "r.json"
    write_record(_report(), path, "B")
    recorded_at = json.loads(path.read_text(encoding="utf-8"))["recorded_at"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", recorded_at)
    assert datetime.fromisoformat(recorded_at).utcoffset().total_seconds() == 0


def _routed_and_unrouted(contract_tail: str) -> AnchorReport:
    contract = "### 4.1 Routed\n\n`routed_name` @produces: T/routed\n\n### 7.3 Off\n\n" + contract_tail
    golden = "1. **M1 - Firstpart (Covers Contract §4.1).**\n"
    return _report(contract=contract, golden=golden, milestones={1: "Firstpart routed_name"})


def test_scored_counts_routed_tags_alone():
    report = _routed_and_unrouted("`lost_name` @produces: T/lost\n")
    tags = _by_tag(report)
    assert tags["T/routed"].verdict == "CARRIED"
    assert tags["T/lost"].verdict == "UNROUTED"
    assert report.mean_carry == 1.0
    assert report.has_findings


def test_record_mean_carry_is_null_when_only_an_unrouted_tag_has_a_literal(tmp_path):
    contract = "### 4.1 Routed\n\nNo literal. @produces: T/prose\n\n### 7.3 Off\n\n`lost_name` @produces: T/lost\n"
    golden = "1. **M1 - Firstpart (Covers Contract §4.1).**\n"
    report = _report(contract=contract, golden=golden, milestones={1: "Firstpart"})
    path = tmp_path / "r.json"
    write_record(report, path, "B")
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["mean_carry"] is None
    assert record["unrouted"] == ["T/lost"]
    assert record["counts"]["UNROUTED"] == 1


def test_load_and_report_takes_str_directories_as_it_takes_paths(tmp_path):
    root = _world(tmp_path)
    directives = root / ".ai" / "_directives"
    milestones = root / "data" / "B" / ".ai" / "milestones"
    by_path = load_and_report(directives_dir=directives, stem=STEM, milestones_dir=milestones)
    by_str = load_and_report(directives_dir=str(directives), stem=STEM, milestones_dir=str(milestones))
    assert [(p.tag, p.verdict, p.carry) for p in by_str.prescriptions] == [
        (p.tag, p.verdict, p.carry) for p in by_path.prescriptions
    ]
    assert by_str.mean_carry == by_path.mean_carry == 1.0


def test_load_and_report_names_a_missing_sidecar(tmp_path):
    root = _world(tmp_path)
    (root / ".ai" / "_directives" / f"{STEM}.golden.md").unlink()
    with pytest.raises(FileNotFoundError, match="missing sidecar"):
        load_and_report(
            directives_dir=root / ".ai" / "_directives",
            stem=STEM,
            milestones_dir=root / "data" / "B" / ".ai" / "milestones",
        )


def test_explicit_milestones_dir_records_nothing(tmp_path):
    root = _world(tmp_path)
    milestones = root / "data" / "B" / ".ai" / "milestones"
    assert _eval(root, "--build", "B", "--milestones-dir", str(milestones)) == 0
    assert not record_path(root, "B", STEM).exists()
    assert not (root / ".ai" / "reports").exists()


def test_directive_whose_every_tag_is_prose_prints_mean_carry_na(tmp_path, capsys):
    contract = "### 4.1 Prose\n\nPlain words. @produces: T/one\nMore words. @produces: T/two\n"
    root = _world(tmp_path, contract=contract)
    assert _eval(root, "--build", "B") == 0
    assert "mean carry: n/a" in capsys.readouterr().out.splitlines()


def test_unknown_build_beside_root_milestones_exits_2_and_writes_no_record(tmp_path, capsys):
    root = _world(tmp_path, build=None)
    own = root / ".ai" / "milestones"
    own.mkdir(parents=True)
    for number, text in MILESTONES.items():
        (own / f"MILESTONE_{number}.md").write_text(text, encoding="utf-8")
    assert _eval(root) == 0  # the root's milestones grade without --build
    assert _eval(root, "--build", "nope") == 2
    assert "data/nope/.ai/milestones" in capsys.readouterr().err
    assert not record_path(root, "nope", STEM).exists()
    assert not (root / ".ai" / "reports").exists()


# --------------------------------------------------------------------------------------------
# (9), (10) Retired and isolated
# --------------------------------------------------------------------------------------------


def test_eval_carry_does_not_parse():
    with pytest.raises(SystemExit) as raised:
        parse_arguments(["eval", "carry", "--directive", STEM])
    assert raised.value.code == 2
    with pytest.raises(ModuleNotFoundError):
        import delta_console.carry  # noqa: F401


def test_anchors_imports_no_delta_console_module():
    import delta_console.anchors as module

    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.append("." * node.level + (node.module or ""))
            imported.extend(alias.name for alias in node.names)
    assert imported, "the module's imports were read"
    assert not [name for name in imported if name.startswith(("delta_console", "."))]
    for name in ("promotion", "replay", "golden_carry"):
        assert not [i for i in imported if name in i.split(".")], name


# --------------------------------------------------------------------------------------------
# (11) The threshold
# --------------------------------------------------------------------------------------------


def test_default_threshold_is_the_graders_own_and_an_explicit_one_replaces_it(tmp_path):
    half = {**MILESTONES, 1: "# Firstpart\n\nBuild alpha_name only.\n"}
    root = _world(tmp_path, milestones=half)
    milestones = str(root / "data" / "B" / ".ai" / "milestones")
    assert _WEAK_CARRY == 0.5
    assert _eval(root, "--milestones-dir", milestones) == 2
    assert _eval(root, "--milestones-dir", milestones, "--threshold", "0.4") == 0


# --------------------------------------------------------------------------------------------
# (12) Path flags (§5.2)
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("flag,dest", [("--directives-dir", "directives_dir"), ("--milestones-dir", "milestones_dir")])
def test_relative_path_flag_parses_to_the_cwd_absolute_path(tmp_path, monkeypatch, flag, dest):
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    args = parse_arguments(["eval", "anchors", "--directive", STEM, flag, "rel/dir"])
    assert getattr(args, dest) == unrelated.resolve() / "rel" / "dir"


# --------------------------------------------------------------------------------------------
# (13) Data is rendered literally (§5.3)
# --------------------------------------------------------------------------------------------

_MARKUP = "[bold]x[/bold] [a-b] [/app]"


def test_table_tag_section_and_missing_literal_print_exactly_as_given():
    p = Prescription(
        tag=f"X/{_MARKUP.replace(' ', '')}",
        section=_MARKUP,
        lineno=1,
        anchors=[Anchor(f"{_MARKUP} missing literal")],
        milestones=[1],
    )
    report = AnchorReport(stem=_MARKUP, prescriptions=[p], milestone_count=1, offset=0)
    buffer = io.StringIO()
    # A console that DOES read markup: the values are literal only because each is a `Text`.
    _render_report(Console(file=buffer, width=400), report)
    out = buffer.getvalue()
    assert p.tag in out
    assert f"§{_MARKUP}" in out
    assert f"missing: {_MARKUP} missing literal" in out
    assert f"eval anchors: {_MARKUP}" in out


def test_markup_in_a_tag_and_literal_prints_literally_through_main(tmp_path, capsys):
    contract = '### 4.1 Markup\n\n`"[bold]x[/bold] [a-b] [/app] message"` @produces: X/[a-b][/app]\n'
    root = _world(tmp_path, contract=contract)
    assert _eval(root, "--build", "B") == 2
    out = capsys.readouterr().out
    assert "X/[a-b][/app]" in out
    assert "missing: [bold]x[/bold] [a-b] [/app] message" in out


def test_every_console_of_the_eval_module_reads_no_markup():
    import delta_console.commands.eval as module

    source = Path(module.__file__).read_text(encoding="utf-8")
    calls = re.findall(r"Console\(([^)]*)\)", source)
    assert calls
    for arguments in calls:
        assert "markup=False" in arguments and "highlight=False" in arguments, arguments


# --------------------------------------------------------------------------------------------
# (14) The framework root (§4.7)
# --------------------------------------------------------------------------------------------


def test_top_level_framework_root_survives_and_a_subcommand_one_wins():
    top = parse_arguments(["--framework-root", "/top-root", "eval", "anchors", "--directive", STEM])
    assert top.framework_root == "/top-root"
    both = parse_arguments(
        ["--framework-root", "/top-root", "eval", "anchors", "--directive", STEM,
         "--framework-root", "/sub-root"]
    )  # fmt: skip
    assert both.framework_root == "/sub-root"


# --------------------------------------------------------------------------------------------
# (15), (16) The carried section
# --------------------------------------------------------------------------------------------

_CARRIED = {
    1: f"# Firstpart\n\nBuild alpha_name.\n{CARRY_HEADING}\n\nThe directive's beta_name.\n",
    2: MILESTONES[2],
}


def test_split_carried_by_value():
    assert split_carried(f"above\n{CARRY_HEADING}\nbelow") == ("above", "below")
    assert split_carried("no heading\n") == ("no heading\n", None)
    assert split_carried(f"above\n{CARRY_HEADING} (draft)\nbelow")[1] is None


def test_carried_section_is_scored_apart():
    report = _report(milestones=_CARRIED)
    first = _by_tag(report)["Demo/first"]
    assert first.carry == 0.5
    assert first.delivered == 1.0
    beta = next(a for a in first.anchors if a.text == "beta_name")
    assert not beta.found
    assert beta.carried
    assert [p.tag for p in report.weak] == ["Demo/first"]
    assert report.has_findings
    assert report.carried_files == 1
    assert report.mean_carry == 0.75
    assert report.mean_delivered == 1.0


def test_draft_heading_splits_nothing():
    draft = {
        1: "# Firstpart\n\nBuild alpha_name.\n## Carried from the directive (draft)\n\nbeta_name\n",
        2: MILESTONES[2],
    }
    report = _report(milestones=draft)
    assert report.carried_files == 0
    assert _by_tag(report)["Demo/first"].carry == 1.0


def test_offset_is_read_above_the_carried_heading():
    golden = "1. **M1 - Alphatoken (Covers Contract §4.1).**\n"
    files = {
        1: f"nothing above\n{CARRY_HEADING}\nAlphatoken below\n",
        2: "Alphatoken above\n",
    }
    report = _report(contract="### 4.1 X\n\n`some_name` @produces: T/x\n", golden=golden, milestones=files)
    assert report.offset == -1


def test_command_prints_and_records_the_carried_section(tmp_path, capsys):
    root = _world(tmp_path, milestones=_CARRIED)
    assert _eval(root, "--build", "B") == 2
    lines = capsys.readouterr().out.splitlines()
    index = lines.index("mean carry: 75.0%")
    assert lines[index + 1] == "delivered carry: 100.0% with the carried section of 1 milestone file(s)"
    assert any(line.endswith("beta_name  (in the carried section)") for line in lines)
    record = json.loads(record_path(root, "B", STEM).read_text(encoding="utf-8"))
    assert record["carried_files"] == 1
    assert record["delivered_carry"] == 1.0
    assert record["weak"][0]["in_carried"] == ["beta_name"]


def test_without_a_carried_section_output_and_record_are_as_before(tmp_path, capsys):
    half = {**MILESTONES, 1: "# Firstpart\n\nBuild alpha_name only.\n"}
    root = _world(tmp_path, milestones=half)
    assert _eval(root, "--build", "B") == 2
    out = capsys.readouterr().out
    assert "mean carry: 75.0%" in out.splitlines()
    assert "delivered" not in out
    assert "carried section" not in out
    assert "missing: beta_name" in out
    record = json.loads(record_path(root, "B", STEM).read_text(encoding="utf-8"))
    assert set(record) == {
        "build", "directive", "recorded_at", "milestone_count", "counts",
        "mean_carry", "findings", "weak", "unrouted",
    }  # fmt: skip
    assert set(record["weak"][0]) == {"tag", "carry", "milestones", "missing"}
    assert set(record["counts"]) >= set(VERDICTS)


# --------------------------------------------------------------------------------------------
# (17), (18) The directives and the record's root
# --------------------------------------------------------------------------------------------


def test_build_without_directives_dir_reads_the_roots_ai_directives(tmp_path):
    root = _world(tmp_path)
    assert not (root / "data" / "directives").exists()
    assert _eval(root, "--build", "B") == 0


def test_satellite_build_records_at_its_satellites_record_path(tmp_path, capsys):
    root = _world(tmp_path)
    satellite = tmp_path / "satellite"
    satellite.mkdir()
    (root / "data" / "B" / ".ai" / "source_root").write_text(f"{satellite}\n", encoding="utf-8")
    assert _eval(root, "--build", "B") == 0
    expected = record_path(satellite, "B", STEM)
    assert expected.is_file()
    assert f"recorded: {expected}" in capsys.readouterr().out.splitlines()


def test_factory_build_records_at_the_framework_roots_record_path(tmp_path, capsys):
    root = _world(tmp_path)
    assert _eval(root, "--build", "B") == 0
    expected = record_path(root.resolve(), "B", STEM)
    assert expected == root.resolve() / ".ai" / "reports" / "anchors" / "B" / f"{STEM}.json"
    assert expected.is_file()
    assert f"recorded: {expected}" in capsys.readouterr().out.splitlines()


# --------------------------------------------------------------------------------------------
# §4.5 (19) `resolve_offset`'s title tokens: spans of four or more, then words of five or more,
# each a case-sensitive substring of the file. Each case is a one-entry golden over files 1, 2.
# --------------------------------------------------------------------------------------------


def _one_entry_offset(title: str, first: str, second: str) -> int:
    golden = f"1. **M1 - {title} (Covers Contract §4.1).**\n"
    return resolve_offset(parse_coverage_map(golden), {1: first, 2: second})


def test_19a_four_letter_title_word_is_no_token():
    assert _one_entry_offset("Wordy Four", "Wordy", "Wordy Four") == 0


def test_19b_three_character_span_is_no_token_and_a_four_character_span_is():
    assert _one_entry_offset("Wordy `abc`", "Wordy", "Wordy abc") == 0
    assert _one_entry_offset("Wordy `abcd`", "Wordy", "Wordy abcd") == -1


def test_19c_token_matches_case_as_written():
    assert _one_entry_offset("Wordy", "wordy", "Wordy") == -1
