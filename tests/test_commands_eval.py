"""`eval anchors`: registration, flags, path types, the record, and literal rendering.

Real temporary directories; no billing, no boundary: the command reads files and writes one JSON.
"""

import json
import sys
from pathlib import Path

import pytest

from delta_console import cli
from delta_console.cli import build_parser, main, parse_arguments
from delta_console.commands import eval as eval_command

TAG = "@" + "produces:"
HELP = "carry checks of a plan's milestones ($0)"
CARRY_HEADING = "## Carried from the directive"

GOLDEN = (
    "**Global sections:** §9\n"
    "1. **M1 - Alphatitle (Covers Contract §4.1).**\n"
    "2. **M2 - Bravotitle (Covers Contract §4.2).**\n"
)
CONTRACT = (
    "## 4.1 Alpha\n"
    f"- `alpha_name` `beta_name` {TAG} X/one\n"
    "## 4.2 Bravo\n"
    f"- `gamma_name` {TAG} X/two\n"
)
MILESTONES = {1: "Alphatitle\nalpha_name\n", 2: "Bravotitle\ngamma_name\n"}
CARRIED_MILESTONES = {
    1: f"Alphatitle\nalpha_name\n\n{CARRY_HEADING}\n\nbeta_name\n",
    2: "Bravotitle\ngamma_name\n",
}


@pytest.fixture(autouse=True)
def _terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.delenv("NO_COLOR", raising=False)


def make_root(tmp_path, *, contract=CONTRACT, golden=GOLDEN, milestones=MILESTONES, build="B"):
    root = tmp_path / "fw"
    directives = root / ".ai" / "_directives"
    directives.mkdir(parents=True)
    (directives / "S.contract.md").write_text(contract, encoding="utf-8")
    (directives / "S.golden.md").write_text(golden, encoding="utf-8")
    if build is not None:
        milestone_dir = root / "data" / build / ".ai" / "milestones"
        milestone_dir.mkdir(parents=True)
        for n, text in milestones.items():
            (milestone_dir / f"MILESTONE_{n}.md").write_text(text, encoding="utf-8")
    return root


def run(root, *rest):
    return main(["--framework-root", str(root), "eval", "anchors", "--directive", "S", *rest])


def record_of(root, build="B"):
    return json.loads((root / ".ai" / "reports" / "anchors" / build / "S.json").read_text())


# --- §4.7 ---------------------------------------------------------------------------------------


def test_4_7_1_the_group_holds_exactly_anchors_and_reaches_its_handler():
    parser, registry = build_parser()
    eval_command.register(registry)
    assert set(registry.group("eval").names()) == {"anchors"}
    args = parse_arguments(["eval", "anchors", "--directive", "S"])
    assert args._handler is eval_command._cmd_eval_anchors


def test_4_7_2_help_lists_eval_by_value_and_the_group_names_anchors_alone(capsys):
    with pytest.raises(SystemExit) as top:
        parse_arguments(["--help"])
    assert top.value.code == 0
    out = capsys.readouterr().out
    assert any(line.strip().startswith("eval") and HELP in line for line in out.splitlines())
    with pytest.raises(SystemExit):
        parse_arguments(["eval", "--help"])
    group = capsys.readouterr().out
    assert "anchors" in group
    listed = {line.split()[0] for line in group.splitlines() if line.startswith("    ") and line.split()}
    assert "anchors" in listed
    for absent in ("size", "verify", "isolate", "diverge", "review", "compare", "route", "carry"):
        assert absent not in listed


def test_4_7_3_the_cli_module_has_no_eval_handler():
    assert not hasattr(cli, "_cmd_eval_anchors")


def test_9_eval_carry_does_not_parse():
    with pytest.raises(SystemExit) as raised:
        parse_arguments(["eval", "carry", "--directive", "S"])
    assert raised.value.code == 2


@pytest.mark.parametrize("extra", [["--replay"], ["-k", "3"], ["--keep"], ["-y"]])
def test_7_billable_flags_are_argparse_errors(extra):
    with pytest.raises(SystemExit) as raised:
        parse_arguments(["eval", "anchors", "--directive", "S", *extra])
    assert raised.value.code == 2


def test_7_no_replay_module():
    with pytest.raises(ModuleNotFoundError):
        __import__("delta_console.replay")


