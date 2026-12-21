"""§4.1 `promote gaps` / `promote check`: the registration, the handlers and the renderer."""

from pathlib import Path

import pytest

from delta_console.cli import CommandRegistry, build_parser, main, parse_arguments, resolve_framework_root
from delta_console.commands import promote
from delta_console.promotion import ConstantGap, GapUnit, PromotionGapReport, SymbolLead

GROUP_HELP = (
    "promotion: the gap report and gate, the executor, and the hard-asset, reference and "
    "same-named test reports ($0)"
)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def constant(name, covered, *, suppressed=False, file="modules/m/src/x.py", lineno=3, kind="string"):
    texts = [f"{name} literal one", f"{name} literal two"]
    units = [GapUnit(text, covered) for text in texts]
    return ConstantGap(
        name, file, lineno, kind, units, suppressed=suppressed,
        suppress_reason="reviewed" if suppressed else None,
    )


def fake_report(constants=(), symbols=(), tree_root=Path("/scan-root"), prose_root=None):
    return PromotionGapReport(
        tree_root=tree_root,
        constants=list(constants),
        symbols=list(symbols),
        prose_root=tree_root if prose_root is None else prose_root,
    )


@pytest.fixture
def seen(monkeypatch):
    """Replace `build_report` with one that records its call and returns the staged report."""
    calls = []
    state = {"report": fake_report()}

    def fake(root, *, build=None):
        calls.append({"root": root, "build": build})
        return state["report"]

    monkeypatch.setattr(promote, "build_report", fake)
    return type("Seen", (), {"calls": calls, "state": state})


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "fw"
    path.mkdir()
    return path.resolve()


def argv(root, *rest):
    return ["--framework-root", str(root), "promote", *rest]


# ---- Commands 1 --------------------------------------------------------------------------------


def test_1_gaps_returns_0_even_with_findings_and_passes_the_build(root, seen, capsys):
    seen.state["report"] = fake_report([constant("_OPEN", False)])
    assert main(argv(root, "gaps", "--build", "b1")) == 0
    assert seen.calls == [{"root": root, "build": "b1"}]
    out = capsys.readouterr().out
    assert "_OPEN" in out and "1 gating finding(s), 0 suppressed." in out
    assert "check FAILED" not in out


def test_1_check_returns_2_with_findings_and_prints_row_and_summary_before_the_verdict(root, seen, capsys):
    seen.state["report"] = fake_report([constant("_OPEN", False)])
    assert main(argv(root, "check")) == 2
    assert seen.calls == [{"root": root, "build": None}]
    out = capsys.readouterr().out
    row = out.index("_OPEN")
    summary = out.index("1 gating finding(s), 0 suppressed.")
    failed = out.index("check FAILED — 1 unreviewed promotion gap(s).")
    assert row < summary < failed
    assert "check PASSED" not in out


def test_1_check_returns_0_when_clean_and_says_passed(root, seen, capsys):
    seen.state["report"] = fake_report([constant("_DONE", True)])
    assert main(argv(root, "check")) == 0
    out = capsys.readouterr().out
    assert "check PASSED — no unreviewed promotion gaps." in out
    assert "check FAILED" not in out
    assert "_DONE" not in out


def test_1_check_exit_follows_has_findings_not_the_row_count(root, seen):
    seen.state["report"] = fake_report([constant("_SUP", False, suppressed=True)])
    assert main(argv(root, "check")) == 0


def test_1_main_reaches_the_handlers(root, monkeypatch):
    reached = []
    monkeypatch.setattr(promote, "_cmd_promote_gaps", lambda args: reached.append("gaps") or 0)
    monkeypatch.setattr(promote, "_cmd_promote_check", lambda args: reached.append("check") or 7)
    # `register` binds the handler names at call time, so registration sees the patched ones.
    assert main(argv(root, "gaps")) == 0
    assert main(argv(root, "check")) == 7
    assert reached == ["gaps", "check"]


def test_1_a_missing_build_is_a_clean_exit_2(root, capsys):
    write(root / ".ai" / "_directives" / "d.md", "prose")
    assert main(argv(root, "gaps", "--build", "nope")) == 2
    assert "nope" in capsys.readouterr().err


# ---- Commands 2 --------------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["gaps", "check"])
def test_2_options_parse_with_their_defaults(command):
    args = parse_arguments(["promote", command])
    assert args.build is None and args.tier2 is False
    args = parse_arguments(["promote", command, "--build", "b1", "--tier2"])
    assert args.build == "b1" and args.tier2 is True
    assert callable(args._handler)


def test_2_the_tier2_flag_reaches_the_renderer(root, seen, capsys):
    seen.state["report"] = fake_report(symbols=[SymbolLead("lonely_fn", "modules/m/src/x.py", 9, "function")])
    assert main(argv(root, "gaps")) == 0
    assert "Tier 2" not in capsys.readouterr().out
    assert main(argv(root, "gaps", "--tier2")) == 0
    out = capsys.readouterr().out
    assert "Tier 2 — symbol leads" in out and "lead generator" in out
    assert "lonely_fn" in out and "modules/m/src/x.py:9" in out


