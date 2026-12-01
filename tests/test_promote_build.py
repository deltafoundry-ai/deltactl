"""The promotion executor (DeltaConsolePromote §4.2; §7.1 [Executor] 1–18).

Every `git` call is real, in a temporary directory. `docker` and `poetry` never run: an autouse
fixture makes either raise, and the wire steps are tested against a faked `subprocess.run`.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from delta_console import promote_build as pb
from delta_console.promote_build import (
    MODULES,
    PROMOTED_BUILD_TRAILER,
    PYPROJECT_PATHS,
    apply_namespace_rename,
    build_steps,
    is_app_native,
    is_build_run_state,
    is_rename_target,
    iter_rename_targets,
    poll_container_up,
    promote,
    rewrite_compose_text,
    rewrite_gitignore_text,
    rewrite_pyproject_text,
    run,
    verify_namespace,
)
from delta_console.steps import FAIL, PASS, PLANNED, SKIP, run_steps
from tests.gitrepo import git, init_repo

_BOUNDARIES = ("claude", "docker", "poetry")
_REAL_RUN = subprocess.run


@pytest.fixture(autouse=True)
def _no_boundaries(monkeypatch):
    """A stray `claude`/`docker`/`poetry` subprocess fails at once."""
    real = subprocess.Popen.__init__

    def guarded(self, args, *rest, **kwargs):
        argv0 = args[0] if isinstance(args, (list, tuple)) else str(args).split()[0]
        if Path(str(argv0)).name in _BOUNDARIES:
            raise AssertionError(f"test reached the {argv0} boundary")
        return real(self, args, *rest, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", guarded)


# --------------------------------------------------------------------------------------------
# Fixtures, by value
# --------------------------------------------------------------------------------------------

_COMPOSE = """name: {name}
services:
  delta:
    build: .
    volumes:
      - {root}:/app
      - /var/run/docker.sock:/var/run/docker.sock
  db:
    image: postgres
"""

_ROOT_PYPROJECT = """[tool.poetry]
name = "{name}"
packages = [{{include = "delta", from = "modules/core/src"}}]
"""

_CORE_INIT = """from delta.core.paths import ROOT
import delta.orchestrator

__all__ = ["ROOT"]
SIZE = len(delta.core.__all__)
"""

_PATHS = """from pathlib import Path

ROOT = Path("/opt") / "delta"
SRC = "modules/core/src/delta"
PKG = "delta/core"
DB = "delta.db"


def ours(mod):
    return mod.startswith("delta.") or mod.endswith('delta')
"""

_ORCH_INIT = """from delta.core import ROOT

SERVICE = "delta"


def run_in_container(service, cmd):
    return [service, cmd]


def go():
    return run_in_container("delta", "pytest")
