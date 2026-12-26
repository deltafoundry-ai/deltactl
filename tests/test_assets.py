"""The hard-asset manifest: matcher, loader, classifier and git inspection."""

import subprocess
from pathlib import Path

import pytest

from delta_console import assets
from delta_console.assets import (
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


def _rule(index=1, paths=("a/**",), promote="carry", **kwargs) -> AssetRule:
    return AssetRule(index, list(paths), promote, "why", **kwargs)


def _repo(tmp_path: Path, manifest: str, files: tuple[str, ...] = ()) -> Path:
    root = init_repo(tmp_path / "parent")
    (root / "hard-assets.toml").write_text(manifest, encoding="utf-8")
    for name in files:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x\n")
    git(root, "add", "-A")
    git(root, "commit", "-m", "files")
    return root


def _toml(*rules: str, extra: str = "") -> str:
    return extra + "".join(
        f'[[rule]]\npaths = {paths}\npromote = "{promote}"\nreason = "r"\n{more}\n'
        for paths, promote, more in (r.split("|") for r in rules)
    )


# --- Matcher ---------------------------------------------------------------------------------


def test_manifest_1_matcher():
    assert match_path("docs/**", "docs/a.md")
    assert match_path("docs/**", "docs/x/y/a.md")
    assert match_path("docs/**", "docs")  # `**` spans zero segments
    assert match_path("**/a.md", "a.md")
    assert match_path("**/a.md", "x/y/a.md")
    assert not match_path("docs/*", "docs/x/a.md")  # `*` never crosses `/`
    assert not match_path("docs/**", "docsx/a.md")  # a sibling prefix
    assert match_path("README.md", "README.md")
    assert not match_path("README.md", "x/README.md")
    assert not match_path("README.md", "README.md.bak")
    assert not match_path("README.md", "readme.md")  # case-sensitive


def test_manifest_11_segment_with_double_star_and_more_is_plain_star():
    assert match_path("a/b**/c", "a/bx/c")
    assert not match_path("a/b**/c", "a/bx/y/c")
    assert not match_path("a/b**/c", "a/b/x/c")


# --- Order -----------------------------------------------------------------------------------


def test_manifest_2_first_match_wins_and_order_changes_classification():
    specific = _rule(1, ["docs/a.md"], "drop")
    broad = _rule(2, ["docs/**"], "carry")
    assert classify(["docs/a.md"], [specific, broad])["docs/a.md"] is specific
    flipped = [_rule(1, ["docs/**"], "carry"), _rule(2, ["docs/a.md"], "drop")]
    assert classify(["docs/a.md"], flipped)["docs/a.md"] is flipped[0]
    assert classify(["other"], [specific, broad]) == {"other": None}


# --- Malformed -------------------------------------------------------------------------------

_OK = {"paths": ["a"], "promote": "carry", "reason": "r"}


@pytest.mark.parametrize(
    "change",
    [
        {"typo": 1},
        {"paths": []},
        {"paths": "a"},
        {"paths": ["a", " "]},
        {"paths": [3]},
        {"paths": None},
        {"promote": None},
        {"promote": "keep"},
        {"source": "child"},
        {"publish": "yes"},
        {"publish": "Plan"},
        {"publish": 1},
        {"reason": None},
        {"reason": "  "},
    ],
)
def test_manifest_3_malformed_rule_names_rule_1(change):
    raw = {**_OK, **change}
    for key in [k for k, v in raw.items() if v is None]:
        del raw[key]
    with pytest.raises(ValueError, match="rule 1"):
        parse_rules([raw])


def test_manifest_3_second_rule_is_named_by_its_index():
    with pytest.raises(ValueError, match="rule 2"):
        parse_rules([_OK, {**_OK, "promote": "nope"}])


def test_manifest_3_publish_message_is_exact():
    with pytest.raises(ValueError, match='rule 1: `publish` must be true, false or "plan"'):
        parse_rules([{**_OK, "publish": "maybe"}])


def test_manifest_3_reason_is_stripped_and_source_defaults_to_build():
    (rule,) = parse_rules([{**_OK, "reason": "  because  "}])
    assert (rule.reason, rule.source, rule.publish, rule.docs, rule.index) == (
        "because",
        "build",
        None,
        False,
        1,
    )


def test_manifest_3_unknown_top_level_key_and_missing_file(tmp_path):
    (tmp_path / "hard-assets.toml").write_text('[other]\nx = 1\n')
    with pytest.raises(ValueError, match="other"):
        load_manifest(tmp_path)
    with pytest.raises(FileNotFoundError):
        load_manifest(tmp_path / "nowhere")


def test_manifest_3_invalid_toml_and_non_table_rules(tmp_path):
    (tmp_path / "hard-assets.toml").write_text("not = [valid")
    with pytest.raises(ValueError):
        load_manifest(tmp_path)
    (tmp_path / "hard-assets.toml").write_text("rule = [1, 2]\n")
    with pytest.raises(ValueError):
        load_manifest(tmp_path)
    (tmp_path / "hard-assets.toml").write_text("")
    assert load_manifest(tmp_path) == []


# --- Default-deny ----------------------------------------------------------------------------


def test_manifest_4_default_deny_and_untracked_decoys(tmp_path):
    root = _repo(tmp_path, _toml('["**"]|carry|'), ("a.txt",))
    (root / "data").mkdir()
    (root / "data" / "target.txt").write_text("decoy")
    (root / "scratch.tmp").write_text("decoy")
    report = check_assets(root)
    assert isinstance(report, AssetReport)
    assert report.findings == []
    assert not report.has_findings

    # Same tree, a manifest that does not cover the newly tracked file.
    root2 = _repo(
        tmp_path / "two", _toml('["hard-assets.toml", "README.md", "a.txt"]|carry|'), ("a.txt",)
    )
    (root2 / "data").mkdir()
    (root2 / "data" / "target.txt").write_text("decoy")
    (root2 / "scratch.tmp").write_text("decoy")
    assert check_assets(root2).findings == []
    (root2 / "new.py").write_text("x")
    git(root2, "add", "new.py")
    (finding,) = check_assets(root2).findings
    assert (finding.kind, finding.subject, finding.detail) == (
        "unclassified",
        "new.py",
        "no rule matched",
    )


# --- Stale -----------------------------------------------------------------------------------


def test_manifest_5_stale_unmatched_and_shadowed(tmp_path):
    root = _repo(
        tmp_path,
        _toml(
            '["**"]|carry|',
            '["a/**"]|archive|',  # wholly shadowed
            '["zzz/**"]|carry|',  # matches nothing
            '["zzz/**"]|drop|',  # drop: exempt
            '["zzz/**"]|exclude|',  # exclude: exempt
        ),
        ("a/b.txt",),
    )
    report = check_assets(root)
    assert [(f.kind, f.subject) for f in report.findings] == [("stale", "rule 2"), ("stale", "rule 3")]
    assert report.matches[2] == [] and report.matches[3] == []
    assert report.matches[4] == [] and report.matches[5] == []
    assert set(report.matches) == {1, 2, 3, 4, 5}
    assert "a/b.txt" in report.matches[1]


# --- Reproduced ------------------------------------------------------------------------------


def test_manifest_6_reproduced_parent_and_exclude(tmp_path):
    parent = _toml(
        '["modules/**"]|carry|source = "parent"', '["**"]|carry|source = "parent"'
    )
    root = _repo(tmp_path, parent, ("modules/a.py", "modules/b/c.py", "docs/d.md"))
    report = check_assets(root)
    assert [(f.kind, f.subject) for f in report.findings] == [
        ("reproduced", "modules/a.py"),
        ("reproduced", "modules/b/c.py"),
    ]
    assert all("rule 1 makes the parent win inside the reproduced half" == f.detail for f in report.findings)

    excl = _repo(tmp_path / "x", _toml('["modules/**"]|exclude|', '["**"]|carry|'), ("modules/a.py",))
    (finding,) = check_assets(excl).findings
    assert (finding.kind, finding.subject) == ("reproduced", "modules/a.py")
    assert finding.detail == "rule 1 excludes a path inside the reproduced half"

    outside = _repo(
        tmp_path / "y", _toml('["docs/**"]|exclude|', '["**"]|carry|source = "parent"'), ("docs/a.md",)
    )
    assert check_assets(outside).findings == []


# --- Git fails -------------------------------------------------------------------------------


def test_manifest_8_no_git_dir_is_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        tracked_paths(tmp_path)


def test_manifest_8_a_subdirectory_of_a_repository_is_no_root(tmp_path):
    root = init_repo(tmp_path / "r")
    (root / "sub").mkdir()
    with pytest.raises(FileNotFoundError):
        tracked_paths(root / "sub")


def test_manifest_8_git_ls_files_command_and_sorted_result(tmp_path, monkeypatch):
    root = init_repo(tmp_path / "r")
    seen = {}
    real = subprocess.run

    def spy(cmd, **kwargs):
        seen.update(cmd=cmd, **kwargs)
        return real(cmd, **kwargs)

    monkeypatch.setattr(assets.subprocess, "run", spy)
    (root / "b.txt").write_text("1")
    (root / "a.txt").write_text("1")
    git(root, "add", "-A")
    assert tracked_paths(root) == ["README.md", "a.txt", "b.txt"]
    assert seen["cmd"] == ["git", "ls-files", "-z"]
    assert seen["timeout"] == 60
    assert seen["stdin"] == subprocess.DEVNULL
    assert seen["cwd"] == root


def test_manifest_8_git_fails_nonzero_timeout_and_missing(tmp_path, monkeypatch):
    root = init_repo(tmp_path / "tree-abc")
    real = subprocess.run

    def nonzero(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 128, b"", b"fatal: broken")

    def timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 60)

    def missing(cmd, **kwargs):
        raise FileNotFoundError("git")

    for fake in (nonzero, timeout, missing):
        monkeypatch.setattr(assets.subprocess, "run", fake)
        with pytest.raises(RuntimeError, match="tree-abc") as info:
            tracked_paths(root)
        assert not isinstance(info.value, (subprocess.TimeoutExpired, FileNotFoundError))
    monkeypatch.setattr(assets.subprocess, "run", real)
    assert "README.md" in tracked_paths(root)


