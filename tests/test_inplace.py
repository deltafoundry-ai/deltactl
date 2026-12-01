"""`promote framework`: a closed factory build promoted in place into its framework (DeltaConsoleRelease §4.5).

Every case runs on a real git framework repository under `tmp_path`: a satellite manifest, `data/`
and `.env` ignored, a `.env` of its own, and a closed factory build in its `data/`. Promote's
`promote_build.run` is replaced for every command but `git`, and `promote_build.poll_container_up`
answers Up: no poetry, docker or container runs, and `PATH` holds `git` alone.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from delta_console import inplace
from delta_console import promote_build
from delta_console.inplace import LOCKFILES, framework_steps, plan_framework_promotion, promote_framework
from delta_console.promote_build import MODULES, verify_namespace
from delta_console.satellite import apply_release, plan_release
from delta_console.steps import FAIL, PASS
from tests.gitrepo import git, head, snapshot, status
from tests.test_satellite import THRESHOLD, blob, commit_all, trailer, trailer_message, tree_of, write

GIT_BIN = shutil.which("git")
BUILD = "dl-1"
ROOT_ENV = "ROOT_ENV=the root's own\n"
ALPHA = ".ai/_directives/Alpha.md"
FAKE_SHA = "ab" * 20
WIRE_STEPS = [
    "wire:host_poetry_install",
    "wire:docker_rebuild",
    *(f"wire:container_poetry_{m}" for m in MODULES),
    "wire:verify_host_import",
    "wire:verify_container_import",
]
STEP_NAMES = ["carve:write", "carve:verify_namespace", *WIRE_STEPS, "seal:commit"]


# --------------------------------------------------------------------------------------------
# Isolation
# --------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def only_git_on_path(tmp_path_factory, monkeypatch):
    """`PATH` holds `git` alone: a stray `docker`, `claude` or `poetry` call cannot start."""
    bin_dir = tmp_path_factory.mktemp("only-git-bin")
    (bin_dir / "git").symlink_to(GIT_BIN)
    monkeypatch.setenv("PATH", str(bin_dir))


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "inplace test")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "inplace@test.invalid")


class Wire:
    """Promote's `run` for every command but `git`: records it, writes the lockfiles, or fails."""

    def __init__(self, real) -> None:
        self.real = real
        self.calls: list[tuple[list[str], Path | None]] = []
        self.fail: str | None = None
        self.lockfiles = True

    def __call__(self, cmd, *, timeout, cwd=None, env=None, shell=False):
        if isinstance(cmd, list) and cmd and cmd[0] == "git":
            return self.real(cmd, timeout=timeout, cwd=cwd, env=env, shell=shell)
        self.calls.append((list(cmd), Path(cwd) if cwd is not None else None))
        text = " ".join(cmd)
        if self.fail is not None and self.fail in text:
            raise RuntimeError(f"`{text}` exited 1: the stub fails it")
        if self.lockfiles and cwd is not None:
            if list(cmd[:2]) == ["poetry", "install"]:
                write(Path(cwd), "poetry.lock", "the root's lock\n")
            match = re.search(r"cd /app/modules/(\w+) && poetry install", text)
            if match:
                write(Path(cwd), f"modules/{match.group(1)}/poetry.lock", f"{match.group(1)} lock\n")
        return "OK"


def stub_wire(monkeypatch) -> Wire:
    """Replace `promote_build.run` (git passes through) and `promote_build.poll_container_up`."""
    wire = Wire(promote_build.run)
    monkeypatch.setattr(promote_build, "run", wire)
    monkeypatch.setattr(promote_build, "poll_container_up", lambda root, timeout=0: True)
    return wire


@pytest.fixture(autouse=True)
def wire(monkeypatch) -> Wire:
    return stub_wire(monkeypatch)


# --------------------------------------------------------------------------------------------
# The framework repository and its build
# --------------------------------------------------------------------------------------------

REPO_OWNED = ["README.md", "hard-assets.toml", ".gitignore", ".ai/**", "docs/**"]
BUILD_OWNED = ["modules/**", "scripts/**", "pyproject.toml", "poetry.lock", "docker-compose.yml", "CLAUDE.md"]


