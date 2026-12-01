"""The `promote` leaves: gaps, check, build, assets, refs, tests (DeltaConsolePromote §4.1, §5.4, §7.1, §8.2)."""

import argparse
import ast
import re
import subprocess
import textwrap
from pathlib import Path

import pytest

from delta_console.cli import main, parse_arguments
from delta_console.cli import CommandRegistry, build_parser
from delta_console import promote_build
from delta_console.commands import promote
from delta_console.promotion import ConstantGap, GapUnit, PromotionGapReport
from delta_console.references import Reference, ReferenceReport
from delta_console.same_name_tests import SameNameReport, SameNameTest
from delta_console.steps import Step
from tests.gitrepo import git, init_repo

_GROUP_HELP = (
    "promotion: the gap report and gate, the executor, and the hard-asset, reference and "
    "same-named test reports ($0)"
)
_BOUNDARIES = ("claude", "docker", "poetry")


@pytest.fixture(autouse=True)
def _wide_and_unbounded(monkeypatch):
    """A wide console, no inherited root, and no `claude`/`docker`/`poetry` call ever runs."""
    monkeypatch.setenv("COLUMNS", "1000")
    monkeypatch.delenv("DELTA_FRAMEWORK_ROOT", raising=False)
    real = subprocess.Popen.__init__

    def guarded(self, args, *rest, **kwargs):
        argv0 = args[0] if isinstance(args, (list, tuple)) else str(args).split()[0]
        if Path(str(argv0)).name in _BOUNDARIES:
            raise AssertionError(f"test reached the {argv0} boundary")
        return real(self, args, *rest, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", guarded)


def write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))
    return root


def _gap_tree(root: Path) -> Path:
    return write(
        root,
        {
            "pkg/__init__.py": "",
            "pkg/consts.py": '_STATED = "stated literal value"\n_UNSTATED = "unstated literal value"\n',
            ".ai/_directives/d.md": "The console reads stated literal value.\n",
        },
    )


def _clean_tree(root: Path) -> Path:
    return write(
        root,
        {
            "pkg/__init__.py": "",
            "pkg/consts.py": '_STATED = "stated literal value"\n',
            ".ai/_directives/d.md": "The console reads stated literal value.\n",
        },
    )


def _row(out: str, name: str) -> str:
    rows = [line for line in out.splitlines() if re.search(rf"\b{re.escape(name)}\b", line)]
    assert len(rows) == 1, f"expected one row for {name}:\n{out}"
    return rows[0]


def _args(**overrides) -> argparse.Namespace:
    values = {"framework_root": None, "build": None, "tier2": False}
    values.update(overrides)
    return argparse.Namespace(**values)


# --------------------------------------------------------------------------------------------
# §7.1 [Commands] 1
# --------------------------------------------------------------------------------------------


def test_gaps_returns_0_and_passes_the_build(tmp_path, monkeypatch):
    calls = []

    def fake_build_report(root, *, build=None):
        calls.append((root, build))
        return PromotionGapReport(tree_root=root)

    monkeypatch.setattr(promote, "build_report", fake_build_report)
    assert promote._cmd_promote_gaps(_args(framework_root=str(tmp_path), build="b-7")) == 0
    assert calls == [(tmp_path.resolve(), "b-7")]


def test_gaps_returns_0_even_with_findings(tmp_path, capsys):
    root = _gap_tree(tmp_path / "fw")
    assert promote._cmd_promote_gaps(_args(framework_root=str(root))) == 0
    out = capsys.readouterr().out
    assert "_UNSTATED" in out
    assert "1 gating finding(s), 0 suppressed." in out


def test_check_returns_2_with_findings_and_prints_the_row_and_summary_first(tmp_path, capsys):
    root = _gap_tree(tmp_path / "fw")
    assert promote._cmd_promote_check(_args(framework_root=str(root))) == 2
    out = capsys.readouterr().out
    row = _row(out, "_UNSTATED")
    assert "pkg/consts.py:2" in row and "string" in row and "GAP" in row
    assert "unstated literal value" in row
    assert "_STATED " not in out
    summary = out.index("1 gating finding(s), 0 suppressed.")
    failed = out.index("check FAILED — 1 unreviewed promotion gap(s).")
    assert out.index("_UNSTATED") < summary < failed
    assert "check PASSED" not in out


def test_check_returns_0_when_clean(tmp_path, capsys):
    root = _clean_tree(tmp_path / "fw")
    assert promote._cmd_promote_check(_args(framework_root=str(root))) == 0
    out = capsys.readouterr().out
    assert "0 gating finding(s), 0 suppressed." in out
    assert "check PASSED — no unreviewed promotion gaps." in out
    assert "check FAILED" not in out


@pytest.mark.parametrize("leaf, handler", [("gaps", "_cmd_promote_gaps"), ("check", "_cmd_promote_check")])
def test_main_reaches_the_handlers(monkeypatch, leaf, handler):
    seen = []

    def recorder(args):
        seen.append(args)
        return 17

    monkeypatch.setattr(promote, handler, recorder)
    assert main(["promote", leaf]) == 17
    assert len(seen) == 1
    assert seen[0].promote_subcommand == leaf


