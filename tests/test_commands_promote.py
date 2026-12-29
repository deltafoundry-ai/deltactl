"""The `promote gaps`, `check`, `build`, `assets`, `refs` and `tests` commands, one test per
carried case."""

import argparse
import ast
from pathlib import Path

import pytest

from delta_console.assets import AssetFinding, AssetReport, AssetRule
from delta_console.cli import CommandRegistry, build_parser
from delta_console.cli import main, parse_arguments
from delta_console.cli import resolve_framework_root
from delta_console.commands import promote
from delta_console.promotion import ConstantGap, GapUnit, PromotionGapReport, SymbolLead
from delta_console.references import Reference, ReferenceReport
from delta_console.same_name_tests import SameNameReport, SameNameTest
from delta_console.steps import RunResult, StepResult
from tests.gitrepo import git, init_repo

_GROUP_HELP = (
    "promotion: the gap report and gate, the executor, and the hard-asset, reference and "
    "same-named test reports ($0)"
)
_GAP_HEADERS = ["Constant / Scope", "File:Line", "Kind", "Verdict", "Missing literal(s)"]
_LEAD_HEADERS = ["Symbol", "File:Line", "Kind"]
_HOSTILE = "docs/[abc]*.md [bold]x[/bold]"


@pytest.fixture(autouse=True)
def _plain_wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "250")
    for name in ("FORCE_COLOR", "TTY_COMPATIBLE"):
        monkeypatch.delenv(name, raising=False)