def framework_manifest(*, name: str | None = None, plan_rule: bool = False) -> str:
    def listed(paths: list[str]) -> str:
        return "[" + ", ".join(f'"{p}"' for p in paths) + "]"

    def rule(paths: list[str], promote: str, source: str, publish: str) -> str:
        return (
            f"\n[[rule]]\npaths = {listed(paths)}\npromote = \"{promote}\"\nsource = \"{source}\"\n"
            f"publish = {publish}\nreason = \"r\"\n"
        )

    text = f'[satellite]\nthreshold = "{THRESHOLD}"\n'
    if name is not None:
        text += f'name = "{name}"\n'
    if plan_rule:
        text += rule([".ai/_directives/**"], "carry", "parent", '"plan"')
    text += rule(REPO_OWNED, "carry", "parent", "false")
    text += rule(BUILD_OWNED, "drop", "build", "true")
    return text


def compose(project: str, mount: Path, image: str) -> str:
    return (
        f'name: "{project}"\n'
        "services:\n"
        "  delta:\n"
        f"    image: {image}\n"
        "    volumes:\n"
        f"      - {mount}:/app\n"
        f"      - {mount}/data:/app/data\n"
        "      - /var/run/docker.sock:/var/run/docker.sock\n"
    )


def pyproject(name: str, version: str) -> str:
    return f'[tool.poetry]\nname = "{name}"\nversion = "{version}"\n'


def module_pyproject(m: str, namespace: str) -> str:
    return f'[tool.poetry]\nname = "{m}"\npackages = [{{include = "{namespace}", from = "src"}}]\n'


def root_files(root: Path) -> dict[str, str]:
    files = {
        "README.md": "framework readme\n",
        ".gitignore": "data/\n.env\n__pycache__/\n",
        ALPHA: "alpha v1\n",
        "docs/guide.md": "guide\n",
        "CLAUDE.md": "claude\n",
        "pyproject.toml": pyproject(root.name, "0.1.0"),
        "docker-compose.yml": compose(root.name, root, "old"),
        "modules/core/src/app/engine.py": "from app.core import util\nold = 1\n",
        "modules/core/src/app/util.py": "VALUE = 1\n",
        "modules/core/src/app/root_only.py": "gone = 1\n",
        "scripts/run.py": "from app.core import engine\n",
    }
    for m in MODULES:
        files[f"modules/{m}/pyproject.toml"] = module_pyproject(m, "app")
        files[f"modules/{m}/src/app/__init__.py"] = ""
    return files


def build_files(build_dir: Path, *, native: bool) -> dict[str, str]:
    ns = "app" if native else "delta"
    files = {
        "README.md": "build readme\n",
        ".gitignore": "poetry.lock\n.env\n",
        ALPHA: "the build's alpha\n",
        "docs/guide.md": "the build's guide\n",
        "CLAUDE.md": "claude\n",
        "pyproject.toml": pyproject(BUILD, "0.2.0"),
        "docker-compose.yml": compose(BUILD, build_dir, "new"),
        f"modules/core/src/{ns}/engine.py": f"from {ns}.core import util\nnew = 2\n",
        f"modules/core/src/{ns}/util.py": "VALUE = 1\n",
        f"modules/core/src/{ns}/added.py": "added = 1\n",
        "scripts/run.py": f"from {ns}.core import engine\n",
        "scripts/tool.py": f"import {ns}.orchestrator\n",
        ".ai/RETROSPECTIVE.md": "run state\n",
        ".ai/milestones/MILESTONE_1.md": "run state\n",
        ".ai/foreman_state.json": "{}\n",
    }
    for m in MODULES:
        files[f"modules/{m}/pyproject.toml"] = module_pyproject(m, ns)
        files[f"modules/{m}/src/{ns}/__init__.py"] = ""
    return files


@dataclass
class Framework:
    root: Path
    build_dir: Path
    build: str
    source: str
    close: str | None
    untracked: dict[str, str] = field(default_factory=dict)

    def plan(self):
        return plan_framework_promotion(self.root, self.build)


