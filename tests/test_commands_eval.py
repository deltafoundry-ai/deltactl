"""The `eval` command module (DeltaConsoleCycle §4.7 REQUIRED 1–3, §5.2's `~/x` case)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from delta_console import cli
from delta_console.cli import CommandRegistry, build_parser, main, parse_arguments
from delta_console.commands import eval as eval_module

_HELP = "carry checks of a plan's milestones ($0)"
_RETIRED = ("size", "verify", "isolate", "diverge", "review", "compare", "route", "carry")


def test_register_gives_the_eval_group_exactly_anchors():
    _, registry = build_parser()
    assert isinstance(registry, CommandRegistry)
    eval_module.register(registry)
    assert set(registry.group("eval").names()) == {"anchors"}
    assert registry.group("eval").help == _HELP


def test_parse_arguments_hands_the_handler_through():
    args = parse_arguments(["eval", "anchors", "--directive", "S"])
    assert args._handler is eval_module._cmd_eval_anchors
    assert args.directive == "S"
    assert args.golden is False


def test_top_level_help_lists_eval_with_its_help(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit):
        main(["--help"])
    out = capsys.readouterr().out
    assert re.search(r"^\s+eval\s+" + re.escape(_HELP) + r"\s*$", out, re.MULTILINE), out


def test_eval_help_names_anchors_and_no_retired_command(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit):
        main(["eval", "--help"])
    out = capsys.readouterr().out
    assert "{anchors}" in out
    assert re.search(r"^[ \t]+anchors\s", out, re.MULTILINE)
    for name in _RETIRED:
        assert not re.search(rf"^[ \t]+{name}\b", out, re.MULTILINE), name
        assert not re.search(rf"[{{,]{name}[,}}]", out), name


def test_cli_has_no_eval_handler():
    assert not hasattr(cli, "_cmd_eval_anchors")


@pytest.mark.parametrize("flag,dest", [("--directives-dir", "directives_dir"), ("--milestones-dir", "milestones_dir")])
def test_home_relative_path_flag_parses_to_the_homes_path(tmp_path, monkeypatch, flag, dest):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    args = parse_arguments(["eval", "anchors", "--directive", "S", flag, "~/x"])
    value = getattr(args, dest)
    assert value.is_absolute()
    assert value == (home / "x").resolve()


def test_abs_path_resolves_a_relative_value_against_the_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert eval_module._abs_path("rel/dir") == Path.cwd() / "rel" / "dir"


def test_golden_parses_and_writes_no_record(tmp_path):
    root = tmp_path / "fw"
    directives = root / ".ai" / "_directives"
    directives.mkdir(parents=True)
    (directives / "S.contract.md").write_text("### 4.1 X\n\n`some_name` @produces: T/x\n")
    (directives / "S.golden.md").write_text("1. **M1 - Firstpart (Covers Contract §4.1).**\n")
    milestones = root / "data" / "B" / ".ai" / "milestones"
    milestones.mkdir(parents=True)
    (milestones / "MILESTONE_1.md").write_text("Firstpart some_name\n", encoding="utf-8")
    argv = ["--framework-root", str(root), "eval", "anchors", "--directive", "S", "--build", "B"]
    assert parse_arguments([*argv, "--golden"]).golden is True
    main([*argv, "--golden"])
    assert not (root / ".ai" / "reports").exists()
    assert main(argv) == 0  # without --golden, the same build records
    assert (root / ".ai" / "reports" / "anchors" / "B" / "S.json").is_file()


def test_no_milestones_names_both_flags(tmp_path, capsys):
    root = tmp_path / "fw"
    root.mkdir()
    assert main(["--framework-root", str(root), "eval", "anchors", "--directive", "S"]) == 2
    err = capsys.readouterr().err
    assert "--milestones-dir" in err and "--build" in err


# --------------------------------------------------------------------------------------------
# `eval anchors --golden`: the golden value carry (DeltaConsoleCycle §4.6, §5.3), by value
# --------------------------------------------------------------------------------------------

_BOUNDARIES = ("claude", "docker", "poetry")
_ENTRY = "1. **M1 - Alphapart (Covers Contract §4.1).**"
_ENTRY_2 = "2. **M2 - Betapart (Covers Contract §4.2).**"


@pytest.fixture(autouse=True)
def _no_boundaries(monkeypatch):
    """A stray `claude`/`docker`/`poetry` subprocess fails at once."""
    import subprocess

    real = subprocess.Popen.__init__

    def guarded(self, args, *rest, **kwargs):
        argv0 = args[0] if isinstance(args, (list, tuple)) else str(args).split()[0]
        if Path(str(argv0)).name in _BOUNDARIES:
            raise AssertionError(f"test reached the {argv0} boundary")
        return real(self, args, *rest, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", guarded)


def _golden_world(tmp_path: Path, golden: str, milestones: dict[int, str]) -> Path:
    """A framework root: `S.golden.md` under `.ai/_directives`, the milestones under build B."""
    root = tmp_path / "fw"
    directives = root / ".ai" / "_directives"
    directives.mkdir(parents=True)
    (directives / "S.golden.md").write_text(golden, encoding="utf-8")
    target = root / "data" / "B" / ".ai" / "milestones"
    target.mkdir(parents=True)
    for number, text in milestones.items():
        (target / f"MILESTONE_{number}.md").write_text(text, encoding="utf-8")
    return root


def _golden_eval(root: Path, *extra: str) -> int:
    argv = ["--framework-root", str(root), "eval", "anchors", "--directive", "S", "--build", "B"]
    return main([*argv, "--golden", *extra])


def _out_lines(capsys) -> list[str]:
    return capsys.readouterr().out.splitlines()


def test_golden_5_weak_bullet_prints_its_missing_values_and_exits_2(tmp_path, capsys):
    golden = f"{_ENTRY} Builds `alpha_value` and `beta_value`.\n"
    root = _golden_world(tmp_path, golden, {1: "Alphapart builds alpha_value.\n"})
    assert _golden_eval(root) == 2
    lines = _out_lines(capsys)
    assert "M1 → file 1: 50% of 2  WEAK" in lines
    assert "        missing: beta_value" in lines


def test_golden_6_exits_0_when_every_bullet_carries(tmp_path, capsys):
    golden = f"{_ENTRY} Builds `alpha_value` and `beta_value`.\n"
    root = _golden_world(tmp_path, golden, {1: "Alphapart builds alpha_value and beta_value.\n"})
    assert _golden_eval(root) == 0
    lines = _out_lines(capsys)
    assert "M1 → file 1: 100% of 2  ok" in lines
    assert not [line for line in lines if "FINDINGS" in line]


_FIVE = f"{_ENTRY} `one_value` `two_value` `three_value` `four_value` `five_value`.\n"
_THREE_OF_FIVE = {1: "Alphapart: one_value two_value three_value.\n"}


def test_golden_10_default_threshold_is_0_7(tmp_path, capsys):
    root = _golden_world(tmp_path, _FIVE, _THREE_OF_FIVE)
    assert _golden_eval(root) == 2
    assert "M1 → file 1: 60% of 5  WEAK" in _out_lines(capsys)


def test_golden_10_given_threshold_replaces_0_7(tmp_path, capsys):
    root = _golden_world(tmp_path, _FIVE, _THREE_OF_FIVE)
    assert _golden_eval(root, "--threshold", "0.5") == 0
    assert "M1 → file 1: 60% of 5  ok" in _out_lines(capsys)


@pytest.mark.parametrize("satellite", [False, True])
@pytest.mark.parametrize("held", ["alpha_value", "nothing"])
def test_golden_11_writes_no_record_with_findings_and_without(tmp_path, capsys, held, satellite):
    golden = f"{_ENTRY} Builds `alpha_value`.\n"
    root = _golden_world(tmp_path, golden, {1: f"Alphapart {held}\n"})
    sat = tmp_path / "satellite"
    sat.mkdir()
    if satellite:
        (root / "data" / "B" / ".ai" / "source_root").write_text(f"{sat}\n", encoding="utf-8")
    expected = 0 if held == "alpha_value" else 2
    assert _golden_eval(root) == expected
    out = capsys.readouterr().out
    assert "recorded:" not in out
    assert "golden carry" in out
    assert not (root / ".ai" / "reports").exists()
    assert not (sat / ".ai" / "reports").exists()


def test_golden_12e_tests_clause_reaching_one_of_three(tmp_path, capsys):
    golden = (
        f"{_ENTRY} Builds `alpha_value`. "
        "Tests (one test per case): `case_one`, `case_two`, `case_three`.\n"
    )
    milestone = "Alphapart builds alpha_value, case_two, case_three.\n\n### Tests\n- case_one\n"
    root = _golden_world(tmp_path, golden, {1: milestone})
    assert _golden_eval(root) == 2
    lines = _out_lines(capsys)
    assert "M1 → file 1: 100% of 4  ok" in lines
    assert "      tests: 33% of 3  DROPPED" in lines
    assert "        not in the test list: case_two" in lines
    assert "        not in the test list: case_three" in lines
    assert lines[-1].startswith("golden carry FINDINGS — 0 weak, 1 tests dropped, 0 unrouted")


def test_golden_12f_five_value_clause_dropping_one_is_dropped_at_0_8(tmp_path, capsys):
    from delta_console.golden_carry import load_and_score

    golden = (
        f"{_ENTRY} Builds the reader. Tests (one test per case): `alpha_case`, `beta_case`, "
        "`gamma_case`, `delta_case`, `M2`.\n"
    )
    milestone = (
        "Alphapart\n\n### Tests\n- alpha_case\n- beta_case\n- gamma_case\n- delta_case\n"
    )
    root = _golden_world(tmp_path, golden, {1: milestone})
    report = load_and_score(
        directives_dir=root / ".ai" / "_directives",
        stem="S",
        milestones_dir=root / "data" / "B" / ".ai" / "milestones",
    )
    (entry,) = report.milestones
    assert entry.tests_carry == 0.8
    assert entry.tests_missing == ["M2"]
    assert report.tests_dropped == [entry]
    assert _golden_eval(root) == 2
    lines = _out_lines(capsys)
    assert "      tests: 80% of 5  DROPPED" in lines
    assert "        not in the test list: M2" in lines


_MARKUP_VALUES = ("[bold]x[/bold]", "[a-b]", "[/app]")


def test_golden_14_bracketed_missing_values_print_exactly_as_given(tmp_path, capsys):
    spans = " ".join(f"`{value}`" for value in _MARKUP_VALUES)
    golden = f"{_ENTRY} Builds {spans}.\n"
    root = _golden_world(tmp_path, golden, {1: "Alphapart\n"})
    assert _golden_eval(root) == 2
    lines = _out_lines(capsys)
    for value in _MARKUP_VALUES:
        assert f"        missing: {value}" in lines


def test_golden_14_renderer_prints_values_literally_on_a_markup_console():
    import io

    from rich.console import Console

    from delta_console.golden_carry import GoldenCarryReport, MilestoneCarry

    entry = MilestoneCarry(
        ordinal=1, file=1, title="t", values=list(_MARKUP_VALUES),
        missing=list(_MARKUP_VALUES), carry=0.0,
    )  # fmt: skip
    report = GoldenCarryReport(stem="[bold]S[/bold]", offset=0, milestones=[entry])
    buffer = io.StringIO()
    # A console that DOES read markup: the values are literal only because each is a `Text`.
    eval_module._render_golden(Console(file=buffer, width=400), report)
    out = buffer.getvalue()
    assert "[bold]S[/bold]: golden carry 0% pooled over 3 value(s) in 1 bullet(s)" in out
    for value in _MARKUP_VALUES:
        assert f"missing: {value}" in out


_CLAUSE_3 = "Tests (one test per case): `case_one`, `case_two`, `case_three`."


def test_golden_15a_values_only_in_the_acceptance_criteria_are_a_note(tmp_path, capsys):
    from delta_console.golden_carry import score

    golden = f"{_ENTRY} Builds the reader. {_CLAUSE_3}\n"
    milestone = (
        "Alphapart\n\n### Specification: Reader Unit Tests\n- the reader parses its input\n\n"
        "**Acceptance Criteria:**\n- case_one, case_two, case_three\n"
    )
    report = score("S", golden, {1: milestone})
    (entry,) = report.milestones
    assert entry.tests_ac_only == ["case_one", "case_two", "case_three"]
    assert entry.tests_missing == []
    assert entry.tests_carry == 1.0
    assert report.tests_ac_only == [entry]
    assert report.tests_dropped == []
    root = _golden_world(tmp_path, golden, {1: milestone})
    assert _golden_eval(root) == 0
    lines = _out_lines(capsys)
    assert "      tests: 100% of 3  AC-ONLY" in lines
    for value in ("case_one", "case_two", "case_three"):
        assert f"        only in the acceptance criteria: {value}" in lines
    assert lines[-1] == (
        "note — 1 bullet(s) with Tests-clause values only in the acceptance criteria."
    )


def test_golden_15e_missing_value_beside_an_ac_only_one(tmp_path, capsys):
    from delta_console.golden_carry import score

    golden = f"{_ENTRY} Builds the reader. {_CLAUSE_3}\n"
    milestone = (
        "Alphapart\n\n### Specification: Reader Unit Tests\n- case_two\n\n"
        "**Acceptance Criteria:**\n- case_one\n"
    )
    (entry,) = score("S", golden, {1: milestone}).milestones
    assert entry.tests_missing == ["case_three"]
    assert entry.tests_ac_only == ["case_one"]
    root = _golden_world(tmp_path, golden, {1: milestone})
    assert _golden_eval(root) == 2
    lines = _out_lines(capsys)
    dropped = lines.index("      tests: 67% of 3  DROPPED")
    assert "        only in the acceptance criteria: case_one" in lines[dropped + 1 :]


@pytest.mark.parametrize(
    "pointer",
    [
        "- Implement tests satisfying Contract §7.1 items (7), (8), (9), (10).",
        "- Implement the required properties from Contract §7.1.",
    ],
)
def test_golden_16a_test_spec_pointing_at_the_contract_is_a_finding(tmp_path, capsys, pointer):
    from delta_console.golden_carry import score

    golden = f"{_ENTRY} Builds the reader. Tests (one test per case): `case_one`.\n"
    milestone = (
        f"Alphapart\n\n### Specification: Reader Unit Tests\n{pointer}\n\n"
        "**Verification:**\n- case_one is checked\n"
    )
    (entry,) = score("S", golden, {1: milestone}).milestones
    assert entry.tests_pointer == pointer
    root = _golden_world(tmp_path, golden, {1: milestone})
    assert _golden_eval(root) == 2
    lines = _out_lines(capsys)
    assert f"      tests: POINTER — the test spec points at the contract: {pointer}" in lines
    assert lines[-1] == (
        "golden carry FINDINGS — 0 weak, 0 tests dropped, 0 unrouted, 1 pointer-only, 0 unscored."
    )


def test_golden_17_unscored_clause_is_printed_and_a_finding(tmp_path, capsys):
    golden = f"{_ENTRY} Builds the reader. REQUIRED tests (2)–(4).\n"
    root = _golden_world(tmp_path, golden, {1: "Alphapart\n"})
    assert _golden_eval(root) == 2
    lines = _out_lines(capsys)
    index = lines.index("M1 → file 1: — of 0  ok")
    assert lines[index + 1] == "      tests: UNSCORED — the Tests clause names no value and no test"
    assert lines[-1] == (
        "golden carry FINDINGS — 0 weak, 0 tests dropped, 0 unrouted, 0 pointer-only, 1 unscored."
    )


def test_golden_19_cli_prints_the_carried_section(tmp_path, capsys):
    golden = (
        f"{_ENTRY} Builds `kept_value` and `lost_value`. "
        "Tests (one test per case): `case_one`, `case_two`.\n"
    )
    milestone = (
        "Alphapart builds kept_value.\n\n### Tests\n- case_one\n"
        "\n## Carried from the directive\n\nThe directive's lost_value.\n\n### Tests\n- case_two\n"
    )
    root = _golden_world(tmp_path, golden, {1: milestone})
    assert _golden_eval(root) == 2
    lines = _out_lines(capsys)
    assert lines[1] == "S: delivered carry 100% with the carried section of 1 milestone file(s)"
    assert "        missing: lost_value  (in the carried section)" in lines
    assert "        not in the test list: case_two  (in the carried section)" in lines
    assert lines[-1].startswith("golden carry FINDINGS — 1 weak, 1 tests dropped")


def test_golden_20_output_without_a_carried_section_equals_by_value(tmp_path, capsys):
    golden = (
        f"{_ENTRY} Builds `alpha_value` and `beta_value`. "
        "Tests (one test per case): `case_one`.\n"
    )
    root = _golden_world(tmp_path, golden, {1: "Alphapart builds alpha_value.\n"})
    assert _golden_eval(root) == 2
    assert _out_lines(capsys) == [
        "S: golden carry 33% pooled over 3 value(s) in 1 bullet(s)",
        "M1 → file 1: 33% of 3  WEAK",
        "        missing: beta_value",
        "        missing: case_one",
        "      tests: 0% of 1  DROPPED",
        "        not in the test list: case_one",
        "golden carry FINDINGS — 1 weak, 1 tests dropped, 0 unrouted, 0 pointer-only, 0 unscored.",
    ]


def test_golden_22a_plain_prose_bullet_is_not_printed(tmp_path, capsys):
    golden = f"{_ENTRY} Builds `alpha_value`.\n{_ENTRY_2} Plain prose, nothing more.\n"
    files = {1: "Alphapart builds alpha_value.\n", 2: "Betapart\n"}
    root = _golden_world(tmp_path, golden, files)
    assert _golden_eval(root) == 0
    assert _out_lines(capsys) == [
        "S: golden carry 100% pooled over 1 value(s) in 1 bullet(s)",
        "M1 → file 1: 100% of 1  ok",
    ]


def test_golden_22b_bullet_of_only_a_two_character_test_value_prints_no_carry(tmp_path, capsys):
    golden = (
        f"{_ENTRY} Builds `alpha_value`.\n"
        f"{_ENTRY_2} Builds the rest. Tests (one test per case): `ab`.\n"
    )
    files = {1: "Alphapart builds alpha_value.\n", 2: "Betapart\n"}
    root = _golden_world(tmp_path, golden, files)
    assert _golden_eval(root) == 2
    lines = _out_lines(capsys)
    index = lines.index("M2 → file 2: — of 0  ok")
    assert lines[index + 1 : index + 3] == [
        "      tests: 0% of 1  DROPPED",
        "        not in the test list: ab",
    ]


def test_golden_23_build_without_directives_dir_reads_the_roots_ai_directives(tmp_path, capsys):
    golden = f"{_ENTRY} Builds `alpha_value`.\n"
    root = _golden_world(tmp_path, golden, {1: "Alphapart builds alpha_value.\n"})
    assert not (root / "data" / "directives").exists()
    assert _golden_eval(root) == 0
    assert "M1 → file 1: 100% of 1  ok" in _out_lines(capsys)


def test_golden_runs_in_place_of_the_contract_grader(tmp_path, capsys):
    golden = f"{_ENTRY} Builds `alpha_value`.\n"
    root = _golden_world(tmp_path, golden, {1: "Alphapart builds alpha_value.\n"})
    (root / ".ai" / "_directives" / "S.contract.md").write_text(
        "### 4.1 X\n\n`absent_name` @produces: T/x\n", encoding="utf-8"
    )
    assert _golden_eval(root) == 0
    out = capsys.readouterr().out
    assert "eval anchors:" not in out
    assert "mean carry" not in out


def test_golden_all_lists_the_missing_value_of_a_bullet_that_is_not_weak(tmp_path, capsys):
    golden = f"{_ENTRY} `one_value` `two_value` `three_value` `four_value`.\n"
    milestone = {1: "Alphapart one_value two_value three_value\n"}
    root = _golden_world(tmp_path, golden, milestone)
    assert _golden_eval(root) == 0
    assert "        missing: four_value" not in _out_lines(capsys)
    assert _golden_eval(root, "--all") == 0
    lines = _out_lines(capsys)
    assert "M1 → file 1: 75% of 4  ok" in lines
    assert "        missing: four_value" in lines


def test_golden_unrouted_bullet_is_a_finding(tmp_path, capsys):
    golden = (
        f"{_ENTRY} Builds `alpha_value`.\n"
        f"{_ENTRY_2} Builds `beta_value`.\n"
    )
    root = _golden_world(tmp_path, golden, {1: "Alphapart builds alpha_value.\n"})
    assert _golden_eval(root) == 2
    lines = _out_lines(capsys)
    assert "M2 → file —: — of 1  UNROUTED" in lines
    assert lines[-1] == (
        "golden carry FINDINGS — 0 weak, 0 tests dropped, 1 unrouted, 0 pointer-only, 0 unscored."
    )