def test_2_the_heading_names_the_tree_and_the_prose_root_only_when_it_differs(root, seen, capsys):
    seen.state["report"] = fake_report(tree_root=Path("/tree-a"), prose_root=Path("/tree-a"))
    main(argv(root, "gaps"))
    out = capsys.readouterr().out
    assert "Promotion gaps — scanned /tree-a" in out
    assert "directives and promotion-gaps.toml from" not in out
    seen.state["report"] = fake_report(tree_root=Path("/tree-a"), prose_root=Path("/prose-b"))
    main(argv(root, "gaps"))
    out = capsys.readouterr().out
    assert "directives and promotion-gaps.toml from /prose-b" in out


def test_2_the_table_has_its_five_columns(root, seen, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    seen.state["report"] = fake_report([constant("_OPEN", False)])
    main(argv(root, "gaps"))
    head = capsys.readouterr().out
    for title in ("Constant / Scope", "File:Line", "Kind", "Verdict", "Missing literal(s)"):
        assert title in head
    assert "modules/m/src/x.py:3" in head and "_OPEN literal one" in head


# ---- Commands 3 --------------------------------------------------------------------------------


def test_3_a_suppressed_gap_row_and_a_suppressed_covered_constant(root, seen, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    seen.state["report"] = fake_report(
        [constant("_SUPPRESSED_GAP", False, suppressed=True), constant("_SUPPRESSED_OK", True, suppressed=True)]
    )
    assert main(argv(root, "gaps")) == 0
    out = capsys.readouterr().out
    assert "GAP (suppressed)" in out
    assert "_SUPPRESSED_GAP" in out
    assert "_SUPPRESSED_OK" not in out
    assert "0 gating finding(s), 1 suppressed." in out


def test_3_a_partial_suppressed_row_reads_partial_suppressed(root, seen, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    partial = constant("_HALF", False, suppressed=True)
    partial.units[0].covered = True
    seen.state["report"] = fake_report([partial])
    main(argv(root, "gaps"))
    out = capsys.readouterr().out
    assert "PARTIAL (suppressed)" in out and "_HALF literal two" in out
    assert "_HALF literal one" not in out


# ---- Commands 4 --------------------------------------------------------------------------------


def help_line(parser, command):
    import io

    buffer = io.StringIO()
    parser.print_help(buffer)
    return [line for line in buffer.getvalue().splitlines() if line.strip().startswith(command)]


def test_4_register_creates_the_group_with_the_help_and_both_leaves(capsys):
    parser, registry = build_parser()
    promote.register(registry)
    assert registry.names() == ["promote"]
    group = registry.group("promote")
    assert group.help == GROUP_HELP
    assert {"check", "gaps"} <= set(group.names())  # later milestones add leaves (M11: build)
    # The group's line in `--help` reads that help (argparse may wrap it across lines).
    with pytest.raises(SystemExit):
        parser.parse_args(["--help"])
    flat = " ".join(capsys.readouterr().out.split())
    assert "promote " + GROUP_HELP in flat


def test_4_a_helpless_group_adopts_the_help_and_gains_no_second_group(capsys):
    parser, registry = build_parser()
    pre = registry.group("promote")
    assert pre.help is None
    promote.register(registry)
    assert registry.names() == ["promote"]
    assert registry.group("promote") is pre
    assert pre.help == GROUP_HELP and {"check", "gaps"} <= set(pre.names())
    with pytest.raises(SystemExit):
        parser.parse_args(["--help"])
    assert "promote " + GROUP_HELP in " ".join(capsys.readouterr().out.split())


def test_4_register_adds_to_a_group_another_module_filled():
    _, registry = build_parser()
    other = registry.group("promote", help=GROUP_HELP)
    other.command("elsewhere", help="x", handler=lambda args: 0)
    promote.register(registry)
    assert {"check", "elsewhere", "gaps"} <= set(registry.group("promote").names())


def test_4_register_builds_no_parser_of_its_own():
    import argparse

    built = []
    original = argparse.ArgumentParser.__init__

    def spy(self, *args, **kwargs):
        built.append(kwargs.get("prog"))
        original(self, *args, **kwargs)

    _, registry = build_parser()
    group_probe = registry.group("promote", help=GROUP_HELP)
    argparse.ArgumentParser.__init__ = spy
    try:
        promote.register(registry)
    finally:
        argparse.ArgumentParser.__init__ = original
    # Each leaf is made by the group's own subparsers action (`group.command`), nothing else.
    assert all(prog is None or "promote" in str(prog) for prog in built)
    assert {"check", "gaps"} <= set(group_probe.names())


def test_4_the_registered_command_is_found_by_discovery():
    args = parse_arguments(["promote", "gaps"])
    assert args._handler is promote._cmd_promote_gaps
    assert parse_arguments(["promote", "check"])._handler is promote._cmd_promote_check


# ---- The build's prose root --------------------------------------------------------------------


def test_prose_root_1_gaps_build_exits_0_naming_the_gap_and_the_prose_root(root, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "300")
    write(root / ".ai" / "_directives" / "d.md", "the root names covered literal")
    write(root / "promotion-gaps.toml", '[allow]\n_ALLOWED = "root reviewed"\n')
    write(
        root / "data" / "b1" / "modules" / "m" / "src" / "x.py",
        '_COVERED = "covered literal"\n_ALLOWED = "allowed literal"\n_OPEN = "open literal"\n',
    )
    assert main(argv(root, "gaps", "--build", "b1")) == 0
    out = capsys.readouterr().out
    assert "_OPEN" in out and "open literal" in out
    assert "_COVERED" not in out
    assert "GAP (suppressed)" in out and "1 gating finding(s), 1 suppressed." in out
    assert "directives and promotion-gaps.toml from " + str(root) in out
    assert main(argv(root, "check", "--build", "b1")) == 2


def test_prose_root_2_a_build_with_its_own_directives_is_not_scored_against_the_root(root, capsys):
    write(root / ".ai" / "_directives" / "d.md", "the root names shared literal")
    write(root / "data" / "b1" / ".ai" / "_directives" / "own.md", "own prose")
    write(root / "data" / "b1" / "modules" / "m" / "src" / "x.py", '_SHARED = "shared literal"\n')
    assert main(argv(root, "check", "--build", "b1")) == 2
    out = capsys.readouterr().out
    assert "_SHARED" in out
    assert "directives and promotion-gaps.toml from" not in out


def test_the_whole_path_passes_on_a_clean_tree(root, capsys):
    write(root / ".ai" / "_directives" / "d.md", "says clean literal")
    write(root / "modules" / "m" / "src" / "x.py", '_CLEAN = "clean literal"\n')
    assert main(argv(root, "check")) == 0
    assert "check PASSED" in capsys.readouterr().out


# ---- Literal rendering -------------------------------------------------------------------------


@pytest.mark.parametrize("command,code", [("gaps", 0), ("check", 2)])
def test_literal_1_glob_and_markup_text_renders_exactly_as_given(root, seen, capsys, monkeypatch, command, code):
    monkeypatch.setenv("COLUMNS", "200")
    gap = ConstantGap(
        "[bold]x[/bold]", "docs/[abc]*.md", 4, "string",
        [GapUnit("[red]gone[/red] and [abc]*", False)],
    )
    scanned = Path("/scan/[bold]x[/bold]/docs/[abc]*.md")
    elsewhere = Path("/prose/[bold]y[/bold]")
    seen.state["report"] = fake_report([gap], [SymbolLead("[bold]s[/bold]", "p/[abc].py", 2, "function")],
                                       tree_root=scanned, prose_root=elsewhere)
    assert main(argv(root, command, "--tier2")) == code
    out = capsys.readouterr().out
    assert "Promotion gaps — scanned /scan/[bold]x[/bold]/docs/[abc]*.md" in out.splitlines()
    assert "directives and promotion-gaps.toml from /prose/[bold]y[/bold]" in out.splitlines()
    assert "[bold]x[/bold]" in out
    assert "docs/[abc]*.md:4" in out
    assert "[red]gone[/red] and [abc]*" in out
    assert "[bold]s[/bold]" in out and "p/[abc].py:2" in out


@pytest.mark.parametrize("command", ["gaps", "check"])
def test_literal_7_the_heading_is_one_whole_line_under_narrow_columns(root, seen, capsys, monkeypatch, command):
    monkeypatch.setenv("COLUMNS", "40")
    scanned = Path("/" + "r" * 500)
    seen.state["report"] = fake_report(tree_root=scanned)
    main(argv(root, command))
    lines = capsys.readouterr().out.splitlines()
    assert f"Promotion gaps — scanned {scanned}" in lines


# ---- §8.2 1 ------------------------------------------------------------------------------------


def test_8_2_1_the_cli_names_the_module_consumes(tmp_path):
    assert callable(resolve_framework_root) and callable(main) and callable(parse_arguments)
    assert isinstance(build_parser()[1], CommandRegistry)
    from tests.gitrepo import git, init_repo

    repo = init_repo(tmp_path / "repo")
    assert git(repo, "rev-parse", "--is-inside-work-tree").stdout.strip() == "true"


# ---- promote build (M11) -----------------------------------------------------------------------

from delta_console.steps import FAIL, PASS, PLANNED, SKIP, RunResult, StepResult  # noqa: E402


@pytest.fixture
def promoted(monkeypatch):
    """Replace `promote` with a recorder that returns the staged result and renders its steps."""
    calls = []
    state = {"steps": [StepResult("carve:validate_source", PASS, "ok")]}

    def fake(source, dest, **kwargs):
        calls.append({"source": source, "dest": dest, **kwargs})
        for step in state["steps"]:
            kwargs["on_step"](step)
        return RunResult(list(state["steps"]), dry_run=kwargs["dry_run"])

    monkeypatch.setattr(promote, "promote", fake)
    return type("Promoted", (), {"calls": calls, "state": state})


def test_build_1_a_bare_from_is_data_name_and_the_options_pass_through(root, promoted, tmp_path):
    to = tmp_path / "out" / "de-99"
    code = main(
        argv(root, "build", "--from", "b-1", "--to", str(to), "--dry-run", "--stop-after", "wire",
             "--resume-from", "carve:copy_tree")
    )
    assert code == 0
    (call,) = promoted.calls
    assert call["source"] == root / "data" / "b-1"
    assert call["dest"] == to
    assert call["dry_run"] is True and call["stop_after"] == "wire"
    assert call["resume_from"] == "carve:copy_tree" and call["parent"] == root
    assert callable(call["on_step"])


def test_build_1_the_defaults(root, promoted, tmp_path):
    assert main(argv(root, "build", "--from", "b-1", "--to", str(tmp_path / "d"))) == 0
    call = promoted.calls[0]
    assert call["dry_run"] is False and call["stop_after"] is None and call["resume_from"] is None


@pytest.mark.parametrize("missing", [["--to", "d"], ["--from", "b"]])
def test_build_1_from_and_to_are_required(root, promoted, missing):
    with pytest.raises(SystemExit) as caught:
        main(argv(root, "build", *missing))
    assert caught.value.code == 2 and promoted.calls == []


def test_13c_from_and_to_expand_the_tilde(root, promoted, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home-x"))
    assert main(argv(root, "build", "--from", "~/b", "--to", "~/x")) == 0
    call = promoted.calls[0]
    assert call["source"] == tmp_path / "home-x" / "b"
    assert call["dest"] == tmp_path / "home-x" / "x"


@pytest.mark.parametrize("value", ["rel/b", "../b"])
def test_13f_a_value_with_a_separator_is_a_path_as_given(value, root, promoted, tmp_path, monkeypatch):
    (root / "data" / "rel" / "b").mkdir(parents=True)  # the decoy
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    assert main(argv(root, "build", "--from", value, "--to", "d")) == 0
    assert promoted.calls[0]["source"] == Path(value)
    assert promoted.calls[0]["source"] != root / "data" / "rel" / "b"


def test_13f_an_absolute_from_is_a_path(root, promoted, tmp_path):
    assert main(argv(root, "build", "--from", str(tmp_path / "abs-b"), "--to", "d")) == 0
    assert promoted.calls[0]["source"] == tmp_path / "abs-b"


def test_build_2_success_is_0_and_a_failure_is_2_with_the_resume_hint(root, promoted, capsys):
    promoted.state["steps"] = [
        StepResult("carve:validate_source", PASS, "ok"),
        StepResult("carve:copy_tree", FAIL, "disk full"),
        StepResult("carve:move_packages", SKIP, ""),
    ]
    assert main(argv(root, "build", "--from", "b", "--to", "d")) == 2
    out = " ".join(capsys.readouterr().out.split())
    assert "--resume-from carve:copy_tree" in out
    assert "disk full" in out


def test_build_2_success_prints_no_resume_hint(root, promoted, capsys):
    assert main(argv(root, "build", "--from", "b", "--to", "d")) == 0
    assert "--resume-from" not in capsys.readouterr().out


def test_build_2_every_status_renders_with_its_name(root, promoted, capsys):
    promoted.state["steps"] = [
        StepResult("a:p", PASS, "fine"), StepResult("a:q", PLANNED, ""), StepResult("a:r", SKIP, "before x"),
    ]
    assert main(argv(root, "build", "--from", "b", "--to", "d")) == 0
    out = capsys.readouterr().out
    for text in ("PASS", "a:p", "fine", "PLANNED", "a:q", "SKIP", "a:r", "before x"):
        assert text in out


def test_build_2_the_status_colors(root, promoted, monkeypatch):
    seen = {}
    real = promote._console

    def console():
        c = real()
        original = c.print

        def spy(renderable, *a, **k):
            if hasattr(renderable, "spans") and getattr(renderable, "plain", "").strip():
                seen[renderable.plain.split()[0]] = [str(s.style) for s in renderable.spans] + [str(renderable.style)]
            return original(renderable, *a, **k)

        c.print = spy
        return c

    monkeypatch.setattr(promote, "_console", console)
    promoted.state["steps"] = [
        StepResult("a:p", PASS), StepResult("a:q", FAIL, "x"), StepResult("a:r", SKIP), StepResult("a:s", PLANNED),
    ]
    main(argv(root, "build", "--from", "b", "--to", "d"))
    assert "green" in seen["PASS"] and "red" in seen["FAIL"]
    assert "dim" in seen["SKIP"] and "cyan" in seen["PLANNED"]


def test_literal_rendering_6_a_step_detail_and_the_destination_render_as_given(root, promoted, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("COLUMNS", "300")
    detail = "docs/[abc]*.md and [bold]x[/bold] and [red]y"
    promoted.state["steps"] = [StepResult("carve:copy_tree", PASS, detail)]
    dest = str(tmp_path / "docs[abc]*" / "[bold]x[/bold]")
    assert main(argv(root, "build", "--from", "b", "--to", dest)) == 0
    out = capsys.readouterr().out
    assert detail in out
    assert dest in out


def test_literal_rendering_6_a_failed_step_name_and_detail_render_as_given(root, promoted, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "300")
    promoted.state["steps"] = [StepResult("carve:copy_tree", FAIL, "bad [bold]x[/bold] docs/[abc]*.md")]
    assert main(argv(root, "build", "--from", "b", "--to", "d")) == 2
    assert "bad [bold]x[/bold] docs/[abc]*.md" in capsys.readouterr().out


def test_build_3_an_unknown_selector_is_a_clean_exit_2(root, tmp_path, capsys):
    assert main(argv(root, "build", "--from", "b", "--to", str(tmp_path / "d"), "--stop-after", "nope")) == 2
    assert "nope" in capsys.readouterr().err


def test_build_3_the_handler_is_registered_for_build():
    assert parse_arguments(["promote", "build", "--from", "a", "--to", "b"])._handler is promote._cmd_promote_build


# ---- promote assets (M12) ----------------------------------------------------------------------

from delta_console import assets as assets_module  # noqa: E402
from tests.gitrepo import git as _git, init_repo as _init_repo  # noqa: E402


def _asset_tree(tmp_path, files, manifest):
    repo = _init_repo(tmp_path / "assets-fw", commit=False)
    for rel, text in {**files, "hard-assets.toml": manifest}.items():
        write(repo / rel, text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "tree")
    return repo


_ASSET_OK = """
[[rule]]
paths = ["docs/**", "hard-assets.toml"]
promote = "archive"
publish = "plan"
reason = "prose"
"""


def test_assets_7_clean_tree_exits_0_with_passed_and_the_summary(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    repo = _asset_tree(tmp_path, {"docs/a.md": "x"}, _ASSET_OK)
    assert main(["--framework-root", str(repo), "promote", "assets"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert "2 tracked path(s), 1 rule(s), 0 finding(s)." in lines
    assert lines[-1] == "assets PASSED"
    assert "assets FAILED" not in out and "Finding" not in out
    header = next(line for line in lines if "Paths" in line)
    for column in ("#", "Paths", "Promote", "Source", "Publish", "Matched", "Reason"):
        assert column in header
    assert '"plan"' in out and "docs/**" in out and "build" in out


def test_assets_7_a_finding_exits_2_naming_the_path(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    repo = _asset_tree(tmp_path, {"docs/a.md": "x", "stray.txt": "x"}, _ASSET_OK)
    assert main(["--framework-root", str(repo), "promote", "assets"]) == 2
    out = capsys.readouterr().out
    assert "stray.txt" in out and "unclassified" in out
    assert "3 tracked path(s), 1 rule(s), 1 finding(s)." in out.splitlines()
    assert out.splitlines()[-1] == "assets FAILED"
    assert "assets PASSED" not in out


def test_assets_7_publish_labels_and_matched_counts(root, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "200")
    rules = [
        assets_module.AssetRule(1, ["a/**"], "carry", "r1", publish=True),
        assets_module.AssetRule(2, ["b/**"], "carry", "r2", publish=False),
        assets_module.AssetRule(3, ["c/**"], "carry", "r3"),
    ]
    report = assets_module.AssetReport(root, rules, {1: ["a/x", "a/y"], 2: [], 3: ["c/z"]}, [], 3)
    monkeypatch.setattr(promote, "check_assets", lambda r: report)
    assert main(argv(root, "assets")) == 0
    rows = [l for l in capsys.readouterr().out.splitlines() if l.startswith("│")]
    cells = [[c.strip() for c in row.strip("│").split("│")] for row in rows]
    by_index = {c[0]: c for c in cells if c[0] in {"1", "2", "3"}}
    assert (by_index["1"][4], by_index["1"][5]) == ("yes", "2")
    assert (by_index["2"][4], by_index["2"][5]) == ("no", "0")
    assert (by_index["3"][4], by_index["3"][5]) == ("—", "1")


def test_assets_7_a_malformed_manifest_is_an_error_with_a_nonzero_exit(tmp_path, capsys):
    repo = _asset_tree(tmp_path, {}, '[[rule]]\npaths = ["a"]\npromote = "carry"\n')
    assert main(["--framework-root", str(repo), "promote", "assets"]) != 0
    captured = capsys.readouterr()
    assert captured.err.startswith("error:") and "rule 1" in captured.err


def test_assets_7_a_missing_manifest_is_an_error_not_a_traceback(tmp_path, capsys):
    repo = _init_repo(tmp_path / "bare")
    assert main(["--framework-root", str(repo), "promote", "assets"]) == 2
    assert "error:" in capsys.readouterr().err


def test_assets_7_the_handler_resolves_the_root_and_calls_check_assets(root, monkeypatch):
    calls = []

    def fake(r):
        calls.append(r)
        return assets_module.AssetReport(r)

    monkeypatch.setattr(promote, "check_assets", fake)
    assert main(argv(root, "assets")) == 0
    assert calls == [root]


def test_assets_literal_2_glob_and_markup_render_exactly_as_given(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    manifest = """
[[rule]]
paths = ["docs/[abc]*.md"]
promote = "carry"
reason = "[bold]x[/bold]"

[[rule]]
paths = ["hard-assets.toml"]
promote = "archive"
reason = "m"
"""
    repo = _asset_tree(tmp_path, {"docs/a.md": "x", "[bold]x[/bold]": "x"}, manifest)
    assert main(["--framework-root", str(repo), "promote", "assets"]) == 2
    out = capsys.readouterr().out
    assert "docs/[abc]*.md" in out
    assert out.count("[bold]x[/bold]") >= 2  # the rule's reason and the finding's subject


def test_assets_literal_2_a_finding_detail_with_markup_renders_exactly(root, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "200")
    finding = assets_module.AssetFinding("stale", "docs/[abc]*.md", "[red]gone[/red] [abc]")
    report = assets_module.AssetReport(root, [], {}, [finding], 0)
    monkeypatch.setattr(promote, "check_assets", lambda r: report)
    assert main(argv(root, "assets")) == 2
    out = capsys.readouterr().out
    assert "docs/[abc]*.md" in out and "[red]gone[/red] [abc]" in out


def test_assets_4_the_leaf_is_registered_once_on_the_promote_group():
    _, registry = build_parser()
    promote.register(registry)
    assert registry.names() == ["promote"]
    assert "assets" in registry.group("promote").names()
    assert parse_arguments(["promote", "assets"])._handler is promote._cmd_promote_assets


# ---- References 7 (the command), Literal rendering 4 ---------------------------------------------

from delta_console.references import Reference, ReferenceReport  # noqa: E402


def refs_report(root, refs, summary=None):
    report = ReferenceReport(root, list(refs), scanned=1)
    if summary is not None:
        report.summary = lambda: summary
    return report


@pytest.fixture
def staged(root, monkeypatch):
    calls = []
    state = {"report": ReferenceReport(root)}

    def fake(r):
        calls.append(r)
        return state["report"]

    monkeypatch.setattr(promote, "find_dangling", fake)
    monkeypatch.setenv("COLUMNS", "300")
    return type("Staged", (), {"calls": calls, "state": state})


def test_refs_7_exits_0_names_the_target_and_file_line_and_prints_the_summary(root, staged, capsys):
    staged.state["report"] = refs_report(
        root, [Reference("docs/a.md", 7, "path", "docs/gone-target.md")]
    )
    assert main(argv(root, "refs")) == 0
    out = capsys.readouterr().out
    assert staged.calls == [root]
    assert "docs/gone-target.md" in out and "docs/a.md:7" in out
    assert "1 dangling citation(s) to 1 target(s) in 1 file(s); 0 memory link(s) in 0 file(s)" in out


def test_refs_7_with_nothing_to_report_prints_only_the_summary_and_no_table(root, staged, capsys):
    assert main(argv(root, "refs")) == 0
    out = capsys.readouterr().out
    assert "Kind" not in out and "Citations" not in out and "Links" not in out
    assert "0 dangling citation(s) to 0 target(s) in 0 file(s); 0 memory link(s) in 0 file(s)" in out


def test_refs_7_over_a_real_tree_with_a_dangling_citation_exits_0(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "300")
    repo = _init_repo(tmp_path / "real")
    (repo / "a.md").write_text("see docs/vanished-doc.md\n[[mem]]\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "x")
    assert main(["--framework-root", str(repo), "promote", "refs"]) == 0
    out = capsys.readouterr().out
    assert "docs/vanished-doc.md" in out and "a.md:1" in out and "1 memory link(s) in 1 file(s)" in out


@pytest.mark.parametrize("reverse", [False, True])
def test_refs_groups_by_kind_and_target_sorted_by_count_then_kind_and_target(root, staged, capsys, reverse):
    refs = [Reference("a.md", 1, "path", "docs/zz-once.md")]
    refs += [Reference("a.md", n, "name", "TWICE.md") for n in (2, 3)]
    refs += [Reference("b.md", n, "path", "docs/aa-twice.md") for n in (4, 5)]
    staged.state["report"] = refs_report(root, refs[::-1] if reverse else refs)
    assert main(argv(root, "refs")) == 0
    out = capsys.readouterr().out
    # count descending (the once-cited target last); a tie by (kind, target): "name" before "path"
    order = [out.index(t) for t in ("TWICE.md", "docs/aa-twice.md", "docs/zz-once.md")]
    assert order == sorted(order)


def test_refs_cited_from_shows_three_sites_in_scan_order_then_plus_n_more(root, staged, capsys):
    refs = [Reference("f.md", n, "path", "docs/many.md") for n in (9, 8, 7, 6, 5)]
    staged.state["report"] = refs_report(root, refs)
    assert main(argv(root, "refs")) == 0
    out = capsys.readouterr().out
    assert "f.md:9" in out and "f.md:8" in out and "f.md:7" in out
    assert "f.md:6" not in out and "f.md:5" not in out
    assert "+2 more" in out
    assert out.index("f.md:9") < out.index("f.md:8") < out.index("f.md:7")


def test_refs_memory_table_counts_links_per_file_by_count_then_name(root, staged, capsys):
    refs = [Reference("b-two.md", 1, "memory", "m"), Reference("b-two.md", 2, "memory", "m")]
    refs += [Reference("z-one.md", 1, "memory", "m"), Reference("a-one.md", 1, "memory", "m")]
    staged.state["report"] = refs_report(root, refs)
    assert main(argv(root, "refs")) == 0
    out = capsys.readouterr().out
    assert "File with memory [[links]]" in out
    order = [out.index(t) for t in ("b-two.md", "a-one.md", "z-one.md")]
    assert order == sorted(order)
    assert "Kind" not in out


def test_refs_literal_4_target_and_cited_from_cells_render_exactly_as_given(root, staged, capsys):
    refs = [
        Reference("src/[abc]*-citing.md", 3, "path", "docs/[abc]*-target.md"),
        Reference("mem-[bold]only[/bold].md", 1, "memory", "m"),
    ]
    staged.state["report"] = refs_report(root, refs)
    assert main(argv(root, "refs")) == 0
    out = capsys.readouterr().out
    assert "docs/[abc]*-target.md" in out  # the Target cell, which only that table prints
    assert "src/[abc]*-citing.md:3" in out  # the Cited-from cell, likewise
    assert "mem-[bold]only[/bold].md" in out  # the memory table's own cell
    assert "File with memory [[links]]" in out  # the memory table's header, verbatim


def test_refs_literal_4_markup_in_target_and_cited_from_is_not_interpreted(root, staged, capsys):
    refs = [Reference("[bold]cite[/bold].md", 2, "link", "[bold]tgt[/bold]")]
    staged.state["report"] = refs_report(root, refs)
    assert main(argv(root, "refs")) == 0
    out = capsys.readouterr().out
    assert "[bold]tgt[/bold]" in out and "[bold]cite[/bold].md:2" in out


def test_refs_literal_4_the_summary_line_prints_as_that_whole_line(root, staged, capsys):
    staged.state["report"] = refs_report(root, [], summary="[bold]summary[/bold] line")
    assert main(argv(root, "refs")) == 0
    assert "[bold]summary[/bold] line" in capsys.readouterr().out.splitlines()


def test_refs_the_leaf_is_registered_on_the_promote_group():
    _, registry = build_parser()
    promote.register(registry)
    assert "refs" in registry.group("promote").names()
    assert parse_arguments(["promote", "refs"])._handler is promote._cmd_promote_refs


# ---- Same-named tests 7 (the command), Literal rendering 5, §8.2 1 -------------------------------

import re  # noqa: E402

from delta_console.same_name_tests import SameNameReport, SameNameTest  # noqa: E402
from tests.gitrepo import git, init_repo  # noqa: E402,F401

_TEST_REL = "modules/m/tests/test_a.py"


def _tests_tree(root, parent_src, build_src, build="b1", rel=_TEST_REL):
    write(root / rel, parent_src)
    write(root / "data" / build / rel, build_src)
    return root / "data" / build


def _snapshot(path):
    return sorted((p.relative_to(path).as_posix(), p.stat().st_size) for p in path.rglob("*"))


def test_tests_7_exits_0_with_the_heading_rows_and_summary_and_writes_nothing(root, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "300")
    build = _tests_tree(root, "def test_x():\n    assert 1\n", "\n\ndef test_x():\n    pass\n")
    before = _snapshot(root)
    assert main(argv(root, "tests", "--build", "b1")) == 0
    assert _snapshot(root) == before
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert f"Same-named tests — {root} against {build}" in lines
    row = next(line for line in lines if _TEST_REL in line)
    assert "test_x" in row and re.search(r"\b1\b.*\b3\b", row)
    for column in ("File", "Test", "Parent line", "Build line"):
        assert column in out
    assert "1 same-named test(s) with a different body, of 1 compared in 1 shared test file(s)" in lines


def test_tests_7_nothing_differing_and_one_unparsed_prints_no_table_the_notice_and_summary(root, capsys):
    _tests_tree(root, "def test_x():\n    pass\n", "def (:\n")
    assert main(argv(root, "tests", "--build", "b1")) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert f"not parsed: {_TEST_REL}" in lines
    assert lines[-1] == (
        "0 same-named test(s) with a different body, of 0 compared in 1 shared test file(s); "
        "1 file(s) not parsed"
    )
    assert "Parent line" not in out and "┏" not in out and "┃" not in out


def test_tests_7_the_notice_comes_after_the_table_and_before_the_summary(root, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "300")
    _tests_tree(root, "def test_x():\n    assert 1\n", "def test_x():\n    assert 2\n")
    write(root / "modules/m/tests/test_b.py", "def test_x():\n    pass\n")
    write(root / "data/b1/modules/m/tests/test_b.py", "def (:\n")
    assert main(argv(root, "tests", "--build", "b1")) == 0
    out = capsys.readouterr().out
    assert out.index("Parent line") < out.index("not parsed: modules/m/tests/test_b.py") < out.index("same-named test(s)")


def test_tests_8_a_missing_build_is_exit_2_through_main(root, capsys):
    assert main(argv(root, "tests", "--build", "absent")) == 2
    assert "error:" in capsys.readouterr().err


def test_tests_the_build_flag_is_required():
    with pytest.raises(SystemExit):
        parse_arguments(["promote", "tests"])
    assert parse_arguments(["promote", "tests", "--build", "b1"]).build == "b1"


def test_tests_the_handler_passes_the_root_and_data_build(root, monkeypatch):
    calls = []

    def fake(parent, build):
        calls.append((parent, build))
        return SameNameReport(parent, build)

    monkeypatch.setattr(promote, "find_same_name_tests", fake)
    assert main(argv(root, "tests", "--build", "b1")) == 0
    assert calls == [(root, root / "data" / "b1")]


def test_tests_the_leaf_is_registered_on_the_promote_group():
    _, registry = build_parser()
    promote.register(registry)
    assert "tests" in registry.group("promote").names()
    assert parse_arguments(["promote", "tests", "--build", "b"])._handler is promote._cmd_promote_tests


def test_tests_literal_5_file_test_name_roots_and_notice_render_exactly_as_given(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "300")
    fw = tmp_path / "fw-[bold]r-[abc]"
    fw.mkdir()
    rel = "modules/m/tests/test_[abc]*.py"
    bad = "modules/m/tests/test_[bold]bad.py"
    build = _tests_tree(
        fw,
        "class Tcls:\n    def test_a(self):\n        assert 1\n",
        "class Tcls:\n    def test_a(self):\n        assert 2\n",
        rel=rel,
    )
    write(fw / bad, "def test_x():\n    pass\n")
    write(build / bad, "def (:\n")
    assert main(["--framework-root", str(fw.resolve()), "promote", "tests", "--build", "b1"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert f"Same-named tests — {fw.resolve()} against {fw.resolve() / 'data' / 'b1'}" in lines
    assert "fw-[bold]r-[abc]" in lines[0]
    assert rel in out and "Tcls::test_a" in out
    assert f"not parsed: {bad}" in lines


def test_tests_literal_5_a_test_name_with_markup_renders_as_given(root, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "300")
    report = SameNameReport(root, root / "data" / "b1")
    report.differing.append(SameNameTest("docs/[abc]*.md", "[bold]x[/bold]", 3, 4))
    monkeypatch.setattr(promote, "find_same_name_tests", lambda parent, build: report)
    assert main(argv(root, "tests", "--build", "b1")) == 0
    out = capsys.readouterr().out
    assert "docs/[abc]*.md" in out and "[bold]x[/bold]" in out


def test_tests_8_2_1_the_names_this_module_consumes():
    assert callable(resolve_framework_root) and callable(main) and callable(parse_arguments)
    assert callable(CommandRegistry) and callable(build_parser)
    assert callable(git) and callable(init_repo)


_PROMOTE_FLAG_LEAVES = {
    "gaps": ["gaps"],
    "check": ["check"],
    "build": ["build", "--from", "b", "--to", "/t"],
    "assets": ["assets"],
    "refs": ["refs"],
    "tests": ["tests", "--build", "b"],
}


@pytest.mark.parametrize("leaf", sorted(_PROMOTE_FLAG_LEAVES))
def test_subcommand_flag_1_over_the_six_promote_subcommands(leaf):
    words = ["promote", *_PROMOTE_FLAG_LEAVES[leaf]]
    top = parse_arguments(["--framework-root", "/top-root-x", *words])
    assert top.framework_root == "/top-root-x"
    both = parse_arguments(["--framework-root", "/top-root-x", *words, "--framework-root", "/sub-root-y"])
    assert both.framework_root == "/sub-root-y"
    only_sub = parse_arguments([*words, "--framework-root", "/sub-root-y"])
    assert only_sub.framework_root == "/sub-root-y"
    assert parse_arguments(words).framework_root is None


def test_subcommand_flag_1_names_all_six_promote_leaves():
    _, registry = build_parser()
    promote.register(registry)
    assert set(registry.group("promote").names()) >= set(_PROMOTE_FLAG_LEAVES)
