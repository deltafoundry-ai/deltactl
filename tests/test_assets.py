"""The hard-asset manifest and `promote assets` (DeltaConsolePromote §4.3; §7.1 [Manifest] 1–10)."""

import ast
import subprocess
import textwrap
from pathlib import Path

import pytest

from delta_console import assets
from delta_console.assets import (
    MANIFEST_FILENAME,
    PUBLISH_PLAN,
    AssetFinding,
    AssetReport,
    AssetRule,
    check_assets,
    classify,
    has_satellite_table,
    load_manifest,
    match_path,
    parse_rules,
    tracked_paths,
)
from delta_console.cli import main
from tests.gitrepo import git, init_repo

_BOUNDARIES = ("claude", "docker", "poetry")


@pytest.fixture(autouse=True)
def _no_boundary(monkeypatch):
    """No test here may start `claude`, `docker` or `poetry`: such a call fails at once."""
    monkeypatch.setenv("COLUMNS", "1000")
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


def manifest(root: Path, text: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / MANIFEST_FILENAME).write_text(textwrap.dedent(text))
    return root


def tree(root: Path, toml: str, tracked: dict[str, str], untracked: dict[str, str] = None) -> Path:
    """A repository with `tracked` files (and the manifest) in its index, `untracked` beside them."""
    init_repo(root, commit=False)
    manifest(root, toml)
    write(root, tracked)
    write(root, untracked or {})
    git(root, "add", "--", MANIFEST_FILENAME, *tracked)
    return root


def rule(index, paths, promote="carry", **kw) -> AssetRule:
    return AssetRule(index=index, paths=paths, promote=promote, reason="r", **kw)


def kinds(report: AssetReport) -> list[tuple[str, str]]:
    return [(f.kind, f.subject) for f in report.findings]


# --------------------------------------------------------------------------------------------
# Constants and records
# --------------------------------------------------------------------------------------------


def test_constants_are_the_prescribed_values():
    assert assets.MANIFEST_FILENAME == "hard-assets.toml"
    assert assets._PROMOTE_ACTIONS == ("carry", "archive", "drop", "exclude")
    assert assets._SOURCES == ("build", "parent")
    assert assets._RULE_KEYS == frozenset({"paths", "promote", "source", "publish", "reason"})
    assert PUBLISH_PLAN == "plan"
    assert assets._REPRODUCED_PREFIXES == ("modules/",)
    assert assets._GIT_TIMEOUT == 60


def test_records_default_and_report_flags_findings():
    r = AssetRule(index=1, paths=["a"], promote="carry", reason="why")
    assert (r.source, r.publish) == ("build", None)
    first, second = AssetReport(Path("t")), AssetReport(Path("t"))
    assert first.rules is not second.rules and first.matches is not second.matches
    assert (first.tracked, first.has_findings) == (0, False)
    first.findings.append(AssetFinding("stale", "rule 1", "d"))
    assert first.has_findings is True and second.findings == []


def test_the_module_does_not_import_rich():
    tree_ = ast.parse(Path(assets.__file__).read_text())
    names = [
        alias.name for n in ast.walk(tree_) if isinstance(n, ast.Import) for alias in n.names
    ] + [n.module or "" for n in ast.walk(tree_) if isinstance(n, ast.ImportFrom)]
    assert names and not any(name.split(".")[0] == "rich" for name in names)


# --------------------------------------------------------------------------------------------
# §7.1 [Manifest] 1 — the matcher
# --------------------------------------------------------------------------------------------


def test_matcher_double_star_spans_zero_or_more_segments():
    assert match_path("docs/**", "docs/a.md")
    assert match_path("docs/**", "docs/x/y/z.md")
    assert match_path("docs/**/z.md", "docs/z.md")
    assert match_path("docs/**/z.md", "docs/x/y/z.md")
    assert match_path("**/z.md", "z.md")
    assert not match_path("docs/**/z.md", "docs/x/y/w.md")


def test_matcher_star_never_crosses_a_slash():
    assert match_path("docs/*.md", "docs/a.md")
    assert not match_path("docs/*.md", "docs/x/a.md")
    assert not match_path("docs*", "docs/a.md")
    assert not match_path("d?cs", "d/cs")
    assert not match_path("docs[/]a.md", "docs/a.md")
    assert match_path("docs/[abc]*.md", "docs/b1.md")
    assert not match_path("docs/[abc]*.md", "docs/d1.md")


