"""The satellite manifest and the `promote satellite` engine, on real temporary git repositories.

No push, no suite, no container: every fixture is a satellite and a closed build of it, by value.
"""

import ast
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from delta_console import satellite
from delta_console.satellite import (
    BuildRecords,
    CarryFile,
    SatelliteManifest,
    SatellitePromotion,
    apply_promotion,
    apply_records,
    build_dir_of,
    build_owned,
    load_satellite_manifest,
    manifest_at,
    parse_satellite_manifest,
    plan_promotion,
    plan_records,
    plan_records_commit,
    plan_source,
    promotion_message,
    read_plan_source,
)
from tests.gitrepo import git, head, snapshot, status

BUILD = "b1"

RULES = """
[[rule]]
paths = [".ai/reports/builds/**"]
promote = "carry"
source = "parent"
publish = false
reason = "a build's records stay private"

[[rule]]
paths = ["README.md", "hard-assets.toml", "tests/test_parent_only.py", "scripts/**", ".ai/**", "docs/**"]
promote = "carry"
source = "parent"
publish = false
reason = "the repository's own"

[[rule]]
paths = ["pkg/**", "delta_console/**", "tests/test_*.py", "bin/**"]
promote = "drop"
source = "build"
publish = true
reason = "the build's"
"""

MANIFEST = '[satellite]\nthreshold = "v1"\n' + RULES

SAT_FILES = {
    "hard-assets.toml": MANIFEST,
    "README.md": "sat readme\n",
    "tests/test_parent_only.py": "parent\n",
    "pkg/replace.py": "old\n",
    "pkg/gone.py": "gone\n",
    "pkg/same.py": "same\n",
}

BUILD_FILES = {
    "README.md": "build readme\n",
    "scripts/build_only.sh": "echo build\n",
    "tests/test_parent_only.py": "build's own\n",
    "pkg/replace.py": "new\n",
    "pkg/same.py": "same\n",
    "pkg/added.py": "added\n",
    ".ai/foreman_state.json": "{}\n",
    ".claude/run1.jsonl": "{}\n",
}



def init_repo(path: Path, *, commit: bool = True) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.invalid")
    if commit:
        (path / "README.md").write_text("base\n")
        git(path, "add", "README.md")
        git(path, "commit", "-m", "initial commit")
    return path

def put(root: Path, rel: str, value) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or target.exists():
        target.unlink()
    if isinstance(value, tuple) and value[0] == "link":
        os.symlink(value[1], target)
    elif isinstance(value, tuple) and value[0] == "exec":
        target.write_text(value[1])
        target.chmod(0o755)
    elif isinstance(value, bytes):
        target.write_bytes(value)
    else:
        target.write_text(value)


def commit_all(root: Path, message: str) -> str:
    git(root, "add", "-A")
    git(root, "commit", "--allow-empty", "-m", message)
    return head(root)


def trailer_commit(root: Path, subject: str, trailer: str | None = None) -> str:
    args = ["commit", "--allow-empty", "-m", subject]
    if trailer:
        args += ["-m", trailer]
    git(root, *args)
    return head(root)


@dataclass
class World:
    fw: Path
    sat: Path
    bd: Path
    build: str
    source: str


def make_world(
    tmp_path: Path,
    *,
    build: str = BUILD,
    sat_files: dict | None = None,
    build_files: dict | None = None,
    plans: tuple = ("Alpha",),
    gates: dict | None = None,
    close: bool = True,
    source_root: bool = True,
    carried: list | None = None,
) -> World:
    fw = tmp_path / "fw"
    sat = init_repo(tmp_path / "sat", commit=False)
    for rel, value in {**SAT_FILES, **(sat_files or {})}.items():
        if value is not None:
            put(sat, rel, value)
    for stem, text in (gates or {}).items():
        put(sat, f".ai/reports/GATE_{stem}_{build}.md", text)
    source = commit_all(sat, "satellite base")
    if close:
        trailer_commit(sat, f"close {build}", f"Close-Packet: {build}")

    bd = init_repo(fw / "data" / build, commit=False)
    for rel, value in {**BUILD_FILES, **(build_files or {})}.items():
        if value is not None:
            put(bd, rel, value)
    if source_root:
        put(bd, ".ai/source_root", str(sat))
    commit_all(bd, "build work")
    if carried:
        lines = [
            f"{git(bd, 'hash-object', rel).stdout.strip()}  {rel}\n" for rel in carried
        ]
        put(bd, ".ai/carried", "".join(lines))
        commit_all(bd, "carried")
    for stem in plans:
        trailer_commit(bd, f"plan: {stem}", f"Source-Commit: {source}")
    return World(fw=fw, sat=sat, bd=bd, build=build, source=source)


def plan(w: World) -> SatellitePromotion:
    return plan_promotion(w.fw, w.build, w.sat)


def refused(w: World, text: str) -> str:
    before = snapshot(w.sat)
    with pytest.raises(ValueError) as caught:
        plan(w)
    assert text in str(caught.value)
    assert snapshot(w.sat) == before
    return str(caught.value)


def status_all(repo: Path) -> str:
    raw = git(repo, "status", "--porcelain", "-z", "--untracked-files=all").stdout
    return "".join(f"{entry}\n" for entry in raw.split("\0") if entry)


def tree_paths(repo: Path, rev: str = "HEAD") -> list[str]:
    return git(repo, "ls-tree", "-r", "--name-only", rev).stdout.split()


def contract(owned: list[str], consumed: list[str] | None = None) -> str:
    fence = "```"
    text = "## 8.1 Owned\n\n" + fence + "\n" + "".join(f"{p}\n" for p in owned) + fence + "\n"
    if consumed is not None:
        text += "\n## 8.2 Consumed\n\n" + fence + "\n" + "".join(f"{c}\n" for c in consumed) + fence + "\n"
    return text


ALPHA = contract(["delta_console/a.py", "tests/test_a.py"])
BETA = contract(["delta_console/b.py"])


def layout_world(tmp_path: Path, *, beta=BETA, build_extra=None, plans=("Alpha",)) -> World:
    return make_world(
        tmp_path,
        sat_files={
            ".ai/_directives/Alpha.contract.md": ALPHA,
            ".ai/_directives/Beta.contract.md": beta,
        },
        build_files={
            "delta_console/a.py": "def f():\n    return 1\n",
            "tests/test_a.py": "x = 1\n",
            "delta_console/b.py": "y = 1\n",
            "tests/test_parent_only.py": None,
            **(build_extra or {}),
        },
        plans=plans,
    )


# --- The module ------------------------------------------------------------------------------


def test_module_is_rich_free():
    tree = ast.parse(Path(satellite.__file__).read_text(encoding="utf-8"))
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names.append(node.module or "")
    assert not [n for n in names if n == "rich" or n.startswith("rich.")]


def test_constants():
    assert satellite.SATELLITE_TABLE == "satellite"
    assert satellite.RECORDS_DIR == ".ai/reports/builds"
    assert satellite.PROMOTED_BUILD_TRAILER == "Promoted-Build"
    assert satellite.PLAN_SOURCE_TRAILER == "Plan-Source"


# --- 1: the manifest -------------------------------------------------------------------------


def test_1_manifest_defaults(tmp_path):
    m = parse_satellite_manifest(MANIFEST)
    assert (m.branch, m.release, m.claims) == ("main", "release", ("README.md",))
    assert (m.published_branch, m.name, m.license, m.release_remote) == ("release", "", "", "")
    assert [r.index for r in m.rules] == [1, 2, 3]


def test_1_manifest_keeps_named_values():
    m = parse_satellite_manifest(
        '[satellite]\nthreshold = "v1"\nbranch = "trunk"\nrelease = "stable"\n'
        'claims = ["a.md", "docs/b.md"]\nrelease_remote = "origin"\n' + RULES
    )
    assert (m.branch, m.release, m.claims, m.release_remote) == (
        "trunk", "stable", ("a.md", "docs/b.md"), "origin",
    )
    assert isinstance(m.claims, tuple)


def test_1_release_stable_without_published_branch_gives_stable():
    m = parse_satellite_manifest('[satellite]\nthreshold = "v"\nrelease = "stable"\n' + RULES)
    assert m.published_branch == "stable"


def test_1_published_branch_is_kept_when_named():
    m = parse_satellite_manifest('[satellite]\nthreshold = "v"\npublished_branch = "pub"\n' + RULES)
    assert m.published_branch == "pub"


def test_1_constructor_defaults():
    m = SatelliteManifest([], "t")
    assert (m.published_branch, m.claims, m.license, m.release_remote) == ("release", ("README.md",), "", "")
    assert SatelliteManifest([], "t", claims=["x"]).claims == ("x",)


def _rule(**kw) -> str:
    fields = {"paths": '["x/**"]', "promote": '"drop"', "source": '"build"', "publish": "true", "reason": '"r"'}
    fields.update(kw)
    return "[[rule]]\n" + "".join(f"{k} = {v}\n" for k, v in fields.items() if v is not None)


HEAD_TABLE = '[satellite]\nthreshold = "v1"\n'

REFUSALS = {
    "invalid-toml": ("[satellite\n", "TOML"),
    "unknown-top-level": (HEAD_TABLE + "[other]\na = 1\n", "other"),
    "no-satellite-table": (_rule(), "not a satellite's manifest"),
    "no-threshold": ("[satellite]\n" + _rule(), "threshold"),
    "blank-threshold": ('[satellite]\nthreshold = " "\n' + _rule(), "threshold"),
    "unknown-key": (HEAD_TABLE + "color = 1\n" + _rule(), "color"),
    "branch-equals-release": (HEAD_TABLE + 'branch = "x"\nrelease = "x"\n' + _rule(), "branch"),
    "blank-branch": (HEAD_TABLE + 'branch = " "\n' + _rule(), "branch"),
    "blank-release": (HEAD_TABLE + 'release = ""\n' + _rule(), "release"),
    "claims-string": (HEAD_TABLE + 'claims = "README.md"\n' + _rule(), "claims"),
    "claims-empty": (HEAD_TABLE + "claims = []\n" + _rule(), "claims"),
    "claims-absolute": (HEAD_TABLE + 'claims = ["/etc/x"]\n' + _rule(), "claims"),
    "claims-traversal": (HEAD_TABLE + 'claims = ["a/../b"]\n' + _rule(), "claims"),
    "claims-blank-item": (HEAD_TABLE + 'claims = [" "]\n' + _rule(), "claims"),
    "blank-published-branch": (HEAD_TABLE + 'published_branch = " "\n' + _rule(), "published_branch"),
    "blank-release-remote": (HEAD_TABLE + 'release_remote = ""\n' + _rule(), "[satellite] release_remote must be a non-blank string"),
    "rule-without-publish": (HEAD_TABLE + _rule(publish=None), "rule 1: a satellite rule must state publish"),
    "archive": (HEAD_TABLE + _rule(promote='"archive"'), "rule 1"),
    "exclude": (HEAD_TABLE + _rule(promote='"exclude"'), "rule 1"),
    "drop-with-parent-source": (HEAD_TABLE + _rule(source='"parent"'), "rule 1"),
    "carry-with-default-source": (HEAD_TABLE + _rule(promote='"carry"', source=None), "rule 1"),
    "second-rule-is-numbered": (HEAD_TABLE + _rule() + _rule(publish=None), "rule 2"),
}


@pytest.mark.parametrize("text, needle", REFUSALS.values(), ids=REFUSALS.keys())
def test_1_manifest_refusal(text, needle):
    with pytest.raises(ValueError) as caught:
        parse_satellite_manifest(text)
    assert needle in str(caught.value)


def test_1_publish_may_be_plan():
    m = parse_satellite_manifest(HEAD_TABLE + _rule(publish='"plan"'))
    assert m.rules[0].publish == "plan"


def test_build_owned():
    m = parse_satellite_manifest(MANIFEST)
    assert build_owned(m.rules[2]) is True
    assert build_owned(m.rules[1]) is False
    assert build_owned(None) is False


def test_47_name():
    assert parse_satellite_manifest('[satellite]\nthreshold = "v"\nname = "directive-loop"\n' + RULES).name == "directive-loop"
    assert parse_satellite_manifest(MANIFEST).name == ""
    with pytest.raises(ValueError, match="name"):
        parse_satellite_manifest('[satellite]\nthreshold = "v"\nname = " "\n' + RULES)


def test_77_license():
    assert parse_satellite_manifest('[satellite]\nthreshold = "v"\nlicense = "Apache-2.0"\n' + RULES).license == "Apache-2.0"
    assert parse_satellite_manifest(MANIFEST).license == ""
    with pytest.raises(ValueError) as caught:
        parse_satellite_manifest('[satellite]\nthreshold = "v"\nlicense = " "\n' + RULES)
    assert "[satellite] license must be a non-blank string" in str(caught.value)


def test_57_manifest_at_without_a_manifest(tmp_path):
    repo = init_repo(tmp_path / "r")
    with pytest.raises(FileNotFoundError, match="no hard-assets.toml at"):
        manifest_at(repo, head(repo))


def test_57_manifest_at_reads_the_commit_not_the_tree(tmp_path):
    repo = init_repo(tmp_path / "r")
    put(repo, "hard-assets.toml", MANIFEST)
    first = commit_all(repo, "m")
    put(repo, "hard-assets.toml", MANIFEST.replace("v1", "v2"))
    assert manifest_at(repo, first).threshold == "v1"


def test_66_load_reads_the_working_tree_not_head(tmp_path):
    w = make_world(tmp_path)
    assert load_satellite_manifest(w.sat).threshold == "v1"
    (w.sat / "hard-assets.toml").unlink()
    with pytest.raises(FileNotFoundError):
        load_satellite_manifest(w.sat)
    with pytest.raises(FileNotFoundError):
        plan(w)


# --- 62: refusal 1 ---------------------------------------------------------------------------


def test_62_no_build_directory(tmp_path):
    w = make_world(tmp_path)
    with pytest.raises(ValueError) as caught:
        plan_promotion(w.fw, "ghost", w.sat)
    assert str(caught.value) == f"no build ghost under {w.fw}/data/"


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "../b1"])
def test_8_refusal_1_a_path_given_for_a_name(tmp_path, name):
    w = make_world(tmp_path)
    before = snapshot(w.sat)
    with pytest.raises(ValueError):
        build_dir_of(w.fw, name)
    with pytest.raises(ValueError):
        plan_promotion(w.fw, name, w.sat)
    assert snapshot(w.sat) == before


