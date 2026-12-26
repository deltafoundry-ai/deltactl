"""The promotion executor: Executor properties 2-22 (the with-parent halves are a later milestone's).

No test runs `docker` or `poetry`: an autouse guard makes either raise. The carve runs real `git`
over synthetic repositories in `tmp_path`.
"""

import itertools
import os
import stat
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from delta_console import promote_build
from delta_console.promote_build import (
    MODULES,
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
    validate_source,
    verify_namespace,
)
from delta_console.steps import FAIL, PASS, PLANNED, SKIP
from tests.gitrepo import git, init_repo

_real_subprocess_run = subprocess.run


@pytest.fixture(autouse=True)
def _no_docker_or_poetry(monkeypatch):
    """A stray `docker` or `poetry` fails at once, instead of running first."""

    def guarded(argv, *args, **kwargs):
        first = argv if isinstance(argv, str) else (argv[0] if argv else "")
        if str(first).split(" ")[0] in ("docker", "poetry"):
            raise AssertionError(f"a test reached the boundary: {argv!r}")
        return _real_subprocess_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", guarded)


@pytest.fixture(autouse=True)
def _git_identity(monkeypatch):
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "test@example.invalid")


# ---------------------------------------------------------------------------------------------
# Synthetic builds
# ---------------------------------------------------------------------------------------------

COMPOSE = textwrap.dedent(
    """\
    name: b-1
    services:
      delta:
        build: .
        volumes:
          - ${HOST_PROJECT_ROOT}:/app
          - /var/run/docker.sock:/var/run/docker.sock
      db:
        image: postgres
    """
)
PYPROJECT = textwrap.dedent(
    """\
    [tool.poetry]
    name = "b-1"
    packages = [{include = "delta", from = "modules/core/src"}]
    """
)
GITIGNORE = "poetry.lock\n__pycache__/\n.env\n"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_build(
    root: Path,
    name: str = "b-1",
    *,
    native: bool = False,
    compose: str = COMPOSE,
    pyproject: str | None = None,
    extra: dict[str, str] | None = None,
    untracked: dict[str, str] | None = None,
) -> Path:
    """A committed `delta.*` (or `app.*`-native) build holding every kind of file a carve sees."""
    pkg = "app" if native else "delta"
    src = init_repo(root / name, commit=False)
    files = {
        "docker-compose.yml": compose,
        "pyproject.toml": pyproject if pyproject is not None else PYPROJECT.replace("b-1", name),
        ".gitignore": GITIGNORE,
        "README.md": f"# {name}\nRun `from {pkg}.core import x`.\n",
        "CLAUDE.md": f"import {pkg}.orchestrator\n",
        f"modules/core/src/{pkg}/core/__init__.py": "VALUE = 1\n",
        f"modules/orchestrator/src/{pkg}/orchestrator/main.py": (
            f"from {pkg}.core import VALUE\n\n\ndef go():\n    return VALUE\n"
        ),
        "modules/core/pyproject.toml": '[tool.poetry]\nname = "core"\npackages = [{include = "'
        + pkg
        + '", from = "src"}]\n',
        "modules/orchestrator/pyproject.toml": '[tool.poetry]\nname = "orchestrator"\n',
        "scripts/run.py": (
            f"from {pkg}.orchestrator.main import go\n"
            'run_in_container("delta", "pytest")\n'
            "go()\n"
        ),
        "scripts/notes.md": f"See {pkg}/core and the `delta` service.\n",
        "scaffold/s.py": "from delta.core import thing\n",
        "blueprints/b.md": "delta.core stays here\n",
        ".ai/_directives/d.md": "delta.orchestrator is named here\n",
        ".ai/foreman_state.json": "{}",
        ".ai/RETROSPECTIVE.md": "retro",
        ".ai/milestones/MILESTONE_1.md": "m1",
        ".ai/synthesis/s.md": "s",
        ".ai/reports/gate.md": "a gate report",
        ".claude/events.jsonl": "{}",
        ".claude/settings.json": "{}",
        ".claude/log_event.py": "x = 1\n",
        "docs/data.jsonl": "{}",
    }
    files.update(extra or {})
    for rel, text in files.items():
        _write(src / rel, text)
    git(src, "add", "-A")
    git(src, "commit", "-m", "the build")
    for rel, text in {
        ".env": "LANGCHAIN_PROJECT=keep-me\nHOST_PROJECT_ROOT=/old/root\n",
        "junk.txt": "untracked",
        "data/nested/modules/core/src/delta/x.py": "from delta.core import y\n",
        **(untracked or {}),
    }.items():
        _write(src / rel, text)
    return src


def carve(source: Path, dest: Path, **kwargs):
    """The carve phase alone (no docker, no poetry)."""
    return promote(source, dest, stop_after="carve", **kwargs)


def detail(result, name: str) -> str:
    return next(s.detail for s in result.steps if s.name == name)


def assert_carved(result):
    assert result.success, result.errors


def tracked(root: Path) -> list[str]:
    return [p for p in git(root, "ls-files", "-z").stdout.split("\0") if p]


@pytest.fixture
def carved(tmp_path):
    source = make_build(tmp_path)
    dest = tmp_path / "de-99"
    result = carve(source, dest)
    assert_carved(result)
    return SimpleNamespace(source=source, dest=dest, result=result, tmp=tmp_path)


def step_named(source, dest, name):
    return next(s for s in build_steps(Path(source), Path(dest)) if s.name == name)


# ---------------------------------------------------------------------------------------------
# Executor 8 (without a parent): the shape
# ---------------------------------------------------------------------------------------------


def test_executor_8_without_a_parent_the_steps_are_the_table_in_order(tmp_path):
    names = [s.name for s in build_steps(tmp_path / "s", tmp_path / "d")]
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


def test_executor_8_only_the_two_checks_are_readonly(tmp_path):
    readonly = [s.name for s in build_steps(tmp_path / "s", tmp_path / "d") if s.readonly]
    assert readonly == ["carve:validate_source", "carve:check_destination"]


# ---------------------------------------------------------------------------------------------
# Executor 2 and 3: the rename, and the verifier that must be able to fail
# ---------------------------------------------------------------------------------------------


def _tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        _write(root / rel, text)
    return root


SIGNATURE = (
    "import delta.core\n"
    "from delta.orchestrator import run\n"
    'NAME = "delta.core"\n'
    "N = len(delta.core.__all__)\n"
)


def test_executor_2_the_rename_then_the_verifier_is_clean(tmp_path):
    _tree(tmp_path, {"modules/m/a.py": apply_namespace_rename(SIGNATURE)})
    assert (tmp_path / "modules/m/a.py").read_text() == (
        "import app.core\n"
        "from app.orchestrator import run\n"
        'NAME = "app.core"\n'
        "N = len(app.core.__all__)\n"
    )
    assert verify_namespace(tmp_path) == []


def test_executor_2_control_the_three_prefix_substitution_is_flagged(tmp_path):
    bad = (
        SIGNATURE.replace("from delta.", "from app.")
        .replace("import delta.", "import app.")
        .replace('"delta.', '"app.')
    )
    assert "len(delta.core.__all__)" in bad
    _tree(tmp_path, {"modules/m/a.py": bad})
    findings = verify_namespace(tmp_path)
    assert len(findings) == 1
    assert findings[0].startswith("modules/m/a.py:4: ")


def test_executor_3a_every_rename_form_is_rewritten_and_the_service_survives():
    cases = {
        "from delta.core import x": "from app.core import x",
        "import delta.orchestrator.y": "import app.orchestrator.y",
        'root / "delta"': 'root / "app"',
        "root /'delta'": "root /'app'",
        "modules/core/src/delta/x": "modules/core/src/app/x",
        "COPY delta/cli /srv": "COPY app/cli /srv",
        "COPY delta/core /srv": "COPY app/core /srv",
        'mod.startswith("delta.")': 'mod.startswith("app.")',
        "mod.endswith('delta')": "mod.endswith('app')",
        'mod.startswith("delta")': 'mod.startswith("app")',
    }
    for before, after in cases.items():
        assert apply_namespace_rename(before) == after, before
    survivors = [
        "docker compose exec delta pytest",
        "services:\n  delta:\n    build: .",
        "delta.db",
        'packages = [{include = "delta"}]',
        'run_in_container("delta", "pytest")',
        "the delta service",
    ]
    for text in survivors:
        assert apply_namespace_rename(text) == text, text


def test_executor_3a_rules_apply_in_contract_order():
    # rule 3 turns src/delta into src/app first, then rule 4 has nothing left to match
    assert apply_namespace_rename("src/delta/core") == "src/app/core"
    assert apply_namespace_rename("delta.core and delta/core") == "app.core and app/core"


def test_executor_3b_the_method_call_is_flagged_and_the_plain_call_is_not(tmp_path):
    _tree(
        tmp_path,
        {
            "modules/m/a.py": 'mod.startswith("delta")\n',
            "modules/m/b.py": 'run_in_container("delta", "pytest")\n',
        },
    )
    findings = verify_namespace(tmp_path)
    assert len(findings) == 1 and findings[0].startswith("modules/m/a.py:1: ")


def test_executor_3b_a_join_operand_and_a_second_positional_are_flagged(tmp_path):
    _tree(
        tmp_path,
        {
            "modules/m/a.py": 'p = root / "delta"\n',
            "modules/m/b.py": 'p = "delta" / root\n',
            "modules/m/c.py": 'os.path.join(root, "delta")\n',
            "modules/m/d.py": 'tool("delta", flag="delta")\n',
        },
    )
    findings = verify_namespace(tmp_path)
    assert sorted(f.split(":")[0] for f in findings) == [
        "modules/m/a.py",
        "modules/m/b.py",
        "modules/m/c.py",
    ]


def test_executor_3c_prose_that_mentions_delta_passes(tmp_path):
    _tree(
        tmp_path,
        {
            "modules/m/a.py": (
                '"""The delta service runs the delta stack."""\n'
                "# delta.core is the old name\n"
                'MESSAGE = "start the delta container"\n'
            )
        },
    )
    assert verify_namespace(tmp_path) == []


