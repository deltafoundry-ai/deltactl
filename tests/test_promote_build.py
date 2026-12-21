"""§7.1 [Executor] 2–20: the rename engine, the verifier, the text rewrites, the subprocess helpers,
the carve, the wire and the seal. No test reaches `docker` or `poetry`: a stub `subprocess.run` raises
on any boundary a test has not faked, and passes `git` through to the real binary.
"""

import os
import subprocess
from pathlib import Path

import pytest

from delta_console import promote_build as pb
from delta_console.promote_build import (
    MODULES,
    PYPROJECT_PATHS,
    apply_namespace_rename,
    build_steps,
    is_app_native,
    is_build_run_state,
    is_rename_target,
    iter_rename_targets,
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

CHECK = "import app.core; import app.orchestrator; print('OK')"


# ---- fixtures -----------------------------------------------------------------------------------


class Boundary:
    """Records every subprocess; passes `git` through, and answers anything else only if told how."""

    def __init__(self, real):
        self.real = real
        self.calls = []
        self.handler = None

    def __call__(self, argv, *args, **kwargs):
        self.calls.append((argv, kwargs))
        if isinstance(argv, list) and argv[0] == "git" and self.handler is None:
            return self.real(argv, *args, **kwargs)
        if self.handler is None:
            raise AssertionError(f"a test reached a boundary it did not fake: {argv}")
        result = self.handler(argv, kwargs)
        if result == "real":
            return self.real(argv, *args, **kwargs)
        return result

    def of(self, first):
        return [(a, k) for a, k in self.calls if isinstance(a, list) and a[0] == first]


@pytest.fixture(autouse=True)
def boundary(monkeypatch):
    fake = Boundary(subprocess.run)
    monkeypatch.setattr(subprocess, "run", fake)
    return fake


@pytest.fixture(autouse=True)
def identity(monkeypatch):
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "test@example.com")


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(pb.time, "sleep", lambda s: None)


def done(argv, stdout="", stderr="", code=0):
    return subprocess.CompletedProcess(argv, code, stdout, stderr)