def write(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_tree(root: Path, source: str, prose: str = "nothing relevant") -> Path:
    write(root, "modules/core/src/app.py", source)
    write(root, ".ai/_directives/d.md", prose)
    return root


def rows(output: str) -> list[list[str]]:
    """The cells of each table line, header rows included."""
    return [
        [cell.strip() for cell in line[1:-1].split(line[0])]
        for line in output.splitlines()
        if line.startswith(("┃", "│"))
    ]


def run(root: Path, *argv: str) -> int:
    return main(["promote", *argv, "--framework-root", str(root)])


def stub_report(monkeypatch, report: PromotionGapReport) -> list:
    calls = []

    def fake(framework_root, *, build=None):
        calls.append((framework_root, build))
        return report

    monkeypatch.setattr(promote, "build_report", fake)
    return calls


def gap(name="_A", *, covered=(False,), suppressed=False) -> ConstantGap:
    units = [GapUnit(f"unit {i}", hit) for i, hit in enumerate(covered)]
    return ConstantGap(name, "m.py", 3, "collection", units, suppressed)


# --- Commands ------------------------------------------------------------------------------------


def test_commands_1_handlers_and_exit_codes(tmp_path, monkeypatch, capsys):
    args = argparse.Namespace(framework_root=str(tmp_path), build="b9", tier2=False)
    calls = stub_report(monkeypatch, PromotionGapReport(tmp_path, [gap()]))

    assert promote._cmd_promote_gaps(args) == 0
    assert calls == [(tmp_path.resolve(), "b9")]
    capsys.readouterr()

    assert promote._cmd_promote_check(args) == 2
    lines = capsys.readouterr().out.splitlines()
    row = next(i for i, line in enumerate(lines) if "_A" in line)
    summary = lines.index("1 gating finding(s), 0 suppressed.")
    verdict = lines.index(
        "check FAILED — 1 unreviewed promotion gap(s). Review or suppress in promotion-gaps.toml."
    )
    assert row < summary < verdict

    stub_report(monkeypatch, PromotionGapReport(tmp_path))
    assert promote._cmd_promote_check(args) == 0
    assert "check PASSED — no unreviewed promotion gaps." in capsys.readouterr().out.splitlines()

    for leaf, handler in (
        ("gaps", promote._cmd_promote_gaps),
        ("check", promote._cmd_promote_check),
    ):
        assert parse_arguments(["promote", leaf])._handler is handler


def test_commands_1_check_scores_the_named_build(tmp_path, capsys):
    make_tree(tmp_path, "_ROOT = 'root source'\n", "root source")
    write(tmp_path, "data/b1/modules/core/src/app.py", "_LOST = 'build only value'\n")

    assert run(tmp_path, "check") == 0
    assert run(tmp_path, "check", "--build", "b1") == 2
    assert "_LOST" in capsys.readouterr().out

    assert run(tmp_path, "check", "--build", "no-such-build") == 2
    assert "no-such-build" in capsys.readouterr().err


@pytest.mark.parametrize("leaf", ["gaps", "check"])
def test_commands_2_flags(leaf):
    args = parse_arguments(["promote", leaf])
    assert (args.build, args.tier2) == (None, False)

    args = parse_arguments(["promote", leaf, "--build", "b1", "--tier2"])
    assert (args.build, args.tier2) == ("b1", True)


@pytest.mark.parametrize("leaf", ["gaps", "check"])
def test_commands_2_headings_and_tables(tmp_path, capsys, leaf):
    make_tree(tmp_path, "_ROOT = 'root source'\n", "root source")
    build = tmp_path.resolve() / "data" / "b1"
    write(build, "modules/core/src/app.py", "def lost_name(): pass\n")

    run(tmp_path, leaf, "--build", "b1", "--tier2")
    output = capsys.readouterr().out

    lines = output.splitlines()
    assert f"Promotion gaps — scanned {build}" in lines
    assert f"directives and promotion-gaps.toml from {tmp_path.resolve()}" in lines
    assert any(line.startswith("Tier 2 — symbol leads") and "never a gate" in line for line in lines)
    assert rows(output) == [
        _GAP_HEADERS,
        _LEAD_HEADERS,
        ["lost_name", "modules/core/src/app.py:1", "function"],
    ]

    run(tmp_path, leaf)
    plain = capsys.readouterr().out
    assert "directives and promotion-gaps.toml from" not in plain
    assert "Tier 2" not in plain
    assert rows(plain) == [_GAP_HEADERS]


def test_commands_3_suppressed_and_covered_rows(tmp_path, capsys):
    make_tree(
        tmp_path,
        "_HELD = 'unstated value'\n_DONE = 'stated value'\n",
        "stated value",
    )
    write(tmp_path, "promotion-gaps.toml", '[allow]\n_HELD = "ok"\n_DONE = "ok"\n')

    assert run(tmp_path, "gaps") == 0
    output = capsys.readouterr().out

    assert rows(output)[1:] == [
        ["_HELD", "modules/core/src/app.py:1", "string", "GAP (suppressed)", "unstated value"]
    ]
    assert "_DONE" not in output
    assert "0 gating finding(s), 1 suppressed." in output.splitlines()


def test_commands_3_suppressed_partial(tmp_path, monkeypatch, capsys):
    partial = gap("_HALF", covered=(True, False), suppressed=True)
    stub_report(monkeypatch, PromotionGapReport(tmp_path, [partial]))

    assert run(tmp_path, "gaps") == 0

    assert rows(capsys.readouterr().out)[1][3] == "PARTIAL (suppressed)"


@pytest.mark.parametrize("created_first", [False, True], ids=["no_group", "help_less_group"])
def test_commands_4_registration(created_first):
    parser, registry = build_parser()
    assert isinstance(registry, CommandRegistry)
    if created_first:
        registry.group("promote")

    promote.register(registry)

    assert registry.names() == ["promote"]
    assert {"gaps", "check"} <= set(registry.group("promote").names())
    # COLUMNS is wide enough that the group's help stays on its line.
    assert any(
        line.split()[:1] == ["promote"] and line.endswith(_GROUP_HELP)
        for line in parser.format_help().splitlines()
    )


def test_commands_4_leaves_come_from_group_command(monkeypatch):
    _, registry = build_parser()
    group = registry.group("promote")
    made = []
    command = group.command

    def spy(name, **kwargs):
        leaf = command(name, **kwargs)
        made.append(name)
        return leaf

    monkeypatch.setattr(group, "command", spy)
    monkeypatch.setattr(argparse.ArgumentParser, "add_subparsers", None)

    promote.register(registry)

    assert {"gaps", "check"} <= set(made)


# --- The build's prose root ----------------------------------------------------------------------


def test_build_prose_root_1_the_roots_directives_and_allowlist(tmp_path, capsys):
    make_tree(tmp_path, "_ROOT = 'root source'\n", "a named value")
    write(tmp_path, "promotion-gaps.toml", '[allow]\n_ALLOWED = "ok"\n')
    write(
        tmp_path,
        "data/b1/modules/core/src/app.py",
        "_NAMED = 'named value'\n_ALLOWED = 'allowed value'\n_LOST = 'lost value'\n",
    )

    assert run(tmp_path, "gaps", "--build", "b1") == 0
    output = capsys.readouterr().out

    assert [(row[0], row[3]) for row in rows(output)[1:]] == [
        ("_ALLOWED", "GAP (suppressed)"),
        ("_LOST", "GAP"),
    ]
    assert f"directives and promotion-gaps.toml from {tmp_path.resolve()}" in output.splitlines()
    assert "1 gating finding(s), 1 suppressed." in output.splitlines()


# --- Literal rendering ---------------------------------------------------------------------------


@pytest.mark.parametrize("leaf", ["gaps", "check"])
def test_literal_rendering_1_cells_and_root(tmp_path, monkeypatch, capsys, leaf):
    constant = ConstantGap(_HOSTILE, _HOSTILE, 1, _HOSTILE, [GapUnit(_HOSTILE)])
    lead = SymbolLead(_HOSTILE, _HOSTILE, 2, _HOSTILE)
    root = Path("/scanned") / _HOSTILE
    stub_report(monkeypatch, PromotionGapReport(root, [constant], [lead], prose_root=root / "p"))
    monkeypatch.setenv("COLUMNS", "300")

    run(tmp_path, leaf, "--tier2")
    output = capsys.readouterr().out

    assert f"Promotion gaps — scanned {root}" in output.splitlines()
    assert f"directives and promotion-gaps.toml from {root / 'p'}" in output.splitlines()
    assert rows(output)[1] == [_HOSTILE, f"{_HOSTILE}:1", _HOSTILE, "GAP", _HOSTILE]
    assert rows(output)[3] == [_HOSTILE, f"{_HOSTILE}:2", _HOSTILE]


def test_literal_rendering_7_the_heading_is_never_wrapped(tmp_path, monkeypatch, capsys):
    root = Path("/" + "long-segment/" * 38 + "tail-end")
    assert len(str(root)) >= 500
    stub_report(monkeypatch, PromotionGapReport(root))
    monkeypatch.setenv("COLUMNS", "40")

    assert run(tmp_path, "gaps") == 0

    assert f"Promotion gaps — scanned {root}" in capsys.readouterr().out.splitlines()


# --- Consumed names ------------------------------------------------------------------------------


def test_consumed_names_8_2_1(tmp_path):
    assert promote.resolve_framework_root is resolve_framework_root
    assert resolve_framework_root(str(tmp_path)) == tmp_path.resolve()
    assert callable(main) and callable(parse_arguments)

    repo = init_repo(tmp_path / "repo")
    assert git(repo, "status", "--porcelain").stdout == ""

    # The command module uses CommandRegistry to annotate `register`, and for nothing else.
    tree = ast.parse(Path(promote.__file__).read_text(encoding="utf-8"))
    annotations = {
        id(node.annotation) for node in ast.walk(tree) if isinstance(node, ast.arg)
    }
    uses = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "CommandRegistry"]
    assert uses
    assert all(id(use) in annotations for use in uses)