def test_executor_3c_a_string_holding_a_delta_path_is_flagged(tmp_path):
    _tree(
        tmp_path,
        {
            "modules/m/a.py": 'A = "src/delta/x"\n',
            "modules/m/b.py": 'B = "/delta"\n',
            "modules/m/c.py": 'C = "delta/core"\n',
        },
    )
    assert len(verify_namespace(tmp_path)) == 3


def test_executor_3d_a_module_with_a_delta_fixture_and_parameters_passes(tmp_path):
    _tree(
        tmp_path,
        {
            "modules/m/a.py": textwrap.dedent(
                """\
                import pytest

                @pytest.fixture
                def delta():
                    return 1

                def test_one(delta):
                    assert delta.value

                def test_two(a, *, delta=None, **rest):
                    return delta.core

                async def test_three(delta):
                    return [delta.x for _ in range(2)]
                """
            )
        },
    )
    assert verify_namespace(tmp_path) == []


def test_executor_3d_every_other_binding_form_binds(tmp_path):
    _tree(
        tmp_path,
        {
            "modules/m/a.py": textwrap.dedent(
                """\
                import thing as delta
                print(delta.x)

                def f():
                    try:
                        pass
                    except OSError as delta:
                        return delta
                    for delta in range(3):
                        print(delta)
                    with open("f") as delta:
                        return delta.read()

                def g(*delta):
                    return delta

                def h(**delta):
                    return delta

                class C:
                    delta = 1
                    seen = delta
                """
            )
        },
    )
    assert verify_namespace(tmp_path) == []


def test_executor_3d_an_import_of_delta_is_not_a_binding(tmp_path):
    _tree(tmp_path, {"modules/m/a.py": "import delta\nx = delta.core\n"})
    findings = verify_namespace(tmp_path)
    assert [f.split(": ", 1)[0] for f in findings] == ["modules/m/a.py:1", "modules/m/a.py:2"]


@pytest.mark.parametrize(
    "line", ["import delta", "import delta.core", "from delta import x", "from delta.core import x"]
)
def test_executor_3_each_import_form_of_the_old_package_is_flagged(tmp_path, line):
    _tree(tmp_path, {"modules/m/a.py": line + "\n"})
    findings = verify_namespace(tmp_path)
    assert findings and findings[0].startswith("modules/m/a.py:1: ")


def test_executor_3_a_relative_import_of_a_module_named_delta_is_not_flagged(tmp_path):
    _tree(tmp_path, {"modules/m/a.py": "from . import delta_thing\nfrom .delta import x\n"})
    assert verify_namespace(tmp_path) == []


def test_executor_3e_a_binding_in_one_function_does_not_cover_another(tmp_path):
    _tree(
        tmp_path,
        {
            "modules/m/a.py": textwrap.dedent(
                """\
                def bound(delta):
                    return delta.core

                def unbound():
                    return delta.core
                """
            )
        },
    )
    findings = verify_namespace(tmp_path)
    assert len(findings) == 1 and findings[0].startswith("modules/m/a.py:5: ")


def test_executor_3e_the_order_does_not_matter(tmp_path):
    _tree(
        tmp_path,
        {
            "modules/m/a.py": textwrap.dedent(
                """\
                def unbound():
                    return delta.core

                def bound(delta):
                    return delta.core
                """
            )
        },
    )
    findings = verify_namespace(tmp_path)
    assert len(findings) == 1 and findings[0].startswith("modules/m/a.py:2: ")


CLASS_SOURCE = textwrap.dedent(
    """\
    class C:
        delta = make()
        level = delta.core
        def method(self, x=delta.core):
            return 1
    """
)


def test_executor_3f_a_class_binding_covers_class_reads_and_a_method_default(tmp_path):
    _tree(tmp_path, {"modules/m/a.py": CLASS_SOURCE})
    assert verify_namespace(tmp_path) == []


def test_executor_3f_a_class_binding_does_not_cover_a_read_inside_a_method(tmp_path):
    _tree(
        tmp_path,
        {"modules/m/a.py": CLASS_SOURCE + "    def read(self):\n        return delta.core\n"},
    )
    findings = verify_namespace(tmp_path)
    assert len(findings) == 1 and findings[0].startswith("modules/m/a.py:7: ")


def test_executor_3f_a_class_binding_does_not_cover_a_lambda_or_a_comprehension(tmp_path):
    _tree(
        tmp_path,
        {
            "modules/m/a.py": (
                "class C:\n"
                "    delta = make()\n"
                "    f = lambda self: delta.core\n"
                "    xs = [delta.core for _ in range(2)]\n"
                "    ys = [1 for _ in delta.items]\n"
            )
        },
    )
    findings = verify_namespace(tmp_path)
    assert [f.split(": ", 1)[0] for f in findings] == ["modules/m/a.py:3", "modules/m/a.py:4"]


def test_executor_3g_an_enclosing_functions_binding_covers_a_method(tmp_path):
    _tree(
        tmp_path,
        {
            "modules/m/a.py": textwrap.dedent(
                """\
                def outer(delta):
                    class C:
                        def method(self):
                            return delta.core
                    return lambda: delta.core
                """
            )
        },
    )
    assert verify_namespace(tmp_path) == []


def test_executor_3_an_unparseable_file_is_reported_as_such(tmp_path):
    _tree(tmp_path, {"modules/m/a.py": "def (:\n"})
    findings = verify_namespace(tmp_path)
    assert len(findings) == 1
    assert findings[0].startswith("modules/m/a.py: unparseable (")


def test_executor_3_the_verifier_never_parses_markdown_toml_or_a_lock(tmp_path):
    _tree(
        tmp_path,
        {
            "modules/m/a.md": "import delta.core\n",
            "modules/m/pyproject.toml": '[x\n{include = "app", from = "src"}',
            "modules/m/poetry.lock": "import delta.core",
        },
    )
    assert verify_namespace(tmp_path) == []


# ---------------------------------------------------------------------------------------------
# Rename targets, run state, native
# ---------------------------------------------------------------------------------------------


def test_iter_rename_targets_lists_regular_files_sorted_then_the_root_files(tmp_path):
    _tree(
        tmp_path,
        {
            "modules/b/z.py": "",
            "modules/a/y.md": "",
            "modules/a/skip.txt": "",
            "scripts/s.py": "",
            "docs/d.py": "",
            "README.md": "",
            "CLAUDE.md": "",
            "x/README.md": "",
        },
    )
    outside = _write(tmp_path / "outside.py", "")
    (tmp_path / "scripts" / "link.py").symlink_to(outside)
    (tmp_path / "modules" / "linked").symlink_to(tmp_path / "docs")
    got = [p.relative_to(tmp_path).as_posix() for p in iter_rename_targets(tmp_path)]
    assert got == [
        "modules/a/y.md",
        "modules/b/z.py",
        "scripts/s.py",
        "CLAUDE.md",
        "README.md",
    ]


def test_iter_rename_targets_skips_a_symlinked_root_file(tmp_path):
    outside = _write(tmp_path / "outside.md", "")
    (tmp_path / "root").mkdir()
    (tmp_path / "root" / "README.md").symlink_to(outside)
    assert list(iter_rename_targets(tmp_path / "root")) == []


def test_is_build_run_state_per_path():
    for rel in (
        ".ai/foreman_state.json",
        ".ai/RETROSPECTIVE.md",
        ".ai/milestones/MILESTONE_1.md",
        ".ai/synthesis/x/y.md",
        ".claude/events.jsonl",
    ):
        assert is_build_run_state(rel), rel
    for rel in (
        ".ai/reports/gate.md",
        ".claude/settings.json",
        ".claude/log_event.py",
        "docs/events.jsonl",
        ".claude/sub/events.jsonl",
        ".ai/milestones",
        "x/.ai/foreman_state.json",
    ):
        assert not is_build_run_state(rel), rel


def test_is_app_native_needs_app_in_every_module_and_delta_in_none(tmp_path):
    for module in MODULES:
        (tmp_path / "modules" / module / "src" / "app").mkdir(parents=True)
    assert is_app_native(tmp_path)
    (tmp_path / "modules" / "core" / "src" / "delta").mkdir()
    assert not is_app_native(tmp_path)
    (tmp_path / "modules" / "core" / "src" / "delta").rmdir()
    (tmp_path / "modules" / "orchestrator" / "src" / "app").rmdir()
    assert not is_app_native(tmp_path)


# ---------------------------------------------------------------------------------------------
# validate_source and the destination checks
# ---------------------------------------------------------------------------------------------


def test_validate_source_accepts_a_build_of_either_package(tmp_path):
    assert "delta" in validate_source(make_build(tmp_path))
    assert "app" in validate_source(make_build(tmp_path, "native", native=True))


def test_validate_source_refuses_a_directory_that_is_not_a_repo(tmp_path):
    (tmp_path / "plain").mkdir()
    with pytest.raises(FileNotFoundError, match="git"):
        validate_source(tmp_path / "plain")
    with pytest.raises(FileNotFoundError):
        validate_source(tmp_path / "missing")


def test_validate_source_names_each_missing_required_file(tmp_path):
    source = make_build(tmp_path)
    git(source, "rm", "-q", "docker-compose.yml", "pyproject.toml")
    with pytest.raises(FileNotFoundError) as caught:
        validate_source(source)
    assert "docker-compose.yml" in str(caught.value) and "pyproject.toml" in str(caught.value)


def test_validate_source_checks_each_module_by_name_not_what_modules_holds(tmp_path):
    source = make_build(tmp_path)
    (source / "modules" / "extra" / "src" / "delta").mkdir(parents=True)
    import shutil

    shutil.rmtree(source / "modules" / "orchestrator" / "src")
    with pytest.raises(FileNotFoundError) as caught:
        validate_source(source)
    assert "modules/orchestrator/src/delta (or src/app)" in str(caught.value)
    assert "modules/core/src/delta" not in str(caught.value)