def write(path: Path, text: str = "", mode=None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mode is not None:
        path.chmod(mode)
    return path


COMPOSE = """name: {name}
services:
  delta:
    volumes:
      - {source}/modules:/app/modules
      - /var/run/docker.sock:/var/run/docker.sock
"""


def make_build(root: Path, *, native=False, name=None, files=None, env=True, track_env=False):
    """A synthetic build repo: tracked files, untracked residue, a nested `data/` target."""
    root.mkdir(parents=True, exist_ok=True)
    pkg = "app" if native else "delta"
    ns = "app" if native else "delta"
    tree = {
        "pyproject.toml": (
            f'[tool.poetry]\nname = "{name or root.name}"\npackages = [{{include = "{pkg}", from = "src"}}]\n'
        ),
        "modules/core/pyproject.toml": '[tool.poetry]\nname = "core"\n',
        "modules/orchestrator/pyproject.toml": '[tool.poetry]\nname = "orchestrator"\n',
        f"modules/core/src/{pkg}/core/__init__.py": f'from {ns}.core import util\n__all__ = ["util"]\n',
        f"modules/orchestrator/src/{pkg}/orchestrator/__init__.py": f"import {ns}.core\n",
        "scripts/run.py": f'import {ns}.core\nrun_in_container("delta", "pytest")\n',
        "docker-compose.yml": COMPOSE.format(name=name or root.name, source=root),
        ".gitignore": "poetry.lock\n__pycache__\n.env\n",
        "scaffold/s.py": "import delta.core\n",
        "blueprints/b.md": "delta.core stays\n",
        ".ai/note.md": "delta.core stays\n",
        ".ai/foreman_state.json": "{}\n",
        ".ai/RETROSPECTIVE.md": "retro\n",
        ".ai/milestones/MILESTONE_1.md": "m\n",
        ".ai/synthesis/INDEX.md": "s\n",
        ".ai/reports/gate.md": "report\n",
        ".claude/run.jsonl": "{}\n",
        ".claude/settings.json": "{}\n",
        ".claude/log_event.py": "# hook\n",
        "docs/data.jsonl": "{}\n",
        "README.md": f"see {ns}.core\n",
    }
    tree.update(files or {})
    for rel, text in tree.items():
        write(root / rel, text)
    init_repo(root, commit=False)
    git(root, "add", "-A", "-f")
    git(root, "commit", "-m", "build")
    write(root / "residue.txt", "untracked\n")
    write(root / "data" / "nested" / "x.txt", "nested target\n")
    if env:
        write(root / ".env", f"HOST_PROJECT_ROOT={root}\nLANGCHAIN_PROJECT=old\n")
    return root


@pytest.fixture
def source(tmp_path):
    return make_build(tmp_path / "src-b" / "b-1", name="b-1")


def carve(source, dest, **kw):
    kw.setdefault("stop_after", "carve:git_init")
    return promote(source, dest, **kw)


def statuses(result):
    return {s.name: (s.status, s.detail) for s in result.steps}


def assert_ok(result):
    assert result.success, result.errors


# ---- the rules and the rename (§4.2.3) ----------------------------------------------------------


def test_2_rename_rules_in_contract_order():
    patterns = [p.pattern for p, _ in pb._RENAME_RULES]
    assert len(patterns) == 5
    assert patterns[0].startswith(r"\bdelta\.(core|orchestrator)")
    assert patterns[1].startswith(r"(/\s*)")
    assert patterns[2] == r"\bsrc/delta\b"
    assert patterns[3].startswith(r"\bdelta/(core|orchestrator|cli)")
    assert "startswith|endswith" in patterns[4]


def three_prefix_substitution(text):
    for old, new in (("from delta.", "from app."), ("import delta.", "import app."), ('"delta.', '"app.')):
        text = text.replace(old, new)
    return text


def test_2_signature_control_attribute_position_survives_the_rename_not_the_prefix_substitution(tmp_path):
    body = "import delta.core\nfrom delta.core import x\nn = len(delta.core.__all__)\nname = \"delta.core\"\n"
    good, bad = tmp_path / "good", tmp_path / "bad"
    write(good / "modules" / "m" / "a.py", apply_namespace_rename(body))
    write(bad / "modules" / "m" / "a.py", three_prefix_substitution(body))
    assert verify_namespace(good) == []
    findings = verify_namespace(bad)
    assert findings and any("modules/m/a.py:3" in f for f in findings)


def test_3a_every_rename_form_is_rewritten_and_the_service_survives():
    cases = {
        "from delta.core import x": "from app.core import x",
        "import delta.orchestrator": "import app.orchestrator",
        "len(delta.core.__all__)": "len(app.core.__all__)",
        'Path("x") / "delta"': 'Path("x") / "app"',
        "base / 'delta'": "base / 'app'",
        "modules/core/src/delta": "modules/core/src/app",
        "delta/core delta/orchestrator delta/cli": "app/core app/orchestrator app/cli",
        'mod.startswith("delta")': 'mod.startswith("app")',
        'mod.endswith("delta.")': 'mod.endswith("app.")',
    }
    for before, after in cases.items():
        assert apply_namespace_rename(before) == after, before
    for kept in (
        "docker compose exec delta pytest",
        'run_in_container("delta", "pytest")',
        "delta.db",
        'include = "delta"',
        "services:\n  delta:\n",
        "delta/other",
    ):
        assert apply_namespace_rename(kept) == kept, kept


def test_4_negation_no_blanket_rewrite():
    text = 'service delta, delta.db, include = "delta", delta.core'
    assert apply_namespace_rename(text) == 'service delta, delta.db, include = "delta", app.core'


# ---- the verifier (§4.2.3) ----------------------------------------------------------------------


def verify_src(tmp_path, source_text, rel="modules/m/a.py"):
    root = tmp_path / "v"
    write(root / rel, source_text)
    return verify_namespace(root)


def test_3b_the_verifier_reports_a_method_call_and_not_a_plain_call(tmp_path):
    flagged = verify_src(tmp_path, 'mod.startswith("delta")\n')
    assert len(flagged) == 1 and flagged[0].startswith("modules/m/a.py:1: ")
    assert verify_src(tmp_path, 'run_in_container("delta", "pytest")\n') == []


def test_3b_other_conditions_report(tmp_path):
    assert verify_src(tmp_path, "import delta\n")
    assert verify_src(tmp_path, "import delta.core as c\n")
    assert verify_src(tmp_path, "from delta.core import x\n")
    assert verify_src(tmp_path, 'p = "x/delta/y"\n')
    assert verify_src(tmp_path, 'p = "/delta"\n')
    assert verify_src(tmp_path, 'p = base / "delta"\n')
    assert verify_src(tmp_path, 'p = "delta" / base\n')
    assert verify_src(tmp_path, "x = delta.core\n")
    # a keyword's or assignment's "delta" is not one of the five conditions
    assert verify_src(tmp_path, 'f(x, service="delta")\nname = "delta"\n') == []
    assert verify_src(tmp_path, "from . import delta_thing\n") == []


def test_3c_prose_that_mentions_delta_passes(tmp_path):
    text = '"""The delta console runs the delta service."""\n# delta is a Greek letter\nx = "delta console"\n'
    assert verify_src(tmp_path, text) == []


def test_3d_a_module_defining_a_delta_fixture_and_taking_delta_parameters_passes(tmp_path):
    text = (
        "import pytest\n\n@pytest.fixture\ndef delta():\n    return 1\n\n"
        "def test_a(delta):\n    assert delta.core\n\nasync def test_b(*, delta=None):\n    return delta.x\n"
    )
    assert verify_src(tmp_path, text) == []


def test_3e_a_delta_bound_in_one_function_does_not_cover_another(tmp_path):
    text = "def a(delta):\n    return delta.core\n\ndef b():\n    return delta.core\n"
    findings = verify_src(tmp_path, text)
    assert len(findings) == 1 and ":5:" in findings[0]


def test_3e_each_binding_form_covers_its_own_scope(tmp_path):
    text = (
        "def a():\n    delta = 1\n    return delta.x\n"
        "def b():\n    try:\n        pass\n    except E as delta:\n        return delta.x\n"
        "def c():\n    import q as delta\n    return delta.x\n"
        "def d():\n    for delta in y:\n        return delta.x\n"
        "def e():\n    return [delta.x for delta in y]\n"
        "def f():\n    def delta():\n        pass\n    return delta\n"
    )
    assert verify_src(tmp_path, text) == []


def test_3e_a_plain_import_delta_binds_nothing(tmp_path):
    findings = verify_src(tmp_path, "def f():\n    import delta\n    return delta.x\n")
    assert any(":2:" in f for f in findings) and any(":3:" in f for f in findings)


def test_3f_a_class_body_binding_covers_the_body_and_a_default_not_a_method_or_lambda(tmp_path):
    text = (
        "class C:\n"
        "    delta = 1\n"
        "    value = delta.x\n"
        "    def m(self, d=delta.y):\n"
        "        return 1\n"
        "    def n(self):\n"
        "        return delta.z\n"
        "    f = lambda self: delta.w\n"
    )
    findings = verify_src(tmp_path, text)
    lines = sorted(int(f.split(":")[1]) for f in findings)
    assert lines == [7, 8]


def test_3f_a_class_decorator_on_a_method_sees_the_class_body(tmp_path):
    text = "class C:\n    delta = deco\n    @delta.wrap\n    def m(self):\n        pass\n"
    assert verify_src(tmp_path, text) == []


def test_3g_an_enclosing_functions_binding_covers_a_method(tmp_path):
    text = "def make(delta):\n    class C:\n        def m(self):\n            return delta.core\n    return C\n"
    assert verify_src(tmp_path, text) == []


def test_3g_a_module_level_binding_covers_a_function(tmp_path):
    assert verify_src(tmp_path, "delta = 1\n\ndef f():\n    return delta.x\n") == []


def test_verifier_findings_are_path_line_reason(tmp_path):
    findings = verify_src(tmp_path, "x = 1\nimport delta\n")
    assert findings[0].startswith("modules/m/a.py:2: ") and len(findings[0]) > len("modules/m/a.py:2: ")


def test_verifier_reports_unparseable(tmp_path):
    findings = verify_src(tmp_path, "def (:\n")
    assert len(findings) == 1 and findings[0].startswith("modules/m/a.py: unparseable (")


def test_16b_paths_sweep_only_the_listed_python_files(tmp_path):
    root = tmp_path / "t"
    write(root / "modules/core/a.py", "import delta.core\n")
    write(root / "modules/core/b.py", "import delta.core\n")
    write(root / "docs/c.py", "import delta.core\n")
    write(root / "modules/core/pyproject.toml", 'packages = [{include = "app", from = "src"}]\n')
    listed = verify_namespace(
        root, ["modules/core/a.py", "docs/c.py", "modules/core/missing.py", "modules/core/pyproject.toml"]
    )
    assert len(listed) == 1 and listed[0].startswith("modules/core/a.py:1:")
    everything = verify_namespace(root)
    assert sorted(f.split(":")[0] for f in everything) == ["modules/core/a.py", "modules/core/b.py"]
    assert not any("unparseable" in f or "pyproject" in f for f in everything + listed)


def test_16b_paths_never_walk(tmp_path):
    root = tmp_path / "t"
    write(root / "modules/core/a.py", "import delta.core\n")
    assert verify_namespace(root, []) == []


def test_verifier_ignores_markdown_and_other_suffixes(tmp_path):
    root = tmp_path / "t"
    write(root / "modules/x/notes.md", "import delta.core ((( not python\n")
    write(root / "modules/x/poetry.lock", "[[package]]\n")
    write(root / "scripts/go.sh", "import delta\n")
    assert verify_namespace(root) == []
    assert verify_namespace(root, ["modules/x/notes.md", "modules/x/poetry.lock"]) == []


def test_verifier_never_reads_through_a_symlink(tmp_path):
    root = tmp_path / "t"
    outside = write(tmp_path / "outside.py", "import delta.core\n")
    (root / "scripts").mkdir(parents=True)
    os.symlink(outside, root / "scripts" / "link.py")
    other = tmp_path / "elsewhere"
    write(other / "z.py", "import delta.core\n")
    os.symlink(other, root / "modules")
    assert verify_namespace(root) == []
    assert verify_namespace(root, ["scripts/link.py"]) == []


# ---- targets, run state, native -----------------------------------------------------------------


def test_16a_is_rename_target():
    for rel in ("modules/x/a.py", "scripts/b.md", "README.md", "CLAUDE.md"):
        assert is_rename_target(rel), rel
    for rel in ("docs/a.py", "modules/x/a.txt", "x/README.md", ".ai/a.md", "scaffold/a.py"):
        assert not is_rename_target(rel), rel


def test_iter_rename_targets_collects_files_not_links(tmp_path):
    root = tmp_path / "t"
    write(root / "modules/b/z.py")
    write(root / "modules/a/y.md")
    write(root / "modules/a/skip.txt")
    write(root / "scripts/s.py")
    write(root / "README.md")
    write(root / "scaffold/n.py")
    os.symlink(root / "scripts/s.py", root / "scripts/link.py")
    os.symlink(root / "README.md", root / "CLAUDE.md")
    found = [p.relative_to(root).as_posix() for p in iter_rename_targets(root)]
    assert found == ["modules/a/y.md", "modules/b/z.py", "scripts/s.py", "README.md"]


def test_5_is_build_run_state():
    for rel in (
        ".ai/foreman_state.json",
        ".ai/RETROSPECTIVE.md",
        ".ai/milestones/MILESTONE_1.md",
        ".ai/synthesis/INDEX.md",
        ".claude/run.jsonl",
    ):
        assert is_build_run_state(rel), rel
    for rel in (
        ".ai/reports/gate.md",
        ".claude/settings.json",
        ".claude/log_event.py",
        "docs/x.jsonl",
        ".claude/sub/x.jsonl",
        ".ai/notes.md",
        "x/.claude/run.jsonl",
    ):
        assert not is_build_run_state(rel), rel


def test_is_app_native(tmp_path):
    root = tmp_path / "t"
    for m in MODULES:
        (root / "modules" / m / "src" / "app").mkdir(parents=True)
    assert is_app_native(root)
    (root / "modules/core/src/delta").mkdir()
    assert not is_app_native(root)
    other = tmp_path / "u"
    (other / "modules/core/src/app").mkdir(parents=True)
    assert not is_app_native(other)  # orchestrator holds neither


# ---- text rewrites ------------------------------------------------------------------------------


def test_16a_the_rewrites_as_text():
    text = 'name = "b-1"\n[tool]\npackages = [{include = "delta", from = "src"}]\nx = "{{PROJECT_NAME}}"\n'
    assert rewrite_pyproject_text(text, "b-1", "de-99") == (
        'name = "de-99"\n[tool]\npackages = [{include = "app", from = "src"}]\nx = "de-99"\n'
    )
    out, notes = rewrite_compose_text(
        "name: b-1\nservices:\n  delta:\n    volumes:\n      - /var/run/docker.sock:/var/run/docker.sock\n",
        "/old/b-1",
        "/new/de-99",
    )
    assert out == (
        'name: "de-99"\nservices:\n  delta:\n    volumes:\n'
        "      - /new/de-99/data:/app/data\n      - /var/run/docker.sock:/var/run/docker.sock\n"
    )
    assert notes == ["injected data mount"]
    assert rewrite_gitignore_text("a\npoetry.lock\n  poetry.lock  \nb\npoetry.lock.bak\n") == "a\nb\npoetry.lock.bak\n"


def test_compose_text_replaces_the_source_path_and_names_by_the_argument():
    text = "name: x\nservices:\n  a:\n    volumes:\n      - /old/b:/app\n      - ${HOST_PROJECT_ROOT}/data:/app/data\n"
    out, notes = rewrite_compose_text(text, "/old/b", Path("/new/d"), name="given")
    assert out == (
        'name: "given"\nservices:\n  a:\n    volumes:\n      - /new/d:/app\n      - ${HOST_PROJECT_ROOT}/data:/app/data\n'
    )
    assert notes == []


def test_compose_text_does_not_add_a_missing_name():
    out, _ = rewrite_compose_text("services:\n  a: {}\n", "/o", "/n")
    assert "name:" not in out


def test_compose_text_without_a_socket_line_warns_and_injects_nothing():
    out, notes = rewrite_compose_text("services:\n  a: {}\n", "/o", "/n")
    assert ":/app/data" not in out
    assert len(notes) == 1 and notes[0].startswith("WARNING")


def test_compose_text_injects_at_the_socket_lines_indentation():
    text = "services:\n  a:\n    volumes:\n        - /var/run/docker.sock:/var/run/docker.sock\n"
    out, _ = rewrite_compose_text(text, "/o", "/n/d")
    assert "\n        - /n/d/data:/app/data\n        - /var/run/docker.sock" in out


def test_20_a_whole_value_name_followed_by_blanks():
    text = 'name = "b-1-extra"\nother = "b-1"\n[x]\n  name = "b-1"  \n'
    assert rewrite_pyproject_text(text, "b-1", "de-99") == (
        'name = "b-1-extra"\nother = "b-1"\n[x]\n  name = "de-99"\n'
    )


def test_20_a_backslash_in_the_destination_name_is_literal():
    assert rewrite_pyproject_text('name = "b"\n', "b", "d\\1") == 'name = "d\\1"\n'


# ---- the shared runner (§17) --------------------------------------------------------------------


def test_17a_run_returns_the_stripped_stdout(boundary):
    boundary.handler = lambda argv, kw: "real"
    out = run([os.sys.executable, "-c", "print('  out  ')"], timeout=5)
    assert out == "out" and isinstance(out, str)


def test_17b_timeout_is_required_and_keyword_only():
    with pytest.raises(TypeError):
        run(["x"])
    with pytest.raises(TypeError):
        run(["x"], 5)


def test_17c_a_shell_string_runs_through_the_shell_and_a_failure_names_it_whole(boundary):
    boundary.handler = lambda argv, kw: "real"
    assert run("echo hi | cat", timeout=5, shell=True) == "hi"
    with pytest.raises(RuntimeError) as caught:
        run("echo no >&2 | cat; exit 4", timeout=5, shell=True)
    assert str(caught.value) == "`echo no >&2 | cat; exit 4` exited 4: no"


def test_run_always_closes_stdin(boundary):
    boundary.handler = lambda argv, kw: done(argv, "x")
    run(["a", "b"], timeout=3, cwd=Path("/c"), env={"K": "V"})
    argv, kw = boundary.calls[-1]
    assert kw["stdin"] is subprocess.DEVNULL and kw["timeout"] == 3
    assert kw["cwd"] == Path("/c") and kw["env"] == {"K": "V"}


def test_15_a_failed_subprocess_names_the_command_the_code_and_the_tail(boundary):
    boundary.handler = lambda argv, kw: done(argv, "ignored", "  boom\n", 3)
    with pytest.raises(RuntimeError) as caught:
        run(["poetry", "install", "--no-interaction"], timeout=1)
    assert str(caught.value) == "`poetry install --no-interaction` exited 3: boom"


def test_15_a_blank_stderr_falls_back_to_the_last_400_characters_of_stdout(boundary):
    out = "x" * 100 + "y" * 400
    boundary.handler = lambda argv, kw: done(argv, out + "\n", "  \n", 3)
    with pytest.raises(RuntimeError) as caught:
        run(["a"], timeout=1)
    assert str(caught.value) == "`a` exited 3: " + "y" * 400


def test_15_a_wire_step_fails_with_that_message(boundary, tmp_path):
    boundary.handler = lambda argv, kw: done(argv, "", "  boom\n", 3)
    steps = {s.name: s for s in build_steps(tmp_path / "s", tmp_path / "d")}
    with pytest.raises(RuntimeError) as caught:
        steps["wire:host_poetry_install"].run()
    assert str(caught.value) == "`poetry install --no-interaction` exited 3: boom"


# ---- host and compose environments (§9, §10) ----------------------------------------------------


@pytest.fixture
def venv_env(monkeypatch, tmp_path):
    venv = tmp_path / "some-venv"
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setenv("POETRY_ACTIVE", "1")
    monkeypatch.setenv("PATH", f"{venv}/bin{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setenv("KEEP_ME", "yes")
    return venv


HOST_STEPS = ["wire:host_poetry_install", "wire:verify_host_import"]


@pytest.mark.parametrize("name", HOST_STEPS)
def test_9ab_host_steps_get_an_environment_without_the_venv(name, venv_env, boundary, tmp_path):
    boundary.handler = lambda argv, kw: done(argv, "OK")
    dest = tmp_path / "d"
    dest.mkdir()
    {s.name: s for s in build_steps(tmp_path / "s", dest)}[name].run()
    (argv, kw), = boundary.of("poetry")
    env = kw["env"]
    assert env is not None
    assert "VIRTUAL_ENV" not in env and "POETRY_ACTIVE" not in env
    assert str(venv_env) + "/bin" not in env["PATH"].split(os.pathsep)
    assert env["PATH"] == f"/usr/bin{os.pathsep}/bin"


@pytest.mark.parametrize("name", HOST_STEPS)
def test_9c_every_other_variable_is_kept(name, venv_env, boundary, tmp_path):
    boundary.handler = lambda argv, kw: done(argv, "OK")
    dest = tmp_path / "d"
    dest.mkdir()
    {s.name: s for s in build_steps(tmp_path / "s", dest)}[name].run()
    env = boundary.of("poetry")[0][1]["env"]
    assert env["KEEP_ME"] == "yes"
    expected = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "POETRY_ACTIVE", "PATH")}
    assert {k: v for k, v in env.items() if k != "PATH"} == expected