# --- promote build -------------------------------------------------------------------------------


@pytest.fixture
def promoted(monkeypatch):
    """The command's `promote`, faked: records its arguments and reports `outcomes`."""
    calls, outcomes = [], []

    def fake(**kwargs):
        calls.append(kwargs)
        for outcome in outcomes:
            kwargs["on_step"](outcome)
        return RunResult(list(outcomes))

    monkeypatch.setattr(promote, "promote", fake)
    return calls, outcomes


def test_build_passes_its_flags_through(tmp_path, promoted):
    calls, _ = promoted

    assert run(tmp_path, "build", "--from", "b-1", "--to", "~/de-99") == 0
    assert run(
        tmp_path, "build", "--from", "b-1", "--to", "d",
        "--dry-run", "--stop-after", "carve", "--resume-from", "wire",
    ) == 0  # fmt: skip

    first, second = ({k: v for k, v in call.items() if k != "on_step"} for call in calls)
    assert first == {
        "source": tmp_path.resolve() / "data" / "b-1",
        "dest": "~/de-99",
        "dry_run": False,
        "stop_after": None,
        "resume_from": None,
        "parent": tmp_path.resolve(),
    }
    assert (second["dry_run"], second["stop_after"], second["resume_from"]) == (
        True, "carve", "wire",
    )  # fmt: skip