def test_main_runs_check_end_to_end(tmp_path, capsys):
    root = _gap_tree(tmp_path / "fw")
    assert main(["promote", "check", "--framework-root", str(root)]) == 2
    assert main(["promote", "gaps", "--framework-root", str(root)]) == 0
    clean = _clean_tree(tmp_path / "clean")
    assert main(["promote", "check", "--framework-root", str(clean)]) == 0
    capsys.readouterr()


def test_a_missing_build_is_an_error_at_the_boundary(tmp_path, capsys):
    root = _gap_tree(tmp_path / "fw")
    assert main(["promote", "check", "--framework-root", str(root), "--build", "absent-b"]) == 2
    assert "error: no build absent-b" in capsys.readouterr().err


# --------------------------------------------------------------------------------------------
# §7.1 [Commands] 2
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("leaf", ["gaps", "check"])
def test_flags_parse(leaf):
    args = parse_arguments(["promote", leaf])
    assert (args.build, args.tier2) == (None, False)
    args = parse_arguments(["promote", leaf, "--build", "b-2", "--tier2"])
    assert (args.build, args.tier2) == ("b-2", True)


def test_the_heading_names_the_scanned_tree_alone_when_it_holds_its_prose(tmp_path, capsys):
    root = _gap_tree(tmp_path / "fw")
    promote._cmd_promote_gaps(_args(framework_root=str(root)))
    out = capsys.readouterr().out
    assert f"promotion gaps — {root.resolve()}" in out
    assert "directives and promotion-gaps.toml from" not in out


def test_the_heading_is_one_line_however_long_its_root(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "40")
    root = _gap_tree(tmp_path / ("x" * 70) / ("y" * 70) / ("z" * 70) / "fw")
    promote._cmd_promote_gaps(_args(framework_root=str(root)))
    assert f"promotion gaps — {root.resolve()}" in capsys.readouterr().out


def test_tier2_renders_the_symbol_leads(tmp_path, capsys):
    root = _gap_tree(tmp_path / "fw")
    (root / "pkg/leads.py").write_text("def unstated_lead():\n    pass\n")
    promote._cmd_promote_gaps(_args(framework_root=str(root)))
    assert "Tier 2 — symbol leads" not in capsys.readouterr().out
    promote._cmd_promote_gaps(_args(framework_root=str(root), tier2=True))
    out = capsys.readouterr().out
    assert "Tier 2 — symbol leads" in out
    row = _row(out, "unstated_lead")
    assert "pkg/leads.py:1" in row and "function" in row


# --------------------------------------------------------------------------------------------
# §7.1 [Commands] 3
# --------------------------------------------------------------------------------------------


def test_a_suppressed_gap_stays_in_the_table_and_a_covered_allowlisted_constant_does_not(
    tmp_path, capsys
):
    root = _gap_tree(tmp_path / "fw")
    (root / "promotion-gaps.toml").write_text(
        '[allow]\n_UNSTATED = "reviewed: external"\n_STATED = "reviewed too"\n'
    )
    assert promote._cmd_promote_gaps(_args(framework_root=str(root))) == 0
    out = capsys.readouterr().out
    assert "GAP (suppressed)" in _row(out, "_UNSTATED")
    assert not re.search(r"\b_STATED\b", out)
    assert "0 gating finding(s), 1 suppressed." in out


# --------------------------------------------------------------------------------------------
# §7.1 [Commands] 4
# --------------------------------------------------------------------------------------------


def _help_line(parser: argparse.ArgumentParser, name: str) -> str:
    text = parser.format_help()
    match = re.search(rf"^    {name}\s+(.*?)(?=^    \S|^\S|\Z)", text, re.M | re.S)
    assert match, f"no {name} line in:\n{text}"
    return " ".join(match.group(1).split())


class _CallSpy:
    """Records each `group.command` call while still making the real leaf."""

    def __init__(self, group):
        self.calls = []
        self._real = group.command
        group.command = self

    def __call__(self, name, *, help, handler):
        self.calls.append(name)
        return self._real(name, help=help, handler=handler)


def test_register_creates_the_group_with_its_help():
    parser, registry = build_parser()
    assert isinstance(registry, CommandRegistry)
    promote.register(registry)
    assert "promote" in registry.names()
    group = registry.group("promote")
    assert group.help == _GROUP_HELP
    assert {"check", "gaps"} <= set(group.names())
    assert _help_line(parser, "promote") == _GROUP_HELP


def test_register_adopts_a_help_less_group_another_module_made():
    parser, registry = build_parser()
    other = registry.group("promote")
    other.command("release", help="another module's leaf", handler=lambda args: 0)
    registry.command("zeta", help="a later command", handler=lambda args: 0)
    assert not re.search(r"^    promote\s", parser.format_help(), re.M)  # no help line yet
    spy = _CallSpy(other)

    promote.register(registry)

    assert registry.names().count("promote") == 1
    assert registry.group("promote") is other
    assert {"check", "gaps", "release"} <= set(other.names())
    assert other.help == _GROUP_HELP
    assert spy.calls[:2] == ["gaps", "check"]
    assert _help_line(parser, "promote") == _GROUP_HELP
    help_text = parser.format_help()
    assert help_text.index("    promote") < help_text.index("    zeta")
    args = parser.parse_args(["promote", "release"])
    assert args.promote_subcommand == "release"
    with pytest.raises(ValueError):
        registry.group("promote", help="a different help")