def test_matcher_only_a_whole_double_star_segment_spans():
    assert match_path("a/b**/c", "a/bx/c")
    assert not match_path("a/b**/c", "a/bx/y/c")


def test_matcher_a_sibling_prefix_does_not_match():
    assert not match_path("docs/**", "docsx/a.md")
    assert not match_path("docs/**", "docsx")


def test_matcher_an_exact_path_matches_only_itself():
    assert match_path("README.md", "README.md")
    assert not match_path("README.md", "sub/README.md")
    assert not match_path("README.md", "README.mdx")
    assert not match_path("docs", "docs/a.md")


# --------------------------------------------------------------------------------------------
# §7.1 [Manifest] 2 — first match wins
# --------------------------------------------------------------------------------------------


def test_order_first_match_wins_so_reversing_changes_the_classification():
    specific = rule(1, ["docs/keep.md"], "carry")
    broad = rule(2, ["docs/**"], "drop")
    paths = ["docs/keep.md", "docs/other.md"]
    forward = classify(paths, [specific, broad])
    assert forward["docs/keep.md"] is specific and forward["docs/other.md"] is broad
    backward = classify(paths, [broad, specific])
    assert backward["docs/keep.md"] is broad and backward["docs/other.md"] is broad


def test_classify_gives_none_for_an_uncovered_path():
    assert classify(["x.txt"], [rule(1, ["docs/**"])]) == {"x.txt": None}


# --------------------------------------------------------------------------------------------
# §7.1 [Manifest] 3 — malformed manifests
# --------------------------------------------------------------------------------------------

_GOOD = {"paths": ["a"], "promote": "carry", "reason": "why"}


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param({**_GOOD, "reson": "typo"}, id="unknown-key"),
        pytest.param({"promote": "carry", "reason": "why"}, id="paths-missing"),
        pytest.param({**_GOOD, "paths": []}, id="paths-empty"),
        pytest.param({**_GOOD, "paths": "a"}, id="paths-a-string"),
        pytest.param({**_GOOD, "paths": ["a", 3]}, id="paths-non-string"),
        pytest.param({**_GOOD, "paths": ["a", "  "]}, id="paths-blank"),
        pytest.param({"paths": ["a"], "reason": "why"}, id="promote-missing"),
        pytest.param({**_GOOD, "promote": "keep"}, id="promote-unknown"),
        pytest.param({**_GOOD, "source": "child"}, id="source-unknown"),
        pytest.param({**_GOOD, "publish": "yes"}, id="publish-a-string"),
        pytest.param({**_GOOD, "publish": 1}, id="publish-an-integer"),
        pytest.param({"paths": ["a"], "promote": "carry"}, id="reason-missing"),
        pytest.param({**_GOOD, "reason": "   "}, id="reason-blank"),
    ],
)
def test_malformed_rule_raises_naming_rule_1(raw):
    with pytest.raises(ValueError, match=r"\brule 1\b"):
        parse_rules([raw])


def test_malformed_publish_states_the_allowed_values():
    with pytest.raises(ValueError, match='`publish` must be true, false or "plan"'):
        parse_rules([{**_GOOD, "publish": "maybe"}])


def test_malformed_names_the_offending_rules_position():
    with pytest.raises(ValueError, match=r"\brule 2\b"):
        parse_rules([_GOOD, {**_GOOD, "promote": "nope"}])


def test_malformed_rule_in_a_manifest_file_names_rule_1(tmp_path):
    manifest(tmp_path, '[[rule]]\npaths = ["a"]\npromote = "carry"\nreason = "r"\nextra = 1\n')
    with pytest.raises(ValueError, match=r"\brule 1\b"):
        load_manifest(tmp_path)


def test_malformed_an_unknown_top_level_key_raises(tmp_path):
    manifest(tmp_path, 'version = 2\n[[rule]]\npaths = ["a"]\npromote = "carry"\nreason = "r"\n')
    with pytest.raises(ValueError, match="version"):
        load_manifest(tmp_path)


def test_malformed_rule_not_an_array_of_tables_raises(tmp_path):
    manifest(tmp_path, '[rule]\npaths = ["a"]\npromote = "carry"\nreason = "r"\n')
    with pytest.raises(ValueError, match="rule"):
        load_manifest(tmp_path)


