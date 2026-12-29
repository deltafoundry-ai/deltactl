"""Prescription carry and `eval anchors`, one test per carried case of §4.5.

Nothing here starts a process: the grader and its command read and write files under `tmp_path`.
"""

import ast
import json
import re
from pathlib import Path

import pytest

from delta_console.anchors import (
    Anchor,
    AnchorReport,
    Prescription,
    build_report,
    collect_prescriptions,
    harvest_anchors,
    load_and_report,
    parse_coverage_map,
    record_path,
    resolve_offset,
)
from delta_console.cli import main, parse_arguments

STEM = "S"
BUILD = "b1"

# (4)'s fixture: one prescription of two literals, and one in another section.
CONTRACT = """\
# S

### 4.1 Alpha
The values `alpha_name` and `beta_name` are required. @produces:S/alpha

### 4.2 Gamma
It calls `gamma_name`. @produces:S/gamma
"""
GOLDEN = """\
**Global sections:** §8

1. **M1 - Alphatoken (Covers Contract §4.1).**
2. **M2 - Gammatoken (Covers Contract §4.2).**
"""
CARRIED = {
    1: "# Alphatoken\n`alpha_name` `beta_name`\n",
    2: "# Gammatoken\n`gamma_name`\n",
}
# `beta_name` is lost: the first prescription is carried at 0.5.
HALF = {1: "# Alphatoken\n`alpha_name`\n", 2: CARRIED[2]}
HEADING = "## Carried from the directive"
SPLIT = {1: f"# Alphatoken\n`alpha_name`\n\n{HEADING}\n\n`beta_name`\n", 2: CARRIED[2]}


def write_directive(root, contract=CONTRACT, golden=GOLDEN):
    directives = root / ".ai" / "_directives"
    directives.mkdir(parents=True, exist_ok=True)
    (directives / f"{STEM}.contract.md").write_text(contract, encoding="utf-8")
    (directives / f"{STEM}.golden.md").write_text(golden, encoding="utf-8")
    return directives


def write_milestones(directory, milestones):
    directory.mkdir(parents=True, exist_ok=True)
    for number, text in milestones.items():
        (directory / f"MILESTONE_{number}.md").write_text(text, encoding="utf-8")
    return directory


def build_milestones(root):
    return root / "data" / BUILD / ".ai" / "milestones"


def framework(tmp_path, milestones=CARRIED, contract=CONTRACT, golden=GOLDEN):
    root = (tmp_path / "root").resolve()
    write_directive(root, contract, golden)
    write_milestones(build_milestones(root), milestones)
    return root


def anchors_cli(root, *extra, build=BUILD):
    argv = ["--framework-root", str(root), "eval", "anchors", "--directive", STEM]
    if build is not None:
        argv += ["--build", build]
    return main([*argv, *extra])


def read_record(root, build=BUILD):
    return json.loads(record_path(root, build, STEM).read_text(encoding="utf-8"))


def report_of(milestones, contract=CONTRACT, golden=GOLDEN):
    return build_report(
        stem=STEM, contract_text=contract, golden_text=golden, milestones=milestones
    )


def golden_of(*titles):
    return "".join(
        f"{n}. **M{n} - {title} (Covers Contract §4.{n}).**\n"
        for n, title in enumerate(titles, 1)
    )


def offset_of(golden, milestones):
    return resolve_offset(parse_coverage_map(golden), milestones)


# --- (1) Harvesting ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "anchors"),
    [
        (
            '`f"could not open {path}: permission was denied"`',
            ["could not open", ": permission was denied"],
        ),
        ("`alpha_name` @produces:S/x `beta_name`", ["alpha_name"]),
        ("`alpha_name` @incident: `beta_name`", ["alpha_name"]),
        ('`"the run_script call failed badly"`', ["the run_script call failed badly"]),
        ("`word` `Path` `Something`", []),
        ("`_private` `WORKDIR`", ["_private", "WORKDIR"]),
        ('`f"phase {p} took {type(raw).__name__} ok"`', ["__name__"]),
        ("`Path(x).write_text(content)`", ["write_text"]),
        (
            "`build_report(stem)` `framework.run_script` `record_path`",
            ["build_report", "framework.run_script", "record_path"],
        ),
        ('`` _TAG_RE = re.compile(r"@" r"produces:x") ``', ["_TAG_RE", "re.compile"]),
        ('`f"{a} was left untouched by {b}"`', ["was left untouched by"]),
        ('`x == "" or x == "API Overloaded now"`', ["API Overloaded now"]),
        ('it said "a long sentence of plain prose words" and the coder\'s note', []),
    ],
)
def test_case_01_harvested_literals(line, anchors):
    assert harvest_anchors(line) == anchors