def test_build_dir_of_a_file_is_not_a_build(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "f").write_text("x")
    with pytest.raises(ValueError, match="no build f under"):
        build_dir_of(tmp_path, "f")
    assert build_dir_of(make_world(tmp_path / "w").fw, BUILD).name == BUILD


# --- 2 to 8: the carry -----------------------------------------------------------------------


def test_3_a_promotion_carries_build_owned_paths_only(tmp_path):
    w = make_world(tmp_path)
    put(w.sat, "scripts/loose a.sh", "mine\n")
    close = head(w.sat)
    p = plan(w)
    assert [c.path for c in p.added] == ["pkg/added.py"]
    assert [c.path for c in p.replaced] == ["pkg/replace.py"]
    assert p.deleted == ["pkg/gone.py"]
    assert p.unchanged == ["pkg/same.py"]
    assert p.untracked == ["scripts/loose a.sh"]
    sha = apply_promotion(p)
    assert head(w.sat) == sha
    assert git(w.sat, "rev-parse", "HEAD^").stdout.strip() == close
    assert (w.sat / "pkg/replace.py").read_text() == "new\n"
    assert (w.sat / "pkg/added.py").read_text() == "added\n"
    assert not (w.sat / "pkg/gone.py").exists()
    assert (w.sat / "README.md").read_text() == "sat readme\n"
    assert (w.sat / "tests/test_parent_only.py").read_text() == "parent\n"
    assert not (w.sat / "scripts/build_only.sh").exists()
    assert not (w.sat / ".claude").exists()
    assert not (w.sat / ".ai/foreman_state.json").exists()
    assert status_all(w.sat) == "?? scripts/loose a.sh\n"
    assert "scripts/loose a.sh" not in tree_paths(w.sat)
    assert (w.sat / "scripts/loose a.sh").read_text() == "mine\n"


def test_3_a_build_path_that_reads_as_a_glob_is_carried(tmp_path):
    w = make_world(tmp_path, build_files={"pkg/[ab]x.py": "glob\n"})
    put(w.sat, "pkg/ax.py", "untracked repository copy\n")
    # pkg/ax.py is build-owned, so an untracked one is refused; a repository-owned twin is the case
    put(w.sat, "docs/[ab]x.md", "x\n")
    (w.sat / "pkg/ax.py").unlink()
    p = plan(w)
    apply_promotion(p)
    assert "pkg/[ab]x.py" in tree_paths(w.sat)
    assert status_all(w.sat) == "?? docs/[ab]x.md\n"


def test_3_a_glob_named_build_path_stages_no_neighbour(tmp_path):
    w = make_world(tmp_path, sat_files={"docs/ax.md": "x\n"}, build_files={"docs/[ab]x.md": "g\n"})
    put(w.sat, "docs/bx.md", "untracked\n")
    p = plan(w)
    apply_promotion(p)
    assert "docs/bx.md" not in tree_paths(w.sat)
    assert status_all(w.sat) == "?? docs/bx.md\n"


def test_4_the_message_is_the_template(tmp_path):
    w = make_world(tmp_path, gates={"Alpha": "**Overall Result:** PASS\n"})
    p = plan(w)
    apply_promotion(p)
    body = git(w.sat, "log", "-1", "--format=%B").stdout
    build_head = head(w.bd)
    close = git(w.sat, "rev-parse", "HEAD^").stdout.strip()
    assert body.rstrip("\n").split("\n") == [
        f"promote: {BUILD}'s build-owned paths",
        "",
        f"Build: {BUILD}, HEAD {build_head}.",
        f"Planned from: Alpha {w.source}.",
        f"Gates: GATE_Alpha_{BUILD}.md PASS.",
        f"Close packet: {close}.",
        "Threshold: v1.",
        "Carried: 1 added, 1 replaced, 1 deleted, 1 unchanged.",
        "Records: none.",
        "",
        f"Plan-Source: {w.source}",
        f"Promoted-Build: {BUILD}",
    ]
    fmt = "%(trailers:key={},valueonly)"
    assert git(w.sat, "log", "-1", "--format=" + fmt.format("Promoted-Build")).stdout.strip() == BUILD
    assert git(w.sat, "log", "-1", "--format=" + fmt.format("Plan-Source")).stdout.strip() == w.source


def test_4_a_plan_commit_without_a_trailer_reads_not_recorded(tmp_path):
    w = make_world(tmp_path, plans=())
    trailer_commit(w.bd, "plan: Alpha")
    p = plan(w)
    assert p.planned_from == [("Alpha", None)]
    assert p.plan_source is None
    assert "Planned from: Alpha not recorded." in p.message()
    assert "Plan-Source" not in p.message()
    assert p.plan_source_why == "Alpha records no Source-Commit"


def test_4_promotion_message_with_nothing_recorded():
    text = promotion_message("b", "h" * 40, [], [], "c" * 40, "v1", "0 added", None)
    lines = text.split("\n")
    assert "Planned from: not recorded" in lines
    assert "Gates: none recorded" in lines
    assert not any(line.startswith("Records:") for line in lines)
    assert lines[-3:] == ["", "Promoted-Build: b", ""]
    assert "Plan-Source" not in text
    with_records = promotion_message("b", "h", [], [], "c", "v1", "s", "S", records="none")
    assert "Records: none." in with_records.split("\n")
    assert with_records.rstrip("\n").endswith("Plan-Source: S\nPromoted-Build: b")


def test_4_an_accepted_fail_reads_accepted_by_the_operator(tmp_path):
    report = "**Overall Result:** FAIL\n**Accepted by the Operator:** known flake\n"
    w = make_world(tmp_path, gates={"Alpha": report})
    assert plan(w).gates == [(f"GATE_Alpha_{BUILD}.md", "FAIL (accepted by the Operator: known flake)")]


def test_46_gates_sorted_by_report_name_not_plan_order(tmp_path):
    ok = "**Overall Result:** PASS\n"
    w = make_world(tmp_path, plans=("Beta", "Alpha"), gates={"Alpha": ok, "Beta": ok})
    p = plan(w)
    assert p.gates == [(f"GATE_Alpha_{BUILD}.md", "PASS"), (f"GATE_Beta_{BUILD}.md", "PASS")]
    assert f"Gates: GATE_Alpha_{BUILD}.md PASS; GATE_Beta_{BUILD}.md PASS." in p.message()
    assert [stem for stem, _ in p.planned_from] == ["Beta", "Alpha"]


def test_53_unaccepted_fail_reads_plain_fail(tmp_path):
    w = make_world(tmp_path, gates={"Alpha": "**Overall Result:** FAIL\n"})
    p = plan(w)
    assert p.gates == [(f"GATE_Alpha_{BUILD}.md", "FAIL")]
    assert f"Gates: GATE_Alpha_{BUILD}.md FAIL." in p.message().split("\n")


def test_5_executable_bit_and_link_travel(tmp_path):
    w = make_world(
        tmp_path,
        sat_files={"pkg/mode.sh": "same\n"},
        build_files={
            "bin/run.sh": ("exec", "#!/bin/sh\n"),
            "bin/link": ("link", "run.sh"),
            "pkg/mode.sh": ("exec", "same\n"),
        },
    )
    p = plan(w)
    assert {c.path for c in p.added} == {"pkg/added.py", "bin/run.sh", "bin/link"}
    assert {c.path for c in p.replaced} == {"pkg/mode.sh", "pkg/replace.py"}
    apply_promotion(p)
    modes = git(w.sat, "ls-files", "-s", "bin", "pkg/mode.sh").stdout
    assert (w.sat / "bin/link").is_symlink() and os.readlink(w.sat / "bin/link") == "run.sh"
    assert os.access(w.sat / "bin/run.sh", os.X_OK)
    index = {line.split("\t")[1]: line.split()[0] for line in modes.strip().split("\n")}
    assert index == {"bin/link": "120000", "bin/run.sh": "100755", "pkg/mode.sh": "100755"}
    assert status(w.sat) == ""


def test_56a_executable_in_repository_not_in_build_is_replaced(tmp_path):
    w = make_world(
        tmp_path,
        sat_files={"pkg/x.sh": ("exec", "same\n")},
        build_files={"pkg/x.sh": "same\n"},
    )
    p = plan(w)
    assert "pkg/x.sh" in [c.path for c in p.replaced]
    apply_promotion(p)
    assert git(w.sat, "ls-files", "-s", "pkg/x.sh").stdout.split()[0] == "100644"


def test_56b_mode_and_link_replace_each_way(tmp_path):
    w = make_world(
        tmp_path,
        sat_files={"pkg/t": "t", "pkg/l": ("link", "t"), "pkg/t2": "t"},
        build_files={"pkg/t": ("link", "t"), "pkg/l": "t", "pkg/t2": "t", "pkg/same_link": ("link", "q")},
    )
    p = plan(w)
    assert {c.path for c in p.replaced} == {"pkg/t", "pkg/l", "pkg/replace.py"}
    assert "pkg/t2" in p.unchanged
    apply_promotion(p)
    assert (w.sat / "pkg/t").is_symlink()
    assert not (w.sat / "pkg/l").is_symlink() and (w.sat / "pkg/l").read_text() == "t"
    assert status(w.sat) == ""


def test_56_a_link_equals_a_link_with_the_same_target_only(tmp_path):
    w = make_world(
        tmp_path,
        sat_files={"pkg/a": ("link", "t"), "pkg/b": ("link", "t")},
        build_files={"pkg/a": ("link", "t"), "pkg/b": ("link", "other")},
    )
    p = plan(w)
    assert "pkg/a" in p.unchanged
    assert "pkg/b" in [c.path for c in p.replaced]


def test_6_a_run_log_no_rule_classifies_is_neither_refused_nor_carried(tmp_path):
    w = make_world(tmp_path)
    assert ".claude/run1.jsonl" in git(w.bd, "ls-files").stdout
    p = plan(w)
    carried = {c.path for c in [*p.added, *p.replaced]} | set(p.deleted) | set(p.unchanged)
    assert not [path for path in carried if path.startswith(".claude")]


def test_7_an_identical_build_still_commits_with_the_trailer(tmp_path):
    w = make_world(
        tmp_path,
        sat_files={"pkg/replace.py": "new\n", "pkg/added.py": "added\n", "pkg/gone.py": None},
        build_files={},
    )
    put(w.sat, "scripts/loose.sh", "x\n")
    p = plan(w)
    assert (p.added, p.replaced, p.deleted) == ([], [], [])
    sha = apply_promotion(p)
    assert git(w.sat, "log", "-1", "--format=%(trailers:key=Promoted-Build,valueonly)").stdout.strip() == BUILD
    assert head(w.sat) == sha
    assert status_all(w.sat) == "?? scripts/loose.sh\n"
    assert "scripts/loose.sh" not in tree_paths(w.sat)


def test_55_deleted_paths_leave_no_empty_directory(tmp_path):
    w = make_world(tmp_path, sat_files={"pkg/sub/deep/only.py": "x\n"})
    p = plan(w)
    assert "pkg/sub/deep/only.py" in p.deleted
    apply_promotion(p)
    assert not (w.sat / "pkg/sub").exists()
    assert (w.sat / "pkg").is_dir()


def test_65_untracked_scratch_in_the_build_does_not_refuse(tmp_path):
    w = make_world(tmp_path)
    put(w.bd, "scratch.txt", "x\n")
    assert plan(w).build == BUILD


def test_63_staging_is_one_literal_add_then_the_commit(tmp_path, monkeypatch):
    w = make_world(tmp_path, build_files={"pkg/[ab]x.py": "g\n"})
    p = plan(w)
    calls = []
    real = subprocess.run

    def spy(argv, *args, **kwargs):
        calls.append((list(argv), kwargs.get("input")))
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(satellite.subprocess, "run", spy)
    apply_promotion(p)
    wanted = [c for c in calls if c[0][1] in ("add", "commit")]
    assert [c[0] for c in wanted] == [
        ["git", "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"],
        ["git", "commit", "--allow-empty", "-F", "-"],
    ]
    pathspecs = wanted[0][1].split(b"\0")
    assert b":(literal)pkg/[ab]x.py" in pathspecs
    assert all(spec.startswith(b":(literal)") for spec in pathspecs)


def test_7_with_no_touched_path_there_is_no_git_add(tmp_path, monkeypatch):
    w = make_world(tmp_path, sat_files={"pkg/replace.py": "new\n", "pkg/gone.py": None})
    p = plan(w)
    p.added, p.replaced, p.deleted = [], [], []
    p.records = BuildRecords(BUILD, w.sat, f"{satellite.RECORDS_DIR}/{BUILD}")
    calls = []
    real = subprocess.run
    monkeypatch.setattr(
        satellite.subprocess, "run", lambda argv, *a, **k: (calls.append(list(argv)), real(argv, *a, **k))[1]
    )
    apply_promotion(p)
    assert not [c for c in calls if c[1] == "add"]
    assert [c for c in calls if c[1] == "commit"]


def test_10_apply_promotion_works_with_the_build_deleted(tmp_path):
    w = make_world(tmp_path)
    p = plan(w)
    shutil.rmtree(w.bd)
    apply_promotion(p)
    assert (w.sat / "pkg/replace.py").read_text() == "new\n"
    assert status(w.sat) == ""


# --- 8 and 50 to 52: the refusals ------------------------------------------------------------


def test_8_no_source_record(tmp_path):
    refused(make_world(tmp_path, source_root=False), "not a satellite build")


def test_8_another_source(tmp_path):
    w = make_world(tmp_path)
    other = tmp_path / "elsewhere"
    other.mkdir()
    put(w.bd, ".ai/source_root", str(other))
    commit_all(w.bd, "retarget")
    refused(w, f"was built from {other}")


def test_8_no_close_packet(tmp_path):
    refused(make_world(tmp_path, close=False), f"no Close-Packet: {BUILD} commit")


def test_8_a_superseded_build(tmp_path):
    w = make_world(tmp_path)
    trailer_commit(w.sat, "supersede", f"Close-Packet: {BUILD}\nSuperseded-By: b2")
    message = refused(w, "b2")
    assert BUILD in message


def test_8_another_branch(tmp_path):
    w = make_world(tmp_path)
    git(w.sat, "checkout", "-q", "-b", "feature")
    refused(w, "is on feature, not its working branch main")


def test_8_a_modified_tracked_file(tmp_path):
    w = make_world(tmp_path)
    put(w.sat, "README.md", "edited\n")
    refused(w, "is not clean:  M README.md")