def make_framework(
    tmp_path: Path,
    *,
    native: bool = False,
    name: str | None = None,
    root_extra: dict | None = None,
    build_extra: dict | None = None,
    build_drop: tuple[str, ...] = (),
    untracked: dict | None = None,
    close: bool = True,
    root_name: str = "fw",
) -> Framework:
    """A framework repository at `<tmp>/<root_name>` and its closed build `data/<BUILD>`.

    The build's one plan commit `plan: Alpha` records the root's base commit; the close packet
    commits the build's PASS gate report.
    """
    root = tmp_path / root_name
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    write(root, "hard-assets.toml", framework_manifest(name=name))
    for rel, content in {**root_files(root), **(root_extra or {})}.items():
        write(root, rel, content)
    source = commit_all(root, "base")
    write(root, ".env", ROOT_ENV)

    build_dir = root / "data" / BUILD
    build_dir.mkdir(parents=True)
    git(build_dir, "init", "-q", "-b", "main")
    write(build_dir, "hard-assets.toml", framework_manifest(name=name))
    files = {**build_files(build_dir, native=native), **(build_extra or {})}
    for rel in build_drop:
        files.pop(rel)
    for rel, content in files.items():
        write(build_dir, rel, content)
    commit_all(build_dir, "seed")
    commit_all(build_dir, trailer_message("plan: Alpha", Source_Commit=source), allow_empty=True)

    close_sha = None
    if close:
        write(root, f".ai/reports/GATE_Alpha_{BUILD}.md", "# Gate\n\n**Overall Result:** PASS\n")
        close_sha = commit_all(root, trailer_message(f"close: {BUILD}", Close_Packet=BUILD))
    untracked = {"docs/scratch.txt": "scratch\n"} if untracked is None else untracked
    for rel, content in untracked.items():
        write(root, rel, content)
    return Framework(root=root, build_dir=build_dir, build=BUILD, source=source, close=close_sha, untracked=untracked)


def commit_only(root: Path, text: str, *paths: str) -> str:
    """Commit exactly `paths`: the root's untracked files stay untracked."""
    git(root, "add", "--", *paths)
    git(root, "commit", "-q", "-m", text)
    return head(root)


def message(root: Path, rev: str = "HEAD") -> str:
    return git(root, "log", "-1", "--format=%B", rev).stdout


def parent(root: Path, rev: str = "HEAD") -> str:
    return git(root, "rev-parse", f"{rev}^").stdout.strip()


def commit_files(root: Path, rev: str = "HEAD") -> list[str]:
    return git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", rev).stdout.split()


def tracked(root: Path) -> list[str]:
    return git(root, "ls-files").stdout.split()


def carried_line(text: str) -> str:
    return next(line for line in text.splitlines() if line.startswith("Carried: "))


def counts(added: int, replaced: int, deleted: int, unchanged: int) -> str:
    return f"Carried: {added} added, {replaced} replaced, {deleted} deleted, {unchanged} unchanged."


def wired_steps(wire: Wire) -> list[str]:
    return [" ".join(cmd) for cmd, _ in wire.calls]


def statuses(result) -> dict[str, str]:
    return {step.name: step.status for step in result.steps}


# --------------------------------------------------------------------------------------------
# Constants and the step list
# --------------------------------------------------------------------------------------------


def test_lockfiles_are_the_root_then_one_per_module():
    assert LOCKFILES == ("poetry.lock", "modules/core/poetry.lock", "modules/orchestrator/poetry.lock")


def test_framework_steps_names_in_order(tmp_path):
    assert [step.name for step in framework_steps(tmp_path, BUILD, None)] == STEP_NAMES


def test_the_engine_never_imports_rich():
    source = Path(inplace.__file__).read_text(encoding="utf-8")
    assert not re.search(r"^\s*(import rich|from rich)", source, re.M)


# --------------------------------------------------------------------------------------------
# Property 20: the promotion
# --------------------------------------------------------------------------------------------