def test_case_01_an_incident_in_the_block_cuts_only_its_own_line():
    contract = "`alpha_name` @incident: `gone_name`\n`beta_name` too\n@produces:S/block\n"

    (prescription,) = collect_prescriptions(contract)

    assert [anchor.text for anchor in prescription.anchors] == ["alpha_name", "beta_name"]


# --- (2) The coverage map ------------------------------------------------------------------------


@pytest.mark.parametrize("written", ["§4.1-4.3", "§4.1–4.3", "§4.1—4.3", "§4.1-§4.3"])
def test_case_02_a_range_routes_every_section_it_spans(written):
    cmap = parse_coverage_map(f"1. **M1 - Range (Covers Contract {written}).**\n")

    assert [cmap.route(section) for section in ("4.1", "4.2", "4.3")] == [[1], [1], [1]]
    assert cmap.route("4.4") == []
    assert cmap.route("4") == [1]
    assert cmap.route("4.2.7") == [1]


def test_case_02_a_range_that_cannot_expand_invents_no_section():
    cmap = parse_coverage_map("1. **M1 - Range (Covers Contract §4.1-5.3).**\n")

    assert cmap.per_milestone == {1: ["4.1", "5.3"]}
    assert cmap.route("4.2") == []


def test_case_02_covering_is_by_whole_components():
    cmap = parse_coverage_map(
        "**Global sections:** §5.20\n"
        "1. **M1 - One (Covers Contract §4.1).**\n"
        "2. **M2 - Ten (Covers Contract §4.10).**\n"
    )

    assert cmap.route("4.10") == [2]
    assert cmap.route("4.11") == []
    assert cmap.route("4.1.2") == [1]
    assert cmap.route("5.2") == []

    narrow = parse_coverage_map("**Global sections:** §5.2\n1. **M1 - One (x).**\n")
    assert narrow.route("5.20") == []


def test_case_02_every_reference_counts_and_the_first_globals_hold():
    cmap = parse_coverage_map(
        "**Global sections:** §5.2\n"
        "1. **M1 - Five (Covers Contract §4.5; revises §4.3's shape).**\n"
        "2. **M2 - Three (Covers Contract §4.3).**\n"
        "Later prose names **Global sections:** §9 again.\n"
    )

    assert cmap.route("4.5") == [1]
    assert cmap.route("4.3") == [1, 2]
    assert cmap.globals == ["5.2"]
    assert cmap.route("5.2.1") == [1, 2]
    assert cmap.route("5") == [1, 2]
    assert cmap.route("9") == []


def test_case_02_a_wrapped_clause_covers_its_first_line_only():
    cmap = parse_coverage_map(
        "1. **M1 - Wrapped (Covers Contract §4.1 +\n   §4.2).**\n"
    )

    assert cmap.per_milestone == {1: ["4.1"]}
    assert cmap.titles == {1: "Wrapped"}


# --- (3) The offset ------------------------------------------------------------------------------


def test_case_03_the_offset_is_read_from_content():
    files = {1: "other", 2: "other", 3: "Alphatoken", 4: "Betatoken"}

    assert offset_of(golden_of("Alphatoken", "Betatoken"), files) == -2


def test_case_03_a_tie_on_titles_is_broken_by_tokens():
    golden = golden_of("Alphabet `tokenone` `tokentwo`", "Zulu `tokenthree`")
    files = {1: "tokenone", 2: "tokenone tokentwo tokenthree", 3: "tokenthree"}

    assert offset_of(golden, files) == -1


def test_case_03_a_token_present_counts_once():
    files = {1: "Alphaword " * 5, 2: "Alphaword Betaword"}

    assert offset_of(golden_of("Alphaword Betaword"), files) == -1


def test_case_03_a_full_tie_goes_to_the_greater_offset():
    assert offset_of(golden_of("Alphaword"), {1: "Alphaword", 2: "Alphaword"}) == 0


