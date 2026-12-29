"""The in-place promotion of a framework build, one test per carried case.

Every test runs on real git repositories: a framework repository, and a closed build of it in its
own `data/`. No test reaches `poetry` or `docker`.
"""

import ast
import builtins
import io
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from delta_console import inplace, promote_build
from delta_console.cli import main
from delta_console.inplace import (
    LOCKFILES,
    plan_framework_promotion,
    promote_framework,
    write_license,
)
from delta_console.promote_build import verify_namespace
from delta_console.satellite import apply_release, plan_release, read_plan_source
from delta_console.steps import FAIL, PASS
from tests.gitrepo import git, head, init_repo, snapshot, status
from tests.test_satellite import commit, committed, message_of, tree, write

BUILD = "dl-51-1"
LAST_WIRE = "wire:verify_container_import"
ENV_TEXT = "HOST_PROJECT_ROOT=/elsewhere\nSECRET=1\n"
_SOCKET = "      - /var/run/docker.sock:/var/run/docker.sock\n"

OWN_RULE = """
[[rule]]
paths = ["README.md", "hard-assets.toml", ".gitignore", ".ai/**", "docs/**"]
promote = "carry"
source = "parent"
publish = false
reason = "the repository's own"
"""

BUILT_RULE = """
[[rule]]
paths = ["pyproject.toml", "docker-compose.yml", "poetry.lock", "modules/**", "scripts/**"]
promote = "drop"
publish = true
reason = "built"
"""

PLAN_RULE = """
[[rule]]
paths = [".ai/_directives/**"]
promote = "carry"
source = "parent"
publish = "plan"
reason = "published as planned"
"""

TABLE = '[satellite]\nthreshold = "v1"\n'
MANIFEST = TABLE + OWN_RULE + BUILT_RULE

_MODULE_PYPROJECTS = {
    "modules/core/pyproject.toml": '[tool.poetry]\nname = "core"\n',
    "modules/orchestrator/pyproject.toml": '[tool.poetry]\nname = "orchestrator"\n',
}

ROOT_FILES = {
    ".gitignore": ".env\ndata/\n",
    "README.md": "repo readme\n",
    "docs/guide.md": "guide\n",
    ".ai/_directives/Alpha.md": "# Alpha as planned\n",
    "pyproject.toml": '[tool.poetry]\nname = "fw"\n',
    "docker-compose.yml": "name: old\n",
    **_MODULE_PYPROJECTS,
    "modules/core/src/app/core/__init__.py": "A = 1\n",
    "modules/core/src/app/core/old.py": "OLD = 1\n",
    "modules/orchestrator/src/app/orchestrator/__init__.py": "x = 1\n",
    "scripts/run.py": "import app.core\n",
}


def build_tree(build_dir: Path) -> dict[str, str]:
    """The tracked files of an `app.*`-native build."""
    return {
        ".gitignore": ".env\npoetry.lock\n",
        "README.md": "build readme\n",
        ".ai/_directives/Alpha.md": "# Alpha, the build's copy\n",
        ".ai/milestones/MILESTONE_1.md": "one\n",
        ".ai/RETROSPECTIVE.md": "retro\n",
        ".ai/foreman_state.json": "{}\n",
        "pyproject.toml": (
            f'[tool.poetry]\nname = "{build_dir.name}"\n'
            'packages = [{include = "app", from = "modules/core/src"}]\n'
        ),
        "docker-compose.yml": (
            f"name: {build_dir.name}\nservices:\n  delta:\n    volumes:\n"
            f"      - {build_dir}:/workspace\n" + _SOCKET
        ),
        **_MODULE_PYPROJECTS,
        "modules/core/src/app/core/__init__.py": "A = 2\n",
        "modules/core/src/app/core/new.py": "NEW = 1\n",
        "modules/orchestrator/src/app/orchestrator/__init__.py": "x = 1\n",
        "scripts/run.py": "import app.core\n",
    }


@dataclass
class Framework:
    root: Path
    build: Path
    source: str  # the commit the build was planned from
    close: str | None

    def plan(self):
        return plan_framework_promotion(self.root, BUILD)

    def promote(self, **kwargs):
        return promote_framework(self.root, BUILD, None, **kwargs)

    def resume(self, step: str = "seal:commit"):
        return promote_framework(self.root, BUILD, None, resume_from=step)

    def stop_before_seal(self) -> None:
        assert self.promote(stop_after=LAST_WIRE).errors == []

    def close_packet(self) -> str:
        git(self.root, "commit", "--allow-empty", "-m", f"close\n\nClose-Packet: {BUILD}")
        self.close = head(self.root)
        return self.close


