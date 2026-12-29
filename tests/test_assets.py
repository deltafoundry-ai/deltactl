"""The hard-asset manifest, one test or table per carried case. `git` runs for real."""

import json
from pathlib import Path

import pytest

from delta_console.assets import (
    _GIT_TIMEOUT,
    _RULE_KEYS,
    PUBLISH_PLAN,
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

_SHADOWED = "every tracked path the rule matches is first matched by an earlier rule"
_DOCS_NEEDS = '`docs = true` needs source = "parent" and publish = true'


def rule(*paths: str, promote: str | None = "carry", reason: str | None = "why", **extra) -> str:
    """One `[[rule]]` table; a key given as None is left out."""
    values = {"paths": list(paths), "promote": promote, "reason": reason, **extra}
    lines = [f"{key} = {json.dumps(value)}" for key, value in values.items() if value is not None]
    return "\n".join(["[[rule]]", *lines, ""])


def write(root: Path, name: str, text: str = "x\n") -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def manifest_tree(root: Path, manifest: str) -> Path:
    write(root, "hard-assets.toml", manifest)
    return root


def repo(root: Path, manifest: str, *files: str) -> Path:
    """A repository tracking the manifest and `files`."""
    init_repo(root, commit=False)
    manifest_tree(root, manifest)
    for name in files:
        write(root, name)
    git(root, "add", "-A")
    return root


def found(report: AssetReport) -> list[tuple[str, str]]:
    return [(finding.kind, finding.subject) for finding in report.findings]


OWN = rule("hard-assets.toml")  # rule 1 where a case needs the manifest itself classified


# --- 1 and 11: the matcher -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("a/**/b", "a/b", True),
        ("a/**/b", "a/x/b", True),
        ("a/**/b", "a/x/y/b", True),
        ("**/b", "b", True),
        ("**", "a/b/c", True),
        ("docs/**", "docs/a.md", True),
        ("docs/**", "docs/sub/a.md", True),
        ("docs/**", "docsx/a.md", False),
        ("docs/*", "docs/a.md", True),
        ("docs/*", "docs/sub/a.md", False),
        ("docs/?.md", "docs//.md", False),
        ("a?b", "a/b", False),
        ("a[/]b", "a/b", False),
        ("docs", "docs", True),
        ("docs", "docs/a.md", False),
        ("docs/a.md", "docs/a.md", True),
        ("docs/a.md", "docs", False),
        ("docs/a.md", "x/docs/a.md", False),
        ("docs/[abc].md", "docs/b.md", True),
        ("Docs/*", "docs/a.md", False),
    ],
)
def test_matcher_1_segments(pattern, path, expected):
    assert match_path(pattern, path) is expected


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("a/b**/c", "a/bx/c", True),
        ("a/b**/c", "a/bx/y/c", False),
        ("a/**b/c", "a/xb/c", True),
        ("a/**b/c", "a/x/y/b/c", False),
    ],
)
def test_matcher_11_stars_beside_other_characters_stay_in_a_segment(pattern, path, expected):
    assert match_path(pattern, path) is expected


# --- 2: order ------------------------------------------------------------------------------------


def test_order_2_the_first_match_wins():
    specific = AssetRule(1, ["docs/a.md"], "drop", "why")
    broad = AssetRule(2, ["docs/**"], "carry", "why")
    paths = ["docs/a.md", "docs/b.md", "other"]

    assert classify(paths, [specific, broad]) == {
        "docs/a.md": specific,
        "docs/b.md": broad,
        "other": None,
    }
    assert classify(paths, [broad, specific])["docs/a.md"] is broad