def test_9d_host_env_drops_the_venv_bin_however_path_spells_it(monkeypatch, tmp_path):
    venv = tmp_path / "v"
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    entries = [f"{venv}/bin/", f"{venv}/./bin", f"{venv}/bin", f"{venv}/binaries", "/usr/bin"]
    monkeypatch.setenv("PATH", os.pathsep.join(entries))
    assert pb._host_env()["PATH"] == os.pathsep.join([f"{venv}/binaries", "/usr/bin"])


def test_9d_host_env_without_a_venv_leaves_path_alone(monkeypatch):
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.setenv("PATH", "/a:/b/")
    assert pb._host_env()["PATH"] == "/a:/b/"


@pytest.fixture
def decoy(monkeypatch, tmp_path):
    other = tmp_path / "decoy-root-a"
    other.mkdir()
    monkeypatch.setenv("HOST_PROJECT_ROOT", str(other))
    return other


COMPOSE_STEPS = [
    "wire:docker_rebuild",
    "wire:container_poetry_core",
    "wire:container_poetry_orchestrator",
    "wire:verify_container_import",
]


def run_compose_step(name, boundary, dest, monkeypatch):
    boundary.handler = lambda argv, kw: done(argv, "OK")
    monkeypatch.setattr(pb, "poll_container_up", lambda root, timeout=0: True)
    {s.name: s for s in build_steps(dest.parent / "s", dest)}[name].run()
    return [(a, k) for a, k in boundary.calls if a[:2] == ["docker", "compose"]]