def test_the_command_module_builds_no_parser_of_its_own():
    tree = ast.parse(Path(promote.__file__).read_text())
    called = {
        node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
    }
    assert "command" in called
    assert not called & {"ArgumentParser", "add_parser", "add_subparsers"}


# --------------------------------------------------------------------------------------------
# §7.1 [The build's prose root] 1
# --------------------------------------------------------------------------------------------


def test_a_build_without_directives_is_scored_against_the_root(tmp_path, capsys):
    fw = write(
        tmp_path / "fw",
        {
            ".ai/_directives/root.md": "The root states root stated literal.\n",
            "promotion-gaps.toml": '[allow]\n_ROOT_ALLOWED = "allowlisted at the root"\n',
            "data/b-9/pkg/__init__.py": "",
            "data/b-9/pkg/m.py": (
                '_ROOT_STATED = "root stated literal"\n'
                '_ROOT_ALLOWED = "allowed literal value"\n'
                '_STILL_GATING = "gating literal value"\n'
            ),
        },
    )
    build = fw / "data" / "b-9"
    assert main(["promote", "gaps", "--framework-root", str(fw), "--build", "b-9"]) == 0
    out = capsys.readouterr().out
    assert f"promotion gaps — {build.resolve()}" in out
    assert f"directives and promotion-gaps.toml from {fw.resolve()}" in out
    assert "GAP" in _row(out, "_STILL_GATING")
    assert "GAP (suppressed)" in _row(out, "_ROOT_ALLOWED")
    assert not re.search(r"\b_ROOT_STATED\b", out)
    assert "1 gating finding(s), 1 suppressed." in out


# --------------------------------------------------------------------------------------------
# §7.1 [Literal rendering] 1
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("handler", ["_cmd_promote_gaps", "_cmd_promote_check"])
def test_brackets_and_style_tags_render_exactly(tmp_path, capsys, handler):
    # The root's path holds both values: `.../docs/[abc]*.md/[bold]x[/bold]/fw`.
    root = tmp_path / "docs" / "[abc]*.md" / "[bold]x[" / "bold]" / "fw"
    write(
        root,
        {
            "pkg/__init__.py": "",
            "pkg/globs.py": '_GLOBS = ["docs/[abc]*.md", "[bold]x[/bold]"]\n',
            ".ai/_directives/d.md": "No literal here.\n",
        },
    )
    getattr(promote, handler)(_args(framework_root=str(root)))
    out = capsys.readouterr().out
    assert f"promotion gaps — {root.resolve()}" in out
    assert "docs/[abc]*.md/[bold]x[/bold]/fw" in out
    lines = out.splitlines()
    row = _row(out, "_GLOBS")
    assert "docs/[abc]*.md" in row
    assert any("[bold]x[/bold]" in line and "docs/" not in line for line in lines)


# --------------------------------------------------------------------------------------------
# §8.2 1
# --------------------------------------------------------------------------------------------


def test_the_command_module_imports_only_its_listed_names():
    tree = ast.parse(Path(promote.__file__).read_text())
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("delta_console"):
            imported.extend((node.module, alias.name) for alias in node.names)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("delta_console")
    own = (
        "delta_console.promotion",
        "delta_console.promote_build",
        "delta_console.steps",
        "delta_console.assets",
        "delta_console.references",
        "delta_console.same_name_tests",
    )
    foreign = [(m, n) for m, n in imported if m not in own]
    assert foreign == [("delta_console.cli", "resolve_framework_root")]
    register = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "register"
    )
    assert not any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in ast.walk(register))


def test_report_records_used_by_the_renderer_exist():
    gap = ConstantGap("_X", "a.py", 3, "string", [GapUnit("abcd", False)], suppressed=True)
    report = PromotionGapReport(Path("t"), constants=[gap])
    assert report.gaps == [] and gap.verdict == "GAP"


# --------------------------------------------------------------------------------------------
# `promote build` (§4.2.5; §7.1 [Executor] 13 (c), (f); §7.1 [Literal rendering] 6)
# --------------------------------------------------------------------------------------------


@pytest.fixture
def fake_steps(monkeypatch):
    """`build_steps` replaced: records what it is handed and returns `seen["steps"]`."""
    seen = {"steps": [Step("carve:only", lambda: "done", readonly=True)]}

    def fake(source, dest, parent=None):
        seen.update(source=source, dest=dest, parent=parent)
        return seen["steps"]

    monkeypatch.setattr(promote_build, "build_steps", fake)
    return seen


def _fw(tmp_path: Path) -> Path:
    fw = tmp_path / "fw"
    (fw / "data").mkdir(parents=True)
    return fw