def test_malformed_invalid_toml_is_a_value_error(tmp_path):
    manifest(tmp_path, "[[rule]\n")
    with pytest.raises(ValueError):
        load_manifest(tmp_path)


def test_malformed_a_missing_file_is_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_manifest(tmp_path)


def test_load_manifest_parses_rules_in_order_and_strips_the_reason(tmp_path):
    manifest(
        tmp_path,
        """
        [[rule]]
        paths = ["docs/**"]
        promote = "archive"
        source = "parent"
        publish = true
        reason = "  the docs  "

        [[rule]]
        paths = ["a", "b"]
        promote = "drop"
        reason = "scratch"
        """,
    )
    first, second = load_manifest(tmp_path)
    assert (first.index, first.paths, first.promote, first.source, first.publish, first.reason) == (
        1, ["docs/**"], "archive", "parent", True, "the docs"
    )
    assert (second.index, second.paths, second.source, second.publish) == (2, ["a", "b"], "build", None)


def test_an_absent_rule_array_loads_as_no_rules(tmp_path):
    manifest(tmp_path, "")
    assert load_manifest(tmp_path) == []


# --------------------------------------------------------------------------------------------
# §7.1 [Manifest] 4 — default-deny
# --------------------------------------------------------------------------------------------

_CLASSIFIED = """
[[rule]]
paths = ["hard-assets.toml", "README.md"]
promote = "carry"
reason = "the parent's own files"

[[rule]]
paths = ["modules/**"]
promote = "carry"
reason = "the reproduced half"
"""

_DECOYS = {"data/b-1/README.md": "a target\n", "data/b-1/modules/x.py": "", "scratch.txt": "x\n"}


def test_default_deny_a_fully_classified_tree_has_no_findings(tmp_path):
    root = tree(tmp_path / "p", _CLASSIFIED, {"README.md": "r\n", "modules/a.py": ""}, _DECOYS)
    report = check_assets(root)
    assert report.findings == [] and not report.has_findings
    assert report.tracked == 3
    assert report.matches == {1: ["README.md", "hard-assets.toml"], 2: ["modules/a.py"]}


def test_default_deny_a_newly_tracked_uncovered_file_is_the_single_finding(tmp_path):
    root = tree(tmp_path / "p", _CLASSIFIED, {"README.md": "r\n", "modules/a.py": ""}, _DECOYS)
    write(root, {"tools/new.sh": "echo\n"})
    git(root, "add", "--", "tools/new.sh")
    report = check_assets(root)
    assert kinds(report) == [("unclassified", "tools/new.sh")]
    assert "unclassified" in report.findings[0].detail
    assert not any(f.subject.startswith(("data/", "scratch")) for f in report.findings)


def test_tracked_paths_lists_only_the_index_sorted(tmp_path):
    root = tree(tmp_path / "p", _CLASSIFIED, {"z.md": "", "b/a.md": ""}, _DECOYS)
    assert tracked_paths(root) == ["b/a.md", "hard-assets.toml", "z.md"]


# --------------------------------------------------------------------------------------------
# §7.1 [Manifest] 5 — stale rules
# --------------------------------------------------------------------------------------------


def test_stale_an_unreached_rule_and_a_shadowed_rule_each_named_by_number(tmp_path):
    root = tree(
        tmp_path / "p",
        """
        [[rule]]
        paths = ["hard-assets.toml", "docs/**"]
        promote = "carry"
        reason = "docs"

        [[rule]]
        paths = ["nothing/**"]
        promote = "carry"
        reason = "unreached"

        [[rule]]
        paths = ["docs/a.md"]
        promote = "archive"
        reason = "shadowed"
        """,
        {"docs/a.md": ""},
    )
    report = check_assets(root)
    assert kinds(report) == [("stale", "rule 2"), ("stale", "rule 3")]
    assert report.matches[2] == [] and report.matches[3] == []
    assert report.findings[1].detail == (
        "every tracked path the rule matches is first matched by an earlier rule"
    )


