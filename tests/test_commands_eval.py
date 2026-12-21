"""`deltactl eval anchors`: registration, parsing, records and literal rendering (§4.5, §4.7).

In-process `main(argv)` calls over `tmp_path` roots: nothing here reaches `claude`, `git` or Poetry.
"""

import json
import re
from pathlib import Path

import pytest

from delta_console import cli
from delta_console.anchors import CARRY_HEADING, Anchor, AnchorReport, Prescription, record_path
from delta_console.cli import build_parser, main, parse_arguments
from delta_console.commands.eval import _cmd_eval_anchors, register

GOLDEN = """**Global sections:** §9

1. **M1 - Alpha milestone (Covers Contract §4.1).**
2. **M2 - Second milestone (Covers Contract §4.2).**
"""

CONTRACT = """## 4.1 First
The pair is `alpha_name` then `beta_name`. @produces: X/first

## 4.2 Second
The call is `gamma_name`. @produces: X/second
"""

CLEAN = {1: "milestone alpha_name beta_name", 2: "milestone gamma_name"}
HALF = {1: "milestone alpha_name", 2: "milestone gamma_name"}
CARRIED = {1: f"milestone alpha_name\n\n{CARRY_HEADING}\n\nbeta_name\n", 2: "milestone gamma_name"}


def write_directive(root: Path, contract: str = CONTRACT, golden: str = GOLDEN) -> Path:
    directives = root / ".ai" / "_directives"
    directives.mkdir(parents=True, exist_ok=True)
    (directives / "S.contract.md").write_text(contract, encoding="utf-8")
    (directives / "S.golden.md").write_text(golden, encoding="utf-8")
    return directives