@pytest.mark.parametrize(
    "raw, expected",
    [("/abs/b", Path("/abs/b")), ("rel/b", Path("rel/b")), ("~/b", Path("~/b").expanduser())],
)
def test_build_takes_a_path_as_given(tmp_path, promoted, raw, expected):
    run(tmp_path, "build", "--from", raw, "--to", "d")

    assert promoted[0][0]["source"] == expected


def test_build_renders_each_status_and_hints_the_resume(tmp_path, promoted, capsys):
    promoted[1].extend(
        [
            StepResult("a:pass", "PASS", "fine"),
            StepResult("a:fail", "FAIL", "boom"),
            StepResult("a:skip", "SKIP"),
            StepResult("a:plan", "PLANNED"),
        ]
    )

    assert run(tmp_path, "build", "--from", "b", "--to", "d") == 2

    lines = capsys.readouterr().out.splitlines()
    assert lines[1:5] == ["PASS a:pass  fine", "FAIL a:fail  boom", "SKIP a:skip", "PLANNED a:plan"]
    assert any("--resume-from a:fail" in line for line in lines[5:])


def test_literal_rendering_6_detail_and_destination(tmp_path, promoted, monkeypatch, capsys):
    promoted[1].append(StepResult("a:step", "PASS", _HOSTILE))
    monkeypatch.setenv("COLUMNS", "40")

    assert run(tmp_path, "build", "--from", "b", "--to", f"/to/{_HOSTILE}") == 0

    lines = capsys.readouterr().out.splitlines()
    assert any(line.endswith(f"-> /to/{_HOSTILE}") for line in lines)
    assert f"PASS a:step  {_HOSTILE}" in lines


def test_build_an_unknown_selector_exits_2_through_main(tmp_path, capsys):
    code = run(tmp_path, "build", "--from", "b", "--to", str(tmp_path / "d"), "--stop-after", "nope")

    captured = capsys.readouterr()
    assert code == 2
    assert captured.err.startswith("error: ") and "nope" in captured.err
    assert "error:" not in captured.out


def test_build_dry_run_reports_a_bad_source(tmp_path, capsys):
    code = run(tmp_path, "build", "--from", "no-such", "--to", str(tmp_path / "d"), "--dry-run")

    output = capsys.readouterr().out
    assert code == 2
    assert "FAIL carve:validate_source" in output
    assert "--resume-from carve:validate_source" in output
    assert not (tmp_path / "d").exists()


def test_build_is_a_leaf_of_the_promote_group():
    args = parse_arguments(["promote", "build", "--from", "b", "--to", "d"])

    assert args._handler is promote._cmd_promote_build
    assert (args.dry_run, args.stop_after, args.resume_from) == (False, None, None)


# --- promote assets ------------------------------------------------------------------------------


def assets_repo(root: Path, manifest: str, *files: str) -> Path:
    init_repo(root, commit=False)
    write(root, "hard-assets.toml", manifest)
    for name in files:
        write(root, name, "x\n")
    git(root, "add", "-A")
    return root


def asset_rule(paths: str, promote_as: str = "carry", extra: str = "") -> str:
    return f'[[rule]]\npaths = {paths}\npromote = "{promote_as}"\nreason = "why"\n{extra}'