def test_case_03_an_unalignable_corpus_raises():
    with pytest.raises(ValueError, match="cannot align golden ordinals"):
        offset_of(golden_of("Alphaword", "Betaword"), {1: "nothing", 2: "here"})


@pytest.mark.parametrize(("matched", "aligns"), [(4, True), (3, False)])
def test_case_03_nine_routable_titles_need_four_matches(matched, aligns):
    golden = golden_of(*(f"Topic0{n}" for n in range(1, 10)))
    files = {n: f"Topic0{n}" if n <= matched else "nothing" for n in range(1, 10)}

    if aligns:
        assert offset_of(golden, files) == 0
    else:
        with pytest.raises(ValueError, match="cannot align"):
            offset_of(golden, files)


def test_case_03_one_routable_title_matching_nothing_raises():
    with pytest.raises(ValueError, match="cannot align"):
        offset_of(golden_of("Alphaword"), {1: "nothing"})


# --- (4) Weak prescriptions ----------------------------------------------------------------------


def test_case_04_lost_literals_make_one_prescription_weak():
    report = report_of({1: "# Alphatoken\n", 2: CARRIED[2]})

    assert [p.tag for p in report.weak] == ["S/alpha"]
    assert report.prescriptions[1].verdict == "CARRIED"


def test_case_04_weak_is_sorted_by_carry_then_line():
    contract = (
        "### 4.1 Alpha\n"
        "`one_name` `two_name` @produces:S/half\n"
        "`three_name` @produces:S/first\n"
        "`four_name` @produces:S/second\n"
    )
    report = report_of(
        {1: "Alphatoken one_name"}, contract=contract, golden=golden_of("Alphatoken")
    )

    assert [p.tag for p in report.weak] == ["S/first", "S/second", "S/half"]
    report.weak_threshold = 0.4
    assert [p.tag for p in report.weak] == ["S/first", "S/second"]


# --- (5) Distinctiveness and topic presence ------------------------------------------------------


def graded(contract, milestone="Alphatoken", section="4.1"):
    return report_of(
        {1: milestone},
        contract=f"### {section} Head\n{contract}",
        golden=golden_of("Alphatoken"),
    )


def test_case_05_a_shared_anchor_scores_for_neither_and_no_literal_is_prose():
    report = graded(
        "`shared_name` @produces:S/a\n`shared_name` @produces:S/b\n\nwords @produces:S/c\n",
        milestone="Alphatoken shared_name",
    )

    assert [p.verdict for p in report.prescriptions] == ["SHARED", "SHARED", "PROSE"]
    assert [p.carry for p in report.prescriptions] == [None, None, None]


@pytest.mark.parametrize(
    ("milestone", "verdict"),
    [("Alphatoken Retry then BACKOFF", "PARTIAL"), ("Alphatoken retry alone", "DARK")],
)
def test_case_05_topic_presence_turns_dark_into_partial(milestone, verdict):
    report = graded("`lost_name` @produces:S/retry.backoff\n", milestone=milestone)

    assert report.prescriptions[0].verdict == verdict


def test_case_05_the_whole_leaf_is_read():
    report = graded("`lost_name` @produces:X/LongName.contract\n", "Alphatoken contract")

    assert report.prescriptions[0].verdict == "DARK"


def test_case_05_two_tags_on_one_line_each_score_its_anchor():
    report = graded("`one_name` @produces:S/a @produces:S/b\n", "Alphatoken one_name")

    assert [(p.tag, p.verdict) for p in report.prescriptions] == [
        ("S/a", "CARRIED"),
        ("S/b", "CARRIED"),
    ]


def test_case_05_an_uncovered_section_without_a_distinctive_anchor_is_no_finding():
    report = graded(
        "words @produces:S/a\n`same_name` @produces:S/b\n`same_name` @produces:S/c\n",
        section="7.7",
    )

    assert [p.verdict for p in report.prescriptions] == ["PROSE", "SHARED", "SHARED"]
    assert report.has_findings is False


# --- (6) Tags ------------------------------------------------------------------------------------


def test_case_06_only_a_tag_line_is_a_prescription():
    contract = (
        '`_TAG_RE = re.compile(r"@" r"produces:\\s*([A-Za-z][^\\s`]*)")`\n'
        "\n"
        '`r"@produces:\\s*(\\S+)"`\n'
        "\n"
        "@incident: S/old\n"
        "\n"
        "`one_name` @produces:X/y\n"
    )

    assert [p.tag for p in collect_prescriptions(contract)] == ["X/y"]


