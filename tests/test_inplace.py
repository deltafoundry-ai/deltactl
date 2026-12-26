"""`promote framework`, on a real git framework repository holding a closed build in its `data/`.

Promote's `run` (every command but `git`) and `poll_container_up` are replaced for every test: no
poetry, docker, claude or network is ever reached.
"""

import ast
import builtins
import os
import sys
from pathlib import Path

import pytest

from delta_console import inplace, promote_build
from delta_console.cli import main
from delta_console.inplace import (
    LOCKFILES,
    framework_steps,
    plan_framework_promotion,
    promote_framework,
    write_license,
)
from delta_console.steps import FAIL, PASS
from tests.gitrepo import git, head, snapshot, status

BUILD = "b1"
REAL_RUN = promote_build.run

RULES = """
[[rule]]
paths = ["README.md", "hard-assets.toml", ".gitignore", ".ai/**", "docs/**"]
promote = "carry"
source = "parent"
publish = false
reason = "the repository's own"

[[rule]]
paths = [
  "modules/**", "scripts/**", "src/**", "pyproject.toml", "docker-compose.yml",
  "poetry.lock", "moved_from.py", "moved_to.py", ".env",
]
promote = "drop"
source = "build"
publish = true
reason = "the build's"
"""

MANIFEST = '[satellite]\nthreshold = "v1"\n' + RULES

PYPROJECT = '[project]\nname = "b1"\nversion = "0.2.0"\n\n[tool.poetry]\npackages = []\n'

COMPOSE = (
    'name: "b1"\n'
    "services:\n"
    "  delta:\n"
    "    volumes:\n"
    "      - BUILDDIR:/app\n"
    "      - /var/run/docker.sock:/var/run/docker.sock\n"
)

GATE_PASS = "# Gate\n\n**Overall Result:** PASS\n"
GATE_FAIL = "# Gate\n\n**Overall Result:** FAIL\n\n**Accepted by the Operator:** fixed at promotion\n"

ROOT_FILES = {
    "hard-assets.toml": MANIFEST,
    ".gitignore": "data/\n.env\n",
    "README.md": "root readme\n",
    "docs/guide.md": "root guide\n",
    ".ai/_directives/Alpha.md": "root directive\n",
    "pyproject.toml": '[project]\nname = "fw"\nversion = "0.1.0"\n',
    "docker-compose.yml": "name: old\n",
    "modules/core/pyproject.toml": '[tool.poetry]\nname = "core"\n',
    "modules/core/src/app/core/__init__.py": "old = 1\n",
    "modules/core/src/app/core/gone.py": "gone = 1\n",
    "modules/orchestrator/src/app/orchestrator/__init__.py": "same = 1\n",
}

DELTA_BUILD = {
    "README.md": "build readme\n",
    "pyproject.toml": PYPROJECT,
    "docker-compose.yml": COMPOSE,
    ".ai/foreman_state.json": "{}\n",
    ".ai/RETROSPECTIVE.md": "retro\n",
    ".ai/reports/GATE_SD01_OPERATOR_PASS.md": GATE_PASS,
    "modules/core/pyproject.toml": '[tool.poetry]\nname = "core"\n',
    "modules/core/src/delta/core/__init__.py": "new = 1\n",
    "modules/core/src/delta/core/util.py": "def f():\n    return 1\n",
    "modules/orchestrator/src/delta/orchestrator/__init__.py": "same = 1\n",
    "modules/orchestrator/src/delta/orchestrator/run.py": "from delta.core import util\n",
    "scripts/tool.py": "from delta.core import util\n",
}

APP_BUILD = {
    **{k: v for k, v in DELTA_BUILD.items() if "/src/delta/" not in k},
    "modules/core/src/app/core/__init__.py": "new = 1\n",
    "modules/orchestrator/src/app/orchestrator/__init__.py": "same = 1\n",
}


@pytest.fixture(autouse=True)
def _terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)