def make_framework(
    tmp_path: Path,
    *,
    manifest: str = MANIFEST,
    root_files: dict[str, str] | None = None,
    build_files: dict[str, str | None] | None = None,
    delta: bool = False,
    close: bool = True,
) -> Framework:
    """`build_files` overrides the build's defaults; None leaves a default out."""
    root = init_repo(tmp_path / "fw", commit=False)
    write(root, {**ROOT_FILES, **(root_files or {}), "hard-assets.toml": manifest})
    source = commit(root, "seed the framework")
    write(root, {".env": ENV_TEXT})

    build = init_repo(root / "data" / BUILD, commit=False)
    files = build_tree(build)
    if delta:
        files = {
            path.replace("/src/app/", "/src/delta/"): text.replace("app.core", "delta.core")
            for path, text in files.items()
        }
    files.update(build_files or {})
    write(build, {path: text for path, text in files.items() if text is not None})
    commit(build, "chore: scaffold")
    commit(build, f"plan: Alpha\n\nSource-Commit: {source}")

    world = Framework(root, build, source, None)
    if close:
        world.close_packet()
    return world


class Wire:
    """Promote's `run`: `git` is real, every other command is recorded and faked."""

    def __init__(self, real):
        self.real = real
        self.calls: list[tuple[list[str], Path]] = []
        self.fail: str | None = None  # a command holding this text fails
        self.locks = True  # whether an install writes its lockfile

    def __call__(self, cmd, **kwargs):
        if cmd[0] == "git":
            return self.real(cmd, **kwargs)
        self.calls.append((cmd, Path(kwargs["cwd"])))
        line = " ".join(cmd)
        if self.fail is not None and self.fail in line:
            raise RuntimeError(f"`{line}` exited 1: boom")
        if self.locks:
            if cmd[:2] == ["poetry", "install"]:
                write(Path(kwargs["cwd"]), {"poetry.lock": "root lock\n"})
            elif "poetry install" in cmd[-1]:
                module = cmd[-1].split("/app/modules/")[1].split()[0]
                write(Path(kwargs["cwd"]), {f"modules/{module}/poetry.lock": f"{module} lock\n"})
        return ""

    def commands(self) -> list[str]:
        return [" ".join(cmd) for cmd, _ in self.calls]


@pytest.fixture
def wire(monkeypatch):
    fake = Wire(promote_build.run)
    monkeypatch.setattr(promote_build, "run", fake)
    monkeypatch.setattr(promote_build, "poll_container_up", lambda root, timeout=None: True)
    return fake


@pytest.fixture(autouse=True)
def _no_live_boundary(wire, monkeypatch):
    real = subprocess.run

    def guarded(cmd, *args, **kwargs):
        if cmd[0] != "git" or "push" in cmd:
            raise AssertionError(f"a forbidden process was started: {cmd}")
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", guarded)


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def changes(repo: Path) -> dict[str, str]:
    """`{path: status}` of HEAD's commit."""
    listing = git(
        repo, "diff-tree", "--no-commit-id", "-r", "--no-renames", "--name-status", "-z", "HEAD"
    ).stdout.split("\0")
    return dict(zip(listing[1::2], listing[::2]))


def parent_of_head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD^").stdout.strip()


def carried_line(repo: Path) -> str:
    return next(line for line in message_of(repo).splitlines() if line.startswith("Carried: "))


def detail(result, name: str) -> str:
    return next(step.detail for step in result.steps if step.name == name)


def assert_promoted(world: Framework, result) -> None:
    assert result.errors == []
    assert result.status_of("seal:commit") == PASS
    assert parent_of_head(world.root) == world.close
    assert message_of(world.root).endswith(f"\nPromoted-Build: {BUILD}")


# --- 20: the whole promotion ---------------------------------------------------------------------