# --- (7), (9) Retired surfaces -------------------------------------------------------------------


@pytest.mark.parametrize("flags", [["--replay"], ["-k", "3"], ["--keep"], ["-y"]])
def test_case_07_a_replay_flag_is_an_argparse_error(capsys, flags):
    with pytest.raises(SystemExit) as exit_info:
        main(["eval", "anchors", "--directive", STEM, *flags])

    assert exit_info.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err


def test_case_07_there_is_no_replay_module():
    with pytest.raises(ModuleNotFoundError):
        import delta_console.replay  # noqa: F401


def test_case_09_eval_carry_does_not_parse(capsys):
    with pytest.raises(SystemExit) as exit_info:
        parse_arguments(["eval", "carry"])

    assert exit_info.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


# --- (8) The record ------------------------------------------------------------------------------


def test_case_08_a_build_is_recorded_even_with_findings(tmp_path):
    root = framework(tmp_path, HALF)

    assert anchors_cli(root) == 2

    record = read_record(root)
    assert record["build"] == BUILD
    assert record["directive"] == STEM
    assert record["findings"] is True
    assert [entry["tag"] for entry in record["weak"]] == ["S/alpha"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", record["recorded_at"])


def test_case_08_a_satellite_build_records_in_its_satellite(tmp_path):
    root = framework(tmp_path, HALF)
    satellite = tmp_path / "satellite"
    satellite.mkdir()
    (root / "data" / BUILD / ".ai" / "source_root").write_text(f"{satellite}\n", encoding="utf-8")

    assert anchors_cli(root) == 2

    assert record_path(satellite, BUILD, STEM).is_file()
    assert not (root / ".ai" / "reports").exists()


def test_case_08_nothing_scored_records_a_null_mean(tmp_path):
    contract = "### 9.9 Nowhere\n`one_name` @produces:S/lost\n"
    root = framework(tmp_path, contract=contract)

    assert anchors_cli(root) == 2

    record = read_record(root)
    assert record["mean_carry"] is None
    assert record["unrouted"] == ["S/lost"]


def test_case_08_an_unrouted_tag_is_not_scored():
    contract = CONTRACT.replace("### 4.2", "### 9.9")

    report = report_of(CARRIED, contract=contract)

    assert [p.verdict for p in report.prescriptions] == ["CARRIED", "UNROUTED"]
    assert report.mean_carry == 1.0


def test_case_08_str_directories_grade_as_paths_do(tmp_path):
    root = framework(tmp_path, HALF)
    directives, milestones = root / ".ai" / "_directives", build_milestones(root)

    as_paths = load_and_report(
        directives_dir=directives, stem=STEM, milestones_dir=milestones
    )
    as_strings = load_and_report(
        directives_dir=str(directives), stem=STEM, milestones_dir=str(milestones)
    )

    assert as_strings == as_paths
    assert as_paths.mean_carry == 0.75


def test_case_08_an_explicit_milestones_dir_records_nothing(tmp_path, capsys):
    root = framework(tmp_path, HALF)

    assert anchors_cli(root, "--milestones-dir", str(build_milestones(root))) == 2

    assert not (root / ".ai" / "reports").exists()
    assert "recorded:" not in capsys.readouterr().out


def test_case_08_all_prose_prints_no_mean(tmp_path, capsys):
    root = framework(tmp_path, contract="### 4.1 Alpha\nwords only @produces:S/prose\n")

    assert anchors_cli(root) == 0

    assert "mean carry: n/a" in capsys.readouterr().out.splitlines()


def test_case_08_a_missing_build_never_falls_back_to_the_root(tmp_path, capsys):
    root = framework(tmp_path)
    write_milestones(root / ".ai" / "milestones", CARRIED)

    assert anchors_cli(root, build="nope") == 2

    assert "data/nope/.ai/milestones" in capsys.readouterr().err
    assert not (root / ".ai" / "reports").exists()


# --- (10) Boundaries -----------------------------------------------------------------------------


def test_case_10_anchors_imports_no_console_module():
    source = Path(__file__).resolve().parent.parent / "delta_console" / "anchors.py"
    imported = []
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported += [node.module, *(f"{node.module}.{a.name}" for a in node.names)]

    assert imported
    parts = {part for name in imported for part in name.split(".")}
    for name in ("delta_console", "promotion", "replay", "golden_carry"):
        assert name not in parts


# --- (11)–(14) The command -----------------------------------------------------------------------


def test_case_11_the_default_threshold_and_an_override(tmp_path):
    root = framework(tmp_path, HALF)

    assert anchors_cli(root) == 2
    assert [entry["carry"] for entry in read_record(root)["weak"]] == [0.5]
    assert anchors_cli(root, "--threshold", "0.4") == 0
    assert read_record(root)["weak"] == []


@pytest.mark.parametrize("flag", ["--directives-dir", "--milestones-dir"])
def test_case_12_a_relative_directory_is_made_absolute(tmp_path, monkeypatch, flag):
    monkeypatch.chdir(tmp_path)

    args = parse_arguments(["eval", "anchors", "--directive", STEM, flag, "rel/dir"])

    assert getattr(args, flag[2:].replace("-", "_")) == tmp_path.resolve() / "rel" / "dir"


def test_case_13_markup_in_data_is_printed_as_given(tmp_path, monkeypatch, capsys):
    markup = "[bold]x[/bold] [a-b] [/app]"
    prescription = Prescription(
        f"tag {markup}", f"sec {markup}", 1, [Anchor(f"lit {markup}")], [1], False
    )
    report = AnchorReport(STEM, [prescription], 1, 0)
    monkeypatch.setattr("delta_console.commands.eval.load_and_report", lambda **_: report)
    monkeypatch.setenv("COLUMNS", "250")

    assert anchors_cli(tmp_path, "--milestones-dir", str(tmp_path), build=None) == 2

    out = capsys.readouterr().out
    for value in (f"tag {markup}", f"sec {markup}", f"lit {markup}"):
        assert value in out


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [("/top-root", None, "/top-root"), ("/top-root", "/leaf-root", "/leaf-root"), (None, None, None)],
)
def test_case_14_the_framework_root_flag(before, after, expected):
    argv = [
        *(["--framework-root", before] if before else []),
        "eval",
        "anchors",
        "--directive",
        STEM,
        *(["--framework-root", after] if after else []),
    ]

    assert parse_arguments(argv).framework_root == expected