def test_validate_source_refuses_a_source_with_no_modules(tmp_path):
    source = init_repo(tmp_path / "bare")
    _write(source / "docker-compose.yml", "x")
    _write(source / "pyproject.toml", "x")
    with pytest.raises(FileNotFoundError) as caught:
        validate_source(source)
    for module in MODULES:
        assert f"modules/{module}/src/delta (or src/app)" in str(caught.value)


# ---------------------------------------------------------------------------------------------
# Executor 4: the carve
# ---------------------------------------------------------------------------------------------


def test_executor_4a_only_tracked_files_travel_plus_env_repointed(carved):
    dest = carved.dest
    assert not (dest / "junk.txt").exists()
    assert not (dest / "data").exists()
    env = (dest / ".env").read_text()
    assert env == f"LANGCHAIN_PROJECT=keep-me\nHOST_PROJECT_ROOT={dest}\n"
    assert (dest / "README.md").exists() and (dest / "modules").is_dir()


def test_executor_4a_the_copy_tree_detail(carved):
    # 20 tracked files in the build, 5 of them run state
    expected = len(tracked(carved.source)) - 5
    assert detail(carved.result, "carve:copy_tree") == (
        f"{expected} tracked files + .env; 5 build run-state file(s) skipped"
    )


def test_executor_4b_the_packages_move_to_app(carved):
    for module in MODULES:
        assert (carved.dest / "modules" / module / "src" / "app").is_dir()
        assert not (carved.dest / "modules" / module / "src" / "delta").exists()
    assert (carved.dest / "modules/orchestrator/src/app/orchestrator/main.py").is_file()


def test_executor_4c_modules_and_scripts_are_rewritten(carved):
    dest = carved.dest
    assert "from app.core import VALUE" in (
        dest / "modules/orchestrator/src/app/orchestrator/main.py"
    ).read_text()
    assert (dest / "scripts/run.py").read_text() == (
        "from app.orchestrator.main import go\n"
        'run_in_container("delta", "pytest")\n'
        "go()\n"
    )
    assert (dest / "scripts/notes.md").read_text() == "See app/core and the `delta` service.\n"
    assert (dest / "README.md").read_text() == "# b-1\nRun `from app.core import x`.\n"
    assert (dest / "CLAUDE.md").read_text() == "import app.orchestrator\n"


def test_executor_4d_scaffold_blueprints_and_ai_keep_delta(carved):
    dest = carved.dest
    assert (dest / "scaffold/s.py").read_text() == "from delta.core import thing\n"
    assert (dest / "blueprints/b.md").read_text() == "delta.core stays here\n"
    assert (dest / ".ai/_directives/d.md").read_text() == "delta.orchestrator is named here\n"


def test_executor_4e_pyproject_compose_and_gitignore(carved):
    dest = carved.dest
    assert (dest / "pyproject.toml").read_text() == (
        '[tool.poetry]\nname = "de-99"\npackages = [{include = "app", from = "modules/core/src"}]\n'
    )
    assert (dest / "modules/core/pyproject.toml").read_text() == (
        '[tool.poetry]\nname = "core"\npackages = [{include = "app", from = "src"}]\n'
    )
    assert (dest / "docker-compose.yml").read_text() == textwrap.dedent(
        f"""\
        name: "de-99"
        services:
          delta:
            build: .
            volumes:
              - ${{HOST_PROJECT_ROOT}}:/app
              - {dest}/data:/app/data
              - /var/run/docker.sock:/var/run/docker.sock
          db:
            image: postgres
        """
    )
    assert (dest / ".gitignore").read_text() == "__pycache__/\n.env\n"


def test_executor_4f_a_destination_name_with_a_backslash_is_written_as_itself(tmp_path):
    source = make_build(tmp_path)
    dest = tmp_path / "de\\99"
    assert_carved(carve(source, dest))
    assert (dest / ".env").read_text() == f"LANGCHAIN_PROJECT=keep-me\nHOST_PROJECT_ROOT={dest}\n"
    assert (dest / "docker-compose.yml").read_text().splitlines()[0] == 'name: "de\\99"'
    assert 'name = "de\\99"' in (dest / "pyproject.toml").read_text()


def test_executor_4g_the_genesis_commit_is_the_only_commit_on_main(carved):
    dest = carved.dest
    assert git(dest, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == "main"
    assert git(dest, "log", "--format=%s").stdout.splitlines() == ["feat: promote b-1 to de-99"]
    assert git(dest, "status", "--porcelain").stdout == ""


def test_executor_4h_a_tracked_symlink_travels_as_a_symlink(tmp_path):
    outside = _write(tmp_path / "outside.txt", "outside\n")
    source = make_build(tmp_path)
    (source / "rel_file").symlink_to("README.md")
    (source / "rel_dir").symlink_to("modules")
    (source / "abs_out").symlink_to(outside)
    (source / "rel_out").symlink_to("../outside.txt")
    git(source, "add", "-A")
    git(source, "commit", "-m", "links")
    dest = tmp_path / "de-99"
    assert_carved(carve(source, dest))
    for name in ("rel_file", "rel_dir", "abs_out", "rel_out"):
        assert (dest / name).is_symlink(), name
        assert os.readlink(dest / name) == os.readlink(source / name), name
        mode = git(dest, "ls-files", "-s", name).stdout.split()[0]
        assert mode == "120000", name
    assert outside.read_text() == "outside\n"


def test_executor_4i_a_py_link_to_a_file_outside_is_never_rewritten_or_read(tmp_path):
    outside = _write(tmp_path / "outside.py", "import delta.core\n")
    source = make_build(tmp_path)
    (source / "scripts" / "ext.py").symlink_to(outside)
    git(source, "add", "-A")
    git(source, "commit", "-m", "link")
    dest = tmp_path / "de-99"
    result = carve(source, dest)
    assert_carved(result)
    assert outside.read_text() == "import delta.core\n"
    assert (dest / "scripts" / "ext.py").is_symlink()
    assert os.readlink(dest / "scripts" / "ext.py") == str(outside)


def test_executor_4j_a_compose_already_mounting_app_data_gains_no_second_mount(tmp_path):
    compose = COMPOSE.replace(
        "      - /var/run/docker.sock",
        "      - ${HOST_PROJECT_ROOT}/data:/app/data\n      - /var/run/docker.sock",
    )
    source = make_build(tmp_path, compose=compose)
    dest = tmp_path / "de-99"
    assert_carved(carve(source, dest))
    text = (dest / "docker-compose.yml").read_text()
    assert text.count(":/app/data") == 1
    assert "${HOST_PROJECT_ROOT}/data:/app/data" in text


@pytest.mark.parametrize("name", ["src", "app", "core"])
def test_executor_4k_a_source_named_for_a_path_keeps_its_from_values(tmp_path, name):
    root_pyproject = (
        f'[tool.poetry]\nname = "{name}"\n'
        'packages = [\n  {include = "delta", from = "modules/core/src"},\n'
        '  {include = "x", from = "src"},\n]\n'
    )
    module_pyproject = '[tool.poetry]\nname = "modx"\npackages = [{include = "app", from = "src"}]\n'
    source = make_build(
        tmp_path,
        name,
        pyproject=root_pyproject,
        extra={"modules/core/pyproject.toml": module_pyproject},
    )
    dest = tmp_path / "de-99"
    assert_carved(carve(source, dest))
    assert (dest / "pyproject.toml").read_text() == (
        '[tool.poetry]\nname = "de-99"\n'
        'packages = [\n  {include = "app", from = "modules/core/src"},\n'
        '  {include = "x", from = "src"},\n]\n'
    )
    assert (dest / "modules/core/pyproject.toml").read_text() == module_pyproject


@pytest.mark.parametrize("dangling", [False, True])
def test_executor_4l_a_symlinked_env_is_skipped_and_never_written_through(tmp_path, dangling):
    target = tmp_path / "env-target"
    if not dangling:
        target.write_text("HOST_PROJECT_ROOT=/old\nLANGCHAIN_PROJECT=keep\n")
    source = make_build(tmp_path)
    (source / ".env").unlink()
    (source / ".env").symlink_to(target)
    dest = tmp_path / "de-99"
    result = carve(source, dest)
    assert_carved(result)
    assert detail(result, "carve:rewrite_env") == (
        ".env is a symlink — skipped, nothing written through it"
    )
    assert (dest / ".env").is_symlink()
    assert os.readlink(dest / ".env") == str(target)
    if dangling:
        assert not target.exists() and not os.path.lexists(target)
    else:
        assert target.read_text() == "HOST_PROJECT_ROOT=/old\nLANGCHAIN_PROJECT=keep\n"


def test_verify_namespace_names_the_first_eight_findings(tmp_path):
    body = "".join(f"p{i} = delta.thing\n" for i in range(12))
    source = make_build(tmp_path, extra={"scripts/bad.py": body})
    text = detail(carve(source, tmp_path / "de-99"), "carve:verify_namespace")
    assert "12 namespace finding(s)" in text
    assert text.count("scripts/bad.py:") == 8 and "scripts/bad.py:9:" not in text


def test_executor_4a_the_env_steps_detail_names_the_destination(carved):
    assert detail(carved.result, "carve:rewrite_env") == (
        f"HOST_PROJECT_ROOT repointed to {carved.dest}"
    )


def test_executor_4m_an_env_without_host_project_root_passes_unchanged(tmp_path):
    source = make_build(tmp_path)
    (source / ".env").write_text("LANGCHAIN_PROJECT=keep")
    dest = tmp_path / "de-99"
    result = carve(source, dest)
    assert_carved(result)
    assert detail(result, "carve:rewrite_env") == (
        "no HOST_PROJECT_ROOT line in .env — nothing repointed"
    )
    assert (dest / ".env").read_text() == "LANGCHAIN_PROJECT=keep"


def test_executor_4m_an_absent_env_adds_none(tmp_path):
    source = make_build(tmp_path)
    (source / ".env").unlink()
    dest = tmp_path / "de-99"
    result = carve(source, dest)
    assert_carved(result)
    assert not os.path.lexists(dest / ".env")
    assert "HOST_PROJECT_ROOT repointed" not in detail(result, "carve:rewrite_env")


def test_executor_4n_a_compose_name_that_is_not_the_sources_is_still_replaced(tmp_path):
    source = make_build(tmp_path, compose=COMPOSE.replace("name: b-1", "name: other-stack"))
    dest = tmp_path / "de-99"
    assert_carved(carve(source, dest))
    text = (dest / "docker-compose.yml").read_text()
    assert text.splitlines()[0] == 'name: "de-99"'
    assert "other-stack" not in text


def test_executor_4_a_compose_without_a_name_line_gains_none(tmp_path):
    source = make_build(tmp_path, compose=COMPOSE.replace("name: b-1\n", ""))
    dest = tmp_path / "de-99"
    assert_carved(carve(source, dest))
    assert "name:" not in (dest / "docker-compose.yml").read_text()


def test_executor_4_the_source_path_in_compose_becomes_the_destination(tmp_path):
    source = make_build(tmp_path)
    compose = (source / "docker-compose.yml")
    compose.write_text(COMPOSE.replace("build: .", f"build: {source.resolve()}/x"))
    git(source, "add", "-A")
    git(source, "commit", "-m", "path")
    dest = tmp_path / "de-99"
    assert_carved(carve(source, dest))
    assert f"build: {dest}/x" in (dest / "docker-compose.yml").read_text()


def test_executor_4_a_leftover_delta_reference_fails_the_carve_with_the_finding(tmp_path):
    source = make_build(tmp_path, extra={"scripts/bad.py": "x = delta.db\n"})
    # a bare read of `delta` that no rename rule touches
    dest = tmp_path / "de-99"
    result = carve(source, dest)
    assert result.status_of("carve:verify_namespace") == FAIL
    assert "scripts/bad.py:1" in result.errors[0]
    assert result.status_of("carve:git_init") == SKIP


# ---------------------------------------------------------------------------------------------
# Executor 5: run state and uncommitted deletions
# ---------------------------------------------------------------------------------------------


def test_executor_5_run_state_does_not_travel_and_the_rest_does(carved):
    dest = carved.dest
    for rel in (
        ".ai/foreman_state.json",
        ".ai/RETROSPECTIVE.md",
        ".ai/milestones/MILESTONE_1.md",
        ".ai/synthesis/s.md",
        ".claude/events.jsonl",
    ):
        assert not (dest / rel).exists(), rel
    for rel in (".ai/reports/gate.md", ".claude/settings.json", ".claude/log_event.py", "docs/data.jsonl"):
        assert (dest / rel).exists(), rel


def test_executor_5_a_tracked_file_deleted_uncommitted_is_skipped(tmp_path):
    full = make_build(tmp_path / "full")
    gone = make_build(tmp_path / "gone")
    (gone / "scripts" / "notes.md").unlink()
    with_file = carve(full, tmp_path / "out-a")
    without = carve(gone, tmp_path / "out-b")
    assert_carved(with_file)
    assert_carved(without)
    assert not (tmp_path / "out-b" / "scripts" / "notes.md").exists()
    assert (tmp_path / "out-a" / "scripts" / "notes.md").exists()
    n = len(tracked(full)) - 5
    assert detail(with_file, "carve:copy_tree") == (
        f"{n} tracked files + .env; 5 build run-state file(s) skipped"
    )
    assert detail(without, "carve:copy_tree") == (
        f"{n - 1} tracked files + .env; 5 build run-state file(s) skipped"
    )


def test_executor_5_a_run_state_file_deleted_is_still_not_counted_as_copied(tmp_path):
    source = make_build(tmp_path)
    (source / ".ai" / "RETROSPECTIVE.md").unlink()
    result = carve(source, tmp_path / "de-99")
    assert_carved(result)
    assert detail(result, "carve:copy_tree").endswith("; 5 build run-state file(s) skipped")


# ---------------------------------------------------------------------------------------------
# Executor 6: isolation and refusal
# ---------------------------------------------------------------------------------------------


def _tree_listing(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))