def test_build_registers_with_its_help_and_flags():
    parser, registry = build_parser()
    promote.register(registry)
    assert "build" in registry.group("promote").names()
    help_text = registry.group("promote").parser.format_help()
    assert "promote a completed build into a new parent ($0)" in " ".join(help_text.split())
    args = parse_arguments(["promote", "build", "--from", "b-1", "--to", "/x"])
    assert (vars(args)["from"], args.to, args.dry_run, args.stop_after, args.resume_from) == (
        "b-1",
        "/x",
        False,
        None,
        None,
    )
    args = parse_arguments(
        ["promote", "build", "--from", "b", "--to", "x", "--dry-run", "--stop-after", "carve",
         "--resume-from", "carve:copy_tree"]
    )
    assert (args.dry_run, args.stop_after, args.resume_from) == (True, "carve", "carve:copy_tree")
    with pytest.raises(SystemExit):
        parse_arguments(["promote", "build", "--to", "x"])
    with pytest.raises(SystemExit):
        parse_arguments(["promote", "build", "--from", "b"])


def test_a_bare_from_is_a_build_under_data(tmp_path, fake_steps, capsys):
    fw = _fw(tmp_path)
    (fw / "data" / "b-3").mkdir()
    out = tmp_path / "out-x"
    assert main(["promote", "build", "--from", "b-3", "--to", str(out), "--framework-root", str(fw)]) == 0
    assert fake_steps["source"] == (fw / "data" / "b-3").resolve()
    assert fake_steps["dest"] == out


def test_destination_c_from_and_to_expand_tilde(tmp_path, monkeypatch, fake_steps, capsys):
    home = tmp_path / "home"
    (home / "b").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    fw = _fw(tmp_path)
    assert main(["promote", "build", "--from", "~/b", "--to", "~/x", "--framework-root", str(fw)]) == 0
    assert fake_steps["source"] == (home / "b").resolve()
    assert fake_steps["dest"] == home / "x"


@pytest.mark.parametrize("given", ["rel/b", "../b"])
def test_destination_f_a_from_holding_a_separator_is_a_path(
    tmp_path, monkeypatch, fake_steps, capsys, given
):
    fw = _fw(tmp_path)
    (fw / "data" / "rel" / "b").mkdir(parents=True)  # the decoy
    (fw / "data" / "b").mkdir()
    work = tmp_path / "work" / "here"
    (work / "rel" / "b").mkdir(parents=True)
    (work.parent / "b").mkdir()
    monkeypatch.chdir(work)
    assert main(["promote", "build", "--from", given, "--to", "x", "--framework-root", str(fw)]) == 0
    assert fake_steps["source"] == (work / given).resolve()
    assert not str(fake_steps["source"]).startswith(str(fw.resolve()))