def test_20_the_promotion_carries_the_build_and_commits_once(tmp_path, wire):
    fw = make_framework(tmp_path)
    plan = fw.plan()
    assert plan.untracked == ["docs/scratch.txt"]
    assert "modules/core/src/app/added.py" in plan.added
    assert "modules/core/src/app/engine.py" in plan.replaced
    assert plan.deleted == ["modules/core/src/app/root_only.py"]

    result = promote_framework(fw.root, fw.build, plan)
    assert result.success, result.errors
    assert [step.status for step in result.steps] == [PASS] * len(STEP_NAMES)

    # One commit, its parent the close packet, ending with the trailer.
    assert parent(fw.root) == fw.close
    text = message(fw.root)
    assert text.rstrip("\n").splitlines()[-1] == f"Promoted-Build: {BUILD}"
    assert f"Close packet: {fw.close}." in text
    assert f"Gates: GATE_Alpha_{BUILD}.md PASS." in text
    assert carried_line(text) == counts(
        len(plan.added) + len(LOCKFILES), len(plan.replaced), len(plan.deleted), len(plan.unchanged)
    )

    files = tree_of(fw.root)
    # modules/ replaced, added, and the repository-only file deleted.
    assert blob(fw.root, "HEAD", "modules/core/src/app/engine.py") == "from app.core import util\nnew = 2\n"
    assert blob(fw.root, "HEAD", "modules/core/src/app/added.py") == "added = 1\n"
    assert "modules/core/src/app/root_only.py" not in files
    assert not (fw.root / "modules/core/src/app/root_only.py").exists()
    # The repository's copy of each repository-owned path the build also holds.
    assert blob(fw.root, "HEAD", "README.md") == "framework readme\n"
    assert blob(fw.root, "HEAD", ALPHA) == "alpha v1\n"
    assert blob(fw.root, "HEAD", ".gitignore") == "data/\n.env\n__pycache__/\n"
    assert blob(fw.root, "HEAD", "docs/guide.md") == "guide\n"
    # The build's run state stays behind; the .env is the root's.
    assert not any(path.startswith((".ai/milestones/", ".ai/RETROSPECTIVE", ".ai/foreman")) for path in files)
    assert (fw.root / ".env").read_text() == ROOT_ENV
    assert ".env" not in tracked(fw.root)
    # pyproject.toml and docker-compose.yml as rewritten for the root.
    assert blob(fw.root, "HEAD", "pyproject.toml") == pyproject("fw", "0.2.0")
    assert blob(fw.root, "HEAD", "docker-compose.yml") == compose("fw", fw.root, "new")
    # The wire ran in the root, and the lockfiles it wrote are in the commit.
    assert wire.calls and all(cwd == fw.root for _, cwd in wire.calls)
    for lockfile in LOCKFILES:
        assert lockfile in commit_files(fw.root)
    # The untracked file is still untracked, and nothing else is left.
    assert git(fw.root, "status", "--porcelain", "--untracked-files=all").stdout == "?? docs/scratch.txt\n"
    assert verify_namespace(fw.root, files) == []


def test_20_the_wire_runs_each_step_once_in_order(tmp_path, wire):
    fw = make_framework(tmp_path)
    assert promote_framework(fw.root, fw.build, fw.plan()).success
    assert wired_steps(wire) == [
        "poetry install --no-interaction",
        "docker compose down",
        "docker compose up -d --build",
        *(
            f"docker compose exec -T delta bash -c cd /app/modules/{m} && poetry install --no-interaction"
            for m in MODULES
        ),
        "poetry run python3 -c import app.core; import app.orchestrator; print('OK')",
        "docker compose exec -T delta python3 -c import app.core; import app.orchestrator; print('OK')",
    ]


def test_20_a_build_tracked_env_is_never_planned_or_staged(tmp_path):
    fw = make_framework(tmp_path)
    write(fw.build_dir, ".env", "BUILD_ENV=the build's\n")
    git(fw.build_dir, "add", "-f", ".env")
    commit_all(fw.build_dir, "track a .env")
    plan = fw.plan()
    for listed in (plan.added, plan.replaced, plan.deleted, plan.unchanged):
        assert ".env" not in listed
    assert ".env" not in [carry.path for carry in plan.carry_files]
    result = promote_framework(fw.root, fw.build, plan)
    assert result.success, result.errors
    assert (fw.root / ".env").read_text() == ROOT_ENV
    assert ".env" not in tracked(fw.root)
    assert ".env" not in tree_of(fw.root)


