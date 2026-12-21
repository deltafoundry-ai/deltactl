"""§4.3 the hard-asset manifest: matcher, loader, classification, git listing and findings."""

import subprocess
from pathlib import Path

import pytest

from delta_console import assets
from delta_console.assets import (
    MANIFEST_FILENAME,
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
from tests.gitrepo import git, init_repo


def rule(index, paths, promote="carry", **extra):
    return AssetRule(index, list(paths), promote, extra.pop("reason", "because"), **extra)


def write_manifest(root: Path, text: str) -> None:
    (root / MANIFEST_FILENAME).write_text(text, encoding="utf-8")


def make_tree(tmp_path: Path, files: dict[str, str], manifest: str, name="fw") -> Path:
    repo = init_repo(tmp_path / name, commit=False)
    for rel, text in {**files, MANIFEST_FILENAME: manifest}.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "tree")
    return repo


CLEAN = """
[[rule]]
paths = ["modules/**"]
promote = "carry"
reason = "the reproduced half"

[[rule]]
paths = ["docs/**", "README.md", "hard-assets.toml"]
promote = "archive"
reason = "prose"
"""


# ---- Manifest 1: matcher -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "pattern,path,expected",
    [
        ("docs/**", "docs/a.md", True),
        ("docs/**", "docs/x/y/z.md", True),
        ("docs/**", "docs", True),
        ("docs/**/a.md", "docs/a.md", True),
        ("docs/**/a.md", "docs/x/y/a.md", True),
        ("docs/**", "docsx/a.md", False),
        ("docs/*", "docs/x/a.md", False),
        ("*.md", "docs/a.md", False),
        ("*.md", "a.md", True),
        ("a/b.txt", "a/b.txt", True),
        ("a/b.txt", "a/b.txt.bak", False),
        ("a/b.txt", "x/a/b.txt", False),
        ("a/?.txt", "a/b.txt", True),
        ("a/?.txt", "a//.txt", False),
        ("docs/[abc]*.md", "docs/ax.md", True),
        ("docs/[abc]*.md", "docs/dx.md", False),
        ("**", "a/b/c", True),
    ],
)
def test_1_matcher(pattern, path, expected):
    assert match_path(pattern, path) is expected


# ---- Manifest 2: order -------------------------------------------------------------------------


def test_2_first_match_wins_and_reversing_changes_the_classification():
    specific = rule(1, ["docs/keep.md"], "carry")
    broad = rule(2, ["docs/**"], "drop")
    assert classify(["docs/keep.md", "docs/o.md"], [specific, broad]) == {
        "docs/keep.md": specific,
        "docs/o.md": broad,
    }
    flipped = [AssetRule(1, ["docs/**"], "drop", "r"), AssetRule(2, ["docs/keep.md"], "carry", "r")]
    assert classify(["docs/keep.md"], flipped)["docs/keep.md"] is flipped[0]
    assert classify(["zzz"], [specific, broad]) == {"zzz": None}


# ---- Manifest 3: malformed ---------------------------------------------------------------------

GOOD = {"paths": ["a"], "promote": "carry", "reason": "r"}


@pytest.mark.parametrize(
    "bad",
    [
        {**GOOD, "pathz": ["x"]},
        {k: v for k, v in GOOD.items() if k != "paths"},
        {**GOOD, "paths": []},
        {**GOOD, "paths": "a"},
        {**GOOD, "paths": ["a", "  "]},
        {**GOOD, "paths": [1]},
        {k: v for k, v in GOOD.items() if k != "promote"},
        {**GOOD, "promote": "keep"},
        {**GOOD, "source": "elsewhere"},
        {**GOOD, "publish": "yes"},
        {**GOOD, "publish": 1},
        {k: v for k, v in GOOD.items() if k != "reason"},
        {**GOOD, "reason": ""},
        {**GOOD, "reason": "   "},
        {**GOOD, "reason": 3},
    ],
)
def test_3_each_structural_error_names_rule_1(bad):
    with pytest.raises(ValueError, match="rule 1"):
        parse_rules([bad])


def test_3_the_index_is_one_based_and_names_the_bad_rule():
    with pytest.raises(ValueError, match="rule 2"):
        parse_rules([GOOD, {**GOOD, "promote": "nope"}])
    assert [r.index for r in parse_rules([GOOD, GOOD])] == [1, 2]


def test_3_reasons_are_stored_stripped_and_defaults_apply():
    parsed = parse_rules([{**GOOD, "reason": "  why  "}])[0]
    assert parsed.reason == "why"
    assert (parsed.source, parsed.publish, parsed.docs) == ("build", None, False)