def write_milestones(directory: Path, milestones: dict[int, str]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for number, text in milestones.items():
        (directory / f"MILESTONE_{number}.md").write_text(text, encoding="utf-8")
    return directory


def factory(tmp_path: Path, milestones: dict[int, str], contract: str = CONTRACT) -> Path:
    root = tmp_path.resolve() / "root"
    write_directive(root, contract)
    write_milestones(root / "data" / "B" / ".ai" / "milestones", milestones)
    return root


def run(root: Path, *extra: str, build: str | None = "B") -> int:
    argv = ["--framework-root", str(root), "eval", "anchors", "--directive", "S"]
    if build is not None:
        argv += ["--build", build]
    return main(argv + list(extra))


def record_of(root: Path) -> dict:
    return json.loads(record_path(root, "B", "S").read_text(encoding="utf-8"))


def records_under(root: Path) -> list[Path]:
    return list((root / ".ai" / "reports").rglob("*.json"))


# ---- (7) no billable surface ------------------------------------------------------------------


@pytest.mark.parametrize(
    "flag",
    [["--replay"], ["-k", "3"], ["--rolls", "3"], ["--keep"], ["-y"], ["--yes"]],
    ids=lambda flag: flag[0],
)
def test_7_a_billable_flag_is_an_argparse_error(flag, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["eval", "anchors", "--directive", "S", *flag])
    assert exit_info.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err


def test_7_there_is_no_replay_module():
    with pytest.raises(ModuleNotFoundError):
        import delta_console.replay  # noqa: F401


# ---- (8) records ------------------------------------------------------------------------------


def test_8_build_records_even_with_findings(tmp_path):
    root = factory(tmp_path, HALF)
    assert run(root) == 2
    record = record_of(root)
    assert (record["build"], record["directive"], record["findings"]) == ("B", "S", True)
    assert [entry["tag"] for entry in record["weak"]] == ["X/first"]
    assert record["weak"][0]["missing"] == ["beta_name"]
    assert record["weak"][0]["milestones"] == [1]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", record["recorded_at"])
    assert record["unrouted"] == []


def satellite_factory(tmp_path: Path, milestones: dict[int, str]) -> tuple[Path, Path]:
    root = factory(tmp_path, milestones)
    satellite = tmp_path.resolve() / "satellite"
    satellite.mkdir()
    (root / "data" / "B" / ".ai" / "source_root").write_text(f"{satellite}\n", encoding="utf-8")
    return root, satellite


def test_8_a_satellite_builds_record_is_in_its_satellite_alone(tmp_path):
    root, satellite = satellite_factory(tmp_path, HALF)
    assert run(root) == 2
    assert record_of(satellite)["directive"] == "S"
    assert records_under(root) == []


def test_8_an_explicit_milestones_dir_records_nothing(tmp_path, capsys):
    root = factory(tmp_path, HALF)
    own = root / "data" / "B" / ".ai" / "milestones"
    assert run(root, "--milestones-dir", str(own)) == 2
    assert records_under(root) == []
    assert "recorded:" not in capsys.readouterr().out


def test_8_a_directive_of_prose_alone_prints_no_mean_carry(tmp_path, capsys):
    root = factory(tmp_path, CLEAN, "## 4.1 S\nSay it plainly. @produces: X/a\n")
    assert run(root) == 0
    assert "mean carry: n/a" in capsys.readouterr().out.splitlines()
    assert record_of(root)["mean_carry"] is None


def test_8_an_unknown_build_never_falls_back_to_the_roots_milestones(tmp_path, capsys):
    root = factory(tmp_path, CLEAN)
    write_milestones(root / ".ai" / "milestones", CLEAN)
    assert run(root, build="nope") == 2
    assert str(root / "data" / "nope" / ".ai" / "milestones") in capsys.readouterr().err
    assert records_under(root) == []


def test_without_a_build_the_roots_milestones_are_graded_and_nothing_recorded(tmp_path):
    root = factory(tmp_path, HALF)
    write_milestones(root / ".ai" / "milestones", CLEAN)
    assert run(root, build=None) == 0
    assert records_under(root) == []


def test_without_any_milestones_the_error_names_both_flags(tmp_path, capsys):
    root = factory(tmp_path, CLEAN)
    assert run(root, build=None) == 2
    err = capsys.readouterr().err
    assert "--build" in err and "--milestones-dir" in err


def test_a_build_given_as_its_path_resolves_to_its_name(tmp_path):
    root = factory(tmp_path, CLEAN)
    assert run(root, build=str(root / "data" / "B")) == 0
    assert record_of(root)["build"] == "B"


# ---- (9), (11), (12), (14) parsing and thresholds ---------------------------------------------


def test_9_eval_carry_does_not_parse():
    with pytest.raises(SystemExit) as exit_info:
        parse_arguments(["eval", "carry"])
    assert exit_info.value.code == 2


def test_11_the_default_threshold_finds_a_half_carried_prescription_weak(tmp_path, capsys):
    root = factory(tmp_path, HALF)
    assert run(root) == 2
    assert "X/first" in capsys.readouterr().out


def test_11_a_lower_threshold_overrides_the_default(tmp_path, capsys):
    root = factory(tmp_path, HALF)
    assert run(root, "--threshold", "0.4") == 0
    assert "X/first" not in capsys.readouterr().out


def test_12_relative_directories_resolve_against_the_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = parse_arguments(
        ["eval", "anchors", "--directive", "S", "--directives-dir", "rel/dir",
         "--milestones-dir", "rel/dir"]
    )  # fmt: skip
    expected = tmp_path.resolve() / "rel" / "dir"
    assert (args.directives_dir, args.milestones_dir) == (expected, expected)


@pytest.mark.parametrize("flag", ["--directives-dir", "--milestones-dir"])
def test_a_tilde_path_resolves_under_home(tmp_path, monkeypatch, flag):
    monkeypatch.setenv("HOME", str(tmp_path))
    args = parse_arguments(["eval", "anchors", "--directive", "S", flag, "~/x"])
    assert getattr(args, flag[2:].replace("-", "_")) == tmp_path.resolve() / "x"


def test_14_the_framework_root_survives_at_either_position():
    tail = ["eval", "anchors", "--directive", "S"]
    assert parse_arguments(["--framework-root", "/top", *tail]).framework_root == "/top"
    both = parse_arguments(["--framework-root", "/top", *tail, "--framework-root", "/sub"])
    assert both.framework_root == "/sub"
    assert parse_arguments(tail).framework_root is None


# ---- (13) literal rendering -------------------------------------------------------------------


def test_13_tag_section_and_missing_literal_print_as_given(tmp_path, monkeypatch, capsys):
    hostile = "[bold]x[/bold] [a-b] [/app]"
    tag, section, literal = f"T {hostile}", f"S {hostile}", f"L {hostile}"
    report = AnchorReport(
        stem="S",
        prescriptions=[Prescription(tag, section, 1, [Anchor(literal)], [1])],
        milestone_count=1,
        offset=0,
    )
    monkeypatch.setattr("delta_console.commands.eval.load_and_report", lambda **_: report)
    root = factory(tmp_path, CLEAN)
    assert run(root, "--milestones-dir", str(root / "data" / "B"), build=None) == 2
    out = capsys.readouterr().out
    for value in (tag, section, literal):
        assert value in out


def test_13_a_hostile_path_prints_as_given(tmp_path, capsys):
    root = factory(tmp_path / "[bold]", CLEAN)
    assert run(root) == 0
    assert f"recorded: {record_path(root, 'B', 'S')}" in capsys.readouterr().out.splitlines()


# ---- (15), (16) the carried section -----------------------------------------------------------


def test_15_the_delivered_line_marker_and_record_keys(tmp_path, capsys):
    root = factory(tmp_path, CARRIED)
    assert run(root) == 2
    out = capsys.readouterr().out
    lines = out.splitlines()
    after = lines[lines.index("mean carry: 75.0%") + 1]
    assert after == "delivered carry: 100.0% with the carried section of 1 milestone file(s)"
    assert "beta_name  (in the carried section)" in out
    record = record_of(root)
    assert (record["carried_files"], record["delivered_carry"]) == (1, 1.0)
    assert record["weak"][0]["in_carried"] == ["beta_name"]


def test_16_without_a_carried_section_output_and_record_are_plain(tmp_path, capsys):
    root = factory(tmp_path, HALF)
    assert run(root) == 2
    out = capsys.readouterr().out
    assert "beta_name" in out
    assert "delivered" not in out.replace(str(root), "")
    assert "carried section" not in out
    record = record_of(root)
    assert set(record) == {
        "build", "directive", "recorded_at", "milestone_count", "counts", "mean_carry",
        "findings", "weak", "unrouted",
    }  # fmt: skip
    assert set(record["weak"][0]) == {"tag", "carry", "milestones", "missing"}


# ---- (17), (18) default directories and record places -----------------------------------------


def test_17_the_default_directives_directory_is_the_roots(tmp_path):
    root = factory(tmp_path, CLEAN)
    assert not (root / "data" / "directives").exists()
    assert run(root) == 0


def test_18_a_factory_builds_record_is_announced_in_the_framework_root(tmp_path, capsys):
    root = factory(tmp_path, CLEAN)
    assert run(root) == 0
    path = record_path(root, "B", "S")
    assert path.is_file()
    assert f"recorded: {path}" in capsys.readouterr().out.splitlines()


def test_18_a_satellite_builds_record_is_announced_in_the_satellite(tmp_path, capsys):
    root, satellite = satellite_factory(tmp_path, CLEAN)
    assert run(root) == 0
    path = record_path(satellite, "B", "S")
    assert path.is_file()
    assert f"recorded: {path}" in capsys.readouterr().out.splitlines()


def test_all_lists_every_prescription(tmp_path, capsys):
    root = factory(tmp_path, CLEAN)
    assert run(root) == 0
    assert "X/second" not in capsys.readouterr().out
    assert run(root, "--all") == 0
    out = capsys.readouterr().out
    assert "X/first" in out and "X/second" in out


# ---- §4.7 registration ------------------------------------------------------------------------


def test_47_1_the_group_holds_exactly_anchors():
    _, registry = build_parser()
    register(registry)
    assert set(registry.group("eval").names()) == {"anchors"}
    args = parse_arguments(["eval", "anchors", "--directive", "S"])
    assert args._handler is _cmd_eval_anchors


def test_47_2_help_lists_the_group_and_its_one_command(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit):
        main(["--help"])
    assert re.search(
        r"^\s+eval\s+carry checks of a plan's milestones \(\$0\)$", capsys.readouterr().out, re.M
    )
    with pytest.raises(SystemExit):
        main(["eval", "--help"])
    out = capsys.readouterr().out
    assert "{anchors}" in out
    for name in ("size", "verify", "isolate", "diverge", "review", "compare", "route", "carry"):
        assert not re.search(rf"^\s+{name}\b", out, re.M)


def test_47_3_cli_holds_no_eval_handler():
    assert not hasattr(cli, "_cmd_eval_anchors")


# ---- §4.6 `--golden` --------------------------------------------------------------------------


def golden_plan(*bodies: str) -> str:
    return "\n".join(
        f"{n}. **M{n} - Aye (Covers Contract §4.{n}).**\n   {body}"
        for n, body in enumerate(bodies, 1)
    )


def golden_factory(tmp_path: Path, bodies: list[str], milestones: dict[int, str]) -> Path:
    root = tmp_path.resolve() / "root"
    write_directive(root, golden=golden_plan(*bodies))
    write_milestones(root / "data" / "B" / ".ai" / "milestones", milestones)
    return root


def golden_run(tmp_path, capsys, bodies, milestones, *extra) -> tuple[int, list[str]]:
    root = golden_factory(tmp_path, bodies, milestones)
    code = run(root, "--golden", *extra)
    return code, capsys.readouterr().out.splitlines()


def test_46_5_a_weak_bullet_and_its_missing_values_exit_2(tmp_path, capsys):
    code, lines = golden_run(
        tmp_path, capsys, ["`alpha_value` `beta_value`"], {1: "alpha_value"}
    )
    assert code == 2
    assert "M1 → file 1: 50% of 2  WEAK" in lines
    assert "        missing: beta_value" in lines


def test_46_6_every_bullet_carried_exits_0(tmp_path, capsys):
    code, lines = golden_run(
        tmp_path,
        capsys,
        ["`alpha_value`", "`beta_value`"],
        {1: "alpha_value", 2: "beta_value"},
    )
    assert code == 0
    assert "M2 → file 2: 100% of 1  ok" in lines
    assert not any("FINDINGS" in line for line in lines)


FIVE = "`one_value` `two_value` `three_value` `four_value` `five_value`"


@pytest.mark.parametrize(
    ("extra", "code", "status"),
    [([], 2, "WEAK"), (["--threshold", "0.5"], 0, "ok")],
    ids=["default", "override"],
)
def test_46_10_the_threshold_default_and_override(tmp_path, capsys, extra, code, status):
    milestones = {1: "one_value two_value three_value"}
    result, lines = golden_run(tmp_path, capsys, [FIVE], milestones, *extra)
    assert result == code
    assert f"M1 → file 1: 60% of 5  {status}" in lines


def test_46_all_lists_the_missing_values_of_a_bullet_that_is_not_weak(tmp_path, capsys):
    body = "`one_value` `two_value` `three_value` `four_value`"
    root = golden_factory(tmp_path, [body], {1: "one_value two_value three_value"})
    assert run(root, "--golden") == 0
    assert "missing:" not in capsys.readouterr().out
    assert run(root, "--golden", "--all") == 0
    assert "        missing: four_value" in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize("satellite", [False, True], ids=["factory", "satellite"])
@pytest.mark.parametrize("milestone", ["alpha_value", "nothing"], ids=["clean", "findings"])
def test_46_11_golden_writes_no_record(tmp_path, capsys, satellite, milestone):
    root = golden_factory(tmp_path, ["`alpha_value`"], {1: milestone})
    other = tmp_path.resolve() / "satellite"
    other.mkdir()
    if satellite:
        (root / "data" / "B" / ".ai" / "source_root").write_text(f"{other}\n", encoding="utf-8")
    assert run(root, "--golden") == (0 if milestone == "alpha_value" else 2)
    assert records_under(root) == []
    assert not (root / ".ai" / "reports" / "anchors").exists()
    assert not (other / ".ai" / "reports" / "anchors").exists()
    assert "recorded:" not in capsys.readouterr().out


def test_46_12e_a_dropped_test_value_beside_carried_values(tmp_path, capsys):
    body = "Tests (`case_one`, `case_two`, `case_three`)"
    milestone = "case_two case_three\n### Testing\n- case_one\n"
    code, lines = golden_run(tmp_path, capsys, [body], {1: milestone})
    assert code == 2
    assert "M1 → file 1: 100% of 3  ok" in lines
    assert "      tests: 33% of 3  DROPPED" in lines
    assert "        not in the test list: case_two" in lines
    assert "        not in the test list: case_three" in lines
    assert lines[-1].startswith("golden carry FINDINGS — 0 weak, 1 tests dropped, 0 unrouted")


def test_46_12f_one_of_five_dropped_is_a_finding_without_all(tmp_path, capsys):
    body = "Tests (`case_one`, `case_two`, `case_three`, `case_four`, `M2`)"
    milestone = "### Testing\n- case_one case_two case_three case_four\n"
    code, lines = golden_run(tmp_path, capsys, [body], {1: milestone})
    assert code == 2
    assert "      tests: 80% of 5  DROPPED" in lines
    assert "        not in the test list: M2" in lines


def test_46_14_values_holding_markup_print_as_given(tmp_path, capsys):
    values = ["one [bold]x[/bold]", "two [a-b]", "three [/app]"]
    body = " ".join(f"`{value}`" for value in values)
    code, lines = golden_run(tmp_path, capsys, [body], {1: "nothing"})
    assert code == 2
    for value in values:
        assert f"        missing: {value}" in lines


THREE_CASES = "Tests (`case_one`, `case_two`, `case_three`)"


def test_46_15a_ac_only_is_a_note_and_exits_0(tmp_path, capsys):
    milestone = (
        "### Specification: Reader Unit Tests\n- names none\n"
        "**Acceptance Criteria:**\n- case_one case_two case_three\n"
    )
    code, lines = golden_run(tmp_path, capsys, [THREE_CASES], {1: milestone})
    assert code == 0
    assert "      tests: 100% of 3  AC-ONLY" in lines
    for value in ("case_one", "case_two", "case_three"):
        assert f"        only in the acceptance criteria: {value}" in lines
    assert lines[-1] == (
        "note — 1 bullet(s) with Tests-clause values only in the acceptance criteria."
    )


def test_46_15e_an_ac_only_value_prints_under_a_dropped_line(tmp_path, capsys):
    milestone = (
        "### Specification: Reader Unit Tests\n- case_two\n"
        "**Acceptance Criteria:**\n- case_one\n"
    )
    code, lines = golden_run(tmp_path, capsys, [THREE_CASES], {1: milestone})
    assert code == 2
    start = lines.index("      tests: 67% of 3  DROPPED")
    assert lines[start + 1 : start + 3] == [
        "        not in the test list: case_three",
        "        only in the acceptance criteria: case_one",
    ]


def test_46_16a_a_contract_pointer_is_a_finding(tmp_path, capsys):
    pointer = "- Implement tests satisfying Contract §7.1 items (7), (8), (9), (10)."
    milestone = f"### Specification: Reader Unit Tests\n{pointer}\n### Verification:\n- case_one\n"
    code, lines = golden_run(tmp_path, capsys, ["Tests (`case_one`)"], {1: milestone})
    assert code == 2
    assert f"      tests: POINTER — the test spec points at the contract: {pointer}" in lines
    assert lines[-1] == (
        "golden carry FINDINGS — 0 weak, 0 tests dropped, 0 unrouted, 1 pointer-only, 0 unscored."
    )


def test_46_17_an_unscored_clause_is_a_finding(tmp_path, capsys):
    code, lines = golden_run(tmp_path, capsys, ["REQUIRED tests (2)–(4)."], {1: "x"})
    assert code == 2
    assert lines[1:] == [
        "M1 → file 1: — of 0  ok",
        "      tests: UNSCORED — the Tests clause names no value and no test",
        "golden carry FINDINGS — 0 weak, 0 tests dropped, 0 unrouted, 0 pointer-only, 1 unscored.",
    ]


def test_46_19_the_carried_section_prints_its_line_and_markers(tmp_path, capsys):
    body = "`kept_value` `lost_value` Tests (`case_one`, `case_two`)"
    milestone = (
        f"kept_value\n### Testing\n- case_one\n\n{CARRY_HEADING}\n\n"
        "lost_value\n### Testing\n- case_two\n"
    )
    code, lines = golden_run(tmp_path, capsys, [body], {1: milestone})
    assert code == 2
    assert lines[1] == "S: delivered carry 100% with the carried section of 1 milestone file(s)"
    assert "        missing: lost_value  (in the carried section)" in lines
    assert "        not in the test list: case_two  (in the carried section)" in lines
    assert lines[-1].startswith("golden carry FINDINGS — 1 weak, 1 tests dropped")


def test_46_20_the_whole_output_without_a_carried_section(tmp_path, capsys):
    body = "`alpha_value` `beta_value` Tests (`case_one`)"
    root = golden_factory(tmp_path, [body], {1: "alpha_value"})
    assert run(root, "--golden") == 2
    assert capsys.readouterr().out == (
        "S: golden carry 33% pooled over 3 value(s) in 1 bullet(s)\n"
        "M1 → file 1: 33% of 3  WEAK\n"
        "        missing: beta_value\n"
        "        missing: case_one\n"
        "      tests: 0% of 1  DROPPED\n"
        "        not in the test list: case_one\n"
        "golden carry FINDINGS — 1 weak, 1 tests dropped, 0 unrouted, 0 pointer-only, "
        "0 unscored.\n"
    )


def test_46_22a_a_plain_prose_bullet_is_not_printed(tmp_path, capsys):
    root = golden_factory(
        tmp_path, ["`alpha_value`", "Plain prose."], {1: "alpha_value", 2: "prose"}
    )
    assert run(root, "--golden") == 0
    assert capsys.readouterr().out == (
        "S: golden carry 100% pooled over 1 value(s) in 1 bullet(s)\nM1 → file 1: 100% of 1  ok\n"
    )


def test_46_22b_a_bullet_with_only_a_test_value_is_printed(tmp_path, capsys):
    code, lines = golden_run(
        tmp_path, capsys, ["`alpha_value`", "Tests (`ab`)"], {1: "alpha_value", 2: "x"}
    )
    assert code == 2
    start = lines.index("M2 → file 2: — of 0  ok")
    assert lines[start + 1 : start + 3] == [
        "      tests: 0% of 1  DROPPED",
        "        not in the test list: ab",
    ]


def test_46_23_the_default_directives_directory_is_the_roots(tmp_path, capsys):
    root = golden_factory(tmp_path, ["`alpha_value`"], {1: "alpha_value"})
    assert (root / ".ai" / "_directives" / "S.golden.md").is_file()
    assert not (root / "data" / "directives").exists()
    assert run(root, "--golden") == 0
    assert "M1 → file 1: 100% of 1  ok" in capsys.readouterr().out


def test_46_an_unrouted_bullet_is_a_finding(tmp_path, capsys):
    code, lines = golden_run(
        tmp_path, capsys, ["`alpha_value`", "`beta_value`"], {1: "alpha_value"}
    )
    assert code == 2
    assert "M2 → file —: — of 1  UNROUTED" in lines
    assert lines[-1].startswith("golden carry FINDINGS — 0 weak, 0 tests dropped, 1 unrouted")


def test_46_golden_never_runs_the_contract_grader(tmp_path, monkeypatch, capsys):
    def refuse(**_):
        raise AssertionError("the contract grader ran")

    monkeypatch.setattr("delta_console.commands.eval.load_and_report", refuse)
    root = golden_factory(tmp_path, ["`alpha_value`"], {1: "alpha_value"})
    assert run(root, "--golden") == 0
    assert "verdicts:" not in capsys.readouterr().out
