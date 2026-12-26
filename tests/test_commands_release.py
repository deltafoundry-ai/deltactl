"""`promote satellite` and `promote records`: dispatch, flags, dry-run output and literal rendering.

Real temporary git repositories; no push, no suite, no container, no network.
"""

import builtins
import os
import sys
from pathlib import Path

import pytest

from delta_console import satellite
from delta_console.cli import build_parser, discover_commands, main, parse_arguments
from delta_console.commands import release
from delta_console.satellite import BuildRecords, CarryFile, SatelliteManifest, SatellitePromotion
from tests.gitrepo import git, head, snapshot

BUILD = "b1"
DIRECTORY = f".ai/reports/builds/{BUILD}"

RULES = """
[[rule]]
paths = [".ai/reports/builds/**"]
promote = "carry"
source = "parent"
publish = false
reason = "a build's records stay private"

[[rule]]
paths = ["README.md", "hard-assets.toml", "scripts/**", ".ai/**", "docs/**"]
promote = "carry"
source = "parent"
publish = false
reason = "the repository's own"

[[rule]]
paths = ["pkg/**", "delta_console/**", "tests/test_*.py"]
promote = "drop"
source = "build"
publish = true
reason = "the build's"
"""

MANIFEST = '[satellite]\nthreshold = "v1"\n' + RULES

RECORD_FILES = {
    ".ai/milestones/MILESTONE_1.md": "m1\n",
    ".ai/milestones/MILESTONE_PLAN_Alpha.md": "plan\n",
    ".ai/RETROSPECTIVE.md": "retro\n",
}


@pytest.fixture(autouse=True)
def _terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)



def init_repo(path: Path, *, commit: bool = False) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.invalid")
    return path