def test_golden_flag_parses():
    args = parse_arguments(["eval", "anchors", "--directive", "S", "--golden"])
    assert args.golden is True and args.threshold is None and args.all is False


# --- (12), (14) paths and the framework root -----------------------------------------------------


def test_12_directory_flags_resolve_against_the_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = parse_arguments(
        ["eval", "anchors", "--directive", "S", "--directives-dir", "rel/dir", "--milestones-dir", "rel/ms"]
    )
    assert args.directives_dir == (tmp_path / "rel" / "dir").resolve()
    assert args.milestones_dir == (tmp_path / "rel" / "ms").resolve()


def test_12_a_tilde_expands(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    args = parse_arguments(["eval", "anchors", "--directive", "S", "--milestones-dir", "~/x"])
    assert args.milestones_dir == (tmp_path / "x").resolve()


def test_14_a_top_level_framework_root_survives():
    args = parse_arguments(["--framework-root", "/top-root", "eval", "anchors", "--directive", "S"])
    assert args.framework_root == "/top-root"


def test_14_a_root_after_the_subcommand_wins():
    args = parse_arguments(
        ["--framework-root", "/top-root", "eval", "anchors", "--directive", "S", "--framework-root", "/leaf-root"]
    )
    assert args.framework_root == "/leaf-root"
    args = parse_arguments(["eval", "anchors", "--directive", "S", "--framework-root", "/leaf-root"])
    assert args.framework_root == "/leaf-root"


# --- (8), (17), (18) records and output ---------------------------------------------------------


def test_17_default_directives_dir_is_under_the_framework_root(tmp_path, capsys):
    root = make_root(tmp_path, milestones={1: "Alphatitle alpha_name beta_name", 2: "Bravotitle gamma_name"})
    assert not (root / "data" / "directives").exists()
    assert run(root, "--build", "B") == 0
    assert "mean carry: 100.0%" in capsys.readouterr().out


def test_8_build_records_even_with_findings_and_exits_2(tmp_path, capsys):
    root = make_root(tmp_path)
    assert run(root, "--build", "B") == 2
    record = record_of(root)
    assert record["build"] == "B" and record["directive"] == "S" and record["findings"] is True
    assert [w["tag"] for w in record["weak"]] == ["X/one"]
    assert record["recorded_at"].endswith("+00:00")
    out = capsys.readouterr().out
    assert "mean carry: 75.0%" in out


def test_18_a_factory_build_records_in_the_framework_root(tmp_path, capsys):
    root = make_root(tmp_path)
    run(root, "--build", "B")
    path = root / ".ai" / "reports" / "anchors" / "B" / "S.json"
    assert f"recorded: {path.resolve()}" in capsys.readouterr().out
    assert path.is_file()


def test_18_a_satellite_build_records_in_its_satellite_alone(tmp_path, capsys):
    root = make_root(tmp_path)
    satellite = tmp_path / "satellite"
    satellite.mkdir()
    source = root / "data" / "B" / ".ai" / "source_root"
    source.write_text(str(satellite) + "\n", encoding="utf-8")
    run(root, "--build", "B")
    path = satellite / ".ai" / "reports" / "anchors" / "B" / "S.json"
    assert path.is_file()
    assert f"recorded: {path}" in capsys.readouterr().out
    assert not (root / ".ai" / "reports").exists()


def test_8_milestones_dir_records_nothing(tmp_path):
    root = make_root(tmp_path)
    milestone_dir = root / "data" / "B" / ".ai" / "milestones"
    assert run(root, "--build", "B", "--milestones-dir", str(milestone_dir)) == 2
    assert not (root / ".ai" / "reports").exists()
    assert run(root, "--milestones-dir", str(milestone_dir)) == 2
    assert not (root / ".ai" / "reports").exists()


def test_8_a_missing_build_milestone_dir_exits_2_naming_it_and_records_nothing(tmp_path, capsys):
    root = make_root(tmp_path)
    (root / ".ai" / "milestones").mkdir(parents=True)
    (root / ".ai" / "milestones" / "MILESTONE_1.md").write_text("Alphatitle", encoding="utf-8")
    assert run(root, "--build", "nope") == 2
    assert "data/nope/.ai/milestones" in capsys.readouterr().err
    assert not (root / ".ai" / "reports").exists()


def test_without_build_or_milestones_dir_the_roots_milestones_are_used(tmp_path, capsys):
    root = make_root(tmp_path, build=None)
    milestone_dir = root / ".ai" / "milestones"
    milestone_dir.mkdir()
    for n, text in MILESTONES.items():
        (milestone_dir / f"MILESTONE_{n}.md").write_text(text, encoding="utf-8")
    assert run(root) == 2
    assert "mean carry: 75.0%" in capsys.readouterr().out


def test_no_build_and_no_root_milestones_names_both_flags(tmp_path, capsys):
    root = make_root(tmp_path, build=None)
    assert run(root) == 2
    err = capsys.readouterr().err
    assert "--build" in err and "--milestones-dir" in err


def test_8_a_directive_of_prose_prints_mean_carry_na(tmp_path, capsys):
    root = make_root(tmp_path, contract=f"## 4.1 A\n- plain words {TAG} X/p\n")
    assert run(root, "--build", "B") == 0
    assert "mean carry: n/a" in capsys.readouterr().out
    assert record_of(root)["mean_carry"] is None


def test_8_an_unrouted_tag_is_recorded_and_exits_2(tmp_path, capsys):
    root = make_root(tmp_path, contract=f"## 9.9 Nowhere\n- `lonely_name` {TAG} X/q\n", golden=GOLDEN.replace("§9", "§8"))
    assert run(root, "--build", "B") == 2
    record = record_of(root)
    assert record["unrouted"] == ["X/q"] and record["mean_carry"] is None
    out = capsys.readouterr().out
    assert "mean carry: n/a" in out and "X/q" in out and "lonely_name" in out


def test_11_the_default_threshold_and_the_override(tmp_path):
    root = make_root(tmp_path)
    assert run(root, "--build", "B") == 2
    assert run(root, "--build", "B", "--threshold", "0.4") == 0
    assert record_of(root)["weak"] == []


def test_all_lists_every_prescription(tmp_path, capsys):
    root = make_root(tmp_path)
    run(root, "--build", "B")
    default = capsys.readouterr().out
    assert "X/one" in default and "X/two" not in default
    run(root, "--build", "B", "--all")
    assert "X/two" in capsys.readouterr().out


def test_the_missing_literal_is_printed(tmp_path, capsys):
    root = make_root(tmp_path)
    run(root, "--build", "B")
    out = capsys.readouterr().out
    assert "missing: beta_name" in out
    assert "alpha_name" not in out


# --- (13) literal rendering ---------------------------------------------------------------------


@pytest.mark.parametrize("value", ["[bold]x[/bold]", "[a-b]", "[/app]"])
def test_13_markup_in_a_tag_and_a_missing_literal_prints_as_given(tmp_path, capsys, value):
    literal = f"{value} a long literal"
    contract = f'## 4.1 Alpha\n- `"{literal}"` {TAG} X/{value}\n'
    root = make_root(tmp_path, contract=contract)
    assert run(root, "--build", "B") == 2
    out = capsys.readouterr().out
    assert f"X/{value}" in out
    assert f"missing: {literal}" in out


# --- (15), (16) the carried section ---------------------------------------------------------------


def test_15_the_command_prints_the_delivered_line_and_the_marker(tmp_path, capsys):
    root = make_root(tmp_path, milestones=CARRIED_MILESTONES)
    assert run(root, "--build", "B") == 2
    lines = capsys.readouterr().out.splitlines()
    at = lines.index("mean carry: 75.0%")
    assert lines[at + 1] == "delivered carry: 100.0% with the carried section of 1 milestone file(s)"
    assert any("beta_name  (in the carried section)" in line for line in lines)
    record = record_of(root)
    assert record["carried_files"] == 1 and record["delivered_carry"] == 1.0
    assert record["weak"][0]["in_carried"] == ["beta_name"]


def test_16_no_carried_section_prints_no_delivered_line_and_no_marker(tmp_path, capsys):
    root = make_root(tmp_path)
    run(root, "--build", "B")
    out = capsys.readouterr().out
    assert "delivered" not in out and "carried section" not in out
    record = record_of(root)
    assert set(record) == {
        "build", "directive", "recorded_at", "milestone_count", "counts",
        "mean_carry", "findings", "weak", "unrouted",
    }
    assert set(record["weak"][0]) == {"tag", "carry", "milestones", "missing"}