def test_8_a_staged_new_file_under_a_repository_owned_path(tmp_path):
    w = make_world(tmp_path)
    put(w.sat, "scripts/new.sh", "x\n")
    git(w.sat, "add", "scripts/new.sh")
    refused(w, "is not clean: A  scripts/new.sh")


def test_8_an_untracked_file_under_a_build_owned_path(tmp_path):
    w = make_world(tmp_path)
    put(w.sat, "pkg/fresh.py", "x\n")
    refused(w, "is not clean: untracked under build-owned paths: pkg/fresh.py")


def test_8_an_untracked_file_no_rule_classifies(tmp_path):
    w = make_world(tmp_path)
    put(w.sat, "stray.txt", "x\n")
    refused(w, "is not clean: untracked, and no rule of hard-assets.toml classifies: stray.txt")


def test_8_refusal_4_lists_join_with_comma_space(tmp_path):
    w = make_world(tmp_path)
    put(w.sat, "README.md", "edited\n")
    put(w.sat, "hard-assets.toml", MANIFEST + "# edit\n")
    refused(w, "is not clean:  M README.md,  M hard-assets.toml")
    git(w.sat, "checkout", "--", "README.md", "hard-assets.toml")
    put(w.sat, "delta_console/loose_a.py", "x\n")
    put(w.sat, "delta_console/loose_b.py", "x\n")
    refused(w, "delta_console/loose_a.py, delta_console/loose_b.py")
    shutil.rmtree(w.sat / "delta_console")
    put(w.sat, "stray-a.txt", "x\n")
    put(w.sat, "stray-b.txt", "x\n")
    refused(w, "stray-a.txt, stray-b.txt")


def test_50_status_columns(tmp_path):
    w = make_world(tmp_path)
    put(w.sat, "README.md", "edited\n")
    refused(w, "is not clean:  M README.md")
    git(w.sat, "add", "README.md")
    message = refused(w, "is not clean: M  README.md")
    assert "is not clean:  M" not in message


def test_8_a_dirty_build(tmp_path):
    w = make_world(tmp_path)
    put(w.bd, "pkg/replace.py", "dirty\n")
    refused(w, "uncommitted")


def test_8_an_unclassified_path_in_the_build(tmp_path):
    w = make_world(tmp_path, build_files={"loose.txt": "x\n"})
    refused(w, "loose.txt (build)")


def test_8_an_unclassified_path_in_the_repository(tmp_path):
    w = make_world(tmp_path, sat_files={"loose.txt": "x\n"})
    refused(w, "loose.txt (repository)")


def test_51_refusal_5_counts_only_this_build(tmp_path):
    w = make_world(tmp_path, close=False)
    trailer_commit(w.sat, "close other", "Close-Packet: other")
    refused(w, f"no Close-Packet: {BUILD} commit")


def test_64_the_newest_close_packet_wins_over_a_superseded_older_one(tmp_path):
    w = make_world(tmp_path)
    trailer_commit(w.sat, "supersede", f"Close-Packet: {BUILD}\nSuperseded-By: b2")
    git(w.sat, "commit", "--allow-empty", "-m", "close again", "-m", f"Close-Packet: {BUILD}")
    newer = head(w.sat)
    p = plan(w)
    assert p.close_packet == newer


def test_52a_another_branch_wins_over_no_close_packet(tmp_path):
    w = make_world(tmp_path, close=False)
    git(w.sat, "checkout", "-q", "-b", "feature")
    message = refused(w, "is on feature, not its working branch main")
    assert "Close-Packet" not in message


def test_52b_the_manifests_branch_is_the_working_branch(tmp_path):
    w = make_world(tmp_path, sat_files={"hard-assets.toml": MANIFEST.replace('threshold = "v1"', 'threshold = "v1"\nbranch = "trunk"')})
    refused(w, "is on main, not its working branch trunk")


def test_52c_no_close_packet_wins_over_classification(tmp_path):
    w = make_world(tmp_path, close=False, build_files={"loose.txt": "x\n"})
    message = refused(w, f"no Close-Packet: {BUILD} commit")
    assert "classifies" not in message


# --- 35, 42: the plan source -----------------------------------------------------------------


def _side_commit(w: World) -> str:
    git(w.sat, "checkout", "-q", "-b", "side")
    sha = trailer_commit(w.sat, "off the branch")
    git(w.sat, "checkout", "-q", "main")
    return sha


def test_35_a_hand_edit_off_the_working_branch(tmp_path):
    w = make_world(tmp_path)
    side = _side_commit(w)
    edit = trailer_commit(w.bd, "plan: edit the Alpha rows", f"Source-Commit: {side}")
    refused(
        w,
        f"the plan commit {edit[:12]} records Source-Commit: {side}, which is not an ancestor of {w.sat}'s HEAD",
    )


def test_35_a_synthesis_commit_off_the_working_branch(tmp_path):
    w = make_world(tmp_path, plans=())
    side = _side_commit(w)
    trailer_commit(w.bd, "plan: Alpha", f"Source-Commit: {side}")
    refused(w, f"the plan commit Alpha records Source-Commit: {side}, which is not an ancestor of {w.sat}'s HEAD")


def test_42_the_plan_source_is_read_from_the_builds_log_alone(tmp_path):
    w = make_world(tmp_path)
    later = trailer_commit(w.sat, "plan: edit the Alpha rows", f"Source-Commit: {head(w.sat)}")
    assert later != w.source
    assert read_plan_source(w.sat, w.bd) == (w.source, "")
    p = plan(w)
    assert p.plan_source == w.source
    assert f"Plan-Source: {w.source}" in p.message()
    assert f"Plan-Source: {later}" not in p.message()


def test_hand_edits_move_the_plan_source_in_turn(tmp_path):
    w = make_world(tmp_path)
    second = trailer_commit(w.sat, "more work")
    third = trailer_commit(w.sat, "yet more")
    trailer_commit(w.bd, "plan: Release, b1 plan review rows R1-R10", f"Source-Commit: {second}")
    trailer_commit(w.bd, "plan: edit again", f"Source-Commit: {third}")
    assert read_plan_source(w.sat, w.bd) == (third, "")


def test_hand_edit_that_does_not_descend_gives_no_plan_source(tmp_path):
    w = make_world(tmp_path)
    second = trailer_commit(w.sat, "more work")
    edit = trailer_commit(w.bd, "plan: edit one", f"Source-Commit: {second}")
    git(w.sat, "checkout", "-q", "-b", "alt", w.source)
    alt = trailer_commit(w.sat, "alt")
    git(w.sat, "checkout", "-q", "main")
    git(w.sat, "merge", "-q", "--no-edit", "alt")
    trailer_commit(w.bd, "plan: edit two", f"Source-Commit: {alt}")
    source, why = read_plan_source(w.sat, w.bd)
    assert source is None
    assert f"does not descend from {second[:12]}" in why
    assert edit[:12] in why or "the hand-edit" in why


def test_plan_source_reasons():
    assert plan_source([]) == (None, "the build has no plan: commit")
    assert plan_source([("A", None), ("B", "x" * 40)]) == (None, "A records no Source-Commit")
    source, why = plan_source([("A", "a" * 40), ("B", "b" * 40)])
    assert source is None and why.startswith("the plan commits read different commits (")
    assert plan_source([("A", "s"), ("B", "s")]) == ("s", "")
    assert plan_source([("A", "s")], [("c1", "t")], lambda a, b: (a, b) == ("s", "t")) == ("t", "")
    assert plan_source([("A", "s")], [("c1", "t")], lambda a, b: False)[0] is None


def test_two_differing_synthesis_commits_give_no_plan_source(tmp_path):
    w = make_world(tmp_path, plans=("Alpha",))
    other = trailer_commit(w.sat, "later")
    trailer_commit(w.bd, "plan: Beta", f"Source-Commit: {other}")
    p = plan(w)
    assert p.plan_source is None
    assert p.plan_source_why.startswith("the plan commits read different commits")
    assert "Plan-Source" not in p.message()


# --- 39: refusal 9 ---------------------------------------------------------------------------


def test_39a_an_unowned_file_is_refused(tmp_path):
    w = layout_world(tmp_path, build_extra={"delta_console/c.py": "z = 1\n"})
    refused(w, "delta_console/c.py")


IMPORT_A = {"delta_console/b.py": "from delta_console.a import f\n"}


def test_39b_an_unlisted_import_is_refused(tmp_path):
    w = layout_world(tmp_path, build_extra=IMPORT_A)
    message = refused(w, "delta_console/b.py")
    assert "delta_console.a" in message and "f" in message


def test_39c_a_listed_import_promotes(tmp_path):
    beta = contract(["delta_console/b.py"], ["from delta_console.a import f"])
    w = layout_world(tmp_path, beta=beta, build_extra=IMPORT_A)
    assert plan(w).build == BUILD


def test_39d_the_layout_is_read_at_the_plan_source(tmp_path):
    w = layout_world(tmp_path, build_extra=IMPORT_A)
    put(w.sat, ".ai/_directives/Beta.contract.md", contract(["delta_console/b.py"], ["from delta_console.a import f"]))
    commit_all(w.sat, "list the import after the plan source")
    refused(w, "delta_console/b.py")


def test_39e_directives_with_no_owned_block_check_nothing(tmp_path):
    w = make_world(
        tmp_path,
        sat_files={".ai/_directives/Alpha.contract.md": "# Alpha\n\nno layout here\n"},
        build_files={"delta_console/c.py": "z = 1\n"},
    )
    assert plan(w).build == BUILD


def test_39f_findings_are_capped_at_eight(tmp_path):
    extra = {f"delta_console/x{i}.py": "z = 1\n" for i in range(10)}
    w = layout_world(tmp_path, build_extra=extra)
    message = refused(w, "the layout check fails")
    findings = "; ".join(f"delta_console/x{i}.py: no directive's §8.1 owns it" for i in range(8))
    assert message == (
        f"the layout check fails for {BUILD} against the directives at {w.source[:12]} "
        f"(10 finding(s)): {findings}; … 2 more"
    )
    assert "x8.py" not in message and "x9.py" not in message


def test_39g_with_no_plan_source_the_layout_is_read_at_head(tmp_path):
    w = make_world(
        tmp_path,
        plans=(),
        sat_files={".ai/_directives/Alpha.contract.md": ALPHA, ".ai/_directives/Beta.contract.md": BETA},
        build_files={"delta_console/a.py": "x = 1\n", "delta_console/b.py": "x = 1\n", "delta_console/c.py": "x = 1\n", "tests/test_a.py": "x = 1\n", "tests/test_parent_only.py": None},
    )
    message = refused(w, f"against the directives at {head(w.sat)[:12]}")
    assert "delta_console/c.py" in message


# --- 40, 54: refusal 10 ----------------------------------------------------------------------


CARRIED_FILES = {"pkg/c1.py": "one\n", "pkg/c2.py": "two\n"}


def test_40a_an_edited_carried_file_is_refused(tmp_path):
    w = make_world(tmp_path, build_files=CARRIED_FILES, carried=["pkg/c1.py", "pkg/c2.py"])
    put(w.bd, "pkg/c1.py", "edited\n")
    commit_all(w.bd, "edit after the seed")
    refused(w, f"carried path(s) changed in {BUILD} since its seed: pkg/c1.py")


def test_40b_a_deleted_carried_file_is_refused(tmp_path):
    w = make_world(tmp_path, build_files=CARRIED_FILES, carried=["pkg/c1.py", "pkg/c2.py"])
    (w.bd / "pkg/c2.py").unlink()
    commit_all(w.bd, "delete")
    refused(w, "pkg/c2.py (missing)")


def test_40c_unchanged_carried_files_promote(tmp_path):
    w = make_world(tmp_path, build_files=CARRIED_FILES, carried=["pkg/c1.py", "pkg/c2.py"])
    assert plan(w).build == BUILD


def test_40d_a_build_with_no_carried_listing_promotes(tmp_path):
    w = make_world(tmp_path)
    assert not (w.bd / ".ai/carried").exists()
    assert plan(w).build == BUILD


def test_54_refusal_10_joins_with_comma_space(tmp_path):
    w = make_world(tmp_path, build_files=CARRIED_FILES, carried=["pkg/c1.py", "pkg/c2.py"])
    put(w.bd, "pkg/c1.py", "edited\n")
    put(w.bd, "pkg/c2.py", "edited\n")
    commit_all(w.bd, "edit")
    message = refused(w, "carried path(s) changed")
    assert message == f"carried path(s) changed in {BUILD} since its seed: pkg/c1.py, pkg/c2.py"


# --- 45: triage ------------------------------------------------------------------------------


def test_45_triage_orders_by_path_alone():
    p = SatellitePromotion(
        build="b",
        replaced=[CarryFile("m", b"", 0o100644), CarryFile("a", b"", 0o100644)],
        deleted=["k", "b"],
    )
    assert p.triage() == ["replace a", "delete  b", "delete  k", "replace m"]


def test_summary_and_message_without_records():
    p = SatellitePromotion(build="b", manifest=SatelliteManifest([], "v9"), added=[1], unchanged=["x", "y"])
    assert p.summary() == "1 added, 0 replaced, 0 deleted, 2 unchanged"
    assert "Records:" not in p.message()


# --- 80 and 81: the build's records ----------------------------------------------------------

RECORD_FILES = {
    ".ai/milestones/MILESTONE_1.md": "m1\n",
    ".ai/milestones/MILESTONE_PLAN_Alpha.md": "plan\n",
    ".ai/milestones/sub/deep.md": "deep\n",
    ".ai/milestones/notes.txt": "notes\n",
    ".ai/RETROSPECTIVE.md": "retro\n",
}
DIRECTORY = f".ai/reports/builds/{BUILD}"
RECORD_PATHS = [f"{DIRECTORY}/MILESTONE_1.md", f"{DIRECTORY}/MILESTONE_PLAN_Alpha.md", f"{DIRECTORY}/RETROSPECTIVE.md"]


def test_80a_the_records_are_added_and_carried(tmp_path):
    w = make_world(tmp_path, build_files=RECORD_FILES)
    p = plan(w)
    assert [c.path for c in p.records.added] == RECORD_PATHS
    assert all(c.mode == 0o100644 for c in p.records.added)
    assert f"Records: 3 file(s) under {DIRECTORY}." in p.message()
    apply_promotion(p)
    assert sorted(path for path in tree_paths(w.sat) if path.startswith(".ai/")) == RECORD_PATHS
    assert (w.sat / RECORD_PATHS[2]).read_bytes() == b"retro\n"
    assert (w.sat / RECORD_PATHS[0]).read_bytes() == b"m1\n"
    assert status(w.sat) == ""