def test_assets_7_a_clean_run(tmp_path, capsys):
    assets_repo(tmp_path, asset_rule('["**"]'), "a.txt", "b.txt")

    assert run(tmp_path, "assets") == 0
    output = capsys.readouterr().out

    assert output.splitlines()[-2:] == [
        "3 tracked path(s), 1 rule(s), 0 finding(s).",
        "assets PASSED",
    ]
    assert rows(output) == [
        ["#", "Paths", "Promote", "Source", "Publish", "Matched", "Reason"],
        ["1", "**", "carry", "build", "—", "3", "why"],
    ]


def test_assets_7_publish_and_matched_cells(tmp_path, capsys):
    manifest = (
        asset_rule('["docs/*"]', extra="publish = true\n")
        + asset_rule('["x/*", "y/*"]', "drop", "publish = false\n")
        + asset_rule('["hard-assets.toml"]')
        + asset_rule('["z"]', "exclude", 'publish = "plan"\n')
    )
    assets_repo(tmp_path, manifest, "docs/a.md", "docs/b.md")

    assert run(tmp_path, "assets") == 0

    table = rows(capsys.readouterr().out)[1:]
    # A second pattern takes a line of its own, with every other cell blank.
    assert [row[1] for row in table] == ["docs/*", "x/*", "y/*", "hard-assets.toml", "z"]
    assert [(row[0], row[4], row[5]) for row in table if row[0]] == [
        ("1", "yes", "2"),
        ("2", "no", "0"),
        ("3", "—", "1"),
        ("4", "plan", "0"),
    ]


def test_assets_7_findings_fail_the_run(tmp_path, capsys):
    assets_repo(tmp_path, asset_rule('["hard-assets.toml"]'), "stray.cfg")

    assert run(tmp_path, "assets") == 2
    output = capsys.readouterr().out

    table = rows(output)
    header = table.index(["Finding", "Subject", "Detail"])
    assert [row[:2] for row in table[header + 1 :]] == [["unclassified", "stray.cfg"]]
    assert output.splitlines()[-2:] == [
        "2 tracked path(s), 1 rule(s), 1 finding(s).",
        "assets FAILED",
    ]


@pytest.mark.parametrize(
    "manifest", ["rule = 3\n", "not toml =\n", None], ids=["shape", "toml", "missing"]
)
def test_assets_7_a_bad_manifest_is_an_error(tmp_path, capsys, manifest):
    init_repo(tmp_path)
    if manifest is not None:
        write(tmp_path, "hard-assets.toml", manifest)

    assert run(tmp_path, "assets") != 0
    captured = capsys.readouterr()

    assert captured.err.startswith("error: ")
    assert "assets PASSED" not in captured.out


def test_assets_is_a_leaf_of_the_promote_group(tmp_path):
    args = parse_arguments(["promote", "assets", "--framework-root", str(tmp_path)])

    assert args._handler is promote._cmd_promote_assets
    assert args.framework_root == str(tmp_path)


def test_literal_rendering_2_rules_and_findings(tmp_path, monkeypatch, capsys):
    report = AssetReport(
        tmp_path,
        rules=[AssetRule(1, [_HOSTILE], "carry", _HOSTILE)],
        matches={1: []},
        findings=[AssetFinding("stale", _HOSTILE, _HOSTILE)],
    )
    monkeypatch.setattr(promote, "check_assets", lambda root: report)
    monkeypatch.setenv("COLUMNS", "300")

    assert run(tmp_path, "assets") == 2
    table = rows(capsys.readouterr().out)

    assert (table[1][1], table[1][6]) == (_HOSTILE, _HOSTILE)
    assert table[3] == ["stale", _HOSTILE, _HOSTILE]


def test_literal_rendering_2_a_tracked_path_and_a_manifest_value(tmp_path, capsys):
    manifest = (
        f"[[rule]]\npaths = ['hard-assets.toml', '{_HOSTILE}x']\n"
        f"promote = 'carry'\nreason = '{_HOSTILE}'\n"
    )
    assets_repo(tmp_path, manifest, _HOSTILE)

    assert run(tmp_path, "assets") == 2
    table = rows(capsys.readouterr().out)

    assert (table[1][1], table[2][1], table[1][6]) == ("hard-assets.toml", f"{_HOSTILE}x", _HOSTILE)
    assert table[4][:2] == ["unclassified", _HOSTILE]