@pytest.mark.parametrize("action", ["drop", "exclude"])
def test_stale_a_drop_or_exclude_rule_matching_nothing_is_not_stale(tmp_path, action):
    root = tree(
        tmp_path / "p",
        f"""
        [[rule]]
        paths = ["**"]
        promote = "carry"
        reason = "all"

        [[rule]]
        paths = ["nothing/**"]
        promote = "{action}"
        reason = "unreached"

        [[rule]]
        paths = ["docs/**"]
        promote = "{action}"
        reason = "shadowed"
        """,
        {"docs/a.md": ""},
    )
    report = check_assets(root)
    assert report.findings == []
    assert report.matches[2] == [] and report.matches[3] == []


# --------------------------------------------------------------------------------------------
# §7.1 [Manifest] 6 — reproduced
# --------------------------------------------------------------------------------------------

_HEAD = """
[[rule]]
paths = ["hard-assets.toml"]
promote = "carry"
reason = "the manifest"
"""


def test_reproduced_source_parent_on_modules_is_a_finding_per_path(tmp_path):
    root = tree(
        tmp_path / "p",
        _HEAD + '[[rule]]\npaths = ["modules/**"]\npromote = "carry"\nsource = "parent"\n'
        'reason = "parent"\n',
        {"modules/a.py": "", "modules/b/c.py": ""},
    )
    report = check_assets(root)
    assert kinds(report) == [("reproduced", "modules/a.py"), ("reproduced", "modules/b/c.py")]
    assert report.findings[0].detail == "rule 2 makes the parent win inside the reproduced half"


def test_reproduced_source_parent_outside_modules_is_not(tmp_path):
    root = tree(
        tmp_path / "p",
        _HEAD + '[[rule]]\npaths = ["docs/**"]\npromote = "carry"\nsource = "parent"\n'
        'reason = "parent"\n',
        {"docs/a.md": ""},
    )
    assert check_assets(root).findings == []


def test_reproduced_exclude_on_modules_is_a_finding(tmp_path):
    root = tree(
        tmp_path / "p",
        _HEAD + '[[rule]]\npaths = ["modules/**"]\npromote = "exclude"\nreason = "x"\n',
        {"modules/a.py": ""},
    )
    report = check_assets(root)
    assert kinds(report) == [("reproduced", "modules/a.py")]
    assert report.findings[0].detail == "rule 2 excludes a path inside the reproduced half"


def test_reproduced_exclude_with_source_parent_is_one_finding_with_the_exclude_detail(tmp_path):
    root = tree(
        tmp_path / "p",
        _HEAD + '[[rule]]\npaths = ["modules/**"]\npromote = "exclude"\nsource = "parent"\n'
        'reason = "x"\n',
        {"modules/a.py": ""},
    )
    report = check_assets(root)
    assert kinds(report) == [("reproduced", "modules/a.py")]
    assert report.findings[0].detail == "rule 2 excludes a path inside the reproduced half"


def test_findings_come_unclassified_then_reproduced_then_stale(tmp_path):
    root = tree(
        tmp_path / "p",
        _HEAD
        + '[[rule]]\npaths = ["nothing"]\npromote = "carry"\nreason = "stale"\n'
        + '[[rule]]\npaths = ["modules/**"]\npromote = "carry"\nsource = "parent"\n'
        'reason = "p"\n',
        {"modules/a.py": "", "zz.txt": ""},
    )
    assert [f.kind for f in check_assets(root).findings] == ["unclassified", "reproduced", "stale"]


# --------------------------------------------------------------------------------------------
# §7.1 [Manifest] 7 — the command
# --------------------------------------------------------------------------------------------