def test_80b_a_published_records_rule_is_refused(tmp_path):
    published = MANIFEST.replace(
        'paths = [".ai/reports/builds/**"]\npromote = "carry"\nsource = "parent"\npublish = false',
        'paths = [".ai/reports/builds/**"]\npromote = "carry"\nsource = "parent"\npublish = true',
    )
    assert published != MANIFEST
    w = make_world(tmp_path, build_files=RECORD_FILES, sat_files={"hard-assets.toml": published})
    message = refused(w, "would not stay private")
    assert ", ".join(RECORD_PATHS) in message


def test_80c_existing_other_bytes_are_never_rewritten(tmp_path):
    w = make_world(tmp_path, build_files=RECORD_FILES, sat_files={RECORD_PATHS[0]: "other\n"})
    assert refused(w, "already holds other bytes at").endswith(f"{RECORD_PATHS[0]}: a build's records are never rewritten")


def test_80c_two_differing_records_are_named_in_order(tmp_path):
    w = make_world(
        tmp_path,
        build_files=RECORD_FILES,
        sat_files={RECORD_PATHS[0]: "other\n", RECORD_PATHS[2]: "other\n"},
    )
    refused(w, f"already holds other bytes at {RECORD_PATHS[0]}, {RECORD_PATHS[2]}:")


def test_80d_a_tracked_identical_record_is_unchanged_an_untracked_one_is_added(tmp_path):
    w = make_world(tmp_path, build_files=RECORD_FILES, sat_files={RECORD_PATHS[0]: "m1\n"})
    put(w.sat, RECORD_PATHS[2], "retro\n")
    p = plan(w)
    assert p.records.unchanged == [RECORD_PATHS[0]]
    assert [c.path for c in p.records.added] == RECORD_PATHS[1:]
    assert RECORD_PATHS[2] not in p.untracked
    assert f"Records: 2 file(s) under {DIRECTORY}, 1 already there." in p.message()
    apply_promotion(p)
    assert status(w.sat) == ""


def test_80f_no_rule_over_the_records_directory_is_refused(tmp_path):
    bare = MANIFEST.replace(".ai/reports/builds/**", "elsewhere/**").replace('".ai/**"', '".ai/source_root"')
    w = make_world(tmp_path, build_files=RECORD_FILES, sat_files={"hard-assets.toml": bare})
    message = refused(w, "would not stay private")
    assert ", ".join(RECORD_PATHS) in message
    manifest = load_satellite_manifest(w.sat)
    with pytest.raises(ValueError, match="would not stay private"):
        plan_records(BUILD, w.sat, w.bd, manifest)


def test_records_summary():
    assert BuildRecords("b", Path("."), "d").summary() == "none"
    c = CarryFile("x", b"", 0o100644)
    assert BuildRecords("b", Path("."), "d", [c], []).summary() == "1 file(s) under d"
    assert BuildRecords("b", Path("."), "d", [], ["y"]).summary() == "0 file(s) under d, 1 already there"


def test_records_read_committed_blobs_and_never_a_link(tmp_path):
    w = make_world(tmp_path, build_files={**RECORD_FILES, ".ai/milestones/MILESTONE_9.md": ("link", "MILESTONE_1.md")})
    put(w.bd, ".ai/RETROSPECTIVE.md", "uncommitted edit\n")
    records = plan_records(BUILD, w.sat, w.bd, load_satellite_manifest(w.sat))
    assert [c.path for c in records.added] == RECORD_PATHS
    assert records.added[2].data == b"retro\n"


def test_81a_promote_records_commits_exactly_the_records(tmp_path):
    w = make_world(tmp_path, build_files=RECORD_FILES)
    put(w.sat, "scripts/staged.sh", "x\n")
    git(w.sat, "add", "scripts/staged.sh")
    p = plan_records_commit(w.fw, BUILD, w.sat)
    assert p.branch == "main"
    sha = apply_records(p)
    assert sha == head(w.sat)
    assert git(w.sat, "log", "-1", "--format=%s").stdout.strip() == f"Add the milestones and retrospective of {BUILD}"
    assert git(w.sat, "show", "--name-only", "--format=", "HEAD").stdout.split() == RECORD_PATHS
    assert status(w.sat) == "A  scripts/staged.sh\n"


def test_81b_a_rerun_is_refused(tmp_path):
    w = make_world(tmp_path, build_files=RECORD_FILES)
    apply_records(plan_records_commit(w.fw, BUILD, w.sat))
    with pytest.raises(ValueError, match="nothing to add"):
        plan_records_commit(w.fw, BUILD, w.sat)


def test_81b_no_close_packet_and_another_branch(tmp_path):
    w = make_world(tmp_path, build_files=RECORD_FILES, close=False)
    with pytest.raises(ValueError, match=f"no Close-Packet: {BUILD} commit"):
        plan_records_commit(w.fw, BUILD, w.sat)
    git(w.sat, "checkout", "-q", "-b", "feature")
    with pytest.raises(ValueError, match="is on feature, not its working branch main"):
        plan_records_commit(w.fw, BUILD, w.sat)


def test_81_a_build_with_no_records_has_nothing_to_add(tmp_path):
    w = make_world(tmp_path)
    with pytest.raises(ValueError, match=f"nothing to add: {BUILD} has no committed milestones or retrospective"):
        plan_records_commit(w.fw, BUILD, w.sat)


def test_81_refusals_1_to_3_come_first(tmp_path):
    w = make_world(tmp_path, build_files=RECORD_FILES, source_root=False)
    with pytest.raises(ValueError, match="no build ghost"):
        plan_records_commit(w.fw, "ghost", w.sat)
    with pytest.raises(ValueError, match="not a satellite build"):
        plan_records_commit(w.fw, BUILD, w.sat)


# =============================================================================================
# promote release and the Claims List (Milestone 17)
# =============================================================================================

from delta_console.satellite import (  # noqa: E402
    Claim,
    DocsChange,
    DocsRelease,
    Release,
    apply_docs_release,
    apply_release,
    claim_tokens,
    plan_docs_release,
    plan_release,
)

ZEROS = "0" * 40
UNPUBLISHED = ["hard-assets.toml", ".ai/**", "docs/**", "private/**"]
PUBLISHED = ["README.md", "LICENSE", "pages/**", "pyproject.toml"]


def _rrule(paths, publish, *, build=False, docs=False) -> str:
    listed = ", ".join(f'"{p}"' for p in paths)
    shown = {True: "true", False: "false"}.get(publish, f'"{publish}"')
    return (
        f'\n[[rule]]\npaths = [{listed}]\npromote = "{"drop" if build else "carry"}"\n'
        f'source = "{"build" if build else "parent"}"\npublish = {shown}\n'
        + ("docs = true\n" if docs else "")
        + 'reason = "r"\n'
    )


def rel_manifest(*, first="", unpublished=UNPUBLISHED, published=PUBLISHED, satellite="") -> str:
    return (
        '[satellite]\nthreshold = "v1"\n'
        + satellite
        + first
        + _rrule(unpublished, False)
        + _rrule(published, True)
        + _rrule(["pkg/**"], True, build=True)
    )


PROMOTION = "promote: b1's build-owned paths\n\nPromoted-Build: b1"


def rel_sat(tmp_path, *, manifest=None, files=None, name="sat", message=PROMOTION):
    """A satellite and its promotion commit `P`."""
    repo = init_repo(tmp_path / name, commit=False)
    base = {
        "hard-assets.toml": manifest or rel_manifest(),
        "README.md": "readme\n",
        "LICENSE": "mit\n",
        "docs/x.md": "x\n",
        "private/secret.txt": "s\n",
    }
    for rel, value in {**base, **(files or {})}.items():
        if value is not None:
            put(repo, rel, value)
    commit_all(repo, "satellite base")
    put(repo, "pkg/a.py", "a1\n")
    put(repo, "pkg/b.py", "b1\n")
    return repo, commit_all(repo, message)


def edit(repo: Path, files: dict, message: str = "edit") -> str:
    for rel, value in files.items():
        if value is None:
            (repo / rel).unlink()
        else:
            put(repo, rel, value)
    return commit_all(repo, message)


def refs_of(repo: Path) -> str:
    return git(repo, "for-each-ref", "--format=%(refname) %(objectname)").stdout


def untouched(repo: Path) -> tuple:
    return (head(repo), status(repo), git(repo, "ls-files", "-s").stdout, refs_of(repo))


def message_of(repo: Path, rev: str) -> str:
    return git(repo, "log", "-1", "--format=%B", rev).stdout.rstrip("\n") + "\n"


def release_refused(repo: Path, tag: str, text: str, commit: str | None = None) -> str:
    before = untouched(repo)
    with pytest.raises(ValueError) as caught:
        plan_release(repo, tag, commit)
    assert text in str(caught.value)
    assert untouched(repo) == before
    return str(caught.value)


def docs_refused(repo: Path, text: str, commit: str | None = None) -> str:
    before = untouched(repo)
    with pytest.raises(ValueError) as caught:
        plan_docs_release(repo, commit)
    assert text in str(caught.value)
    assert untouched(repo) == before
    return str(caught.value)


def release_as(repo: Path, tag: str = "v1", commit: str | None = None) -> str:
    return apply_release(plan_release(repo, tag, commit))


def names(repo: Path, rev: str) -> list[str]:
    return sorted(git(repo, "-c", "core.quotepath=off", "ls-tree", "-r", "--name-only", rev).stdout.splitlines())


def blob(repo: Path, rev: str, path: str) -> bytes:
    return subprocess.run(
        ["git", "show", f"{rev}:{path}"], cwd=repo, capture_output=True, check=True, timeout=10
    ).stdout


# --- the data ----------------------------------------------------------------------------------


def test_17_kinds_are_defined_once_by_value():
    assert satellite.CLAIM_PATH == "unpublished path"
    assert satellite.CLAIM_TAG == "tag not on the release branch"
    assert satellite.CLAIM_HOME == "home path"
    assert satellite._DEFAULT_CLAIMS == ("README.md",)
    text = Path(satellite.__file__).read_text(encoding="utf-8")
    for name in ("CLAIM_PATH", "CLAIM_TAG", "CLAIM_HOME", "_DEFAULT_CLAIMS"):
        assert text.count(f"\n{name} = ") == 1
    assert (satellite.DOCS_SOURCE_TRAILER, satellite.DOCS_ADDED) == ("Docs-Source", "added")
    assert (satellite.DOCS_CHANGED, satellite.DOCS_DELETED) == ("changed", "deleted")


def test_claim_render_and_frozen():
    claim = Claim("README.md", 3, "docs/x.md", "unpublished path")
    assert claim.render() == "README.md:3: docs/x.md (unpublished path)"
    with pytest.raises(Exception):
        claim.line = 4


@pytest.mark.parametrize(
    "line, tokens",
    [
        ("plain docs/x.md prose", []),
        ("# docs/x.md", []),
        ("see `docs/x.md` and `a b`", ["docs/x.md", "a", "b"]),
        ("`./docs/` and `docs/`", ["docs"]),
        ("[t](./docs/x.md#frag)", ["docs/x.md"]),
        ("[t](<docs/x.md> \"title\")", ["docs/x.md"]),
        ("[ref]: ./././docs/x.md", ["docs/x.md"]),
        ("[a](https://example.com/a) `https://example.com/b` `mailto:a@b.c`", []),
        ("[a](#only-a-fragment) `#x`", []),
        ("`x` `x` [y](x)", ["x"]),
        ("[`b`](a) `c`", ["b", "a", "c"]),
    ],
)
def test_17_claim_tokens(line, tokens):
    assert claim_tokens(line) == tokens


def test_release_message_and_summary(tmp_path):
    plan = Release(
        repo=tmp_path, tag="v1", branch="main", release="release", commit="c" * 40,
        promotion="p" * 40, build="b1", entries=[], tip=None,
    )
    assert plan.message() == (
        "release: v1\n\nThe promotion of b1, released from " + "c" * 12 + ".\n\n"
        + "Promotion-Commit: " + "p" * 40 + "\nRelease-Source: " + "c" * 40 + "\n"
    )
    plan.plan_source = "s" * 40
    assert plan.message().endswith("Release-Source: " + "c" * 40 + "\nPlan-Source: " + "s" * 40 + "\n")
    assert plan.claims_summary() == "no references outside the published tree"
    plan.claims = [Claim("README.md", 1, "x", "home path")] * 2
    assert plan.claims_summary() == "2 reference(s) outside the published tree"
    assert (plan.plan_entries, plan.plan_note, plan.claims_unread) == (0, "", [])


def test_70_docs_data():
    assert DocsChange("a.md", "changed", 1, 0).render() == "changed a.md (+1 -0)"
    assert DocsChange("a.png", "deleted").render() == "deleted a.png (binary)"
    plan = DocsRelease(Path("."), "main", "release", "c" * 40, "t" * 40, [], [])
    assert plan.message() == (
        f"release: the docs of {'c' * 12}\n\nThe docs paths of {'c' * 12} on {'t' * 12}; no tag.\n\n"
        f"Docs-Source: {'c' * 40}\n"
    )
    assert (plan.held, plan.claims_unread) == ([], [])


# --- 11 to 16 ----------------------------------------------------------------------------------


def test_11_first_release_is_a_root_of_the_published_paths(tmp_path):
    repo, p = rel_sat(tmp_path)
    before = untouched(repo)[:3]
    plan = plan_release(repo, "v1")
    sha = apply_release(plan)
    assert untouched(repo)[:3] == before
    assert git(repo, "rev-parse", "refs/heads/release").stdout.strip() == sha
    assert git(repo, "rev-list", "--parents", "-n1", sha).stdout.split() == [sha]
    assert names(repo, sha) == ["LICENSE", "README.md", "pkg/a.py", "pkg/b.py"]
    assert message_of(repo, sha) == plan.message()
    assert f"Promotion-Commit: {p}\nRelease-Source: {p}\n" in message_of(repo, sha)
    assert git(repo, "cat-file", "-t", "v1").stdout.strip() == "tag"
    assert git(repo, "rev-parse", "v1^{commit}").stdout.strip() == sha
    assert (plan.promotion, plan.build, plan.commit, plan.tip) == (p, "b1", p, None)