def test_20_the_whole_promotion(tmp_path, wire):
    world = make_framework(tmp_path)
    root = world.root
    write(root, {"docs/loose.md": "mine\n"})
    write(world.build, {".ai/reports/GATE_SD01_OPERATOR_PASS.md": "**Overall Result:** PASS\n"})

    result = world.promote()

    assert_promoted(world, result)
    assert changes(root) == {
        "docker-compose.yml": "M",
        "pyproject.toml": "M",
        "modules/core/src/app/core/__init__.py": "M",
        "modules/core/src/app/core/new.py": "A",
        "modules/core/src/app/core/old.py": "D",
        "poetry.lock": "A",
        "modules/core/poetry.lock": "A",
        "modules/orchestrator/poetry.lock": "A",
    }
    assert not (root / "modules/core/src/app/core/old.py").exists()
    assert committed(root, "README.md") == "repo readme\n"
    assert committed(root, ".ai/_directives/Alpha.md") == "# Alpha as planned\n"
    assert committed(root, ".gitignore") == ".env\ndata/\n"
    for path in (".ai/milestones", ".ai/RETROSPECTIVE.md", ".ai/foreman_state.json"):
        assert not (root / path).exists()
    assert (root / ".env").read_text() == ENV_TEXT
    assert committed(root, "pyproject.toml") == (
        '[tool.poetry]\nname = "fw"\npackages = [{include = "app", from = "modules/core/src"}]\n'
    )
    compose = committed(root, "docker-compose.yml")
    assert compose.splitlines()[0] == 'name: "fw"'
    assert f"      - {root}:/workspace\n" in compose
    assert f"      - {root}/data:/app/data\n" in compose
    assert str(world.build) not in compose

    assert {cwd for _, cwd in wire.calls} == {root}
    assert wire.commands() == [
        "poetry install --no-interaction",
        "docker compose down",
        "docker compose up -d --build",
        "docker compose exec -T delta bash -c cd /app/modules/core && poetry install "
        "--no-interaction",
        "docker compose exec -T delta bash -c cd /app/modules/orchestrator && poetry install "
        "--no-interaction",
        "poetry run python3 -c import app.core; import app.orchestrator; print('OK')",
        "docker compose exec -T delta python3 -c import app.core; import app.orchestrator; "
        "print('OK')",
    ]

    assert git(root, "status", "--porcelain", "--untracked-files=all").stdout == "?? docs/loose.md\n"
    assert verify_namespace(root, list(tree(root))) == []
    lines = message_of(root).splitlines()
    assert f"Close packet: {world.close}." in lines
    assert "Gates: GATE_SD01_OPERATOR_PASS.md PASS." in lines
    assert "Carried: 4 added, 3 replaced, 1 deleted, 4 unchanged." in lines


def test_20_the_step_names_in_order(tmp_path):
    result = make_framework(tmp_path).promote(dry_run=True)

    assert [(step.name, step.status) for step in result.steps] == [
        (name, "PLANNED")
        for name in (
            "carve:write",
            "carve:verify_namespace",
            "wire:host_poetry_install",
            "wire:docker_rebuild",
            "wire:container_poetry_core",
            "wire:container_poetry_orchestrator",
            "wire:verify_host_import",
            "wire:verify_container_import",
            "seal:commit",
        )
    ]


def test_20_a_env_the_build_tracks_is_left_out(tmp_path):
    world = make_framework(tmp_path)
    write(world.build, {".env": "HOST_PROJECT_ROOT=/the/build\n"})
    git(world.build, "add", "-f", ".env")
    git(world.build, "commit", "-m", "track .env")

    plan = world.plan()
    assert ".env" not in [*plan.added, *plan.replaced, *plan.deleted, *plan.unchanged]
    result = promote_framework(world.root, BUILD, plan)

    assert_promoted(world, result)
    assert (world.root / ".env").read_text() == ENV_TEXT
    assert ".env" not in tree(world.root)


def test_20_a_moved_file_is_one_added_and_one_deleted(tmp_path, wire):
    wire.locks = False
    world = make_framework(
        tmp_path,
        root_files={"modules/core/moved_from.py": "MOVED = 1\n"},
        build_files={"modules/core/moved_to.py": "MOVED = 1\n"},
    )
    plan = world.plan()

    result = promote_framework(world.root, BUILD, plan)

    assert_promoted(world, result)
    assert changes(world.root)["modules/core/moved_from.py"] == "D"
    assert changes(world.root)["modules/core/moved_to.py"] == "A"
    assert carried_line(world.root) == f"Carried: {plan.summary()}."