# --- 3: malformed --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "manifest",
    [
        rule("a", publsh=True),
        '[[rule]]\npromote = "carry"\nreason = "why"\n',
        rule(),
        rule(""),
        rule("a", "  "),
        '[[rule]]\npaths = "a"\npromote = "carry"\nreason = "why"\n',
        '[[rule]]\npaths = [1]\npromote = "carry"\nreason = "why"\n',
        rule("a", promote=None),
        rule("a", promote="copy"),
        rule("a", source="both"),
        rule("a", publish="yes"),
        rule("a", publish=1),
        rule("a", reason=None),
        rule("a", reason=""),
        rule("a", reason="  \n "),
        rule("a", reason=3),
    ],
)
def test_malformed_3_a_bad_rule_is_named(tmp_path, manifest):
    with pytest.raises(ValueError, match="rule 1"):
        load_manifest(manifest_tree(tmp_path, manifest))


def test_malformed_3_a_later_bad_rule_is_named_by_its_index():
    good = {"paths": ["a"], "promote": "carry", "reason": "why"}

    with pytest.raises(ValueError, match="rule 2"):
        parse_rules([good, {**good, "extra": 1}])


@pytest.mark.parametrize(
    "manifest",
    [
        "other = 1\n",
        rule("a") + "[other]\n",
        "rule = [1, 2]\n",
        "rule = 3\n",
        "[rule]\n",
        "not toml =\n",
    ],
)
def test_malformed_3_a_bad_top_level(tmp_path, manifest):
    with pytest.raises(ValueError):
        load_manifest(manifest_tree(tmp_path, manifest))


def test_malformed_3_a_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_manifest(tmp_path)


def test_a_loaded_rule_has_its_defaults_and_a_stripped_reason(tmp_path):
    manifest = rule("a", reason="  first \n") + rule("b", "c", promote="drop", source="parent")

    assert load_manifest(manifest_tree(tmp_path, manifest)) == [
        AssetRule(1, ["a"], "carry", "first", "build", None, False),
        AssetRule(2, ["b", "c"], "drop", "why", "parent", None, False),
    ]
    assert load_manifest(manifest_tree(tmp_path, "")) == []


# --- 4: default-deny -----------------------------------------------------------------------------


def test_default_deny_4_untracked_decoys_are_never_findings(tmp_path):
    root = repo(tmp_path, OWN + rule("modules/**", "docs/**"), "modules/m/a.py", "docs/a.md")
    write(root, "data/target/modules/x.py")
    write(root, "scratch.txt")

    clean = check_assets(root)
    assert clean.findings == [] and not clean.has_findings
    assert clean.tracked == 3
    assert clean.matches == {1: ["hard-assets.toml"], 2: ["docs/a.md", "modules/m/a.py"]}
    assert clean.tree_root == root

    write(root, "new.cfg")
    git(root, "add", "new.cfg")
    report = check_assets(root)

    assert found(report) == [("unclassified", "new.cfg")]
    assert report.has_findings and report.tracked == 4


# --- 5: stale ------------------------------------------------------------------------------------


def test_stale_5_unmatched_and_shadowed_rules(tmp_path):
    manifest = (
        OWN
        + rule("docs/**")
        + rule("nothing/**")
        + rule("docs/a.md", promote="archive")
        + rule("build/**", promote="drop")
        + rule("secret/**", promote="exclude")
    )

    report = check_assets(repo(tmp_path, manifest, "docs/a.md"))

    assert found(report) == [("stale", "rule 3"), ("stale", "rule 4")]
    assert report.matches == {
        1: ["hard-assets.toml"],
        2: ["docs/a.md"],
        3: [],
        4: [],
        5: [],
        6: [],
    }


# --- 6: reproduced -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("extra", "detail"),
    [
        ({"source": "parent"}, "rule 2 makes the parent win inside the reproduced half"),
        (
            {"source": "parent", "promote": "archive"},
            "rule 2 makes the parent win inside the reproduced half",
        ),
        ({"promote": "exclude"}, "rule 2 excludes a path inside the reproduced half"),
        (
            {"promote": "exclude", "source": "parent"},
            "rule 2 excludes a path inside the reproduced half",
        ),
    ],
)
def test_reproduced_6_one_finding_per_path_under_modules(tmp_path, extra, detail):
    manifest = OWN + rule("modules/**", "docs/**", **extra)

    report = check_assets(repo(tmp_path, manifest, "modules/a.py", "modules/b.py", "docs/a.md"))

    assert [(f.kind, f.subject, f.detail) for f in report.findings] == [
        ("reproduced", "modules/a.py", detail),
        ("reproduced", "modules/b.py", detail),
    ]