@pytest.mark.parametrize("name", COMPOSE_STEPS)
def test_10ab_compose_steps_get_the_destination_as_host_project_root(name, decoy, boundary, tmp_path, monkeypatch):
    dest = tmp_path / "d"
    dest.mkdir()
    calls = run_compose_step(name, boundary, dest, monkeypatch)
    assert calls
    for _, kw in calls:
        assert kw["env"] is not None
        assert kw["env"]["HOST_PROJECT_ROOT"] == str(dest.resolve())
        assert kw["env"]["HOST_PROJECT_ROOT"] != str(decoy)


@pytest.mark.parametrize("name", COMPOSE_STEPS)
def test_10c_a_destination_through_a_symlinked_directory_is_handed_over_resolved(
    name, decoy, boundary, tmp_path, monkeypatch
):
    real = tmp_path / "real-dir"
    real.mkdir()
    link = tmp_path / "link-dir"
    os.symlink(real, link)
    dest = link / "d"
    dest.mkdir()
    calls = run_compose_step(name, boundary, dest, monkeypatch)
    for _, kw in calls:
        assert kw["env"]["HOST_PROJECT_ROOT"] == str((real / "d").resolve())
        assert "link-dir" not in kw["env"]["HOST_PROJECT_ROOT"]


def test_10e_the_argvs_of_the_wire_steps(boundary, tmp_path, monkeypatch):
    dest = tmp_path / "d"
    dest.mkdir()
    rebuild = run_compose_step("wire:docker_rebuild", boundary, dest, monkeypatch)
    assert [a for a, _ in rebuild] == [["docker", "compose", "down"], ["docker", "compose", "up", "-d", "--build"]]
    boundary.calls.clear()
    core = run_compose_step("wire:container_poetry_core", boundary, dest, monkeypatch)
    assert [a for a, _ in core] == [
        ["docker", "compose", "exec", "-T", "delta", "bash", "-c",
         "cd /app/modules/core && poetry install --no-interaction"]
    ]
    boundary.calls.clear()
    orch = run_compose_step("wire:container_poetry_orchestrator", boundary, dest, monkeypatch)
    assert orch[0][0][-1] == "cd /app/modules/orchestrator && poetry install --no-interaction"
    boundary.calls.clear()
    check = run_compose_step("wire:verify_container_import", boundary, dest, monkeypatch)
    assert [a for a, _ in check] == [
        ["docker", "compose", "exec", "-T", "delta", "python3", "-c", CHECK]
    ]
    boundary.calls.clear()
    boundary.handler = lambda argv, kw: done(argv, "OK")
    {s.name: s for s in build_steps(tmp_path / "s", dest)}["wire:verify_host_import"].run()
    assert boundary.calls[0][0] == ["poetry", "run", "python3", "-c", CHECK]


def test_wire_steps_run_in_the_destination(boundary, tmp_path, monkeypatch):
    dest = tmp_path / "d"
    dest.mkdir()
    for name in COMPOSE_STEPS:
        for _, kw in run_compose_step(name, boundary, dest, monkeypatch):
            assert kw["cwd"] == dest


def test_docker_rebuild_raises_when_the_container_never_comes_up(boundary, tmp_path, monkeypatch):
    boundary.handler = lambda argv, kw: done(argv)
    monkeypatch.setattr(pb, "poll_container_up", lambda root, timeout=0: False)
    with pytest.raises(RuntimeError, match="container failed to reach Up status"):
        pb.docker_rebuild(tmp_path)


def test_docker_rebuild_polls_with_the_container_up_timeout(boundary, tmp_path, monkeypatch):
    boundary.handler = lambda argv, kw: done(argv)
    seen = []
    monkeypatch.setattr(pb, "poll_container_up", lambda root, timeout=None: seen.append((root, timeout)) or True)
    pb.docker_rebuild(tmp_path)
    assert seen == [(tmp_path, pb._CONTAINER_UP_TIMEOUT)]


# ---- timeouts (§14) -----------------------------------------------------------------------------


def test_14a_poetry_steps_use_the_poetry_timeout_and_a_closed_stdin(boundary, tmp_path, monkeypatch):
    dest = tmp_path / "d"
    dest.mkdir()
    for name in ("wire:host_poetry_install", "wire:verify_host_import", *COMPOSE_STEPS[1:]):
        boundary.calls.clear()
        boundary.handler = lambda argv, kw: done(argv, "OK")
        {s.name: s for s in build_steps(tmp_path / "s", dest)}[name].run()
        (argv, kw), = boundary.calls
        assert kw["timeout"] == 900 == pb._POETRY_TIMEOUT, name
        assert kw["stdin"] is subprocess.DEVNULL


def test_14b_docker_rebuild_uses_the_docker_timeout(boundary, tmp_path, monkeypatch):
    dest = tmp_path / "d"
    dest.mkdir()
    calls = run_compose_step("wire:docker_rebuild", boundary, dest, monkeypatch)
    assert [kw["timeout"] for _, kw in calls] == [1800, 1800]
    assert pb._DOCKER_TIMEOUT == 1800
    assert all(kw["stdin"] is subprocess.DEVNULL for _, kw in calls)


def test_14d_over_a_real_carve_and_a_seal_every_subprocess_is_git_with_timeout_120(source, tmp_path, boundary):
    dest = tmp_path / "out" / "de-99"
    (tmp_path / "out").mkdir()
    boundary.calls.clear()
    assert_ok(carve(source, dest))
    write(dest / "poetry.lock", "lock\n")
    git(dest, "check-ignore", "-q", "poetry.lock", check=False)
    boundary.calls.clear()
    steps = {s.name: s for s in build_steps(source, dest)}
    assert steps["seal:commit_lockfiles"].run().startswith("committed 1")
    assert boundary.calls
    for argv, kw in boundary.calls:
        assert argv[0] == "git" and kw["timeout"] == 120 and kw["stdin"] is subprocess.DEVNULL


def test_14d_the_carves_own_git_calls_have_timeout_120_and_a_closed_stdin(source, tmp_path, boundary):
    dest = tmp_path / "out" / "de-99"
    (tmp_path / "out").mkdir()
    boundary.calls.clear()
    assert_ok(carve(source, dest))
    assert boundary.calls
    for argv, kw in boundary.calls:
        assert argv[0] == "git"
        assert kw["timeout"] == 120
        assert kw["stdin"] is subprocess.DEVNULL


# ---- the container poll (§11, §19) --------------------------------------------------------------


class Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(pb.time, "monotonic", c.monotonic)
    monkeypatch.setattr(pb.time, "sleep", c.sleep)
    return c


def labels(argv):
    return [argv[i + 1] for i, a in enumerate(argv) if a == "--filter"]