def test_manifest_8_no_git_on_path_is_runtime_error(tmp_path, monkeypatch):
    root = init_repo(tmp_path / "tree-nopath")
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    with pytest.raises(RuntimeError, match="tree-nopath"):
        tracked_paths(root)


# --- [satellite] -----------------------------------------------------------------------------


def test_manifest_9_satellite_table_loads_rules_and_other_tables_refused(tmp_path):
    (tmp_path / "hard-assets.toml").write_text(
        '[satellite]\nanything = ["goes", 1]\n\n[[rule]]\npaths = ["a"]\npromote = "carry"\nreason = "r"\n'
    )
    assert [r.paths for r in load_manifest(tmp_path)] == [["a"]]
    assert has_satellite_table(tmp_path) is True
    (tmp_path / "hard-assets.toml").write_text(
        '[satellite]\n[extra]\n[[rule]]\npaths = ["a"]\npromote = "carry"\nreason = "r"\n'
    )
    with pytest.raises(ValueError, match="extra"):
        load_manifest(tmp_path)
    with pytest.raises(ValueError):
        has_satellite_table(tmp_path)
    (tmp_path / "hard-assets.toml").write_text("")
    assert has_satellite_table(tmp_path) is False


def test_manifest_9_a_satellite_key_that_is_no_table_is_not_the_table(tmp_path):
    (tmp_path / "hard-assets.toml").write_text(
        'satellite = 3\n[[rule]]\npaths = ["a"]\npromote = "carry"\nreason = "r"\n'
    )
    assert has_satellite_table(tmp_path) is False