def test_reproduced_6_a_build_carry_under_modules_is_none(tmp_path):
    report = check_assets(repo(tmp_path, OWN + rule("modules/**"), "modules/a.py"))

    assert report.findings == []


@pytest.mark.parametrize("reverse", [False, True], ids=["as_written", "reversed"])
def test_reproduced_6_findings_are_ordered_by_kind(tmp_path, reverse):
    tables = [rule("nothing/**"), rule("modules/**", source="parent"), OWN]
    manifest = "".join(reversed(tables) if reverse else tables)

    report = check_assets(repo(tmp_path, manifest, "modules/a.py", "zzz.cfg"))

    assert [finding.kind for finding in report.findings] == [
        "unclassified",
        "reproduced",
        "stale",
    ]


# --- 8: git --------------------------------------------------------------------------------------


def stub_path(monkeypatch, directory: Path, script: str | None = None) -> None:
    """Leave only `directory` on PATH, holding a `git` that runs `script` when given one."""
    directory.mkdir()
    if script is not None:
        (directory / "git").write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        (directory / "git").chmod(0o755)
    monkeypatch.setenv("PATH", str(directory))


def test_git_8_a_non_zero_exit_names_the_tree(tmp_path):
    root = repo(tmp_path / "tree-under-test", OWN)
    (root / ".git" / "index").write_bytes(b"not an index")

    with pytest.raises(RuntimeError, match="tree-under-test"):
        tracked_paths(root)


def test_git_8_a_timeout_names_the_tree(tmp_path, monkeypatch):
    root = repo(tmp_path / "tree-under-test", OWN)
    stub_path(monkeypatch, tmp_path / "bin", "exec /bin/sleep 10")
    monkeypatch.setattr("delta_console.assets._GIT_TIMEOUT", 0.2)

    with pytest.raises(RuntimeError, match="tree-under-test"):
        tracked_paths(root)
    assert _GIT_TIMEOUT == 60


def test_git_8_no_git_on_path_names_the_tree(tmp_path, monkeypatch):
    root = repo(tmp_path / "tree-under-test", OWN)
    stub_path(monkeypatch, tmp_path / "bin")

    with pytest.raises(RuntimeError, match="tree-under-test"):
        tracked_paths(root)


def test_git_8_only_a_repository_root_is_listed(tmp_path):
    root = repo(tmp_path / "repo", OWN, "sub/a.txt")
    bare = tmp_path / "bare"
    bare.mkdir()

    for tree in (bare, root / "sub"):
        with pytest.raises(FileNotFoundError):
            tracked_paths(tree)


def test_git_8_a_worktree_is_a_root(tmp_path):
    main_tree = init_repo(tmp_path / "repo")
    worktree = tmp_path / "worktree"
    git(main_tree, "worktree", "add", str(worktree), "-b", "side")

    assert (worktree / ".git").is_file()
    assert tracked_paths(worktree) == ["README.md"]


def test_tracked_paths_are_sorted_whole_and_tracked_only(tmp_path):
    root = repo(tmp_path, "", "b.txt", "a b.txt", "é.txt", "A.txt")
    write(root, "untracked.txt")

    assert tracked_paths(root) == ["A.txt", "a b.txt", "b.txt", "hard-assets.toml", "é.txt"]


# --- 9: the satellite table and publish ----------------------------------------------------------


@pytest.mark.parametrize(
    "table", ["[satellite]\n", '[satellite]\nanything = [1]\n[satellite.deeper]\nx = "y"\n']
)
def test_satellite_table_9_loads_beside_the_rules(tmp_path, table):
    manifest_tree(tmp_path, rule("a") + table)

    assert [r.paths for r in load_manifest(tmp_path)] == [["a"]]
    assert has_satellite_table(tmp_path) is True