def test_command_exit_0_and_passed_when_clean(tmp_path, capsys):
    root = tree(tmp_path / "p", _CLASSIFIED, {"README.md": "", "modules/a.py": ""}, _DECOYS)
    assert main(["promote", "assets", "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "assets PASSED" in out and "assets FAILED" not in out
    assert "3 tracked path(s), 2 rule(s), 0 finding(s)." in out
    assert "Finding" not in out


def test_command_exit_2_and_failed_naming_the_path(tmp_path, capsys):
    root = tree(tmp_path / "p", _CLASSIFIED, {"README.md": "", "tools/stray-file.sh": ""})
    assert main(["promote", "assets", "--framework-root", str(root)]) == 2
    out = capsys.readouterr().out
    assert "assets FAILED" in out and "assets PASSED" not in out
    row = next(line for line in out.splitlines() if "tools/stray-file.sh" in line)
    assert "unclassified" in row
    assert "3 tracked path(s), 2 rule(s), 2 finding(s)." in out  # the file, and rule 2 stale


def test_command_a_malformed_manifest_is_an_error(tmp_path, capsys):
    root = tree(tmp_path / "p", '[[rule]]\npaths = ["**"]\npromote = "carry"\n', {})
    assert main(["promote", "assets", "--framework-root", str(root)]) != 0
    captured = capsys.readouterr()
    assert captured.err.startswith("error:") and "rule 1" in captured.err
    assert "assets PASSED" not in captured.out


def test_command_a_missing_manifest_is_an_error(tmp_path, capsys):
    init_repo(tmp_path / "p", commit=False)
    assert main(["promote", "assets", "--framework-root", str(tmp_path / "p")]) != 0
    assert capsys.readouterr().err.startswith("error:")


# --------------------------------------------------------------------------------------------
# §7.1 [Manifest] 8 — git fails
# --------------------------------------------------------------------------------------------


def test_git_fails_a_non_zero_exit_is_a_runtime_error_naming_the_tree(tmp_path):
    root = tmp_path / "broken-tree"
    root.mkdir()
    (root / ".git").write_text("gitdir: /nonexistent-gitdir-for-assets\n")
    with pytest.raises(RuntimeError, match="broken-tree"):
        tracked_paths(root)


def test_git_fails_a_timeout_is_a_runtime_error_naming_the_tree(tmp_path, monkeypatch):
    root = init_repo(tmp_path / "slow-tree", commit=False)
    seen = {}

    def slow(argv, **kwargs):
        seen.update(argv=argv, timeout=kwargs.get("timeout"))
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

    monkeypatch.setattr(assets.subprocess, "run", slow)
    with pytest.raises(RuntimeError, match="slow-tree") as caught:
        tracked_paths(root)
    assert not isinstance(caught.value, subprocess.TimeoutExpired)
    assert seen == {"argv": ["git", "ls-files", "-z"], "timeout": 60}


def test_git_fails_no_git_on_path_is_a_runtime_error_naming_the_tree(tmp_path, monkeypatch):
    root = init_repo(tmp_path / "gitless-tree", commit=False)
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    with pytest.raises(RuntimeError, match="gitless-tree"):
        tracked_paths(root)


def test_git_fails_a_tree_with_no_dot_git_is_file_not_found(tmp_path):
    root = tmp_path / "plain"
    root.mkdir()
    with pytest.raises(FileNotFoundError):
        tracked_paths(root)


def test_a_dot_git_file_is_accepted_as_a_worktree_marker(tmp_path):
    main_repo = init_repo(tmp_path / "main", commit=False)
    git(main_repo, "-c", "user.name=T", "-c", "user.email=t@example.invalid",
        "commit", "--allow-empty", "-q", "-m", "c")
    git(main_repo, "worktree", "add", "-q", str(tmp_path / "wt"))
    assert (tmp_path / "wt" / ".git").is_file()
    assert tracked_paths(tmp_path / "wt") == []


# --------------------------------------------------------------------------------------------
# §7.1 [Manifest] 9 — the [satellite] table and publish = "plan"
# --------------------------------------------------------------------------------------------

_ONE_RULE = '[[rule]]\npaths = ["a"]\npromote = "carry"\nreason = "r"\n'


@pytest.mark.parametrize(
    "satellite",
    ["[satellite]\n", '[satellite]\nname = "x"\n[satellite.nested]\nk = [1, 2]\n'],
    ids=["empty", "holding-anything"],
)
def test_satellite_a_table_whatever_it_holds_loads_the_rules(tmp_path, satellite):
    manifest(tmp_path, _ONE_RULE + satellite)
    assert [r.paths for r in load_manifest(tmp_path)] == [["a"]]
    assert has_satellite_table(tmp_path) is True


def test_satellite_absent_is_not_a_satellite(tmp_path):
    manifest(tmp_path, _ONE_RULE)
    assert has_satellite_table(tmp_path) is False


def test_satellite_any_other_unknown_table_is_still_refused(tmp_path):
    manifest(tmp_path, _ONE_RULE + "[satellite]\n[planet]\nx = 1\n")
    with pytest.raises(ValueError, match="planet"):
        load_manifest(tmp_path)
    with pytest.raises(ValueError, match="planet"):
        has_satellite_table(tmp_path)


def test_publish_plan_loads_as_plan(tmp_path):
    manifest(tmp_path, _ONE_RULE + 'publish = "plan"\n')
    assert load_manifest(tmp_path)[0].publish == "plan"


def test_publish_capital_plan_is_refused_naming_rule_1(tmp_path):
    manifest(tmp_path, _ONE_RULE + 'publish = "Plan"\n')
    with pytest.raises(ValueError, match=r'rule 1: `publish` must be true, false or "plan"'):
        load_manifest(tmp_path)


# --------------------------------------------------------------------------------------------
# §7.1 [Manifest] 10 — the satellite profile
# --------------------------------------------------------------------------------------------

_CARRY_PARENT_THEN_DROP = (
    _HEAD
    + '[[rule]]\npaths = ["modules/keep.py"]\npromote = "carry"\nsource = "parent"\n'
    'reason = "the satellite keeps its own"\n'
    + '[[rule]]\npaths = ["modules/**"]\npromote = "drop"\nreason = "the rest"\n'
)


def test_satellite_profile_exempts_a_carry_parent_rule_on_modules(tmp_path):
    root = tree(tmp_path / "sat", _CARRY_PARENT_THEN_DROP + "[satellite]\n", {"modules/keep.py": ""})
    assert check_assets(root).findings == []


def test_satellite_profile_the_same_manifest_without_the_table_is_reproduced(tmp_path):
    root = tree(tmp_path / "std", _CARRY_PARENT_THEN_DROP, {"modules/keep.py": ""})
    report = check_assets(root)
    assert kinds(report) == [("reproduced", "modules/keep.py")]
    assert report.findings[0].detail == "rule 2 makes the parent win inside the reproduced half"


def test_satellite_profile_an_archive_parent_rule_is_still_reproduced(tmp_path):
    root = tree(
        tmp_path / "sat",
        _HEAD + '[[rule]]\npaths = ["modules/**"]\npromote = "archive"\nsource = "parent"\n'
        'reason = "a"\n[satellite]\n',
        {"modules/a.py": ""},
    )
    report = check_assets(root)
    assert kinds(report) == [("reproduced", "modules/a.py")]
    assert report.findings[0].detail == "rule 2 makes the parent win inside the reproduced half"


def test_satellite_profile_an_exclude_rule_is_still_reproduced(tmp_path):
    root = tree(
        tmp_path / "sat",
        _HEAD + '[[rule]]\npaths = ["modules/**"]\npromote = "exclude"\nreason = "x"\n[satellite]\n',
        {"modules/a.py": ""},
    )
    report = check_assets(root)
    assert kinds(report) == [("reproduced", "modules/a.py")]
    assert report.findings[0].detail == "rule 2 excludes a path inside the reproduced half"


def test_satellite_profile_only_a_wholly_shadowed_rule_is_stale(tmp_path):
    root = tree(
        tmp_path / "sat",
        _HEAD
        + '[[rule]]\npaths = ["docs/**"]\npromote = "carry"\nreason = "docs"\n'
        + '[[rule]]\npaths = ["modules/absent.py"]\npromote = "carry"\nsource = "parent"\n'
        'reason = "unmatched"\n'
        + '[[rule]]\npaths = ["docs/a.md"]\npromote = "archive"\nreason = "shadowed"\n'
        + "[satellite]\n",
        {"docs/a.md": ""},
    )
    report = check_assets(root)
    assert kinds(report) == [("stale", "rule 4")]
    assert report.findings[0].detail == (
        "every tracked path the rule matches is first matched by an earlier rule"
    )
    assert report.matches[3] == [] and report.matches[4] == []


def test_satellite_profile_shadowed_drop_and_exclude_rules_give_no_finding(tmp_path):
    root = tree(
        tmp_path / "sat",
        _HEAD
        + '[[rule]]\npaths = ["docs/**"]\npromote = "carry"\nreason = "docs"\n'
        + '[[rule]]\npaths = ["docs/a.md"]\npromote = "drop"\nreason = "shadowed drop"\n'
        + '[[rule]]\npaths = ["docs/**"]\npromote = "exclude"\nreason = "shadowed exclude"\n'
        + "[satellite]\n",
        {"docs/a.md": ""},
    )
    assert check_assets(root).findings == []