def test_manifest_9_publish_plan_is_case_sensitive():
    (rule,) = parse_rules([{**_OK, "publish": "plan"}])
    assert rule.publish == assets.PUBLISH_PLAN == "plan"
    with pytest.raises(ValueError, match="rule 1"):
        parse_rules([{**_OK, "publish": "Plan"}])


# --- The satellite profile -------------------------------------------------------------------

_SAT = '[satellite]\nx = 1\n\n'


def test_manifest_10_satellite_carry_parent_exempt_only_with_table(tmp_path):
    body = _toml(
        '["modules/keep.py"]|carry|source = "parent"', '["modules/**"]|drop|', '["**"]|carry|'
    )
    files = ("modules/keep.py", "modules/other.py", "docs/a.md")
    with_table = _repo(tmp_path / "w", _SAT + body, files)
    assert check_assets(with_table).findings == []
    without = _repo(tmp_path / "wo", body, files)
    assert [(f.kind, f.subject) for f in check_assets(without).findings] == [
        ("reproduced", "modules/keep.py")
    ]


def test_manifest_10_satellite_archive_parent_still_reproduced(tmp_path):
    body = _SAT + _toml('["modules/**"]|archive|source = "parent"', '["**"]|carry|')
    root = _repo(tmp_path, body, ("modules/a.py",))
    (finding,) = check_assets(root).findings
    assert finding.kind == "reproduced"
    assert finding.detail == "rule 1 makes the parent win inside the reproduced half"