def test_20_a_moved_file_counts_one_added_and_one_deleted(tmp_path, wire):
    wire.lockfiles = False
    fw = make_framework(
        tmp_path,
        root_extra={"modules/core/src/app/moved_from.py": "same = 1\n"},
        build_extra={"modules/core/src/delta/moved_to.py": "same = 1\n"},
    )
    plan = fw.plan()
    assert "modules/core/src/app/moved_to.py" in plan.added
    assert "modules/core/src/app/moved_from.py" in plan.deleted
    assert promote_framework(fw.root, fw.build, plan).success
    assert carried_line(message(fw.root)) == f"Carried: {plan.summary()}."


def test_20_without_a_manifest_name_both_files_read_the_roots_directory_name(tmp_path):
    fw = make_framework(tmp_path, root_name="my-framework")
    assert promote_framework(fw.root, fw.build, fw.plan()).success
    assert blob(fw.root, "HEAD", "pyproject.toml") == pyproject("my-framework", "0.2.0")
    assert blob(fw.root, "HEAD", "docker-compose.yml").splitlines()[0] == 'name: "my-framework"'


# --------------------------------------------------------------------------------------------
# Property 21: the namespace rename
# --------------------------------------------------------------------------------------------


def test_21_a_delta_build_lands_at_src_app_with_its_imports_renamed(tmp_path):
    fw = make_framework(tmp_path)
    assert promote_framework(fw.root, fw.build, fw.plan()).success
    assert blob(fw.root, "HEAD", "modules/core/src/app/engine.py").startswith("from app.core import util\n")
    assert blob(fw.root, "HEAD", "scripts/tool.py") == "import app.orchestrator\n"
    assert blob(fw.root, "HEAD", "modules/core/pyproject.toml") == module_pyproject("core", "app")
    assert not [path for path in tracked(fw.root) if "src/delta" in path]


# --------------------------------------------------------------------------------------------
# Property 22: the namespace verification
# --------------------------------------------------------------------------------------------


def test_22_a_surviving_delta_import_in_a_native_build_fails_before_the_wire(tmp_path, wire):
    fw = make_framework(
        tmp_path, native=True, build_extra={"modules/core/src/app/bad.py": "import delta.core\n"}
    )
    result = promote_framework(fw.root, fw.build, fw.plan())
    assert not result.success
    assert result.status_of("carve:verify_namespace") == FAIL
    assert "modules/core/src/app/bad.py" in result.errors[0]
    assert head(fw.root) == fw.close
    assert wire.calls == []
    assert all(statuses(result)[name] == "SKIP" for name in [*WIRE_STEPS, "seal:commit"])


def test_22_the_sweep_reads_only_the_trees_own_files(tmp_path, wire):
    fw = make_framework(tmp_path, native=True)
    # An ignored file under modules/ is never swept: the sweep asks git, never walks the tree.
    write(fw.root, ".gitignore", "data/\n.env\n__pycache__/\nmodules/core/src/app/ignored.py\n")
    commit_only(fw.root, "ignore a file", ".gitignore")
    write(fw.root, "modules/core/src/app/ignored.py", "import delta.core\n")
    result = promote_framework(fw.root, fw.build, fw.plan())
    assert result.success, result.errors


# --------------------------------------------------------------------------------------------
# Property 23: the steps and resume
# --------------------------------------------------------------------------------------------


def test_23_a_failed_wire_step_commits_nothing_and_resume_from_wire_commits_once(tmp_path, wire):
    fw = make_framework(tmp_path)
    wire.fail = "docker compose down"
    failed = promote_framework(fw.root, fw.build, fw.plan())
    assert not failed.success
    assert failed.status_of("wire:docker_rebuild") == FAIL
    assert head(fw.root) == fw.close

    wire.fail = None
    build_head = head(fw.build_dir)
    result = promote_framework(fw.root, fw.build, None, resume_from="wire")
    assert result.success, result.errors
    assert result.status_of("carve:write") == "SKIP"
    assert parent(fw.root) == fw.close
    lines = message(fw.root).rstrip("\n").splitlines()
    assert f"Build: {BUILD}, HEAD {build_head}." in lines
    assert f"Planned from: Alpha {fw.source}." in lines
    assert f"Gates: GATE_Alpha_{BUILD}.md PASS." in lines
    assert f"Close packet: {fw.close}." in lines
    assert f"Threshold: {THRESHOLD}." in lines
    assert f"Plan-Source: {fw.source}" in lines
    assert lines[-1] == f"Promoted-Build: {BUILD}"
    assert trailer(fw.root, "HEAD", "Plan-Source") == fw.source