@pytest.mark.parametrize(
    "old, new",
    [
        ("modules/core/Thing.py", "modules/core/thing.py"),
        ("modules/core/Pkg/a.py", "modules/core/pkg/a.py"),
    ],
)
def test_20_a_move_that_changes_only_the_case(tmp_path, wire, old, new):
    wire.locks = False
    world = make_framework(
        tmp_path, root_files={old: "OLD = 1\n"}, build_files={new: "NEW = 1\n"}
    )
    plan = world.plan()

    result = promote_framework(world.root, BUILD, plan)

    assert_promoted(world, result)
    assert changes(world.root)[old] == "D"
    assert changes(world.root)[new] == "A"
    assert carried_line(world.root) == f"Carried: {plan.summary()}."


def test_20_an_undecodable_byte_is_carried_as_it_is(tmp_path, wire):
    wire.locks = False
    world = make_framework(tmp_path)
    ignored = world.build / ".gitignore"
    ignored.write_bytes(ignored.read_bytes() + b"# caf\xe9\n")
    core = world.build / "modules/core/pyproject.toml"
    core.write_bytes(core.read_bytes() + b"# caf\xe9\n")
    git(world.build, "add", "-A")
    git(world.build, "commit", "-m", "latin-1")

    assert_promoted(world, promote_framework(world.root, BUILD, world.plan()))

    assert (world.root / "modules/core/pyproject.toml").read_bytes().endswith(b"# caf\xe9\n")


def test_20_a_carved_file_the_root_ignores_is_committed(tmp_path):
    world = make_framework(
        tmp_path,
        root_files={".gitignore": ".env\ndata/\nmodules/core/generated.py\n"},
        build_files={"modules/core/generated.py": "GENERATED = 1\n"},
    )
    plan = world.plan()
    assert "modules/core/generated.py" in plan.added

    result = promote_framework(world.root, BUILD, plan)

    assert_promoted(world, result)
    assert committed(world.root, "modules/core/generated.py") == "GENERATED = 1\n"


def test_20_an_ignored_lockfile_nothing_holds_is_not_committed(tmp_path):
    world = make_framework(
        tmp_path, root_files={".gitignore": ".env\ndata/\nmodules/core/poetry.lock\n"}
    )

    result = world.promote()

    assert_promoted(world, result)
    assert (world.root / "modules/core/poetry.lock").is_file()
    assert "modules/core/poetry.lock" not in tree(world.root)
    assert "modules/orchestrator/poetry.lock" in changes(world.root)
    assert status(world.root) == ""


def test_the_lockfiles_by_value():
    assert LOCKFILES == (
        "poetry.lock",
        "modules/core/poetry.lock",
        "modules/orchestrator/poetry.lock",
    )


def test_a_file_that_becomes_a_directory_takes_no_ignored_file(tmp_path):
    world = make_framework(
        tmp_path,
        root_files={".gitignore": ".env\ndata/\n*.cache\n", "modules/core/thing": "file\n"},
        build_files={"modules/core/thing/inner.py": "INNER = 1\n"},
    )
    world.stop_before_seal()
    write(world.root, {"modules/core/thing/junk.cache": "junk\n"})

    result = world.resume()

    assert_promoted(world, result)
    paths = tree(world.root)
    assert "modules/core/thing/inner.py" in paths
    assert "modules/core/thing" not in paths
    assert "modules/core/thing/junk.cache" not in paths


def test_a_directory_that_becomes_a_link_is_committed(tmp_path):
    world = make_framework(tmp_path, root_files={"modules/core/d/x.py": "X = 1\n"})
    write(world.build, {"modules/core/e/x.py": "X = 1\n"})
    (world.build / "modules/core/d").symlink_to("e")
    commit(world.build, "a link")

    result = world.promote()

    assert_promoted(world, result)
    paths = tree(world.root)
    assert paths["modules/core/d"] == "120000"
    assert "modules/core/d/x.py" not in paths
    assert status(world.root) == ""


# --- 21, 22: the namespace -----------------------------------------------------------------------