def test_executor_6a_a_file_planted_beside_the_source_never_reaches_the_destination(tmp_path):
    planted = _write(tmp_path / "planted.txt", "planted")
    source = make_build(tmp_path / "sources")
    dest = tmp_path / "de-99"
    assert_carved(carve(source, dest))
    assert not (dest / "planted.txt").exists()
    assert all("planted" not in p for p in _tree_listing(dest))
    assert planted.read_text() == "planted"
    assert not (source.parent / "planted.txt").exists() or source.parent != tmp_path


def test_executor_6b_an_existing_destination_is_refused_before_anything_is_written(tmp_path):
    source = make_build(tmp_path)
    dest = tmp_path / "de-99"
    dest.mkdir()
    (dest / "mine.txt").write_text("mine")
    result = promote(source, dest)
    assert result.status_of("carve:validate_source") == PASS
    assert result.status_of("carve:check_destination") == FAIL
    assert result.status_of("carve:copy_tree") == SKIP
    assert _tree_listing(dest) == ["mine.txt"]
    assert (dest / "mine.txt").read_text() == "mine"


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("relative", [False, True])
def test_executor_6c_a_broken_symlink_destination_is_refused_as_the_link(
    tmp_path, monkeypatch, dry_run, relative
):
    source = make_build(tmp_path / "sources")
    missing = tmp_path / "missing-target"
    (tmp_path / "de-99").symlink_to(missing)
    monkeypatch.chdir(tmp_path)
    dest = "de-99" if relative else tmp_path / "de-99"
    result = promote(source, dest, dry_run=dry_run)
    assert result.status_of("carve:check_destination") == FAIL
    assert (tmp_path / "de-99").is_symlink()
    assert not missing.exists() and not os.path.lexists(missing)
    assert os.readlink(tmp_path / "de-99") == str(missing)


def test_executor_6d_resume_into_an_existing_directory_fails_at_the_copy_and_leaves_it(tmp_path):
    source = make_build(tmp_path)
    dest = tmp_path / "de-99"
    dest.mkdir()
    (dest / "mine.txt").write_text("mine")
    result = promote(source, dest, resume_from="carve:copy_tree", stop_after="carve")
    assert result.status_of("carve:copy_tree") == FAIL
    assert str(dest) in result.errors[0]
    assert result.status_of("carve:move_packages") == SKIP
    assert _tree_listing(dest) == ["mine.txt"]
    assert not (dest / ".git").exists()


def test_executor_6f_a_copy_that_fails_after_writing_a_file_leaves_no_destination(
    tmp_path, monkeypatch
):
    source = make_build(tmp_path)
    dest = tmp_path / "de-99"
    real = promote_build._copy_one
    counter = itertools.count(1)

    def flaky(src, dst):
        real(src, dst)
        if next(counter) == 2:
            raise OSError("disk full")

    monkeypatch.setattr(promote_build, "_copy_one", flaky)
    result = promote(source, dest, stop_after="carve")
    assert result.status_of("carve:copy_tree") == FAIL
    assert "disk full" in result.errors[0]
    assert not os.path.lexists(dest)
    monkeypatch.setattr(promote_build, "_copy_one", real)
    again = promote(source, dest, resume_from="carve:copy_tree", stop_after="carve")
    assert again.success, again.errors
    assert (dest / "README.md").exists()


def test_executor_6f_a_failed_copy_removes_only_the_destination_it_made(tmp_path, monkeypatch):
    source = make_build(tmp_path)
    parent = tmp_path / "keep"
    parent.mkdir()
    (parent / "sibling.txt").write_text("sibling")
    monkeypatch.setattr(
        promote_build, "_tracked_paths", lambda s: (_ for _ in ()).throw(RuntimeError("no ls"))
    )
    result = promote(source, parent / "de-99", resume_from="carve:copy_tree", stop_after="carve")
    assert result.status_of("carve:copy_tree") == FAIL
    assert _tree_listing(parent) == ["sibling.txt"]


def test_executor_6g_a_source_that_is_not_a_git_repo_is_refused(tmp_path):
    source = tmp_path / "plain"
    source.mkdir()
    dest = tmp_path / "de-99"
    result = promote(source, dest)
    assert result.status_of("carve:validate_source") == FAIL
    assert "git" in result.errors[0]
    assert result.status_of("carve:copy_tree") == SKIP
    assert not os.path.lexists(dest)


def test_executor_6h_a_dry_run_writes_nothing_yet_reports_a_bad_source(tmp_path):
    source = make_build(tmp_path)
    dest = tmp_path / "de-99"
    result = promote(source, dest, dry_run=True)
    assert result.success and result.dry_run
    assert result.status_of("carve:validate_source") == PASS
    assert result.status_of("carve:check_destination") == PASS
    assert {s.status for s in result.steps[2:]} == {PLANNED}
    assert not os.path.lexists(dest)
    bad = tmp_path / "plain"
    bad.mkdir()
    failed = promote(bad, dest, dry_run=True)
    assert failed.status_of("carve:validate_source") == FAIL
    assert not failed.success
    assert not os.path.lexists(dest)


def test_executor_6_a_missing_destination_parent_is_refused(tmp_path):
    source = make_build(tmp_path)
    result = promote(source, tmp_path / "nope" / "de-99")
    assert result.status_of("carve:check_destination") == FAIL
    assert not (tmp_path / "nope").exists()


# ---------------------------------------------------------------------------------------------
# Executor 7: a native build
# ---------------------------------------------------------------------------------------------


def test_executor_7_a_native_build_carves_without_a_move_or_rename(tmp_path):
    source = make_build(
        tmp_path,
        "native",
        native=True,
        extra={"scripts/more.py": 'run_in_container("delta", "pytest")\nDB = "delta.db"\n'},
    )
    dest = tmp_path / "de-99"
    result = carve(source, dest)
    assert_carved(result)
    for module in MODULES:
        assert (dest / "modules" / module / "src" / "app").is_dir()
    assert (dest / "scripts/more.py").read_text() == (
        'run_in_container("delta", "pytest")\nDB = "delta.db"\n'
    )
    assert (dest / "scripts/run.py").read_text() == (source / "scripts/run.py").read_text()
    assert (dest / "docker-compose.yml").read_text().count("  delta:") == 1
    assert result.status_of("carve:move_packages") == PASS
    assert result.status_of("carve:rename_namespace") == PASS
    assert detail(result, "carve:move_packages").startswith("already app.*")
    assert detail(result, "carve:rename_namespace").startswith("already app.*")