def test_3_manifest_file_errors(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_manifest(tmp_path)
    write_manifest(tmp_path, "this is = = not toml")
    with pytest.raises(ValueError):
        load_manifest(tmp_path)
    write_manifest(tmp_path, 'extra = 1\n[[rule]]\npaths = ["a"]\npromote = "carry"\nreason = "r"\n')
    with pytest.raises(ValueError, match="extra"):
        load_manifest(tmp_path)
    write_manifest(tmp_path, "rule = 3\n")
    with pytest.raises(ValueError):
        load_manifest(tmp_path)
    write_manifest(tmp_path, '[[rule]]\npaths = ["a"]\npromote = "carry"\n')
    with pytest.raises(ValueError, match="rule 1"):
        load_manifest(tmp_path)


def test_3_a_manifest_without_rules_loads_empty(tmp_path):
    write_manifest(tmp_path, "")
    assert load_manifest(tmp_path) == []


# ---- Manifest 4: default-deny ------------------------------------------------------------------


def test_4_a_classified_tree_is_clean_and_untracked_decoys_are_never_findings(tmp_path):
    repo = make_tree(tmp_path, {"modules/a.py": "x", "docs/d.md": "d", "README.md": "r"}, CLEAN)
    (repo / "data" / "target").mkdir(parents=True)
    (repo / "data" / "target" / "f.py").write_text("x")
    (repo / "scratch.txt").write_text("x")
    report = check_assets(repo)
    assert isinstance(report, AssetReport) and report.tree_root == repo
    assert report.findings == [] and not report.has_findings
    assert report.tracked == 4
    assert report.matches == {1: ["modules/a.py"], 2: ["README.md", "docs/d.md", "hard-assets.toml"]}


def test_4_a_newly_tracked_uncovered_file_is_the_single_unclassified_finding(tmp_path):
    repo = make_tree(tmp_path, {"modules/a.py": "x", "README.md": "r"}, CLEAN)
    (repo / "data").mkdir()
    (repo / "data" / "t.py").write_text("x")
    (repo / "stray.txt").write_text("x")
    assert check_assets(repo).findings == []
    git(repo, "add", "stray.txt")
    findings = check_assets(repo).findings
    assert [(f.kind, f.subject) for f in findings] == [("unclassified", "stray.txt")]
    assert isinstance(findings[0], AssetFinding) and findings[0].detail


# ---- Manifest 5: stale -------------------------------------------------------------------------

STALE = """
[[rule]]
paths = ["modules/**"]
promote = "carry"
reason = "r"

[[rule]]
paths = ["modules/**"]
promote = "carry"
reason = "shadowed"

[[rule]]
paths = ["nothing/**"]
promote = "carry"
reason = "unmatched"

[[rule]]
paths = ["nothing/**"]
promote = "drop"
reason = "drop is never stale"

[[rule]]
paths = ["nothing/**"]
promote = "exclude"
reason = "exclude is never stale"

[[rule]]
paths = ["hard-assets.toml"]
promote = "archive"
reason = "the manifest"
"""


def test_5_unmatched_and_shadowed_rules_are_stale_and_drop_exclude_are_not(tmp_path):
    repo = make_tree(tmp_path, {"modules/a.py": "x"}, STALE)
    report = check_assets(repo)
    assert [(f.kind, f.subject) for f in report.findings] == [("stale", "rule 2"), ("stale", "rule 3")]
    assert report.matches[2] == [] and report.matches[3] == [] and report.matches[4] == []
    assert set(report.matches) == {1, 2, 3, 4, 5, 6}


# ---- Manifest 6: reproduced --------------------------------------------------------------------


def test_6_parent_and_exclude_inside_modules_are_reproduced_per_path(tmp_path):
    manifest = """
[[rule]]
paths = ["modules/p/**"]
promote = "carry"
source = "parent"
reason = "r"

[[rule]]
paths = ["modules/x/**"]
promote = "exclude"
reason = "r"

[[rule]]
paths = ["modules/both/**"]
promote = "exclude"
source = "parent"
reason = "r"

[[rule]]
paths = ["modules/**"]
promote = "carry"
reason = "default source is fine"

[[rule]]
paths = ["other/**", "hard-assets.toml"]
promote = "carry"
source = "parent"
reason = "outside modules"
"""
    files = {
        "modules/p/a.py": "1", "modules/p/b.py": "1", "modules/x/a.py": "1",
        "modules/both/a.py": "1", "modules/ok/a.py": "1", "other/a.py": "1",
    }
    report = check_assets(make_tree(tmp_path, files, manifest))
    got = [(f.kind, f.subject, f.detail) for f in report.findings]
    assert got == [
        ("reproduced", "modules/both/a.py", "rule 3 excludes a path inside the reproduced half"),
        ("reproduced", "modules/p/a.py", "rule 1 makes the parent win inside the reproduced half"),
        ("reproduced", "modules/p/b.py", "rule 1 makes the parent win inside the reproduced half"),
        ("reproduced", "modules/x/a.py", "rule 2 excludes a path inside the reproduced half"),
    ]


# ---- Manifest 8: git fails ---------------------------------------------------------------------


def test_8_no_git_entry_is_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        tracked_paths(tmp_path)


def test_8_a_subdirectory_of_a_repository_is_refused(tmp_path):
    repo = init_repo(tmp_path / "repo")
    (repo / "sub").mkdir()
    with pytest.raises(FileNotFoundError):
        tracked_paths(repo / "sub")


def test_8_a_worktree_file_counts_as_a_git_entry(tmp_path):
    repo = init_repo(tmp_path / "repo")
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", str(wt), "-b", "other")
    assert (wt / ".git").is_file()
    assert tracked_paths(wt) == ["README.md"]


def test_8_tracked_paths_are_sorted_and_exclude_untracked(tmp_path):
    repo = init_repo(tmp_path / "repo", commit=False)
    for name in ("b.txt", "a/z.txt", "a/a.txt"):
        (repo / name).parent.mkdir(exist_ok=True)
        (repo / name).write_text("x")
    git(repo, "add", "-A")
    (repo / "untracked.txt").write_text("x")
    assert tracked_paths(repo) == ["a/a.txt", "a/z.txt", "b.txt"]


def test_8_a_nonzero_exit_is_a_runtime_error_naming_the_tree(tmp_path):
    repo = tmp_path / "broken"
    (repo / ".git").mkdir(parents=True)  # a `.git` that is not a repository: git exits non-zero
    with pytest.raises(RuntimeError, match=str(repo)):
        tracked_paths(repo)


def test_8_a_timeout_is_a_runtime_error(tmp_path, monkeypatch):
    repo = init_repo(tmp_path / "repo")

    def boom(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs.get("timeout"))

    monkeypatch.setattr(assets.subprocess, "run", boom)
    with pytest.raises(RuntimeError, match=str(repo)):
        tracked_paths(repo)


def test_8_git_missing_from_path_is_a_runtime_error_not_file_not_found(tmp_path, monkeypatch):
    repo = init_repo(tmp_path / "repo")
    monkeypatch.setenv("PATH", str(tmp_path / "no-bin"))
    with pytest.raises(RuntimeError, match=str(repo)) as caught:
        tracked_paths(repo)
    assert not isinstance(caught.value, FileNotFoundError)


# ---- Manifest 9: satellite table and publish = "plan" ------------------------------------------

ONE = '[[rule]]\npaths = ["a"]\npromote = "carry"\nreason = "r"\n'


def test_9_a_satellite_table_loads_the_rules_whatever_it_holds(tmp_path):
    write_manifest(tmp_path, ONE + '\n[satellite]\nanything = [1, 2]\n[satellite.deep]\nx = "y"\n')
    assert [r.paths for r in load_manifest(tmp_path)] == [["a"]]
    assert has_satellite_table(tmp_path) is True


def test_9_no_satellite_table_and_a_non_table_satellite(tmp_path):
    write_manifest(tmp_path, ONE)
    assert has_satellite_table(tmp_path) is False
    write_manifest(tmp_path, "satellite = 3\n" + ONE)
    assert has_satellite_table(tmp_path) is False


def test_9_another_unknown_table_is_refused_and_has_satellite_validates(tmp_path):
    write_manifest(tmp_path, ONE + "\n[other]\nx = 1\n")
    with pytest.raises(ValueError):
        load_manifest(tmp_path)
    with pytest.raises(ValueError):
        has_satellite_table(tmp_path)
    (tmp_path / MANIFEST_FILENAME).unlink()
    with pytest.raises(FileNotFoundError):
        has_satellite_table(tmp_path)


def test_9_publish_plan_loads_and_a_variant_is_refused():
    assert parse_rules([{**GOOD, "publish": "plan"}])[0].publish == "plan"
    assert assets.PUBLISH_PLAN == "plan"
    for value, expected in ((True, True), (False, False)):
        assert parse_rules([{**GOOD, "publish": value}])[0].publish is expected
    with pytest.raises(ValueError, match=r'rule 1.*`publish` must be true, false or "plan"'):
        parse_rules([{**GOOD, "publish": "Plan"}])


# ---- Manifest 10: satellite profile ------------------------------------------------------------

SAT_HEAD = """
[satellite]
x = 1

[[rule]]
paths = ["modules/keep/**"]
promote = "carry"
source = "parent"
reason = "satellite carries"

[[rule]]
paths = ["modules/**"]
promote = "drop"
reason = "rest dropped"

[[rule]]
paths = ["hard-assets.toml"]
promote = "archive"
reason = "m"
"""


def test_10_satellite_carry_parent_under_modules_is_not_reproduced_without_it_is(tmp_path):
    files = {"modules/keep/a.py": "1", "modules/other/b.py": "1"}
    with_table = check_assets(make_tree(tmp_path, files, SAT_HEAD, "sat"))
    assert with_table.findings == []
    without = check_assets(make_tree(tmp_path, files, SAT_HEAD.replace("[satellite]\nx = 1\n", ""), "plain"))
    assert [(f.kind, f.subject) for f in without.findings] == [("reproduced", "modules/keep/a.py")]


def test_10_archive_parent_on_modules_is_still_reproduced(tmp_path):
    manifest = SAT_HEAD.replace('promote = "carry"\nsource', 'promote = "archive"\nsource')
    report = check_assets(make_tree(tmp_path, {"modules/keep/a.py": "1"}, manifest))
    assert [(f.kind, f.detail) for f in report.findings] == [
        ("reproduced", "rule 1 makes the parent win inside the reproduced half")
    ]


def test_10_satellite_exclude_inside_modules_is_still_reproduced(tmp_path):
    manifest = SAT_HEAD.replace('promote = "carry"', 'promote = "exclude"')
    report = check_assets(make_tree(tmp_path, {"modules/keep/a.py": "1"}, manifest))
    assert [f.kind for f in report.findings] == ["reproduced"]
    assert "excludes" in report.findings[0].detail


SAT_STALE = """
[satellite]

[[rule]]
paths = ["a/**"]
promote = "carry"
reason = "r"

[[rule]]
paths = ["a/**"]
promote = "carry"
reason = "shadowed"

[[rule]]
paths = ["gone/**"]
promote = "carry"
source = "parent"
reason = "unmatched is not stale here"

[[rule]]
paths = ["a/**"]
promote = "drop"
reason = "shadowed drop"

[[rule]]
paths = ["a/**"]
promote = "exclude"
reason = "shadowed exclude"

[[rule]]
paths = ["hard-assets.toml"]
promote = "archive"
reason = "m"
"""


def test_10_only_a_wholly_shadowed_rule_is_stale_under_the_satellite_profile(tmp_path):
    report = check_assets(make_tree(tmp_path, {"a/x.py": "1"}, SAT_STALE))
    assert [(f.kind, f.subject, f.detail) for f in report.findings] == [
        ("stale", "rule 2", "every tracked path the rule matches is first matched by an earlier rule")
    ]
    assert report.matches[2] == [] and report.matches[3] == []


def test_10_without_the_table_the_unmatched_rule_is_stale_too(tmp_path):
    manifest = SAT_STALE.replace("[satellite]\n", "")
    report = check_assets(make_tree(tmp_path, {"a/x.py": "1"}, manifest))
    assert [f.subject for f in report.findings] == ["rule 2", "rule 3"]


# ---- Manifest 11: a segment holding `**` and more is a plain star ------------------------------


def test_11_a_partial_double_star_does_not_span_directories():
    assert match_path("a/b**/c", "a/bx/c") is True
    assert match_path("a/b**/c", "a/bx/y/c") is False
    assert match_path("a/b**/c", "a/b/c") is True
    assert match_path("a/**b/c", "a/x/y/b/c") is False


# ---- Manifest 12: docs -------------------------------------------------------------------------

DOCS = {"paths": ["a"], "promote": "carry", "source": "parent", "publish": True, "reason": "r"}


def test_12_docs_true_on_a_parent_published_rule_loads_and_default_is_false():
    assert parse_rules([{**DOCS, "docs": True}])[0].docs is True
    assert parse_rules([DOCS])[0].docs is False
    assert parse_rules([{**DOCS, "docs": False}])[0].docs is False
    assert "docs" in assets._RULE_KEYS


@pytest.mark.parametrize(
    "change",
    [
        {"source": "build"},
        {"publish": False},
        {"publish": "plan"},
        {"publish": None},
    ],
)
def test_12_docs_true_is_refused_unless_parent_and_published(change):
    raw = {**DOCS, "docs": True, **change}
    if change == {"publish": None}:
        del raw["publish"]
    with pytest.raises(ValueError, match=r'rule 1.*`docs = true` needs source = "parent" and publish = true'):
        parse_rules([raw])


def test_12_a_non_boolean_docs_is_refused():
    with pytest.raises(ValueError, match="rule 1: `docs` must be true or false"):
        parse_rules([{**DOCS, "docs": "yes"}])


def test_constants():
    assert assets.MANIFEST_FILENAME == "hard-assets.toml"
    assert assets._PROMOTE_ACTIONS == ("carry", "archive", "drop", "exclude")
    assert assets._SOURCES == ("build", "parent")
    assert assets._REPRODUCED_PREFIXES == ("modules/",)
    assert assets._GIT_TIMEOUT == 60


def test_module_imports_no_rich():
    import ast

    tree = ast.parse(Path(assets.__file__).read_text(encoding="utf-8"))
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names.append(node.module or "")
    assert names and not any(n == "rich" or n.startswith("rich.") for n in names)