def test_11_a_carry_commit_layout_is_found_as_p_naming_its_build(tmp_path):
    carry = "promote: b1's build-owned paths\n\nCarried: 2 added.\n\n- pkg/a.py\n- pkg/b.py\n\nPromoted-Build: b1"
    repo, p = rel_sat(tmp_path, message=carry)
    plan = plan_release(repo, "v1")
    assert (plan.promotion, plan.build) == (p, "b1")


def test_11_p_is_found_by_its_trailer_never_its_subject(tmp_path):
    repo, p = rel_sat(tmp_path)
    edit(repo, {"README.md": "more\n"}, "promote: b2's build-owned paths")
    assert plan_release(repo, "v1").promotion == p
    bare, _ = rel_sat(tmp_path, name="bare", message="promote: b2's build-owned paths")
    release_refused(bare, "v1", "no promotion behind")


def test_12_a_repository_owned_change_is_the_second_release(tmp_path):
    repo, p = rel_sat(tmp_path)
    first = release_as(repo, "v1")
    c = edit(repo, {"README.md": "newer\n"})
    second = release_as(repo, "v2")
    assert git(repo, "rev-parse", f"{second}^").stdout.strip() == first
    assert blob(repo, second, "README.md") == b"newer\n"
    assert f"Promotion-Commit: {p}\nRelease-Source: {c}\n" in message_of(repo, second)


def test_13a_a_build_owned_change_after_p_is_refused(tmp_path):
    repo, p = rel_sat(tmp_path)
    edit(repo, {"pkg/a.py": "a2\n", "README.md": "r2\n"})
    text = release_refused(repo, "v1", f"build-owned path(s) changed since the promotion {p} (b1): pkg/a.py")
    assert "README.md" not in text


def test_13b_a_later_manifest_that_reclassifies_it_does_not_release_it(tmp_path):
    repo, p = rel_sat(tmp_path)
    reclassified = rel_manifest(first=_rrule(["pkg/**"], True))
    edit(repo, {"pkg/a.py": "a2\n", "hard-assets.toml": reclassified, "README.md": "r2\n"})
    text = release_refused(repo, "v1", "build-owned path(s) changed since the promotion")
    assert "pkg/a.py" in text and "README.md" not in text


def test_13c_only_the_later_manifest_owns_it(tmp_path):
    repo, p = rel_sat(tmp_path)
    owned = rel_manifest(first=_rrule(["docs/**"], True, build=True))
    edit(repo, {"docs/x.md": "x2\n", "hard-assets.toml": owned, "README.md": "r2\n"})
    text = release_refused(repo, "v1", "build-owned path(s) changed since the promotion")
    assert "docs/x.md" in text and "README.md" not in text


def test_14_a_release_behind_the_last_one_and_an_unpublished_only_change(tmp_path):
    repo, p = rel_sat(tmp_path)
    later = edit(repo, {"README.md": "later\n"})
    release_as(repo, "v1", later)
    release_refused(repo, "v2", "a release only moves forward", p)
    edit(repo, {"docs/x.md": "unpublished change\n"})
    release_refused(repo, "v2", "nothing to release")


def test_15_no_promotion(tmp_path):
    repo, _ = rel_sat(tmp_path, message="no trailer here")
    release_refused(repo, "v1", "no promotion behind")


def test_15_a_commit_off_the_working_branch(tmp_path):
    repo, p = rel_sat(tmp_path)
    git(repo, "checkout", "-q", "-b", "side")
    side = edit(repo, {"README.md": "side\n"})
    git(repo, "checkout", "-q", "main")
    release_refused(repo, "v1", "not on the working branch", side)
    release_refused(repo, "v1", "does not name a commit", "no-such-commit")


def test_15_an_already_released_commit(tmp_path):
    repo, p = rel_sat(tmp_path)
    release_as(repo, "v1")
    release_refused(repo, "v2", f"already released: ")


def test_15_an_existing_tag(tmp_path):
    repo, p = rel_sat(tmp_path)
    git(repo, "tag", "v1", p)
    release_refused(repo, "v1", "already exists")


@pytest.mark.parametrize("tag", ["-v1", "a b", "v1..2", "", "v1~"])
def test_15_a_bad_tag_name(tmp_path, tag):
    repo, _ = rel_sat(tmp_path)
    release_refused(repo, tag, "not a tag name")


def test_15_the_promotion_trailer_on_a_merged_side_branch_only(tmp_path):
    repo, _ = rel_sat(tmp_path, message="plain")
    git(repo, "checkout", "-q", "-b", "side")
    edit(repo, {"README.md": "side\n"}, "promote\n\nPromoted-Build: b9")
    git(repo, "checkout", "-q", "main")
    edit(repo, {"LICENSE": "mit2\n"})
    git(repo, "merge", "--no-ff", "-q", "-m", "merge side", "side")
    release_refused(repo, "v1", "no promotion behind")


def test_15_the_release_branch_checked_out(tmp_path):
    repo, p = rel_sat(tmp_path)
    git(repo, "branch", "release", p)
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", str(wt), "release")
    release_refused(repo, "v1", "has release checked out")
    git(repo, "worktree", "remove", "--force", str(wt))


def test_15_the_tip_that_is_no_release(tmp_path):
    repo, p = rel_sat(tmp_path)
    git(repo, "branch", "release", p)
    edit(repo, {"README.md": "x\n"})
    release_refused(repo, "v1", "carries no Release-Source or Docs-Source: it was not made by promote release")


def test_15_an_unclassified_path(tmp_path):
    repo, _ = rel_sat(tmp_path, files={"loose/file.txt": "x\n"})
    release_refused(repo, "v1", "classifies: loose/file.txt")


def test_16a_a_dry_run_writes_no_ref(tmp_path):
    repo, _ = rel_sat(tmp_path)
    before = untouched(repo)
    plan_release(repo, "v1")
    assert untouched(repo) == before
    assert git(repo, "tag").stdout == ""


def test_16b_a_release_needs_no_framework_root(tmp_path, monkeypatch):
    monkeypatch.delenv("DELTA_FRAMEWORK_ROOT", raising=False)
    repo, _ = rel_sat(tmp_path)
    assert len(release_as(repo)) == 40


def test_16c_a_release_ref_made_after_the_plan_fails_a_first_release(tmp_path):
    repo, p = rel_sat(tmp_path)
    plan = plan_release(repo, "v1")
    git(repo, "branch", "release", p)
    with pytest.raises(RuntimeError):
        apply_release(plan)
    assert git(repo, "rev-parse", "refs/heads/release").stdout.strip() == p
    assert git(repo, "tag").stdout == ""


def test_16d_a_release_ref_moved_after_the_plan_fails_a_later_release(tmp_path):
    repo, p = rel_sat(tmp_path)
    first = release_as(repo, "v1")
    edit(repo, {"README.md": "two\n"})
    plan = plan_release(repo, "v2")
    git(repo, "update-ref", "refs/heads/release", p)
    with pytest.raises(RuntimeError):
        apply_release(plan)
    assert git(repo, "rev-parse", "refs/heads/release").stdout.strip() == p != first
    assert git(repo, "tag").stdout.split() == ["v1"]


def test_16e_the_default_commit_is_the_working_branch_tip_never_head(tmp_path):
    repo, p = rel_sat(tmp_path)
    c = edit(repo, {"README.md": "later\n"})
    git(repo, "checkout", "-q", "--detach", p)
    sha = release_as(repo, "v1")
    assert f"Release-Source: {c}\n" in message_of(repo, sha)
    assert head(repo) == p


def test_16f_a_tag_made_after_the_plan_removes_a_first_release_ref(tmp_path):
    repo, p = rel_sat(tmp_path)
    plan = plan_release(repo, "v1")
    git(repo, "tag", "v1", p)
    with pytest.raises(RuntimeError) as caught:
        apply_release(plan)
    assert str(caught.value).startswith("tag v1 failed; refs/heads/release removed: ")
    assert git(repo, "rev-parse", "--verify", "-q", "refs/heads/release", check=False).returncode != 0
    assert git(repo, "rev-parse", "v1").stdout.strip() == p
    git(repo, "tag", "-d", "v1")
    assert len(release_as(repo, "v1")) == 40


def test_16g_a_tag_made_after_the_plan_moves_a_later_release_ref_back(tmp_path):
    repo, p = rel_sat(tmp_path)
    first = release_as(repo, "v1")
    edit(repo, {"README.md": "two\n"})
    plan = plan_release(repo, "v2")
    git(repo, "tag", "v2", p)
    with pytest.raises(RuntimeError) as caught:
        apply_release(plan)
    assert str(caught.value).startswith(f"tag v2 failed; refs/heads/release moved back to {first[:12]}: ")
    assert git(repo, "rev-parse", "refs/heads/release").stdout.strip() == first
    assert git(repo, "rev-parse", "v2").stdout.strip() == p
    git(repo, "tag", "-d", "v2")
    second = release_as(repo, "v2")
    assert git(repo, "rev-parse", f"{second}^").stdout.strip() == first


def test_apply_uses_a_temporary_index_and_leaves_none_behind(tmp_path, monkeypatch):
    seen = []
    real = satellite.subprocess.run

    def spy(cmd, *a, **k):
        env = k.get("env")
        if env and "GIT_INDEX_FILE" in env:
            seen.append((cmd[1], env["GIT_INDEX_FILE"]))
        return real(cmd, *a, **k)

    monkeypatch.setattr(satellite.subprocess, "run", spy)
    repo, _ = rel_sat(tmp_path)
    plan = plan_release(repo, "v1")
    apply_release(plan)
    assert [c for c, _ in seen] == ["read-tree", "update-index", "write-tree", "commit-tree"]
    assert len({f for _, f in seen}) == 1
    assert not Path(seen[0][1]).exists()
    assert not Path(seen[0][1]).is_relative_to(repo)


def test_apply_passes_zeros_for_a_first_release_and_the_tip_for_a_later_one(tmp_path, monkeypatch):
    calls = []
    real = satellite.subprocess.run

    def spy(cmd, *a, **k):
        if cmd[1:3] == ["update-ref", "refs/heads/release"]:
            calls.append(cmd[3:])
        return real(cmd, *a, **k)

    monkeypatch.setattr(satellite.subprocess, "run", spy)
    repo, _ = rel_sat(tmp_path)
    first = release_as(repo, "v1")
    edit(repo, {"README.md": "two\n"})
    second = release_as(repo, "v2")
    assert calls == [[first, ZEROS], [second, first]]


# --- 17: the claims list -----------------------------------------------------------------------

CLAIMS_RULES = rel_manifest(first=_rrule(["pages/private.md"], False))


def claims_of(repo: Path, tag: str = "v1", commit=None) -> list[str]:
    return [c.render() for c in plan_release(repo, tag, commit).claims]


def test_17_unpublished_paths_are_listed_and_published_ones_are_not(tmp_path):
    readme = (
        "see `private/secret.txt`\n"
        "dir `./private/`\n"
        "[x](./docs/x.md#sec)\n"
        "[y]: ./docs/x.md\n"
        "published `pages/pub.md` and `pages`\n"
        "dir `pages/` beside `pages/private.md`\n"
        "plain private/secret.txt prose\n"
        "link [z](https://example.com/docs/x.md) `https://example.com/docs/x.md`\n"
    )
    repo, _ = rel_sat(
        tmp_path,
        manifest=CLAIMS_RULES,
        files={"README.md": readme, "pages/pub.md": "p\n", "pages/private.md": "q\n"},
    )
    plan = plan_release(repo, "v1")
    assert [c.render() for c in plan.claims] == [
        "README.md:1: private/secret.txt (unpublished path)",
        "README.md:2: private (unpublished path)",
        "README.md:3: docs/x.md (unpublished path)",
        "README.md:4: docs/x.md (unpublished path)",
        "README.md:6: pages/private.md (unpublished path)",
    ]
    assert plan.claims_summary() == "5 reference(s) outside the published tree"
    sha = apply_release(plan)  # a claim never refuses a release
    assert len(sha) == 40


def test_17_a_clean_readme_has_no_claim(tmp_path):
    repo, _ = rel_sat(tmp_path)
    plan = plan_release(repo, "v1")
    assert plan.claims == [] and plan.claims_unread == []
    assert plan.claims_summary() == "no references outside the published tree"


def test_17_tags_not_on_the_release_branch_are_listed(tmp_path):
    repo, _ = rel_sat(tmp_path, files={"README.md": "`v1` is out; `wip-light` `wip-ann`\n"})
    first = release_as(repo, "v1")
    c = edit(repo, {"README.md": "`v1` is out; `wip-light` `wip-ann`\nmore\n"})
    git(repo, "tag", "wip-light", c)
    git(repo, "tag", "-a", "wip-ann", "-m", "x", c)
    assert claims_of(repo, "v2") == [
        "README.md:1: wip-light (tag not on the release branch)",
        "README.md:1: wip-ann (tag not on the release branch)",
    ]


def test_17_with_no_release_every_existing_tag_is_listed(tmp_path):
    repo, p = rel_sat(tmp_path, files={"README.md": "`old`\n"})
    git(repo, "tag", "old", p)
    assert claims_of(repo) == ["README.md:1: old (tag not on the release branch)"]


def test_17_a_token_that_is_both_lists_its_path_first(tmp_path):
    repo, p = rel_sat(tmp_path, files={"README.md": "`docs`\n"})
    git(repo, "tag", "docs", p)
    assert claims_of(repo) == [
        "README.md:1: docs (unpublished path)",
        "README.md:1: docs (tag not on the release branch)",
    ]