def test_21_a_delta_build_lands_at_src_app_renamed(tmp_path):
    world = make_framework(
        tmp_path,
        delta=True,
        build_files={"modules/core/src/delta/core/new.py": "from delta.orchestrator import x\n"},
    )

    result = world.promote()

    assert_promoted(world, result)
    assert committed(world.root, "modules/core/src/app/core/new.py") == (
        "from app.orchestrator import x\n"
    )
    assert committed(world.root, "scripts/run.py") == "import app.core\n"
    assert not [path for path in tree(world.root) if "src/delta" in path]


def test_22_a_surviving_delta_import_fails_the_verifier(tmp_path, wire):
    world = make_framework(
        tmp_path, build_files={"modules/core/src/app/core/new.py": "import delta.core\n"}
    )

    result = world.promote()

    assert result.status_of("carve:verify_namespace") == FAIL
    assert "modules/core/src/app/core/new.py:1" in detail(result, "carve:verify_namespace")
    assert result.status_of("wire:host_poetry_install") == "SKIP"
    assert wire.calls == []
    assert head(world.root) == world.close


def test_the_verifier_reads_no_ignored_file(tmp_path):
    world = make_framework(tmp_path, root_files={".gitignore": ".env\ndata/\n.venv/\n"})
    write(world.root, {"modules/core/.venv/dep.py": "import delta.core\n"})

    result = world.promote()

    assert_promoted(world, result)


# --- 23: a resumed run ---------------------------------------------------------------------------


def test_23_a_failed_wire_then_a_resume(tmp_path, wire):
    world = make_framework(tmp_path)
    write(world.build, {".ai/reports/GATE_SD01_OPERATOR_PASS.md": "**Overall Result:** PASS\n"})
    wire.fail = "compose up"

    result = world.promote()

    assert result.status_of("wire:docker_rebuild") == FAIL
    assert result.status_of("seal:commit") == "SKIP"
    assert head(world.root) == world.close

    wire.fail = None
    result = world.resume("wire")

    assert_promoted(world, result)
    assert result.status_of("carve:write") == "SKIP"
    lines = message_of(world.root).splitlines()
    assert f"Build: {BUILD}, HEAD {head(world.build)}." in lines
    assert f"Close packet: {world.close}." in lines
    assert "Gates: GATE_SD01_OPERATOR_PASS.md PASS." in lines
    assert f"Plan-Source: {world.source}" in lines
    assert f"Planned from: Alpha {world.source}." in lines
    assert "Threshold: v1." in lines


def test_23_carve_write_needs_the_plan(tmp_path, wire):
    world = make_framework(tmp_path)

    result = world.resume("carve")

    assert result.status_of("carve:write") == FAIL
    assert "plan" in detail(result, "carve:write")
    assert head(world.root) == world.close
    assert wire.calls == []


def test_23_a_hand_staged_path_refuses_the_seal(tmp_path):
    world = make_framework(tmp_path)
    world.stop_before_seal()
    write(world.root, {"docs/foreign.txt": "f\n"})
    git(world.root, "add", "docs/foreign.txt")

    result = world.resume()

    assert result.status_of("seal:commit") == FAIL
    assert "docs/foreign.txt" in detail(result, "seal:commit")
    assert head(world.root) == world.close


def test_23_hand_staged_paths_are_named_sorted(tmp_path):
    world = make_framework(tmp_path)
    world.stop_before_seal()
    for path in ("docs/zz.txt", "docs/aa.txt"):
        write(world.root, {path: "f\n"})
        git(world.root, "add", path)

    said = detail(world.resume(), "seal:commit")

    assert said.index("docs/aa.txt") < said.index("docs/zz.txt")


def test_23a_a_refused_seal_is_resumed(tmp_path):
    world = make_framework(tmp_path)
    world.stop_before_seal()
    write(world.root, {"docs/foreign.txt": "f\n"})
    git(world.root, "add", "docs/foreign.txt")
    old = "modules/core/src/app/core/old.py"

    assert world.resume().status_of("seal:commit") == FAIL
    staged = git(world.root, "diff", "--cached", "--name-status", "--no-renames").stdout
    assert f"D\t{old}" in staged.splitlines()

    git(world.root, "rm", "-q", "--cached", "docs/foreign.txt")
    (world.root / "docs/foreign.txt").unlink()
    result = world.resume()

    assert_promoted(world, result)
    assert changes(world.root)[old] == "D"
    assert ", 1 deleted, " in message_of(world.root)
    assert "docs/foreign.txt" not in tree(world.root)
    assert status(world.root) == ""