def test_manifest_10_satellite_exclude_still_reproduced(tmp_path):
    body = _SAT + _toml('["modules/**"]|exclude|', '["**"]|carry|')
    (finding,) = check_assets(_repo(tmp_path, body, ("modules/a.py",))).findings
    assert finding.kind == "reproduced"
    assert finding.detail == "rule 1 excludes a path inside the reproduced half"


def test_manifest_10_satellite_stale_only_when_wholly_shadowed(tmp_path):
    body = _SAT + _toml(
        '["**"]|carry|',
        '["a/**"]|carry|',  # shadowed: stale
        '["zzz/**"]|carry|source = "parent"',  # unmatched: not stale
    )
    root = _repo(tmp_path, body, ("a/b.txt",))
    (finding,) = check_assets(root).findings
    assert (finding.kind, finding.subject) == ("stale", "rule 2")
    assert finding.detail == "every tracked path the rule matches is first matched by an earlier rule"
    # Without the table the unmatched rule is stale too.
    plain = _repo(tmp_path / "p", body.removeprefix(_SAT), ("a/b.txt",))
    assert [f.subject for f in check_assets(plain).findings] == ["rule 2", "rule 3"]


def test_manifest_10_satellite_shadowed_drop_and_exclude_are_silent(tmp_path):
    body = _SAT + _toml('["**"]|carry|', '["a/**"]|drop|', '["a/**"]|exclude|')
    assert check_assets(_repo(tmp_path, body, ("a/b.txt",))).findings == []


# --- docs ------------------------------------------------------------------------------------


def test_manifest_12_docs_true_needs_parent_and_publish_true():
    ok = {**_OK, "source": "parent", "publish": True, "docs": True}
    assert parse_rules([ok])[0].docs is True
    assert parse_rules([{**_OK}])[0].docs is False
    bad = [
        {**ok, "source": "build"},
        {**ok, "publish": False},
        {**ok, "publish": "plan"},
        {k: v for k, v in ok.items() if k != "publish"},
    ]
    for raw in bad:
        with pytest.raises(ValueError) as info:
            parse_rules([raw])
        assert 'rule 1' in str(info.value)
        assert '`docs = true` needs source = "parent" and publish = true' in str(info.value)
    with pytest.raises(ValueError, match="rule 1: `docs` must be true or false"):
        parse_rules([{**ok, "docs": "yes"}])
    assert "docs" in assets._RULE_KEYS


def test_constants_and_report_defaults():
    assert assets.MANIFEST_FILENAME == "hard-assets.toml"
    assert assets._PROMOTE_ACTIONS == ("carry", "archive", "drop", "exclude")
    assert assets._SOURCES == ("build", "parent")
    assert assets._REPRODUCED_PREFIXES == ("modules/",)
    assert assets._GIT_TIMEOUT == 60
    first, second = AssetReport(Path(".")), AssetReport(Path("."))
    first.findings.append(1)
    assert second.findings == [] and second.rules == [] and second.matches == {}
