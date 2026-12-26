"""`promote gaps` and `promote check`: handlers, rendering and registration."""

import argparse
from pathlib import Path

import pytest

from delta_console import promotion
from delta_console.cli import CommandRegistry, build_parser, main, parse_arguments, resolve_framework_root
from delta_console.commands import promote
from delta_console.promotion import ConstantGap, GapUnit, PromotionGapReport
from tests.gitrepo import git, init_repo


@pytest.fixture(autouse=True)
def _wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.delenv("NO_COLOR", raising=False)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _parent(tmp_path: Path, source: str, prose: str, allow: str | None = None) -> Path:
    root = tmp_path / "parent"
    _write(root / "modules" / "core" / "src" / "mod.py", source)
    _write(root / ".ai" / "_directives" / "d.md", prose)
    if allow is not None:
        _write(root / "promotion-gaps.toml", allow)
    return root


def _fake_report(tree_root: Path, *constants: ConstantGap, **kwargs) -> PromotionGapReport:
    return PromotionGapReport(tree_root=tree_root, constants=list(constants), **kwargs)


def _gap(name="_GAP", missing=("missing value",), covered=(), **kwargs) -> ConstantGap:
    units = [GapUnit(t) for t in missing] + [GapUnit(t, True) for t in covered]
    return ConstantGap(name, kwargs.pop("source_file", "a/b.py"), 7, "string", units, **kwargs)


# --- Commands --------------------------------------------------------------------------------


def test_commands_1_gaps_returns_0_and_passes_build(monkeypatch, tmp_path, capsys):
    seen = []

    def fake(root, *, build=None):
        seen.append((root, build))
        return _fake_report(tmp_path, _gap())

    monkeypatch.setattr(promote, "build_report", fake)
    assert main(["promote", "gaps", "--framework-root", str(tmp_path), "--build", "b1"]) == 0
    assert seen == [(tmp_path.resolve(), "b1")]
    assert main(["promote", "gaps", "--framework-root", str(tmp_path)]) == 0
    assert seen[-1] == (tmp_path.resolve(), None)
    assert "1 gating finding(s), 0 suppressed." in capsys.readouterr().out


def test_commands_1_check_fails_with_row_and_summary_before_verdict(tmp_path, capsys):
    root = _parent(tmp_path, "_GATING = 'a gating literal'\n", "prose")
    assert main(["promote", "check", "--framework-root", str(root)]) == 2
    out = capsys.readouterr().out
    row = out.index("_GATING")
    summary = out.index("1 gating finding(s), 0 suppressed.")
    failed = out.index("check FAILED — 1 unreviewed promotion gap(s).")
    assert row < summary < failed
    assert "a gating literal" in out
    assert "check PASSED" not in out