@pytest.mark.parametrize("manifest", [rule("a"), "satellite = 3\n" + rule("a")])
def test_satellite_table_9_absent_or_not_a_table(tmp_path, manifest):
    manifest_tree(tmp_path, manifest)

    assert len(load_manifest(tmp_path)) == 1
    assert has_satellite_table(tmp_path) is False


def test_satellite_table_9_another_table_is_refused(tmp_path):
    manifest_tree(tmp_path, "[satellite]\n[orbit]\n")

    for load in (load_manifest, has_satellite_table):
        with pytest.raises(ValueError, match="orbit"):
            load(tmp_path)


def test_publish_9_plan_loads_and_other_strings_are_refused(tmp_path):
    assert PUBLISH_PLAN == "plan"
    assert load_manifest(manifest_tree(tmp_path, rule("a", publish="plan")))[0].publish == "plan"

    with pytest.raises(ValueError) as refused:
        load_manifest(manifest_tree(tmp_path, rule("a", publish="Plan")))
    assert 'rule 1: `publish` must be true, false or "plan"' in str(refused.value)


# --- 10: the satellite profile -------------------------------------------------------------------


def test_satellite_10_a_parent_carry_under_modules(tmp_path):
    manifest = (
        OWN
        + rule("modules/own.py", source="parent")
        + rule("modules/**", promote="drop")
    )
    root = repo(tmp_path, manifest, "modules/own.py", "modules/other.py")

    assert found(check_assets(root)) == [("reproduced", "modules/own.py")]

    manifest_tree(root, manifest + "[satellite]\n")
    assert check_assets(root).findings == []


def test_satellite_10_a_parent_archive_under_modules_is_still_reproduced(tmp_path):
    manifest = OWN + rule("modules/**", promote="archive", source="parent") + "[satellite]\n"

    report = check_assets(repo(tmp_path, manifest, "modules/a.py"))

    assert [(f.kind, f.subject, f.detail) for f in report.findings] == [
        ("reproduced", "modules/a.py", "rule 2 makes the parent win inside the reproduced half")
    ]


def test_satellite_10_only_a_wholly_shadowed_rule_is_stale(tmp_path):
    manifest = (
        OWN
        + rule("docs/**")
        + rule("modules/gone.py", source="parent")
        + rule("docs/a.md")
        + rule("docs/*", promote="drop")
        + rule("docs/a.*", promote="exclude")
        + "[satellite]\n"
    )

    report = check_assets(repo(tmp_path, manifest, "docs/a.md"))

    assert [(f.kind, f.subject, f.detail) for f in report.findings] == [
        ("stale", "rule 4", _SHADOWED)
    ]
    assert report.matches[3] == [] and report.matches[4] == []


# --- 12: docs ------------------------------------------------------------------------------------


def test_docs_12_loads_on_a_published_parent_rule(tmp_path):
    manifest = rule("a", source="parent", publish=True, docs=True) + rule("b")

    assert [r.docs for r in load_manifest(manifest_tree(tmp_path, manifest))] == [True, False]
    assert "docs" in _RULE_KEYS


@pytest.mark.parametrize(
    "extra",
    [
        {"source": "build", "publish": True},
        {"source": "parent", "publish": False},
        {"source": "parent", "publish": "plan"},
        {"source": "parent"},
    ],
)
def test_docs_12_needs_a_published_parent_rule(tmp_path, extra):
    with pytest.raises(ValueError) as refused:
        load_manifest(manifest_tree(tmp_path, rule("a", docs=True, **extra)))

    assert "rule 1" in str(refused.value)
    assert _DOCS_NEEDS in str(refused.value)


def test_docs_12_is_a_boolean(tmp_path):
    with pytest.raises(ValueError) as refused:
        load_manifest(manifest_tree(tmp_path, rule("a", docs="yes")))

    assert "rule 1: `docs` must be true or false" in str(refused.value)