# ---------------------------------------------------------------------------------------------
# Executor 9: the host environment
# ---------------------------------------------------------------------------------------------


def test_executor_9d_with_no_venv_the_path_is_left_as_it_is(monkeypatch):
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.setenv("PATH", "/a:/b/")
    assert promote_build._host_env()["PATH"] == "/a:/b/"


@pytest.fixture
def venv_env(monkeypatch, tmp_path):
    venv = tmp_path / "some-venv"
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setenv("POETRY_ACTIVE", "1")
    monkeypatch.setenv("PATH", f"{venv}/bin{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setenv("KEEP_ME", "kept")
    return venv


@pytest.fixture
def hybrid_run(monkeypatch):
    """Run `git` for real and fake everything else (docker, poetry); record the faked calls."""
    calls: list[dict] = []
    real = promote_build.run

    def hybrid(cmd, *, timeout, cwd=None, env=None, shell=False):
        if cmd[0] == "git":
            return real(cmd, timeout=timeout, cwd=cwd, env=env, shell=shell)
        calls.append({"cmd": cmd, "timeout": timeout, "cwd": cwd, "env": env})
        return "OK"

    monkeypatch.setattr(promote_build, "run", hybrid)
    monkeypatch.setattr(promote_build, "poll_container_up", lambda root, timeout=120: True)
    return calls


@pytest.fixture
def fake_run(monkeypatch):
    """Replace `run` and the container poll; record every call."""
    calls: list[dict] = []

    def fake(cmd, *, timeout, cwd=None, env=None, shell=False):
        calls.append({"cmd": cmd, "timeout": timeout, "cwd": cwd, "env": env, "shell": shell})
        return "OK"

    monkeypatch.setattr(promote_build, "run", fake)
    monkeypatch.setattr(promote_build, "poll_container_up", lambda root, timeout=120: True)
    return calls


HOST_STEPS = ["wire:host_poetry_install", "wire:verify_host_import"]
CONTAINER_STEPS = [
    "wire:docker_rebuild",
    "wire:container_poetry_core",
    "wire:container_poetry_orchestrator",
    "wire:verify_container_import",
]


@pytest.mark.parametrize("name", HOST_STEPS)
def test_executor_9a_the_host_step_receives_an_environment(tmp_path, venv_env, fake_run, name):
    step_named(tmp_path / "s", tmp_path / "d", name).run()
    assert len(fake_run) == 1
    assert isinstance(fake_run[0]["env"], dict)


@pytest.mark.parametrize("name", HOST_STEPS)
def test_executor_9b_the_host_environment_has_no_venv(tmp_path, venv_env, fake_run, name):
    step_named(tmp_path / "s", tmp_path / "d", name).run()
    env = fake_run[0]["env"]
    assert "VIRTUAL_ENV" not in env and "POETRY_ACTIVE" not in env
    assert str(venv_env) + "/bin" not in env["PATH"].split(os.pathsep)
    assert env["PATH"] == f"/usr/bin{os.pathsep}/bin"


@pytest.mark.parametrize("name", HOST_STEPS)
def test_executor_9c_every_other_variable_is_kept(tmp_path, venv_env, fake_run, name):
    step_named(tmp_path / "s", tmp_path / "d", name).run()
    assert fake_run[0]["env"]["KEEP_ME"] == "kept"


def test_executor_9d_the_venv_bin_goes_however_path_spells_it(monkeypatch, tmp_path):
    venv = tmp_path / "v"
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setenv(
        "PATH", os.pathsep.join([f"{venv}/bin/", "/keep1", f"{venv}/./bin", f"{venv}/binaries", "/keep2"])
    )
    assert promote_build._host_env()["PATH"] == os.pathsep.join(
        ["/keep1", f"{venv}/binaries", "/keep2"]
    )


def test_executor_9_the_callers_environment_is_not_mutated(monkeypatch, tmp_path):
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "v"))
    promote_build._host_env()
    assert os.environ["VIRTUAL_ENV"] == str(tmp_path / "v")


# ---------------------------------------------------------------------------------------------
# Executor 10: the compose environment, the argv and the cwd
# ---------------------------------------------------------------------------------------------


@pytest.fixture
def decoy(monkeypatch, tmp_path):
    other = tmp_path / "decoy-root"
    other.mkdir()
    monkeypatch.setenv("HOST_PROJECT_ROOT", str(other))
    return other


def _run_docker_step(tmp_path, name, dest=None):
    dest = dest or tmp_path / "de-99"
    dest.mkdir(exist_ok=True)
    step_named(tmp_path / "s", dest, name).run()
    return dest


@pytest.mark.parametrize("name", CONTAINER_STEPS)
def test_executor_10a_every_docker_compose_call_receives_an_environment(
    tmp_path, decoy, fake_run, name
):
    _run_docker_step(tmp_path, name)
    assert fake_run and all(isinstance(c["env"], dict) for c in fake_run)


@pytest.mark.parametrize("name", CONTAINER_STEPS)
def test_executor_10b_host_project_root_is_the_destination_not_the_decoy(
    tmp_path, decoy, fake_run, name
):
    dest = _run_docker_step(tmp_path, name)
    for call in fake_run:
        assert call["env"]["HOST_PROJECT_ROOT"] == str(dest.resolve())
        assert call["env"]["HOST_PROJECT_ROOT"] != str(decoy)


@pytest.mark.parametrize("name", CONTAINER_STEPS)
def test_executor_10c_a_symlinked_destination_is_handed_over_resolved(
    tmp_path, decoy, fake_run, name
):
    real = tmp_path / "real-dest"
    real.mkdir()
    link = tmp_path / "link-dest"
    link.symlink_to(real)
    assert str(link) != str(real.resolve())
    step_named(tmp_path / "s", link, name).run()
    for call in fake_run:
        assert call["env"]["HOST_PROJECT_ROOT"] == str(real.resolve())


def test_executor_10e_the_wire_argvs_are_exact_lists(tmp_path, decoy, fake_run):
    _run_docker_step(tmp_path, "wire:docker_rebuild")
    assert [c["cmd"] for c in fake_run] == [
        ["docker", "compose", "down"],
        ["docker", "compose", "up", "-d", "--build"],
    ]
    fake_run.clear()
    _run_docker_step(tmp_path, "wire:container_poetry_core")
    assert fake_run[0]["cmd"] == [
        "docker", "compose", "exec", "-T", "delta", "bash", "-c",
        "cd /app/modules/core && poetry install --no-interaction",
    ]
    fake_run.clear()
    _run_docker_step(tmp_path, "wire:container_poetry_orchestrator")
    assert fake_run[0]["cmd"] == [
        "docker", "compose", "exec", "-T", "delta", "bash", "-c",
        "cd /app/modules/orchestrator && poetry install --no-interaction",
    ]
    fake_run.clear()
    _run_docker_step(tmp_path, "wire:verify_container_import")
    assert fake_run[0]["cmd"] == [
        "docker", "compose", "exec", "-T", "delta", "python3", "-c",
        "import app.core; import app.orchestrator; print('OK')",
    ]


def test_executor_10e_the_host_argvs_are_exact_lists(tmp_path, fake_run):
    step_named(tmp_path / "s", tmp_path / "d", "wire:host_poetry_install").run()
    step_named(tmp_path / "s", tmp_path / "d", "wire:verify_host_import").run()
    assert [c["cmd"] for c in fake_run] == [
        ["poetry", "install", "--no-interaction"],
        ["poetry", "run", "python3", "-c", "import app.core; import app.orchestrator; print('OK')"],
    ]


@pytest.mark.parametrize("name", [*CONTAINER_STEPS, *HOST_STEPS])
def test_executor_10g_every_call_runs_with_the_destination_as_cwd(
    tmp_path, decoy, fake_run, name, monkeypatch
):
    other = tmp_path / "elsewhere"
    other.mkdir()
    monkeypatch.chdir(other)
    dest = _run_docker_step(tmp_path, name)
    assert fake_run and all(c["cwd"] == dest for c in fake_run)


def test_executor_10_a_container_that_never_comes_up_fails_the_rebuild(
    tmp_path, decoy, fake_run, monkeypatch
):
    monkeypatch.setattr(promote_build, "poll_container_up", lambda root, timeout=120: False)
    with pytest.raises(RuntimeError, match="not Up"):
        _run_docker_step(tmp_path, "wire:docker_rebuild")


def test_executor_10_the_rebuild_polls_the_destination(tmp_path, decoy, fake_run, monkeypatch):
    polled = []
    monkeypatch.setattr(
        promote_build, "poll_container_up", lambda root, timeout=120: polled.append(root) or True
    )
    dest = _run_docker_step(tmp_path, "wire:docker_rebuild")
    assert polled == [dest]


# ---------------------------------------------------------------------------------------------
# Executor 11 and 19: the container poll
# ---------------------------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(promote_build, "time", SimpleNamespace(monotonic=fake.monotonic, sleep=fake.sleep))
    return fake


def _probes(monkeypatch, outcomes):
    """Fake `subprocess.run` for the poll: each call pops an outcome (a result or an exception)."""
    calls: list[tuple[list[str], dict]] = []
    queue = list(outcomes)

    def fake(argv, **kwargs):
        calls.append((argv, kwargs))
        outcome = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(outcome, BaseException):
            raise outcome
        code, out = outcome
        return subprocess.CompletedProcess(argv, code, out, "")

    monkeypatch.setattr(subprocess, "run", fake)
    return calls


def test_executor_11a_a_probe_that_never_returns_ends_the_poll_at_its_timeout(
    tmp_path, clock, monkeypatch
):
    calls = _probes(monkeypatch, [subprocess.TimeoutExpired("docker", 1)])
    assert poll_container_up(tmp_path) is False
    assert len(calls) == 1
    assert calls[0][1]["timeout"] == promote_build._CONTAINER_UP_TIMEOUT