# --- promote refs --------------------------------------------------------------------------------


def test_refs_is_a_leaf_of_the_promote_group(tmp_path):
    args = parse_arguments(["promote", "refs", "--framework-root", str(tmp_path)])

    assert args._handler is promote._cmd_promote_refs
    assert args.framework_root == str(tmp_path)


def test_literal_rendering_4_cells_header_and_summary(tmp_path, monkeypatch, capsys):
    target = f"target/{_HOSTILE}"
    citing = f"citing/{_HOSTILE}"
    memory = "mem/[bold]only[/bold].md"
    report = ReferenceReport(
        tmp_path,
        [Reference(citing, 7, "path", target), Reference(memory, 1, "memory", "note")],
    )
    report.summary = lambda: "[bold]summary[/bold] line"
    monkeypatch.setattr(promote, "find_dangling", lambda root: report)
    monkeypatch.setenv("COLUMNS", "300")

    assert run(tmp_path, "refs") == 0
    output = capsys.readouterr().out

    table = rows(output)
    assert (table[1][1], table[1][3]) == (target, f"{citing}:7")
    assert table[2:] == [["File with memory [[links]]", "Count"], [memory, "1"]]
    assert "[bold]summary[/bold] line" in output.splitlines()


# --- promote tests -------------------------------------------------------------------------------


def test_tests_is_a_leaf_of_the_promote_group(tmp_path):
    args = parse_arguments(
        ["promote", "tests", "--build", "b1", "--framework-root", str(tmp_path)]
    )

    assert args._handler is promote._cmd_promote_tests
    assert (args.build, args.framework_root) == ("b1", str(tmp_path))


def test_literal_rendering_5_cells_roots_and_notice(tmp_path, monkeypatch, capsys):
    parent = Path("/parent") / _HOSTILE
    build = Path("/build") / _HOSTILE
    path = f"file/{_HOSTILE}"
    name = f"name/{_HOSTILE}"
    report = SameNameReport(
        parent, build, [SameNameTest(path, name, 3, 4)], 1, 2, [f"unread/{_HOSTILE}"]
    )
    calls = []

    def fake(parent_root, build_root):
        calls.append((parent_root, build_root))
        return report

    monkeypatch.setattr(promote, "find_same_name_tests", fake)
    monkeypatch.setenv("COLUMNS", "300")

    assert run(tmp_path, "tests", "--build", "b1") == 0
    output = capsys.readouterr().out

    assert calls == [(tmp_path.resolve(), tmp_path.resolve() / "data" / "b1")]
    assert f"Same-named tests — {parent} against {build}" in output.splitlines()
    assert rows(output)[1] == [path, name, "3", "4"]
    assert f"not parsed: unread/{_HOSTILE}" in output.splitlines()


# --- The subcommand flag -------------------------------------------------------------------------

_LEAVES = {
    "gaps": [],
    "check": [],
    "build": ["--from", "b1", "--to", "new"],
    "assets": [],
    "refs": [],
    "tests": ["--build", "b1"],
}


@pytest.mark.parametrize(
    "before, after, expected",
    [
        ("/top-root", None, "/top-root"),
        ("/top-root", "/leaf-root", "/leaf-root"),
        (None, "/leaf-root", "/leaf-root"),
        (None, None, None),
    ],
    ids=["before", "both", "after", "neither"],
)
@pytest.mark.parametrize("leaf", _LEAVES)
def test_subcommand_flag_1_on_every_promote_leaf(leaf, before, after, expected):
    argv = [] if before is None else ["--framework-root", before]
    argv += ["promote", leaf, *_LEAVES[leaf]]
    if after is not None:
        argv += ["--framework-root", after]

    args = parse_arguments(argv)

    assert args.framework_root == expected