def test_11a_a_probe_that_never_returns_ends_the_poll_with_no_second_probe(boundary, tmp_path, clock):
    def hang(argv, kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    boundary.handler = hang
    assert pb.poll_container_up(tmp_path) is False
    assert len(boundary.calls) == 1


def test_11b_each_probes_timeout_is_what_is_left(boundary, tmp_path, clock):
    timeouts = []

    def not_up(argv, kw):
        timeouts.append((kw["timeout"], clock.now))
        clock.now += 5  # the probe itself takes 5s
        return done(argv, "Exited (1)\n")

    boundary.handler = not_up
    assert pb.poll_container_up(tmp_path, timeout=120) is False
    assert timeouts[0][0] == 120
    first = timeouts[0][1]
    assert timeouts[1][0] == pytest.approx(120 - (timeouts[1][1] - first))
    assert timeouts[1][0] == pytest.approx(113)  # 5s probe + 2s sleep spent
    assert all(t < 120 for t, _ in timeouts[1:])
    assert all(t > 0 for t, _ in timeouts)


def test_11b_the_last_probe_gets_a_short_timeout_and_the_poll_ends(boundary, tmp_path, clock):
    seen = []
    boundary.handler = lambda argv, kw: seen.append(kw["timeout"]) or done(argv, "")
    assert pb.poll_container_up(tmp_path, timeout=5) is False
    assert seen == [5, 3, 1]
    assert pb._CONTAINER_UP_TIMEOUT == 120


def test_11c_the_probe_closes_stdin_and_points_at_the_destination(boundary, tmp_path, decoy, clock):
    boundary.handler = lambda argv, kw: done(argv, "Up 3 seconds\n")
    dest = tmp_path / "d"
    dest.mkdir()
    assert pb.poll_container_up(dest) is True
    argv, kw = boundary.calls[0]
    assert kw["stdin"] is subprocess.DEVNULL
    assert kw["env"]["HOST_PROJECT_ROOT"] == str(dest.resolve())


def test_11d_the_probe_filters_on_the_unquoted_name_by_labels(boundary, tmp_path, clock):
    write(tmp_path / "docker-compose.yml", 'name: "de-99"\nservices: {}\n')
    boundary.handler = lambda argv, kw: done(argv, "Up 1 minute\n")
    assert pb.poll_container_up(tmp_path)
    assert boundary.calls[0][0] == [
        "docker", "ps",
        "--filter", "label=com.docker.compose.project=de-99",
        "--filter", "label=com.docker.compose.service=delta",
        "--format", "{{.Status}}",
    ]


def test_11e_a_non_zero_probe_is_followed_by_another(boundary, tmp_path, clock):
    answers = iter([done([], "", "daemon down", 1), done([], "", "daemon down", 1), done([], "Up 2s\n")])
    boundary.handler = lambda argv, kw: next(answers)
    assert pb.poll_container_up(tmp_path) is True
    assert len(boundary.calls) == 3


def test_11f_a_non_zero_probe_printing_up_is_not_up(boundary, tmp_path, clock):
    boundary.handler = lambda argv, kw: done(argv, "Up 5 seconds\n", "", 1)
    assert pb.poll_container_up(tmp_path, timeout=10) is False
    assert len(boundary.calls) >= 2


def test_11g_a_leftover_stack_does_not_pass_the_poll(boundary, tmp_path, clock):
    write(tmp_path / "docker-compose.yml", "name: de-99\n")
    containers = [
        {"name": "xde-99-delta-1", "project": "xde-99", "service": "delta", "status": "Up 1 hour"},
        {"name": "de-99-db-1", "project": "de-99", "service": "db", "status": "Up 1 hour"},
    ]

    def daemon(argv, kw):
        out = []
        for c in containers:
            ok = True
            for f in labels(argv):
                key, _, value = f.partition("=")
                if key == "name":
                    ok = ok and value in c["name"]
                elif key == "label":
                    k, _, v = value.partition("=")
                    ok = ok and {"com.docker.compose.project": c["project"], "com.docker.compose.service": c["service"]}.get(k) == v
            if ok:
                out.append(c["status"])
        return done(argv, "\n".join(out))

    boundary.handler = daemon
    assert pb.poll_container_up(tmp_path, timeout=6) is False
    containers.append({"name": "de-99-delta-1", "project": "de-99", "service": "delta", "status": "Up 2s"})
    assert pb.poll_container_up(tmp_path, timeout=6) is True


@pytest.mark.parametrize(
    "files,expected",
    [
        ({"docker-compose.yml": "services: {}\n", "compose.yaml": "name: de-99\n"}, "de-99"),
        ({"docker-compose.yml": "name:\nservices: {}\n", "compose.yml": "name: 'de-98'\n"}, "de-98"),
        ({"docker-compose.yml": "name: de-97  # the stack\n"}, "de-97"),
        ({"docker-compose.yml": 'name: "de 96 # kept"\n'}, "de 96 # kept"),
        ({"docker-compose.yml": "services: {}\n", "compose.yml": "name:   \n"}, "the-dir"),
    ],
    ids=["a", "b", "c", "d", "e"],
)
def test_19_the_compose_name_the_poll_probes(files, expected, boundary, tmp_path, clock):
    root = tmp_path / "the-dir"
    for rel, text in files.items():
        write(root / rel, text)
    root.mkdir(exist_ok=True)
    boundary.handler = lambda argv, kw: done(argv, "Up\n")
    assert pb.poll_container_up(root)
    assert labels(boundary.calls[0][0])[0] == f"label=com.docker.compose.project={expected}"


# ---- the carve (§4) -----------------------------------------------------------------------------


@pytest.fixture
def dest(tmp_path):
    (tmp_path / "out").mkdir()
    return tmp_path / "out" / "de-99"


def test_4a_only_tracked_files_travel_plus_env_repointed(source, dest):
    assert_ok(carve(source, dest))
    assert not (dest / "residue.txt").exists()
    assert not (dest / "data").exists()
    assert (dest / "modules/core/pyproject.toml").is_file()
    env = (dest / ".env").read_text()
    assert env == f"HOST_PROJECT_ROOT={dest}\nLANGCHAIN_PROJECT=old\n"


def test_4b_the_packages_move_to_app(source, dest):
    assert_ok(carve(source, dest))
    for m in MODULES:
        assert (dest / "modules" / m / "src" / "app" / m / "__init__.py").is_file()
        assert not (dest / "modules" / m / "src" / "delta").exists()


def test_4c_modules_and_scripts_are_rewritten(source, dest):
    assert_ok(carve(source, dest))
    assert (dest / "modules/core/src/app/core/__init__.py").read_text() == 'from app.core import util\n__all__ = ["util"]\n'
    assert (dest / "modules/orchestrator/src/app/orchestrator/__init__.py").read_text() == "import app.core\n"
    assert (dest / "scripts/run.py").read_text() == 'import app.core\nrun_in_container("delta", "pytest")\n'
    assert (dest / "README.md").read_text() == "see app.core\n"


def test_4d_scaffold_blueprints_and_ai_keep_delta(source, dest):
    assert_ok(carve(source, dest))
    assert (dest / "scaffold/s.py").read_text() == "import delta.core\n"
    assert (dest / "blueprints/b.md").read_text() == "delta.core stays\n"
    assert (dest / ".ai/note.md").read_text() == "delta.core stays\n"


def test_4e_pyproject_compose_and_gitignore_are_rewritten(source, dest):
    assert_ok(carve(source, dest))
    assert (dest / "pyproject.toml").read_text() == (
        '[tool.poetry]\nname = "de-99"\npackages = [{include = "app", from = "src"}]\n'
    )
    assert (dest / "docker-compose.yml").read_text() == (
        'name: "de-99"\nservices:\n  delta:\n    volumes:\n'
        f"      - {dest}/modules:/app/modules\n"
        f"      - {dest}/data:/app/data\n"
        "      - /var/run/docker.sock:/var/run/docker.sock\n"
    )
    assert (dest / ".gitignore").read_text() == "__pycache__\n.env\n"
    assert str(source) not in (dest / "docker-compose.yml").read_text()


def test_4f_a_destination_name_with_a_backslash_is_written_as_itself(source, tmp_path):
    (tmp_path / "out").mkdir()
    dest = tmp_path / "out" / "de\\1"
    assert_ok(carve(source, dest))
    assert f"HOST_PROJECT_ROOT={dest}\n" in (dest / ".env").read_text()
    assert (dest / "docker-compose.yml").read_text().startswith('name: "de\\1"\n')
    assert (dest / "pyproject.toml").read_text().count('name = "de\\1"') == 1


def test_4g_the_genesis_commit_is_the_only_commit_on_main(source, dest):
    assert_ok(carve(source, dest))
    assert git(dest, "rev-list", "--count", "HEAD").stdout.strip() == "1"
    assert git(dest, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == "main"
    assert git(dest, "log", "-1", "--format=%s").stdout.strip() == "feat: promote b-1 to de-99"
    assert git(dest, "status", "--porcelain").stdout == ""


@pytest.mark.parametrize("kind", ["rel-file", "rel-dir", "abs-file", "outside"])
def test_4h_a_tracked_symlink_travels_as_a_symlink(kind, tmp_path, dest):
    outside = write(tmp_path / "outside.txt", "outside\n")
    targets = {
        "rel-file": "../README.md",
        "rel-dir": "../scaffold",
        "abs-file": None,
        "outside": str(outside),
    }
    root = tmp_path / "s" / "b-1"
    make_build(root, name="b-1")
    target = targets[kind] or str(root / "README.md")
    os.symlink(target, root / "docs" / "link")
    git(root, "add", "-A", "-f")
    git(root, "commit", "-m", "link")
    assert_ok(carve(root, dest))
    link = dest / "docs" / "link"
    assert link.is_symlink() and os.readlink(link) == target
    assert git(dest, "ls-files", "-s", "docs/link").stdout.startswith("120000")


def test_4i_a_py_link_to_a_file_outside_leaves_it_unchanged(tmp_path, dest):
    outside = write(tmp_path / "outside.py", "import delta.core\n")
    root = tmp_path / "s" / "b-1"
    make_build(root, name="b-1")
    os.symlink(outside, root / "scripts" / "linked.py")
    git(root, "add", "-A", "-f")
    git(root, "commit", "-m", "link")
    assert_ok(carve(root, dest))
    assert outside.read_text() == "import delta.core\n"
    assert (dest / "scripts" / "linked.py").is_symlink()
    assert (dest / "scripts" / "linked.py").read_text() == "import delta.core\n"


def test_4j_a_compose_file_that_already_mounts_app_data_gains_no_second_mount(tmp_path, dest):
    text = (
        "name: b-1\nservices:\n  delta:\n    volumes:\n"
        "      - ${HOST_PROJECT_ROOT}/data:/app/data\n"
        "      - /var/run/docker.sock:/var/run/docker.sock\n"
    )
    root = make_build(tmp_path / "s" / "b-1", name="b-1", files={"docker-compose.yml": text})
    assert_ok(carve(root, dest))
    assert (dest / "docker-compose.yml").read_text().count(":/app/data") == 1
    assert (dest / "docker-compose.yml").read_text() == text.replace("name: b-1", 'name: "de-99"')


@pytest.mark.parametrize("src_name", ["src", "app", "core"])
def test_4k_a_source_named_like_a_path_segment_keeps_its_from_values(src_name, tmp_path, dest):
    root_toml = (
        f'[tool.poetry]\nname = "{src_name}"\npackages = [\n'
        '  {include = "delta", from = "modules/core/src"},\n  {include = "x", from = "src"},\n]\n'
    )
    module_toml = '[tool.poetry]\nname = "modname"\npackages = [{include = "app", from = "src"}]\n'
    root = make_build(
        tmp_path / "s" / src_name,
        name=src_name,
        files={"pyproject.toml": root_toml, "modules/core/pyproject.toml": module_toml},
    )
    assert_ok(carve(root, dest))
    assert (dest / "pyproject.toml").read_text() == (
        '[tool.poetry]\nname = "de-99"\npackages = [\n'
        '  {include = "app", from = "modules/core/src"},\n  {include = "x", from = "src"},\n]\n'
    )
    assert (dest / "modules/core/pyproject.toml").read_text() == module_toml


@pytest.mark.parametrize("dangling", [True, False])
def test_4l_a_symlinked_env_is_skipped_and_not_written_through(dangling, tmp_path, dest):
    root = make_build(tmp_path / "s" / "b-1", name="b-1", env=False)
    target = tmp_path / "elsewhere.env"
    if not dangling:
        target.write_text("HOST_PROJECT_ROOT=/keep\n")
    os.symlink(target, root / ".env")
    result = carve(root, dest)
    assert_ok(result)
    assert statuses(result)["carve:rewrite_env"] == (PASS, ".env is a symlink — skipped, nothing written through it")
    assert (dest / ".env").is_symlink() and os.readlink(dest / ".env") == str(target)
    if dangling:
        assert not target.exists()
    else:
        assert target.read_text() == "HOST_PROJECT_ROOT=/keep\n"


def test_4m_an_env_without_host_project_root_is_untouched(tmp_path, dest):
    root = make_build(tmp_path / "s" / "b-1", name="b-1", env=False)
    write(root / ".env", "LANGCHAIN_PROJECT=keep")
    result = carve(root, dest)
    assert_ok(result)
    assert statuses(result)["carve:rewrite_env"] == (PASS, "no HOST_PROJECT_ROOT line in .env — nothing repointed")
    assert (dest / ".env").read_text() == "LANGCHAIN_PROJECT=keep"


def test_4_the_env_repoint_detail(source, dest):
    assert statuses(carve(source, dest))["carve:rewrite_env"] == (PASS, "HOST_PROJECT_ROOT repointed")


def test_4n_a_compose_name_that_is_not_the_sources_is_written_over(tmp_path, dest):
    text = "name: other-stack\nservices:\n  delta:\n    volumes:\n      - /var/run/docker.sock:/var/run/docker.sock\n"
    root = make_build(tmp_path / "s" / "b-1", name="b-1", files={"docker-compose.yml": text})
    assert_ok(carve(root, dest))
    compose = (dest / "docker-compose.yml").read_text()
    assert compose.splitlines()[0] == 'name: "de-99"'
    assert "other-stack" not in compose


def test_5_run_state_does_not_travel_but_reports_hooks_and_other_jsonl_do(source, dest):
    result = carve(source, dest)
    assert_ok(result)
    for rel in (
        ".ai/foreman_state.json", ".ai/RETROSPECTIVE.md", ".ai/milestones/MILESTONE_1.md",
        ".ai/synthesis/INDEX.md", ".claude/run.jsonl",
    ):
        assert not (dest / rel).exists(), rel
    for rel in (".ai/reports/gate.md", ".claude/settings.json", ".claude/log_event.py", "docs/data.jsonl"):
        assert (dest / rel).is_file(), rel
    detail = statuses(result)["carve:copy_tree"][1]
    assert detail.endswith("; 5 build run-state file(s) skipped")


def tracked_count(detail):
    return int(detail.split(" tracked files")[0])


def test_5_a_tracked_file_deleted_from_the_working_tree_is_skipped_and_not_counted(source, tmp_path):
    (tmp_path / "o1").mkdir()
    (tmp_path / "o2").mkdir()
    base = statuses(carve(source, tmp_path / "o1" / "d"))["carve:copy_tree"][1]
    (source / "docs" / "data.jsonl").unlink()
    result = carve(source, tmp_path / "o2" / "d")
    assert_ok(result)
    assert not (tmp_path / "o2" / "d" / "docs" / "data.jsonl").exists()
    assert tracked_count(statuses(result)["carve:copy_tree"][1]) == tracked_count(base) - 1


def test_5_the_count_is_exact_and_env_is_noted(source, dest):
    total = len([p for p in git(source, "ls-files").stdout.splitlines() if p])
    detail = statuses(carve(source, dest))["carve:copy_tree"][1]
    assert detail == f"{total - 5} tracked files + .env; 5 build run-state file(s) skipped"


def test_5_mode_bits_travel(source, dest):
    script = source / "scripts" / "go.sh"
    write(script, "#!/bin/sh\n", mode=0o755)
    git(source, "add", "-A", "-f")
    git(source, "commit", "-m", "exec")
    assert_ok(carve(source, dest))
    assert (dest / "scripts" / "go.sh").stat().st_mode & 0o777 == 0o755


def test_6a_a_file_planted_in_the_sources_parent_never_reaches_the_destination(source, dest):
    write(source.parent / "planted.txt", "x")
    write(source.parent / "docker-compose.yml", "PLANTED-MARK")
    assert_ok(carve(source, dest))
    assert not (dest / "planted.txt").exists()
    assert not (dest.parent / "planted.txt").exists()
    assert "PLANTED-MARK" not in (dest / "docker-compose.yml").read_text()


def test_6b_an_existing_destination_is_refused_before_anything_is_written(source, dest):
    dest.mkdir()
    (dest / "keep.txt").write_text("keep")
    result = carve(source, dest)
    assert statuses(result)["carve:check_destination"][0] == FAIL
    assert "carve:copy_tree" in statuses(result) and statuses(result)["carve:copy_tree"][0] == SKIP
    assert sorted(p.name for p in dest.iterdir()) == ["keep.txt"]


@pytest.mark.parametrize("relative", [False, True])
@pytest.mark.parametrize("dry", [False, True])
def test_6c_a_broken_symlink_destination_is_refused_and_stays_a_link(relative, dry, tmp_path, source, monkeypatch):
    base = tmp_path / "links"
    base.mkdir()
    os.symlink(base / "missing-target", base / "de-99")
    monkeypatch.chdir(base)
    target = "de-99" if relative else str(base / "de-99")
    result = promote(source, target, dry_run=dry)
    assert statuses(result)["carve:check_destination"][0] == FAIL
    assert (base / "de-99").is_symlink()
    assert not (base / "missing-target").exists()


def test_6d_resume_into_an_existing_directory_fails_at_copy_tree_and_leaves_it(source, dest):
    dest.mkdir()
    (dest / "keep.txt").write_text("keep")
    result = promote(source, dest, resume_from="carve:copy_tree")
    states = statuses(result)
    assert states["carve:copy_tree"][0] == FAIL
    assert str(dest) in states["carve:copy_tree"][1]
    assert states["carve:move_packages"][0] == SKIP
    assert [p.name for p in dest.iterdir()] == ["keep.txt"] and (dest / "keep.txt").read_text() == "keep"


def test_6f_a_copy_that_fails_after_writing_a_file_leaves_no_destination_and_a_resume_carves(
    source, dest, monkeypatch
):
    real_copy = pb._copy_entry
    calls = []

    def flaky(src, dst):
        calls.append(dst)
        if len(calls) == 3:
            raise OSError("disk full")
        real_copy(src, dst)

    monkeypatch.setattr(pb, "_copy_entry", flaky)
    result = promote(source, dest, resume_from="carve:copy_tree", stop_after="carve:git_init")
    assert statuses(result)["carve:copy_tree"] == (FAIL, "disk full")
    assert len(calls) == 3
    assert not os.path.lexists(dest)
    monkeypatch.setattr(pb, "_copy_entry", real_copy)
    assert_ok(promote(source, dest, resume_from="carve:copy_tree", stop_after="carve:git_init"))
    assert (dest / "pyproject.toml").is_file()


def test_6f_a_failed_copy_removes_only_the_destination_it_made(source, tmp_path, monkeypatch):
    base = tmp_path / "out"
    base.mkdir()
    write(base / "sibling.txt", "stay")
    monkeypatch.setattr(pb, "_copy_entry", lambda s, d: (_ for _ in ()).throw(OSError("x")))
    promote(source, base / "d", resume_from="carve:copy_tree", stop_after="carve:copy_tree")
    assert [p.name for p in base.iterdir()] == ["sibling.txt"]


def test_6g_a_source_that_is_not_a_git_repo_is_refused(tmp_path, dest):
    plain = tmp_path / "plain"
    plain.mkdir()
    result = promote(plain, dest)
    assert statuses(result)["carve:validate_source"] == (
        FAIL, "source must be a git repository (carve copies tracked files)",
    )
    assert not dest.exists()


def test_6h_a_dry_run_writes_nothing_yet_reports_a_bad_source(tmp_path, source, dest):
    ok = promote(source, dest, dry_run=True)
    assert ok.success and not os.path.lexists(dest)
    assert statuses(ok)["carve:validate_source"][0] == PASS
    assert statuses(ok)["carve:check_destination"][0] == PASS
    assert all(s.status == PLANNED for s in ok.steps[2:])
    assert ok.dry_run is True
    plain = tmp_path / "plain"
    plain.mkdir()
    bad = promote(plain, dest, dry_run=True)
    assert statuses(bad)["carve:validate_source"][0] == FAIL
    assert not os.path.lexists(dest)
    assert all(s.status == SKIP for s in bad.steps[1:])


def test_validate_source_requires_each_module_by_name(tmp_path):
    root = tmp_path / "s"
    write(root / "docker-compose.yml")
    write(root / "pyproject.toml")
    (root / ".git").mkdir()
    (root / "modules" / "core" / "src" / "delta").mkdir(parents=True)
    (root / "modules" / "other" / "src" / "delta").mkdir(parents=True)
    with pytest.raises(FileNotFoundError, match=r"modules/orchestrator/src/delta \(or src/app\)"):
        validate_source(root)
    (root / "modules" / "orchestrator" / "src" / "app").mkdir(parents=True)
    assert "s" in validate_source(root)


def test_validate_source_refuses_no_modules_and_missing_required_files(tmp_path):
    root = tmp_path / "s"
    (root / ".git").mkdir(parents=True)
    with pytest.raises(FileNotFoundError, match="docker-compose.yml"):
        validate_source(root)
    write(root / "docker-compose.yml")
    write(root / "pyproject.toml")
    with pytest.raises(FileNotFoundError, match="modules/core/src/delta"):
        validate_source(root)


def test_7_a_native_build_carves_without_a_move_or_a_rename(tmp_path, dest):
    root = make_build(tmp_path / "s" / "b-1", name="b-1", native=True)
    assert is_app_native(root)
    result = carve(root, dest)
    assert_ok(result)
    states = statuses(result)
    assert "nothing to move" in states["carve:move_packages"][1] or "no package" in states["carve:move_packages"][1]
    assert "nothing to rename" in states["carve:rename_namespace"][1]
    assert (dest / "scripts/run.py").read_text() == 'import app.core\nrun_in_container("delta", "pytest")\n'
    assert "  delta:\n" in (dest / "docker-compose.yml").read_text()
    assert (dest / "modules/core/src/app/core/__init__.py").is_file()


def test_move_packages_refuses_when_both_exist(tmp_path):
    root = make_build(tmp_path / "s" / "b-1", name="b-1")
    out = tmp_path / "d"
    carve(root, out, stop_after="carve:copy_tree")
    (out / "modules/core/src/app").mkdir()
    with pytest.raises(FileExistsError):
        pb.move_packages(root, out)


def test_verify_namespace_step_fails_listing_findings(tmp_path, dest):
    root = make_build(
        tmp_path / "s" / "b-1", name="b-1",
        files={"scripts/bad.py": 'p = base / "delta"\nimport delta\n'},
    )
    result = carve(root, dest)
    state = statuses(result)["carve:verify_namespace"]
    assert state[0] == FAIL and "scripts/bad.py" in state[1]
    assert statuses(result)["carve:git_init"][0] == SKIP


def test_verify_namespace_step_shows_the_first_eight_findings(tmp_path, dest):
    body = "".join(f"p{i} = delta.thing\n" for i in range(12))
    root = make_build(tmp_path / "s" / "b-1", name="b-1", files={"scripts/bad.py": body})
    state = statuses(carve(root, dest))["carve:verify_namespace"][1]
    assert state.count("scripts/bad.py:") == 8
    assert "scripts/bad.py:9:" not in state and "12 namespace finding(s)" in state


def test_18a_a_destination_without_a_compose_file_raises_naming_it(tmp_path, dest):
    out = tmp_path / "d"
    out.mkdir()
    with pytest.raises(FileNotFoundError, match="docker-compose.yml"):
        pb.rewrite_compose(tmp_path, out)


def test_18b_a_symlinked_compose_file_is_skipped_and_its_target_is_unchanged(tmp_path):
    out = tmp_path / "d"
    out.mkdir()
    target = write(tmp_path / "real.yml", "name: keep\n")
    os.symlink(target, out / "docker-compose.yml")
    detail = pb.rewrite_compose(tmp_path / "s", out)
    assert "docker-compose.yml" in detail and "symlink" in detail
    assert target.read_text() == "name: keep\n"
    assert (out / "docker-compose.yml").is_symlink()


def test_rewrite_compose_uses_the_first_compose_file_in_name_order(tmp_path):
    out = tmp_path / "d"
    write(out / "compose.yml", "name: x\n")
    write(out / "docker-compose.yaml", "name: y\n")
    pb.rewrite_compose(tmp_path / "s", out)
    assert (out / "docker-compose.yaml").read_text() == 'name: "d"\n'
    assert (out / "compose.yml").read_text() == "name: x\n"


def test_rewrite_gitignore_and_env_with_nothing_to_rewrite(tmp_path):
    out = tmp_path / "d"
    out.mkdir()
    assert "nothing" in pb.rewrite_gitignore(out)
    assert "nothing" in pb.rewrite_env(out)
    assert not (out / ".env").exists() and not (out / ".gitignore").exists()


# ---- the shape (§8) -----------------------------------------------------------------------------


def test_8_without_a_parent_the_step_names_equal_the_table_in_order(tmp_path):
    expected = [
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
    steps = build_steps(tmp_path / "s", tmp_path / "d")
    assert [s.name for s in steps] == expected
    with_parent = [s.name for s in build_steps(tmp_path / "s", tmp_path / "d", tmp_path / "p")]
    assert [n for n in with_parent if n != "carve:check_carry" and not n.startswith("carry:")] == expected
    assert [s.name for s in steps if s.readonly] == ["carve:validate_source", "carve:check_destination"]
    assert list(PYPROJECT_PATHS) == ["pyproject.toml", "modules/core/pyproject.toml", "modules/orchestrator/pyproject.toml"]


# ---- the seal (§12) -----------------------------------------------------------------------------


@pytest.fixture
def carved(source, dest):
    assert_ok(carve(source, dest))
    return dest


def seal(dest):
    return pb.commit_lockfiles(dest)


def commit_subjects(dest):
    return git(dest, "log", "--format=%s").stdout.splitlines()


def test_12a_no_lockfile_commits_nothing(carved):
    assert seal(carved) == "no lockfiles present — nothing to commit"
    assert len(commit_subjects(carved)) == 1


def test_12b_one_lockfile_is_committed_alone(carved):
    write(carved / "modules/core/poetry.lock", "lock\n")
    write(carved / "other.txt", "unstaged and not ours\n")
    git(carved, "add", "other.txt")
    assert seal(carved) == "committed 1: modules/core/poetry.lock"
    assert commit_subjects(carved)[0] == "chore: add poetry.lock files from promotion"
    assert git(carved, "show", "--name-only", "--format=", "HEAD").stdout.split() == ["modules/core/poetry.lock"]
    assert git(carved, "status", "--porcelain").stdout.strip() == "A  other.txt"


def test_12c_a_rerun_is_a_no_change(carved):
    write(carved / "modules/core/poetry.lock", "lock\n")
    seal(carved)
    count = len(commit_subjects(carved))
    assert seal(carved) == "lockfiles already committed — no change"
    assert len(commit_subjects(carved)) == count


def test_12d_both_lockfiles(carved):
    write(carved / "poetry.lock", "lock\n")
    write(carved / "modules/core/poetry.lock", "lock\n")
    assert seal(carved) == "committed 2: modules/core/poetry.lock, poetry.lock"


def test_12e_an_ignored_lockfile_is_never_forced(carved):
    write(carved / ".gitignore", "*.lock\n")
    git(carved, "add", ".gitignore")
    git(carved, "commit", "-m", "ignore locks")
    write(carved / "poetry.lock", "lock\n")
    before = commit_subjects(carved)
    with pytest.raises(RuntimeError, match="git add"):
        seal(carved)
    assert commit_subjects(carved) == before
    assert git(carved, "ls-files", "poetry.lock").stdout == ""


def test_12_the_seal_adds_the_present_lockfiles_only_and_never_forces(carved, boundary):
    write(carved / "poetry.lock", "lock\n")
    boundary.calls.clear()
    seal(carved)
    add = [a for a, _ in boundary.calls if a[:2] == ["git", "add"]]
    assert add == [["git", "add", "--", "poetry.lock"]]
    assert not any("-f" in a or "--force" in a for a, _ in boundary.calls)


# ---- the destination and the source (§13) -------------------------------------------------------


@pytest.fixture
def seen_steps(monkeypatch):
    seen = {}

    def fake(source, dest, parent=None):
        seen.update(source=source, dest=dest, parent=parent)
        return []

    monkeypatch.setattr(pb, "build_steps", fake)
    return seen


def test_13a_a_tilde_destination_is_expanded(seen_steps, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home-x"))
    promote(tmp_path, "~/de-99")
    assert seen_steps["dest"] == tmp_path / "home-x" / "de-99"


def test_13b_a_relative_destination_is_absolute_against_the_cwd_with_dots_collapsed(
    seen_steps, monkeypatch, tmp_path
):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    promote(tmp_path, "../out/./de-99")
    assert seen_steps["dest"] == Path(os.path.abspath(work / ".." / "out" / "de-99"))
    assert seen_steps["dest"].is_absolute() and ".." not in seen_steps["dest"].parts


def test_13d_a_relative_source_and_parent_are_resolved_against_the_cwd(seen_steps, monkeypatch, tmp_path):
    work = tmp_path / "work"
    (work / "b").mkdir(parents=True)
    monkeypatch.chdir(work)
    promote("b", "d", parent=".")
    assert seen_steps["source"] == (work / "b").resolve()
    assert seen_steps["parent"] == work.resolve()
    assert seen_steps["dest"] == work / "d"


def test_13e_an_absolute_destination_with_dotdot_after_a_symlink_is_not_collapsed(seen_steps, tmp_path):
    (tmp_path / "x" / "elsewhere").mkdir(parents=True)
    os.symlink(tmp_path / "x" / "elsewhere", tmp_path / "x" / "link")
    given = f"{tmp_path}/x/link/../de-99"
    promote(tmp_path, given)
    assert str(seen_steps["dest"]) == given
    assert seen_steps["dest"] != tmp_path / "x" / "de-99"


def test_13e_the_destination_is_never_resolved(source, tmp_path, monkeypatch):
    real = tmp_path / "real-out"
    real.mkdir()
    os.symlink(real, tmp_path / "linked-out")
    seen = {}
    monkeypatch.setattr(pb, "build_steps", lambda s, d, p=None: seen.update(dest=d) or [])
    promote(source, tmp_path / "linked-out" / "de-99")
    assert seen["dest"] == tmp_path / "linked-out" / "de-99"


def test_13g_a_relative_source_link_and_parent_link_are_handed_over_resolved(seen_steps, monkeypatch, tmp_path):
    work = tmp_path / "work"
    (work / "data" / "b-7").mkdir(parents=True)
    os.symlink("b-7", work / "data" / "latest")
    (work / "fw").mkdir()
    os.symlink("fw", work / "plink")
    monkeypatch.chdir(work)
    promote("data/latest", "d", parent="plink")
    assert seen_steps["source"] == (work / "data" / "b-7").resolve()
    assert seen_steps["source"].name == "b-7"
    assert seen_steps["parent"] == (work / "fw").resolve()


def test_promote_forwards_its_options_to_the_runner(source, dest):
    seen = []
    result = promote(source, dest, dry_run=True, stop_after="carve", resume_from="carve:check_destination",
                     on_step=seen.append)
    assert seen == result.steps
    assert [s.status for s in result.steps][:3] == [SKIP, PASS, PLANNED]
    assert result.steps[-1].detail == "after --stop-after carve"


def test_a_parent_adds_only_the_carry_steps_and_the_m2_steps_are_never_refused(source, dest):
    result = promote(source, dest, dry_run=True, parent=source.parent / "no-such-parent")
    m2 = [s for s in result.steps if s.name != "carve:check_carry" and not s.name.startswith("carry:")]
    assert len(m2) == 18 and len(result.steps) == 22
    assert all(s.status != FAIL for s in m2)