class Wire:
    """Promote's `run`, replaced: git goes through, every other command is recorded and faked."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.fail: str | None = None

    def __call__(self, cmd, *, timeout, cwd=None, env=None, shell=False, strip=True):
        if cmd[0] == "git":
            return REAL_RUN(cmd, timeout=timeout, cwd=cwd, env=env, shell=shell, strip=strip)
        text = " ".join(cmd)
        self.calls.append(text)
        if self.fail and self.fail in text:
            raise RuntimeError(f"`{text}` exited 1: fake failure")
        if text == "poetry install --no-interaction":
            (Path(cwd) / "poetry.lock").write_text("# root lock\n")
        elif "cd /app/modules/core && poetry install" in text:
            (Path(cwd) / "modules/core/poetry.lock").write_text("# core lock\n")
        return "OK"


@pytest.fixture(autouse=True)
def wire(monkeypatch):
    fake = Wire()
    monkeypatch.setattr(promote_build, "run", fake)
    monkeypatch.setattr(promote_build, "poll_container_up", lambda root, timeout=0: True)
    return fake


def put(root: Path, rel: str, value) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or target.exists():
        target.unlink()
    if isinstance(value, tuple):
        target.write_text(value[1])
        target.chmod(0o755)
    else:
        target.write_text(value)


def commit_all(root: Path, message: str, *trailers: str) -> str:
    git(root, "add", "-A")
    args = ["commit", "--allow-empty", "-m", message]
    for trailer in trailers:
        args += ["-m", trailer]
    git(root, *args)
    return head(root)


def init(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.invalid")
    return path


class World:
    def __init__(self, fw: Path, bd: Path, source: str, close: str | None) -> None:
        self.fw, self.bd, self.build, self.source, self.close = fw, bd, BUILD, source, close


def make_world(
    tmp_path: Path,
    *,
    root_files: dict | None = None,
    build_files: dict | None = None,
    native: bool = False,
    close: bool = True,
    plan: bool = True,
    manifest: str | None = None,
    source_root: Path | None = None,
) -> World:
    fw = init(tmp_path / "fw")
    files = {**ROOT_FILES, **(root_files or {})}
    if manifest is not None:
        files["hard-assets.toml"] = manifest
    for rel, value in files.items():
        if value is not None:
            put(fw, rel, value)
    source = commit_all(fw, "root base")
    close_sha = None
    if close:
        close_sha = commit_all(fw, f"close {BUILD}", f"Close-Packet: {BUILD}")
    put(fw, ".env", "ROOT_ENV=1\n")

    bd = init(fw / "data" / BUILD)
    base = APP_BUILD if native else DELTA_BUILD
    for rel, value in {**base, **(build_files or {})}.items():
        if value is not None:
            put(bd, rel, value.replace("BUILDDIR", str(bd)) if isinstance(value, str) else value)
    if source_root is not None:
        put(bd, ".ai/source_root", str(source_root))
    commit_all(bd, "build work")
    if plan:
        commit_all(bd, "plan: Alpha", f"Source-Commit: {source}")
    return World(fw, bd, source, close_sha)


def refused(w: World, text: str) -> str:
    before = snapshot(w.fw)
    calls_before = len(promote_build.run.calls)
    with pytest.raises(Exception) as caught:
        plan_framework_promotion(w.fw, w.build)
    assert text in str(caught.value)
    assert snapshot(w.fw) == before
    assert len(promote_build.run.calls) == calls_before == 0
    return str(caught.value)


def tree(repo: Path, rev: str = "HEAD") -> list[str]:
    return git(repo, "ls-tree", "-r", "--name-only", rev).stdout.split()


def commit_files(repo: Path, rev: str = "HEAD") -> list[str]:
    return git(repo, "show", "--name-only", "--format=", rev).stdout.split()


def message(repo: Path, rev: str = "HEAD") -> str:
    return git(repo, "log", "-1", "--format=%B", rev).stdout


def read(repo: Path, rel: str) -> str:
    return (repo / rel).read_text()


def run_all(w: World, plan=None, **kwargs):
    plan = plan if plan is not None else plan_framework_promotion(w.fw, w.build)
    return promote_framework(w.fw, w.build, plan, **kwargs)


# --- The module ------------------------------------------------------------------------------


def test_module_is_rich_free_and_imports_no_factory_python():
    tree_ = ast.parse(Path(inplace.__file__).read_text(encoding="utf-8"))
    names = []
    for node in ast.walk(tree_):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names.append(node.module or "")
    assert not [n for n in names if n == "rich" or n.startswith("rich.")]
    assert not [n for n in names if n.split(".")[0] in ("app", "delta", "modules")]


def test_lockfiles_constant():
    assert LOCKFILES == ("poetry.lock", "modules/core/poetry.lock", "modules/orchestrator/poetry.lock")


def test_step_names_in_order(tmp_path):
    names = [s.name for s in framework_steps(tmp_path, BUILD, None)]
    assert names == [
        "carve:write",
        "carve:verify_namespace",
        "wire:host_poetry_install",
        "wire:docker_rebuild",
        "wire:container_poetry_core",
        "wire:container_poetry_orchestrator",
        "wire:verify_host_import",
        "wire:verify_container_import",
        "seal:commit",
    ]


# --- write_license ---------------------------------------------------------------------------


def test_write_license_inserts_after_the_header():
    assert write_license(PYPROJECT, "MIT") == (
        '[project]\nlicense = "MIT"\nname = "b1"\nversion = "0.2.0"\n\n[tool.poetry]\npackages = []\n'
    )


def test_write_license_replaces_only_the_first_project_license():
    text = '[project]\nname = "x"\nlicense = "A"\nlicense = "B"\n\n[tool.x]\nlicense = "C"\n'
    assert write_license(text, "Z") == (
        '[project]\nname = "x"\nlicense = "Z"\nlicense = "B"\n\n[tool.x]\nlicense = "C"\n'
    )


def test_write_license_never_touches_another_table():
    text = '[tool.x]\nlicense = "C"\n\n[project]\nname = "x"\n'
    assert write_license(text, "Z") == '[tool.x]\nlicense = "C"\n\n[project]\nlicense = "Z"\nname = "x"\n'


def test_write_license_quotes_the_value():
    assert 'license = "a\\"b"' in write_license("[project]\n", 'a"b')


def test_write_license_without_a_project_table_raises():
    with pytest.raises(ValueError, match=r"no \[project\] table"):
        write_license('[tool.poetry]\nname = "x"\n', "MIT")


# --- 20: the promotion -----------------------------------------------------------------------


def test_20_full_promotion(tmp_path, wire):
    w = make_world(
        tmp_path,
        root_files={"docs/notes.md": None},
        build_files={},
    )
    put(w.fw, "docs/untracked.md", "mine\n")  # untracked under a repository-owned path
    plan = plan_framework_promotion(w.fw, w.build)
    assert plan.untracked == ["docs/untracked.md"]
    assert [i.path for i in plan.added] == [
        "modules/core/src/app/core/util.py",
        "modules/orchestrator/src/app/orchestrator/run.py",
        "scripts/tool.py",
    ]
    assert "modules/core/src/app/core/gone.py" in plan.deleted
    result = promote_framework(w.fw, w.build, plan)
    assert result.success, result.errors
    assert [s.status for s in result.steps] == [PASS] * 9

    # repository-owned paths keep the root's copy; run state stays out; .env unchanged
    assert read(w.fw, "README.md") == "root readme\n"
    assert read(w.fw, ".gitignore") == "data/\n.env\n"
    assert read(w.fw, ".ai/_directives/Alpha.md") == "root directive\n"
    assert read(w.fw, ".env") == "ROOT_ENV=1\n"
    assert not (w.fw / ".ai/foreman_state.json").exists()
    assert read(w.fw, "modules/core/src/app/core/__init__.py") == "new = 1\n"
    assert not (w.fw / "modules/core/src/app/core/gone.py").exists()
    # rewritten for the root
    assert 'name = "fw"' in read(w.fw, "pyproject.toml")
    assert read(w.fw, "docker-compose.yml").splitlines()[0] == 'name: "fw"'
    assert f"- {w.fw}:/app" in read(w.fw, "docker-compose.yml")
    assert str(w.bd) not in read(w.fw, "docker-compose.yml")
    # the wire ran in the root
    assert any(c == "poetry install --no-interaction" for c in wire.calls)
    assert any("modules/orchestrator && poetry install" in c for c in wire.calls)
    # one commit, its parent the close packet, with the lockfiles the wire wrote
    assert git(w.fw, "rev-list", "--count", f"{w.close}..HEAD").stdout.strip() == "1"
    assert git(w.fw, "rev-parse", "HEAD^").stdout.strip() == w.close
    text = message(w.fw)
    assert text.rstrip().splitlines()[-1] == f"Promoted-Build: {BUILD}"
    assert w.close in text
    assert "GATE_SD01_OPERATOR_PASS.md PASS" in text
    assert "Carried: " in text
    files = commit_files(w.fw)
    assert "poetry.lock" in files and "modules/core/poetry.lock" in files
    assert "docs/untracked.md" not in files
    assert status(w.fw) == "?? docs/untracked.md\n"
    assert inplace.verify_namespace(w.fw, tree(w.fw)) == []


def test_20_the_message_counts_are_the_commits(tmp_path):
    w = make_world(tmp_path)
    plan = plan_framework_promotion(w.fw, w.build)
    assert run_all(w, plan).success
    # the plan's counts plus the two lockfiles the wire wrote: the message counts the commit's
    carried = [l for l in message(w.fw).splitlines() if l.startswith("Carried:")][0]
    adds, replaces, deletes = (int(part.split()[0]) for part in carried[len("Carried: ") :].split(", ")[:3])
    files = commit_files(w.fw)
    assert adds + replaces + deletes == len(files)
    assert adds == len(plan.added) + 2 and replaces == len(plan.replaced)
    assert deletes == len(plan.deleted)


def test_20_a_tracked_env_in_the_build_is_never_planned_or_committed(tmp_path):
    w = make_world(tmp_path, build_files={".env": "BUILD_ENV=1\n"})
    assert ".env" in git(w.bd, "ls-files").stdout.split()
    plan = plan_framework_promotion(w.fw, w.build)
    planned = [i.path for i in plan.added + plan.replaced] + plan.deleted + plan.unchanged
    assert ".env" not in planned
    assert run_all(w, plan).success
    assert read(w.fw, ".env") == "ROOT_ENV=1\n"
    assert ".env" not in tree(w.fw)


def test_20_a_moved_file_is_one_added_and_one_deleted(tmp_path):
    w = make_world(
        tmp_path,
        root_files={"moved_from.py": "moved bytes\n"},
        build_files={"moved_to.py": "moved bytes\n"},
    )
    plan = plan_framework_promotion(w.fw, w.build)
    assert "moved_from.py" in plan.deleted
    assert "moved_to.py" in [i.path for i in plan.added]
    # no lockfile is written by the wire in this case: the counts are the plan's alone
    wire_run = promote_framework(w.fw, w.build, plan, stop_after="carve:verify_namespace")
    assert wire_run.success
    result = promote_framework(w.fw, w.build, None, resume_from="seal:commit")
    assert result.success, result.errors
    carried = [l for l in message(w.fw).splitlines() if l.startswith("Carried:")][0]
    assert carried == f"Carried: {plan.summary()}."
    names = git(w.fw, "show", "--name-status", "--no-renames", "--format=", "HEAD").stdout
    assert "A\tmoved_to.py" in names and "D\tmoved_from.py" in names


# --- 21: the rename --------------------------------------------------------------------------


def test_21_a_delta_build_lands_at_src_app_with_its_imports_renamed(tmp_path):
    w = make_world(tmp_path)
    assert run_all(w).success
    assert read(w.fw, "modules/orchestrator/src/app/orchestrator/run.py") == "from app.core import util\n"
    assert read(w.fw, "scripts/tool.py") == "from app.core import util\n"
    assert not [p for p in tree(w.fw) if "/src/delta" in p]
    assert not (w.fw / "modules/core/src/delta").exists()


# --- 22: a surviving delta import ------------------------------------------------------------


def test_22_a_surviving_delta_import_fails_the_namespace_step(tmp_path, wire):
    w = make_world(
        tmp_path,
        native=True,
        build_files={
            "scripts/tool.py": None,
            "modules/core/src/app/core/late.py": "from delta.core import util\n",
        },
    )
    result = run_all(w)
    assert not result.success
    failed = [s for s in result.steps if s.status == FAIL]
    assert [s.name for s in failed] == ["carve:verify_namespace"]
    assert "late.py" in failed[0].detail
    assert head(w.fw) == w.close
    assert wire.calls == []
    assert [s.status for s in result.steps if s.name.startswith("wire")] == ["SKIP"] * 6


def test_22_the_sweep_lists_the_trees_own_files_not_a_walk(tmp_path, monkeypatch):
    w = make_world(tmp_path, native=True, build_files={"scripts/tool.py": None})
    # an ignored file holding a delta import is never swept: the sweep is `ls-files`, not a walk
    put(w.fw, "modules/core/src/app/core/ignored.py", "from delta.core import util\n")
    put(w.fw, ".gitignore", "data/\n.env\nmodules/core/src/app/core/ignored.py\n")
    git(w.fw, "add", ".gitignore")
    git(w.fw, "commit", "-m", "ignore it")
    git(w.fw, "commit", "--allow-empty", "-m", "close again", "-m", f"Close-Packet: {BUILD}")
    result = run_all(w)
    assert result.success, result.errors


# --- 23: a failed wire step, and the resume --------------------------------------------------


def test_23_a_failed_wire_step_commits_nothing_and_a_planless_resume_commits_once(tmp_path, wire):
    w = make_world(tmp_path)
    wire.fail = "docker compose up"
    result = run_all(w)
    assert not result.success
    assert result.steps[3].name == "wire:docker_rebuild" and result.steps[3].status == FAIL
    assert head(w.fw) == w.close
    wire.fail = None
    resumed = promote_framework(w.fw, w.build, None, resume_from="wire")
    assert resumed.success, resumed.errors
    assert git(w.fw, "rev-list", "--count", f"{w.close}..HEAD").stdout.strip() == "1"
    assert git(w.fw, "rev-parse", "HEAD^").stdout.strip() == w.close
    text = message(w.fw)
    assert w.close in text
    assert "GATE_SD01_OPERATOR_PASS.md PASS" in text
    assert f"Plan-Source: {w.source}" in text
    assert text.rstrip().splitlines()[-1] == f"Promoted-Build: {BUILD}"
    assert "modules/core/src/app/core/util.py" in commit_files(w.fw)


def test_23_the_planless_message_equals_the_planned_ones(tmp_path):
    w = make_world(tmp_path)
    plan = plan_framework_promotion(w.fw, w.build)
    assert promote_framework(w.fw, w.build, plan, stop_after="wire").success
    assert promote_framework(w.fw, w.build, None, resume_from="seal:commit").success
    planless = message(w.fw)
    git(w.fw, "reset", "--hard", w.close)
    git(w.fw, "clean", "-fdq")
    assert run_all(w).success
    assert message(w.fw) == planless


def test_23_a_window_reaching_carve_write_with_no_plan_fails_naming_the_plan(tmp_path):
    w = make_world(tmp_path)
    result = promote_framework(w.fw, w.build, None, resume_from="carve:write")
    assert not result.success
    assert "plan" in result.errors[0]
    assert head(w.fw) == w.close
    assert status(w.fw) == ""


def test_23_a_hand_staged_foreign_path_is_named_and_never_committed(tmp_path):
    w = make_world(tmp_path)
    assert run_all(w, stop_after="wire:verify_container_import").success
    put(w.fw, "docs/foreign.txt", "x\n")
    git(w.fw, "add", "docs/foreign.txt")
    result = promote_framework(w.fw, w.build, None, resume_from="seal:commit")
    assert not result.success
    assert "docs/foreign.txt" in result.errors[0]
    assert head(w.fw) == w.close


def test_23_foreign_paths_are_named_sorted(tmp_path):
    w = make_world(tmp_path)
    assert run_all(w, stop_after="wire:verify_container_import").success
    for rel in ("docs/zz.txt", "docs/aa.txt"):
        put(w.fw, rel, "x\n")
        git(w.fw, "add", rel)
    result = promote_framework(w.fw, w.build, None, resume_from="seal:commit")
    error = result.errors[0]
    assert error.index("docs/aa.txt") < error.index("docs/zz.txt")
    assert head(w.fw) == w.close


def test_23_a_resume_commits_after_a_refused_seal_left_a_deletion_staged(tmp_path):
    w = make_world(tmp_path)
    assert run_all(w, stop_after="wire:verify_container_import").success
    put(w.fw, "docs/foreign.txt", "x\n")
    git(w.fw, "add", "docs/foreign.txt")
    assert not promote_framework(w.fw, w.build, None, resume_from="seal:commit").success
    gone = "modules/core/src/app/core/gone.py"
    # the refused seal staged the carry: the deletion is in neither the index nor the tree
    assert f"D  {gone}\n" in status(w.fw)
    git(w.fw, "reset", "-q", "HEAD", "--", "docs/foreign.txt")
    (w.fw / "docs/foreign.txt").unlink()
    result = promote_framework(w.fw, w.build, None, resume_from="seal:commit")
    assert result.success, result.errors
    names = git(w.fw, "show", "--name-status", "--no-renames", "--format=", "HEAD").stdout
    assert f"D\t{gone}" in names and "docs/foreign.txt" not in names
    assert ", 1 deleted, " in message(w.fw)
    assert git(w.fw, "rev-parse", "HEAD^").stdout.strip() == w.close
    assert status(w.fw) == ""


def test_23_a_hand_rename_cannot_hide_the_path_it_removed(tmp_path):
    w = make_world(tmp_path)
    assert run_all(w, stop_after="wire:verify_container_import").success
    git(w.fw, "mv", ".ai/_directives/Alpha.md", "modules/moved.md")
    result = promote_framework(w.fw, w.build, None, resume_from="seal:commit")
    assert not result.success
    assert ".ai/_directives/Alpha.md" in result.errors[0]
    assert head(w.fw) == w.close


def test_23_a_resume_does_not_re_read_refusal_8(tmp_path):
    w = make_world(tmp_path)
    assert run_all(w, stop_after="wire:verify_container_import").success
    bogus = "1" * 40
    commit_all(w.bd, "plan: Alpha edited", f"Source-Commit: {bogus}")
    with pytest.raises(ValueError, match="is not an ancestor of"):
        inplace.read_plan_source(w.fw, w.bd)
    result = promote_framework(w.fw, w.build, None, resume_from="seal:commit")
    assert result.success, result.errors
    assert git(w.fw, "rev-parse", "HEAD^").stdout.strip() == w.close
    assert message(w.fw).rstrip().splitlines()[-1] == f"Promoted-Build: {BUILD}"


# --- 24: each refusal is its own case --------------------------------------------------------


def test_24_a_satellite_build(tmp_path):
    w = make_world(tmp_path, source_root=tmp_path / "elsewhere")
    refused(w, f"{BUILD} is a satellite build")
    assert "promote it with promote satellite" in _error(w)


def _error(w: World) -> str:
    with pytest.raises(Exception) as caught:
        plan_framework_promotion(w.fw, w.build)
    return str(caught.value)


def test_24_a_modified_tracked_file(tmp_path):
    w = make_world(tmp_path)
    put(w.fw, "README.md", "edited\n")
    refused(w, "is not clean")


def test_24_another_branch(tmp_path):
    w = make_world(tmp_path)
    git(w.fw, "checkout", "-b", "other")
    refused(w, "is on other, not its working branch main")


def test_24_no_close_packet(tmp_path):
    w = make_world(tmp_path, close=False)
    refused(w, f"no Close-Packet: {BUILD} commit")


def test_24_an_unclassified_build_path(tmp_path):
    w = make_world(tmp_path, build_files={"stray/new.txt": "x\n"})
    refused(w, "stray/new.txt (build)")


def test_24_a_build_with_no_docker_compose(tmp_path):
    w = make_world(tmp_path, build_files={"docker-compose.yml": None})
    refused(w, "docker-compose.yml")


def test_24_a_source_commit_the_root_does_not_hold(tmp_path):
    w = make_world(tmp_path)
    bogus = "1" * 40
    commit_all(w.bd, "plan: Alpha edited", f"Source-Commit: {bogus}")
    message_ = refused(w, "is not an ancestor of")
    assert f"records Source-Commit: {bogus}" in message_
    assert "the plan commit " in message_


# --- 25: the command -------------------------------------------------------------------------


def argv(w: World, *words: str) -> list[str]:
    return ["promote", "framework", "--build", w.build, "--framework-root", str(w.fw), *words]


def test_25_the_dry_run_prints_the_triage_and_every_step_planned(tmp_path, capsys):
    w = make_world(tmp_path)
    before = snapshot(w.fw)
    assert main(argv(w, "--dry-run")) == 0
    out = capsys.readouterr().out
    assert "replace modules/core/src/app/core/__init__.py" in out
    assert "delete  modules/core/src/app/core/gone.py" in out
    assert out.count("PLANNED") == 9
    assert "dry run — nothing written" in out
    assert snapshot(w.fw) == before
    assert not (w.fw / "scripts").exists()


def test_25_a_live_run_without_y_off_a_terminal_exits_2_and_writes_nothing(tmp_path, capsys, wire):
    w = make_world(tmp_path)
    before = snapshot(w.fw)
    assert main(argv(w)) == 2
    assert "Refusing to promote in a non-interactive environment without -y" in capsys.readouterr().err
    assert snapshot(w.fw) == before
    assert wire.calls == []
    assert not (w.fw / "scripts").exists()


def test_25_a_resumed_run_without_y_off_a_terminal_exits_2_too(tmp_path, capsys):
    w = make_world(tmp_path)
    assert main(argv(w, "-y", "--stop-after", "wire:verify_container_import")) == 0
    capsys.readouterr()
    assert main(argv(w, "--resume-from", "seal:commit")) == 2
    assert "Refusing to promote in a non-interactive environment without -y" in capsys.readouterr().err
    assert head(w.fw) == w.close
    assert "Promoted-Build" not in message(w.fw)


def test_25_a_resumed_run_with_y_says_the_plan_is_not_re_read_and_commits(tmp_path, capsys):
    w = make_world(tmp_path)
    assert main(argv(w, "-y", "--stop-after", "wire:verify_container_import")) == 0
    capsys.readouterr()
    assert main(argv(w, "-y", "--resume-from", "seal:commit")) == 0
    out = capsys.readouterr().out
    assert "not re-read" in out
    assert f"promoted {BUILD} into {w.fw} (trailer Promoted-Build: {BUILD})" in out
    assert "deltactl promote release --tag <tag> --repo" in out
    assert "Promoted-Build: b1" in message(w.fw)


def test_25_a_live_run_prints_the_plan_and_the_promoted_line(tmp_path, capsys):
    w = make_world(tmp_path)
    assert main(argv(w, "-y")) == 0
    out = capsys.readouterr().out
    assert f"Build: {BUILD}" in out and "Threshold: v1" in out and f"Close packet: {w.close}" in out
    assert f"plan source {w.source} (Plan-Source)" in out
    assert "carry: " in out
    assert f"promoted {BUILD} into {w.fw}" in out


def test_25_a_build_with_no_plan_source_prints_the_whole_line(tmp_path, capsys):
    w = make_world(tmp_path, plan=False)
    why = plan_framework_promotion(w.fw, w.build).plan_source_why
    assert why
    assert main(argv(w, "--dry-run")) == 0
    assert (
        f'no Plan-Source: {why}; a release publishes the publish = "plan" paths as the promotion '
        "holds them"
    ) in capsys.readouterr().out.splitlines()


def test_25_a_failed_step_exits_2_with_the_resume_hint(tmp_path, capsys, wire):
    w = make_world(tmp_path)
    wire.fail = "docker compose up"
    assert main(argv(w, "-y")) == 2
    out = capsys.readouterr().out
    assert "promote FAILED" in out
    assert "nothing is committed until seal:commit" in out
    assert "--resume-from wire:docker_rebuild" in out
    assert head(w.fw) == w.close


def test_25_a_terminal_answering_no_aborts(tmp_path, monkeypatch, capsys):
    w = make_world(tmp_path)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(builtins, "input", lambda prompt="": "n")
    assert main(argv(w)) == 2
    assert "Aborted by user" in capsys.readouterr().err
    assert head(w.fw) == w.close and not (w.fw / "scripts").exists()


# --- 43: selective staging -------------------------------------------------------------------


def test_43_a_repository_owned_untracked_file_stays_untracked(tmp_path):
    w = make_world(tmp_path, build_files={"docs/notes.md": "build notes\n"})
    put(w.fw, "docs/notes.md", "root notes\n")
    plan = plan_framework_promotion(w.fw, w.build)
    assert "docs/notes.md" in plan.untracked
    assert run_all(w, plan).success
    assert "docs/notes.md" not in commit_files(w.fw)
    assert git(w.fw, "status", "--porcelain", "--untracked-files=all").stdout == "?? docs/notes.md\n"
    assert read(w.fw, "docs/notes.md") == "root notes\n"


def test_43_a_tracked_env_edited_before_the_seal_is_not_committed(tmp_path):
    w = make_world(tmp_path, root_files={})
    # the root tracks its .env under a build-owned rule
    git(w.fw, "add", "-f", ".env")
    git(w.fw, "commit", "-m", "track env")
    git(w.fw, "commit", "--allow-empty", "-m", "close again", "-m", f"Close-Packet: {BUILD}")
    close = head(w.fw)
    assert run_all(w, stop_after="wire:verify_container_import").success
    put(w.fw, ".env", "EDITED=1\n")
    result = promote_framework(w.fw, w.build, None, resume_from="seal:commit")
    assert result.success, result.errors
    assert ".env" not in commit_files(w.fw)
    assert git(w.fw, "show", "HEAD:.env").stdout == "ROOT_ENV=1\n"
    assert git(w.fw, "rev-parse", "HEAD^").stdout.strip() == close
    assert read(w.fw, ".env") == "EDITED=1\n"


# --- 44: the plan confirmed is the plan applied ----------------------------------------------


def test_44a_a_commit_in_the_build_while_the_prompt_is_open_is_not_applied(tmp_path, monkeypatch):
    w = make_world(tmp_path)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)

    def answer(prompt=""):
        put(w.bd, "modules/core/src/delta/core/late.py", "late = 1\n")
        commit_all(w.bd, "late work")
        return "y"

    monkeypatch.setattr(builtins, "input", answer)
    assert main(argv(w)) == 0
    assert not (w.fw / "modules/core/src/app/core/late.py").exists()
    assert "modules/core/src/app/core/late.py" not in tree(w.fw)


def test_44b_a_given_plan_never_plans_again(tmp_path, monkeypatch):
    w = make_world(tmp_path)
    plan = plan_framework_promotion(w.fw, w.build)

    def boom(*a, **k):
        raise AssertionError("planned again")

    monkeypatch.setattr(inplace, "plan_framework_promotion", boom)
    assert promote_framework(w.fw, w.build, plan).success


# --- 48: the manifest's name -----------------------------------------------------------------


def test_48_a_manifest_name_is_the_roots_name(tmp_path):
    w = make_world(tmp_path, manifest=MANIFEST.replace('threshold = "v1"', 'threshold = "v1"\nname = "directive-loop"'))
    assert run_all(w).success
    assert 'name = "directive-loop"' in read(w.fw, "pyproject.toml")
    compose = read(w.fw, "docker-compose.yml")
    assert compose.splitlines()[0] == 'name: "directive-loop"'
    assert f"- {w.fw}:/app" in compose


def test_48_without_a_name_the_directory_name_is_used(tmp_path):
    w = make_world(tmp_path)
    assert run_all(w).success
    assert 'name = "fw"' in read(w.fw, "pyproject.toml")
    assert read(w.fw, "docker-compose.yml").splitlines()[0] == 'name: "fw"'


# --- 61: a refusal through main --------------------------------------------------------------


def test_61_a_refusal_reaches_the_operator_with_exit_2(tmp_path, capsys, wire):
    w = make_world(tmp_path, close=False)
    before = snapshot(w.fw)
    assert main(argv(w, "-y")) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: ")
    assert f"no Close-Packet: {BUILD} commit" in err
    assert snapshot(w.fw) == before
    assert wire.calls == []


# --- 69: the order of the refusals -----------------------------------------------------------


def test_69_the_first_refusals_in_their_order(tmp_path):
    w = make_world(tmp_path, source_root=tmp_path / "elsewhere", build_files={"docker-compose.yml": None})
    git(w.fw, "status")  # the root is a repository: remove its .git for the case
    import shutil

    shutil.rmtree(w.fw / ".git")
    with pytest.raises(ValueError, match="is a satellite build"):
        plan_framework_promotion(w.fw, w.build)
    (w.bd / ".ai/source_root").unlink()
    with pytest.raises(ValueError, match="not a git repository"):
        plan_framework_promotion(w.fw, w.build)
    assert promote_build.run.calls == []


def test_69_the_build_is_validated_before_the_manifest(tmp_path):
    w = make_world(tmp_path, build_files={"docker-compose.yml": None}, manifest="[[rule]]\n")
    with pytest.raises(FileNotFoundError, match="docker-compose.yml"):
        plan_framework_promotion(w.fw, w.build)


def test_69_a_manifest_with_no_satellite_table_is_refused(tmp_path):
    w = make_world(tmp_path, manifest=RULES)
    refused(w, "not a satellite's manifest")


def test_69_the_plan_source_is_read_last(tmp_path):
    w = make_world(tmp_path, close=False, build_files={"stray/new.txt": "x\n"})
    bogus = "1" * 40
    commit_all(w.bd, "plan: Alpha edited", f"Source-Commit: {bogus}")
    refused(w, "no Close-Packet")
    close = commit_all(w.fw, f"close {BUILD}", f"Close-Packet: {BUILD}")
    assert close
    refused(w, "no rule of hard-assets.toml classifies")
    git(w.bd, "rm", "-q", "stray/new.txt")
    git(w.bd, "commit", "-q", "-m", "drop it")
    refused(w, "is not an ancestor of")


# --- 76: the gates are the build's -----------------------------------------------------------


def test_76_the_gates_are_the_builds_operator_pass_reports(tmp_path):
    w = make_world(
        tmp_path,
        build_files={
            ".ai/reports/GATE_SD01_OPERATOR_PASS.md": GATE_PASS,
            ".ai/reports/GATE_SD03a_OPERATOR_PASS.md": GATE_FAIL,
            ".ai/reports/GATE_SD02_NOTES.md": GATE_PASS,
        },
        root_files={f".ai/reports/GATE_Alpha_{BUILD}.md": GATE_PASS},
    )
    commit_all(w.fw, "unused")  # no-op; the report is in the root's tree already
    plan = plan_framework_promotion(w.fw, w.build)
    assert plan.gates == [
        ("GATE_SD01_OPERATOR_PASS.md", "PASS"),
        ("GATE_SD03a_OPERATOR_PASS.md", "FAIL (accepted by the Operator: fixed at promotion)"),
    ]


# --- 78: the licence -------------------------------------------------------------------------


def _licensed(license_: str | None = "Apache-2.0") -> str:
    extra = f'\nlicense = "{license_}"' if license_ else ""
    return MANIFEST.replace('threshold = "v1"', 'threshold = "v1"' + extra)


def test_78a_the_manifest_licence_is_written_to_the_root_pyproject_alone(tmp_path):
    w = make_world(tmp_path, manifest=_licensed())
    assert run_all(w).success
    assert read(w.fw, "pyproject.toml") == (
        '[project]\nlicense = "Apache-2.0"\nname = "fw"\nversion = "0.2.0"\n\n[tool.poetry]\npackages = []\n'
    )
    for module in ("core", "orchestrator"):
        path = w.fw / "modules" / module / "pyproject.toml"
        if path.exists():
            assert "license" not in path.read_text()


def test_78b_an_existing_licence_line_is_replaced_in_place(tmp_path):
    build_pyproject = '[project]\nname = "b1"\nversion = "0.2.0"\nlicense = "MIT"\n\n[tool.poetry]\npackages = []\n'
    w = make_world(tmp_path, manifest=_licensed(), build_files={"pyproject.toml": build_pyproject})
    assert run_all(w).success
    assert read(w.fw, "pyproject.toml") == (
        '[project]\nname = "fw"\nversion = "0.2.0"\nlicense = "Apache-2.0"\n\n[tool.poetry]\npackages = []\n'
    )


def test_78c_with_no_key_only_the_name_is_rewritten(tmp_path):
    w = make_world(tmp_path)
    assert run_all(w).success
    assert read(w.fw, "pyproject.toml") == PYPROJECT.replace('"b1"', '"fw"')


def test_78d_a_licence_with_no_project_table_is_refused(tmp_path):
    w = make_world(
        tmp_path,
        manifest=_licensed(),
        build_files={"pyproject.toml": '[tool.poetry]\nname = "b1"\npackages = []\n'},
    )
    refused(w, "no [project] table")


# --- 30: Plan-Source -------------------------------------------------------------------------


def test_30_the_promotion_carries_plan_source_from_the_plan_commit(tmp_path):
    w = make_world(tmp_path)
    plan = plan_framework_promotion(w.fw, w.build)
    assert plan.plan_source == w.source
    assert run_all(w, plan).success
    lines = message(w.fw).rstrip().splitlines()
    assert lines[-2:] == [f"Plan-Source: {w.source}", f"Promoted-Build: {BUILD}"]


def test_30_a_build_with_no_plan_commit_carries_no_plan_source(tmp_path):
    w = make_world(tmp_path, plan=False)
    plan = plan_framework_promotion(w.fw, w.build)
    assert plan.plan_source is None and plan.plan_source_why
    assert run_all(w, plan).success
    assert "Plan-Source" not in message(w.fw)


# --- the runner ------------------------------------------------------------------------------


def test_a_dry_run_through_promote_framework_plans_and_writes_nothing(tmp_path, wire):
    w = make_world(tmp_path)
    before = snapshot(w.fw)
    result = promote_framework(w.fw, w.build, dry_run=True)
    assert [s.status for s in result.steps] == ["PLANNED"] * 9
    assert snapshot(w.fw) == before
    assert wire.calls == []


def test_20_a_carved_path_the_root_ignores_is_committed_as_the_plan_lists_it(tmp_path):
    rel = "modules/core/src/app/core/local.py"
    w = make_world(
        tmp_path,
        root_files={".gitignore": f"data/\n.env\n{rel}\n"},
        build_files={"modules/core/src/delta/core/local.py": "local = 1\n"},
    )
    plan = plan_framework_promotion(w.fw, w.build)
    assert rel in [item.path for item in plan.added]
    result = run_all(w, plan)
    assert result.success, result.errors
    assert rel in commit_files(w.fw)
    assert git(w.fw, "show", f"HEAD:{rel}").stdout == "local = 1\n"


def test_20_an_ignored_untracked_lockfile_is_left(tmp_path):
    # the wire wrote it, no plan listed it
    w = make_world(tmp_path)
    put(w.fw, ".gitignore", "data/\n.env\nmodules/orchestrator/poetry.lock\n")
    git(w.fw, "add", ".gitignore")
    git(w.fw, "commit", "-m", "ignore a lock")
    git(w.fw, "commit", "--allow-empty", "-m", "close again", "-m", f"Close-Packet: {BUILD}")
    put(w.fw, "modules/orchestrator/poetry.lock", "# orchestrator lock\n")
    assert run_all(w).success
    assert "modules/orchestrator/poetry.lock" not in commit_files(w.fw)


def test_an_unclassified_untracked_file_is_never_staged(tmp_path):
    w = make_world(tmp_path)
    assert run_all(w, stop_after="wire:verify_container_import").success
    put(w.fw, "loose.txt", "x\n")
    assert promote_framework(w.fw, w.build, None, resume_from="seal:commit").success
    assert "loose.txt" not in commit_files(w.fw)
    assert "?? loose.txt" in status(w.fw)