def test_23_the_resumed_message_matches_a_planned_ones(tmp_path, wire):
    planned = make_framework(tmp_path / "a")
    plan = planned.plan()
    assert promote_framework(planned.root, planned.build, plan).success

    resumed = make_framework(tmp_path / "b")
    wire.fail = "docker compose down"
    assert not promote_framework(resumed.root, resumed.build, resumed.plan()).success
    wire.fail = None
    assert promote_framework(resumed.root, resumed.build, None, resume_from="wire").success

    def shape(fw: Framework) -> list[str]:
        text = message(fw.root)
        for value in (fw.close, fw.source, head(fw.build_dir)):
            text = text.replace(value, "<sha>")
        return text.splitlines()

    assert shape(resumed) == shape(planned)


def test_23_a_window_reaching_carve_write_with_no_plan_fails_naming_the_plan(tmp_path, wire):
    fw = make_framework(tmp_path)
    before = snapshot(fw.root)
    result = promote_framework(fw.root, fw.build, None, resume_from="carve")
    assert result.status_of("carve:write") == FAIL
    assert "needs the plan" in result.errors[0]
    assert snapshot(fw.root) == before
    assert wire.calls == []


def test_23_resume_from_reads_no_refusal(tmp_path, monkeypatch):
    fw = make_framework(tmp_path)
    plan = fw.plan()

    def refuse(*args, **kwargs):
        raise AssertionError("resuming never plans")

    monkeypatch.setattr(inplace, "plan_framework_promotion", refuse)
    assert promote_framework(fw.root, fw.build, plan, stop_after="carve").success
    assert promote_framework(fw.root, fw.build, None, resume_from="carve:verify_namespace").success
    assert parent(fw.root) == fw.close


def test_23_a_path_staged_by_hand_before_resume_from_seal_fails_naming_it(tmp_path):
    fw = make_framework(tmp_path)
    stopped = promote_framework(fw.root, fw.build, fw.plan(), stop_after="wire:verify_container_import")
    assert stopped.success
    assert stopped.status_of("seal:commit") == "SKIP"
    assert head(fw.root) == fw.close
    write(fw.root, "docs/foreign.txt", "foreign\n")
    git(fw.root, "add", "docs/foreign.txt")
    result = promote_framework(fw.root, fw.build, None, resume_from="seal:commit")
    assert result.status_of("seal:commit") == FAIL
    assert "docs/foreign.txt" in result.errors[0]
    assert head(fw.root) == fw.close


def test_23_no_commit_before_seal(tmp_path):
    fw = make_framework(tmp_path)
    result = promote_framework(fw.root, fw.build, fw.plan(), stop_after="wire")
    assert result.success
    assert head(fw.root) == fw.close
    assert git(fw.root, "diff", "--cached", "--name-only").stdout == ""


def test_23_the_dry_run_records_every_step_planned_and_writes_nothing(tmp_path, wire):
    fw = make_framework(tmp_path)
    before = snapshot(fw.root)
    result = promote_framework(fw.root, fw.build, fw.plan(), dry_run=True)
    assert [step.status for step in result.steps] == ["PLANNED"] * len(STEP_NAMES)
    assert snapshot(fw.root) == before
    assert wire.calls == []


# --------------------------------------------------------------------------------------------
# Property 24: the refusals, each its own case
# --------------------------------------------------------------------------------------------


def refused(fw: Framework, wire: Wire, error: type[Exception], match: str) -> str:
    """`promote_framework` with no plan refuses with `match`; HEAD and status unchanged, no wire."""
    before = (head(fw.root), status(fw.root), snapshot(fw.root))
    with pytest.raises(error) as caught:
        promote_framework(fw.root, fw.build, None)
    assert match in str(caught.value)
    assert (head(fw.root), status(fw.root), snapshot(fw.root)) == before
    assert wire.calls == []
    return str(caught.value)