def test_23b_a_repository_path_moved_to_a_built_one_refuses(tmp_path):
    world = make_framework(tmp_path)
    world.stop_before_seal()
    git(world.root, "mv", ".ai/_directives/Alpha.md", "modules/moved.md")

    result = world.resume()

    assert result.status_of("seal:commit") == FAIL
    assert ".ai/_directives/Alpha.md" in detail(result, "seal:commit")
    assert head(world.root) == world.close


def test_23c_a_resumed_seal_rereads_no_refusal_of_the_plan_source(tmp_path):
    world = make_framework(tmp_path)
    world.stop_before_seal()
    commit(world.build, f"plan: amend Alpha\n\nSource-Commit: {'a' * 40}")
    with pytest.raises(ValueError, match="is not an ancestor of"):
        read_plan_source(world.root, world.build)

    result = world.resume()

    assert_promoted(world, result)
    assert "Plan-Source" not in message_of(world.root)


# --- 24, 61, 69: the refusals --------------------------------------------------------------------


def _satellite_build(world: Framework) -> str:
    write(world.build, {".ai/source_root": "/somewhere\n"})
    return "is a satellite build"


def _modified_file(world: Framework) -> str:
    write(world.root, {"README.md": "edited\n"})
    return "is not clean"


def _another_branch(world: Framework) -> str:
    git(world.root, "checkout", "-q", "-b", "other")
    return "is on other, not its working branch main"


def _unclassified_path(world: Framework) -> str:
    write(world.build, {"stray.txt": "s\n"})
    commit(world.build, "stray")
    return "no rule of hard-assets.toml classifies: stray.txt"


def _no_compose(world: Framework) -> str:
    git(world.build, "rm", "-q", "docker-compose.yml")
    git(world.build, "commit", "-m", "no compose")
    return "has no docker-compose.yml"


def _unheld_hand_edit(world: Framework) -> str:
    edit = commit(world.build, f"plan: amend Alpha\n\nSource-Commit: {'a' * 40}")
    return (
        f"the plan commit {edit[:12]} records Source-Commit: {'a' * 40}, which is not an "
        f"ancestor of {world.root}'s HEAD"
    )


def assert_refused(world: Framework, expected: str, wire: Wire) -> None:
    before = (head(world.root), snapshot(world.root))
    with pytest.raises((ValueError, FileNotFoundError)) as error:
        world.promote()
    assert expected in str(error.value)
    assert (head(world.root), snapshot(world.root)) == before
    assert wire.calls == []


@pytest.mark.parametrize(
    "spoil",
    [
        _satellite_build,
        _modified_file,
        _another_branch,
        _unclassified_path,
        _no_compose,
        _unheld_hand_edit,
    ],
)
def test_24_each_refusal_writes_nothing(tmp_path, wire, spoil):
    world = make_framework(tmp_path)

    assert_refused(world, spoil(world), wire)


def test_24_no_close_packet(tmp_path, wire):
    world = make_framework(tmp_path, close=False)

    assert_refused(world, f"no Close-Packet: {BUILD} commit", wire)


def test_24_no_satellite_table(tmp_path, wire):
    world = make_framework(tmp_path, manifest=OWN_RULE + BUILT_RULE)

    assert_refused(world, "not a satellite's manifest", wire)


def test_61_a_refusal_through_main(tmp_path, wire, capsys):
    world = make_framework(tmp_path, close=False)
    before = snapshot(world.root)
    argv = ["promote", "framework", "--build", BUILD, "-y", "--framework-root", str(world.root)]

    assert main(argv) == 2

    error = capsys.readouterr().err
    assert error.startswith("error: ")
    assert f"no Close-Packet: {BUILD} commit" in error
    assert snapshot(world.root) == before
    assert wire.calls == []


def test_69_the_satellite_check_then_the_repository_check(tmp_path, wire):
    world = make_framework(tmp_path, build_files={"docker-compose.yml": None})
    write(world.build, {".ai/source_root": "/somewhere\n"})
    shutil.rmtree(world.root / ".git")

    with pytest.raises(ValueError, match="is a satellite build"):
        world.promote()

    (world.build / ".ai/source_root").unlink()
    with pytest.raises(ValueError, match="not a git repository"):
        world.promote()
    assert wire.calls == []


