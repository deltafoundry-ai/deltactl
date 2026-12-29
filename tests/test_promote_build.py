"""The promotion executor, one test per carried case. No test reaches `docker` or `poetry`."""

import ast
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from delta_console import promote_build
from delta_console.cli import main, parse_arguments
from delta_console.steps import FAIL, PASS, PLANNED, RunResult, run_steps
from tests.gitrepo import git, init_repo

_REAL_RUN = subprocess.run
_SOCKET = "      - /var/run/docker.sock:/var/run/docker.sock\n"


@pytest.fixture(autouse=True)
def _no_live_boundary(monkeypatch):
    def guarded(cmd, *args, **kwargs):
        program = cmd.split()[0] if isinstance(cmd, str) else cmd[0]
        if program in ("docker", "poetry"):
            pytest.fail(f"a test reached the live {program}: {cmd}")  # not an Exception
        return _REAL_RUN(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", guarded)


@pytest.fixture(autouse=True)
def _operator_identity(monkeypatch, tmp_path_factory):
    config = tmp_path_factory.mktemp("gitconfig") / "config"
    config.write_text("[user]\nname = Operator\nemail = op@example.invalid\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def commit_all(repo: Path) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "more")


def compose_text(name: str, root: str) -> str:
    return (
        f"name: {name}\nservices:\n  delta:\n    volumes:\n"
        f"      - {root}:/workspace\n" + _SOCKET
    )


def build_files(build: Path) -> dict[str, str]:
    """The tracked files of a synthetic `delta.*` build."""
    return {
        ".gitignore": ".env\npoetry.lock\ndata/\n",
        "CLAUDE.md": "Run `import delta.core`.\n",
        "README.md": "See modules/core/src/delta for the code.\n",
        "pyproject.toml": (
            f'[tool.poetry]\nname = "{build.name}"\n'
            'packages = [{include = "delta", from = "modules/core/src"}]\n'
        ),
        "docker-compose.yml": compose_text(build.name, str(build)),
        "modules/core/pyproject.toml": (
            'name = "delta-core"\npackages = [{include = "delta", from = "src"}]\n'
        ),
        "modules/core/src/delta/core/__init__.py": "from delta.orchestrator import x\n",
        "modules/orchestrator/pyproject.toml": (
            'name = "delta-orchestrator"\npackages = [{include = "delta", from = "src"}]\n'
        ),
        "modules/orchestrator/src/delta/orchestrator/__init__.py": "x = 1\n",
        "scripts/run.py": "import delta.core\n",
        "scaffold/t.py": "import delta.core\n",
        "blueprints/b.md": "delta.core\n",
        ".ai/_directives/d.md": "delta.core\n",
    }


def make_build(root: Path, name: str = "b-1", extra: dict | None = None) -> Path:
    build = init_repo(root / name)
    for rel, text in {**build_files(build), **(extra or {})}.items():
        write(build, rel, text)
    commit_all(build)
    write(build, ".env", f"HOST_PROJECT_ROOT={build}\nLANGCHAIN_PROJECT={name}\n")
    return build


def files_of(root: Path) -> set[str]:
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if (path.is_file() or path.is_symlink()) and ".git" not in path.relative_to(root).parts
    }


def tree_of(root: Path) -> dict[str, bytes]:
    return {rel: (root / rel).read_bytes() for rel in files_of(root)}


def carve(build: Path, dest: Path, **kwargs) -> RunResult:
    return promote_build.promote(build, dest, stop_after="carve", **kwargs)


def detail(result: RunResult, name: str) -> str:
    return next(step.detail for step in result.steps if step.name == name)


def assert_carved(result: RunResult) -> None:
    assert result.errors == []
    assert result.status_of("carve:git_init") == PASS


def step_of(dest: Path, name: str, source: Path | None = None):
    steps = promote_build.build_steps(source or dest, dest)
    return next(step for step in steps if step.name == name)


class Boundary:
    """A faked `subprocess.run`: records every call, answers by `reply`."""

    def __init__(self, monkeypatch, reply=None):
        self.calls: list[tuple] = []
        self.reply = reply
        monkeypatch.setattr(subprocess, "run", self)

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        answer = self.reply(cmd, kwargs) if self.reply else None
        if answer is None:
            out = "Up 3 seconds\n" if cmd[:2] == ["docker", "ps"] else ""
            answer = (0, out, "")
        code, out, err = answer
        return subprocess.CompletedProcess(cmd, code, out, err)

    def compose(self) -> list[tuple]:
        return [call for call in self.calls if call[0][:2] == ["docker", "compose"]]


# --- 2, 3: the rename and the verifier ----------------------------------------------------------


def test_executor_2_the_verifier_fails_on_the_prefix_substitution(tmp_path):
    source = "import delta.core\n\nprint(len(delta.core.__all__))\n"
    path = write(tmp_path, "modules/m.py", promote_build.apply_namespace_rename(source))
    assert promote_build.verify_namespace(tmp_path) == []

    wrong = source
    for prefix in ("from delta.", "import delta.", '"delta.'):
        wrong = wrong.replace(prefix, prefix.replace("delta.", "app."))
    path.write_text(wrong, encoding="utf-8")

    findings = promote_build.verify_namespace(tmp_path)
    assert len(findings) == 1 and findings[0].startswith("modules/m.py:3: ")


@pytest.mark.parametrize(
    "before, after",
    [
        ("from delta.core import a", "from app.core import a"),
        ("x = delta.orchestrator.run", "x = app.orchestrator.run"),
        ('root / "delta" / "x"', 'root / "app" / "x"'),
        ('root /  "delta"', 'root /  "app"'),
        ("root / 'delta'", "root / 'app'"),
        ("modules/core/src/delta", "modules/core/src/app"),
        ("delta/core", "app/core"),
        ("delta/orchestrator", "app/orchestrator"),
        ("delta/cli", "app/cli"),
        ('mod.startswith("delta")', 'mod.startswith("app")'),
        ('mod.startswith("delta.")', 'mod.startswith("app.")'),
        ("mod.endswith('delta')", "mod.endswith('app')"),
    ],
)
def test_executor_3a_each_rename_form_is_rewritten(before, after):
    assert promote_build.apply_namespace_rename(before) == after


@pytest.mark.parametrize(
    "text",
    [
        'run_in_container("delta", "pytest")',
        "sqlite:///data/delta.db",
        'include = "delta"',
        "delta/other",
        "mysrc/delta",
        "the delta service",
    ],
)
def test_executor_3a_what_is_not_a_package_survives(text):
    assert promote_build.apply_namespace_rename(text) == text


def findings_of(tmp_path: Path, source: str) -> list[str]:
    write(tmp_path, "modules/m.py", source)
    return promote_build.verify_namespace(tmp_path)


def test_executor_3b_a_method_call_is_reported(tmp_path):
    found = findings_of(tmp_path, 'mod.startswith("delta")\n')
    assert len(found) == 1 and found[0].startswith("modules/m.py:1: ")


@pytest.mark.parametrize(
    "source",
    [
        'run_in_container("delta", "pytest")\n',
        '_docker("compose", "ps", "-q", "delta")\n',
        'root = 1\nroot / "app"\n',
        'mod = ""\nmod.startswith("x")\n',
    ],
)
def test_executor_3b_plain_calls_and_other_strings_are_clean(tmp_path, source):
    assert findings_of(tmp_path, source) == []


@pytest.mark.parametrize(
    "source",
    ['root = 1\nroot / "delta"\n', 'root = 1\n"delta" / root\n'],
    ids=["right", "left"],
)
def test_executor_3b_a_join_operand_is_reported(tmp_path, source):
    assert [f.split(":")[1] for f in findings_of(tmp_path, source)] == ["2"]


@pytest.mark.parametrize(
    "source",
    [
        "import delta\n",
        "import delta.core\n",
        "from delta import core\n",
        "from delta.core import x\n",
        'p = "a/delta"\n',
        'p = "delta/x"\n',
    ],
)
def test_verifier_reports_each_import_and_path_form(tmp_path, source):
    assert len(findings_of(tmp_path, source)) == 1


def test_executor_3c_prose_passes(tmp_path):
    assert findings_of(tmp_path, '"""The delta service."""\n# import delta\nx = "a delta"\n') == []


@pytest.mark.parametrize(
    "source",
    [
        "def delta():\n    pass\n\ndef t(delta):\n    delta.run()\n\ndelta\n",
        "def delta():\n    pass\ndelta()\n",
        "async def delta():\n    pass\ndelta()\n",
        "class delta:\n    pass\ndelta()\n",
        "def f():\n    delta = 1\n    delta.core\n",
        "try:\n    pass\nexcept Exception as delta:\n    delta.core\n",
        "import os as delta\ndelta.core\n",
    ],
    ids=["fixture_and_params", "def", "async_def", "class", "assignment", "except", "import_as"],
)
def test_executor_3d_each_binding_form_covers_its_reads(tmp_path, source):
    assert findings_of(tmp_path, source) == []


@pytest.mark.parametrize(
    "source",
    [
        "def f():\n    delta = 1\n\ndef g():\n    delta.core\n",
        "def g():\n    delta.core\n\ndef f():\n    delta = 1\n",
    ],
    ids=["binder_first", "binder_last"],
)
def test_executor_3e_one_functions_binding_does_not_cover_another(tmp_path, source):
    found = findings_of(tmp_path, source)
    line = source.splitlines().index("    delta.core") + 1
    assert [f.split(":")[1] for f in found] == [str(line)]


def test_executor_3e_a_plain_import_of_the_package_binds_nothing(tmp_path):
    found = findings_of(tmp_path, "import delta\nx = delta.core\n")
    assert [line.partition(": ")[0] for line in found] == ["modules/m.py:1", "modules/m.py:2"]

    dotted = findings_of(tmp_path, "import delta.core\nx = delta.core\n")
    assert len(dotted) == 2
    assert len(findings_of(tmp_path, "import delta as d\nx = delta.core\n")) == 2
    for bound in ("import app.core as delta\n", "from app import delta\n"):
        assert findings_of(tmp_path, f"{bound}x = delta.core\n") == []


def test_executor_3f_a_class_binding_covers_its_body_and_a_default(tmp_path):
    source = "class C:\n    delta = 1\n    y = delta\n    def m(self, a=delta):\n        pass\n"
    assert findings_of(tmp_path, source) == []


@pytest.mark.parametrize(
    "inner",
    [
        "    def m(self):\n        delta.core\n",
        "    f = lambda self: delta.core\n",
        "    g = [delta for _ in range(1)]\n",
    ],
    ids=["method", "lambda", "comprehension"],
)
def test_executor_3f_a_class_binding_does_not_cover_a_nested_scope(tmp_path, inner):
    assert len(findings_of(tmp_path, "class C:\n    delta = 1\n" + inner)) == 1


def test_executor_3g_an_enclosing_functions_binding_covers_a_method(tmp_path):
    source = (
        "def outer():\n    delta = 1\n    class C:\n        def m(self):\n            delta.core\n"
    )
    assert findings_of(tmp_path, source) == []


@pytest.mark.parametrize(
    "source",
    [
        "def f():\n    global delta\n    delta = 1\n\ndef g():\n    delta.core\n",
        "[delta.x for delta in range(1)]\n",
        "def f():\n    [(delta := 1) for _ in range(1)]\n    delta.core\n",
        "match 1:\n    case delta:\n        delta.core\n",
    ],
    ids=["global", "comprehension_target", "walrus", "match"],
)
def test_verifier_follows_pythons_other_binding_rules(tmp_path, source):
    assert findings_of(tmp_path, source) == []


def test_verifier_reports_an_unparseable_file(tmp_path):
    found = findings_of(tmp_path, "def (:\n")
    assert found[0].startswith("modules/m.py: unparseable (")


# --- 4: the carve ---------------------------------------------------------------------------------


@pytest.fixture
def carved(tmp_path):
    """A build with untracked residue, carved into its own ignored `data/` directory."""
    build = make_build(tmp_path)
    write(build, "residue.txt", "untracked\n")
    write(build, "data/nested/x.py", "untracked\n")
    dest = build / "data" / "de-99"
    result = carve(build, dest)
    assert_carved(result)
    return build, dest, result


def test_executor_4a_only_tracked_files_and_env_travel(carved):
    build, dest, result = carved
    moved = {
        rel.replace("src/delta/", "src/app/") for rel in build_files(build)
    }

    assert files_of(dest) == moved | {".env"}
    assert detail(result, "carve:rewrite_env") == f"HOST_PROJECT_ROOT repointed to {dest}"
    assert (dest / ".env").read_text(encoding="utf-8") == (
        f"HOST_PROJECT_ROOT={dest}\nLANGCHAIN_PROJECT=b-1\n"
    )


def test_executor_4b_a_module_with_both_packages_is_refused(tmp_path):
    build = make_build(tmp_path)
    dest = tmp_path / "de-99"
    promote_build.promote(build, dest, stop_after="carve:copy_tree")
    write(dest, "modules/orchestrator/src/app/keep.py", "k = 1\n")
    before = tree_of(dest)

    result = promote_build.promote(
        build, dest, resume_from="carve:move_packages", stop_after="carve:move_packages"
    )

    assert result.status_of("carve:move_packages") == FAIL
    assert str(dest / "modules/orchestrator/src/app") in detail(result, "carve:move_packages")
    assert tree_of(dest) == before


def test_executor_4c_modules_and_scripts_are_rewritten(carved):
    _, dest, _ = carved
    core = dest / "modules/core/src/app/core/__init__.py"

    assert core.read_text(encoding="utf-8") == "from app.orchestrator import x\n"
    assert (dest / "scripts/run.py").read_text(encoding="utf-8") == "import app.core\n"
    assert (dest / "CLAUDE.md").read_text(encoding="utf-8") == "Run `import app.core`.\n"
    assert not (dest / "modules/core/src/delta").exists()


@pytest.mark.parametrize("rel", ["scaffold/t.py", "blueprints/b.md", ".ai/_directives/d.md"])
def test_executor_4d_the_scaffold_blueprints_and_ai_keep_delta(carved, rel):
    _, dest, _ = carved
    assert "delta.core" in (dest / rel).read_text(encoding="utf-8")


def test_executor_4e_pyproject_compose_and_gitignore_are_rewritten(carved):
    build, dest, _ = carved

    assert (dest / "pyproject.toml").read_text(encoding="utf-8") == (
        '[tool.poetry]\nname = "de-99"\n'
        'packages = [{include = "app", from = "modules/core/src"}]\n'
    )
    for module in ("core", "orchestrator"):
        assert (dest / f"modules/{module}/pyproject.toml").read_text(encoding="utf-8") == (
            f'name = "delta-{module}"\npackages = [{{include = "app", from = "src"}}]\n'
        )
    assert (dest / "docker-compose.yml").read_text(encoding="utf-8") == (
        'name: "de-99"\nservices:\n  delta:\n    volumes:\n'
        f"      - {dest}:/workspace\n"
        f"      - {dest}/data:/app/data\n" + _SOCKET
    )
    assert (dest / ".gitignore").read_text(encoding="utf-8") == ".env\ndata/\n"


def test_executor_4e_a_build_with_no_gitignore_gains_none(tmp_path):
    build = make_build(tmp_path)
    git(build, "rm", "-q", ".gitignore")
    git(build, "commit", "-m", "drop")
    dest = tmp_path / "de-99"

    assert_carved(carve(build, dest))

    assert not (dest / ".gitignore").exists()


def test_executor_4f_a_backslash_in_the_name_is_written_as_itself(tmp_path):
    build = make_build(tmp_path)
    dest = tmp_path / "de\\1-99"

    assert_carved(carve(build, dest))

    env = (dest / ".env").read_text(encoding="utf-8")
    assert env.splitlines()[0] == f"HOST_PROJECT_ROOT={dest}"
    compose = (dest / "docker-compose.yml").read_text(encoding="utf-8")
    assert compose.splitlines()[0] == 'name: "de\\1-99"'
    assert 'name = "de\\1-99"' in (dest / "pyproject.toml").read_text(encoding="utf-8")


def test_executor_4f_a_name_that_starts_with_a_digit_is_written_as_itself(tmp_path):
    dest = tmp_path / "9-lives"

    assert_carved(carve(make_build(tmp_path), dest))

    compose = (dest / "docker-compose.yml").read_text(encoding="utf-8")
    assert compose.splitlines()[0] == 'name: "9-lives"'
    assert 'name = "9-lives"' in (dest / "pyproject.toml").read_text(encoding="utf-8")


def test_executor_4f_an_undecodable_byte_is_kept_by_every_rewrite(tmp_path):
    build = make_build(tmp_path)
    for rel in ("README.md", "pyproject.toml", "docker-compose.yml", ".gitignore"):
        path = build / rel
        path.write_bytes(path.read_bytes() + b"# caf\xe9\n")
    commit_all(build)
    env = build / ".env"
    env.write_bytes(env.read_bytes() + b"NAME=caf\xe9\n")
    dest = tmp_path / "de-99"

    assert_carved(carve(build, dest))

    assert (dest / "README.md").read_bytes() == (
        b"See modules/core/src/app for the code.\n# caf\xe9\n"
    )
    assert b'name = "de-99"' in (dest / "pyproject.toml").read_bytes()
    assert (dest / "docker-compose.yml").read_bytes().startswith(b'name: "de-99"\n')
    assert (dest / ".gitignore").read_bytes() == b".env\ndata/\n# caf\xe9\n"
    for rel in ("pyproject.toml", "docker-compose.yml", ".env"):
        assert (dest / rel).read_bytes().endswith(b"caf\xe9\n"), rel
    assert promote_build._compose_name(dest) == "de-99"


def test_executor_4g_the_genesis_commit_is_the_only_commit_on_main(carved):
    _, dest, _ = carved

    assert git(dest, "log", "--all", "--format=%s").stdout == "feat: promote b-1 to de-99\n"
    assert git(dest, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == "main"
    assert git(dest, "status", "--porcelain").stdout == ""


def test_executor_4h_a_tracked_symlink_travels_as_a_symlink(tmp_path):
    outside = write(tmp_path, "outside.txt", "outside\n")
    build = make_build(tmp_path)
    links = {
        "rel-file": "README.md",
        "abs-file": str(build / "README.md"),
        "rel-dir": "modules",
        "abs-dir": str(build / "scripts"),
        "out": str(outside),
    }
    for name, target in links.items():
        os.symlink(target, build / name)
    commit_all(build)
    dest = tmp_path / "de-99"

    assert_carved(carve(build, dest))

    for name, target in links.items():
        assert (dest / name).is_symlink(), name
        assert os.readlink(dest / name) == target
        assert git(dest, "ls-files", "-s", "--", name).stdout.startswith("120000 ")


def test_executor_4i_a_py_link_to_outside_is_never_written_through(tmp_path):
    outside = write(tmp_path, "outside.py", "import delta.core\n")
    build = make_build(tmp_path)
    os.symlink(outside, build / "scripts" / "link.py")
    commit_all(build)

    assert_carved(carve(build, tmp_path / "de-99"))

    assert outside.read_text(encoding="utf-8") == "import delta.core\n"


def test_executor_4j_the_factory_mount_gains_no_second(tmp_path):
    mount = "      - ${HOST_PROJECT_ROOT}/data:/app/data\n"
    build = make_build(
        tmp_path,
        extra={"docker-compose.yml": compose_text("b-1", ".").replace(_SOCKET, mount + _SOCKET)},
    )
    dest = tmp_path / "de-99"

    assert_carved(carve(build, dest))

    assert (dest / "docker-compose.yml").read_text(encoding="utf-8").count(":/app/data") == 1


@pytest.mark.parametrize("name", ["src", "app", "core"])
def test_executor_4k_only_a_whole_name_value_is_rewritten(tmp_path, name):
    root_text = (
        f'name = "{name}"\npackages = [\n'
        '  {include = "app", from = "modules/core/src"},\n  {include = "x", from = "src"},\n]\n'
    )
    module_text = 'name = "delta-core"\nfrom = "src"\n'
    build = make_build(
        tmp_path,
        name,
        extra={"pyproject.toml": root_text, "modules/core/pyproject.toml": module_text},
    )
    dest = tmp_path / "de-99"

    assert_carved(carve(build, dest))

    assert (dest / "pyproject.toml").read_text(encoding="utf-8") == root_text.replace(
        f'name = "{name}"', 'name = "de-99"'
    )
    assert (dest / "modules/core/pyproject.toml").read_text(encoding="utf-8") == module_text


@pytest.mark.parametrize("dangling", [False, True], ids=["present", "dangling"])
def test_executor_4l_a_symlinked_env_is_skipped(tmp_path, dangling):
    build = make_build(tmp_path)
    target = tmp_path / "shared.env"
    if not dangling:
        target.write_text("HOST_PROJECT_ROOT=/old-root-a\n", encoding="utf-8")
    (build / ".env").unlink()
    os.symlink(target, build / ".env")
    dest = tmp_path / "de-99"

    result = carve(build, dest)

    assert_carved(result)
    assert detail(result, "carve:rewrite_env") == (
        ".env is a symlink — skipped, nothing written through it"
    )
    assert (dest / ".env").is_symlink()
    if dangling:
        assert not target.exists()
    else:
        assert target.read_text(encoding="utf-8") == "HOST_PROJECT_ROOT=/old-root-a\n"


def test_executor_4m_an_env_without_the_key_is_left_alone(tmp_path):
    build = make_build(tmp_path)
    write(build, ".env", "LANGCHAIN_PROJECT=keep\n")
    dest = tmp_path / "de-99"

    result = carve(build, dest)

    assert_carved(result)
    assert detail(result, "carve:rewrite_env") == (
        "no HOST_PROJECT_ROOT line in .env — nothing repointed"
    )
    assert (dest / ".env").read_text(encoding="utf-8") == "LANGCHAIN_PROJECT=keep\n"


def test_executor_4m_with_no_env_none_is_made(tmp_path):
    build = make_build(tmp_path)
    (build / ".env").unlink()
    dest = tmp_path / "de-99"

    result = carve(build, dest)

    assert_carved(result)
    assert detail(result, "carve:rewrite_env") == "no .env — nothing repointed"
    assert not os.path.lexists(dest / ".env")


def test_executor_4n_any_name_line_is_written_over(tmp_path):
    build = make_build(
        tmp_path, extra={"docker-compose.yml": compose_text("other-stack", ".")}
    )
    dest = tmp_path / "de-99"

    assert_carved(carve(build, dest))

    compose = (dest / "docker-compose.yml").read_text(encoding="utf-8")
    assert compose.splitlines()[0] == 'name: "de-99"'
    assert "other-stack" not in compose


# --- 5: run state ---------------------------------------------------------------------------------

_RUN_STATE = [
    ".ai/foreman_state.json",
    ".ai/RETROSPECTIVE.md",
    ".ai/milestones/M.md",
    ".ai/synthesis/INDEX.md",
    ".claude/run.jsonl",
]
_TRAVELS = [".ai/reports/gate.md", ".claude/settings.json", ".claude/log_event.py", "logs/x.jsonl"]


def test_executor_5_run_state_stays_behind(tmp_path):
    build = make_build(tmp_path, extra={rel: "x\n" for rel in _RUN_STATE + _TRAVELS})
    dest = tmp_path / "de-99"

    result = carve(build, dest)

    assert_carved(result)
    assert [rel for rel in _RUN_STATE if (dest / rel).exists()] == []
    assert [rel for rel in _TRAVELS if not (dest / rel).is_file()] == []
    assert detail(result, "carve:copy_tree").endswith("; 5 build run-state file(s) skipped")


def test_executor_5_an_uncommitted_deletion_is_skipped_and_not_counted(tmp_path):
    build = make_build(tmp_path)
    total = len(build_files(build))
    whole = carve(build, tmp_path / "de-98")
    (build / "blueprints/b.md").unlink()

    result = carve(build, tmp_path / "de-99")

    assert_carved(result)
    assert not (tmp_path / "de-99" / "blueprints/b.md").exists()
    assert detail(whole, "carve:copy_tree") == (
        f"{total} tracked files + .env; 0 build run-state file(s) skipped"
    )
    assert detail(result, "carve:copy_tree") == (
        f"{total - 1} tracked files + .env; 0 build run-state file(s) skipped"
    )


# --- 6: isolation and refusal ---------------------------------------------------------------------


def test_executor_6a_a_file_beside_the_source_never_travels(tmp_path):
    build = make_build(tmp_path / "home")
    write(tmp_path / "home", "planted.txt", "planted\n")
    dest = tmp_path / "out" / "de-99"
    dest.parent.mkdir()

    assert_carved(carve(build, dest))

    assert not (dest / "planted.txt").exists()
    assert not (dest.parent / "planted.txt").exists()


def test_executor_6b_an_existing_destination_is_refused(tmp_path):
    build = make_build(tmp_path)
    dest = tmp_path / "de-99"
    write(dest, "mine.txt", "mine\n")

    result = carve(build, dest)

    assert result.status_of("carve:check_destination") == FAIL
    assert tree_of(dest) == {"mine.txt": b"mine\n"}


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry_run"])
@pytest.mark.parametrize("relative", [False, True], ids=["absolute", "relative"])
def test_executor_6c_a_broken_symlink_destination_is_taken(
    tmp_path, monkeypatch, relative, dry_run
):
    build = make_build(tmp_path)
    missing = tmp_path / "missing"
    os.symlink(missing, tmp_path / "de-99")
    monkeypatch.chdir(tmp_path)

    result = carve(build, "de-99" if relative else tmp_path / "de-99", dry_run=dry_run)

    assert result.status_of("carve:check_destination") == FAIL
    assert (tmp_path / "de-99").is_symlink()
    assert not os.path.lexists(missing)


@pytest.fixture
def occupied(tmp_path):
    build = make_build(tmp_path)
    dest = tmp_path / "de-99"
    write(dest, "mine.txt", "mine\n")
    return build, dest


def test_executor_6d_a_resume_past_the_check_still_refuses(occupied):
    build, dest = occupied

    result = carve(build, dest, resume_from="carve:copy_tree")

    assert result.status_of("carve:copy_tree") == FAIL
    assert str(dest) in detail(result, "carve:copy_tree")
    assert tree_of(dest) == {"mine.txt": b"mine\n"}


def test_executor_6f_a_failed_copy_leaves_no_destination(tmp_path, monkeypatch):
    build = make_build(tmp_path)
    dest = tmp_path / "de-99"
    real = shutil.copyfile
    copied = []

    def failing(source, target):
        if copied:
            raise OSError("disk full")
        copied.append(real(source, target))

    monkeypatch.setattr(shutil, "copyfile", failing)
    result = carve(build, dest)

    assert copied and result.status_of("carve:copy_tree") == FAIL
    assert "disk full" in detail(result, "carve:copy_tree")
    assert not os.path.lexists(dest)

    monkeypatch.setattr(shutil, "copyfile", real)
    assert_carved(carve(build, dest, resume_from="carve:copy_tree"))


def test_executor_6g_a_source_that_is_no_repository_is_refused(tmp_path):
    build = tmp_path / "b-1"
    for rel, text in build_files(build).items():
        write(build, rel, text)

    result = carve(build, tmp_path / "de-99")

    assert result.status_of("carve:validate_source") == FAIL
    assert ".git" in detail(result, "carve:validate_source")
    assert "the carve copies tracked files" in detail(result, "carve:validate_source")


def test_executor_6h_a_dry_run_writes_nothing_and_still_reports(tmp_path):
    dest = tmp_path / "de-99"
    (tmp_path / "b-1").mkdir()

    result = promote_build.promote(tmp_path / "b-1", dest, dry_run=True)

    assert result.status_of("carve:validate_source") == FAIL
    assert not os.path.lexists(dest)


def test_executor_6h_a_dry_run_of_a_good_source_only_plans(tmp_path):
    build = make_build(tmp_path)

    result = promote_build.promote(build, tmp_path / "de-99", dry_run=True)

    assert [s.status for s in result.steps] == [PASS, PASS] + [PLANNED] * 16
    assert not os.path.lexists(tmp_path / "de-99")


@pytest.mark.parametrize("missing, present", [("core", "orchestrator"), ("orchestrator", "core")])
def test_executor_6i_a_missing_package_is_named(tmp_path, missing, present):
    build = make_build(tmp_path)
    git(build, "rm", "-rq", f"modules/{missing}/src")
    git(build, "commit", "-m", "drop")

    result = carve(build, tmp_path / "de-99")

    said = detail(result, "carve:validate_source")
    assert result.status_of("carve:validate_source") == FAIL
    assert f"modules/{missing}/src/delta (or src/app)" in said
    assert f"modules/{present}/src" not in said


def test_executor_6i_no_modules_names_every_one(tmp_path):
    build = make_build(tmp_path)
    git(build, "rm", "-rq", "modules")
    git(build, "commit", "-m", "drop")

    said = detail(carve(build, tmp_path / "de-99"), "carve:validate_source")

    for module in ("core", "orchestrator"):
        assert f"modules/{module}/src/delta (or src/app)" in said


# --- 7, 8 -----------------------------------------------------------------------------------------


def test_executor_7_a_native_build_passes_through(tmp_path):
    build = init_repo(tmp_path / "b-1")
    files = {
        "docker-compose.yml": compose_text("b-1", "."),
        "pyproject.toml": 'name = "b-1"\n',
        "modules/core/src/app/core/__init__.py": "",
        "modules/orchestrator/src/app/orchestrator/__init__.py": "",
        "scripts/run.py": 'run_in_container("delta", "pytest")\n',
        "scripts/notes.md": "delta.core\n",
    }
    for rel, text in files.items():
        write(build, rel, text)
    commit_all(build)
    dest = tmp_path / "de-99"

    result = carve(build, dest)

    assert_carved(result)
    assert detail(result, "carve:move_packages") == "native build — nothing moved"
    assert detail(result, "carve:rename_namespace") == "native build — nothing renamed"
    for rel in ("scripts/run.py", "scripts/notes.md", "modules/core/src/app/core/__init__.py"):
        assert (dest / rel).read_text(encoding="utf-8") == files[rel]


@pytest.mark.parametrize(
    "layout, native",
    [(("app", "app"), True), (("app", "delta"), False), (("delta", "app"), False)],
)
def test_is_app_native_needs_every_module(tmp_path, layout, native):
    for module, package in zip(("core", "orchestrator"), layout):
        (tmp_path / "modules" / module / "src" / package).mkdir(parents=True)
    assert promote_build.is_app_native(tmp_path) is native


def test_executor_8_the_step_names_without_a_parent(tmp_path):
    names = [step.name for step in promote_build.build_steps(tmp_path, tmp_path / "d")]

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


# --- 9: the host environment ----------------------------------------------------------------------

_HOST_STEPS = ["wire:host_poetry_install", "wire:verify_host_import"]


@pytest.fixture
def activated(tmp_path, monkeypatch):
    venv = tmp_path / "venv"
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setenv("POETRY_ACTIVE", "1")
    monkeypatch.setenv("PATH", os.pathsep.join([str(venv / "bin"), "/usr/bin", "/bin"]))
    monkeypatch.setenv("KEPT_VARIABLE", "kept")
    return venv


def host_env_of(tmp_path, monkeypatch, name) -> dict:
    boundary = Boundary(monkeypatch)
    step_of(tmp_path, name).run()
    assert len(boundary.calls) == 1
    return boundary.calls[0][1].get("env")


@pytest.mark.parametrize("name", _HOST_STEPS)
def test_executor_9a_the_step_receives_an_environment(tmp_path, monkeypatch, activated, name):
    assert host_env_of(tmp_path, monkeypatch, name) is not None


@pytest.mark.parametrize("name", _HOST_STEPS)
def test_executor_9b_the_virtualenv_is_gone(tmp_path, monkeypatch, activated, name):
    env = host_env_of(tmp_path, monkeypatch, name)

    assert "VIRTUAL_ENV" not in env and "POETRY_ACTIVE" not in env
    assert env["PATH"] == os.pathsep.join(["/usr/bin", "/bin"])


@pytest.mark.parametrize("name", _HOST_STEPS)
def test_executor_9c_every_other_variable_is_kept(tmp_path, monkeypatch, activated, name):
    expected = {
        k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "POETRY_ACTIVE", "PATH")
    }
    env = host_env_of(tmp_path, monkeypatch, name)

    assert {k: v for k, v in env.items() if k != "PATH"} == expected


@pytest.mark.parametrize("spelled", ["{venv}/bin/", "{venv}/./bin"])
def test_executor_9d_the_venv_bin_goes_however_it_is_spelled(monkeypatch, activated, spelled):
    entry = spelled.format(venv=activated)
    monkeypatch.setenv("PATH", os.pathsep.join([entry, f"{activated}/binaries"]))

    assert promote_build._host_env()["PATH"] == f"{activated}/binaries"


def test_executor_9d_without_a_virtualenv_path_is_untouched(monkeypatch):
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.setenv("PATH", "/a:/b/")

    assert promote_build._host_env()["PATH"] == "/a:/b/"


# --- 10: the compose environment ------------------------------------------------------------------

_COMPOSE_ARGV = {
    "wire:docker_rebuild": [
        ["docker", "compose", "down"],
        ["docker", "compose", "up", "-d", "--build"],
    ],
    "wire:container_poetry_core": [
        ["docker", "compose", "exec", "-T", "delta", "bash", "-c",
         "cd /app/modules/core && poetry install --no-interaction"]
    ],
    "wire:container_poetry_orchestrator": [
        ["docker", "compose", "exec", "-T", "delta", "bash", "-c",
         "cd /app/modules/orchestrator && poetry install --no-interaction"]
    ],
    "wire:verify_container_import": [
        ["docker", "compose", "exec", "-T", "delta", "python3", "-c",
         "import app.core; import app.orchestrator; print('OK')"]
    ],
}  # fmt: skip


def compose_calls(monkeypatch, dest, name) -> list:
    monkeypatch.setenv("HOST_PROJECT_ROOT", "/decoy-root")
    boundary = Boundary(monkeypatch)
    step_of(dest, name).run()
    assert boundary.compose()
    return boundary.compose()


@pytest.mark.parametrize("name", _COMPOSE_ARGV)
def test_executor_10a_each_call_receives_an_environment(tmp_path, monkeypatch, name):
    for _, kwargs in compose_calls(monkeypatch, tmp_path, name):
        assert kwargs.get("env") is not None


@pytest.mark.parametrize("name", _COMPOSE_ARGV)
def test_executor_10b_the_root_is_the_destination(tmp_path, monkeypatch, name):
    for _, kwargs in compose_calls(monkeypatch, tmp_path, name):
        assert kwargs["env"]["HOST_PROJECT_ROOT"] == str(tmp_path.resolve())


@pytest.mark.parametrize("name", _COMPOSE_ARGV)
def test_executor_10c_the_root_is_the_real_path(tmp_path, monkeypatch, name):
    (tmp_path / "real" / "de-99").mkdir(parents=True)
    os.symlink(tmp_path / "real", tmp_path / "link")

    for _, kwargs in compose_calls(monkeypatch, tmp_path / "link" / "de-99", name):
        assert kwargs["env"]["HOST_PROJECT_ROOT"] == str((tmp_path / "real").resolve() / "de-99")


@pytest.mark.parametrize("name", _COMPOSE_ARGV)
def test_executor_10e_the_argv(tmp_path, monkeypatch, name):
    assert [cmd for cmd, _ in compose_calls(monkeypatch, tmp_path, name)] == _COMPOSE_ARGV[name]


@pytest.mark.parametrize("name", _COMPOSE_ARGV)
def test_executor_10g_each_call_runs_in_the_destination(tmp_path, monkeypatch, name):
    for _, kwargs in compose_calls(monkeypatch, tmp_path / "de-99", name):
        assert kwargs["cwd"] == tmp_path / "de-99"


def test_docker_rebuild_raises_when_the_container_is_not_up(tmp_path, monkeypatch):
    Boundary(monkeypatch)
    monkeypatch.setattr(promote_build, "poll_container_up", lambda dest: False)

    with pytest.raises(RuntimeError):
        promote_build.docker_rebuild(tmp_path)


# --- 11: the container poll -----------------------------------------------------------------------


class Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(promote_build, "time", fake)
    return fake


def answers(monkeypatch, *replies) -> Boundary:
    """Each probe takes the next reply; the last one repeats."""
    queue = list(replies)
    return Boundary(monkeypatch, lambda cmd, kwargs: queue.pop(0) if len(queue) > 1 else queue[0])


def test_executor_11a_a_probe_that_never_returns_ends_the_poll(tmp_path, monkeypatch, clock):
    def hang(cmd, kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    boundary = Boundary(monkeypatch, hang)

    assert promote_build.poll_container_up(tmp_path) is False
    assert len(boundary.calls) == 1


def test_executor_11b_each_probe_gets_what_is_left(tmp_path, monkeypatch, clock):
    started = clock.now

    def slow(cmd, kwargs):
        left = 120 - (clock.now - started)
        assert kwargs["timeout"] == pytest.approx(left)
        clock.now += 10
        return (0, "Exited (1)", "")

    boundary = Boundary(monkeypatch, slow)

    assert promote_build.poll_container_up(tmp_path) is False
    timeouts = [kwargs["timeout"] for _, kwargs in boundary.calls]
    assert timeouts[:3] == [120, 108, 96]


def test_executor_11c_the_probe_has_closed_stdin_and_the_destination(tmp_path, monkeypatch, clock):
    monkeypatch.setenv("HOST_PROJECT_ROOT", "/decoy-root")
    boundary = answers(monkeypatch, (0, "Up 1 second", ""))

    assert promote_build.poll_container_up(tmp_path) is True
    kwargs = boundary.calls[0][1]
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["env"]["HOST_PROJECT_ROOT"] == str(tmp_path.resolve())
    assert kwargs["cwd"] == tmp_path


def test_executor_11d_the_argv_holds_the_unquoted_name(tmp_path, monkeypatch, clock):
    write(tmp_path, "docker-compose.yml", 'name: "de-99"\n')
    boundary = answers(monkeypatch, (0, "Up 1 second", ""))

    assert promote_build.poll_container_up(tmp_path) is True
    assert boundary.calls[0][0] == [
        "docker", "ps",
        "--filter", "label=com.docker.compose.project=de-99",
        "--filter", "label=com.docker.compose.service=delta",
        "--format", "{{.Status}}",
    ]  # fmt: skip


def test_executor_11e_a_failed_probe_is_followed_by_another(tmp_path, monkeypatch, clock):
    boundary = answers(monkeypatch, (1, "", "daemon busy"), (0, "Up 1 second", ""))

    assert promote_build.poll_container_up(tmp_path) is True
    assert len(boundary.calls) == 2


def test_executor_11f_a_failed_probe_printing_up_is_not_up(tmp_path, monkeypatch, clock):
    boundary = answers(monkeypatch, (1, "Up 1 second", ""))

    assert promote_build.poll_container_up(tmp_path, timeout=10) is False
    assert len(boundary.calls) >= 2


def test_executor_11g_only_the_destinations_own_service_counts(tmp_path, monkeypatch, clock):
    write(tmp_path, "docker-compose.yml", "name: de-99\n")
    containers = [("xde-99-delta-1", "xde-99", "delta"), ("de-99-db-1", "de-99", "db")]

    def daemon(cmd, kwargs):
        filters = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--filter"]

        def keeps(container, given):
            name, project, service = container
            key, _, value = given.partition("=")
            if key == "name":
                return value in name
            label, _, wanted = value.partition("=")
            labels = {
                "com.docker.compose.project": project,
                "com.docker.compose.service": service,
            }
            return labels.get(label) == wanted

        rows = [c for c in containers if all(keeps(c, f) for f in filters)]
        return (0, "".join("Up 2 hours\n" for _ in rows), "")

    Boundary(monkeypatch, daemon)

    assert promote_build.poll_container_up(tmp_path, timeout=10) is False


# --- 12: the seal ---------------------------------------------------------------------------------


@pytest.fixture
def sealed(tmp_path):
    return init_repo(tmp_path / "de-99")


def seal(dest: Path) -> str:
    return step_of(dest, "seal:commit_lockfiles").run()


def commits(dest: Path) -> list[str]:
    return git(dest, "log", "--format=%s").stdout.splitlines()


def committed_files(dest: Path) -> list[str]:
    return git(dest, "show", "--name-only", "--format=", "HEAD").stdout.split()


def test_executor_12a_no_lockfile_commits_nothing(sealed):
    assert seal(sealed) == "no lockfiles present — nothing to commit"
    assert len(commits(sealed)) == 1


def test_executor_12b_one_lockfile_is_committed_alone(sealed):
    write(sealed, "modules/core/poetry.lock", "lock\n")
    write(sealed, "staged.txt", "other\n")
    git(sealed, "add", "staged.txt")

    assert seal(sealed) == "committed 1: modules/core/poetry.lock"
    assert commits(sealed)[0] == "chore: add poetry.lock files from promotion"
    assert committed_files(sealed) == ["modules/core/poetry.lock"]


def test_executor_12c_a_rerun_changes_nothing(sealed):
    write(sealed, "modules/core/poetry.lock", "lock\n")
    seal(sealed)

    assert seal(sealed) == "lockfiles already committed — no change"
    assert len(commits(sealed)) == 2


def test_executor_12d_two_lockfiles(sealed):
    write(sealed, "poetry.lock", "root\n")
    write(sealed, "modules/core/poetry.lock", "core\n")

    assert seal(sealed) == "committed 2: modules/core/poetry.lock, poetry.lock"


def test_executor_12e_an_ignored_lockfile_is_never_forced(sealed):
    write(sealed, ".gitignore", "*.lock\n")
    write(sealed, "poetry.lock", "root\n")

    with pytest.raises(RuntimeError, match="git add"):
        seal(sealed)
    assert len(commits(sealed)) == 1
    assert git(sealed, "diff", "--cached", "--name-only").stdout == ""


# --- 13: the destination --------------------------------------------------------------------------


@pytest.fixture
def handed(monkeypatch):
    """What `promote` hands `build_steps`; no step runs."""
    got = []
    monkeypatch.setattr(promote_build, "build_steps", lambda *args: got.append(args) or [])
    return got


def test_executor_13a_a_tilde_destination_is_expanded(tmp_path, monkeypatch, handed):
    monkeypatch.setenv("HOME", str(tmp_path))

    promote_build.promote(tmp_path / "b", "~/de-99")

    assert handed[0][1] == tmp_path / "de-99"


def test_executor_13b_a_relative_destination_is_made_absolute(tmp_path, monkeypatch, handed):
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")

    promote_build.promote(tmp_path / "b", "../out/./de-99")

    assert str(handed[0][1]) == str(tmp_path.resolve() / "out" / "de-99")


def test_executor_13c_the_command_expands_both(tmp_path, monkeypatch, handed, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))

    code = main(
        ["promote", "build", "--from", "~/b-1", "--to", "~/de-99",
         "--framework-root", str(tmp_path)]
    )  # fmt: skip

    assert code == 0
    source, dest, _ = handed[0]
    assert (source, dest) == (tmp_path.resolve() / "b-1", tmp_path / "de-99")


@pytest.mark.parametrize("argv", [["--to", "d"], ["--from", "b"]], ids=["no_from", "no_to"])
def test_executor_13c_a_missing_flag_exits_2(argv):
    with pytest.raises(SystemExit) as exit_info:
        parse_arguments(["promote", "build", *argv])
    assert exit_info.value.code == 2


def test_executor_13d_source_and_parent_resolve_against_the_cwd(tmp_path, monkeypatch, handed):
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")

    promote_build.promote("b", tmp_path / "de-99", parent=".")

    work = (tmp_path / "work").resolve()
    assert (handed[0][0], handed[0][2]) == (work / "b", work)


def test_executor_13e_an_absolute_destination_is_never_collapsed(tmp_path, handed):
    (tmp_path / "x").mkdir()
    (tmp_path / "elsewhere").mkdir()
    os.symlink(tmp_path / "elsewhere", tmp_path / "x" / "link")
    given = f"{tmp_path}/x/link/../de-99"

    promote_build.promote(tmp_path / "b", given)

    assert str(handed[0][1]) == given


@pytest.mark.parametrize("raw", ["rel/b", "../b"])
def test_executor_13f_a_value_with_a_separator_is_a_path(tmp_path, monkeypatch, handed, raw):
    root = tmp_path / "fw"
    (root / "data" / "rel" / "b").mkdir(parents=True)
    (tmp_path / "work" / "inner").mkdir(parents=True)
    monkeypatch.chdir(tmp_path / "work" / "inner")

    main(["promote", "build", "--from", raw, "--to", "d", "--framework-root", str(root)])

    assert handed[0][0] == Path.cwd().joinpath(raw).resolve()


def test_executor_13g_relative_links_are_resolved(tmp_path, monkeypatch, handed):
    (tmp_path / "data" / "b-7").mkdir(parents=True)
    (tmp_path / "fw").mkdir()
    os.symlink("b-7", tmp_path / "data" / "latest")
    os.symlink("fw", tmp_path / "plink")
    monkeypatch.chdir(tmp_path)

    promote_build.promote("data/latest", "de-99", parent="plink")

    real = tmp_path.resolve()
    assert (handed[0][0], handed[0][2]) == (real / "data" / "b-7", real / "fw")


@pytest.mark.parametrize("form", ["dotdot", "links"])
def test_executor_13h_absolute_source_and_parent_are_resolved(tmp_path, handed, form):
    (tmp_path / "b-7").mkdir()
    (tmp_path / "fw").mkdir()
    os.symlink(tmp_path / "b-7", tmp_path / "bl")
    os.symlink(tmp_path / "fw", tmp_path / "pl")
    source, parent = {
        "dotdot": (f"{tmp_path}/fw/../b-7", f"{tmp_path}/b-7/../fw"),
        "links": (f"{tmp_path}/bl", f"{tmp_path}/pl"),
    }[form]

    promote_build.promote(source, tmp_path / "de-99", parent=parent)

    real = tmp_path.resolve()
    assert (handed[0][0], handed[0][2]) == (real / "b-7", real / "fw")


# --- 14, 15: timeouts and failures ----------------------------------------------------------------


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
def test_executor_14a_poetry_and_exec_timeouts(tmp_path, monkeypatch, name):
    boundary = Boundary(monkeypatch)

    step_of(tmp_path, name).run()

    assert [kwargs["timeout"] for _, kwargs in boundary.calls] == [900]
    assert boundary.calls[0][1]["stdin"] is subprocess.DEVNULL  # 14(f)


def test_executor_14b_compose_timeouts(tmp_path, monkeypatch):
    boundary = Boundary(monkeypatch)

    step_of(tmp_path, "wire:docker_rebuild").run()

    assert [kwargs["timeout"] for _, kwargs in boundary.compose()] == [1800, 1800]
    for _, kwargs in boundary.calls:
        assert kwargs["stdin"] is subprocess.DEVNULL  # 14(f)


def test_executor_14d_a_carve_and_a_seal_run_git_alone(tmp_path, monkeypatch):
    build = make_build(tmp_path)
    dest = tmp_path / "de-99"
    calls = []

    def recording(cmd, *args, **kwargs):
        calls.append((cmd, kwargs))
        return _REAL_RUN(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording)
    assert_carved(carve(build, dest))
    write(dest, "modules/core/poetry.lock", "lock\n")
    result = promote_build.promote(build, dest, resume_from="seal")

    assert detail(result, "seal:commit_lockfiles") == "committed 1: modules/core/poetry.lock"
    assert {cmd[0] for cmd, _ in calls} == {"git"}
    assert {kwargs["timeout"] for _, kwargs in calls} == {120}
    assert all(kwargs["stdin"] is subprocess.DEVNULL for _, kwargs in calls)  # 14(f)


def test_executor_15_a_failed_subprocess_names_the_command(tmp_path, monkeypatch):
    Boundary(monkeypatch, lambda cmd, kwargs: (3, "noise", "  boom\n"))
    steps = [step_of(tmp_path, "wire:host_poetry_install")]

    result = run_steps(steps)

    assert result.status_of("wire:host_poetry_install") == FAIL
    assert result.steps[0].detail == "`poetry install --no-interaction` exited 3: boom"
    assert result.errors == [
        "wire:host_poetry_install: `poetry install --no-interaction` exited 3: boom"
    ]


def test_executor_15_a_blank_stderr_takes_the_tail_of_stdout(tmp_path, monkeypatch):
    out = "  " + "a" * 100 + "b" * 400 + "  \n"
    Boundary(monkeypatch, lambda cmd, kwargs: (3, out, " \n"))

    with pytest.raises(RuntimeError) as error:
        promote_build.host_poetry_install(tmp_path)

    assert str(error.value) == "`poetry install --no-interaction` exited 3: " + "b" * 400


# --- 16, 17: the text rewrites and the runner of subprocesses -------------------------------------


def test_executor_16a_rewrite_pyproject_text():
    text = 'name = "b-1"\nname = "delta-core"\n{include = "delta"}\ndelta\n'

    assert promote_build.rewrite_pyproject_text(text, "b-1", "de-99") == (
        'name = "de-99"\nname = "delta-core"\n{include = "app"}\ndelta\n'
    )


def test_rewrite_pyproject_text_fills_the_placeholder():
    text = 'name = "{{PROJECT_NAME}}"\n'
    assert promote_build.rewrite_pyproject_text(text, "b-1", "de-99") == 'name = "de-99"\n'


def test_executor_16a_rename_targets_are_sorted(tmp_path, monkeypatch):
    for rel in ("modules/b.py", "modules/a/z.md", "modules/a.py", "modules/c.txt",
                "scripts/s.py", "docs/d.py", "README.md", "CLAUDE.md"):  # fmt: skip
        write(tmp_path, rel, "")
    real = os.walk
    monkeypatch.setattr(
        os,
        "walk",
        lambda top: [(p, d, sorted(f, reverse=True)) for p, d, f in reversed(list(real(top)))],
    )

    got = [p.relative_to(tmp_path).as_posix() for p in promote_build.iter_rename_targets(tmp_path)]

    assert got == [
        "modules/a/z.md",
        "modules/a.py",
        "modules/b.py",
        "scripts/s.py",
        "CLAUDE.md",
        "README.md",
    ]


def test_executor_16a_rewrite_compose_text():
    text = "name: b-1\nservices:\n        - /var/run/docker.sock:/var/run/docker.sock\n"

    out, notes = promote_build.rewrite_compose_text(text, "/old-root-a", "/new/de-99")

    assert out == (
        'name: "de-99"\nservices:\n        - /new/de-99/data:/app/data\n'
        "        - /var/run/docker.sock:/var/run/docker.sock\n"
    )
    assert len(notes) == 1 and "/new/de-99/data:/app/data" in notes[0]


def test_rewrite_compose_text_takes_a_name_and_adds_none():
    out, _ = promote_build.rewrite_compose_text("name: a\n", "/s", "/d/e", name="given")
    assert out == 'name: "given"\n'
    out, notes = promote_build.rewrite_compose_text("services:\n", "/s", "/d/e")
    assert out == "services:\n"
    assert len(notes) == 1 and notes[0].startswith("WARNING")


def test_rewrite_compose_text_leaves_an_indented_name():
    text = "volumes:\n  v:\n    name: shared\n  - x:/app/data\n"
    assert promote_build.rewrite_compose_text(text, "/s", "/d/e")[0] == text


def test_executor_16a_rewrite_gitignore_text():
    text = "a\npoetry.lock\n**/poetry.lock\nb\n"
    assert promote_build.rewrite_gitignore_text(text) == "a\n**/poetry.lock\nb\n"


@pytest.mark.parametrize(
    "rel, expected",
    [
        ("modules/x/a.py", True),
        ("scripts/b.md", True),
        ("README.md", True),
        ("docs/a.py", False),
        ("modules/x/a.txt", False),
        ("x/README.md", False),
    ],
)
def test_executor_16a_is_rename_target(rel, expected):
    assert promote_build.is_rename_target(rel) is expected
    assert promote_build.is_rename_target(Path(rel)) is expected


def test_executor_16b_the_sweep_by_path(tmp_path):
    for rel in ("modules/listed.py", "modules/unlisted.py", "docs/outside.py"):
        write(tmp_path, rel, "import delta.core\n")
    toml = "modules/core/pyproject.toml"
    write(tmp_path, toml, 'packages = [{include = "app", from = "src"}]\n')
    paths = ["modules/listed.py", "docs/outside.py", "modules/gone.py", toml]

    listed = promote_build.verify_namespace(tmp_path, paths)
    swept = promote_build.verify_namespace(tmp_path)

    assert [f.split(":")[0] for f in listed] == ["modules/listed.py"]
    assert [f.split(":")[0] for f in swept] == ["modules/listed.py", "modules/unlisted.py"]


@pytest.mark.parametrize("paths", [None, ["modules/a.py"]], ids=["walk", "listed"])
def test_executor_16b_a_symlinked_directory_is_not_read(tmp_path, paths):
    write(tmp_path, "elsewhere/a.py", "import delta.core\n")
    (tmp_path / "root").mkdir()
    os.symlink(tmp_path / "elsewhere", tmp_path / "root" / "modules")

    assert promote_build.verify_namespace(tmp_path / "root", paths) == []


def test_executor_16c_the_step_shows_the_first_eight(tmp_path):
    write(tmp_path, "scripts/bad.py", "".join(f"p{i} = delta.thing\n" for i in range(12)))

    result = run_steps([step_of(tmp_path, "carve:verify_namespace")])

    said = result.steps[0].detail
    assert "12 namespace finding(s)" in said
    assert [i for i in range(1, 13) if f"scripts/bad.py:{i}: " in said] == list(range(1, 9))


def test_executor_17a_run_returns_the_stripped_stdout():
    assert promote_build.run(["printf", "  out  "], timeout=5) == "out"


@pytest.mark.parametrize("args", [(), (5,)], ids=["none", "positional"])
def test_executor_17b_run_needs_a_keyword_timeout(args):
    with pytest.raises(TypeError):
        promote_build.run(["true"], *args)


def test_executor_17c_a_shell_string_is_named_whole():
    assert promote_build.run("printf hi | cat", timeout=5, shell=True) == "hi"
    with pytest.raises(RuntimeError, match=r"`echo no >&2; exit 4 \| cat; false` exited 1"):
        promote_build.run("echo no >&2; exit 4 | cat; false", timeout=5, shell=True)


def test_executor_17d_a_string_never_reaches_a_shell(tmp_path):
    with pytest.raises(FileNotFoundError):
        promote_build.run(f"echo x > {tmp_path}/planted", timeout=5)
    assert not (tmp_path / "planted").exists()


# --- 18 to 22 -------------------------------------------------------------------------------------


def test_executor_18a_no_compose_file(tmp_path):
    with pytest.raises(FileNotFoundError, match="docker-compose.yml"):
        step_of(tmp_path, "carve:rewrite_compose").run()


def test_executor_18b_a_symlinked_compose_file_is_skipped(tmp_path):
    target = write(tmp_path, "shared.yml", "name: shared\n")
    dest = tmp_path / "de-99"
    dest.mkdir()
    os.symlink(target, dest / "docker-compose.yml")

    said = step_of(dest, "carve:rewrite_compose").run()

    assert "symlink" in said and "docker-compose.yml" in said
    assert target.read_text(encoding="utf-8") == "name: shared\n"


def probed_project(tmp_path, monkeypatch, files: dict) -> str:
    for name, text in files.items():
        write(tmp_path / "de-dir", name, text)
    (tmp_path / "de-dir").mkdir(exist_ok=True)
    boundary = Boundary(monkeypatch)
    assert promote_build.poll_container_up(tmp_path / "de-dir")
    prefix = "label=com.docker.compose.project="
    return next(a for a in boundary.calls[0][0] if a.startswith(prefix)).removeprefix(prefix)


@pytest.mark.parametrize(
    "files, expected",
    [
        ({"docker-compose.yml": "services:\n", "compose.yaml": "name: de-99\n"}, "de-99"),
        ({"docker-compose.yml": "name:\n", "compose.yml": "name: 'de-98'\n"}, "de-98"),
        ({"docker-compose.yml": "name: de-97  # the stack\n"}, "de-97"),
        ({"docker-compose.yml": 'name: "de 96 # kept"\n'}, "de 96 # kept"),
        ({"docker-compose.yml": "services:\n"}, "de-dir"),
    ],
    ids=["a", "b", "c", "d", "e"],
)
def test_executor_19_the_compose_name(tmp_path, monkeypatch, files, expected):
    assert probed_project(tmp_path, monkeypatch, files) == expected


@pytest.mark.parametrize("absent", [0, 1, 2, 3])
def test_executor_19f_the_first_compose_file_wins(tmp_path, monkeypatch, absent):
    order = ["docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"]
    files = {name: f"name: from-{i}\n" for i, name in enumerate(order) if i >= absent}

    assert probed_project(tmp_path, monkeypatch, files) == f"from-{absent}"


def test_executor_20_a_name_followed_by_blanks():
    text = 'name = "b-1-extra"\nother = "b-1"\n[x]\n  name = "b-1"  \n'

    assert promote_build.rewrite_pyproject_text(text, "b-1", "de-99") == (
        'name = "b-1-extra"\nother = "b-1"\n[x]\n  name = "de-99"\n'
    )


def test_executor_21_only_permission_bits_travel(tmp_path):
    build = make_build(tmp_path, extra={"tool.sh": "#!/bin/sh\n"})
    os.chmod(build / "tool.sh", 0o4755)
    assert stat.S_IMODE((build / "tool.sh").stat().st_mode) == 0o4755
    dest = tmp_path / "de-99"

    assert_carved(carve(build, dest))

    assert stat.S_IMODE((dest / "tool.sh").stat().st_mode) == 0o755


def test_executor_22_the_satellite_name_is_never_read(tmp_path):
    build = make_build(
        tmp_path, extra={"hard-assets.toml": '[satellite]\nname = "branded-x"\n'}
    )
    dest = tmp_path / "de-99"

    assert_carved(carve(build, dest))

    pyproject = (dest / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "de-99"' in pyproject.splitlines()
    assert "branded-x" not in pyproject
    assert "branded-x" not in (dest / "docker-compose.yml").read_text(encoding="utf-8")


def test_references_is_imported_by_the_step_that_needs_it_alone():
    tree = ast.parse(Path(promote_build.__file__).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            assert "references" not in f"{node.module} {[a.name for a in node.names]}"
        elif isinstance(node, ast.Import):
            assert not any("references" in alias.name for alias in node.names)