def test_a_clean_run_and_a_clean_dry_run_return_0(tmp_path, fake_steps, capsys):
    fw = _fw(tmp_path)
    fake_steps["steps"] = [
        Step("carve:look", lambda: "looked", readonly=True),
        Step("carve:write", lambda: "wrote"),
    ]
    argv = ["promote", "build", "--from", str(tmp_path), "--to", str(tmp_path / "o"), "--framework-root", str(fw)]
    assert main(argv) == 0
    out = capsys.readouterr().out
    assert "PASS    carve:look — looked" in out and "PASS    carve:write — wrote" in out
    assert main([*argv, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "PLANNED carve:write" in out
    assert "wrote" not in out


def test_a_failure_returns_2_with_the_resume_hint(tmp_path, fake_steps, capsys):
    fw = _fw(tmp_path)

    def broken():
        raise RuntimeError("`git add` exited 1: nope")

    fake_steps["steps"] = [
        Step("carve:ok", lambda: "fine"),
        Step("carve:broken", broken),
        Step("wire:after", lambda: "never"),
    ]
    argv = ["promote", "build", "--from", str(tmp_path), "--to", str(tmp_path / "o"), "--framework-root", str(fw)]
    assert main(argv) == 2
    out = capsys.readouterr().out
    assert "FAIL    carve:broken — `git add` exited 1: nope" in out
    assert "SKIP    wire:after" in out
    assert "--resume-from carve:broken" in out


def test_an_unknown_selector_is_an_error(tmp_path, fake_steps, capsys):
    fw = _fw(tmp_path)
    argv = ["promote", "build", "--from", str(tmp_path), "--to", str(tmp_path / "o"),
            "--framework-root", str(fw), "--stop-after", "nope"]
    assert main(argv) == 2
    assert "nope" in capsys.readouterr().err


def test_literal_rendering_6_a_step_detail_and_the_destination(tmp_path, fake_steps, capsys):
    fw = _fw(tmp_path)
    detail = "docs/[abc]*.md and [bold]x[/bold]"
    fake_steps["steps"] = [Step("carve:only", lambda: detail)]
    dest = tmp_path / "docs" / "[abc]*.md" / "[bold]x[" / "bold]" / "de-99"
    argv = ["promote", "build", "--from", str(tmp_path), "--to", str(dest), "--framework-root", str(fw)]
    assert main(argv) == 0
    out = capsys.readouterr().out
    assert f"carve:only — {detail}" in out
    assert str(dest) in out
    assert "docs/[abc]*.md/[bold]x[/bold]/de-99" in out


# --------------------------------------------------------------------------------------------
# `promote assets` (§4.3; §7.1 [Literal rendering] 2)
# --------------------------------------------------------------------------------------------


def _asset_tree(root: Path, toml: str, tracked: dict[str, str]) -> Path:
    init_repo(root, commit=False)
    write(root, {"hard-assets.toml": toml, **tracked})
    git(root, "add", "--", "hard-assets.toml", *tracked)
    return root


def test_assets_registers_with_its_help_and_reaches_its_handler(monkeypatch):
    parser, registry = build_parser()
    promote.register(registry)
    assert "assets" in registry.group("promote").names()
    help_text = " ".join(registry.group("promote").parser.format_help().split())
    assert "check the parent's hard-asset manifest ($0)" in help_text
    args = parse_arguments(["promote", "assets", "--framework-root", "/fw-root-x"])
    assert args._handler is promote._cmd_promote_assets
    assert args.framework_root == "/fw-root-x"


def test_assets_renders_the_rules_table_columns_and_publish_cells(tmp_path, capsys):
    root = _asset_tree(
        tmp_path / "fw",
        textwrap.dedent(
            """
            [[rule]]
            paths = ["hard-assets.toml"]
            promote = "carry"
            publish = true
            reason = "rule-one-reason"

            [[rule]]
            paths = ["docs/**"]
            promote = "archive"
            source = "parent"
            publish = false
            reason = "rule-two-reason"

            [[rule]]
            paths = ["plans/**"]
            promote = "carry"
            publish = "plan"
            reason = "rule-three-reason"

            [[rule]]
            paths = ["scratch/**"]
            promote = "drop"
            reason = "rule-four-reason"
            """
        ),
        {"docs/a.md": "", "docs/b.md": "", "plans/p.md": ""},
    )
    assert promote._cmd_promote_assets(_args(framework_root=str(root))) == 0
    out = capsys.readouterr().out
    header = next(line for line in out.splitlines() if "Paths" in line)
    columns = ("#", "Paths", "Promote", "Source", "Publish", "Matched", "Reason")
    positions = [header.index(column) for column in columns]
    assert positions == sorted(positions)
    assert re.search(r"\b1\b.*hard-assets\.toml.*carry.*build.*yes.*\b1\b.*rule-one-reason",
                     _row(out, "rule-one-reason"))
    assert re.search(r"docs/\*\*.*archive.*parent.*no.*\b2\b.*rule-two-reason",
                     _row(out, "rule-two-reason"))
    assert re.search(r"plans/\*\*.*carry.*build.*plan.*\b1\b.*rule-three-reason",
                     _row(out, "rule-three-reason"))
    assert re.search(r"scratch/\*\*.*drop.*build.*—.*\b0\b.*rule-four-reason",
                     _row(out, "rule-four-reason"))
    assert "4 tracked path(s), 4 rule(s), 0 finding(s)." in out
    assert "assets PASSED" in out


def test_literal_rendering_2_paths_reason_and_a_findings_subject(tmp_path, capsys):
    root = _asset_tree(
        tmp_path / "fw",
        textwrap.dedent(
            """
            [[rule]]
            paths = ["hard-assets.toml", "docs/[abc]*.md"]
            promote = "carry"
            reason = "[bold]x[/bold]"
            """
        ),
        {"docs/a1.md": "", "[bold]x[/bold]": ""},
    )
    assert promote._cmd_promote_assets(_args(framework_root=str(root))) == 2
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert any("docs/[abc]*.md" in line for line in lines)
    reason = next(line for line in lines if "hard-assets.toml" in line and "carry" in line)
    assert "[bold]x[/bold]" in reason
    finding = next(line for line in lines if "unclassified" in line)
    assert "[bold]x[/bold]" in finding
    assert "assets FAILED" in out


def test_literal_rendering_2_a_findings_detail(tmp_path, monkeypatch, capsys):
    from delta_console.assets import AssetFinding, AssetReport, AssetRule

    rule = AssetRule(index=1, paths=["docs/[abc]*.md"], promote="carry", reason="[bold]x[/bold]")
    report = AssetReport(
        tmp_path,
        rules=[rule],
        matches={1: []},
        findings=[AssetFinding("stale", "[bold]x[/bold]", "detail docs/[abc]*.md [bold]x[/bold]")],
        tracked=0,
    )
    monkeypatch.setattr(promote, "check_assets", lambda root: report)
    assert promote._cmd_promote_assets(_args(framework_root=str(tmp_path))) == 2
    out = capsys.readouterr().out
    assert "detail docs/[abc]*.md [bold]x[/bold]" in out
    row = next(line for line in out.splitlines() if "stale" in line)
    assert "[bold]x[/bold]" in row.split("detail")[0]


# --------------------------------------------------------------------------------------------
# `promote assets --from` (§4.4; §7.1 [Literal rendering] 3; §4.3's preview error)
# --------------------------------------------------------------------------------------------


def _preview_parent(root: Path, toml: str, tracked: dict[str, str]) -> Path:
    _asset_tree(root, toml, tracked)
    git(root, "commit", "-q", "-m", "parent")
    return root


def _preview_build(root: Path, tracked: dict[str, str]) -> Path:
    init_repo(root, commit=False)
    write(root, tracked)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "build")
    return root


_CATCH_ALL = """
[[rule]]
paths = ["**"]
promote = "carry"
reason = "everything"
"""


def test_literal_rendering_3_the_carry_previews_paths_and_heading(tmp_path, capsys):
    fw = _preview_parent(
        tmp_path / "fw", _CATCH_ALL, {"docs/[abc]*.md": "glob\n", "[bold]x[/bold]": "tag\n"}
    )
    source = _preview_build(tmp_path / "fw" / "data" / "b[b]-1", {"README.md": "build\n"})
    argv = ["promote", "assets", "--from", str(source), "--framework-root", str(fw)]
    assert main(argv) == 0
    lines = capsys.readouterr().out.splitlines()
    assert f"Carry preview — into a parent carved from {source.resolve()}" in lines
    assert "[b]" in str(source.resolve())
    carry = lines.index("carry (3):")
    listed = [line.strip() for line in lines[carry + 1 : carry + 4]]
    assert listed == ["[bold]x[/bold]", "docs/[abc]*.md", "hard-assets.toml"]


def test_a_long_preview_group_lists_twenty_and_counts_the_rest(tmp_path, capsys):
    tracked = {f"docs/p{n:02d}.md": "p\n" for n in range(23)}
    fw = _preview_parent(tmp_path / "fw", _CATCH_ALL, tracked)
    _preview_build(tmp_path / "fw" / "data" / "b-1", {"README.md": "build\n"})
    assert main(["promote", "assets", "--from", "b-1", "--framework-root", str(fw)]) == 0
    lines = capsys.readouterr().out.splitlines()
    carry = lines.index("carry (24):")
    assert [line.strip() for line in lines[carry + 1 : carry + 21]] == [
        f"docs/p{n:02d}.md" for n in range(20)
    ]
    assert lines[carry + 21].strip() == "… +4 more"


@pytest.mark.parametrize("cause", ["exclude-in-modules", "missing-source"])
def test_a_preview_that_raises_reaches_mains_boundary(tmp_path, capsys, cause):
    toml = """
    [[rule]]
    paths = ["modules/core/secret/**"]
    promote = "exclude"
    reason = "never"
    """ + _CATCH_ALL
    fw = _preview_parent(tmp_path / "fw", textwrap.dedent(toml), {"README.md": "parent\n"})
    if cause == "exclude-in-modules":
        _preview_build(
            tmp_path / "fw" / "data" / "b-1",
            {"README.md": "build\n", "modules/core/secret/key.py": "KEY = 1\n"},
        )
    assert main(["promote", "assets", "--from", "b-1", "--framework-root", str(fw)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")
    assert "FAILED" not in captured.err


# --------------------------------------------------------------------------------------------
# `promote refs` (§4.5; §7.1 [Literal rendering] 4)
# --------------------------------------------------------------------------------------------


def test_refs_registers_with_its_help_and_reaches_its_handler(monkeypatch):
    parser, registry = build_parser()
    promote.register(registry)
    assert "refs" in registry.group("promote").names()
    help_text = " ".join(registry.group("promote").parser.format_help().split())
    assert "list dangling documentation citations and memory links ($0)" in help_text
    args = parse_arguments(["promote", "refs", "--framework-root", "/fw-refs"])
    assert args._handler is promote._cmd_promote_refs
    assert args.framework_root == "/fw-refs"
    seen = {}

    def handler(args):
        seen["root"] = args.framework_root
        return 0

    monkeypatch.setattr(promote, "_cmd_promote_refs", handler)
    assert main(["promote", "refs", "--framework-root", "/fw-refs"]) == 0
    assert seen == {"root": "/fw-refs"}


def _refs_report(monkeypatch, refs: list[Reference], summary: str | None = None) -> None:
    class Report(ReferenceReport):
        def summary(self) -> str:
            return summary if summary is not None else super().summary()

    report = Report(Path("t"), refs)
    monkeypatch.setattr(promote, "find_dangling", lambda root: report)


def _refs(tmp_path) -> int:
    return promote._cmd_promote_refs(argparse.Namespace(framework_root=str(tmp_path)))


def test_literal_rendering_4_promote_refs_cells_header_and_summary(tmp_path, monkeypatch, capsys):
    refs = [
        Reference("notes/[bold]x[/bold].md", 7, "path", "docs/[abc]*.md"),
        Reference("mem/[bold]m[/bold].md", 2, "memory", "a-rule"),
    ]
    _refs_report(monkeypatch, refs, summary="[bold]summary[/bold] line")
    assert _refs(tmp_path) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    row = _row(out, "path")
    assert "docs/[abc]*.md" in row  # the Target cell
    assert "notes/[bold]x[/bold].md:7" in row  # the Cited-from cell
    assert "File with memory [[links]]" in lines
    assert any("mem/[bold]m[/bold].md" in line for line in lines)
    assert "[bold]summary[/bold] line" in lines


def test_refs_groups_by_target_sorted_by_count_and_caps_cited_from(
    tmp_path, monkeypatch, capsys
):
    refs = [
        Reference("a.md", 1, "name", "ONCE.md"),
        *(Reference(f"s{i}.md", i, "path", "docs/often.md") for i in range(1, 6)),
        Reference("b.md", 4, "link", "docs/twice"),
        Reference("c.md", 9, "link", "docs/twice"),
    ]
    _refs_report(monkeypatch, refs)
    assert _refs(tmp_path) == 0
    out = capsys.readouterr().out
    targets = [t for line in out.splitlines() for t in ("docs/often.md", "docs/twice", "ONCE.md") if t in line]
    assert targets == ["docs/often.md", "docs/twice", "ONCE.md"]
    often = _row(out, "docs/often.md")
    assert "s1.md:1, s2.md:2, s3.md:3, +2 more" in often
    assert " 5 " in often
    assert "s4.md" not in out
    assert "b.md:4, c.md:9" in _row(out, "docs/twice")
    assert "File with memory" not in out


def test_refs_ties_on_count_sort_by_kind_then_target(tmp_path, monkeypatch, capsys):
    refs = [
        Reference("a.md", 1, "path", "docs/zz.md"),
        Reference("a.md", 2, "path", "docs/aa.md"),
        Reference("a.md", 3, "link", "docs/mm"),
    ]
    _refs_report(monkeypatch, refs)
    _refs(tmp_path)
    out = capsys.readouterr().out
    order = [t for line in out.splitlines() for t in ("docs/zz.md", "docs/aa.md", "docs/mm") if t in line]
    assert order == ["docs/mm", "docs/aa.md", "docs/zz.md"]


def test_refs_memory_table_sorts_by_count_then_file(tmp_path, monkeypatch, capsys):
    refs = [
        Reference("b-one.md", 1, "memory", "x"),
        Reference("a-one.md", 1, "memory", "x"),
        Reference("z-two.md", 1, "memory", "x"),
        Reference("z-two.md", 2, "memory", "y"),
    ]
    _refs_report(monkeypatch, refs)
    assert _refs(tmp_path) == 0
    out = capsys.readouterr().out
    files = [f for line in out.splitlines() for f in ("z-two.md", "a-one.md", "b-one.md") if f in line]
    assert files == ["z-two.md", "a-one.md", "b-one.md"]
    assert " 2 " in _row(out, "z-two.md")
    assert "Kind" not in out  # no dangling table without a dangling citation


# --------------------------------------------------------------------------------------------
# `promote tests` (§4.6; §7.1 [Same-named tests] 6, 7; §7.1 [Literal rendering] 5)
# --------------------------------------------------------------------------------------------

_TEST_REL = "modules/core/tests/test_a.py"


def _tests_fw(tmp_path: Path, parent: dict, build: dict, name: str = "b-1") -> Path:
    fw = write(tmp_path / "fw", parent)
    write(fw / "data" / name, build)
    return fw


def _snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_tests_registers_with_its_help_and_reaches_its_handler(monkeypatch):
    parser, registry = build_parser()
    promote.register(registry)
    assert "tests" in registry.group("promote").names()
    help_text = " ".join(registry.group("promote").parser.format_help().split())
    assert "list same-named tests whose body a build changed ($0)" in help_text
    args = parse_arguments(["promote", "tests", "--build", "b-4", "--framework-root", "/fw-tests"])
    assert args._handler is promote._cmd_promote_tests
    assert (args.build, args.framework_root) == ("b-4", "/fw-tests")
    seen = {}

    def handler(args):
        seen.update(build=args.build, root=args.framework_root)
        return 0

    monkeypatch.setattr(promote, "_cmd_promote_tests", handler)
    assert main(["promote", "tests", "--build", "b-4", "--framework-root", "/fw-tests"]) == 0
    assert seen == {"build": "b-4", "root": "/fw-tests"}


def test_tests_without_a_build_is_an_error_through_main(tmp_path, capsys):
    (tmp_path / "data").mkdir()
    assert main(["promote", "tests", "--framework-root", str(tmp_path)]) == 2
    assert capsys.readouterr().err.startswith("error: --build <name> is required")


def test_same_named_7_exits_0_with_the_rows_and_summary_and_writes_nothing(tmp_path, capsys):
    fw = _tests_fw(
        tmp_path,
        {_TEST_REL: "def test_a():\n    assert 1 == 1\n\n\ndef test_b():\n    assert 2\n"},
        {_TEST_REL: "def test_b():\n    assert 2\n\n\n\ndef test_a():\n    assert True\n"},
    )
    before = _snapshot(tmp_path)
    assert main(["promote", "tests", "--build", "b-1", "--framework-root", str(fw)]) == 0
    assert _snapshot(tmp_path) == before
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == f"Same-named tests — {fw.resolve()} against {(fw / 'data' / 'b-1').resolve()}"
    header = _row(out, "Parent line")
    assert [header.index(c) for c in ("File", "Test", "Parent line", "Build line")] == sorted(
        header.index(c) for c in ("File", "Test", "Parent line", "Build line")
    )
    row = _row(out, "test_a")
    assert re.search(rf"{re.escape(_TEST_REL)}\s.*test_a\s.*\b1\b.*\b6\b", row)
    assert not re.search(r"\btest_b\b", out)
    assert lines[-1] == (
        "1 same-named test(s) with a different body, of 2 compared in 1 shared test file(s)"
    )


def test_same_named_7_no_differing_test_and_one_unparsed_prints_no_table(tmp_path, capsys):
    fw = _tests_fw(
        tmp_path,
        {_TEST_REL: "def test_a():\n    assert 1\n"},
        {_TEST_REL: "def test_a(:\n"},
    )
    assert main(["promote", "tests", "--build", "b-1", "--framework-root", str(fw)]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert "File" not in out and "Parent line" not in out
    assert not any(ch in out for ch in "┏┃━│─")
    assert lines[1:] == [
        f"not parsed: {_TEST_REL}",
        "0 same-named test(s) with a different body, of 0 compared in 1 shared test file(s); "
        "1 file(s) not parsed",
    ]


def test_same_named_6_a_missing_build_maps_to_exit_2(tmp_path, capsys):
    fw = write(tmp_path / "fw", {_TEST_REL: "def test_a():\n    pass\n", "data/.keep": ""})
    assert main(["promote", "tests", "--build", "absent-b", "--framework-root", str(fw)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: ")
    assert "absent-b" in captured.err


def test_literal_rendering_5_promote_tests_file_name_roots_and_notice(
    tmp_path, monkeypatch, capsys
):
    glob, tag = "docs/[abc]*.md", "[bold]x[/bold]"
    fw = tmp_path / "[abc]*" / "[bold]fw[" / "bold]"
    (fw / "data" / "b-1").mkdir(parents=True)
    parent_root, build_root = Path(f"/p/{glob}/{tag}"), Path(f"/b/{tag}/{glob}")
    report = SameNameReport(
        parent_root,
        build_root,
        differing=[SameNameTest(glob, tag, 3, 4)],
        compared=1,
        shared_files=2,
        unparsed=[f"{tag}/{glob}"],
    )
    seen = {}

    def fake(parent, build):
        seen.update(parent=parent, build=build)
        return report

    monkeypatch.setattr(promote, "find_same_name_tests", fake)
    assert promote._cmd_promote_tests(argparse.Namespace(framework_root=str(fw), build="b-1")) == 0
    assert seen == {"parent": fw.resolve(), "build": fw.resolve() / "data" / "b-1"}
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == f"Same-named tests — {parent_root} against {build_root}"
    row = _row(out, "4")
    assert glob in row and tag in row
    assert f"not parsed: {tag}/{glob}" in lines
    assert lines[-1] == report.summary()


def test_literal_rendering_5_a_real_bracketed_tree_end_to_end(tmp_path, capsys):
    fw = tmp_path / "docs" / "[abc]*.md" / "[bold]x[" / "bold]" / "fw"
    bad = "modules/[bold]x[/tests/test_bad.py"
    _tests_fw(
        fw.parent,
        {_TEST_REL: "def test_a():\n    assert 1\n", bad: "def test_q():\n    pass\n"},
        {_TEST_REL: "def test_a():\n    assert 0\n", bad: "def test_q(:\n"},
    )
    fw = fw.parent / "fw"
    assert main(["promote", "tests", "--build", "b-1", "--framework-root", str(fw)]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith(f"Same-named tests — {fw.resolve()} against ")
    assert "docs/[abc]*.md/[bold]x[/bold]/fw" in out
    assert f"not parsed: {bad}" in out.splitlines()


# --------------------------------------------------------------------------------------------
# Core §4.1 subcommand-flag case (1) over all six `promote` subcommands
# --------------------------------------------------------------------------------------------

_SIX = {
    "gaps": [],
    "check": [],
    "build": ["--from", "b-1", "--to", "/dest-x"],
    "assets": [],
    "refs": [],
    "tests": ["--build", "b-1"],
}


def test_all_six_promote_subcommands_are_registered():
    parser, registry = build_parser()
    promote.register(registry)
    assert set(_SIX) <= set(registry.group("promote").names())


@pytest.mark.parametrize("leaf", list(_SIX))
def test_subcommand_flag_a_top_level_root_survives(leaf):
    args = parse_arguments(["--framework-root", "/top-root-p", "promote", leaf, *_SIX[leaf]])
    assert args.framework_root == "/top-root-p"
    assert args.promote_subcommand == leaf


@pytest.mark.parametrize("leaf", list(_SIX))
def test_subcommand_flag_one_after_the_subcommand_wins(leaf):
    argv = ["--framework-root", "/top-root-p", "promote", leaf, *_SIX[leaf]]
    args = parse_arguments([*argv, "--framework-root", "/sub-root-p"])
    assert args.framework_root == "/sub-root-p"
    args = parse_arguments(["promote", leaf, *_SIX[leaf], "--framework-root", "/sub-root-p"])
    assert args.framework_root == "/sub-root-p"


@pytest.mark.parametrize("leaf", list(_SIX))
def test_subcommand_flag_neither_style_leaves_none_at_the_handler(leaf, monkeypatch):
    seen = []
    monkeypatch.setattr(promote, f"_cmd_promote_{leaf}", lambda args: seen.append(args.framework_root) or 0)
    tail = _SIX[leaf]
    assert main(["--framework-root", "/top-root-p", "promote", leaf, *tail]) == 0
    assert main(["promote", leaf, *tail, "--framework-root", "/sub-root-p"]) == 0
    assert seen == ["/top-root-p", "/sub-root-p"]
