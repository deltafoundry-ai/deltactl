"""The `eval` command module: its registration and its parsing (§4.7 1–3, §5.2), and `anchors --golden` (§4.6)."""

import re

import pytest

from delta_console import cli
from delta_console.cli import build_parser, main, parse_arguments
from delta_console.commands.eval import _cmd_eval_anchors, register

_HELP = "carry checks of a plan's milestones ($0)"


def help_text(capsys, argv):
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 0
    return capsys.readouterr().out


def test_the_group_holds_anchors_alone_and_dispatches_its_handler():
    _, registry = build_parser()
    register(registry)

    assert set(registry.group("eval").names()) == {"anchors"}
    args = parse_arguments(["eval", "anchors", "--directive", "S"])
    assert args._handler is _cmd_eval_anchors


def test_the_top_level_help_names_the_group(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")

    out = help_text(capsys, ["--help"])

    assert re.search(rf"^\s+eval\s+{re.escape(_HELP)}$", out, re.MULTILINE)


def test_the_group_help_names_no_retired_command(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")

    out = help_text(capsys, ["eval", "--help"])

    assert re.search(r"\banchors\b", out)
    for name in ("size", "verify", "isolate", "diverge", "review", "compare", "route", "carry"):
        assert not re.search(rf"\b{name}\b", out), name


def test_the_handler_is_not_in_the_cli_module():
    assert not hasattr(cli, "_cmd_eval_anchors")


@pytest.mark.parametrize("flag", ["--directives-dir", "--milestones-dir"])
def test_a_tilde_path_resolves_under_home(tmp_path, monkeypatch, flag):
    monkeypatch.setenv("HOME", str(tmp_path))

    args = parse_arguments(["eval", "anchors", "--directive", "S", flag, "~/x"])

    assert getattr(args, flag[2:].replace("-", "_")) == tmp_path.resolve() / "x"


# --- `eval anchors --golden` ---------------------------------------------------------------------

_BUILD = "B"


def plan_entry(body, ordinal=1, title="Alpha Reader"):
    return f"{ordinal}. **M{ordinal} - {title} (Covers Contract §4.{ordinal}).** {body}\n"


def framework(tmp_path, golden, milestones):
    root = (tmp_path / "root").resolve()
    directives = root / ".ai" / "_directives"
    directives.mkdir(parents=True)
    (directives / "S.golden.md").write_text(golden, encoding="utf-8")
    folder = root / "data" / _BUILD / ".ai" / "milestones"
    folder.mkdir(parents=True)
    for number, text in milestones.items():
        title = "Alpha Reader" if number == 1 else "Beta Writer"
        body = f"### Milestone {number}: {title}\n{text}\n"
        (folder / f"MILESTONE_{number}.md").write_text(body, encoding="utf-8")
    return root


def golden_cli(capsys, root, *extra):
    argv = ["--framework-root", str(root), "eval", "anchors", "--golden", "--directive", "S"]
    code = main([*argv, "--build", _BUILD, *extra])
    return code, capsys.readouterr().out.splitlines()


def test_case_05_a_weak_bullet_and_its_missing_values_exit_2(tmp_path, capsys):
    root = framework(tmp_path, plan_entry("`one_value` `two_value`"), {1: "nothing"})

    code, lines = golden_cli(capsys, root)

    assert code == 2
    assert "M1 → file 1: 0% of 2  WEAK" in lines
    assert "        missing: one_value" in lines
    assert "        missing: two_value" in lines


def test_case_06_every_bullet_carried_exits_0(tmp_path, capsys):
    root = framework(tmp_path, plan_entry("`one_value`"), {1: "`one_value`"})

    code, lines = golden_cli(capsys, root)

    assert code == 0
    assert lines == [
        "S: golden carry 100% pooled over 1 value(s) in 1 bullet(s)",
        "M1 → file 1: 100% of 1  ok",
    ]


@pytest.mark.parametrize(
    ("extra", "code", "status"),
    [((), 2, "WEAK"), (("--threshold", "0.5"), 0, "ok")],
)
def test_case_10_the_default_threshold_and_the_override(tmp_path, capsys, extra, code, status):
    golden = plan_entry("`aaa` `bbb` `ccc` `ddd` `eee`")
    root = framework(tmp_path, golden, {1: "aaa bbb ccc"})

    result, lines = golden_cli(capsys, root, *extra)

    assert result == code
    assert f"M1 → file 1: 60% of 5  {status}" in lines


def test_all_names_the_missing_values_of_a_bullet_that_is_not_weak(tmp_path, capsys):
    root = framework(tmp_path, plan_entry("`aaa` `bbb` `ccc` `ddd`"), {1: "aaa bbb ccc"})

    _, plain = golden_cli(capsys, root)
    code, listed = golden_cli(capsys, root, "--all")

    assert "        missing: ddd" not in plain
    assert "        missing: ddd" in listed
    assert code == 0


@pytest.mark.parametrize(("text", "code"), [("nothing", 2), ("`one_value`", 0)])
def test_case_11_golden_writes_no_record(tmp_path, capsys, text, code):
    root = framework(tmp_path, plan_entry("`one_value`"), {1: text})

    result, lines = golden_cli(capsys, root)

    assert result == code
    assert not (root / ".ai" / "reports").exists()
    assert not any("recorded:" in line for line in lines)


def test_case_11_golden_writes_no_record_under_a_satellite(tmp_path, capsys):
    root = framework(tmp_path, plan_entry("`one_value`"), {1: "nothing"})
    satellite = tmp_path / "satellite"
    satellite.mkdir()
    (root / "data" / _BUILD / ".ai" / "source_root").write_text(str(satellite), encoding="utf-8")

    golden_cli(capsys, root)

    assert list(satellite.iterdir()) == []
    assert not (root / ".ai" / "reports").exists()


def test_case_12e_a_partial_test_list_is_dropped(tmp_path, capsys):
    golden = plan_entry("Tests: `case_one` `case_two` `case_three`")
    text = "case_two case_three\n#### Tests\ncase_one"
    root = framework(tmp_path, golden, {1: text})

    code, lines = golden_cli(capsys, root)

    assert code == 2
    assert "M1 → file 1: 100% of 3  ok" in lines
    assert "      tests: 33% of 3  DROPPED" in lines
    assert "        not in the test list: case_two" in lines
    assert "0 weak, 1 tests dropped, 0 unrouted" in lines[-1]


def test_case_12f_a_dropped_value_is_named_without_all(tmp_path, capsys):
    golden = plan_entry("Tests: `M1` `M2` `M3` `M4` `M5`")
    root = framework(tmp_path, golden, {1: "#### Tests\nM1 M3 M4 M5"})

    code, lines = golden_cli(capsys, root)

    assert code == 2
    assert "      tests: 80% of 5  DROPPED" in lines
    assert "        not in the test list: M2" in lines


def test_case_14_values_print_without_markup(tmp_path, capsys):
    values = ["[bold]x[/bold] [a-b] [/app]", r"^[a-b]+\[/app] [bold]x[/bold]"]
    golden = plan_entry(" ".join(f"`{value}`" for value in values))
    root = framework(tmp_path, golden, {1: "nothing"})

    code, lines = golden_cli(capsys, root)

    assert code == 2
    for value in values:
        assert f"        missing: {value}" in lines


def test_case_15a_ac_only_is_a_note_and_exits_0(tmp_path, capsys):
    golden = plan_entry("Tests: `case_one` `case_two` `case_three`")
    text = (
        "### Specification: Reader Unit Tests\nreads\n"
        "**Acceptance Criteria:**\ncase_one case_two case_three"
    )
    root = framework(tmp_path, golden, {1: text})

    code, lines = golden_cli(capsys, root)

    assert code == 0
    assert "      tests: 100% of 3  AC-ONLY" in lines
    assert "        only in the acceptance criteria: case_one" in lines
    assert lines[-1] == (
        "note — 1 bullet(s) with Tests-clause values only in the acceptance criteria."
    )


def test_case_15e_an_ac_only_value_is_printed_under_a_dropped_line(tmp_path, capsys):
    golden = plan_entry("Tests: `case_one` `case_two` `case_three`")
    text = "### Unit Tests\ncase_two\n**Acceptance Criteria:**\ncase_one"
    root = framework(tmp_path, golden, {1: text})

    _, lines = golden_cli(capsys, root)

    dropped = lines.index("      tests: 67% of 3  DROPPED")
    assert "        only in the acceptance criteria: case_one" in lines[dropped:]


def test_case_16a_a_pointer_is_printed_and_exits_2(tmp_path, capsys):
    pointer = "- Implement the required properties from Contract §7.1."
    root = framework(
        tmp_path,
        plan_entry("Tests: `case_one`"),
        {1: f"### Unit Tests\n{pointer}\n#### Verification\ncase_one"},
    )

    code, lines = golden_cli(capsys, root)

    assert code == 2
    assert f"      tests: POINTER — the test spec points at the contract: {pointer}" in lines
    assert lines[-1] == (
        "golden carry FINDINGS — 0 weak, 0 tests dropped, 0 unrouted, 1 pointer-only, 0 unscored."
    )


def test_case_17_an_unscored_clause_is_printed_and_exits_2(tmp_path, capsys):
    root = framework(tmp_path, plan_entry("REQUIRED tests (2)–(4)."), {1: "#### Tests\nnone"})

    code, lines = golden_cli(capsys, root)

    assert code == 2
    assert lines == [
        "S: golden carry n/a pooled over 0 value(s) in 0 bullet(s)",
        "M1 → file 1: — of 0  ok",
        "      tests: UNSCORED — the Tests clause names no value and no test",
        "golden carry FINDINGS — 0 weak, 0 tests dropped, 0 unrouted, 0 pointer-only, 1 unscored.",
    ]


def test_an_unrouted_bullet_is_printed_and_exits_2(tmp_path, capsys):
    golden = plan_entry("`a_value`") + plan_entry("`b_value`", 2, "Beta Writer")
    root = framework(tmp_path, golden, {1: "`a_value`"})

    code, lines = golden_cli(capsys, root)

    assert code == 2
    assert "M2 → file —: — of 1  UNROUTED" in lines
    assert "0 weak, 0 tests dropped, 1 unrouted" in lines[-1]


def test_case_19_the_command_names_what_the_carried_section_delivers(tmp_path, capsys):
    golden = plan_entry("`kept_value` `lost_value` Tests (one): `case_one`, `case_two`")
    text = (
        "`kept_value`\n#### Tests\ncase_one\n\n## Carried from the directive\n\n"
        "`lost_value`\n#### Tests\ncase_two"
    )
    root = framework(tmp_path, golden, {1: text})

    code, lines = golden_cli(capsys, root)

    assert code == 2
    assert lines[1] == "S: delivered carry 100% with the carried section of 1 milestone file(s)"
    assert "        missing: lost_value  (in the carried section)" in lines
    assert "        not in the test list: case_two  (in the carried section)" in lines
    assert "1 weak, 1 tests dropped" in lines[-1]


def test_case_20_the_whole_output_with_no_carried_section(tmp_path, capsys):
    golden = plan_entry("`alpha_value` `beta_value` Tests: `case_one`")
    root = framework(tmp_path, golden, {1: "`alpha_value`"})

    _, lines = golden_cli(capsys, root)

    assert lines == [
        "S: golden carry 33% pooled over 3 value(s) in 1 bullet(s)",
        "M1 → file 1: 33% of 3  WEAK",
        "        missing: beta_value",
        "        missing: case_one",
        "      tests: 0% of 1  DROPPED",
        "        not in the test list: case_one",
        "golden carry FINDINGS — 1 weak, 1 tests dropped, 0 unrouted, 0 pointer-only, 0 unscored.",
    ]


def test_case_22a_a_prose_bullet_is_not_printed(tmp_path, capsys):
    golden = plan_entry("`alpha_value`") + plan_entry("plain prose", 2, "Beta Writer")
    root = framework(tmp_path, golden, {1: "`alpha_value`", 2: "prose"})

    code, lines = golden_cli(capsys, root)

    assert code == 0
    assert lines == [
        "S: golden carry 100% pooled over 1 value(s) in 1 bullet(s)",
        "M1 → file 1: 100% of 1  ok",
    ]


def test_case_22b_a_bullet_with_a_test_value_alone_is_printed(tmp_path, capsys):
    golden = plan_entry("`alpha_value`") + plan_entry("Tests: `ab`", 2, "Beta Writer")
    root = framework(tmp_path, golden, {1: "`alpha_value`", 2: "prose"})

    code, lines = golden_cli(capsys, root)

    assert code == 2
    start = lines.index("M2 → file 2: — of 0  ok")
    assert lines[start + 1 : start + 3] == [
        "      tests: 0% of 1  DROPPED",
        "        not in the test list: ab",
    ]


def test_case_23_the_golden_is_read_from_the_root_directives(tmp_path, capsys):
    root = framework(tmp_path, plan_entry("`one_value`"), {1: "`one_value`"})

    code, _ = golden_cli(capsys, root)

    assert code == 0
    assert not (root / "data" / "directives").exists()


def test_golden_does_not_run_the_contract_grader(tmp_path, capsys):
    root = framework(tmp_path, plan_entry("`one_value`"), {1: "`one_value`"})
    contract = root / ".ai" / "_directives" / "S.contract.md"
    contract.write_text("### 4.1\nIt holds `lost_name`. @produces:S/x\n", encoding="utf-8")

    code, lines = golden_cli(capsys, root)

    assert code == 0
    assert not any("prescription" in line for line in lines)


def test_golden_with_no_milestones_to_read_is_an_error(tmp_path, capsys):
    root = framework(tmp_path, plan_entry("`one_value`"), {1: "`one_value`"})
    argv = ["--framework-root", str(root), "eval", "anchors", "--golden", "--directive", "S"]

    code = main(argv)

    assert code == 2
    error = capsys.readouterr().err
    assert "--build" in error and "--milestones-dir" in error