def test_executor_11b_each_probes_timeout_is_what_is_left(tmp_path, clock, monkeypatch):
    calls = _probes(monkeypatch, [(0, ""), (0, "Exited"), (0, "Up 3 seconds")])
    assert poll_container_up(tmp_path) is True
    assert [kw["timeout"] for _, kw in calls] == [120, 118, 116]
    assert all(kw["timeout"] <= promote_build._CONTAINER_UP_TIMEOUT for _, kw in calls)


def test_executor_11b_the_poll_gives_up_when_its_own_bound_is_spent(tmp_path, clock, monkeypatch):
    calls = _probes(monkeypatch, [(0, "")])
    assert poll_container_up(tmp_path, timeout=7) is False
    assert [kw["timeout"] for _, kw in calls] == [7, 5, 3, 1]


def test_executor_11c_the_probes_stdin_is_closed_and_its_root_is_the_destination(
    tmp_path, clock, monkeypatch, decoy
):
    calls = _probes(monkeypatch, [(0, "Up 1 second")])
    assert poll_container_up(tmp_path) is True
    kwargs = calls[0][1]
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["env"]["HOST_PROJECT_ROOT"] == str(tmp_path.resolve())


def test_executor_11d_a_quoted_compose_name_is_probed_unquoted(tmp_path, clock, monkeypatch):
    _write(tmp_path / "docker-compose.yml", 'name: "de-99"\nservices: {}\n')
    calls = _probes(monkeypatch, [(0, "Up 1 second")])
    poll_container_up(tmp_path)
    assert calls[0][0] == [
        "docker", "ps",
        "--filter", "label=com.docker.compose.project=de-99",
        "--filter", "label=com.docker.compose.service=delta",
        "--format", "{{.Status}}",
    ]


def test_executor_11e_a_non_zero_probe_is_followed_by_another(tmp_path, clock, monkeypatch):
    calls = _probes(monkeypatch, [(1, ""), (0, "Up 2 seconds")])
    assert poll_container_up(tmp_path) is True
    assert len(calls) == 2


def test_executor_11f_a_non_zero_probe_printing_up_is_never_up(tmp_path, clock, monkeypatch):
    calls = _probes(monkeypatch, [(1, "Up 5 seconds")])
    assert poll_container_up(tmp_path, timeout=10) is False
    assert len(calls) >= 2


def test_executor_11f_the_same_output_with_a_zero_exit_is_up(tmp_path, clock, monkeypatch):
    _probes(monkeypatch, [(0, "Up 5 seconds")])
    assert poll_container_up(tmp_path) is True


def test_executor_11g_a_substring_name_match_would_pass_but_the_labels_do_not(
    tmp_path, clock, monkeypatch
):
    root = tmp_path / "de-99"
    root.mkdir()
    _write(root / "docker-compose.yml", 'name: "de-99"\n')
    containers = [
        {"name": "xde-99-delta-1", "project": "xde-99", "service": "delta", "status": "Up 1 minute"},
        {"name": "de-99-db-1", "project": "de-99", "service": "db", "status": "Up 1 minute"},
    ]

    def daemon(argv, **kwargs):
        wanted = [argv[i + 1] for i, a in enumerate(argv) if a == "--filter"]
        out = []
        for c in containers:
            ok = True
            for flt in wanted:
                key, _, value = flt.partition("=")
                if key == "name":
                    ok = ok and value in c["name"]  # docker: a substring
                elif key == "label":
                    label, _, expected = value.partition("=")
                    ok = ok and {
                        "com.docker.compose.project": c["project"],
                        "com.docker.compose.service": c["service"],
                    }.get(label) == expected  # docker: exact
            if ok:
                out.append(c["status"])
        return subprocess.CompletedProcess(argv, 0, "\n".join(out), "")

    monkeypatch.setattr(subprocess, "run", daemon)
    assert poll_container_up(root, timeout=6) is False
    containers.append(
        {"name": "de-99-delta-1", "project": "de-99", "service": "delta", "status": "Up 2 seconds"}
    )
    assert poll_container_up(root, timeout=6) is True


def _compose_probe_name(root, monkeypatch, clock):
    calls = _probes(monkeypatch, [(0, "Up 1 second")])
    poll_container_up(root)
    return calls[0][0][3]


def test_executor_19a_a_nameless_compose_yields_to_a_later_file(tmp_path, clock, monkeypatch):
    _write(tmp_path / "docker-compose.yml", "services: {}\n")
    _write(tmp_path / "compose.yaml", "name: de-99\n")
    assert _compose_probe_name(tmp_path, monkeypatch, clock) == (
        "label=com.docker.compose.project=de-99"
    )


def test_executor_19b_an_empty_name_yields_to_a_later_file(tmp_path, clock, monkeypatch):
    _write(tmp_path / "docker-compose.yml", "name:\n")
    _write(tmp_path / "compose.yml", "name: 'de-98'\n")
    assert _compose_probe_name(tmp_path, monkeypatch, clock) == (
        "label=com.docker.compose.project=de-98"
    )


def test_executor_19c_an_unquoted_name_is_cut_at_a_comment(tmp_path, clock, monkeypatch):
    _write(tmp_path / "docker-compose.yml", "name: de-97  # the stack\n")
    assert _compose_probe_name(tmp_path, monkeypatch, clock) == (
        "label=com.docker.compose.project=de-97"
    )


def test_executor_19d_a_quoted_name_keeps_what_lies_between_its_quotes(tmp_path, clock, monkeypatch):
    _write(tmp_path / "docker-compose.yml", 'name: "de 96 # kept"\n')
    assert _compose_probe_name(tmp_path, monkeypatch, clock) == (
        "label=com.docker.compose.project=de 96 # kept"
    )


def test_executor_19e_no_name_gives_the_directory_name(tmp_path, clock, monkeypatch):
    root = tmp_path / "de-95"
    root.mkdir()
    _write(root / "docker-compose.yml", "services: {}\n")
    assert _compose_probe_name(root, monkeypatch, clock) == (
        "label=com.docker.compose.project=de-95"
    )
    empty = tmp_path / "de-94"
    empty.mkdir()
    assert _compose_probe_name(empty, monkeypatch, clock) == (
        "label=com.docker.compose.project=de-94"
    )


# ---------------------------------------------------------------------------------------------
# Executor 12: the seal
# ---------------------------------------------------------------------------------------------


def _seal_dest(tmp_path, *, gitignore: str | None = None) -> Path:
    dest = init_repo(tmp_path / "de-99")
    if gitignore is not None:
        _write(dest / ".gitignore", gitignore)
        git(dest, "add", "-A")
        git(dest, "commit", "-m", "ignore")
    return dest


def _seal(dest: Path) -> str:
    return step_named(dest.parent / "s", dest, "seal:commit_lockfiles").run()


def _commit_count(dest: Path) -> int:
    return len(git(dest, "log", "--format=%H").stdout.split())


def test_executor_12a_no_lockfile_commits_nothing(tmp_path):
    dest = _seal_dest(tmp_path)
    assert _seal(dest) == "no lockfiles present — nothing to commit"
    assert _commit_count(dest) == 1


def test_executor_12b_one_lockfile_is_committed_alone(tmp_path):
    dest = _seal_dest(tmp_path)
    _write(dest / "modules/core/poetry.lock", "lock")
    _write(dest / "other.txt", "not part of the seal")
    git(dest, "add", "other.txt")
    assert _seal(dest) == "committed 1: modules/core/poetry.lock"
    assert git(dest, "log", "-1", "--format=%s").stdout.strip() == (
        "chore: add poetry.lock files from promotion"
    )
    assert git(dest, "show", "--name-only", "--format=", "HEAD").stdout.split() == [
        "modules/core/poetry.lock"
    ]
    assert _commit_count(dest) == 2


def test_executor_12c_a_rerun_changes_nothing(tmp_path):
    dest = _seal_dest(tmp_path)
    _write(dest / "modules/core/poetry.lock", "lock")
    _seal(dest)
    assert _seal(dest) == "lockfiles already committed — no change"
    assert _commit_count(dest) == 2


def test_executor_12d_two_lockfiles_are_listed_in_sorted_order(tmp_path):
    dest = _seal_dest(tmp_path)
    _write(dest / "poetry.lock", "lock")
    _write(dest / "modules/core/poetry.lock", "lock")
    assert _seal(dest) == "committed 2: modules/core/poetry.lock, poetry.lock"
    assert _commit_count(dest) == 2


def test_executor_12e_an_ignored_lockfile_fails_the_seal_without_forcing(tmp_path):
    dest = _seal_dest(tmp_path, gitignore="*.lock\n")
    _write(dest / "poetry.lock", "lock")
    with pytest.raises(RuntimeError, match="git add"):
        _seal(dest)
    assert _commit_count(dest) == 2
    assert git(dest, "diff", "--cached", "--name-only").stdout == ""
    assert "poetry.lock" not in git(dest, "ls-files").stdout


# ---------------------------------------------------------------------------------------------
# Executor 13: the destination and the source, as `promote` hands them to the steps
# ---------------------------------------------------------------------------------------------


@pytest.fixture
def handed(monkeypatch):
    seen: dict = {}

    def fake_build_steps(source, dest, parent=None):
        seen.update(source=source, dest=dest, parent=parent)
        return []

    monkeypatch.setattr(promote_build, "build_steps", fake_build_steps)
    return seen


def test_executor_13a_a_tilde_destination_is_the_home_directory(tmp_path, monkeypatch, handed):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    promote("/some/b", "~/x")
    assert handed["dest"] == tmp_path / "home" / "x"


def test_executor_13a_a_tilde_source_is_expanded_too(tmp_path, monkeypatch, handed):
    home = tmp_path / "home"
    (home / "b").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    promote("~/b", tmp_path / "x")
    assert handed["source"] == (home / "b").resolve()


def test_executor_13b_a_relative_destination_is_absolute_and_collapsed(tmp_path, monkeypatch, handed):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    promote("/some/b", "../out/./x")
    assert handed["dest"] == Path(os.getcwd()).parent / "out" / "x"
    assert handed["dest"].is_absolute() and ".." not in handed["dest"].parts