"""

_RUN_STATE = {
    ".ai/foreman_state.json": "{}\n",
    ".ai/RETROSPECTIVE.md": "# log\n",
    ".ai/milestones/MILESTONE_1.md": "m1\n",
    ".ai/synthesis/INDEX.md": "index\n",
    ".claude/session.jsonl": "{}\n",
}


def _files(name: str, root: Path) -> dict[str, str]:
    return {
        "docker-compose.yml": _COMPOSE.format(name=name, root=root),
        "pyproject.toml": _ROOT_PYPROJECT.format(name=name),
        "modules/core/pyproject.toml": (
            '[tool.poetry]\nname = "delta-core"\npackages = [{include = "delta", from = "src"}]\n'
        ),
        "modules/orchestrator/pyproject.toml": (
            '[tool.poetry]\nname = "delta-orchestrator"\n'
            'packages = [{include = "delta", from = "src"}]\n'
        ),
        "modules/core/src/delta/__init__.py": "",
        "modules/core/src/delta/core/__init__.py": _CORE_INIT,
        "modules/core/src/delta/core/paths.py": _PATHS,
        "modules/orchestrator/src/delta/__init__.py": "",
        "modules/orchestrator/src/delta/orchestrator/__init__.py": _ORCH_INIT,
        "scripts/run.py": "import delta.orchestrator\n\nprint(delta.orchestrator.go())\n",
        "scripts/notes.md": "Run `delta.core` from here.\n",
        "README.md": "# build\n\nImports `delta.core`; the service `delta` and `delta.db`.\n",
        "CLAUDE.md": "Read delta.orchestrator first.\n",
        "scaffold/tpl.py": "import delta.core\n",
        "blueprints/p.md": "See delta.core.\n",
        ".ai/_directives/d.md": "delta.orchestrator is prescribed.\n",
        ".ai/reports/gate.md": "gate report\n",
        ".claude/settings.json": "{}\n",
        ".claude/log_event.py": "print('hook')\n",
        "logs/run.jsonl": "{}\n",
        ".gitignore": ".env\npoetry.lock\ndata/\n*.pyc\n",
        **_RUN_STATE,
    }


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _build(
    tmp_path: Path,
    name: str = "b-1",
    *,
    overrides: dict[str, str] | None = None,
    drop: tuple[str, ...] = (),
    env: str | None = None,
    links: dict[str, str] | None = None,
    repo: bool = True,
) -> Path:
    """A synthetic `delta.*` build at `<tmp>/data/<name>`, committed, with untracked residue."""
    root = tmp_path / "data" / name
    root.mkdir(parents=True)
    files = {**_files(name, root), **(overrides or {})}
    for rel in drop:
        files.pop(rel)
    _write(root, files)
    for rel, target in (links or {}).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, root / rel)
    if repo:
        init_repo(root, commit=False)
        git(root, "add", "-A")
        git(root, "commit", "-m", "build")
    # Untracked residue: an untracked file, a nested `data/` target and the ignored `.env`.
    (root / "scratch.txt").write_text("residue\n")
    _write(root, {"data/inner-1/file.txt": "nested target\n"})
    if env is None:
        env = f"HOST_PROJECT_ROOT={root}\nLANGCHAIN_PROJECT={name}\n"
    if env:
        (root / ".env").write_text(env)
    return root


def _dest(tmp_path: Path, name: str = "de-99") -> Path:
    (tmp_path / "out").mkdir(exist_ok=True)
    return tmp_path / "out" / name


def _carve(source: Path, dest, **kwargs):
    return promote(source, dest, stop_after="carve", **kwargs)


def _step(result, name):
    return next(step for step in result.steps if step.name == name)


def _tree(root: Path) -> set[str]:
    """Every file and link under `root`, relative, outside `.git/`."""
    found = set()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git" or Path(dirpath) != root]
        for name in filenames + [d for d in dirnames if os.path.islink(Path(dirpath) / d)]:
            found.add((Path(dirpath) / name).relative_to(root).as_posix())
    return found


def _py(root: Path, rel: str, text: str) -> Path:
    _write(root, {rel: text})
    return root


class _FakeSubprocess:
    """A stand-in for `subprocess.run`: records each call and answers from `respond`."""

    def __init__(self, respond=None):
        self.calls: list[tuple[object, dict]] = []
        self.respond = respond or self._default

    @staticmethod
    def _default(cmd, kwargs):
        if isinstance(cmd, list) and cmd[:2] == ["docker", "ps"]:
            return 0, "Up 5 seconds\n", ""
        return 0, "OK\n", ""

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        code, out, err = self.respond(cmd, kwargs)
        return subprocess.CompletedProcess(cmd, code, out, err)

    def compose(self):
        return [(c, k) for c, k in self.calls if isinstance(c, list) and c[:2] == ["docker", "compose"]]


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(pb, "_clock", fake)
    monkeypatch.setattr(pb, "_sleep", fake.sleep)
    return fake


def _run_one(name: str, source: Path, dest: Path):
    result = run_steps(build_steps(source, dest), resume_from=name, stop_after=name)
    return _step(result, name)


_WIRE_POETRY_STEPS = [
    "wire:host_poetry_install",
    "wire:verify_host_import",
    "wire:container_poetry_core",
    "wire:container_poetry_orchestrator",
    "wire:verify_container_import",
]
_COMPOSE_STEPS = [
    "wire:docker_rebuild",
    "wire:container_poetry_core",
    "wire:container_poetry_orchestrator",
    "wire:verify_container_import",
]


# --------------------------------------------------------------------------------------------
# The constants and the run-state filter
# --------------------------------------------------------------------------------------------


def test_profile_constants():
    assert MODULES == ("core", "orchestrator")
    assert PYPROJECT_PATHS == (
        "pyproject.toml",
        "modules/core/pyproject.toml",
        "modules/orchestrator/pyproject.toml",
    )
    assert PROMOTED_BUILD_TRAILER == "Promoted-Build"
    assert (pb._POETRY_TIMEOUT, pb._DOCKER_TIMEOUT, pb._CONTAINER_UP_TIMEOUT) == (900, 1800, 120)
    assert pb._REQUIRED_IN_SOURCE == ("docker-compose.yml", "pyproject.toml")
    assert pb._COMPOSE_FILE_NAMES == (
        "docker-compose.yml",
        "docker-compose.yaml",
        "compose.yml",
        "compose.yaml",
    )
    assert len(pb._RENAME_RULES) == 5


def test_is_build_run_state():
    for rel in _RUN_STATE:
        assert is_build_run_state(rel), rel
    for rel in (
        ".ai/reports/gate.md",
        ".claude/settings.json",
        ".claude/log_event.py",
        "logs/run.jsonl",
        ".claude/sub/x.jsonl",
    ):
        assert not is_build_run_state(rel), rel


def test_is_app_native(tmp_path):
    for m in MODULES:
        (tmp_path / "modules" / m / "src" / "app").mkdir(parents=True)
    assert is_app_native(tmp_path)
    (tmp_path / "modules" / "core" / "src" / "delta").mkdir()
    assert not is_app_native(tmp_path)


def test_iter_rename_targets_yields_regular_files_sorted_then_the_root_docs(tmp_path):
    _write(
        tmp_path,
        {
            "modules/b.py": "",
            "modules/a.md": "",
            "modules/c.txt": "",
            "scripts/s.py": "",
            "README.md": "",
            "CLAUDE.md": "",
            "docs/d.py": "",
        },
    )
    os.symlink(tmp_path / "modules" / "b.py", tmp_path / "scripts" / "link.py")
    rels = [p.relative_to(tmp_path).as_posix() for p in iter_rename_targets(tmp_path)]
    assert rels == ["modules/a.md", "modules/b.py", "scripts/s.py", "CLAUDE.md", "README.md"]


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 2: the signature control
# --------------------------------------------------------------------------------------------

_ATTRIBUTE_FORM = "import delta.core\n\nCOUNT = len(delta.core.__all__)\n"


def test_signature_control_the_rename_is_clean(tmp_path):
    _py(tmp_path, "modules/core/x.py", apply_namespace_rename(_ATTRIBUTE_FORM))
    assert verify_namespace(tmp_path) == []


def test_signature_control_the_three_prefix_substitution_is_flagged(tmp_path):
    text = (
        _ATTRIBUTE_FORM.replace("from delta.", "from app.")
        .replace("import delta.", "import app.")
        .replace('"delta.', '"app.')
    )
    _py(tmp_path, "modules/core/x.py", text)
    assert verify_namespace(tmp_path) == ["modules/core/x.py:3: reads `delta`, unbound in its scope"]


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 3: referents
# --------------------------------------------------------------------------------------------


def test_referents_a_every_rename_form_and_the_survivors():
    before = (
        "import delta.core\n"
        "from delta.orchestrator import x\n"
        'p = root / "delta"\n'
        "q = root /'delta'\n"
        's = "modules/core/src/delta"\n'
        'c = "delta/cli/main.py"\n'
        'a = m.startswith("delta.")\n'
        "b = m.endswith('delta')\n"
        "service: delta\n"
        'DB = "delta.db"\n'
        'packages = [{include = "delta", from = "src"}]\n'
        'run_in_container("delta", "pytest")\n'
    )
    after = (
        "import app.core\n"
        "from app.orchestrator import x\n"
        'p = root / "app"\n'
        "q = root /'app'\n"
        's = "modules/core/src/app"\n'
        'c = "app/cli/main.py"\n'
        'a = m.startswith("app.")\n'
        "b = m.endswith('app')\n"
        "service: delta\n"
        'DB = "delta.db"\n'
        'packages = [{include = "delta", from = "src"}]\n'
        'run_in_container("delta", "pytest")\n'
    )
    assert apply_namespace_rename(before) == after


def test_referents_b_a_method_argument_is_flagged_and_a_plain_call_is_not(tmp_path):
    _py(
        tmp_path,
        "modules/x.py",
        'def f(mod):\n    return mod.startswith("delta")\n\n\nrun_in_container("delta", "pytest")\n',
    )
    assert verify_namespace(tmp_path) == [
        'modules/x.py:2: "delta" passed to the method .startswith()'
    ]


def test_referents_c_prose_passes(tmp_path):
    _py(
        tmp_path,
        "modules/x.py",
        '"""The delta service runs the delta tests."""\n# delta, again\nMSG = "talk to delta"\n',
    )
    assert verify_namespace(tmp_path) == []


def test_referents_d_a_delta_fixture_and_parameters_pass(tmp_path):
    _py(
        tmp_path,
        "modules/test_x.py",
        "import pytest\n\n\n@pytest.fixture\ndef delta():\n    return 1\n\n\n"
        "def test_a(delta):\n    assert delta.core\n\n\ndef test_b():\n    return delta\n",
    )
    assert verify_namespace(tmp_path) == []


def test_referents_e_a_binding_in_one_function_does_not_cover_another(tmp_path):
    _py(
        tmp_path,
        "modules/x.py",
        "def a():\n    delta = 1\n    return delta\n\n\ndef b():\n    return delta.core\n",
    )
    assert verify_namespace(tmp_path) == ["modules/x.py:7: reads `delta`, unbound in its scope"]


def test_referents_f_a_class_body_binding_stops_at_methods_and_lambdas(tmp_path):
    _py(
        tmp_path,
        "modules/x.py",
        "class C:\n"
        "    delta = 1\n"
        "    x = delta\n"
        "    def m(self, d=delta):\n"
        "        return delta\n"
        "    f = lambda self: delta\n",
    )
    assert verify_namespace(tmp_path) == [
        "modules/x.py:5: reads `delta`, unbound in its scope",
        "modules/x.py:6: reads `delta`, unbound in its scope",
    ]


def test_referents_g_an_enclosing_function_binding_covers_a_method(tmp_path):
    _py(
        tmp_path,
        "modules/x.py",
        "def outer():\n"
        "    delta = 1\n"
        "    class C:\n"
        "        def m(self):\n"
        "            return delta\n"
        "    return C\n",
    )
    assert verify_namespace(tmp_path) == []


def test_the_verifier_reports_imports_joins_paths_and_unparseable_files(tmp_path):
    _py(
        tmp_path,
        "scripts/x.py",
        'import delta\nfrom delta.core import y\np = root / "delta"\ns = "a/delta/b"\n',
    )
    _py(tmp_path, "modules/bad.py", "def (:\n")
    findings = verify_namespace(tmp_path)
    assert findings[0].startswith("modules/bad.py: unparseable (")
    assert findings[1:] == [
        "scripts/x.py:1: import delta",
        "scripts/x.py:2: from delta.core import",
        'scripts/x.py:3: "delta" joined with /',
        "scripts/x.py:4: string 'a/delta/b' names a delta path",
    ]


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 4: the carve
# --------------------------------------------------------------------------------------------


def test_carve_a_only_tracked_files_travel_plus_env(tmp_path):
    source = _build(tmp_path)
    dest = _dest(tmp_path)
    result = _carve(source, dest)
    assert result.success, result.errors
    files = _files("b-1", source)
    expected = {rel for rel in files if not is_build_run_state(rel)}
    moved = {rel.replace("/src/delta/", "/src/app/") for rel in expected}
    assert _tree(dest) == moved | {".env"}
    assert _step(result, "carve:copy_tree").detail == (
        f"{len(files) - len(_RUN_STATE)} tracked files + .env; "
        f"{len(_RUN_STATE)} build run-state file(s) skipped"
    )
    assert (dest / ".env").read_text() == f"HOST_PROJECT_ROOT={dest}\nLANGCHAIN_PROJECT=b-1\n"
    assert _step(result, "carve:rewrite_env").detail == "HOST_PROJECT_ROOT repointed"


def test_carve_b_the_packages_move_to_app(tmp_path):
    source = _build(tmp_path)
    dest = _dest(tmp_path)
    assert _carve(source, dest).success
    for m in MODULES:
        assert (dest / "modules" / m / "src" / "app" / m / "__init__.py").is_file()
        assert not os.path.lexists(dest / "modules" / m / "src" / "delta")
    assert (source / "modules" / "core" / "src" / "delta").is_dir()  # the source is untouched


def test_carve_c_modules_and_scripts_are_rewritten(tmp_path):
    source = _build(tmp_path)
    dest = _dest(tmp_path)
    result = _carve(source, dest)
    assert result.success, result.errors
    app = dest / "modules" / "core" / "src" / "app" / "core"
    assert (app / "__init__.py").read_text() == (
        "from app.core.paths import ROOT\nimport app.orchestrator\n\n"
        '__all__ = ["ROOT"]\nSIZE = len(app.core.__all__)\n'
    )
    assert (app / "paths.py").read_text() == _PATHS.replace('/ "delta"', '/ "app"').replace(
        "src/delta", "src/app"
    ).replace('"delta/core"', '"app/core"').replace('("delta.")', '("app.")').replace(
        "('delta')", "('app')"
    )
    assert 'DB = "delta.db"' in (app / "paths.py").read_text()
    assert (dest / "scripts/run.py").read_text() == (
        "import app.orchestrator\n\nprint(app.orchestrator.go())\n"
    )
    orch = dest / "modules/orchestrator/src/app/orchestrator/__init__.py"
    assert orch.read_text() == _ORCH_INIT.replace("from delta.core", "from app.core")
    assert 'run_in_container("delta", "pytest")' in orch.read_text()
    assert (dest / "scripts/notes.md").read_text() == "Run `app.core` from here.\n"
    assert (dest / "README.md").read_text() == (
        "# build\n\nImports `app.core`; the service `delta` and `delta.db`.\n"
    )
    assert (dest / "CLAUDE.md").read_text() == "Read app.orchestrator first.\n"


def test_carve_d_scaffold_blueprints_and_ai_keep_delta(tmp_path):
    source = _build(tmp_path)
    dest = _dest(tmp_path)
    assert _carve(source, dest).success
    for rel in ("scaffold/tpl.py", "blueprints/p.md", ".ai/_directives/d.md"):
        assert (dest / rel).read_text() == (source / rel).read_text()
        assert "delta." in (dest / rel).read_text()


def test_carve_e_pyproject_compose_and_gitignore_are_rewritten(tmp_path):
    source = _build(tmp_path)
    dest = _dest(tmp_path)
    result = _carve(source, dest)
    assert result.success, result.errors
    assert (dest / "pyproject.toml").read_text() == (
        '[tool.poetry]\nname = "de-99"\npackages = [{include = "app", from = "modules/core/src"}]\n'
    )
    assert (dest / "modules/core/pyproject.toml").read_text() == (
        '[tool.poetry]\nname = "delta-core"\npackages = [{include = "app", from = "src"}]\n'
    )
    assert (dest / "docker-compose.yml").read_text() == (
        'name: "de-99"\n'
        "services:\n"
        "  delta:\n"
        "    build: .\n"
        "    volumes:\n"
        f"      - {dest}:/app\n"
        f"      - {dest}/data:/app/data\n"
        "      - /var/run/docker.sock:/var/run/docker.sock\n"
        "  db:\n"
        "    image: postgres\n"
    )
    assert (dest / ".gitignore").read_text() == ".env\ndata/\n*.pyc\n"


def test_carve_f_a_backslash_in_the_destination_name_is_written_as_itself(tmp_path):
    source = _build(tmp_path)
    dest = _dest(tmp_path, "de\\99")
    result = _carve(source, dest)
    assert result.success, result.errors
    assert (dest / ".env").read_text().splitlines()[0] == f"HOST_PROJECT_ROOT={dest}"
    assert "\\" in str(dest)
    assert (dest / "docker-compose.yml").read_text().splitlines()[0] == 'name: "de\\99"'


def test_carve_g_the_genesis_commit_is_the_only_commit_on_main(tmp_path):
    source = _build(tmp_path)
    dest = _dest(tmp_path)
    assert _carve(source, dest).success
    assert git(dest, "rev-list", "--count", "HEAD").stdout.strip() == "1"
    assert git(dest, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == "main"
    assert git(dest, "log", "-1", "--format=%s").stdout.strip() == "feat: promote b-1 to de-99"
    assert git(dest, "status", "--porcelain").stdout == ""


def test_carve_h_tracked_symlinks_travel_as_symlinks(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside\n")
    root = tmp_path / "data" / "b-1"
    links = {
        "links/rel_file": "../README.md",
        "links/abs_file": str(root / "README.md"),
        "links/rel_dir": "../scaffold",
        "links/abs_dir": str(root / "blueprints"),
        "links/outside": str(outside),
    }
    source = _build(tmp_path, links=links)
    dest = _dest(tmp_path)
    result = _carve(source, dest)
    assert result.success, result.errors
    for rel, target in links.items():
        assert os.path.islink(dest / rel), rel
        assert os.readlink(dest / rel) == target
        assert git(dest, "ls-files", "-s", rel).stdout.startswith("120000 "), rel
    assert outside.read_text() == "outside\n"


def test_carve_i_a_py_link_under_scripts_to_an_outside_file_is_left_alone(tmp_path):
    outside = tmp_path / "ext.py"
    outside.write_text("import delta.core\n")
    source = _build(tmp_path, links={"scripts/ext.py": str(outside)})
    dest = _dest(tmp_path)
    result = _carve(source, dest)
    assert result.success, result.errors
    assert os.path.islink(dest / "scripts/ext.py")
    assert outside.read_text() == "import delta.core\n"


def test_carve_j_an_existing_app_data_mount_gains_no_second(tmp_path):
    compose = (
        "name: b-1\n"
        "services:\n"
        "  delta:\n"
        "    volumes:\n"
        "      - ${HOST_PROJECT_ROOT}/data:/app/data\n"
        "      - /var/run/docker.sock:/var/run/docker.sock\n"
    )
    source = _build(tmp_path, overrides={"docker-compose.yml": compose})
    dest = _dest(tmp_path)
    assert _carve(source, dest).success
    text = (dest / "docker-compose.yml").read_text()
    assert text.count(":/app/data") == 1
    assert "${HOST_PROJECT_ROOT}/data:/app/data" in text


@pytest.mark.parametrize("name", ["src", "app", "core"])
def test_carve_k_only_a_whole_value_name_is_renamed(tmp_path, name):
    root_text = (
        "[tool.poetry]\n"
        f'name = "{name}"\n'
        "packages = [\n"
        '    {include = "app", from = "modules/core/src"},\n'
        '    {include = "x", from = "src"},\n'
        "]\n"
    )
    module_text = '[tool.poetry]\nname = "core-module"\npackages = [{include = "app", from = "src"}]\n'
    source = _build(
        tmp_path,
        name,
        overrides={"pyproject.toml": root_text, "modules/core/pyproject.toml": module_text},
    )
    dest = _dest(tmp_path)
    assert _carve(source, dest).success
    assert (dest / "pyproject.toml").read_text() == root_text.replace(
        f'name = "{name}"', 'name = "de-99"'
    )
    assert (dest / "modules/core/pyproject.toml").read_text() == module_text


@pytest.mark.parametrize("dangling", [False, True])
def test_carve_l_a_symlinked_env_is_skipped(tmp_path, dangling):
    target = tmp_path / ("missing.env" if dangling else "secrets.env")
    if not dangling:
        target.write_text("HOST_PROJECT_ROOT=/old-root-l\n")
    source = _build(tmp_path, env="")
    os.symlink(target, source / ".env")
    dest = _dest(tmp_path)
    result = _carve(source, dest)
    assert result.success, result.errors
    assert _step(result, "carve:rewrite_env").detail == (
        ".env is a symlink — skipped, nothing written through it"
    )
    assert os.path.islink(dest / ".env")
    if dangling:
        assert not os.path.lexists(target)
    else:
        assert target.read_text() == "HOST_PROJECT_ROOT=/old-root-l\n"


def test_carve_m_an_env_without_host_project_root_is_unchanged(tmp_path):
    source = _build(tmp_path, env="LANGCHAIN_PROJECT=keep")
    dest = _dest(tmp_path)
    result = _carve(source, dest)
    assert result.success, result.errors
    assert _step(result, "carve:rewrite_env").detail == (
        "no HOST_PROJECT_ROOT line in .env — nothing repointed"
    )
    assert (dest / ".env").read_text() == "LANGCHAIN_PROJECT=keep"


def test_carve_n_any_compose_name_line_is_rewritten(tmp_path):
    compose = _COMPOSE.format(name="other-stack", root="/old-root-n")
    source = _build(tmp_path, overrides={"docker-compose.yml": compose})
    dest = _dest(tmp_path)
    assert _carve(source, dest).success
    text = (dest / "docker-compose.yml").read_text()
    assert text.splitlines()[0] == 'name: "de-99"'
    assert "other-stack" not in text


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 5: run state
# --------------------------------------------------------------------------------------------


def test_run_state_stays_and_reports_hooks_and_other_jsonl_travel(tmp_path):
    source = _build(tmp_path)
    dest = _dest(tmp_path)
    assert _carve(source, dest).success
    for rel in _RUN_STATE:
        assert not os.path.lexists(dest / rel), rel
    for rel in (".ai/reports/gate.md", ".claude/settings.json", ".claude/log_event.py", "logs/run.jsonl"):
        assert (dest / rel).read_text() == (source / rel).read_text(), rel


def test_a_tracked_file_deleted_uncommitted_is_skipped_and_not_counted(tmp_path):
    present = _build(tmp_path / "one")
    full = _carve(present, _dest(tmp_path / "one"))
    source = _build(tmp_path / "two")
    (source / "logs/run.jsonl").unlink()
    dest = _dest(tmp_path / "two")
    result = _carve(source, dest)
    assert result.success, result.errors
    assert not os.path.lexists(dest / "logs/run.jsonl")
    n_full = int(_step(full, "carve:copy_tree").detail.split()[0])
    n = int(_step(result, "carve:copy_tree").detail.split()[0])
    assert n == n_full - 1


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 6: isolation and refusal
# --------------------------------------------------------------------------------------------


def test_isolation_a_a_file_beside_the_source_never_travels(tmp_path):
    source = _build(tmp_path)
    (source.parent / "planted.txt").write_text("planted\n")
    dest = _dest(tmp_path)
    assert _carve(source, dest).success
    assert not any(Path(rel).name == "planted.txt" for rel in _tree(dest))
    assert not os.path.lexists(dest / "data")


def test_isolation_b_an_existing_destination_is_refused_before_anything_is_written(tmp_path):
    source = _build(tmp_path)
    dest = _dest(tmp_path)
    dest.mkdir()
    (dest / "keep.txt").write_text("keep\n")
    result = _carve(source, dest)
    assert _step(result, "carve:check_destination").status == FAIL
    assert "already exists" in _step(result, "carve:check_destination").detail
    assert _step(result, "carve:copy_tree").status == SKIP
    assert _tree(dest) == {"keep.txt"}


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("relative", [False, True])
def test_isolation_c_a_broken_symlink_destination_is_refused(
    tmp_path, monkeypatch, dry_run, relative
):
    source = _build(tmp_path)
    link = tmp_path / "de-99"
    missing = tmp_path / "missing-target"
    os.symlink(missing, link)
    if relative:
        monkeypatch.chdir(tmp_path)
    result = promote(source, "de-99" if relative else link, dry_run=dry_run)
    check = _step(result, "carve:check_destination")
    assert check.status == FAIL
    assert "already exists" in check.detail
    assert _step(result, "carve:validate_source").status == PASS
    assert os.path.islink(link)
    assert not os.path.lexists(missing)


def test_isolation_d_resume_from_copy_tree_into_an_existing_directory_fails_there(tmp_path):
    source = _build(tmp_path)
    dest = _dest(tmp_path)
    dest.mkdir()
    (dest / "keep.txt").write_text("keep\n")
    result = promote(source, dest, resume_from="carve:copy_tree")
    assert _step(result, "carve:check_destination").status == SKIP
    copy = _step(result, "carve:copy_tree")
    assert copy.status == FAIL
    assert str(dest) in copy.detail
    assert _tree(dest) == {"keep.txt"}
    assert (dest / "keep.txt").read_text() == "keep\n"


def test_isolation_f_a_failed_copy_leaves_no_destination_and_a_resume_carves(
    tmp_path, monkeypatch
):
    source = _build(tmp_path)
    dest = _dest(tmp_path)
    real = pb.shutil.copyfile
    state = {"calls": 0, "fail": True}

    def flaky(src, dst, **kwargs):
        state["calls"] += 1
        if state["fail"] and state["calls"] == 2:
            raise OSError("disk full")
        return real(src, dst, **kwargs)

    monkeypatch.setattr(pb.shutil, "copyfile", flaky)
    result = _carve(source, dest)
    copy = _step(result, "carve:copy_tree")
    assert (copy.status, copy.detail) == (FAIL, "disk full")
    assert state["calls"] == 2  # a file was written before the failure
    assert not os.path.lexists(dest)
    assert (tmp_path / "out").is_dir()  # only the destination it created is removed

    state["fail"] = False
    resumed = promote(source, dest, resume_from="carve:copy_tree", stop_after="carve")
    assert resumed.success, resumed.errors
    assert _step(resumed, "carve:copy_tree").status == PASS
    assert (dest / "README.md").is_file()


def test_isolation_g_a_source_that_is_not_a_git_repo_is_refused(tmp_path):
    source = _build(tmp_path, repo=False)
    dest = _dest(tmp_path)
    result = _carve(source, dest)
    validate = _step(result, "carve:validate_source")
    assert validate.status == FAIL
    assert "not a git repository" in validate.detail
    assert not os.path.lexists(dest)


def test_isolation_h_a_dry_run_writes_nothing_and_still_fails_a_bad_source(tmp_path):
    good = _build(tmp_path / "good")
    dest = _dest(tmp_path)
    planned = promote(good, dest, dry_run=True)
    assert planned.success
    assert [s.status for s in planned.steps] == [PASS, PASS] + [PLANNED] * 16
    assert not os.path.lexists(dest)

    bad = _build(tmp_path / "bad", drop=("pyproject.toml",))
    result = promote(bad, dest, dry_run=True)
    validate = _step(result, "carve:validate_source")
    assert validate.status == FAIL
    assert "pyproject.toml" in validate.detail
    assert not os.path.lexists(dest)


def test_validate_source_checks_each_module_by_name(tmp_path):
    source = _build(tmp_path, drop=tuple(
        rel for rel in _files("b-1", Path("/x")) if rel.startswith("modules/orchestrator/")
    ))
    with pytest.raises(FileNotFoundError, match="modules/orchestrator"):
        pb.validate_source(source)


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 7: native
# --------------------------------------------------------------------------------------------


def test_native_a_app_build_carves_without_a_move_or_rename(tmp_path):
    native_orch = _ORCH_INIT.replace("from delta.core", "from app.core")
    overrides = {
        "modules/core/src/app/__init__.py": "",
        "modules/core/src/app/core/__init__.py": "import app.orchestrator\n",
        "modules/orchestrator/src/app/__init__.py": "",
        "modules/orchestrator/src/app/orchestrator/__init__.py": native_orch,
        "scripts/run.py": "import app.orchestrator\n",
        "README.md": "The service `delta`; once `delta.core`.\n",
    }
    drop = tuple(rel for rel in _files("b-1", Path("/x")) if "/src/delta/" in rel)
    source = _build(tmp_path, overrides=overrides, drop=drop)
    assert is_app_native(source)
    dest = _dest(tmp_path)
    result = _carve(source, dest)
    assert result.success, result.errors
    assert _step(result, "carve:move_packages").detail == "app.*-native — nothing to move"
    assert _step(result, "carve:rename_namespace").detail == "app.*-native — nothing to rename"
    assert (dest / "README.md").read_text() == "The service `delta`; once `delta.core`.\n"
    orch = dest / "modules/orchestrator/src/app/orchestrator/__init__.py"
    assert orch.read_text() == native_orch
    assert "  delta:\n" in (dest / "docker-compose.yml").read_text()


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 8: shape
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("parent", [None])
def test_shape_without_a_carry_the_eighteen_steps_in_order(parent):
    names = [step.name for step in build_steps(Path("/s/b-1"), Path("/d/de-99"), parent)]
    assert names == [
        "carve:validate_source",
        "carve:check_destination",
        "carve:copy_tree",
        "carve:move_packages",
        "carve:rename_namespace",
        "carve:rewrite_pyproject",
        "carve:rewrite_env",
        "carve:rewrite_compose",
        "carve:rewrite_gitignore",
        "carve:verify_namespace",
        "carve:git_init",
        "wire:host_poetry_install",
        "wire:docker_rebuild",
        "wire:container_poetry_core",
        "wire:container_poetry_orchestrator",
        "wire:verify_host_import",
        "wire:verify_container_import",
        "seal:commit_lockfiles",
    ]
    readonly = [step.name for step in build_steps(Path("/s"), Path("/d"), parent) if step.readonly]
    assert readonly == ["carve:validate_source", "carve:check_destination"]


def test_shape_with_a_parent_the_twenty_two_steps_in_order():
    names = [
        step.name for step in build_steps(Path("/s/b-1"), Path("/d/de-99"), Path("/fw"))
    ]
    assert names == [
        "carve:validate_source",
        "carve:check_destination",
        "carve:check_carry",
        "carve:copy_tree",
        "carve:move_packages",
        "carve:rename_namespace",
        "carve:rewrite_pyproject",
        "carve:rewrite_env",
        "carve:rewrite_compose",
        "carve:rewrite_gitignore",
        "carve:verify_namespace",
        "carve:git_init",
        "wire:host_poetry_install",
        "wire:docker_rebuild",
        "wire:container_poetry_core",
        "wire:container_poetry_orchestrator",
        "wire:verify_host_import",
        "wire:verify_container_import",
        "seal:commit_lockfiles",
        "carry:copy_assets",
        "carry:restart_container",
        "carry:check_references",
    ]
    steps = build_steps(Path("/s"), Path("/d"), Path("/fw"))
    check = next(step for step in steps if step.name == "carry:check_references")
    assert check.readonly is False


def test_find_dangling_is_imported_inside_the_step_never_at_module_level():
    import ast

    tree = ast.parse(Path(pb.__file__).read_text())
    top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert top, "the module imports at its top level"
    assert not [n for n in top if getattr(n, "module", None) == "delta_console.references"]
    step = next(
        n for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "_step_check_references"
    )
    local = [
        (n.module, [a.name for a in n.names])
        for n in ast.walk(step)
        if isinstance(n, ast.ImportFrom)
    ]
    assert local == [("delta_console.references", ["find_dangling"])]


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 9: the host environment, per step
# --------------------------------------------------------------------------------------------

_VENV = "/opt/venv-nine"


@pytest.fixture
def activated(monkeypatch):
    monkeypatch.setenv("VIRTUAL_ENV", _VENV)
    monkeypatch.setenv("POETRY_ACTIVE", "1")
    monkeypatch.setenv("PATH", f"{_VENV}/bin{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setenv("KEEP_ME_NINE", "kept")
    fake = _FakeSubprocess()
    monkeypatch.setattr(pb.subprocess, "run", fake)
    return fake


_HOST_STEPS = ["wire:host_poetry_install", "wire:verify_host_import"]


@pytest.mark.parametrize("name", _HOST_STEPS)
def test_host_env_a_the_step_passes_an_environment(tmp_path, activated, name):
    assert _run_one(name, tmp_path / "s", tmp_path / "d").status == PASS
    assert len(activated.calls) == 1
    assert activated.calls[0][1]["env"] is not None


@pytest.mark.parametrize("name", _HOST_STEPS)
def test_host_env_b_no_virtualenv_reaches_the_step(tmp_path, activated, name):
    _run_one(name, tmp_path / "s", tmp_path / "d")
    env = activated.calls[0][1]["env"]
    assert "VIRTUAL_ENV" not in env and "POETRY_ACTIVE" not in env
    assert f"{_VENV}/bin" not in env["PATH"].split(os.pathsep)


@pytest.mark.parametrize("name", _HOST_STEPS)
def test_host_env_c_every_other_variable_is_kept(tmp_path, activated, name):
    _run_one(name, tmp_path / "s", tmp_path / "d")
    env = activated.calls[0][1]["env"]
    expected = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "POETRY_ACTIVE")}
    expected["PATH"] = f"/usr/bin{os.pathsep}/bin"
    assert env == expected
    assert env["KEEP_ME_NINE"] == "kept"


def test_host_env_d_the_venv_bin_goes_however_path_spells_it(monkeypatch):
    monkeypatch.setenv("VIRTUAL_ENV", _VENV)
    monkeypatch.setenv(
        "PATH",
        os.pathsep.join([f"{_VENV}/bin/", f"{_VENV}/./bin", f"{_VENV}/binaries", "/usr/bin"]),
    )
    assert pb._host_env()["PATH"] == os.pathsep.join([f"{_VENV}/binaries", "/usr/bin"])


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 10: the compose environment, per step
# --------------------------------------------------------------------------------------------


@pytest.fixture
def decoyed(monkeypatch, tmp_path, clock):
    decoy = tmp_path / "decoy-root"
    decoy.mkdir()
    monkeypatch.setenv("HOST_PROJECT_ROOT", str(decoy))
    fake = _FakeSubprocess()
    monkeypatch.setattr(pb.subprocess, "run", fake)
    return fake, decoy


@pytest.mark.parametrize("name", _COMPOSE_STEPS)
def test_compose_env_a_every_compose_call_has_an_environment(tmp_path, decoyed, name):
    fake, _ = decoyed
    assert _run_one(name, tmp_path / "s", tmp_path / "de-99").status == PASS
    assert fake.compose()
    assert all(kwargs["env"] is not None for _, kwargs in fake.compose())


@pytest.mark.parametrize("name", _COMPOSE_STEPS)
def test_compose_env_b_host_project_root_is_the_destination(tmp_path, decoyed, name):
    fake, decoy = decoyed
    dest = tmp_path / "de-99"
    _run_one(name, tmp_path / "s", dest)
    for _, kwargs in fake.compose():
        assert kwargs["env"]["HOST_PROJECT_ROOT"] == str(dest.resolve())
        assert kwargs["env"]["HOST_PROJECT_ROOT"] != str(decoy)


@pytest.mark.parametrize("name", _COMPOSE_STEPS)
def test_compose_env_c_a_symlinked_destination_is_handed_over_resolved(tmp_path, decoyed, name):
    fake, _ = decoyed
    (tmp_path / "real").mkdir()
    os.symlink(tmp_path / "real", tmp_path / "via")
    dest = tmp_path / "via" / "de-99"
    _run_one(name, tmp_path / "s", dest)
    assert fake.compose()
    for _, kwargs in fake.compose():
        assert kwargs["env"]["HOST_PROJECT_ROOT"] == str(tmp_path / "real" / "de-99")
        assert kwargs["env"]["HOST_PROJECT_ROOT"] != str(dest)


_WIRE_ARGV = {
    "wire:docker_rebuild": [
        ["docker", "compose", "down"],
        ["docker", "compose", "up", "-d", "--build"],
    ],
    "wire:container_poetry_core": [
        [
            "docker", "compose", "exec", "-T", "delta", "bash", "-c",
            "cd /app/modules/core && poetry install --no-interaction",
        ],
    ],
    "wire:verify_container_import": [
        [
            "docker", "compose", "exec", "-T", "delta", "python3", "-c",
            "import app.core; import app.orchestrator; print('OK')",
        ],
    ],
}


@pytest.mark.parametrize("name", list(_WIRE_ARGV))
def test_compose_env_e_each_wire_steps_compose_argv(tmp_path, decoyed, name):
    fake, _ = decoyed
    assert _run_one(name, tmp_path / "s", tmp_path / "de-99").status == PASS
    assert [cmd for cmd, _ in fake.compose()] == _WIRE_ARGV[name]
    assert all(isinstance(cmd, list) for cmd, _ in fake.compose())


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 11: the container poll
# --------------------------------------------------------------------------------------------


def _ps_calls(fake):
    return [(c, k) for c, k in fake.calls if c[:2] == ["docker", "ps"]]


def test_poll_a_a_probe_that_never_returns_ends_the_poll(tmp_path, monkeypatch, clock):
    calls = []

    def hang(cmd, **kwargs):
        calls.append(kwargs["timeout"])
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(pb.subprocess, "run", hang)
    assert poll_container_up(tmp_path) is False
    assert calls == [120]


def test_poll_b_each_probe_gets_what_is_left(tmp_path, monkeypatch, clock):
    timeouts = []

    def probe(cmd, kwargs):
        timeouts.append(kwargs["timeout"])
        clock.now += 0.5
        return 0, "Created\n", ""

    monkeypatch.setattr(pb.subprocess, "run", _FakeSubprocess(probe))
    assert poll_container_up(tmp_path) is False
    assert timeouts[0] == 120
    assert timeouts[1] == 120 - 2.5
    assert timeouts[2] == 120 - 5.0
    assert all(t < pb._CONTAINER_UP_TIMEOUT for t in timeouts[1:])


def test_poll_c_stdin_is_closed_and_host_project_root_is_the_destination(
    tmp_path, monkeypatch, clock
):
    monkeypatch.setenv("HOST_PROJECT_ROOT", "/decoy-root-c")
    fake = _FakeSubprocess()
    monkeypatch.setattr(pb.subprocess, "run", fake)
    assert poll_container_up(tmp_path / "de-99") is True
    (_, kwargs), = _ps_calls(fake)
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["env"]["HOST_PROJECT_ROOT"] == str((tmp_path / "de-99").resolve())


def test_poll_d_the_compose_name_is_unquoted_into_exact_labels(tmp_path, monkeypatch, clock):
    (tmp_path / "docker-compose.yml").write_text('name: "de-99"\nservices: {}\n')
    fake = _FakeSubprocess()
    monkeypatch.setattr(pb.subprocess, "run", fake)
    assert poll_container_up(tmp_path)
    assert fake.calls[0][0] == [
        "docker",
        "ps",
        "--filter",
        "label=com.docker.compose.project=de-99",
        "--filter",
        "label=com.docker.compose.service=delta",
        "--format",
        "{{.Status}}",
    ]


@pytest.mark.parametrize(
    "files, project",
    [
        ({"docker-compose.yml": "services: {}\n", "compose.yaml": "name: de-99\n"}, "de-99"),
        ({"docker-compose.yml": "name:\n", "compose.yml": "name: 'de-98'\n"}, "de-98"),
        ({"docker-compose.yml": "name: de-97  # the stack\n"}, "de-97"),
        ({"docker-compose.yml": 'name: "de 96 # kept"\n'}, "de 96 # kept"),
        ({"docker-compose.yml": "services: {}\n"}, "proj"),
    ],
)
def test_poll_d2_the_compose_name_is_the_first_file_holding_one(tmp_path, monkeypatch, clock, files, project):
    root = tmp_path / "proj"
    root.mkdir()
    for name, text in files.items():
        (root / name).write_text(text)
    fake = _FakeSubprocess()
    monkeypatch.setattr(pb.subprocess, "run", fake)
    assert poll_container_up(root)
    assert fake.calls[0][0][3] == f"label=com.docker.compose.project={project}"


def test_poll_e_a_non_zero_probe_is_followed_by_another(tmp_path, monkeypatch, clock):
    answers = iter([(1, "", "daemon busy"), (0, "Up 1 second\n", "")])
    fake = _FakeSubprocess(lambda cmd, kwargs: next(answers))
    monkeypatch.setattr(pb.subprocess, "run", fake)
    assert poll_container_up(tmp_path) is True
    assert len(fake.calls) == 2


def test_poll_f_a_non_zero_probe_printing_up_is_not_up(tmp_path, monkeypatch, clock):
    fake = _FakeSubprocess(lambda cmd, kwargs: (1, "Up 3 seconds\n", "error"))
    monkeypatch.setattr(pb.subprocess, "run", fake)
    assert poll_container_up(tmp_path) is False
    assert len(fake.calls) >= 2


def _daemon(containers):
    """A fake `docker ps`: `name=` matches as a substring, `label=` exactly."""

    def respond(cmd, kwargs):
        filters = [cmd[i + 1] for i, part in enumerate(cmd) if part == "--filter"]
        shown = []
        for c in containers:
            ok = True
            for f in filters:
                kind, _, value = f.partition("=")
                if kind == "name":
                    ok &= value in c["name"]
                elif kind == "label":
                    key, _, want = value.partition("=")
                    ok &= c["labels"].get(key) == want
            if ok:
                shown.append(c["status"])
        return 0, "\n".join(shown) + "\n", ""

    return respond


def _container(name, project, service):
    return {
        "name": name,
        "status": "Up 1 minute",
        "labels": {"com.docker.compose.project": project, "com.docker.compose.service": service},
    }


def test_poll_g_a_leftover_stack_and_another_service_never_pass(tmp_path, monkeypatch, clock):
    (tmp_path / "docker-compose.yml").write_text('name: "de-99"\n')
    leftovers = [_container("xde-99-delta-1", "xde-99", "delta"), _container("de-99-db-1", "de-99", "db")]
    monkeypatch.setattr(pb.subprocess, "run", _FakeSubprocess(_daemon(leftovers)))
    assert poll_container_up(tmp_path) is False
    # The control: the destination's own `delta` passes the same daemon.
    ours = leftovers + [_container("de-99-delta-1", "de-99", "delta")]
    monkeypatch.setattr(pb.subprocess, "run", _FakeSubprocess(_daemon(ours)))
    assert poll_container_up(tmp_path) is True


def test_docker_rebuild_raises_when_the_poll_is_not_up(tmp_path, monkeypatch):
    monkeypatch.setattr(pb.subprocess, "run", _FakeSubprocess())
    seen = []
    monkeypatch.setattr(pb, "poll_container_up", lambda root, timeout: seen.append(timeout) or False)
    step = _run_one("wire:docker_rebuild", tmp_path / "s", tmp_path / "de-99")
    assert step.status == FAIL
    assert seen == [pb._CONTAINER_UP_TIMEOUT]


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 12: the seal
# --------------------------------------------------------------------------------------------


def _seal(dest: Path):
    return _run_one("seal:commit_lockfiles", dest.parent / "src", dest)


def _count(dest: Path) -> str:
    return git(dest, "rev-list", "--count", "HEAD").stdout.strip()


def test_seal_a_no_lockfile_commits_nothing(tmp_path):
    dest = init_repo(tmp_path / "de-99")
    step = _seal(dest)
    assert (step.status, step.detail) == (PASS, "no lockfiles present — nothing to commit")
    assert _count(dest) == "1"


def test_seal_b_one_module_lockfile_is_committed_alone(tmp_path):
    dest = init_repo(tmp_path / "de-99")
    _write(dest, {"modules/core/poetry.lock": "lock\n", "untracked.txt": "x\n"})
    step = _seal(dest)
    assert (step.status, step.detail) == (PASS, "committed 1: modules/core/poetry.lock")
    assert git(dest, "log", "-1", "--format=%s").stdout.strip() == (
        "chore: add poetry.lock files from promotion"
    )
    assert git(dest, "show", "--name-only", "--format=", "HEAD").stdout.split() == [
        "modules/core/poetry.lock"
    ]
    assert _count(dest) == "2"


def test_seal_c_a_rerun_changes_nothing(tmp_path):
    dest = init_repo(tmp_path / "de-99")
    _write(dest, {"modules/core/poetry.lock": "lock\n"})
    assert _seal(dest).status == PASS
    step = _seal(dest)
    assert (step.status, step.detail) == (PASS, "lockfiles already committed — no change")
    assert _count(dest) == "2"


def test_seal_d_both_lockfiles(tmp_path):
    dest = init_repo(tmp_path / "de-99")
    _write(dest, {"poetry.lock": "root\n", "modules/core/poetry.lock": "core\n"})
    step = _seal(dest)
    assert (step.status, step.detail) == (
        PASS,
        "committed 2: modules/core/poetry.lock, poetry.lock",
    )


def test_seal_e_an_ignored_lockfile_is_never_forced(tmp_path):
    dest = init_repo(tmp_path / "de-99")
    git(dest, "add", "-A")
    _write(dest, {".gitignore": "*.lock\n"})
    git(dest, "add", ".gitignore")
    git(dest, "commit", "-m", "ignore")
    head = git(dest, "rev-parse", "HEAD").stdout
    _write(dest, {"poetry.lock": "lock\n"})
    step = _seal(dest)
    assert step.status == FAIL
    assert "`git add -- poetry.lock`" in step.detail
    assert git(dest, "rev-parse", "HEAD").stdout == head
    assert git(dest, "ls-files", "poetry.lock").stdout == ""


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 13: the destination and the source
# --------------------------------------------------------------------------------------------


@pytest.fixture
def captured(monkeypatch):
    seen = {}

    def fake_build_steps(source, dest, parent=None):
        seen.update(source=source, dest=dest, parent=parent)
        return []

    monkeypatch.setattr(pb, "build_steps", fake_build_steps)
    return seen


def test_destination_a_tilde_expands_to_home(tmp_path, monkeypatch, captured):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    promote(tmp_path, "~/x-a")
    assert captured["dest"] == tmp_path / "home" / "x-a"


def test_destination_b_a_relative_destination_is_made_absolute_lexically(
    tmp_path, monkeypatch, captured
):
    work = tmp_path / "work" / "sub"
    work.mkdir(parents=True)
    monkeypatch.chdir(work)
    promote(tmp_path, "../out/./x-b")
    assert str(captured["dest"]) == str(tmp_path / "work" / "out" / "x-b")


def test_destination_d_a_relative_source_and_parent_resolve_against_the_cwd(
    tmp_path, monkeypatch, captured
):
    work = tmp_path / "w"
    (work / "b").mkdir(parents=True)
    monkeypatch.chdir(work)
    promote("b", "x-d", parent=".")
    assert captured["source"] == (work / "b").resolve()
    assert captured["parent"] == work.resolve()
    assert captured["source"].is_absolute() and captured["parent"].is_absolute()


def test_destination_e_an_absolute_destination_is_never_collapsed(tmp_path, captured):
    (tmp_path / "x").mkdir()
    (tmp_path / "elsewhere").mkdir()
    os.symlink(tmp_path / "elsewhere", tmp_path / "x" / "link")
    given = f"{tmp_path}/x/link/../de-99"
    promote(tmp_path, given)
    assert str(captured["dest"]) == given
    assert captured["dest"] != tmp_path / "x" / "de-99"


def test_destination_g_linked_source_and_parent_are_handed_over_real(
    tmp_path, monkeypatch, captured
):
    (tmp_path / "data" / "b-7").mkdir(parents=True)
    os.symlink("b-7", tmp_path / "data" / "latest")
    (tmp_path / "fw").mkdir()
    os.symlink("fw", tmp_path / "plink")
    monkeypatch.chdir(tmp_path)
    promote("data/latest", "out-g", parent="plink")
    assert captured["source"] == (tmp_path / "data" / "b-7").resolve()
    assert captured["source"].name == "b-7"
    assert captured["parent"] == (tmp_path / "fw").resolve()


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 14: timeouts, per step
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", _WIRE_POETRY_STEPS)
def test_timeouts_a_each_poetry_step_runs_with_the_poetry_timeout(tmp_path, monkeypatch, name):
    fake = _FakeSubprocess()
    monkeypatch.setattr(pb.subprocess, "run", fake)
    assert _run_one(name, tmp_path / "s", tmp_path / "d").status == PASS
    assert len(fake.calls) == 1
    assert fake.calls[0][1]["timeout"] == 900 == pb._POETRY_TIMEOUT


def test_timeouts_b_docker_rebuild_runs_down_and_up_with_the_docker_timeout(
    tmp_path, monkeypatch, clock
):
    fake = _FakeSubprocess()
    monkeypatch.setattr(pb.subprocess, "run", fake)
    assert _run_one("wire:docker_rebuild", tmp_path / "s", tmp_path / "d").status == PASS
    assert [(c, k["timeout"]) for c, k in fake.compose()] == [
        (["docker", "compose", "down"], 1800),
        (["docker", "compose", "up", "-d", "--build"], 1800),
    ]


def _recording(monkeypatch):
    real = _REAL_RUN
    calls = []

    def recorder(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return real(cmd, **kwargs)

    monkeypatch.setattr(pb.subprocess, "run", recorder)
    return calls


def test_timeouts_d_a_real_carve_and_seal_run_only_git_with_120(tmp_path, monkeypatch):
    source = _build(tmp_path)
    dest = _dest(tmp_path)
    calls = _recording(monkeypatch)
    assert _carve(source, dest).success
    _write(dest, {"poetry.lock": "lock\n"})
    seal = promote(source, dest, resume_from="seal")
    assert _step(seal, "seal:commit_lockfiles").detail == "committed 1: poetry.lock"
    assert calls
    assert all(cmd[0] == "git" for cmd, _ in calls)
    assert all(kwargs["timeout"] == 120 for _, kwargs in calls)


def test_timeouts_f_every_subprocess_closes_stdin(tmp_path, monkeypatch, clock):
    source = _build(tmp_path)
    dest = _dest(tmp_path)
    fake = _FakeSubprocess()
    monkeypatch.setattr(pb.subprocess, "run", fake)
    for name in ["wire:docker_rebuild", *_WIRE_POETRY_STEPS]:
        assert _run_one(name, tmp_path / "s", tmp_path / "d").status == PASS
    faked = list(fake.calls)

    real_calls = _recording(monkeypatch)
    assert _carve(source, dest).success
    _write(dest, {"poetry.lock": "lock\n"})
    assert promote(source, dest, resume_from="seal").success

    assert len(faked) >= 7 and real_calls
    assert all(kwargs["stdin"] is subprocess.DEVNULL for _, kwargs in faked + real_calls)


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 15: a failed subprocess
# --------------------------------------------------------------------------------------------


def test_a_failed_subprocess_names_the_command_and_the_stderr_tail(tmp_path, monkeypatch):
    monkeypatch.setattr(pb.subprocess, "run", _FakeSubprocess(lambda c, k: (3, "out\n", "  boom\n")))
    step = _run_one("wire:host_poetry_install", tmp_path / "s", tmp_path / "d")
    assert (step.status, step.detail) == (FAIL, "`poetry install --no-interaction` exited 3: boom")


def test_a_failed_subprocess_with_blank_stderr_tails_the_stdout(tmp_path, monkeypatch):
    stdout = "x" * 300 + "y" * 300
    monkeypatch.setattr(
        pb.subprocess, "run", _FakeSubprocess(lambda c, k: (3, f"  {stdout}\n", "  \n"))
    )
    step = _run_one("wire:host_poetry_install", tmp_path / "s", tmp_path / "d")
    assert step.detail == f"`poetry install --no-interaction` exited 3: {stdout[-400:]}"


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 16: the rewrites as text, and the sweep by path
# --------------------------------------------------------------------------------------------


def test_rewrites_a_as_text():
    pyproject = '[tool.poetry]\nname = "b-1"\npackages = [{include = "delta", from = "src"}]\n'
    assert rewrite_pyproject_text(pyproject, "b-1", "de-99") == (
        '[tool.poetry]\nname = "de-99"\npackages = [{include = "app", from = "src"}]\n'
    )
    assert rewrite_pyproject_text('name = "{{PROJECT_NAME}}"\n', "b-1", "de-99") == (
        'name = "de-99"\n'
    )
    assert rewrite_pyproject_text('name = "b-1-extra"\n', "b-1", "de-99") == 'name = "b-1-extra"\n'

    compose = "name: b-1\nservices:\n  delta:\n    volumes:\n      - /var/run/docker.sock:/s\n"
    text, notes = rewrite_compose_text(compose, "/old-src-a/b-1", "/new-dst-a/de-99")
    assert text == (
        'name: "de-99"\nservices:\n  delta:\n    volumes:\n'
        "      - /new-dst-a/de-99/data:/app/data\n      - /var/run/docker.sock:/s\n"
    )
    assert any("/new-dst-a/de-99/data:/app/data" in note for note in notes)
    named, _ = rewrite_compose_text(compose, "/o", "/n/de-99", name="given")
    assert named.splitlines()[0] == 'name: "given"'
    _, warned = rewrite_compose_text("services: {}\n", "/o", "/n/de-99")
    assert any("WARNING" in note for note in warned)

    assert rewrite_gitignore_text(".env\npoetry.lock\n*.pyc\npoetry.lock.bak\n") == (
        ".env\n*.pyc\npoetry.lock.bak\n"
    )

    for rel in ("modules/x/a.py", "scripts/b.md", "README.md"):
        assert is_rename_target(rel), rel
    for rel in ("docs/a.py", "modules/x/a.txt", "x/README.md"):
        assert not is_rename_target(rel), rel


def test_rewrites_a_whole_value_name_followed_by_blanks_is_renamed():
    text = 'name = "b-1-extra"\nother = "b-1"\n[x]\n  name = "b-1"  \n'
    assert rewrite_pyproject_text(text, "b-1", "de-99") == (
        'name = "b-1-extra"\nother = "b-1"\n[x]\n  name = "de-99"\n'
    )


def test_rewrites_b_verify_namespace_by_path(tmp_path):
    _write(
        tmp_path,
        {
            "modules/core/listed.py": "import delta.core\n",
            "modules/core/unlisted.py": "import delta.core\n",
            "docs/outside.py": "import delta.core\n",
            "modules/core/pyproject.toml": 'packages = [{include = "app", from = "src"}]\n',
        },
    )
    listed = [
        "modules/core/listed.py",
        "docs/outside.py",
        "modules/core/missing.py",
        "modules/core/pyproject.toml",
    ]
    assert verify_namespace(tmp_path, paths=listed) == ["modules/core/listed.py:1: import delta.core"]
    assert verify_namespace(tmp_path) == [
        "modules/core/listed.py:1: import delta.core",
        "modules/core/unlisted.py:1: import delta.core",
    ]


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 17: the shared runner
# --------------------------------------------------------------------------------------------


def test_runner_a_returns_the_stripped_stdout(tmp_path):
    assert run([sys.executable, "-c", "print('  out  ')"], timeout=5, cwd=tmp_path) == "out"


def test_runner_b_timeout_is_required_and_keyword_only():
    with pytest.raises(TypeError):
        run([sys.executable, "-c", "pass"])
    with pytest.raises(TypeError):
        run([sys.executable, "-c", "pass"], 5)


def test_runner_c_a_shell_string_runs_and_its_failure_names_it_whole(tmp_path):
    assert run("printf ' piped ' | cat", timeout=5, shell=True, cwd=tmp_path) == "piped"
    cmd = "printf boom >&2 | cat; exit 3"
    with pytest.raises(RuntimeError) as info:
        run(cmd, timeout=5, shell=True, cwd=tmp_path)
    assert str(info.value) == f"`{cmd}` exited 3: boom"


# --------------------------------------------------------------------------------------------
# §7.1 [Executor] 18: rewrite_compose without a regular compose file
# --------------------------------------------------------------------------------------------


def _compose_step(source: Path, dest: Path):
    return next(s for s in build_steps(source, dest) if s.name == "carve:rewrite_compose")


def test_compose_a_no_compose_file_raises_naming_it(tmp_path):
    dest = tmp_path / "de-99"
    dest.mkdir()
    with pytest.raises(FileNotFoundError, match="docker-compose.yml"):
        _compose_step(tmp_path / "src", dest).run()


def test_compose_b_a_symlinked_compose_file_is_skipped(tmp_path):
    dest = tmp_path / "de-99"
    dest.mkdir()
    target = tmp_path / "shared-compose.yml"
    target.write_text("name: shared\n")
    os.symlink(target, dest / "docker-compose.yml")
    detail = _compose_step(tmp_path / "src", dest).run()
    assert detail == "docker-compose.yml is a symlink — skipped, nothing written through it"
    assert os.path.islink(dest / "docker-compose.yml")
    assert target.read_text() == "name: shared\n"