def test_commands_1_check_passes_when_clean(tmp_path, capsys):
    root = _parent(tmp_path, "_OK = 'a stated literal'\n", "it holds a stated literal here")
    assert main(["promote", "check", "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "check PASSED — no unreviewed promotion gaps." in out
    assert "check FAILED" not in out
    assert "0 gating finding(s), 0 suppressed." in out


def test_commands_1_check_flips_when_literal_is_written(tmp_path, capsys):
    root = _parent(tmp_path, "_GATING = 'a gating literal'\n", "prose")
    assert main(["promote", "check", "--framework-root", str(root)]) == 2
    _write(root / ".ai" / "_directives" / "d.md", "now a gating literal is stated")
    assert main(["promote", "check", "--framework-root", str(root)]) == 0


def test_commands_1_gaps_exits_0_even_with_findings(tmp_path):
    root = _parent(tmp_path, "_GATING = 'a gating literal'\n", "prose")
    assert main(["promote", "gaps", "--framework-root", str(root)]) == 0


def test_commands_2_flags_parse_with_defaults():
    args = parse_arguments(["promote", "gaps", "--framework-root", "/r"])
    assert args.build is None and args.tier2 is False
    args = parse_arguments(["promote", "check", "--build", "b1", "--tier2"])
    assert args.build == "b1" and args.tier2 is True
    assert args._handler is promote._cmd_promote_check


def test_commands_2_heading_names_tree_and_differing_prose_root(tmp_path, capsys):
    root = tmp_path / "parent"
    _write(root / ".ai" / "_directives" / "d.md", "prose")
    _write(root / "data" / "b1" / "modules" / "m" / "src" / "x.py", "_BUILD_ONLY = 'build only literal'\n")
    assert main(["promote", "gaps", "--framework-root", str(root), "--build", "b1"]) == 0
    out = capsys.readouterr().out
    tree = (root / "data" / "b1").resolve()
    assert f"Promotion gaps — scanned {tree}" in out
    assert f"directives and promotion-gaps.toml from {root.resolve()}" in out
    assert "_BUILD_ONLY" in out and "build only literal" in out

    plain = _parent(tmp_path / "other", "_X = 'some literal'\n", "prose")
    main(["promote", "gaps", "--framework-root", str(plain)])
    assert "directives and promotion-gaps.toml from" not in capsys.readouterr().out


def test_commands_3_suppressed_gap_row_and_covered_allowlist_entry(tmp_path, capsys):
    source = "_SUPPRESSED = 'suppressed literal'\n_COVERED = 'covered literal'\n"
    root = _parent(
        tmp_path,
        source,
        "the covered literal is stated",
        '[allow]\n_SUPPRESSED = "reviewed"\n_COVERED = "also reviewed"\n',
    )
    assert main(["promote", "gaps", "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out
    line = next(ln for ln in out.splitlines() if "_SUPPRESSED" in ln)
    assert "GAP (suppressed)" in line
    assert "_COVERED" not in out
    assert "0 gating finding(s), 1 suppressed." in out
    assert main(["promote", "check", "--framework-root", str(root)]) == 0


def test_commands_3_partial_shows_missing_only(tmp_path, capsys):
    root = _parent(tmp_path, "_P = ['stated one', 'absent two']\n", "stated one is here")
    main(["promote", "gaps", "--framework-root", str(root)])
    out = capsys.readouterr().out
    assert "PARTIAL" in out and "absent two" in out and "stated one" not in out


def test_commands_3_verdict_styles(monkeypatch, tmp_path):
    for verdict_name, (gap, style) in {
        "GAP": (_gap(), "red"),
        "PARTIAL": (_gap(covered=("ok value",)), "yellow"),
    }.items():
        cell = promote._verdict_cell(gap)
        assert cell.plain == verdict_name and cell.style == style
    suppressed = promote._verdict_cell(_gap(suppressed=True))
    assert suppressed.plain == "GAP (suppressed)" and suppressed.style == "red"
    covered = promote._verdict_cell(_gap(missing=(), covered=("ok value",)))
    assert covered.plain == "COVERED" and covered.style == "green"


def test_commands_3_tier2_table_only_under_flag(tmp_path, capsys):
    root = _parent(tmp_path, "def lead_symbol(): pass\n", "prose")
    main(["promote", "gaps", "--framework-root", str(root)])
    assert "Tier 2" not in capsys.readouterr().out
    main(["promote", "gaps", "--framework-root", str(root), "--tier2"])
    out = capsys.readouterr().out
    assert "Tier 2 — symbol leads" in out and "lead_symbol" in out
    assert main(["promote", "check", "--framework-root", str(root), "--tier2"]) == 0
    assert "Tier 2 — symbol leads" in capsys.readouterr().out


def test_commands_4_register_creates_group_with_help():
    parser, registry = build_parser()
    promote.register(registry)
    assert registry.names() == ["promote"]
    assert {"check", "gaps"} <= set(registry.group("promote").names())
    assert registry.group("promote").help == promote._PROMOTE_HELP
    assert promote._PROMOTE_HELP == (
        "promotion: the gap report and gate, the executor, and the hard-asset, reference and "
        "same-named test reports ($0)"
    )
    text = " ".join(parser.format_help().split())
    assert f"promote {promote._PROMOTE_HELP}" in text


def test_commands_4_register_adopts_help_of_a_helpless_group():
    parser, registry = build_parser()
    registry.group("promote").command("other", help="o", handler=lambda a: 0)
    assert registry.group("promote").help is None
    promote.register(registry)
    assert registry.names() == ["promote"]
    assert {"check", "gaps", "other"} <= set(registry.group("promote").names())
    assert registry.group("promote").help == promote._PROMOTE_HELP
    assert f"promote {promote._PROMOTE_HELP}" in " ".join(parser.format_help().split())


def test_commands_4_discovered_by_the_real_registry():
    args = parse_arguments(["promote", "gaps"])
    assert args._handler is promote._cmd_promote_gaps


# --- Literal rendering -----------------------------------------------------------------------


@pytest.mark.parametrize("command", ["gaps", "check"])
def test_literal_rendering_1_cells_and_root(tmp_path, capsys, monkeypatch, command):
    tree = tmp_path / "root [bold]x[/bold] [abc]"
    gap = _gap(
        name="[bold]_NAME[/bold]",
        missing=("docs/[abc]*.md", "[bold]x[/bold]"),
        source_file="docs/[abc]*.md",
    )
    report = _fake_report(tree, gap, symbols=[], prose_root=tree)
    report.symbols.append(promotion.SymbolLead("[red]sym[/red]", "p/[abc].py", 3, "function"))
    handler = {"gaps": promote._cmd_promote_gaps, "check": promote._cmd_promote_check}[command]
    ns = argparse.Namespace(framework_root=str(tmp_path), build=None, tier2=True)
    monkeypatch.setattr(promote, "build_report", lambda root, *, build=None: report)
    handler(ns)
    out = capsys.readouterr().out
    assert f"Promotion gaps — scanned {tree}" in out
    for literal in ("[bold]_NAME[/bold]", "docs/[abc]*.md:7", "docs/[abc]*.md", "[bold]x[/bold]",
                    "[red]sym[/red]", "p/[abc].py:3"):
        assert literal in out


def test_literal_rendering_7_heading_is_one_whole_line(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("COLUMNS", "40")
    root = Path("/" + "r" * 499)
    assert len(str(root)) == 500
    monkeypatch.setattr(promote, "build_report", lambda r, *, build=None: _fake_report(root))
    for handler in (promote._cmd_promote_gaps, promote._cmd_promote_check):
        handler(argparse.Namespace(framework_root=str(tmp_path), build=None, tier2=False))
        lines = capsys.readouterr().out.splitlines()
        assert f"Promotion gaps — scanned {root}" in lines


# --- The build's prose root, through the command ---------------------------------------------


def test_prose_root_1_build_gaps_names_the_gap_and_prose_root(tmp_path, capsys):
    root = tmp_path / "parent"
    _write(root / ".ai" / "_directives" / "d.md", "parent names parent_value")
    _write(root / "promotion-gaps.toml", '[allow]\n_ALLOWED = "ok"\n')
    _write(
        root / "data" / "b1" / "modules" / "m" / "src" / "x.py",
        "_NAMED = 'parent_value'\n_ALLOWED = 'allowed value'\n_OTHER = 'other value'\n",
    )
    assert main(["promote", "gaps", "--framework-root", str(root), "--build", "b1"]) == 0
    out = capsys.readouterr().out
    assert "_OTHER" in out and "_NAMED" not in out
    assert "GAP (suppressed)" in out
    assert f"from {root.resolve()}" in out
    assert "1 gating finding(s), 1 suppressed." in out


# --- Consumed names --------------------------------------------------------------------------


def test_consumed_names_1_core_utilities(tmp_path, monkeypatch):
    assert resolve_framework_root(str(tmp_path)) == tmp_path.resolve()
    assert callable(main) and callable(parse_arguments) and callable(build_parser)
    assert CommandRegistry.group and promote.register
    monkeypatch.setenv("DELTA_FRAMEWORK_ROOT", str(tmp_path))
    repo = init_repo(tmp_path / "repo")
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == "main"


# --- promote build ---------------------------------------------------------------------------

from delta_console import promote_build as _pb  # noqa: E402
from delta_console.steps import FAIL, PASS, PLANNED, SKIP, RunResult, StepResult  # noqa: E402


@pytest.fixture
def seen_promote(monkeypatch):
    """Replace the executor: record what the handler hands it and return a passing run."""
    seen: dict = {}

    def fake(source, dest, **kwargs):
        seen.update(source=source, dest=dest, **kwargs)
        return RunResult(steps=[StepResult("carve:validate_source", PASS, "ok")], dry_run=kwargs["dry_run"])

    monkeypatch.setattr(promote, "promote", fake)
    return seen


def test_build_registers_the_leaf_and_its_flags():
    args = parse_arguments(
        ["promote", "build", "--from", "b-1", "--to", "out", "--dry-run", "--stop-after", "carve",
         "--resume-from", "wire", "--framework-root", "/x"]
    )
    assert args._handler is promote._cmd_promote_build
    assert (args.source, args.dest, args.dry_run) == ("b-1", "out", True)
    assert (args.stop_after, args.resume_from) == ("carve", "wire")
    defaults = parse_arguments(["promote", "build", "--from", "b", "--to", "o"])
    assert (defaults.dry_run, defaults.stop_after, defaults.resume_from) == (False, None, None)
    assert "build" in promote_help_names()


def promote_help_names():
    parser, registry = build_parser()
    promote.register(registry)
    return registry.group("promote").names()


def test_build_a_bare_from_is_a_build_under_data(tmp_path, seen_promote):
    assert main(["promote", "build", "--from", "b-1", "--to", str(tmp_path / "x"),
                 "--framework-root", str(tmp_path)]) == 0
    assert seen_promote["source"] == tmp_path.resolve() / "data" / "b-1"
    assert seen_promote["parent"] == tmp_path.resolve()
    assert seen_promote["dry_run"] is False
    assert seen_promote["stop_after"] is None and seen_promote["resume_from"] is None
    assert callable(seen_promote["on_step"])


def test_build_passes_the_selectors_and_dry_run(tmp_path, seen_promote):
    main(["promote", "build", "--from", "b", "--to", "o", "--dry-run", "--stop-after", "carve",
          "--resume-from", "carve:copy_tree", "--framework-root", str(tmp_path)])
    assert seen_promote["dry_run"] is True
    assert seen_promote["stop_after"] == "carve"
    assert seen_promote["resume_from"] == "carve:copy_tree"


def test_executor_13c_tilde_from_and_to_are_both_expanded(tmp_path, monkeypatch, seen_promote):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    main(["promote", "build", "--from", "~/b", "--to", "~/x", "--framework-root", str(tmp_path)])
    assert seen_promote["source"] == tmp_path / "home" / "b"
    assert seen_promote["dest"] == tmp_path / "home" / "x"


@pytest.mark.parametrize("given", ["rel/b", "../b", "./b"])
def test_executor_13f_a_value_with_a_separator_is_a_path_as_given(tmp_path, seen_promote, given):
    (tmp_path / "data" / "rel" / "b").mkdir(parents=True)  # a decoy under data/
    main(["promote", "build", "--from", given, "--to", "o", "--framework-root", str(tmp_path)])
    assert seen_promote["source"] == Path(given)
    assert seen_promote["source"] != tmp_path / "data" / "rel" / "b"


def test_build_an_absolute_from_is_a_path(tmp_path, seen_promote):
    main(["promote", "build", "--from", str(tmp_path / "abs-b"), "--to", "o",
          "--framework-root", str(tmp_path)])
    assert seen_promote["source"] == tmp_path / "abs-b"


def test_build_a_clean_run_returns_0_and_renders_each_step(tmp_path, capsys, monkeypatch):
    def fake(source, dest, *, on_step, **kwargs):
        results = [
            StepResult("carve:validate_source", PASS, "fine"),
            StepResult("carve:copy_tree", PLANNED),
            StepResult("wire:host_poetry_install", SKIP, "after --stop-after carve"),
        ]
        for r in results:
            on_step(r)
        return RunResult(steps=results, dry_run=True)

    monkeypatch.setattr(promote, "promote", fake)
    assert main(["promote", "build", "--from", "b", "--to", "out", "--dry-run",
                 "--framework-root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "PASS" in out and "carve:validate_source" in out and "fine" in out
    assert "PLANNED" in out and "SKIP" in out and "after --stop-after carve" in out
    assert "dry run" in out
    assert "re-enter" not in out


def test_build_a_failure_returns_2_with_the_resume_hint(tmp_path, capsys, monkeypatch):
    def fake(source, dest, *, on_step, **kwargs):
        results = [
            StepResult("carve:validate_source", PASS),
            StepResult("wire:docker_rebuild", FAIL, "boom"),
            StepResult("wire:verify_host_import", SKIP),
        ]
        for r in results:
            on_step(r)
        return RunResult(steps=results)

    monkeypatch.setattr(promote, "promote", fake)
    assert main(["promote", "build", "--from", "b", "--to", "out",
                 "--framework-root", str(tmp_path)]) == 2
    out = capsys.readouterr().out
    assert "FAIL" in out and "boom" in out
    assert "--resume-from wire:docker_rebuild" in out


def test_build_an_unknown_selector_is_a_2_not_a_traceback(tmp_path, capsys):
    assert main(["promote", "build", "--from", "b", "--to", str(tmp_path / "o"),
                 "--stop-after", "nope", "--framework-root", str(tmp_path)]) == 2
    shown = capsys.readouterr()
    # `main`'s boundary prints it: the handler raises, and never prints `error:` itself
    assert shown.err.startswith("error: ") and "nope" in shown.err
    assert "error:" not in shown.out


def test_build_end_to_end_a_bad_source_fails_through_the_real_executor(tmp_path, capsys):
    (tmp_path / "data" / "b").mkdir(parents=True)
    dest = tmp_path / "out"
    assert main(["promote", "build", "--from", "b", "--to", str(dest), "--dry-run",
                 "--framework-root", str(tmp_path)]) == 2
    out = capsys.readouterr().out
    assert "carve:validate_source" in out and "FAIL" in out
    assert "--resume-from carve:validate_source" in out
    assert not dest.exists()


def test_build_end_to_end_a_dry_run_of_a_real_build_returns_0(tmp_path, capsys, monkeypatch):
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "T")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "t@example.invalid")
    # The framework root is a clean parent: the carry's gate reads its manifest and its status.
    init_repo(tmp_path)
    _write(tmp_path / "hard-assets.toml", _CLEAN)
    _write(tmp_path / ".gitignore", "data/\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-m", "the parent")
    build = init_repo(tmp_path / "data" / "b-1", commit=False)
    _write(build / "docker-compose.yml", "name: b-1\n")
    _write(build / "pyproject.toml", "x = 1\n")
    _write(build / "modules/core/src/delta/__init__.py", "")
    _write(build / "modules/orchestrator/src/delta/__init__.py", "")
    git(build, "add", "-A")
    git(build, "commit", "-m", "b")
    dest = tmp_path / "out"
    assert main(["promote", "build", "--from", "b-1", "--to", str(dest), "--dry-run",
                 "--framework-root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "PLANNED" in out and "carve:copy_tree" in out
    assert not dest.exists()


# --- Literal rendering -----------------------------------------------------------------------


def test_literal_rendering_6_promote_build_detail_and_destination_render_as_given(
    tmp_path, capsys, monkeypatch
):
    detail = "docs/[abc]*.md and [bold]x[/bold]"

    def fake(source, dest, *, on_step, **kwargs):
        results = [StepResult("carve:validate_source", PASS, detail)]
        for r in results:
            on_step(r)
        return RunResult(steps=results)

    monkeypatch.setattr(promote, "promote", fake)
    dest = tmp_path / "out [bold]x[/bold] docs [abc]"
    assert main(["promote", "build", "--from", "b", "--to", str(dest),
                 "--framework-root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert detail in out
    assert f"{dest}" in out


def test_literal_rendering_6_a_failing_detail_and_the_hint_render_as_given(
    tmp_path, capsys, monkeypatch
):
    def fake(source, dest, *, on_step, **kwargs):
        results = [StepResult("carve:[abc]", FAIL, "[red]x[/red] docs/[abc]*.md")]
        for r in results:
            on_step(r)
        return RunResult(steps=results)

    monkeypatch.setattr(promote, "promote", fake)
    assert main(["promote", "build", "--from", "b", "--to", "o",
                 "--framework-root", str(tmp_path)]) == 2
    out = capsys.readouterr().out
    assert "[red]x[/red] docs/[abc]*.md" in out
    assert "--resume-from carve:[abc]" in out


def test_build_step_styles_are_green_red_dim_cyan():
    styles = {r.status: promote._step_line(StepResult("n", r.status)).spans[0].style
              for r in map(lambda s: StepResult("n", s), (PASS, FAIL, SKIP, PLANNED))}
    assert styles == {PASS: "green", FAIL: "red", SKIP: "dim", PLANNED: "cyan"}


def test_build_the_executor_is_the_one_from_promote_build():
    assert promote.promote is _pb.promote


# --- promote assets --------------------------------------------------------------------------


def _assets_parent(tmp_path: Path, manifest: str, files=("a.txt",)) -> Path:
    root = init_repo(tmp_path / "assets-parent")
    _write(root / "hard-assets.toml", manifest)
    for name in files:
        _write(root / name, "x\n")
    git(root, "add", "-A")
    git(root, "commit", "-m", "files")
    return root


_CLEAN = '[[rule]]\npaths = ["**"]\npromote = "carry"\npublish = "plan"\nreason = "everything"\n'


def test_command_7_assets_passes_when_clean(tmp_path, capsys):
    root = _assets_parent(tmp_path, _CLEAN)
    assert main(["promote", "assets", "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "assets PASSED" in out
    assert "3 tracked path(s), 1 rule(s), 0 finding(s)." in out
    assert "Finding" not in out  # the findings table renders only on findings
    assert '"plan"' in out


def test_command_7_assets_fails_naming_the_path(tmp_path, capsys):
    root = _assets_parent(
        tmp_path, '[[rule]]\npaths = ["README.md"]\npromote = "carry"\nreason = "r"\n'
    )
    assert main(["promote", "assets", "--framework-root", str(root)]) == 2
    out = capsys.readouterr().out
    assert "assets FAILED" in out
    assert "a.txt" in out and "unclassified" in out and "no rule matched" in out
    assert "2 tracked path(s), 1 rule(s), 3 finding(s)." not in out
    assert "tracked path(s), 1 rule(s), 2 finding(s)." in out  # a.txt, and the manifest itself


def test_command_7_assets_publish_cells(tmp_path, capsys):
    manifest = (
        '[[rule]]\npaths = ["a.txt"]\npromote = "carry"\npublish = true\nreason = "r1"\n'
        '[[rule]]\npaths = ["README.md"]\npromote = "carry"\npublish = false\nreason = "r2"\n'
        '[[rule]]\npaths = ["hard-assets.toml"]\npromote = "carry"\nreason = "r3"\n'
    )
    root = _assets_parent(tmp_path, manifest)
    assert main(["promote", "assets", "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "yes" in out and "no" in out and "—" in out


def test_command_7_assets_malformed_manifest_is_an_error(tmp_path, capsys):
    root = _assets_parent(tmp_path, '[[rule]]\npaths = ["a"]\npromote = "keep"\nreason = "r"\n')
    assert main(["promote", "assets", "--framework-root", str(root)]) != 0
    captured = capsys.readouterr()
    assert captured.err.startswith("error: ")
    assert "rule 1" in captured.err
    assert "assets PASSED" not in captured.out and "assets FAILED" not in captured.out


def test_command_7_assets_missing_manifest_is_an_error(tmp_path, capsys):
    root = init_repo(tmp_path / "bare")
    assert main(["promote", "assets", "--framework-root", str(root)]) != 0
    assert capsys.readouterr().err.startswith("error: ")


def test_literal_rendering_2_promote_assets(tmp_path, capsys):
    manifest = (
        '[[rule]]\npaths = ["docs/[abc]*.md"]\npromote = "carry"\n'
        'reason = "keep [bold]x[/bold] here"\n'
    )
    root = _assets_parent(tmp_path, manifest, files=("[bold]x[/bold].txt",))
    assert main(["promote", "assets", "--framework-root", str(root)]) == 2
    out = capsys.readouterr().out
    assert "docs/[abc]*.md" in out
    assert "keep [bold]x[/bold] here" in out
    # a finding's subject (the path) and its detail
    assert "[bold]x[/bold].txt" in out
    assert "no rule matched" in out


def test_literal_rendering_2_finding_detail_is_literal(tmp_path, monkeypatch, capsys):
    from delta_console.assets import AssetFinding, AssetReport

    report = AssetReport(
        tree_root=tmp_path,
        findings=[AssetFinding("stale", "[bold]x[/bold]", "see docs/[abc]*.md [red]now[/red]")],
    )
    monkeypatch.setattr(promote, "check_assets", lambda root: report)
    assert main(["promote", "assets", "--framework-root", str(tmp_path)]) == 2
    out = capsys.readouterr().out
    assert "[bold]x[/bold]" in out
    assert "see docs/[abc]*.md [red]now[/red]" in out


def test_command_assets_is_registered_under_promote():
    parser, registry = build_parser()
    promote.register(registry)
    assert "assets" in registry.group("promote").names()
    args = parser.parse_args(["promote", "assets", "--framework-root", "/x"])
    assert args._handler is promote._cmd_promote_assets


# --- promote refs ----------------------------------------------------------------------------


def _refs_report(tmp_path, refs, summary=None):
    from delta_console.references import ReferenceReport

    class Fixed(ReferenceReport):
        def summary(self) -> str:
            return summary if summary is not None else super().summary()

    return Fixed(tree_root=tmp_path, references=list(refs))


def _run_refs(monkeypatch, tmp_path, capsys, report):
    monkeypatch.setattr(promote, "find_dangling", lambda root: report)
    assert main(["promote", "refs", "--framework-root", str(tmp_path)]) == 0
    return capsys.readouterr().out


def test_refs_command_is_registered_on_the_promote_group():
    parser, registry = build_parser()
    promote.register(registry)
    assert "refs" in registry.group("promote").names()
    args = parser.parse_args(["promote", "refs", "--framework-root", "/x"])
    assert args.framework_root == "/x"


def test_refs_dangling_table_groups_by_target_sorted_by_count_then_key(monkeypatch, tmp_path, capsys):
    from delta_console.references import Reference

    refs = [
        Reference("a.md", 1, "path", "docs/zz-once.md"),
        Reference("a.md", 2, "path", "docs/aa-twice.md"),
        Reference("b.md", 3, "path", "docs/aa-twice.md"),
        Reference("c.md", 4, "name", "BB-ONCE.md"),
    ]
    out = _run_refs(monkeypatch, tmp_path, capsys, _refs_report(tmp_path, refs))
    for header in ("Kind", "Target", "Citations", "Cited from"):
        assert header in out
    order = [out.index(t) for t in ("docs/aa-twice.md", "BB-ONCE.md", "docs/zz-once.md")]
    assert order == sorted(order)
    assert "a.md:2, b.md:3" in out
    assert "File with memory" not in out


def test_refs_cited_from_lists_three_then_plus_n_more(monkeypatch, tmp_path, capsys):
    from delta_console.references import Reference

    refs = [Reference(f"f{i}.md", i, "path", "docs/gone.md") for i in range(1, 6)]
    out = _run_refs(monkeypatch, tmp_path, capsys, _refs_report(tmp_path, refs))
    assert "f1.md:1, f2.md:2, f3.md:3, +2 more" in out
    assert "f4.md" not in out


def test_refs_memory_table_is_sorted_by_count_then_file(monkeypatch, tmp_path, capsys):
    from delta_console.references import Reference

    refs = [
        Reference("z.md", 1, "memory", "m"),
        Reference("z.md", 2, "memory", "m"),
        Reference("b.md", 1, "memory", "m"),
        Reference("a.md", 1, "memory", "m"),
    ]
    out = _run_refs(monkeypatch, tmp_path, capsys, _refs_report(tmp_path, refs))
    assert "Kind" not in out
    order = [out.index(f) for f in ("z.md", "a.md", "b.md")]
    assert order == sorted(order)


def test_refs_literal_rendering_of_data_values_and_the_header_and_summary(monkeypatch, tmp_path, capsys):
    from delta_console.references import Reference

    refs = [
        Reference("src/[bold]cite[/bold].md", 4, "path", "docs/[abc]*.md"),
        Reference("mem/only-memory.md", 1, "memory", "m"),
    ]
    report = _refs_report(tmp_path, refs, summary="[bold]summary[/bold] line")
    out = _run_refs(monkeypatch, tmp_path, capsys, report)
    assert "docs/[abc]*.md" in out
    assert "src/[bold]cite[/bold].md:4" in out
    assert "File with memory [[links]]" in out
    assert "[bold]summary[/bold] line" in out
    assert "\x1b[" not in out


def test_refs_returns_0_over_a_tree_with_findings(tmp_path, capsys):
    root = init_repo(tmp_path / "t", commit=False)
    _write(root / "a.md", "see docs/gone.md and [[mem]]\n")
    git(root, "add", "-A")
    git(root, "commit", "-m", "x")
    assert main(["promote", "refs", "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "docs/gone.md" in out and "a.md:1" in out
    assert "1 dangling citation(s) to 1 target(s) in 1 file(s); 1 memory link(s) in 1 file(s)" in out


# --- promote tests ---------------------------------------------------------------------------

_TEST_REL = "modules/core/tests/test_a.py"


def _tests_trees(tmp_path, parent_src, build_src, rel=_TEST_REL, build="b1"):
    root = tmp_path / "parent"
    _write(root / rel, parent_src)
    _write(root / "data" / build / rel, build_src)
    return root


def _snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_tests_command_is_registered_with_build_required():
    parser, registry = build_parser()
    promote.register(registry)
    assert "tests" in registry.group("promote").names()
    args = parser.parse_args(["promote", "tests", "--build", "b1", "--framework-root", "/x"])
    assert (args.build, args.framework_root) == ("b1", "/x")
    with pytest.raises(SystemExit):
        parser.parse_args(["promote", "tests", "--framework-root", "/x"])


def test_tests_exits_0_with_rows_and_summary_and_writes_nothing(tmp_path, capsys):
    root = _tests_trees(
        tmp_path,
        "def test_one():\n    assert f() == 1\n\n\n@d\ndef test_two():\n    assert g()\n",
        "def test_one():\n    assert True\n\n\ndef test_two():\n    assert g()\n",
    )
    before = _snapshot(root)
    assert main(["promote", "tests", "--build", "b1", "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert _snapshot(root) == before
    lines = out.splitlines()
    resolved = root.resolve()
    assert lines[0] == f"Same-named tests — {resolved} against {resolved / 'data' / 'b1'}"
    for header in ("File", "Test", "Parent line", "Build line"):
        assert header in out
    row_one = next(line for line in lines if "test_one" in line)
    assert _TEST_REL in row_one
    cells_one = [c.strip() for c in row_one.split("│")]
    assert cells_one[3:5] == ["1", "1"]
    row_two = next(line for line in lines if "test_two" in line)
    cells_two = [c.strip() for c in row_two.split("│")]
    assert cells_two[3:5] == ["6", "5"]
    assert lines[-1] == (
        "2 same-named test(s) with a different body, of 2 compared in 1 shared test file(s)"
    )
    assert "not parsed" not in out


def test_tests_no_differing_and_one_unparsed_file_prints_no_table(tmp_path, capsys):
    root = _tests_trees(tmp_path, "def test_a(:\n", "def test_a():\n    pass\n")
    assert main(["promote", "tests", "--build", "b1", "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert "Parent line" not in out and "┃" not in out and "│" not in out
    assert lines[1] == f"not parsed: {_TEST_REL}"
    assert lines[-1] == (
        "0 same-named test(s) with a different body, of 0 compared in 1 shared test file(s); "
        "1 file(s) not parsed"
    )
    assert len(lines) == 3


def test_tests_missing_build_maps_to_exit_2_with_nothing_on_stdout(tmp_path, capsys):
    root = tmp_path / "parent"
    root.mkdir()
    assert main(["promote", "tests", "--build", "nope", "--framework-root", str(root)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error:" in captured.err


def test_tests_a_build_given_as_a_path_under_data_resolves_to_its_name(tmp_path, capsys):
    root = _tests_trees(tmp_path, "def test_a():\n    return 1\n", "def test_a():\n    return 2\n")
    given = str(root / "data" / "b1")
    assert main(["promote", "tests", "--build", given, "--framework-root", str(root)]) == 0
    assert "1 same-named test(s) with a different body" in capsys.readouterr().out


def test_literal_rendering_5_promote_tests_values_render_as_given(tmp_path, capsys, monkeypatch):
    from delta_console.same_name_tests import SameNameReport, SameNameTest

    parent = tmp_path / "[bold]p[/bold]-docs" / "[abc]*"
    build = parent / "data" / "b1"
    report = SameNameReport(
        parent_root=parent,
        build_root=build,
        differing=[
            SameNameTest(
                "modules/[bold]x[/bold]/tests/test_[abc]*.py", "Test[bold]K[/bold]::test_[abc]", 3, 4
            )
        ],
        compared=1,
        shared_files=2,
        unparsed=["docs/[abc]*.md", "[bold]x[/bold]/test_y.py"],
    )
    monkeypatch.setattr(promote, "find_same_name_tests", lambda p, b: report)
    parent.mkdir(parents=True)
    assert main(["promote", "tests", "--build", "b1", "--framework-root", str(parent)]) == 0
    out = capsys.readouterr().out
    assert f"Same-named tests — {parent.resolve()} against {parent.resolve() / 'data' / 'b1'}" in out
    assert "modules/[bold]x[/bold]/tests/test_[abc]*.py" in out
    assert "Test[bold]K[/bold]::test_[abc]" in out
    assert "not parsed: docs/[abc]*.md" in out
    assert "not parsed: [bold]x[/bold]/test_y.py" in out
    assert "\x1b[" not in out


# --- the subcommand-flag case over all six promote subcommands -------------------------------

_SIX = (
    ("gaps", []),
    ("check", []),
    ("build", ["--from", "b", "--to", "d"]),
    ("assets", []),
    ("refs", []),
    ("tests", ["--build", "b1"]),
)


@pytest.mark.parametrize(("name", "extra"), _SIX)
def test_subcommand_flag_1_top_level_framework_root_survives(name, extra):
    args = parse_arguments(["--framework-root", "/top", "promote", name, *extra])
    assert args.framework_root == "/top"


@pytest.mark.parametrize(("name", "extra"), _SIX)
def test_subcommand_flag_1_one_after_the_subcommand_wins(name, extra):
    args = parse_arguments(
        ["--framework-root", "/top", "promote", name, *extra, "--framework-root", "/leaf"]
    )
    assert args.framework_root == "/leaf"


@pytest.mark.parametrize(("name", "extra"), _SIX)
def test_subcommand_flag_1_neither_position_leaves_none(name, extra):
    for argv in (
        ["--framework-root", "/top", "promote", name, *extra],
        ["promote", name, *extra, "--framework-root", "/leaf"],
    ):
        assert parse_arguments(argv).framework_root is not None