def _put(root: Path, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def _commit(root: Path, message: str, *trailers: str) -> str:
    git(root, "add", "-A")
    args = ["commit", "--allow-empty", "-m", message]
    for trailer in trailers:
        args += ["-m", trailer]
    git(root, *args)
    return head(root)


class World:
    def __init__(self, tmp_path: Path, *, sat_files=None, build_files=None, close=True):
        self.fw = tmp_path / "fw"
        self.sat = init_repo(tmp_path / "sat", commit=False)
        files = {
            "hard-assets.toml": MANIFEST,
            "README.md": "sat\n",
            "pkg/replace.py": "old\n",
            "pkg/gone.py": "gone\n",
            **(sat_files or {}),
        }
        for rel, text in files.items():
            _put(self.sat, rel, text)
        self.source = _commit(self.sat, "base")
        if close:
            _commit(self.sat, "close", f"Close-Packet: {BUILD}")
        self.bd = init_repo(self.fw / "data" / BUILD, commit=False)
        for rel, text in {
            "pkg/replace.py": "new\n",
            "pkg/added.py": "added\n",
            ".ai/source_root": str(self.sat),
            **(build_files or {}),
        }.items():
            _put(self.bd, rel, text)
        _commit(self.bd, "build")
        _commit(self.bd, "plan: Alpha", f"Source-Commit: {self.source}")

    def argv(self, *words: str, repo: bool = True) -> list[str]:
        argv = ["promote", *words, "--build", BUILD, "--framework-root", str(self.fw)]
        return argv + (["--repo", str(self.sat)] if repo else [])


def _lines(capsys) -> list[str]:
    return capsys.readouterr().out.splitlines()


# --- Registration and flags ------------------------------------------------------------------


def test_58_yes_and_dash_y_parse(tmp_path):
    base = ["promote", "satellite", "--build", "b", "--framework-root", str(tmp_path)]
    assert parse_arguments([*base, "--yes"]).yes is True
    assert parse_arguments([*base, "-y"]).yes is True
    args = parse_arguments(base)
    assert (args.yes, args.dry_run, args.repo, args.build) == (False, False, None, "b")
    assert args._handler is release.handle_promote_satellite


def test_records_flags(tmp_path):
    args = parse_arguments(["promote", "records", "--build", "b", "--dry-run", "--repo", str(tmp_path)])
    assert (args.dry_run, args.repo, args._handler) == (True, tmp_path, release.handle_promote_records)
    with pytest.raises(SystemExit):
        parse_arguments(["promote", "records", "--build", "b", "--yes"])


def test_build_is_required():
    with pytest.raises(SystemExit):
        parse_arguments(["promote", "satellite"])


def test_register_never_assumes_promote_made_the_group():
    parser, registry = build_parser()
    release.register(registry)
    assert {"records", "satellite"} <= set(registry.group("promote").names())
    parser, registry = build_parser()
    discover_commands(registry)
    assert {"records", "satellite", "gaps", "build"} <= set(registry.group("promote").names())


# --- The repository resolver -----------------------------------------------------------------


def test_repo_given_is_resolved_with_no_git_call(tmp_path, monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("git called")

    monkeypatch.setattr(release.subprocess, "run", refuse)
    assert release._satellite_repo(tmp_path / "x" / ".." ) == tmp_path.resolve()


def test_36_promote_satellite_run_from_a_subdirectory_reads_the_git_top_level(tmp_path, monkeypatch, capsys):
    w = World(tmp_path)
    (w.sat / "docs").mkdir()
    monkeypatch.chdir(w.sat / "docs")
    assert main(w.argv("satellite", "--dry-run", repo=False)) == 0
    assert f"Repository: {w.sat.resolve()}" in _lines(capsys)


def test_resolver_outside_a_repository_raises_and_never_uses_the_cwd(tmp_path, monkeypatch):
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(plain)
    with pytest.raises(ValueError):
        release._satellite_repo(None)


def test_outside_a_repository_the_command_exits_2(tmp_path, monkeypatch, capsys):
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(plain)
    assert main(["promote", "records", "--build", BUILD, "--framework-root", str(tmp_path)]) == 2
    assert "error:" in capsys.readouterr().err


# --- promote satellite -----------------------------------------------------------------------


def test_2_and_49_dry_run_lists_triage_and_threshold(tmp_path, capsys):
    w = World(tmp_path)
    _put(w.sat, "scripts/loose a.sh", "mine\n")
    _put(w.sat, "scripts/loose_b.sh", "mine\n")
    before = snapshot(w.sat)
    assert main(w.argv("satellite", "--dry-run")) == 0
    lines = _lines(capsys)
    assert snapshot(w.sat) == before
    assert f"Build: {BUILD}" in lines
    assert f"Repository: {w.sat.resolve()}" in lines
    assert "Working branch: main" in lines
    assert "Threshold: v1 (the Operator's call)" in lines
    assert f"Build HEAD: {head(w.bd)}" in lines
    assert f"Close packet: {git(w.sat, 'rev-parse', 'HEAD').stdout.strip()}" in lines
    assert f"plan source {w.source} (Plan-Source)" in lines
    assert "Triage: 2 file(s) the carry deletes or replaces under build-owned paths" in lines
    assert lines.index("delete  pkg/gone.py") < lines.index("replace pkg/replace.py")
    assert "pkg/added.py" not in "\n".join(lines).replace("carry:", "")
    assert "2 untracked file(s) under repository-owned paths, never staged:" in lines
    assert "left untracked scripts/loose a.sh" in lines
    assert "left untracked scripts/loose_b.sh" in lines
    assert "carry: 1 added, 1 replaced, 1 deleted, 0 unchanged" in lines
    assert "Records: none" in lines
    assert lines[-1] == "dry run — nothing written"


def test_dry_run_without_a_plan_source_says_why(tmp_path, capsys):
    w = World(tmp_path)
    git(w.bd, "commit", "--allow-empty", "-m", "plan: Beta")
    assert main(w.argv("satellite", "--dry-run")) == 0
    out = "\n".join(_lines(capsys))
    assert 'no Plan-Source: Beta records no Source-Commit; a release publishes the publish = "plan" paths as the promotion holds them' in out


def test_80e_dry_run_prints_the_records(tmp_path, capsys):
    w = World(tmp_path, build_files={".ai/RETROSPECTIVE.md": "retro\n"})
    assert main(w.argv("satellite", "--dry-run")) == 0
    lines = _lines(capsys)
    assert f"Records: 1 file(s) under {DIRECTORY}" in lines
    assert f"  record {DIRECTORY}/RETROSPECTIVE.md" in lines


def test_a_live_run_with_yes_promotes_and_prints_the_sha(tmp_path, capsys):
    w = World(tmp_path)
    assert main(w.argv("satellite", "-y")) == 0
    lines = _lines(capsys)
    assert head(w.sat) in lines
    assert lines[-1] == (
        "Next: the satellite's own check on the promoted tree (its persona names it), "
        f"then deltactl promote release --tag <tag> --repo {w.sat.resolve()}"
    )
    assert (w.sat / "pkg/replace.py").read_text() == "new\n"
    assert git(w.sat, "status", "--porcelain").stdout == ""


def test_9_a_live_run_without_yes_off_a_terminal_exits_2_and_writes_nothing(tmp_path, capsys):
    w = World(tmp_path)
    before = snapshot(w.sat)
    assert main(w.argv("satellite")) == 2
    assert "non-interactive" in capsys.readouterr().err
    assert snapshot(w.sat) == before
    assert (w.sat / "pkg/replace.py").read_text() == "old\n"


def test_a_terminal_is_asked_and_yes_goes_ahead(tmp_path, monkeypatch, capsys):
    w = World(tmp_path)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    asked = []
    monkeypatch.setattr(builtins, "input", lambda prompt="": asked.append(prompt) or "y")
    assert main(w.argv("satellite")) == 0
    assert asked == [f"Promote {BUILD} into {w.sat.resolve()}? [y/N] "]
    assert (w.sat / "pkg/replace.py").read_text() == "new\n"


def test_a_terminal_answering_no_aborts_and_writes_nothing(tmp_path, monkeypatch, capsys):
    w = World(tmp_path)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(builtins, "input", lambda prompt="": "")
    before = snapshot(w.sat)
    assert main(w.argv("satellite")) == 2
    assert "Aborted by user" in capsys.readouterr().err
    assert snapshot(w.sat) == before


def test_yes_means_no_prompt_even_on_a_terminal(tmp_path, monkeypatch):
    w = World(tmp_path)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)

    def never(prompt=""):
        raise AssertionError("prompted")

    monkeypatch.setattr(builtins, "input", never)
    assert main(w.argv("satellite", "--yes")) == 0


def test_10_the_commit_is_made_with_no_delta_console_module_imported(tmp_path, monkeypatch):
    w = World(tmp_path)
    real = release.apply_promotion
    attempts = []

    class Refuse:
        def find_spec(self, name, path=None, target=None):
            if name == "delta_console" or name.startswith("delta_console."):
                attempts.append(name)
                raise ImportError(f"{name} is refused from apply_promotion on")
            return None

    def guarded(plan):
        saved = {k: v for k, v in sys.modules.items() if k == "delta_console" or k.startswith("delta_console.")}
        for name in saved:
            del sys.modules[name]
        finder = Refuse()
        sys.meta_path.insert(0, finder)
        try:
            return real(plan)
        finally:
            sys.meta_path.remove(finder)
            sys.modules.update(saved)

    monkeypatch.setattr(release, "apply_promotion", guarded)
    assert main(w.argv("satellite", "-y")) == 0
    assert attempts == []
    assert git(w.sat, "log", "-1", "--format=%(trailers:key=Promoted-Build,valueonly)").stdout.strip() == BUILD


def test_39a_the_dry_run_is_refused_for_an_unowned_file(tmp_path, capsys):
    fence = "```"
    contract = f"## 8.1 Owned\n\n{fence}\ndelta_console/a.py\n{fence}\n"
    w = World(
        tmp_path,
        sat_files={".ai/_directives/Alpha.contract.md": contract},
        build_files={"delta_console/a.py": "a = 1\n", "delta_console/c.py": "c = 1\n"},
    )
    before = snapshot(w.sat)
    assert main(w.argv("satellite", "--dry-run")) == 2
    assert "delta_console/c.py" in capsys.readouterr().err
    assert snapshot(w.sat) == before


def test_40a_the_dry_run_is_refused_for_an_edited_carried_file(tmp_path, capsys):
    w = World(tmp_path, build_files={"pkg/c1.py": "one\n"})
    blob = git(w.bd, "hash-object", "pkg/c1.py").stdout.strip()
    _put(w.bd, ".ai/carried", f"{blob}  pkg/c1.py\n")
    _put(w.bd, "pkg/c1.py", "edited\n")
    _commit(w.bd, "edit after the seed")
    before = snapshot(w.sat)
    assert main(w.argv("satellite", "--dry-run")) == 2
    assert f"carried path(s) changed in {BUILD} since its seed: pkg/c1.py" in capsys.readouterr().err
    assert snapshot(w.sat) == before


def test_a_missing_build_exits_2(tmp_path, capsys):
    w = World(tmp_path)
    argv = ["promote", "satellite", "--build", "ghost", "--framework-root", str(w.fw), "--repo", str(w.sat), "--dry-run"]
    assert main(argv) == 2
    assert f"no build ghost under {w.fw.resolve()}/data/" in capsys.readouterr().err


# --- promote records -------------------------------------------------------------------------


def test_81c_records_dry_run_then_live_then_rerun(tmp_path, capsys):
    w = World(tmp_path, build_files=RECORD_FILES)
    before = snapshot(w.sat)
    assert main(w.argv("records", "--dry-run")) == 0
    lines = _lines(capsys)
    assert snapshot(w.sat) == before
    assert f"Build: {BUILD}" in lines
    assert f"Repository: {w.sat.resolve()}" in lines
    assert "Working branch: main" in lines
    assert f"Close packet: {head(w.sat)}" in lines
    assert f"  record {DIRECTORY}/MILESTONE_1.md" in lines
    assert f"  record {DIRECTORY}/RETROSPECTIVE.md" in lines
    assert lines[-1] == "dry run — nothing written"

    assert main(w.argv("records")) == 0
    assert _lines(capsys)[-1] == f"Committed: {head(w.sat)}"
    assert git(w.sat, "log", "-1", "--format=%s").stdout.strip() == f"Add the milestones and retrospective of {BUILD}"

    assert main(w.argv("records")) == 2
    assert "nothing to add" in capsys.readouterr().err


def test_records_without_a_close_packet_exits_2(tmp_path, capsys):
    w = World(tmp_path, build_files=RECORD_FILES, close=False)
    assert main(w.argv("records", "--dry-run")) == 2
    assert f"no Close-Packet: {BUILD} commit" in capsys.readouterr().err


# --- 37: literal rendering -------------------------------------------------------------------

TRICKY = "docs/[abc]*.md"
STYLE = "[bold]x[/bold]"


def _fake_plan(monkeypatch, tmp_path):
    manifest = SatelliteManifest([], f"v{STYLE}", branch=f"br{STYLE}")
    fake = SatellitePromotion(
        build=f"bu{STYLE}",
        build_head="h" * 40,
        close_packet="c" * 40,
        plan_source="s" * 40,
        records=BuildRecords("b", tmp_path, DIRECTORY, [CarryFile(f"{DIRECTORY}/{TRICKY}", b"", 0o100644)]),
        replaced=[CarryFile(f"a/{TRICKY}", b"", 0o100644), CarryFile(f"a/{STYLE}", b"", 0o100644)],
        deleted=[f"z/{TRICKY}"],
        untracked=[f"u/{STYLE}"],
        manifest=manifest,
        repo=tmp_path,
    )
    monkeypatch.setattr(release, "plan_promotion", lambda *a: fake)
    monkeypatch.setattr(release, "resolve_framework_root", lambda arg: tmp_path)


def test_37_data_renders_literally_in_promote_satellite(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo[abc]*[bold]x"
    repo.mkdir()
    _fake_plan(monkeypatch, tmp_path)
    assert main(["promote", "satellite", "--build", "x", "--repo", str(repo), "--dry-run"]) == 0
    lines = _lines(capsys)
    assert f"Build: bu{STYLE}" in lines
    assert f"Repository: {repo.resolve()}" in lines
    assert f"Working branch: br{STYLE}" in lines
    assert f"Threshold: v{STYLE} (the Operator's call)" in lines
    assert f"replace a/{TRICKY}" in lines
    assert f"replace a/{STYLE}" in lines
    assert f"delete  z/{TRICKY}" in lines
    assert f"left untracked u/{STYLE}" in lines
    assert f"  record {DIRECTORY}/{TRICKY}" in lines


# =============================================================================================
# promote release (Milestone 17)
# =============================================================================================

import subprocess  # noqa: E402

from delta_console.satellite import Claim, DocsChange, DocsRelease, Release  # noqa: E402

REL_MANIFEST = (
    '[satellite]\nthreshold = "v1"\n'
    '\n[[rule]]\npaths = ["README.md", "assets/**"]\npromote = "carry"\nsource = "parent"\n'
    'publish = true\ndocs = true\nreason = "r"\n'
    '\n[[rule]]\npaths = ["hard-assets.toml", ".ai/**", "docs/**"]\npromote = "carry"\n'
    'source = "parent"\npublish = false\nreason = "r"\n'
    '\n[[rule]]\npaths = ["LICENSE"]\npromote = "carry"\nsource = "parent"\npublish = true\nreason = "r"\n'
    '\n[[rule]]\npaths = ["pkg/**"]\npromote = "drop"\nsource = "build"\npublish = true\nreason = "r"\n'
)


class Sat:
    def __init__(self, tmp_path: Path, *, build: str = "b1", name: str = "sat"):
        self.repo = init_repo(tmp_path / name)
        for rel, text in {
            "hard-assets.toml": REL_MANIFEST,
            "README.md": "readme\n",
            "LICENSE": "mit\n",
            "docs/x.md": "x\n",
            "assets/keep.svg": "<svg/>\n",
        }.items():
            _put(self.repo, rel, text)
        _commit(self.repo, "base")
        _put(self.repo, "pkg/a.py", "a\n")
        self.p = _commit(self.repo, "promote: b1's build-owned paths", f"Promoted-Build: {build}")

    def argv(self, *words: str, repo: bool = True) -> list[str]:
        return ["promote", "release", *words] + (["--repo", str(self.repo)] if repo else [])

    def edit(self, rel: str, text: str) -> str:
        _put(self.repo, rel, text)
        return _commit(self.repo, f"edit {rel}")


def _refs(repo: Path) -> str:
    return git(repo, "for-each-ref", "--format=%(refname) %(objectname)").stdout


def test_74_registration_and_flags(tmp_path):
    args = parse_arguments(["promote", "release", "--tag", "v1", "--repo", str(tmp_path), "--commit", "abc", "--dry-run"])
    assert (args.tag, args.docs, args.repo, args.commit, args.dry_run) == ("v1", False, tmp_path, "abc", True)
    assert args._handler is release._handle_release
    docs = parse_arguments(["promote", "release", "--docs"])
    assert (docs.tag, docs.docs, docs.repo, docs.commit, docs.dry_run) == (None, True, None, None, False)
    assert docs.framework_root is None
    assert parse_arguments(["promote", "release", "--docs", "--framework-root", "/x"]).framework_root == "/x"


def test_74_neither_tag_nor_docs_exits_2_naming_both(capsys):
    with pytest.raises(SystemExit) as exit_:
        main(["promote", "release"])
    assert exit_.value.code == 2
    err = capsys.readouterr().err
    assert "--tag" in err and "--docs" in err


def test_74_both_tag_and_docs_exit_2(capsys):
    with pytest.raises(SystemExit) as exit_:
        main(["promote", "release", "--tag", "v1", "--docs"])
    assert exit_.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


def test_74_docs_dry_run_prints_the_plan_and_writes_nothing(tmp_path, capsys):
    s = Sat(tmp_path)
    assert main(s.argv("--tag", "v1")) == 0
    capsys.readouterr()
    tip = git(s.repo, "rev-parse", "release").stdout.strip()
    _put(s.repo, "README.md", "readme\nmore\n")
    _put(s.repo, "LICENSE", "mit2\n")
    c = _commit(s.repo, "docs and license")
    before = snapshot(s.repo), _refs(s.repo)
    assert main(s.argv("--docs", "--dry-run")) == 0
    lines = _lines(capsys)
    assert (snapshot(s.repo), _refs(s.repo)) == before
    assert lines == [
        f"Repository: {s.repo.resolve()}",
        "Tag: none: a docs release",
        "Branch: main",
        "Release branch: release",
        f"Commit: {c}",
        f"Release tip: {tip}",
        "Docs paths changed: 1",
        "  changed README.md (+1 -0)",
        "Held for the next release: 1",
        "  LICENSE",
        "Claims:",
        "no references outside the published tree",
        "dry run — nothing written",
    ]


def test_74_a_live_docs_run_ends_with_the_release_line(tmp_path, capsys):
    s = Sat(tmp_path)
    assert main(s.argv("--tag", "v1")) == 0
    capsys.readouterr()
    c = s.edit("README.md", "readme\nmore\n")
    assert main(s.argv("--docs")) == 0
    sha = git(s.repo, "rev-parse", "release").stdout.strip()
    assert _lines(capsys)[-1] == f"released the docs of {c[:12]} as {sha} on release; no tag; nothing pushed"
    assert git(s.repo, "tag").stdout.split() == ["v1"]


def test_74_a_docs_with_none_held_says_none(tmp_path, capsys):
    s = Sat(tmp_path)
    main(s.argv("--tag", "v1"))
    s.edit("README.md", "readme\nmore\n")
    capsys.readouterr()
    assert main(s.argv("--docs", "--dry-run")) == 0
    lines = _lines(capsys)
    assert "Held for the next release: 0" in lines
    assert lines[lines.index("Held for the next release: 0") + 1] == "  none"


def test_74_a_docs_refusal_exits_2(tmp_path, capsys):
    s = Sat(tmp_path)
    assert main(s.argv("--docs")) == 2
    assert "has no release branch release" in capsys.readouterr().err


def test_tag_dry_run_prints_the_plan_and_writes_nothing(tmp_path, capsys):
    s = Sat(tmp_path)
    before = snapshot(s.repo), _refs(s.repo)
    assert main(s.argv("--tag", "v1", "--dry-run")) == 0
    lines = _lines(capsys)
    assert (snapshot(s.repo), _refs(s.repo)) == before
    assert lines == [
        f"Repository: {s.repo.resolve()}",
        "Tag: v1",
        "Branch: main",
        "Release branch: release",
        f"Commit: {s.p}",
        f"Promotion: {s.p} (b1)",
        "Published: 4 path(s)",
        "Release tip: none",
        "Claims:",
        "no references outside the published tree",
        "dry run — nothing written",
    ]


def test_tag_live_run_releases_and_pushes_nothing(tmp_path, capsys):
    s = Sat(tmp_path)
    assert main(s.argv("--tag", "v1")) == 0
    sha = git(s.repo, "rev-parse", "release").stdout.strip()
    assert _lines(capsys)[-1] == f"released v1 as {sha} on release; nothing pushed"
    assert git(s.repo, "rev-parse", "v1^{commit}").stdout.strip() == sha
    assert git(s.repo, "remote").stdout == ""


def test_16b_a_release_never_resolves_the_framework_root(tmp_path, monkeypatch, capsys):
    def refuse(*a, **k):
        raise AssertionError("framework root resolved")

    monkeypatch.setattr(release, "resolve_framework_root", refuse)
    s = Sat(tmp_path)
    assert main(s.argv("--tag", "v1", "--dry-run")) == 0
    assert main([*s.argv("--tag", "v1"), "--framework-root", str(tmp_path / "nowhere")]) == 0


def test_a_claim_is_printed_with_its_count_before_the_release(tmp_path, capsys):
    s = Sat(tmp_path)
    s.edit("README.md", "see `docs/x.md`\n")
    assert main(s.argv("--tag", "v1")) == 0
    lines = _lines(capsys)
    claim_at = lines.index("README.md:1: docs/x.md (unpublished path)")
    assert lines[claim_at + 1] == "1 reference(s) outside the published tree"
    assert lines[-1].startswith("released v1 as ")


def test_a_default_readme_that_is_absent_prints_its_unread_line(tmp_path, capsys):
    s = Sat(tmp_path)
    (s.repo / "README.md").unlink()
    c = _commit(s.repo, "no readme")
    assert main(s.argv("--tag", "v1", "--dry-run")) == 0
    lines = _lines(capsys)
    at = lines.index("Claims:")
    assert lines[at + 1] == f"README.md: not in the published tree of {c[:12]}; no claims read"
    assert lines[at + 2] == "no references outside the published tree"


def test_a_refusal_exits_2_with_every_ref_unchanged(tmp_path, capsys):
    s = Sat(tmp_path)
    git(s.repo, "tag", "v1", s.p)
    before = _refs(s.repo)
    assert main(s.argv("--tag", "v1")) == 2
    assert "already exists" in capsys.readouterr().err
    assert _refs(s.repo) == before


def test_18a_a_pushed_release_is_refused_in_the_dry_run(tmp_path, capsys):
    s = Sat(tmp_path)
    bare = tmp_path / "bare.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True, timeout=10)
    git(s.repo, "remote", "add", "origin", str(bare))
    assert main(s.argv("--tag", "v1")) == 0
    git(s.repo, "push", "-q", "origin", "release:release", "v1")
    git(s.repo, "branch", "-D", "release")
    git(s.repo, "tag", "-d", "v1")
    s.edit("LICENSE", "mit2\n")
    before = _refs(s.repo)
    capsys.readouterr()
    assert main(s.argv("--tag", "v2", "--dry-run")) == 2
    err = capsys.readouterr().err
    assert "refs/remotes/origin/release" in err and "git branch release refs/remotes/origin/release" in err
    assert _refs(s.repo) == before


def test_36_promote_release_run_from_a_subdirectory_reads_the_git_top_level(tmp_path, monkeypatch, capsys):
    s = Sat(tmp_path)
    monkeypatch.chdir(s.repo / "docs")
    assert main(s.argv("--tag", "v1", "--dry-run", repo=False)) == 0
    lines = _lines(capsys)
    assert f"Repository: {s.repo.resolve()}" in lines
    assert lines[-1] == "dry run — nothing written"


def test_27f_the_dry_run_prints_the_plan_source_line(tmp_path, capsys):
    s = Sat(tmp_path)
    plan_rule = '\n[[rule]]\npaths = [".ai/_directives/**"]\npromote = "carry"\nsource = "parent"\npublish = "plan"\nreason = "r"\n'
    repo = init_repo(tmp_path / "psat")
    _put(repo, "hard-assets.toml", REL_MANIFEST)
    _put(repo, ".ai/_directives/Alpha.md", "alpha v1\n")
    _put(repo, "README.md", "r\n")
    base = _commit(repo, "base")
    _put(repo, "pkg/a.py", "a\n")
    _commit(repo, "promote", f"Plan-Source: {base}\nPromoted-Build: b1")
    _put(repo, "hard-assets.toml", REL_MANIFEST.replace("\n[[rule]]", plan_rule + "\n[[rule]]", 1))
    _put(repo, ".ai/_directives/Alpha.md", "alpha v2\n")
    _commit(repo, "later")
    assert main(["promote", "release", "--tag", "v1", "--dry-run", "--repo", str(repo)]) == 0
    lines = _lines(capsys)
    assert f"1 of them from Plan-Source {base}, the commit the build was planned from" in lines


def test_29_the_dry_run_prints_the_plan_note(tmp_path, capsys):
    repo = init_repo(tmp_path / "nsat")
    plan_rule = '\n[[rule]]\npaths = [".ai/_directives/**"]\npromote = "carry"\nsource = "parent"\npublish = "plan"\nreason = "r"\n'
    _put(repo, "hard-assets.toml", REL_MANIFEST.replace("\n[[rule]]", plan_rule + "\n[[rule]]", 1))
    _put(repo, ".ai/_directives/Alpha.md", "alpha\n")
    _put(repo, "README.md", "r\n")
    p = _commit(repo, "promote", "Promoted-Build: b1")
    assert main(["promote", "release", "--tag", "v1", "--dry-run", "--repo", str(repo)]) == 0
    assert (
        f'the promotion {p[:12]} records no Plan-Source: the publish = "plan" paths are published as it holds them'
        in _lines(capsys)
    )


# --- 38: literal rendering ---------------------------------------------------------------------

MARKUP = "docs/[abc]*.md [bold]x[/bold]"


def test_38_a_build_with_markup_renders_as_given(tmp_path, capsys):
    s = Sat(tmp_path, build=MARKUP)
    assert main(s.argv("--tag", "v1", "--dry-run")) == 0
    assert f"Promotion: {s.p} ({MARKUP})" in _lines(capsys)


def test_38_every_value_of_a_tag_release_is_literal(tmp_path, monkeypatch, capsys):
    plan = Release(
        repo=tmp_path, tag=f"v{MARKUP}", branch=f"b{MARKUP}", release=f"r{MARKUP}",
        commit=f"c{MARKUP}", promotion=f"p{MARKUP}", build=f"x{MARKUP}", entries=[], tip=f"t{MARKUP}",
        claims=[Claim(f"f{MARKUP}", 1, f"k{MARKUP}", "home path")],
        claims_unread=[f"u{MARKUP}"], plan_source=f"s{MARKUP}", plan_entries=1,
    )
    monkeypatch.setattr(release, "plan_release", lambda *a, **k: plan)
    assert main(["promote", "release", "--tag", "v1", "--dry-run", "--repo", str(tmp_path)]) == 0
    text = capsys.readouterr().out
    for needle in (
        f"Tag: v{MARKUP}", f"Branch: b{MARKUP}", f"Release branch: r{MARKUP}", f"Commit: c{MARKUP}",
        f"Promotion: p{MARKUP} (x{MARKUP})", f"Release tip: t{MARKUP}", f"u{MARKUP}",
        f"f{MARKUP}:1: k{MARKUP} (home path)", f"from Plan-Source s{MARKUP}",
    ):
        assert needle in text


def test_38_every_value_of_a_docs_release_is_literal(tmp_path, monkeypatch, capsys):
    plan = DocsRelease(
        repo=tmp_path, branch=f"b{MARKUP}", release=f"r{MARKUP}", commit=f"c{MARKUP}",
        tip=f"t{MARKUP}", entries=[], changes=[DocsChange(f"docs/[abc]*.md", "changed", 1, 2)],
        held=[f"h{MARKUP}"],
    )
    monkeypatch.setattr(release, "plan_docs_release", lambda *a, **k: plan)
    assert main(["promote", "release", "--docs", "--dry-run", "--repo", str(tmp_path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    for needle in (
        f"Branch: b{MARKUP}", f"Release branch: r{MARKUP}", f"Commit: c{MARKUP}",
        f"Release tip: t{MARKUP}", "  changed docs/[abc]*.md (+1 -2)", f"  h{MARKUP}",
    ):
        assert needle in lines


# =============================================================================================
# promote publish (Milestone 18)
# =============================================================================================

from delta_console.satellite import Publish  # noqa: E402


@pytest.fixture(autouse=True)
def _own_git_config(monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig-empty"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


class PubSat(Sat):
    def __init__(self, tmp_path: Path, **kw):
        super().__init__(tmp_path, **kw)
        self.bare = tmp_path / "bare.git"
        subprocess.run(["git", "init", "--bare", "-q", str(self.bare)], check=True, timeout=10)
        git(self.repo, "remote", "add", "origin", str(self.bare))

    def publish(self, *words: str, repo: bool = True) -> list[str]:
        return ["promote", "publish", *words] + (["--repo", str(self.repo)] if repo else [])

    def remote_refs(self) -> dict[str, str]:
        out = git(self.bare, "for-each-ref", "--format=%(refname) %(objectname)").stdout
        return dict(line.split(" ") for line in out.splitlines())

    def release(self, tag: str) -> str:
        assert main(self.argv("--tag", tag)) == 0
        return git(self.repo, "rev-parse", f"{tag}^{{commit}}").stdout.strip()


def test_publish_registration_and_flags(tmp_path):
    args = parse_arguments(["promote", "publish", "--tag", "v1", "--remote", "origin", "--repo", str(tmp_path), "--dry-run"])
    assert (args.tag, args.remote, args.repo, args.dry_run) == ("v1", "origin", tmp_path, True)
    assert args._handler is release._handle_publish
    bare = parse_arguments(["promote", "publish", "--remote", "origin"])
    assert (bare.tag, bare.repo, bare.dry_run, bare.framework_root) == (None, None, False, None)
    assert parse_arguments(["promote", "publish", "--remote", "o", "--framework-root", "/x"]).framework_root == "/x"
    with pytest.raises(SystemExit):
        parse_arguments(["promote", "publish", "--tag", "v1"])


def test_19_the_dry_run_prints_both_refspecs_and_pushes_nothing(tmp_path, capsys):
    s = PubSat(tmp_path)
    sha = s.release("v1")
    obj = git(s.repo, "rev-parse", "refs/tags/v1").stdout.strip()
    capsys.readouterr()
    assert main(s.publish("--tag", "v1", "--remote", "origin", "--dry-run")) == 0
    assert _lines(capsys) == [
        f"Repository: {s.repo.resolve()}",
        f"Remote: origin ({s.bare})",
        f"release tip: {sha}, remote branch: now absent",
        f"Tag: v1 ({obj}), remote tag: now absent",
        "push: git push --atomic --no-follow-tags origin refs/heads/release:refs/heads/release refs/tags/v1:refs/tags/v1",
        "dry run — nothing pushed",
    ]
    assert s.remote_refs() == {}


def test_19_a_live_run_prints_old_and_new_and_a_rerun_is_already_published(tmp_path, capsys):
    s = PubSat(tmp_path)
    sha = s.release("v1")
    obj = git(s.repo, "rev-parse", "refs/tags/v1").stdout.strip()
    capsys.readouterr()
    assert main(s.publish("--tag", "v1", "--remote", "origin")) == 0
    lines = _lines(capsys)
    assert lines[-3:] == [
        f"refs/heads/release: (none) → {sha}",
        f"refs/tags/v1: (none) → {obj}",
        "published v1 to origin",
    ]
    assert s.remote_refs() == {"refs/heads/release": sha, "refs/tags/v1": obj}
    before = s.remote_refs()
    assert main(s.publish("--tag", "v1", "--remote", "origin")) == 0
    again = _lines(capsys)
    assert again[-1] == "already published: origin holds both refs; nothing pushed"
    assert not any(line.startswith("push:") for line in again)
    assert s.remote_refs() == before


def test_19_a_refusal_exits_2_and_pushes_nothing(tmp_path, capsys):
    s = PubSat(tmp_path)
    s.release("v1")
    capsys.readouterr()
    assert main(s.publish("--tag", "v1", "--remote", "nowhere")) == 2
    assert "nowhere" in capsys.readouterr().err
    assert s.remote_refs() == {}


def _docs_release(s: PubSat) -> str:
    s.edit("README.md", "readme\nmore\n")
    assert main(["promote", "release", "--docs", "--repo", str(s.repo)]) == 0
    return git(s.repo, "rev-parse", "release").stdout.strip()


def test_75e_the_branch_only_publish_prints_and_pushes_the_branch_alone(tmp_path, capsys):
    s = PubSat(tmp_path)
    v1 = s.release("v1")
    assert main(s.publish("--tag", "v1", "--remote", "origin")) == 0
    docs = _docs_release(s)
    tag_before = s.remote_refs()["refs/tags/v1"]
    capsys.readouterr()
    assert main(s.publish("--remote", "origin", "--dry-run")) == 0
    assert _lines(capsys) == [
        f"Repository: {s.repo.resolve()}",
        "Tag: none: the release branch alone",
        f"Remote: origin ({s.bare})",
        f"release tip: {docs}, remote branch: now {v1}",
        "push: git push --atomic --no-follow-tags origin refs/heads/release:refs/heads/release",
        "dry run — nothing pushed",
    ]
    assert s.remote_refs()["refs/heads/release"] == v1
    assert main(s.publish("--remote", "origin")) == 0
    assert _lines(capsys)[-2:] == [f"refs/heads/release: {v1} → {docs}", "published release to origin; no tag"]
    assert s.remote_refs() == {"refs/heads/release": docs, "refs/tags/v1": tag_before}
    assert main(s.publish("--remote", "origin")) == 0
    assert _lines(capsys)[-1] == "already published: origin holds the release branch; nothing pushed"


def test_75_a_release_the_remote_lacks_is_refused_with_exit_2(tmp_path, capsys):
    s = PubSat(tmp_path)
    s.release("v1")
    capsys.readouterr()
    assert main(s.publish("--remote", "origin")) == 2
    assert "promote publish --tag v1 --remote origin" in capsys.readouterr().err
    assert s.remote_refs() == {}


def test_82b_the_dry_run_prints_the_release_remote_and_another_is_refused(tmp_path, capsys):
    s = PubSat(tmp_path)
    _put(s.repo, "hard-assets.toml", REL_MANIFEST.replace('threshold = "v1"\n', 'threshold = "v1"\nrelease_remote = "public"\n'))
    _commit(s.repo, "release remote")
    s.release("v1")
    public = tmp_path / "public.git"
    subprocess.run(["git", "init", "--bare", "-q", str(public)], check=True, timeout=10)
    git(s.repo, "remote", "add", "public", str(public))
    capsys.readouterr()
    assert main(s.publish("--tag", "v1", "--remote", "origin", "--dry-run")) == 2
    assert "--remote origin is not this repository's release remote public" in capsys.readouterr().err
    assert main(s.publish("--tag", "v1", "--remote", "public", "--dry-run")) == 0
    assert f"Remote: public ({public})" in _lines(capsys)


def test_36_publish_from_a_subdirectory_reads_the_git_top_level(tmp_path, monkeypatch, capsys):
    s = PubSat(tmp_path)
    s.release("v1")
    capsys.readouterr()
    monkeypatch.chdir(s.repo / "docs")
    assert main(s.publish("--tag", "v1", "--remote", "origin", "--dry-run", repo=False)) == 0
    assert f"Repository: {s.repo.resolve()}" in _lines(capsys)
    assert s.remote_refs() == {}


def test_publish_never_resolves_the_framework_root(tmp_path, monkeypatch, capsys):
    def refuse(*a, **k):
        raise AssertionError("framework root resolved")

    monkeypatch.setattr(release, "resolve_framework_root", refuse)
    s = PubSat(tmp_path)
    s.release("v1")
    argv = s.publish("--tag", "v1", "--remote", "origin", "--dry-run")
    assert main([*argv, "--framework-root", str(tmp_path / "nowhere")]) == 0


def test_38_every_value_of_a_publish_is_literal(tmp_path, monkeypatch, capsys):
    plan = Publish(
        repo=tmp_path, tag=f"v{MARKUP}", remote=f"o{MARKUP}", release=f"r{MARKUP}",
        published_branch=f"b{MARKUP}", tip=f"t{MARKUP}", tag_object=f"x{MARKUP}",
        remote_branch=f"y{MARKUP}", remote_tag=f"z{MARKUP}", remote_url=f"u{MARKUP}",
    )
    monkeypatch.setattr(release, "plan_publish", lambda *a, **k: plan)
    assert main(["promote", "publish", "--tag", "v1", "--remote", "origin", "--dry-run", "--repo", str(tmp_path)]) == 0
    text = capsys.readouterr().out
    for needle in (
        f"Remote: o{MARKUP} (u{MARKUP})", f"r{MARKUP} tip: t{MARKUP}", f"now y{MARKUP}",
        f"Tag: v{MARKUP} (x{MARKUP})", f"now z{MARKUP}", f"refs/heads/r{MARKUP}:refs/heads/b{MARKUP}",
    ):
        assert needle in text


# --- promote framework: registration, flags and help -----------------------------------------

FIVE = ["framework", "publish", "records", "release", "satellite"]


def _argv_for(leaf: str) -> list[str]:
    return {
        "satellite": ["promote", "satellite", "--build", "b"],
        "records": ["promote", "records", "--build", "b"],
        "release": ["promote", "release", "--docs"],
        "publish": ["promote", "publish", "--remote", "o"],
        "framework": ["promote", "framework", "--build", "b"],
    }[leaf]


def test_41a_register_creates_the_promote_group_with_exactly_the_five_leaves():
    parser, registry = build_parser()
    release.register(registry)
    assert registry.names() == ["promote"]
    assert registry.group("promote").names() == FIVE


def test_41b_a_group_the_test_made_first_keeps_its_help():
    parser, registry = build_parser()
    registry.group("promote", help="the test's own help")
    release.register(registry)
    assert registry.group("promote").help == "the test's own help"
    assert registry.group("promote").names() == FIVE


def test_41c_each_leaf_parses_framework_root_and_dispatches_to_its_handler():
    handlers = {
        "satellite": release.handle_promote_satellite,
        "records": release.handle_promote_records,
        "release": release._handle_release,
        "publish": release._handle_publish,
        "framework": release._handle_promote_framework,
    }
    for leaf, handler in handlers.items():
        args = parse_arguments([*_argv_for(leaf), "--framework-root", "/x"])
        assert args.framework_root == "/x", leaf
        assert args._handler is handler, leaf


def test_41d_discovery_leaves_of_the_promote_group():
    parser, registry = build_parser()
    discover_commands(registry)
    assert registry.group("promote").names() == [
        "assets", "build", "check", "framework", "gaps", "publish", "records", "refs",
        "release", "satellite", "tests",
    ]


def test_core_4_1_case_1_framework_root_over_all_five_leaves():
    for leaf in FIVE:
        base = _argv_for(leaf)
        top = parse_arguments(["--framework-root", "/top", *base])
        assert top.framework_root == "/top", leaf
        both = parse_arguments(["--framework-root", "/top", *base, "--framework-root", "/after"])
        assert both.framework_root == "/after", leaf
        neither = parse_arguments(base)
        assert neither.framework_root is None, leaf


def test_83_the_promote_help_holds_the_framework_line_and_never_factory(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "300")
    with pytest.raises(SystemExit):
        parse_arguments(["promote", "--help"])
    out = capsys.readouterr().out
    assert "promote a closed framework build in place into the framework root and commit it once" in out
    assert "factory" not in out


def test_framework_flags():
    args = parse_arguments(
        ["promote", "framework", "--build", "b", "--dry-run", "-y", "--stop-after", "s", "--resume-from", "r"]
    )
    assert (args.build, args.dry_run, args.yes, args.stop_after, args.resume_from) == ("b", True, True, "s", "r")
    bare = parse_arguments(["promote", "framework", "--build", "b"])
    assert (bare.dry_run, bare.yes, bare.stop_after, bare.resume_from) == (False, False, None, None)
    with pytest.raises(SystemExit):
        parse_arguments(["promote", "framework"])
    assert parse_arguments(["promote", "framework", "--build", "b", "--yes"]).yes is True