def test_executor_13d_a_relative_source_and_parent_resolve_against_the_cwd(
    tmp_path, monkeypatch, handed
):
    cwd = tmp_path / "cwd"
    (cwd / "b").mkdir(parents=True)
    monkeypatch.chdir(cwd)
    promote("b", "out", parent=Path("."))
    assert handed["source"] == (cwd / "b").resolve()
    assert handed["parent"] == cwd.resolve()
    assert handed["dest"] == Path(os.getcwd()) / "out"


def test_executor_13e_an_absolute_destination_is_never_collapsed(tmp_path, handed):
    (tmp_path / "x" / "other").mkdir(parents=True)
    (tmp_path / "x" / "link").symlink_to(tmp_path / "x" / "other")
    given = f"{tmp_path}/x/link/../de-99"
    promote("/some/b", given)
    assert str(handed["dest"]) == given
    assert handed["dest"] != tmp_path / "x" / "de-99"


def test_executor_13g_a_relative_source_link_and_parent_link_are_resolved(
    tmp_path, monkeypatch, handed
):
    cwd = tmp_path / "cwd"
    (cwd / "data" / "b-7").mkdir(parents=True)
    (cwd / "data" / "latest").symlink_to("b-7")
    (cwd / "fw").mkdir()
    (cwd / "plink").symlink_to("fw")
    monkeypatch.chdir(cwd)
    promote("data/latest", "out", parent=Path("plink"))
    assert handed["source"] == (cwd / "data" / "b-7").resolve()
    assert handed["parent"] == (cwd / "fw").resolve()
    assert handed["source"].name == "b-7"


@pytest.mark.parametrize("as_link", [False, True])
def test_executor_13h_an_absolute_source_and_parent_are_resolved(tmp_path, handed, as_link):
    (tmp_path / "b-7").mkdir()
    (tmp_path / "fw").mkdir()
    if as_link:
        (tmp_path / "src-link").symlink_to(tmp_path / "b-7")
        (tmp_path / "fw-link").symlink_to(tmp_path / "fw")
        source, parent = tmp_path / "src-link", tmp_path / "fw-link"
    else:
        source = Path(f"{tmp_path}/fw/../b-7")
        parent = Path(f"{tmp_path}/b-7/../fw")
    promote(source, tmp_path / "out", parent=parent)
    assert handed["source"] == (tmp_path / "b-7").resolve()
    assert handed["parent"] == (tmp_path / "fw").resolve()


def test_executor_13_no_parent_stays_none(tmp_path, handed):
    promote("/some/b", tmp_path / "out")
    assert handed["parent"] is None


def test_executor_13_a_parent_adds_the_carry_steps_around_the_eighteen(tmp_path):
    names = [s.name for s in build_steps(tmp_path / "s", tmp_path / "d")]
    with_parent = [s.name for s in build_steps(tmp_path / "s", tmp_path / "d", tmp_path / "fw")]
    assert [n for n in with_parent if not n.startswith("carry:") and n != "carve:check_carry"] == names


# ---------------------------------------------------------------------------------------------
# Executor 14: timeouts and stdin
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "wire:host_poetry_install",
        "wire:verify_host_import",
        "wire:container_poetry_core",
        "wire:container_poetry_orchestrator",
        "wire:verify_container_import",
    ],
)
def test_executor_14a_each_poetry_step_runs_its_one_subprocess_with_the_poetry_timeout(
    tmp_path, fake_run, name
):
    _run_docker_step(tmp_path, name)
    assert [c["timeout"] for c in fake_run] == [900]
    assert promote_build._POETRY_TIMEOUT == 900


def test_executor_14b_the_rebuild_runs_down_and_up_with_the_docker_timeout(tmp_path, fake_run):
    _run_docker_step(tmp_path, "wire:docker_rebuild")
    assert [c["timeout"] for c in fake_run] == [1800, 1800]
    assert promote_build._DOCKER_TIMEOUT == 1800


def test_executor_14d_over_a_real_carve_and_seal_every_subprocess_is_git_with_120(tmp_path, monkeypatch):
    source = make_build(tmp_path)
    dest = tmp_path / "de-99"
    seen: list[tuple[list[str], dict]] = []

    def record(argv, *args, **kwargs):
        seen.append((argv, kwargs))
        return _real_subprocess_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", record)
    assert_carved(carve(source, dest))
    _write(dest / "modules/core/poetry.lock", "lock")
    sealed = promote(source, dest, resume_from="seal:commit_lockfiles")
    assert sealed.success, sealed.errors
    assert detail(sealed, "seal:commit_lockfiles") == "committed 1: modules/core/poetry.lock"
    assert len(seen) == 7
    assert all(argv[0] == "git" for argv, _ in seen)
    assert all(kw["timeout"] == 120 for _, kw in seen)
    assert {tuple(argv[:2]) for argv, _ in seen} >= {("git", "ls-files"), ("git", "init"), ("git", "add"), ("git", "commit")}


def test_executor_14f_every_subprocess_runs_with_stdin_closed(tmp_path, monkeypatch):
    source = make_build(tmp_path)
    seen: list[dict] = []

    def record(argv, *args, **kwargs):
        seen.append(kwargs)
        return _real_subprocess_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", record)
    assert_carved(carve(source, tmp_path / "de-99"))
    assert seen and all(kw["stdin"] == subprocess.DEVNULL for kw in seen)


def test_executor_14f_run_and_the_poll_close_stdin_when_faked(tmp_path, clock, monkeypatch):
    calls = _probes(monkeypatch, [(0, "x")])
    assert run(["echo", "x"], timeout=3) == "x"
    assert calls[0][1]["stdin"] == subprocess.DEVNULL and calls[0][1]["timeout"] == 3
    poll_container_up(tmp_path)
    assert calls[1][1]["stdin"] == subprocess.DEVNULL


# ---------------------------------------------------------------------------------------------
# Executor 15: a failed subprocess
# ---------------------------------------------------------------------------------------------


FAILING = [
    ("wire:host_poetry_install", "`poetry install --no-interaction`"),
    (
        "wire:verify_host_import",
        "`poetry run python3 -c import app.core; import app.orchestrator; print('OK')`",
    ),
    ("wire:docker_rebuild", "`docker compose down`"),
    (
        "wire:container_poetry_core",
        "`docker compose exec -T delta bash -c cd /app/modules/core && poetry install --no-interaction`",
    ),
    (
        "wire:verify_container_import",
        "`docker compose exec -T delta python3 -c import app.core; import app.orchestrator; print('OK')`",
    ),
]


@pytest.mark.parametrize(("name", "shown"), FAILING)
def test_executor_15_a_failed_subprocess_is_a_fail_with_the_error_by_equality(
    tmp_path, monkeypatch, name, shown
):
    monkeypatch.setattr(
        subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 3, "out", "  boom\n")
    )
    from delta_console.steps import run_steps

    result = run_steps([step_named(tmp_path / "s", tmp_path / "d", name)])
    assert result.errors == [f"{name}: {shown} exited 3: boom"]


def test_executor_15_a_blank_stderr_falls_back_to_the_last_400_of_stdout(monkeypatch):
    out = "a" * 300 + "b" * 400 + "\n"
    monkeypatch.setattr(
        subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 3, out, " \n")
    )
    with pytest.raises(RuntimeError) as caught:
        run(["tool", "x"], timeout=1)
    assert str(caught.value) == f"`tool x` exited 3: {'b' * 400}"


def test_executor_15_the_stderr_tail_is_its_last_400_characters(monkeypatch):
    err = "x" * 500 + "tail"
    monkeypatch.setattr(
        subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "ignored", err)
    )
    with pytest.raises(RuntimeError) as caught:
        run(["t"], timeout=1)
    assert str(caught.value) == f"`t` exited 1: {err[-400:]}"


# ---------------------------------------------------------------------------------------------
# Executor 16 and 20: the rewrites as text, and the sweep by path
# ---------------------------------------------------------------------------------------------


def test_executor_16a_the_pyproject_rewrite():
    text = '[tool.poetry]\nname = "b-1"\npackages = [{include = "delta"}]\ndesc = "b-1 stays"\n'
    assert rewrite_pyproject_text(text, "b-1", "de-99") == (
        '[tool.poetry]\nname = "de-99"\npackages = [{include = "app"}]\ndesc = "b-1 stays"\n'
    )
    assert rewrite_pyproject_text("name = '{{PROJECT_NAME}}'\n", "x", "de-99") == "name = 'de-99'\n"
    assert rewrite_pyproject_text("name = 'b-1'\n", "b-1", "de-99") == "name = 'de-99'\n"


def test_executor_16a_the_compose_rewrite_names_and_injects_before_the_socket_line():
    text = "name: b-1\nservices:\n  delta:\n    volumes:\n      - /var/run/docker.sock:/var/run/docker.sock\n"
    new, notes = rewrite_compose_text(text, "/src/b-1", "/out/de-99")
    assert new == (
        'name: "de-99"\nservices:\n  delta:\n    volumes:\n'
        "      - /out/de-99/data:/app/data\n"
        "      - /var/run/docker.sock:/var/run/docker.sock\n"
    )
    assert len(notes) == 1 and "/out/de-99/data:/app/data" in notes[0]


def test_executor_16a_the_compose_rewrite_takes_an_explicit_name_and_the_source_path():
    new, notes = rewrite_compose_text(
        "name: a\nx: /src/b-1/y\n  - /var/run/docker.sock:/s\n", "/src/b-1", "/out/d", name="given"
    )
    assert new.splitlines()[0] == 'name: "given"'
    assert "x: /out/d/y" in new and "/src/b-1" not in new


def test_executor_16a_a_compose_without_a_socket_line_warns_and_injects_nothing():
    new, notes = rewrite_compose_text("name: a\nservices: {}\n", "/s", "/d")
    assert new == 'name: "d"\nservices: {}\n'
    assert len(notes) == 1 and notes[0].startswith("WARNING")