def test_69_the_plan_source_is_read_last(tmp_path):
    world = make_framework(tmp_path, close=False, build_files={"stray.txt": "s\n"})
    commit(world.build, f"plan: amend Alpha\n\nSource-Commit: {'a' * 40}")

    with pytest.raises(ValueError, match="no Close-Packet"):
        world.plan()

    world.close_packet()
    with pytest.raises(ValueError, match="classifies: stray.txt"):
        world.plan()

    git(world.build, "rm", "-q", "stray.txt")
    git(world.build, "commit", "-m", "no stray")
    with pytest.raises(ValueError, match="is not an ancestor of"):
        world.plan()


# --- 30: the plan source, then a release ---------------------------------------------------------


def test_30_a_release_publishes_an_amended_directive_as_planned(tmp_path):
    world = make_framework(tmp_path)
    assert_promoted(world, world.promote())
    write(
        world.root,
        {
            "hard-assets.toml": TABLE + PLAN_RULE + OWN_RULE + BUILT_RULE,
            ".ai/_directives/Alpha.md": "# Alpha amended\n",
        },
    )
    commit(world.root, "the plan rule and an amendment")
    assert f"Plan-Source: {world.source}" in git(world.root, "log", "--format=%B").stdout

    release = plan_release(world.root, "v1")
    apply_release(release)

    assert release.plan_source == world.source
    shown = git(world.root, "show", "release:.ai/_directives/Alpha.md").stdout
    assert shown == "# Alpha as planned\n"


# --- 43: only build-owned paths ------------------------------------------------------------------


def test_43_an_untracked_repository_file_is_never_staged(tmp_path, wire):
    world = make_framework(tmp_path, build_files={"docs/notes.md": "the build's\n"})
    write(world.root, {"docs/notes.md": "mine\n"})
    plan = world.plan()
    assert "docs/notes.md" in plan.untracked

    result = promote_framework(world.root, BUILD, plan)

    assert_promoted(world, result)
    assert "docs/notes.md" not in changes(world.root)
    listed = git(world.root, "status", "--porcelain", "--untracked-files=all").stdout
    assert listed == "?? docs/notes.md\n"
    assert (world.root / "docs/notes.md").read_text() == "mine\n"


def test_43_a_tracked_env_is_never_staged(tmp_path):
    manifest = TABLE + OWN_RULE + BUILT_RULE.replace('"scripts/**"', '"scripts/**", ".env"')
    world = make_framework(tmp_path, manifest=manifest)
    git(world.root, "add", "-f", ".env")
    git(world.root, "commit", "-m", "track .env")
    world.close_packet()
    world.stop_before_seal()
    assert (world.root / ".env").read_text() == ENV_TEXT
    write(world.root, {".env": "edited\n"})

    result = world.resume()

    assert_promoted(world, result)
    assert ".env" not in changes(world.root)
    assert committed(world.root, ".env") == ENV_TEXT


# --- 44: the confirmed plan is the plan that runs ------------------------------------------------


def test_44a_a_build_commit_made_at_the_prompt_is_not_carried(tmp_path, monkeypatch):
    world = make_framework(tmp_path, delta=True)

    def answer(prompt):
        write(world.build, {"modules/core/src/delta/late.py": "LATE = 1\n"})
        commit(world.build, "late")
        return "y"

    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr(builtins, "input", answer)
    argv = ["promote", "framework", "--build", BUILD, "--framework-root", str(world.root)]

    assert main(argv) == 0

    assert (world.build / "modules/core/src/delta/late.py").is_file()
    assert not (world.root / "modules/core/src/app/late.py").exists()
    assert "modules/core/src/app/late.py" not in tree(world.root)


def test_44b_a_given_plan_is_not_made_again(tmp_path, monkeypatch):
    world = make_framework(tmp_path)
    plan = world.plan()

    def refuse(*args):
        raise AssertionError("planned again")

    monkeypatch.setattr("delta_console.inplace.plan_framework_promotion", refuse)

    assert_promoted(world, promote_framework(world.root, BUILD, plan))


# --- 48, 76, 78: the name, the gates and the licence ---------------------------------------------