def test_17_home_paths_from_anywhere_in_a_line(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    text = (
        f"see {home}/proj/a.txt, then\n"
        f"sibling {home}2/x and {home}_x and {home}-x\n"
        "tilde ~/proj and /Users/<you>/proj\n"
        f"(\"{home}/quoted\") `{home}/ticked`.\n"
        f"{home}/first `older` {home}/last\n"
    )
    repo, p = rel_sat(tmp_path, files={"README.md": text})
    git(repo, "tag", "older", p)
    assert claims_of(repo) == [
        f"README.md:1: {home}/proj/a.txt (home path)",
        f"README.md:4: {home}/quoted (home path)",
        f"README.md:4: {home}/ticked (home path)",
        f"README.md:5: {home}/first (home path)",
        "README.md:5: older (tag not on the release branch)",
        f"README.md:5: {home}/last (home path)",
    ]


def test_17_an_explicit_claims_file_unpublished_at_c_refuses(tmp_path):
    manifest = rel_manifest(satellite='claims = ["docs/x.md"]\n')
    repo, c = rel_sat(tmp_path, manifest=manifest)
    release_refused(repo, "v1", f"claims file(s) not published at {c[:12]}: docs/x.md")


def test_17_an_explicit_readme_absent_refuses_and_a_default_one_is_one_line(tmp_path):
    repo, c = rel_sat(tmp_path, files={"README.md": None})
    plan = plan_release(repo, "v1")
    assert plan.claims == []
    assert plan.claims_unread == [f"README.md: not in the published tree of {c[:12]}; no claims read"]
    explicit = rel_manifest(satellite='claims = ["README.md"]\n')
    repo2, c2 = rel_sat(tmp_path, name="sat2", manifest=explicit, files={"README.md": None})
    release_refused(repo2, "v1", f"claims file(s) not published at {c2[:12]}: README.md")


def test_17_claims_files_are_read_from_the_commit_not_the_working_tree(tmp_path):
    repo, _ = rel_sat(tmp_path, files={"README.md": "`docs/x.md`\n"})
    put(repo, "README.md", "clean\n")  # an uncommitted edit
    assert claims_of(repo) == ["README.md:1: docs/x.md (unpublished path)"]


# --- 18: published tracking refs ---------------------------------------------------------------


def _bare(tmp_path: Path, repo: Path) -> Path:
    bare = tmp_path / "bare.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True, timeout=10)
    git(repo, "remote", "add", "origin", str(bare))
    return bare


def test_18a_a_pushed_release_blocks_a_re_release(tmp_path):
    repo, p = rel_sat(tmp_path)
    _bare(tmp_path, repo)
    sha = release_as(repo, "v1")
    git(repo, "push", "-q", "origin", "release:release", "v1")
    git(repo, "branch", "-D", "release")
    git(repo, "tag", "-d", "v1")
    edit(repo, {"README.md": "fix\n"})
    text = release_refused(repo, "v2", "refs/remotes/origin/release")
    assert f"is at {sha}" in text and "git branch release refs/remotes/origin/release" in text


def test_18b_the_fix_is_the_pushed_releases_child(tmp_path):
    repo, p = rel_sat(tmp_path)
    _bare(tmp_path, repo)
    pushed = release_as(repo, "v1")
    git(repo, "push", "-q", "origin", "release:release", "v1")
    git(repo, "branch", "-D", "release")
    git(repo, "tag", "-d", "v1")
    git(repo, "branch", "release", "refs/remotes/origin/release")
    edit(repo, {"README.md": "fix\n"})
    second = release_as(repo, "v2")
    assert git(repo, "rev-parse", f"{second}^").stdout.strip() == pushed


def test_18c_the_published_branch_names_the_checked_ref(tmp_path):
    repo, _ = rel_sat(tmp_path, manifest=rel_manifest(satellite='published_branch = "main"\n'))
    _bare(tmp_path, repo)
    release_as(repo, "v1")
    git(repo, "push", "-q", "origin", "release:main")
    git(repo, "branch", "-D", "release")
    git(repo, "tag", "-d", "v1")
    edit(repo, {"README.md": "fix\n"})
    release_refused(repo, "v2", "refs/remotes/origin/main")


def test_18d_a_backup_of_the_working_branch_blocks_nothing(tmp_path):
    repo, _ = rel_sat(tmp_path, manifest=rel_manifest(satellite='published_branch = "main"\n'))
    _bare(tmp_path, repo)
    git(repo, "push", "-q", "origin", "main")
    assert len(release_as(repo, "v1")) == 40


# --- 59, 60, 79 --------------------------------------------------------------------------------


def test_59_a_plan_source_that_names_no_commit_is_refused(tmp_path):
    bogus = "ab" * 20
    repo, p = rel_sat(tmp_path, message=f"promote\n\nPlan-Source: {bogus}\nPromoted-Build: b1")
    text = release_refused(
        repo, "v1",
        f"the promotion {p[:12]} records Plan-Source: {bogus}, which is not an ancestor of it: "
        "its directives cannot be published",
    )
    assert text == (
        f"the promotion {p[:12]} records Plan-Source: {bogus}, which is not an ancestor of it: "
        "its directives cannot be published"
    )


def test_60_a_path_with_a_space_and_a_non_ascii_character(tmp_path):
    data = "bé bytes\n".encode()
    repo, _ = rel_sat(tmp_path, files={"pages/a bé.md": data})
    sha = release_as(repo)
    assert "pages/a bé.md" in names(repo, sha)
    assert blob(repo, sha, "pages/a bé.md") == data


def test_79_a_mismatched_version_is_refused(tmp_path):
    repo, c = rel_sat(tmp_path, files={"pyproject.toml": '[project]\nname = "x"\nversion = "0.2.0"\n'})
    text = release_refused(
        repo, "v0.3.0",
        f"the tag v0.3.0 releases version 0.3.0, but pyproject.toml at {c[:12]} says "
        "[project].version = '0.2.0': bump one of them",
    )
    assert text


def test_79_a_matching_version_is_released_with_or_without_the_v(tmp_path):
    repo, _ = rel_sat(tmp_path, files={"pyproject.toml": '[project]\nname = "x"\nversion = "0.3.0"\n'})
    assert plan_release(repo, "0.3.0").tag == "0.3.0"
    assert len(release_as(repo, "v0.3.0")) == 40


def test_79_no_pyproject_and_a_poetry_only_version_are_not_checked(tmp_path):
    repo, _ = rel_sat(tmp_path)
    assert plan_release(repo, "v9.9.9").tag == "v9.9.9"
    poetry, _ = rel_sat(
        tmp_path, name="poetry", files={"pyproject.toml": '[tool.poetry]\nversion = "0.1.0"\n'}
    )
    assert plan_release(poetry, "v9.9.9").tag == "v9.9.9"


def test_79_an_invalid_pyproject_names_itself(tmp_path):
    repo, _ = rel_sat(tmp_path, files={"pyproject.toml": "[project\n"})
    release_refused(repo, "v1", "pyproject.toml")


# --- 26 to 29: the plan source -----------------------------------------------------------------

PLAN_RULE = _rrule([".ai/_directives/**"], "plan")


def plan_world(tmp_path, *, plan_source: bool = True, extra_c: dict | None = None, manifest_c=None):
    repo = init_repo(tmp_path / "psat", commit=False)
    for rel, value in {
        "hard-assets.toml": rel_manifest(),
        "README.md": "readme\n",
        "docs/x.md": "x\n",
        "private/secret.txt": "s\n",
        ".ai/_directives/Alpha.md": "alpha v1\n",
    }.items():
        put(repo, rel, value)
    s = commit_all(repo, "satellite base")
    put(repo, "pkg/a.py", "a1\n")
    put(repo, ".ai/_directives/Alpha.md", "alpha v2\n")
    trailers = (f"Plan-Source: {s}\n" if plan_source else "") + "Promoted-Build: b1"
    p = commit_all(repo, f"promote: b1's build-owned paths\n\n{trailers}")
    files = {
        "hard-assets.toml": manifest_c or rel_manifest(first=PLAN_RULE),
        ".ai/_directives/Alpha.md": "alpha v3\n",
        ".ai/_directives/Beta.md": "beta, written after the plan\n",
        **(extra_c or {}),
    }
    c = edit(repo, files, "manifest, amended directive and a new one")
    return repo, s, p, c


def test_27_the_plan_rule_in_cs_manifest_alone_and_the_plan_source_s_directive(tmp_path):
    repo, s, p, c = plan_world(tmp_path)
    assert "plan" not in blob(repo, s, "hard-assets.toml").decode()
    plan = plan_release(repo, "v1")
    paths = [line.partition("\t")[2] for line in plan.entries]
    assert ".ai/_directives/Alpha.md" in paths  # (a)
    assert ".ai/_directives/Beta.md" not in paths  # (c)
    assert len(paths) == len(set(paths))  # (d)
    assert (plan.plan_source, plan.plan_entries, plan.plan_note) == (s, 1, "")
    sha = apply_release(plan)
    assert blob(repo, sha, ".ai/_directives/Alpha.md") == b"alpha v1\n"  # (b), (g)
    assert f"Plan-Source: {s}\n" in message_of(repo, sha)  # (e)
    assert f"Promotion-Commit: {p}\nRelease-Source: {c}\n" in message_of(repo, sha)


def test_27h_claims_are_read_as_the_plan_source_holds_them(tmp_path):
    manifest = rel_manifest(first=PLAN_RULE, satellite='claims = [".ai/_directives/Alpha.md"]\n')
    repo = init_repo(tmp_path / "hsat", commit=False)
    files = {
        "hard-assets.toml": rel_manifest(),
        "docs/x.md": "x\n",
        "private/secret.txt": "s\n",
        ".ai/_directives/Alpha.md": "cites `docs/x.md`\n",
    }
    for rel, value in files.items():
        put(repo, rel, value)
    s = commit_all(repo, "base")
    put(repo, "pkg/a.py", "a\n")
    commit_all(repo, f"promote\n\nPlan-Source: {s}\nPromoted-Build: b1")
    edit(repo, {"hard-assets.toml": manifest, ".ai/_directives/Alpha.md": "cites `private/secret.txt`\n"})
    assert claims_of(repo) == [".ai/_directives/Alpha.md:1: docs/x.md (unpublished path)"]


def test_28_a_plan_source_off_the_working_branch_is_refused(tmp_path):
    repo, s, _, _ = plan_world(tmp_path)
    git(repo, "checkout", "-q", "-b", "side", s)
    off = edit(repo, {"README.md": "side\n"})
    git(repo, "checkout", "-q", "main")
    bad, _ = rel_sat(tmp_path, name="bad", message=f"promote\n\nPlan-Source: {off}\nPromoted-Build: b1")
    git(bad, "fetch", "-q", str(repo), "side")  # the object is there, off the branch
    release_refused(bad, "v1", f"records Plan-Source: {off}, which is not an ancestor of it")


def test_29_no_plan_source_publishes_the_directive_as_the_promotion_holds_it(tmp_path):
    repo, s, p, c = plan_world(tmp_path, plan_source=False)
    plan = plan_release(repo, "v1")
    assert plan.plan_source is None
    assert plan.plan_note == (
        f'the promotion {p[:12]} records no Plan-Source: the publish = "plan" paths are '
        "published as it holds them"
    )
    sha = apply_release(plan)
    assert blob(repo, sha, ".ai/_directives/Alpha.md") == b"alpha v2\n"
    assert "Plan-Source" not in message_of(repo, sha)


def test_29_a_promotion_with_no_plan_entries_has_no_note(tmp_path):
    repo, _ = rel_sat(tmp_path)
    assert plan_release(repo, "v1").plan_note == ""


# --- 70 to 73: the docs release ----------------------------------------------------------------

PNG = b"\x89PNG\x00\x01\xff\x00"
DOCS_FIRST = _rrule(["README.md", "assets/**"], True, docs=True)
DOCS_MANIFEST = rel_manifest(
    first=DOCS_FIRST, published=["LICENSE", "pages/**", "pyproject.toml"]
)


def docs_world_v1(tmp_path, **kw):
    repo, p = rel_sat(
        tmp_path,
        name=kw.get("name", "dsat"),
        manifest=kw.get("manifest", DOCS_MANIFEST),
        files={"assets/old.png": PNG, "assets/keep.svg": "<svg/>\n"},
    )
    put(repo, "pkg/keep.py", "keep1\n")
    amend_promotion(repo)
    v1 = release_as(repo, "v1")
    return repo, v1


def amend_promotion(repo: Path) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--amend", "--no-edit")


def docs_change(repo: Path) -> str:
    return edit(
        repo,
        {
            "pkg/keep.py": "keep2\n",
            "LICENSE": "mit2\n",
            "docs/x.md": "x2\n",
            "README.md": "readme\nmore\n",
            "assets/new.svg": "<svg new/>\n",
            "assets/old.png": None,
        },
        "docs and others",
    )


def test_70a_the_docs_release_tree(tmp_path):
    repo, v1 = docs_world_v1(tmp_path)
    c = docs_change(repo)
    sha = apply_docs_release(plan_docs_release(repo))
    assert names(repo, sha) == ["LICENSE", "README.md", "assets/keep.svg", "assets/new.svg", "pkg/a.py", "pkg/b.py", "pkg/keep.py"]
    assert blob(repo, sha, "README.md") == b"readme\nmore\n"
    assert blob(repo, sha, "LICENSE") == blob(repo, v1, "LICENSE") == b"mit\n"
    assert blob(repo, sha, "pkg/keep.py") == b"keep1\n"
    assert blob(repo, sha, "assets/new.svg") == b"<svg new/>\n"


def test_70b_parent_trailer_no_tag_and_nothing_else_moves(tmp_path):
    repo, v1 = docs_world_v1(tmp_path)
    c = docs_change(repo)
    before = untouched(repo)[:3]
    plan = plan_docs_release(repo)
    sha = apply_docs_release(plan)
    assert untouched(repo)[:3] == before
    assert git(repo, "rev-parse", f"{sha}^").stdout.strip() == v1
    assert git(repo, "rev-parse", "refs/heads/release").stdout.strip() == sha
    body = message_of(repo, sha)
    assert body == plan.message() and f"Docs-Source: {c}\n" in body
    assert "Release-Source" not in body and "Promotion-Commit" not in body
    assert git(repo, "tag").stdout.split() == ["v1"]


def test_70c_changes_and_held(tmp_path):
    repo, _ = docs_world_v1(tmp_path)
    docs_change(repo)
    plan = plan_docs_release(repo)
    assert [c.render() for c in plan.changes] == [
        "changed README.md (+1 -0)",
        "added assets/new.svg (+1 -0)",
        "deleted assets/old.png (binary)",
    ]
    assert plan.held == ["LICENSE", "pkg/keep.py"]
    assert plan.claims_unread == []


def test_70d_a_plan_path_is_never_held(tmp_path):
    manifest = rel_manifest(
        first=DOCS_FIRST + _rrule(["LICENSE"], "plan"), published=["pages/**", "pyproject.toml"]
    )
    repo, _ = docs_world_v1(tmp_path, manifest=manifest)
    docs_change(repo)
    assert plan_docs_release(repo).held == ["pkg/keep.py"]


def test_71a_no_release_branch(tmp_path):
    repo, _ = rel_sat(tmp_path, manifest=DOCS_MANIFEST)
    docs_refused(repo, "has no release branch release: a docs release goes on top of a release (promote release --tag <tag> first)")


def test_71b_a_tip_with_neither_trailer(tmp_path):
    repo, p = rel_sat(tmp_path, manifest=DOCS_MANIFEST)
    git(repo, "branch", "release", p)
    edit(repo, {"README.md": "more\n"})
    docs_refused(repo, "carries no Release-Source or Docs-Source")


def test_71c_a_commit_behind_a_later_release(tmp_path):
    repo, _ = docs_world_v1(tmp_path)
    mid = edit(repo, {"README.md": "mid\n"})
    later = edit(repo, {"LICENSE": "later\n"})
    release_as(repo, "v2", later)
    docs_refused(repo, "a release only moves forward", mid)


def test_71d_a_manifest_with_no_docs_rule(tmp_path):
    repo, _ = docs_world_v1(tmp_path)
    c = edit(repo, {"hard-assets.toml": rel_manifest(), "README.md": "more\n"})
    docs_refused(repo, f"no rule of hard-assets.toml at {c[:12]} sets docs = true: nothing is a docs path")


def test_71e_no_docs_path_differs(tmp_path):
    repo, v1 = docs_world_v1(tmp_path)
    c = edit(repo, {"LICENSE": "mit2\n"})
    docs_refused(
        repo,
        f"nothing to release: no docs path differs between release's tip {v1[:12]} and {c[:12]}",
    )


def test_71f_a_docs_claim_refuses(tmp_path):
    repo, _ = docs_world_v1(tmp_path)
    edit(repo, {"README.md": "readme\nsee `docs/x.md`\n"})
    docs_refused(repo, "README.md:2: docs/x.md (unpublished path)")
    docs_refused(repo, "would publish 1 reference(s) outside the published tree: ")


def test_71g_the_release_branch_checked_out(tmp_path):
    repo, _ = docs_world_v1(tmp_path)
    docs_change(repo)
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", str(wt), "release")
    docs_refused(repo, "has release checked out")
    git(repo, "worktree", "remove", "--force", str(wt))


def test_71h_a_commit_on_a_side_branch(tmp_path):
    repo, _ = docs_world_v1(tmp_path)
    git(repo, "checkout", "-q", "-b", "side")
    side = edit(repo, {"README.md": "side\n"})
    git(repo, "checkout", "-q", "main")
    docs_refused(repo, "not on the working branch", side)


def test_71_a_claims_file_the_docs_release_lacks_refuses(tmp_path):
    repo, _ = docs_world_v1(tmp_path, manifest=rel_manifest(first=DOCS_FIRST, satellite='claims = ["LICENSE", "README.md"]\n', published=["LICENSE"]))
    edit(repo, {"README.md": "more\n", "hard-assets.toml": rel_manifest(first=DOCS_FIRST, satellite='claims = ["docs/x.md"]\n')})
    docs_refused(repo, "claims file(s) not in the docs release of")


def _docs_then_b_and_c(tmp_path):
    repo, v1 = docs_world_v1(tmp_path)
    b = edit(repo, {"LICENSE": "mit-b\n"}, "B")
    c = edit(repo, {"README.md": "readme\nc\n"}, "C")
    d = apply_docs_release(plan_docs_release(repo))
    return repo, v1, b, c, d


def test_72a_a_tagged_release_of_c_follows_the_docs_commit(tmp_path):
    repo, v1, b, c, d = _docs_then_b_and_c(tmp_path)
    sha = release_as(repo, "v2")
    assert git(repo, "rev-parse", f"{sha}^").stdout.strip() == d
    assert f"Release-Source: {c}\n" in message_of(repo, sha)
    assert blob(repo, sha, "LICENSE") == b"mit-b\n"


def test_72b_a_tagged_release_of_b_is_refused(tmp_path):
    repo, v1, b, c, d = _docs_then_b_and_c(tmp_path)
    release_refused(repo, "v2", "a release only moves forward", b)


def test_72c_a_second_docs_release_goes_on_the_docs_commit(tmp_path):
    repo, v1, b, c, d = _docs_then_b_and_c(tmp_path)
    edit(repo, {"README.md": "readme\nc\nd\n"})
    second = apply_docs_release(plan_docs_release(repo))
    assert git(repo, "rev-parse", f"{second}^").stdout.strip() == d


def test_72d_a_pushed_docs_commit_blocks_a_release(tmp_path):
    repo, v1, b, c, d = _docs_then_b_and_c(tmp_path)
    _bare(tmp_path, repo)
    git(repo, "push", "-q", "origin", "release:release")
    git(repo, "fetch", "-q", "origin")
    git(repo, "branch", "-D", "release")
    git(repo, "tag", "-d", "v1")
    release_refused(repo, "v2", "refs/remotes/origin/release")


def test_73_hard_assets_is_never_a_docs_path(tmp_path):
    first = _rrule(["README.md", "hard-assets.toml", "assets/**"], True, docs=True)
    manifest = rel_manifest(first=first, unpublished=[".ai/**", "docs/**", "private/**"], published=["LICENSE"])
    repo, v1 = docs_world_v1(tmp_path, manifest=manifest)
    edit(repo, {"hard-assets.toml": manifest + "# edited\n", "README.md": "readme\nmore\n"})
    plan = plan_docs_release(repo)
    assert [c.path for c in plan.changes] == ["README.md"]
    assert plan.held == ["hard-assets.toml"]
    sha = apply_docs_release(plan)
    assert blob(repo, sha, "hard-assets.toml") == blob(repo, v1, "hard-assets.toml")


# =============================================================================================
# promote publish (Milestone 18)
# =============================================================================================

from delta_console.satellite import Publish, apply_publish, plan_publish  # noqa: E402


@pytest.fixture(autouse=True)
def _no_follow_tags_config(monkeypatch, tmp_path):
    """Every publish test starts from a git configuration of its own, never the machine's."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig-empty"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def remote_refs(bare: Path) -> dict[str, str]:
    out = git(bare, "for-each-ref", "--format=%(refname) %(objectname)").stdout
    return dict(line.split(" ") for line in out.splitlines())


def pub_sat(tmp_path, *, tags=("v1",), manifest=None, name="psat"):
    """A satellite with a bare `origin`, released under each of `tags` (nothing pushed)."""
    repo, p = rel_sat(tmp_path, name=name, manifest=manifest)
    bare = _bare(tmp_path, repo)
    shas = {}
    for at, tag in enumerate(tags):
        if at:
            edit(repo, {"LICENSE": f"mit{at}\n"})
        shas[tag] = release_as(repo, tag)
    return repo, bare, shas


def tag_object(repo: Path, tag: str) -> str:
    return git(repo, "rev-parse", f"refs/tags/{tag}").stdout.strip()


def publish_refused(repo: Path, bare: Path, tag, text: str, remote: str = "origin") -> str:
    before = (untouched(repo), remote_refs(bare))
    with pytest.raises(ValueError) as caught:
        plan_publish(repo, tag, remote)
    assert text in str(caught.value)
    assert (untouched(repo), remote_refs(bare)) == before
    return str(caught.value)


def _publish(repo: Path, tag, remote: str = "origin"):
    return apply_publish(plan_publish(repo, tag, remote))


# --- the data ----------------------------------------------------------------------------------


def _manual(tag="v1", **kw):
    fields = dict(
        repo=Path("/r"), tag=tag, remote="origin", release="release", published_branch="release",
        tip="a" * 40, tag_object="b" * 40, remote_branch=None, remote_tag=None,
    )
    fields.update(kw)
    return Publish(**fields)


def test_19_publish_by_value():
    plan = _manual(published_branch="main")
    assert plan.refspecs() == ["refs/heads/release:refs/heads/main", "refs/tags/v1:refs/tags/v1"]
    assert plan.argv() == [
        "git", "push", "--atomic", "--no-follow-tags", "origin",
        "refs/heads/release:refs/heads/main", "refs/tags/v1:refs/tags/v1",
    ]
    assert plan.remote_url == ""
    assert not plan.published
    assert not _manual(remote_branch="a" * 40).published
    assert not _manual(remote_tag="b" * 40).published
    assert not _manual(remote_branch="c" * 40, remote_tag="b" * 40).published
    assert not _manual(remote_branch="a" * 40, remote_tag="c" * 40).published
    assert _manual(remote_branch="a" * 40, remote_tag="b" * 40).published
    with pytest.raises(Exception):
        plan.tip = "x"


def test_75_branch_only_publish_by_value():
    plan = _manual(tag=None, tag_object=None)
    assert plan.refspecs() == ["refs/heads/release:refs/heads/release"]
    assert plan.argv() == ["git", "push", "--atomic", "--no-follow-tags", "origin", "refs/heads/release:refs/heads/release"]
    assert not plan.published
    assert _manual(tag=None, tag_object=None, remote_branch="a" * 40).published
    assert not _manual(tag=None, tag_object=None, remote_branch="c" * 40).published


# --- 19: the publish ---------------------------------------------------------------------------


def test_19_a_release_arrives_as_the_branch_and_the_tag_alone(tmp_path):
    repo, bare, shas = pub_sat(tmp_path)
    git(repo, "config", "push.followTags", "true")
    git(repo, "tag", "-a", "other", "-m", "other", shas["v1"])
    git(repo, "tag", "wip", git(repo, "rev-parse", "main").stdout.strip())
    plan = plan_publish(repo, "v1", "origin")
    assert (plan.tip, plan.tag_object, plan.remote_branch, plan.remote_tag) == (
        shas["v1"], tag_object(repo, "v1"), None, None,
    )
    assert plan.remote_url == str(bare)
    changes = apply_publish(plan)
    assert remote_refs(bare) == {
        "refs/heads/release": shas["v1"],
        "refs/tags/v1": tag_object(repo, "v1"),
    }
    assert changes == [
        ("refs/heads/release", "(none)", shas["v1"]),
        ("refs/tags/v1", "(none)", tag_object(repo, "v1")),
    ]
    assert tag_object(repo, "v1") != shas["v1"]
    assert plan_publish(repo, "v1", "origin").published


def test_19_a_second_publish_of_the_same_tag_changes_nothing(tmp_path):
    repo, bare, shas = pub_sat(tmp_path)
    _publish(repo, "v1")
    before = remote_refs(bare)
    again = plan_publish(repo, "v1", "origin")
    assert again.published
    assert (again.remote_branch, again.remote_tag) == (shas["v1"], tag_object(repo, "v1"))
    assert remote_refs(bare) == before


def test_19_a_published_branch_of_main_puts_the_release_tip_at_the_remotes_main(tmp_path):
    manifest = rel_manifest(satellite='published_branch = "main"\n')
    repo, bare, shas = pub_sat(tmp_path, manifest=manifest)
    plan = plan_publish(repo, "v1", "origin")
    assert plan.refspecs()[0] == "refs/heads/release:refs/heads/main"
    changes = apply_publish(plan)
    refs = remote_refs(bare)
    assert refs["refs/heads/main"] == shas["v1"]
    assert "refs/heads/release" not in refs
    assert refs["refs/heads/main"] != git(repo, "rev-parse", "main").stdout.strip()
    assert changes[0] == ("refs/heads/main", "(none)", shas["v1"])


def test_19_an_older_releases_tag_is_pushed_alone_to_a_branch_already_at_the_tip(tmp_path):
    repo, bare, shas = pub_sat(tmp_path, tags=("v1", "v2"))
    _publish(repo, "v2")
    before = remote_refs(bare)
    plan = plan_publish(repo, "v1", "origin")
    assert (plan.remote_branch, plan.remote_tag) == (shas["v2"], None)
    changes = apply_publish(plan)
    assert remote_refs(bare) == {**before, "refs/tags/v1": tag_object(repo, "v1")}
    assert ("refs/tags/v1", "(none)", tag_object(repo, "v1")) in changes
    assert ("refs/heads/release", shas["v2"], shas["v2"]) in changes


def test_19_old_and_new_values_are_returned_for_a_moved_branch(tmp_path):
    repo, bare, shas = pub_sat(tmp_path, tags=("v1", "v2"))
    git(repo, "push", "-q", "origin", f"{shas['v1']}:refs/heads/release")
    plan = plan_publish(repo, "v2", "origin")
    assert apply_publish(plan) == [
        ("refs/heads/release", shas["v1"], shas["v2"]),
        ("refs/tags/v2", "(none)", tag_object(repo, "v2")),
    ]


def test_19_a_remote_whose_update_hook_rejects_tags_receives_neither_ref(tmp_path):
    repo, bare, shas = pub_sat(tmp_path)
    hook = bare / "hooks" / "update"
    hook.write_text('#!/bin/sh\ncase "$1" in refs/tags/*) exit 1;; esac\nexit 0\n')
    hook.chmod(0o755)
    plan = plan_publish(repo, "v1", "origin")
    with pytest.raises(RuntimeError, match=r"nothing published \(the push is atomic\)"):
        apply_publish(plan)
    assert remote_refs(bare) == {}


def test_19_a_publish_flag_free_manifest_publishes_as_any_other(tmp_path):
    repo, bare, shas = pub_sat(tmp_path)
    assert "hard-assets.toml" not in names(repo, "release")
    assert plan_publish(repo, "v1", "origin").published_branch == "release"


def test_19_no_remote_at_all_is_refused(tmp_path):
    repo, p = rel_sat(tmp_path)
    release_as(repo, "v1")
    before = untouched(repo)
    with pytest.raises(ValueError, match="has no remote") as caught:
        plan_publish(repo, "v1", "origin")
    assert str(repo) in str(caught.value) and "the console never does" in str(caught.value)
    assert untouched(repo) == before
    assert git(repo, "remote").stdout == ""


def test_19_an_unknown_remote_is_refused_naming_the_remotes_it_has(tmp_path):
    repo, bare, _ = pub_sat(tmp_path)
    text = publish_refused(repo, bare, "v1", "origin", remote="nowhere")
    assert "nowhere" in text


def test_19_a_missing_release_branch_or_tag_is_refused(tmp_path):
    repo, bare, shas = pub_sat(tmp_path)
    publish_refused(repo, bare, "v9", "v9")
    git(repo, "branch", "-m", "release", "elsewhere")
    publish_refused(repo, bare, "v1", "release")


def test_19_a_tag_off_the_release_branch_is_refused(tmp_path):
    repo, bare, shas = pub_sat(tmp_path)
    git(repo, "tag", "-a", "v9", "-m", "v9", "main")
    text = publish_refused(repo, bare, "v9", "tag v9 is not on release")
    assert text == "tag v9 is not on release"


def test_19_the_remotes_tag_at_another_commit_is_refused(tmp_path):
    repo, bare, shas = pub_sat(tmp_path, tags=("v1", "v2"))
    git(repo, "push", "-q", "origin", f"{shas['v2']}:refs/tags/v1")
    text = publish_refused(
        repo, bare, "v1",
        f"remote origin already has the tag v1 at {shas['v2']}: a published tag is never moved",
    )
    assert text.endswith("a published tag is never moved")


def test_19_another_annotated_tag_object_on_the_same_commit_is_refused(tmp_path):
    repo, bare, shas = pub_sat(tmp_path)
    git(repo, "tag", "-a", "twin", "-m", "twin", shas["v1"])
    twin = tag_object(repo, "twin")
    assert twin != tag_object(repo, "v1")
    git(repo, "push", "-q", "origin", "refs/tags/twin:refs/tags/v1")
    publish_refused(
        repo, bare, "v1",
        f"remote origin already has the tag v1 at {twin}: a published tag is never moved",
    )


def test_19_a_non_fast_forward_is_refused(tmp_path):
    repo, bare, shas = pub_sat(tmp_path)
    git(repo, "push", "-q", "--force", "origin", "main:release")
    publish_refused(repo, bare, "v1", "is not an ancestor of release")


def test_19_a_remote_tip_this_repository_lacks_is_refused(tmp_path):
    repo, bare, shas = pub_sat(tmp_path)
    other = init_repo(tmp_path / "other", commit=False)
    put(other, "x.txt", "x\n")
    foreign = commit_all(other, "foreign")
    git(other, "push", "-q", str(bare), f"{foreign}:refs/heads/release")
    text = publish_refused(
        repo, bare, "v1",
        f"remote origin is at {foreign} which {repo} does not hold: fetch origin and look first",
    )
    assert text.endswith("fetch origin and look first")


def test_19_the_tag_published_without_the_branch_is_refused(tmp_path):
    repo, bare, shas = pub_sat(tmp_path)
    git(repo, "push", "-q", "origin", "refs/tags/v1:refs/tags/v1")
    publish_refused(repo, bare, "v1", "publish the newest release's tag")


def test_19_the_tag_published_with_the_branch_behind_the_tip_is_refused(tmp_path):
    repo, bare, shas = pub_sat(tmp_path, tags=("v1", "v2"))
    git(repo, "push", "-q", "origin", f"{shas['v1']}:refs/heads/release", "refs/tags/v1:refs/tags/v1")
    publish_refused(repo, bare, "v1", "publish the newest release's tag")


def test_19_the_branch_published_without_the_tag_is_refused(tmp_path):
    repo, bare, shas = pub_sat(tmp_path)
    git(repo, "push", "-q", "origin", "release:release")
    publish_refused(repo, bare, "v1", "remote origin changed outside promote publish")


def test_19_a_tag_behind_the_tip_with_the_branch_at_the_tip_is_planned(tmp_path):
    repo, bare, shas = pub_sat(tmp_path, tags=("v1", "v2"))
    git(repo, "push", "-q", "origin", "release:release")
    assert not plan_publish(repo, "v1", "origin").published


def test_19_a_bad_published_branch_name_is_refused(tmp_path):
    manifest = rel_manifest(satellite='published_branch = "bad..name"\n')
    repo, bare, _ = pub_sat(tmp_path, manifest=manifest)
    publish_refused(repo, bare, "v1", "published_branch")


# --- 67, 68 ------------------------------------------------------------------------------------


def test_67_satellite_renders_nothing_and_pushes_only_through_argv():
    source = Path(satellite.__file__).read_text()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not any(a.name.split(".")[0] == "rich" for a in node.names)
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "rich"
    assert "import rich" not in source and "from rich" not in source
    assert source.count('"push"') == 1
    assert "'push'" not in source


class _Spy:
    def __init__(self, real, *, readback=None):
        self.real, self.calls, self.readback = real, [], readback

    def __call__(self, argv, *a, **k):
        self.calls.append((list(argv), k))
        if self.readback is not None and list(argv)[:2] == ["git", "ls-remote"]:
            return self.readback(argv, k)
        return self.real(argv, *a, **k)


def test_68_apply_publish_runs_one_push_and_reads_back_with_the_push_timeout(tmp_path, monkeypatch):
    repo, bare, shas = pub_sat(tmp_path)
    plan = plan_publish(repo, "v1", "origin")
    spy = _Spy(subprocess.run)
    monkeypatch.setattr(satellite.subprocess, "run", spy)
    apply_publish(plan)
    pushes = [(a, k) for a, k in spy.calls if a[:2] == ["git", "push"]]
    assert len(pushes) == 1
    argv, kwargs = pushes[0]
    assert argv == plan.argv()
    assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["timeout"] == 300
    reads = [(a, k) for a, k in spy.calls if a[:2] == ["git", "ls-remote"]]
    assert reads and all(k["timeout"] == 300 for _, k in reads)
    assert len(spy.calls) == 1 + len(reads)
    assert not {"--force", "--tags", "--all", "--mirror", "--follow-tags", "-f"} & set(argv)
    assert not any(spec.startswith("+") for spec in plan.refspecs())


def test_68_planning_reads_the_remote_with_the_push_timeout(tmp_path, monkeypatch):
    repo, bare, shas = pub_sat(tmp_path)
    spy = _Spy(subprocess.run)
    monkeypatch.setattr(satellite.subprocess, "run", spy)
    plan_publish(repo, "v1", "origin")
    reads = [k for a, k in spy.calls if a[:2] == ["git", "ls-remote"]]
    assert len(reads) == 1 and reads[0]["timeout"] == 300
    assert not any(a[:2] == ["git", "push"] for a, _ in spy.calls)


# --- 75: the branch-only publish ---------------------------------------------------------------


def branch_world(tmp_path, name="bsat"):
    """`v1` published with its tag, and a docs release on top."""
    repo, v1 = docs_world_v1(tmp_path, name=name)
    bare = _bare(tmp_path, repo)
    _publish(repo, "v1")
    edit(repo, {"README.md": "readme\nmore\n"})
    docs = apply_docs_release(plan_docs_release(repo))
    return repo, bare, v1, docs


def test_75a_the_branch_alone_is_pushed_fast_forward(tmp_path):
    repo, bare, v1, docs = branch_world(tmp_path)
    plan = plan_publish(repo, None, "origin")
    assert plan.argv() == [
        "git", "push", "--atomic", "--no-follow-tags", "origin", "refs/heads/release:refs/heads/release",
    ]
    assert (plan.tag, plan.tag_object, plan.remote_tag, plan.remote_branch) == (None, None, None, v1)
    assert not plan.published
    tag_before = remote_refs(bare)["refs/tags/v1"]
    assert apply_publish(plan) == [("refs/heads/release", v1, docs)]
    assert remote_refs(bare) == {"refs/heads/release": docs, "refs/tags/v1": tag_before}
    assert plan_publish(repo, None, "origin").published


def test_75b_no_published_branch_names_the_tag_to_publish(tmp_path):
    repo, v1 = docs_world_v1(tmp_path)
    bare = _bare(tmp_path, repo)
    edit(repo, {"README.md": "readme\nmore\n"})
    apply_docs_release(plan_docs_release(repo))
    publish_refused(repo, bare, None, f"{v1[:12]} on release is a release, not a docs release, and origin lacks it: "
                    "publish it with its tag (promote publish --tag v1 --remote origin)")


def test_75c_an_unpublished_tagged_release_under_a_later_docs_release_is_refused(tmp_path):
    repo, bare, v1, docs = branch_world(tmp_path)
    edit(repo, {"LICENSE": "mit-b\n"})
    v2 = release_as(repo, "v2")
    edit(repo, {"README.md": "readme\nmore\nmore\n"})
    apply_docs_release(plan_docs_release(repo))
    publish_refused(
        repo, bare, None,
        f"{v2[:12]} on release is a release, not a docs release, and origin lacks it: "
        "publish it with its tag (promote publish --tag v2 --remote origin)",
    )


def test_75d_a_remote_branch_force_moved_to_the_working_branch_is_refused(tmp_path):
    repo, bare, v1, docs = branch_world(tmp_path)
    git(repo, "push", "-q", "--force", "origin", "main:release")
    publish_refused(repo, bare, None, "is not an ancestor of release")


def test_75_an_untagged_release_commit_without_a_tag_names_the_placeholder(tmp_path):
    repo, bare, v1, docs = branch_world(tmp_path)
    git(repo, "tag", "-d", "v1")
    edit(repo, {"LICENSE": "mit-c\n"})
    v3 = release_as(repo, "v3")
    git(repo, "tag", "-d", "v3")
    text = publish_refused(repo, bare, None, f"{v3[:12]} on release is a release")
    assert "promote publish --tag <tag> --remote origin" in text


# --- 82: the release remote --------------------------------------------------------------------


def test_82b_a_release_remote_refuses_another_remote_before_reading_any(tmp_path, monkeypatch):
    manifest = rel_manifest(satellite='release_remote = "public"\n')
    repo, p = rel_sat(tmp_path, manifest=manifest)
    origin = _bare(tmp_path, repo)
    public = tmp_path / "public.git"
    subprocess.run(["git", "init", "--bare", "-q", str(public)], check=True, timeout=10)
    git(repo, "remote", "add", "public", str(public))
    release_as(repo, "v1")
    monkeypatch.setattr(satellite, "_ls_remote", lambda *a, **k: pytest.fail("a remote was read"))
    before = (untouched(repo), remote_refs(origin), remote_refs(public))
    with pytest.raises(ValueError) as caught:
        plan_publish(repo, "v1", "origin")
    assert str(caught.value) == (
        "--remote origin is not this repository's release remote public "
        "([satellite] release_remote in hard-assets.toml)"
    )
    assert (untouched(repo), remote_refs(origin), remote_refs(public)) == before
    monkeypatch.undo()
    assert plan_publish(repo, "v1", "public").remote_url == str(public)


# --- 84: a read-back that fails ----------------------------------------------------------------


def _failing_readback(monkeypatch, plan, readback):
    monkeypatch.setattr(satellite.subprocess, "run", _Spy(subprocess.run, readback=readback))
    return plan


def _readback_case(tmp_path, monkeypatch, readback, error):
    repo, bare, shas = pub_sat(tmp_path)
    plan = plan_publish(repo, "v1", "origin")
    _failing_readback(monkeypatch, plan, readback)
    with pytest.raises(RuntimeError) as caught:
        apply_publish(plan)
    assert str(caught.value) == (
        f"the push to origin succeeded, but reading it back failed: {error}; check it with "
        "`git ls-remote origin refs/heads/release refs/tags/v1` "
        "(a second promote publish pushes nothing once the remote holds them)"
    )
    monkeypatch.undo()
    assert remote_refs(bare)["refs/heads/release"] == shas["v1"]
    assert plan_publish(repo, "v1", "origin").published


def test_84_a_read_back_that_exits_128(tmp_path, monkeypatch):
    _readback_case(
        tmp_path, monkeypatch,
        lambda argv, k: subprocess.CompletedProcess(argv, 128, b"", b"host unreachable\n"),
        "host unreachable",
    )


def test_84_a_read_back_that_times_out(tmp_path, monkeypatch):
    exc = subprocess.TimeoutExpired(["git", "ls-remote"], 300)

    def fail(argv, k):
        raise exc

    _readback_case(tmp_path, monkeypatch, fail, str(exc))


def test_84_a_read_back_that_raises_oserror(tmp_path, monkeypatch):
    exc = OSError("no git here")

    def fail(argv, k):
        raise exc

    _readback_case(tmp_path, monkeypatch, fail, str(exc))


def test_84_a_read_back_that_differs_raises(tmp_path, monkeypatch):
    repo, bare, shas = pub_sat(tmp_path)
    plan = plan_publish(repo, "v1", "origin")
    stale = f"{'0' * 39}1\trefs/heads/release\n{tag_object(repo, 'v1')}\trefs/tags/v1\n".encode()
    monkeypatch.setattr(
        satellite.subprocess, "run",
        _Spy(subprocess.run, readback=lambda argv, k: subprocess.CompletedProcess(argv, 0, stale, b"")),
    )
    with pytest.raises(RuntimeError, match="refs/heads/release reads back as"):
        apply_publish(plan)


# --- 85: a remote pushed to another address ----------------------------------------------------


def _other_bare(tmp_path):
    other = tmp_path / "other.git"
    subprocess.run(["git", "init", "--bare", "-q", str(other)], check=True, timeout=10)
    return other


def _address_message(remote_url, push_urls):
    return (
        f"origin is read at {remote_url} but pushed to {push_urls}: the checks would not be of the "
        "repository published to; give it one URL (git remote -v shows them)"
    )


def _split_address(tmp_path, how):
    repo, bare, shas = pub_sat(tmp_path)
    other = _other_bare(tmp_path)
    if how == "pushurl":
        git(repo, "remote", "set-url", "--push", "origin", str(other))
        return repo, bare, str(other)
    if how == "second-url":
        git(repo, "remote", "set-url", "--add", "--push", "origin", str(bare))
        git(repo, "remote", "set-url", "--add", "--push", "origin", str(other))
        return repo, bare, f"{bare}, {other}"
    git(repo, "config", f"url.{other}/.pushInsteadOf", f"{bare.parent}/")
    return repo, bare, f"{other}/{bare.name}"


@pytest.mark.parametrize("how", ["pushurl", "second-url", "push-instead-of"])
@pytest.mark.parametrize("tag", ["v1", None])
def test_85_a_remote_pushed_to_another_address_is_refused_unread(tmp_path, monkeypatch, how, tag):
    repo, bare, pushed_to = _split_address(tmp_path, how)
    monkeypatch.setattr(satellite, "_ls_remote", lambda *a, **k: pytest.fail("the remote was read"))
    with pytest.raises(ValueError) as caught:
        plan_publish(repo, tag, "origin")
    assert str(caught.value) == _address_message(str(bare), pushed_to)
    assert remote_refs(bare) == {}


def test_85_a_push_url_equal_to_the_fetch_url_is_planned(tmp_path):
    repo, bare, shas = pub_sat(tmp_path)
    git(repo, "remote", "set-url", "--push", "origin", str(bare))
    assert plan_publish(repo, "v1", "origin").remote_url == str(bare)