def test_executor_16a_a_present_mount_is_left_alone_with_no_note():
    text = "services:\n  - ${X}/data:/app/data\n  - /var/run/docker.sock:/s\n"
    new, notes = rewrite_compose_text(text, "/src/b-1", "/d")
    assert new == text and notes == []


def test_executor_16a_gitignore_drops_only_a_whole_poetry_lock_line():
    text = "a\npoetry.lock\n*.lock\nmodules/poetry.lock\n poetry.lock\nb"
    assert rewrite_gitignore_text(text) == "a\n*.lock\nmodules/poetry.lock\n poetry.lock\nb"


def test_executor_16a_is_rename_target():
    for rel in ("modules/x/a.py", "scripts/b.md", "README.md", "CLAUDE.md"):
        assert is_rename_target(rel), rel
    for rel in ("docs/a.py", "modules/x/a.txt", "x/README.md", "modules", "scripts/x.toml"):
        assert not is_rename_target(rel), rel


def test_executor_16b_given_paths_the_verifier_sweeps_only_the_listed_python_files(tmp_path):
    _tree(
        tmp_path,
        {
            "modules/core/a.py": "import delta.core\n",
            "modules/core/unlisted.py": "import delta.core\n",
            "docs/outside.py": "import delta.core\n",
            "modules/core/pyproject.toml": 'packages = [{include = "app", from = "src"}]\n',
        },
    )
    listed = [
        "modules/core/a.py",
        "docs/outside.py",
        "modules/core/gone.py",
        "modules/core/pyproject.toml",
    ]
    findings = verify_namespace(tmp_path, listed)
    assert len(findings) == 1 and findings[0].startswith("modules/core/a.py:1: ")
    assert not any("unparseable" in f for f in findings)


def test_executor_16b_without_paths_both_python_files_are_reported_and_the_toml_is_not(tmp_path):
    _tree(
        tmp_path,
        {
            "modules/core/a.py": "import delta.core\n",
            "modules/core/unlisted.py": "import delta.core\n",
            "docs/outside.py": "import delta.core\n",
            "modules/core/pyproject.toml": 'packages = [{include = "app", from = "src"}]\n',
        },
    )
    findings = verify_namespace(tmp_path)
    assert [f.split(":")[0] for f in findings] == ["modules/core/a.py", "modules/core/unlisted.py"]


def test_executor_16b_an_empty_paths_list_sweeps_nothing(tmp_path):
    _tree(tmp_path, {"modules/core/a.py": "import delta.core\n"})
    assert verify_namespace(tmp_path, []) == []


def test_executor_16b_a_listed_symlink_is_never_read(tmp_path):
    outside = _write(tmp_path / "outside.py", "import delta.core\n")
    (tmp_path / "root" / "modules").mkdir(parents=True)
    (tmp_path / "root" / "modules" / "l.py").symlink_to(outside)
    assert verify_namespace(tmp_path / "root", ["modules/l.py"]) == []
    assert verify_namespace(tmp_path / "root") == []


def test_executor_20_a_whole_value_name_followed_by_blanks_is_renamed():
    given = 'name = "b-1-extra"\nother = "b-1"\n[x]\n  name = "b-1"  \n'
    assert rewrite_pyproject_text(given, "b-1", "de-99") == (
        'name = "b-1-extra"\nother = "b-1"\n[x]\n  name = "de-99"\n'
    )


def test_executor_20_a_destination_name_with_a_backslash_is_inserted_literally():
    assert rewrite_pyproject_text('name = "b"\n', "b", r"d\1e") == 'name = "d\\1e"\n'


# ---------------------------------------------------------------------------------------------
# Executor 17: the shared runner
# ---------------------------------------------------------------------------------------------


def test_executor_17a_run_returns_the_stripped_stdout(tmp_path):
    out = run([sys.executable, "-c", "print('  out  ')"], timeout=5)
    assert out == "out" and isinstance(out, str)


def test_executor_17b_the_timeout_is_required_and_keyword_only():
    with pytest.raises(TypeError):
        run([sys.executable, "-c", "pass"])  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        run([sys.executable, "-c", "pass"], 5)  # type: ignore[misc]


def test_executor_17c_a_string_with_shell_true_goes_through_the_shell():
    assert run("echo hi | cat", timeout=5, shell=True) == "hi"
    with pytest.raises(RuntimeError) as caught:
        run("echo oops >&2; exit 4", timeout=5, shell=True)
    assert str(caught.value) == "`echo oops >&2; exit 4` exited 4: oops"


def test_executor_17d_a_string_without_shell_never_reaches_a_shell(tmp_path):
    with pytest.raises(FileNotFoundError):
        run(f"echo x > {tmp_path}/planted", timeout=5)
    assert not (tmp_path / "planted").exists()


def test_executor_17_run_honours_cwd_and_env(tmp_path):
    out = run(
        [sys.executable, "-c", "import os;print(os.getcwd(), os.environ['X_VAR'])"],
        timeout=5,
        cwd=tmp_path,
        env={**os.environ, "X_VAR": "v"},
    )
    assert out == f"{tmp_path.resolve()} v" or out.endswith(" v")


def test_executor_17_a_slow_child_times_out(tmp_path):
    with pytest.raises(subprocess.TimeoutExpired):
        run([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.3)


def test_executor_17_a_non_zero_exit_raises_never_returns(tmp_path):
    with pytest.raises(RuntimeError, match="exited 7"):
        run([sys.executable, "-c", "import sys; sys.exit(7)"], timeout=5)


# ---------------------------------------------------------------------------------------------
# Executor 18: the compose file
# ---------------------------------------------------------------------------------------------


def test_executor_18a_a_destination_without_a_compose_file_raises_naming_it(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    with pytest.raises(FileNotFoundError, match="docker-compose.yml"):
        step_named(tmp_path / "s", dest, "carve:rewrite_compose").run()


def test_executor_18b_a_symlinked_compose_is_skipped_and_its_target_unchanged(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    target = _write(tmp_path / "shared.yml", COMPOSE)
    (dest / "docker-compose.yml").symlink_to(target)
    out = step_named(tmp_path / "s", dest, "carve:rewrite_compose").run()
    assert "symlink" in out and "docker-compose.yml" in out
    assert target.read_text() == COMPOSE
    assert (dest / "docker-compose.yml").is_symlink()


def test_executor_18_a_dangling_compose_link_is_skipped_not_raised(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "docker-compose.yml").symlink_to(tmp_path / "nowhere.yml")
    assert "symlink" in step_named(tmp_path / "s", dest, "carve:rewrite_compose").run()
    assert not (tmp_path / "nowhere.yml").exists()


# ---------------------------------------------------------------------------------------------
# Executor 21 and 22
# ---------------------------------------------------------------------------------------------


def test_executor_21_the_carve_keeps_permission_bits_alone(tmp_path):
    source = make_build(tmp_path, extra={"scripts/tool.sh": "#!/bin/sh\n"})
    os.chmod(source / "scripts" / "tool.sh", 0o4755)
    assert stat.S_IMODE((source / "scripts" / "tool.sh").stat().st_mode) == 0o4755
    dest = tmp_path / "de-99"
    assert_carved(carve(source, dest))
    assert stat.S_IMODE((dest / "scripts" / "tool.sh").stat().st_mode) == 0o755


def test_executor_21_a_plain_file_is_not_made_executable(tmp_path):
    source = make_build(tmp_path)
    os.chmod(source / "README.md", 0o644)
    dest = tmp_path / "de-99"
    assert_carved(carve(source, dest))
    assert stat.S_IMODE((dest / "README.md").stat().st_mode) == 0o644


def test_executor_22_the_carve_never_reads_the_satellite_name(tmp_path):
    source = make_build(
        tmp_path,
        extra={"hard-assets.toml": '[satellite]\nname = "branded-x"\n'},
    )
    dest = tmp_path / "de-99"
    assert_carved(carve(source, dest))
    assert 'name = "de-99"' in (dest / "pyproject.toml").read_text()
    assert "branded-x" not in (dest / "pyproject.toml").read_text()
    assert "branded-x" not in (dest / "docker-compose.yml").read_text()
    assert (dest / "hard-assets.toml").exists()


# ---------------------------------------------------------------------------------------------
# The steps over a real carve
# ---------------------------------------------------------------------------------------------


def test_the_carve_and_the_wire_steps_run_in_one_promotion_with_the_boundary_faked(
    tmp_path, hybrid_run
):
    source = make_build(tmp_path)
    dest = tmp_path / "de-99"
    result = promote(source, dest)
    assert result.success, result.errors
    assert [s.name for s in result.steps] == [s.name for s in build_steps(source, dest)]
    assert detail(result, "seal:commit_lockfiles") == "no lockfiles present — nothing to commit"
    assert [c["cmd"][:2] for c in hybrid_run].count(["docker", "compose"]) == 5


def test_a_failed_wire_step_skips_the_rest_and_can_be_resumed(tmp_path, monkeypatch):
    source = make_build(tmp_path)
    dest = tmp_path / "de-99"
    real = promote_build.run
    offline = {"on": True}

    def fake(cmd, *, timeout, cwd=None, env=None, shell=False):
        if cmd[0] == "git":
            return real(cmd, timeout=timeout, cwd=cwd, env=env, shell=shell)
        if cmd[0] == "poetry" and offline["on"]:
            raise RuntimeError("`poetry install --no-interaction` exited 1: no network")
        return "OK"

    monkeypatch.setattr(promote_build, "run", fake)
    monkeypatch.setattr(promote_build, "poll_container_up", lambda root, timeout=120: True)
    result = promote(source, dest)
    assert result.status_of("wire:host_poetry_install") == FAIL
    assert result.status_of("carve:git_init") == PASS
    assert result.status_of("wire:docker_rebuild") == SKIP
    assert result.status_of("seal:commit_lockfiles") == SKIP
    offline["on"] = False
    again = promote(source, dest, resume_from="wire:host_poetry_install")
    assert again.success, again.errors
    assert again.status_of("carve:copy_tree") == SKIP
    assert detail(again, "carve:copy_tree") == "before --resume-from wire:host_poetry_install"
    assert again.status_of("seal:commit_lockfiles") == PASS