def test_48_the_manifests_name(tmp_path):
    named = TABLE + 'name = "directive-loop"\n' + OWN_RULE + BUILT_RULE
    world = make_framework(tmp_path, manifest=named)

    assert_promoted(world, world.promote())

    assert 'name = "directive-loop"\n' in committed(world.root, "pyproject.toml")
    compose = committed(world.root, "docker-compose.yml")
    assert compose.splitlines()[0] == 'name: "directive-loop"'
    assert f"      - {world.root}:/workspace\n" in compose
    assert f"      - {world.root}/data:/app/data\n" in compose


def test_76_the_gates_are_the_builds(tmp_path):
    world = make_framework(tmp_path)
    write(
        world.build,
        {
            ".ai/reports/GATE_SD03a_OPERATOR_PASS.md": (
                "**Overall Result:** FAIL\n**Accepted by the Operator:** fixed at promotion\n"
            ),
            ".ai/reports/GATE_SD01_OPERATOR_PASS.md": "**Overall Result:** PASS\n",
            ".ai/reports/GATE_SD02_NOTES.md": "**Overall Result:** PASS\n",
        },
    )
    write(world.root, {f".ai/reports/GATE_Alpha_{BUILD}.md": "**Overall Result:** PASS\n"})

    assert world.plan().gates == [
        ("GATE_SD01_OPERATOR_PASS.md", "PASS"),
        ("GATE_SD03a_OPERATOR_PASS.md", "FAIL (accepted by the Operator: fixed at promotion)"),
    ]


def licence_build(version_then: str = "") -> dict[str, str]:
    module = '[project]\nname = "core"\n'
    return {
        "pyproject.toml": (
            f'[project]\nname = "{BUILD}"\nversion = "0.2.0"\n{version_then}\n'
            "[tool.poetry]\npackages = []\n"
        ),
        "modules/core/pyproject.toml": module,
        "modules/orchestrator/pyproject.toml": module,
    }


LICENSED = TABLE + 'license = "Apache-2.0"\n' + OWN_RULE + BUILT_RULE


def test_78a_the_licence_is_inserted(tmp_path):
    world = make_framework(tmp_path, manifest=LICENSED, build_files=licence_build())

    assert_promoted(world, world.promote())

    assert committed(world.root, "pyproject.toml") == (
        '[project]\nlicense = "Apache-2.0"\nname = "fw"\nversion = "0.2.0"\n\n'
        "[tool.poetry]\npackages = []\n"
    )
    for module in ("core", "orchestrator"):
        assert "license" not in committed(world.root, f"modules/{module}/pyproject.toml")


def test_78b_the_licence_line_is_replaced(tmp_path):
    world = make_framework(
        tmp_path, manifest=LICENSED, build_files=licence_build('license = "MIT"\n')
    )

    assert_promoted(world, world.promote())

    assert committed(world.root, "pyproject.toml") == (
        '[project]\nname = "fw"\nversion = "0.2.0"\nlicense = "Apache-2.0"\n\n'
        "[tool.poetry]\npackages = []\n"
    )


def test_78c_with_no_key_only_the_name_is_rewritten(tmp_path):
    world = make_framework(tmp_path, build_files=licence_build())

    assert_promoted(world, world.promote())

    expected = licence_build()["pyproject.toml"].replace(BUILD, "fw")
    assert committed(world.root, "pyproject.toml") == expected


def test_78d_no_project_table_is_refused(tmp_path, wire):
    world = make_framework(tmp_path, manifest=LICENSED)

    assert_refused(world, "no [project] table", wire)


def test_78_no_other_tables_licence_is_touched():
    text = '[tool.a]\nlicense = "A"\n[project]\nname = "p"\n[tool.b]\nlicense = "B"\n'

    assert write_license(text, 'New "one"') == (
        '[tool.a]\nlicense = "A"\n[project]\nlicense = "New \\"one\\""\nname = "p"\n'
        '[tool.b]\nlicense = "B"\n'
    )


def test_the_module_is_rich_free_and_imports_no_factory_package():
    tree_ = ast.parse(Path(inplace.__file__).read_text(encoding="utf-8"))
    names = []
    for node in ast.walk(tree_):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names.append(node.module or "")
    assert not {name.split(".")[0] for name in names} & {"rich", "app", "delta", "modules"}