def test_24_refuses_a_build_that_does_not_exist(tmp_path, wire):
    fw = make_framework(tmp_path)
    fw.build = "no-such-build"
    refused(fw, wire, ValueError, "no build no-such-build")


def test_24_refuses_a_satellite_build(tmp_path, wire):
    fw = make_framework(tmp_path)
    write(fw.build_dir, ".ai/source_root", "/somewhere/else\n")
    commit_all(fw.build_dir, "record a source root")
    refused(fw, wire, ValueError, "is a satellite build")


def test_24_refuses_a_root_that_is_not_a_git_repository(tmp_path, wire):
    fw = make_framework(tmp_path)
    shutil.rmtree(fw.root / ".git")
    with pytest.raises(ValueError, match="not a git repository"):
        promote_framework(fw.root, fw.build, None)
    assert wire.calls == []


def test_24_refuses_a_build_with_no_docker_compose(tmp_path, wire):
    fw = make_framework(tmp_path, build_drop=("docker-compose.yml",))
    refused(fw, wire, FileNotFoundError, "has no docker-compose.yml")


def test_24_refuses_a_root_manifest_with_no_satellite_table(tmp_path, wire):
    fw = make_framework(tmp_path)
    text = framework_manifest().replace(f'[satellite]\nthreshold = "{THRESHOLD}"\n', "")
    write(fw.root, "hard-assets.toml", text)
    refused(fw, wire, ValueError, "[satellite]")


def test_24_refuses_a_modified_tracked_file(tmp_path, wire):
    fw = make_framework(tmp_path)
    write(fw.root, "README.md", "edited\n")
    refused(fw, wire, ValueError, "is not clean")


def test_24_refuses_another_branch(tmp_path, wire):
    fw = make_framework(tmp_path)
    git(fw.root, "checkout", "-q", "-b", "other")
    refused(fw, wire, ValueError, "is on other, not its working branch main")


def test_24_refuses_no_close_packet(tmp_path, wire):
    fw = make_framework(tmp_path, close=False)
    refused(fw, wire, ValueError, f"no Close-Packet: {BUILD} commit")


def test_24_refuses_an_unclassified_build_path(tmp_path, wire):
    fw = make_framework(tmp_path, build_extra={"weird/thing.txt": "?\n"})
    refused(fw, wire, ValueError, "weird/thing.txt (build)")


def test_24_refuses_a_hand_edit_recording_a_commit_the_root_does_not_hold(tmp_path, wire):
    fw = make_framework(tmp_path)
    edit = commit_all(
        fw.build_dir,
        trailer_message("plan: hand edit Alpha", Source_Commit=FAKE_SHA),
        allow_empty=True,
    )
    text = refused(fw, wire, ValueError, "is not an ancestor")
    assert text == (
        f"the plan commit {edit[:12]} records Source-Commit: {FAKE_SHA}, "
        f"which is not an ancestor of {fw.root}'s HEAD"
    )


def test_24_the_satellite_refusal_comes_before_the_root_refusals(tmp_path, wire):
    fw = make_framework(tmp_path, close=False)
    write(fw.build_dir, ".ai/source_root", "/somewhere/else\n")
    commit_all(fw.build_dir, "record a source root")
    git(fw.root, "checkout", "-q", "-b", "other")
    refused(fw, wire, ValueError, "is a satellite build")


def test_24_the_source_refusal_comes_before_the_carry_refusals(tmp_path, wire):
    fw = make_framework(tmp_path, build_drop=("docker-compose.yml",), close=False)
    write(fw.root, "README.md", "edited\n")
    refused(fw, wire, FileNotFoundError, "has no docker-compose.yml")


# --------------------------------------------------------------------------------------------
# Property 43: staging isolation
# --------------------------------------------------------------------------------------------