# --- (15), (16) The carried section --------------------------------------------------------------


def test_case_15_the_carried_section_is_scored_apart():
    report = report_of(SPLIT)

    (weak,) = report.weak
    assert (weak.carry, weak.delivered) == (0.5, 1.0)
    beta = next(anchor for anchor in weak.anchors if anchor.text == "beta_name")
    assert (beta.found, beta.carried) == (False, True)
    assert report.has_findings is True
    assert report.carried_files == 1
    assert (report.mean_carry, report.mean_delivered) == (0.75, 1.0)


def test_case_15_only_the_exact_heading_splits():
    text = SPLIT[1].replace(HEADING, f"{HEADING} (draft)")

    report = report_of({1: text, 2: CARRIED[2]})

    assert report.carried_files == 0
    assert report.prescriptions[0].carry == 1.0


def test_case_15_the_offset_is_read_above_the_heading():
    files = {1: f"# Other\n\n{HEADING}\nAlphatoken\n", 2: "# Alphatoken\n"}

    assert report_of(files, golden=golden_of("Alphatoken")).offset == -1


def test_case_15_the_command_prints_and_records_the_delivery(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    root = framework(tmp_path, SPLIT)

    assert anchors_cli(root) == 2

    out = capsys.readouterr().out
    lines = out.splitlines()
    after_mean = lines[lines.index("mean carry: 75.0%") + 1]
    assert after_mean == "delivered carry: 100.0% with the carried section of 1 milestone file(s)"
    assert "beta_name  (in the carried section)" in out
    record = read_record(root)
    assert record["carried_files"] == 1
    assert record["delivered_carry"] == 1.0
    assert record["weak"][0]["in_carried"] == ["beta_name"]


def test_case_16_with_no_carried_section_nothing_mentions_one(tmp_path, capsys):
    root = framework(tmp_path, HALF)

    assert anchors_cli(root) == 2

    out = capsys.readouterr().out
    assert "beta_name" in out
    assert "delivered" not in out
    assert "carried section" not in out
    record = read_record(root)
    assert set(record) == {
        "build",
        "directive",
        "recorded_at",
        "milestone_count",
        "counts",
        "mean_carry",
        "findings",
        "weak",
        "unrouted",
    }
    assert set(record["weak"][0]) == {"tag", "carry", "milestones", "missing"}


# --- (17), (18) Defaults under --build -----------------------------------------------------------


def test_case_17_directives_default_to_the_framework_root(tmp_path, capsys):
    root = framework(tmp_path)
    assert not (root / "data" / "directives").exists()

    assert anchors_cli(root) == 0

    assert "mean carry: 100.0%" in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize("satellite_build", [True, False], ids=["satellite", "factory"])
def test_case_18_the_record_destination(tmp_path, capsys, satellite_build):
    root = framework(tmp_path)
    records_root = root
    if satellite_build:
        records_root = tmp_path / "satellite"
        records_root.mkdir()
        source = root / "data" / BUILD / ".ai" / "source_root"
        source.write_text(f"{records_root}\n", encoding="utf-8")

    assert anchors_cli(root) == 0

    path = record_path(records_root, BUILD, STEM)
    assert path.is_file()
    assert f"recorded: {path}" in capsys.readouterr().out.splitlines()


# --- (19) Title tokens ---------------------------------------------------------------------------


def test_case_19a_a_word_of_four_letters_is_no_token():
    assert offset_of(golden_of("Wordy Four"), {1: "Wordy", 2: "Wordy Four"}) == 0


@pytest.mark.parametrize(("span", "offset"), [("abc", 0), ("abcd", -1)])
def test_case_19b_a_span_of_four_characters_is_a_token(span, offset):
    files = {1: "Wordy", 2: f"Wordy {span}"}

    assert offset_of(golden_of(f"Wordy `{span}`"), files) == offset


def test_case_19c_tokens_match_case_as_written():
    assert offset_of(golden_of("Wordy"), {1: "wordy", 2: "Wordy"}) == -1


def test_case_03_with_no_title_token_any_routable_offset_stands():
    assert offset_of("1. **M1 - Ab (Covers Contract §4.1).**\n", {1: "x"}) == 0


def test_a_headings_trailing_dot_is_dropped():
    [found] = collect_prescriptions("## 4.5. Title\n`some_name` @" + "produces: X/a\n")
    assert found.section == "4.5"


def test_a_missing_sidecar_is_refused_by_name(tmp_path):
    directives = write_directive(tmp_path)
    (directives / f"{STEM}.golden.md").unlink()
    with pytest.raises(FileNotFoundError, match="^missing sidecar: "):
        load_and_report(directives_dir=directives, stem=STEM, milestones_dir=tmp_path)


# --- (20), (21) Masking --------------------------------------------------------------------------


def test_case_20_a_map_quoted_in_code_is_no_map():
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


def test_case_20_three_backticks_open_a_fence_whatever_follows_them():
    golden = (
        "1. **M1 - One (Covers Contract §4.1).**\n"
        "``` a `quoted` block\n"
        "2. **M2 - Fenced (Covers Contract §4.8).**\n"
        "```\n"
        "3. **M3 - Third (Covers Contract §4.3).**\n"
    )

    assert set(parse_coverage_map(golden).per_milestone) == {1, 3}


def test_case_20_any_fence_line_closes_a_fence_and_an_unclosed_one_runs_on():
    golden = (
        "1. **M1 - One (Covers Contract §4.1).**\n"
        "````\n"
        "2. **M2 - Fenced (Covers Contract §4.8).**\n"
        "```python\n"
        "3. **M3 - Third (Covers Contract §4.3).**\n"
        "```\n"
        "4. **M4 - Never closed (Covers Contract §4.4).**\n"
    )

    assert set(parse_coverage_map(golden).per_milestone) == {1, 3}


def test_case_21_an_unclosed_backtick_hides_no_later_entry():
    golden = (
        "1. **M1 - Stray ` tick (Covers Contract §4.1).**\n"
        "2. **M2 - Plain (Covers Contract §4.2).**\n"
        "3. **M3 - Paired `span` (Covers Contract §4.3).**\n"
    )

    assert set(parse_coverage_map(golden).per_milestone) == {1, 2, 3}