def test_43_seal_stages_only_build_owned_paths(tmp_path):
    fw = make_framework(
        tmp_path,
        build_extra={"docs/notes.md": "the build's notes\n"},
        untracked={"docs/notes.md": "the root's notes\n"},
    )
    plan = fw.plan()
    assert plan.untracked == ["docs/notes.md"]
    assert promote_framework(fw.root, fw.build, plan).success
    assert "docs/notes.md" not in commit_files(fw.root)
    assert "docs/notes.md" not in tree_of(fw.root)
    assert git(fw.root, "status", "--porcelain", "--untracked-files=all").stdout == "?? docs/notes.md\n"
    assert (fw.root / "docs/notes.md").read_text() == "the root's notes\n"


def test_43_a_resumed_seal_with_no_plan_stages_only_build_owned_paths(tmp_path, wire):
    fw = make_framework(
        tmp_path,
        build_extra={"docs/notes.md": "the build's notes\n"},
        untracked={"docs/notes.md": "the root's notes\n"},
    )
    wire.fail = "docker compose down"
    assert not promote_framework(fw.root, fw.build, fw.plan()).success
    wire.fail = None
    assert promote_framework(fw.root, fw.build, None, resume_from="wire").success
    assert "docs/notes.md" not in commit_files(fw.root)
    assert git(fw.root, "status", "--porcelain", "--untracked-files=all").stdout == "?? docs/notes.md\n"
    assert (fw.root / "docs/notes.md").read_text() == "the root's notes\n"


# --------------------------------------------------------------------------------------------
# Property 44 (b): the plan given is the plan that runs
# --------------------------------------------------------------------------------------------


def test_44b_a_plan_made_beforehand_runs_without_replanning(tmp_path, monkeypatch):
    fw = make_framework(tmp_path)
    plan = fw.plan()

    def refuse(*args, **kwargs):
        raise AssertionError("the given plan is never re-planned")

    monkeypatch.setattr(inplace, "plan_framework_promotion", refuse)
    result = promote_framework(fw.root, fw.build, plan)
    assert result.success, result.errors
    assert parent(fw.root) == fw.close


# --------------------------------------------------------------------------------------------
# Property 48: the root's name
# --------------------------------------------------------------------------------------------


def test_48_the_manifest_name_names_pyproject_and_compose(tmp_path):
    fw = make_framework(tmp_path, name="directive-loop")
    assert promote_framework(fw.root, fw.build, fw.plan()).success
    assert 'name = "directive-loop"' in blob(fw.root, "HEAD", "pyproject.toml").splitlines()
    text = blob(fw.root, "HEAD", "docker-compose.yml")
    assert text.splitlines()[0] == 'name: "directive-loop"'
    assert f"      - {fw.root}:/app\n" in text
    assert f"      - {fw.root}/data:/app/data\n" in text
    assert str(fw.build_dir) not in text


def test_48_without_a_name_both_read_the_roots_directory_name(tmp_path):
    fw = make_framework(tmp_path)
    assert promote_framework(fw.root, fw.build, fw.plan()).success
    assert 'name = "fw"' in blob(fw.root, "HEAD", "pyproject.toml").splitlines()
    assert blob(fw.root, "HEAD", "docker-compose.yml").splitlines()[0] == 'name: "fw"'


# --------------------------------------------------------------------------------------------
# Property 30: Plan-Source, and a release from the promoted root
# --------------------------------------------------------------------------------------------


def test_30_the_promotion_carries_plan_source_and_a_release_publishes_the_planned_directive(tmp_path):
    fw = make_framework(tmp_path)
    plan = fw.plan()
    assert plan.plan_source == fw.source
    assert promote_framework(fw.root, fw.build, plan).success
    promotion = head(fw.root)
    assert trailer(fw.root, promotion, "Plan-Source") == fw.source

    write(fw.root, "hard-assets.toml", framework_manifest(plan_rule=True))
    write(fw.root, ALPHA, "alpha v3, amended after the plan\n")
    commit_only(fw.root, "the plan rule and an amended directive", "hard-assets.toml", ALPHA)

    release = apply_release(plan_release(fw.root, "v1"))
    assert blob(fw.root, release, ALPHA) == "alpha v1\n"
    assert trailer(fw.root, release, "Plan-Source") == fw.source
