"""The promotion executor: `promote build` (DeltaConsolePromote §4.2).

Carves a completed build into a clean next-parent tree: only tracked files travel (plus `.env`),
the build's run state stays behind, the `delta.*` packages move to `app.*` and the namespace is
renamed by five narrow rules (never a blanket `delta` → `app`), an independent AST walk verifies
the rename, the configuration is repointed at the destination, and the tree gets a fresh git
history. The wire phase installs and imports it on the host and in its container; the seal commits
the lockfiles the wire produced. Given a parent, the carry (§4.4) brings the parent's hard assets
forward by its `hard-assets.toml`, commits them with the `Promoted-Build` trailer, and restarts the
container. The source and the parent are never written.
"""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import time
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Iterator

from delta_console.assets import (
    MANIFEST_FILENAME,
    CarryPlan,
    check_assets,
    classify,
    load_manifest,
    plan_carry,
    tracked_paths,
)
from delta_console.steps import RunResult, Step, StepResult, run_steps

# --------------------------------------------------------------------------------------------
# The profile constants (§4.2.2)
# --------------------------------------------------------------------------------------------

MODULES = ("core", "orchestrator")
_PROMOTED_PACKAGES = ("core", "orchestrator")
_PACKAGE_DIRS = ("core", "orchestrator", "cli")
_RENAME_DIRS = ("modules", "scripts")
_RENAME_FILES = ("CLAUDE.md", "README.md")
_RENAME_SUFFIXES = (".py", ".md")
_REQUIRED_IN_SOURCE = ("docker-compose.yml", "pyproject.toml")
_COMPOSE_FILE_NAMES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")
_BUILD_RUN_STATE_FILES = (".ai/foreman_state.json", ".ai/RETROSPECTIVE.md")
_BUILD_RUN_STATE_DIRS = (".ai/milestones/", ".ai/synthesis/")
_BUILD_RUN_LOG_RE = re.compile(r"\.claude/[^/]+\.jsonl")
_POETRY_TIMEOUT = 900
_DOCKER_TIMEOUT = 1800
_CONTAINER_UP_TIMEOUT = 120
PROMOTED_BUILD_TRAILER = "Promoted-Build"
PYPROJECT_PATHS = (
    "pyproject.toml",
    "modules/core/pyproject.toml",
    "modules/orchestrator/pyproject.toml",
)

_GIT_TIMEOUT = 120
_IMPORT_CHECK = "import app.core; import app.orchestrator; print('OK')"
_GENESIS_SUBJECT = "feat: promote {source} to {dest}"
_SEAL_SUBJECT = "chore: add poetry.lock files from promotion"
_CARRY_SUBJECT = "chore: carry the hard assets forward from {parent}@{sha}"
_PARENT_WINS_HEADING = "Parent wins (overwrote the build's copy):"
_BUILD_KEPT_HEADING = "Build kept (differs from the parent; the build's copy stays):"
_DIRECTIVES_DIR = ".ai/_directives"
_DIRECTIVES_COUNT = "ls -A /app/.ai/_directives | wc -l"
_MAX_REPORTED_FINDINGS = 8

# The container poll's clock and sleep, module-level so a test can fake them.
_clock: Callable[[], float] = time.monotonic
_sleep: Callable[[float], None] = time.sleep
_POLL_INTERVAL = 2


# --------------------------------------------------------------------------------------------
# Run state and nativeness
# --------------------------------------------------------------------------------------------


def is_build_run_state(rel: str) -> bool:
    """True for a build's run state: the cursor, the log, milestones, synthesis, run logs."""
    return (
        rel in _BUILD_RUN_STATE_FILES
        or any(rel.startswith(prefix) for prefix in _BUILD_RUN_STATE_DIRS)
        or _BUILD_RUN_LOG_RE.fullmatch(rel) is not None
    )


def is_app_native(root: Path) -> bool:
    """True when every module holds `src/app` and none holds `src/delta`."""
    root = Path(root)
    return all(
        (root / "modules" / m / "src" / "app").is_dir()
        and not (root / "modules" / m / "src" / "delta").is_dir()
        for m in MODULES
    )


_CARVED_PACKAGE_RE = re.compile(r"^modules/([^/]+)/src/(delta|app)/(.*)$", re.S)


def _carved_name(rel: str, native: bool) -> str:
    """Where the carve puts the tracked `rel`: `src/delta/` → `src/app/` for a `delta.*` build."""
    if native:
        return rel
    match = _CARVED_PACKAGE_RE.match(rel)
    if match and match.group(1) in MODULES and match.group(2) == "delta":
        return f"modules/{match.group(1)}/src/app/{match.group(3)}"
    return rel


def carved_paths(source: Path) -> list[str]:
    """The source's tracked paths, run state left out, named as the carve writes them."""
    source = Path(source)
    tracked = tracked_paths(source)
    native = is_app_native(source)
    return sorted(_carved_name(rel, native) for rel in tracked if not is_build_run_state(rel))


def carved_file(source: Path) -> Callable[[str], Path]:
    """`carved_paths`' inverse for reading bytes: a carved `src/app/` path read at `src/delta/`."""
    source = Path(source)
    native = is_app_native(source)

    def locate(rel: str) -> Path:
        if not native:
            match = _CARVED_PACKAGE_RE.match(rel)
            if match and match.group(1) in MODULES and match.group(2) == "app":
                return source / "modules" / match.group(1) / "src" / "delta" / match.group(3)
        return source / rel

    return locate


# --------------------------------------------------------------------------------------------
# The namespace rename (§4.2.3)
# --------------------------------------------------------------------------------------------

_RENAME_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bdelta\.(" + "|".join(_PROMOTED_PACKAGES) + r")\b"), r"app.\1"),
    (re.compile(r"(/\s*)([\"'])delta\2"), r"\1\2app\2"),
    (re.compile(r"\bsrc/delta\b"), "src/app"),
    (re.compile(r"\bdelta/(" + "|".join(_PACKAGE_DIRS) + r")\b"), r"app/\1"),
    (re.compile(r"(\.(?:startswith|endswith)\()([\"'])delta(\.?)\2"), r"\1\2app\3\2"),
)


def apply_namespace_rename(text: str) -> str:
    for pattern, replacement in _RENAME_RULES:
        text = pattern.sub(replacement, text)
    return text


def _regular_files_under(root: Path, top: str, suffixes: tuple[str, ...]) -> list[Path]:
    """Regular files (never symlinks, never through one) under `root/top` with a listed suffix."""
    base = root / top
    if base.is_symlink() or not base.is_dir():
        return []
    found: list[Path] = []
    for dirpath, _dirnames, filenames in os.walk(base, followlinks=False):
        for filename in filenames:
            path = Path(dirpath) / filename
            if path.suffix in suffixes and not path.is_symlink() and path.is_file():
                found.append(path)
    return sorted(found)


def iter_rename_targets(root: Path) -> Iterator[Path]:
    """The files the rename rewrites: under `modules/` and `scripts/`, then the two root docs."""
    root = Path(root)
    for top in _RENAME_DIRS:
        yield from _regular_files_under(root, top, _RENAME_SUFFIXES)
    for name in _RENAME_FILES:
        path = root / name
        if not path.is_symlink() and path.is_file():
            yield path


def is_rename_target(rel: str) -> bool:
    """True when the relative path `rel` is one `iter_rename_targets` would yield."""
    if rel in _RENAME_FILES:
        return True
    path = PurePosixPath(rel)
    return bool(path.parts) and path.parts[0] in _RENAME_DIRS and path.suffix in _RENAME_SUFFIXES


# --------------------------------------------------------------------------------------------
# The independent AST verifier
# --------------------------------------------------------------------------------------------

_NAME = "delta"


class _Scope:
    def __init__(self, kind: str, parent: "_Scope | None") -> None:
        self.kind = kind
        self.parent = parent
        self.bound: set[str] = set()

    def covers(self, name: str) -> bool:
        """Python's lookup: this scope, then enclosing scopes, skipping enclosing class bodies."""
        scope: _Scope | None = self
        first = True
        while scope is not None:
            if (first or scope.kind != "class") and name in scope.bound:
                return True
            first = False
            scope = scope.parent
        return False


def _bind_arguments(arguments: ast.arguments, scope: _Scope) -> None:
    for arg in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs):
        scope.bound.add(arg.arg)
    if arguments.vararg is not None:
        scope.bound.add(arguments.vararg.arg)
    if arguments.kwarg is not None:
        scope.bound.add(arguments.kwarg.arg)


class _Collector:
    """One pass: the scopes and their bindings, every `delta` read, and the direct findings."""

    def __init__(self) -> None:
        self.reads: list[tuple[ast.Name, _Scope]] = []
        self.findings: list[tuple[int, str]] = []

    def visit(self, node: ast.AST, scope: _Scope) -> None:
        method = getattr(self, f"_visit_{type(node).__name__}", None)
        if method is not None:
            method(node, scope)
        else:
            self._check(node)
            self.children(node, scope)

    def children(self, node: ast.AST, scope: _Scope) -> None:
        for child in ast.iter_child_nodes(node):
            self.visit(child, scope)

    def many(self, nodes: Iterable[ast.AST | None], scope: _Scope) -> None:
        for node in nodes:
            if node is not None:
                self.visit(node, scope)

    # -- direct findings -----------------------------------------------------------------------

    def _check(self, node: ast.AST) -> None:
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "delta/" in node.value or "/delta" in node.value:
                self.findings.append((line, f"string {node.value!r} names a delta path"))
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            if _is_delta(node.left) or _is_delta(node.right):
                self.findings.append((line, '"delta" joined with /'))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if any(_is_delta(arg) for arg in node.args):
                self.findings.append((line, f'"delta" passed to the method .{node.func.attr}()'))

    # -- bindings and scopes -------------------------------------------------------------------

    def _visit_Name(self, node: ast.Name, scope: _Scope) -> None:
        if isinstance(node.ctx, ast.Load):
            if node.id == _NAME:
                self.reads.append((node, scope))
        else:
            scope.bound.add(node.id)

    def _visit_Import(self, node: ast.Import, scope: _Scope) -> None:
        for alias in node.names:
            if alias.name == _NAME or alias.name.startswith(_NAME + "."):
                self.findings.append((node.lineno, f"import {alias.name}"))
            scope.bound.add(alias.asname or alias.name.split(".", 1)[0])

    def _visit_ImportFrom(self, node: ast.ImportFrom, scope: _Scope) -> None:
        module = node.module or ""
        if node.level == 0 and (module == _NAME or module.startswith(_NAME + ".")):
            self.findings.append((node.lineno, f"from {module} import"))
        for alias in node.names:
            if alias.name != "*":
                scope.bound.add(alias.asname or alias.name)

    def _visit_ExceptHandler(self, node: ast.ExceptHandler, scope: _Scope) -> None:
        if node.name:
            scope.bound.add(node.name)
        self.children(node, scope)

    def _visit_MatchAs(self, node: ast.AST, scope: _Scope) -> None:
        if getattr(node, "name", None):
            scope.bound.add(node.name)
        self.children(node, scope)

    def _visit_MatchStar(self, node: ast.AST, scope: _Scope) -> None:
        self._visit_MatchAs(node, scope)

    def _visit_MatchMapping(self, node: ast.AST, scope: _Scope) -> None:
        if getattr(node, "rest", None):
            scope.bound.add(node.rest)
        self.children(node, scope)

    def _function(self, node: ast.AST, scope: _Scope, body: list[ast.AST]) -> None:
        arguments = node.args
        # Defaults, annotations and decorators are evaluated in the enclosing scope.
        self.many(arguments.defaults, scope)
        self.many(arguments.kw_defaults, scope)
        self.many(getattr(node, "decorator_list", []), scope)
        for arg in (
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
            arguments.vararg,
            arguments.kwarg,
        ):
            if arg is not None and arg.annotation is not None:
                self.visit(arg.annotation, scope)
        if getattr(node, "returns", None) is not None:
            self.visit(node.returns, scope)
        inner = _Scope("function", scope)
        _bind_arguments(arguments, inner)
        self.many(body, inner)

    def _visit_FunctionDef(self, node: ast.FunctionDef, scope: _Scope) -> None:
        scope.bound.add(node.name)
        self._function(node, scope, node.body)

    def _visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef, scope: _Scope) -> None:
        self._visit_FunctionDef(node, scope)  # type: ignore[arg-type]

    def _visit_Lambda(self, node: ast.Lambda, scope: _Scope) -> None:
        self._function(node, scope, [node.body])

    def _visit_ClassDef(self, node: ast.ClassDef, scope: _Scope) -> None:
        scope.bound.add(node.name)
        self.many(node.decorator_list, scope)
        self.many(node.bases, scope)
        self.many(node.keywords, scope)
        inner = _Scope("class", scope)
        self.many(node.body, inner)

    def _comprehension(self, node: ast.AST, scope: _Scope, results: list[ast.AST]) -> None:
        generators = node.generators
        # The first iterable is evaluated in the enclosing scope.
        self.visit(generators[0].iter, scope)
        inner = _Scope("comprehension", scope)
        for index, generator in enumerate(generators):
            self.visit(generator.target, inner)
            if index:
                self.visit(generator.iter, inner)
            self.many(generator.ifs, inner)
        self.many(results, inner)

    def _visit_ListComp(self, node: ast.ListComp, scope: _Scope) -> None:
        self._comprehension(node, scope, [node.elt])

    def _visit_SetComp(self, node: ast.SetComp, scope: _Scope) -> None:
        self._comprehension(node, scope, [node.elt])

    def _visit_GeneratorExp(self, node: ast.GeneratorExp, scope: _Scope) -> None:
        self._comprehension(node, scope, [node.elt])

    def _visit_DictComp(self, node: ast.DictComp, scope: _Scope) -> None:
        self._comprehension(node, scope, [node.key, node.value])

    # Constants, joins and calls are checked, then walked, through the default path.


def _is_delta(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value == _NAME


def _file_findings(path: Path, rel: str) -> list[str]:
    try:
        tree = ast.parse(path.read_bytes(), filename=rel)
    except (SyntaxError, ValueError) as exc:
        return [f"{rel}: unparseable ({exc})"]
    collector = _Collector()
    module = _Scope("module", None)
    collector.many(tree.body, module)
    found = list(collector.findings)
    for node, scope in collector.reads:
        if not scope.covers(_NAME):
            found.append((node.lineno, "reads `delta`, unbound in its scope"))
    return [f"{rel}:{line}: {reason}" for line, reason in sorted(found, key=lambda f: f[0])]


def _listed_py_file(root: Path, raw: str) -> Path | None:
    """`root/raw` when it is a regular `.py` file under `_RENAME_DIRS`, reached through no link."""
    rel = PurePosixPath(raw)
    if rel.is_absolute():
        try:
            rel = PurePosixPath(Path(raw).relative_to(root).as_posix())
        except ValueError:
            return None
    if not rel.parts or rel.parts[0] not in _RENAME_DIRS or rel.suffix != ".py" or ".." in rel.parts:
        return None
    path = root
    for part in rel.parts:
        path = path / part
        if path.is_symlink():
            return None
    return path if path.is_file() else None


def verify_namespace(root: Path, paths: Iterable[str] | None = None) -> list[str]:
    """Every `delta` namespace reference left in the `.py` files under `_RENAME_DIRS`, by AST."""
    root = Path(root)
    if paths is None:
        files = [path for top in _RENAME_DIRS for path in _regular_files_under(root, top, (".py",))]
    else:
        listed = {_listed_py_file(root, str(raw)) for raw in paths}
        files = sorted(path for path in listed if path is not None)
    findings: list[str] = []
    for path in files:
        findings.extend(_file_findings(path, path.relative_to(root).as_posix()))
    return findings


# --------------------------------------------------------------------------------------------
# The pure text rewriters (§4.2.4)
# --------------------------------------------------------------------------------------------


def rewrite_pyproject_text(text: str, source_name: str, dest_name: str) -> str:
    """`{include = "delta"` → `"app"`, the template name, and a whole-value `name` only."""
    text = text.replace('{include = "delta"', '{include = "app"')
    text = text.replace("{{PROJECT_NAME}}", dest_name)
    return re.sub(
        r"^(\s*name\s*=\s*)([\"'])" + re.escape(source_name) + r"\2[ \t]*$",
        lambda match: f"{match.group(1)}{match.group(2)}{dest_name}{match.group(2)}",
        text,
        flags=re.M,
    )


_COMPOSE_NAME_RE = re.compile(r"^name:.*$", re.M)
_SOCKET = "/var/run/docker.sock"
_DATA_MOUNT = ":/app/data"


def rewrite_compose_text(
    text: str, source: Path | str, dest: Path | str, name: str | None = None
) -> tuple[str, list[str]]:
    """Name the stack, repoint the source's path, and inject the data mount if none exists."""
    notes: list[str] = []
    compose_name = name if name is not None else Path(dest).name
    text, renamed = _COMPOSE_NAME_RE.subn(lambda _m: f'name: "{compose_name}"', text)
    if renamed:
        notes.append(f'name: "{compose_name}"')
    source_text, dest_text = str(source), str(dest)
    if source_text and source_text in text:
        text = text.replace(source_text, dest_text)
        notes.append(f"{source_text} repointed to {dest_text}")
    if _DATA_MOUNT not in text:
        mount = f"{dest_text}/data:/app/data"
        lines = text.splitlines(keepends=True)
        for index, line in enumerate(lines):
            if _SOCKET in line:
                indent = line[: len(line) - len(line.lstrip(" \t"))]
                lines.insert(index, f"{indent}- {mount}\n")
                text = "".join(lines)
                notes.append(f"injected {mount} before the docker socket line")
                break
        else:
            notes.append(f"WARNING: no {_SOCKET} line — the {mount} mount was not injected")
    return text, notes


def rewrite_gitignore_text(text: str) -> str:
    """Drop every line that is exactly `poetry.lock`, so the seal can commit the lockfiles."""
    return "".join(
        line for line in text.splitlines(keepends=True) if line.rstrip("\r\n") != "poetry.lock"
    )


# --------------------------------------------------------------------------------------------
# The subprocess and environment helpers
# --------------------------------------------------------------------------------------------


def _completed(
    cmd: list[str] | str,
    *,
    timeout: float,
    cwd: Path | None,
    env: dict[str, str] | None,
    shell: bool,
) -> subprocess.CompletedProcess:
    result = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        shell=shell,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if result.returncode != 0:
        cmd_str = cmd if isinstance(cmd, str) else " ".join(str(part) for part in cmd)
        stderr = (result.stderr or "").strip()
        tail = (stderr or (result.stdout or "").strip())[-400:]
        raise RuntimeError(f"`{cmd_str}` exited {result.returncode}: {tail}")
    return result


def run(
    cmd: list[str] | str,
    *,
    timeout: int,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    shell: bool = False,
) -> str:
    """Run `cmd` with `stdin` closed; the stripped stdout, or RuntimeError on a non-zero exit."""
    return _completed(cmd, timeout=timeout, cwd=cwd, env=env, shell=shell).stdout.strip()


def _host_env() -> dict[str, str]:
    """The caller's environment without an activated virtualenv."""
    env = dict(os.environ)
    venv = env.pop("VIRTUAL_ENV", None)
    env.pop("POETRY_ACTIVE", None)
    if venv and "PATH" in env:
        venv_bin = os.path.normpath(os.path.join(venv, "bin"))
        env["PATH"] = os.pathsep.join(
            entry for entry in env["PATH"].split(os.pathsep) if os.path.normpath(entry) != venv_bin
        )
    return env


def _compose_env(dest: Path) -> dict[str, str]:
    """The caller's environment with `HOST_PROJECT_ROOT` set to the destination, resolved."""
    env = dict(os.environ)
    env["HOST_PROJECT_ROOT"] = str(Path(dest).resolve())
    return env


def _compose_name(root: Path) -> str:
    for filename in _COMPOSE_FILE_NAMES:
        path = root / filename
        if not path.is_file():
            continue
        match = re.search(r"^name:[ \t]*(.*?)[ \t]*$", path.read_text(encoding="utf-8"), re.M)
        if match is None:
            continue
        value = match.group(1)
        if value[:1] in ("'", '"'):
            end = value.find(value[0], 1)
            value = value[1:end] if end > 0 else value[1:]
        else:
            value = value.split(" #")[0].strip()
        if value:
            return value
    return root.name


def poll_container_up(root: Path, timeout: int = _CONTAINER_UP_TIMEOUT) -> bool:
    """Poll `docker ps` every 2s until the stack's `delta` service is Up, within `timeout`."""
    root = Path(root)
    name = _compose_name(root)
    argv = [
        "docker",
        "ps",
        "--filter",
        f"label=com.docker.compose.project={name}",
        "--filter",
        "label=com.docker.compose.service=delta",
        "--format",
        "{{.Status}}",
    ]
    started = _clock()
    while True:
        remaining = timeout - (_clock() - started)
        if remaining <= 0:
            return False
        try:
            status = run(argv, timeout=remaining, env=_compose_env(root))
        except subprocess.TimeoutExpired:
            return False
        except RuntimeError:
            status = ""  # a non-zero probe is never Up, whatever it printed
        if status.startswith("Up"):
            return True
        remaining = timeout - (_clock() - started)
        if remaining <= 0:
            return False
        _sleep(min(_POLL_INTERVAL, remaining))


# --------------------------------------------------------------------------------------------
# The public step helpers (reused by DeltaConsoleRelease)
# --------------------------------------------------------------------------------------------


def validate_source(source: Path) -> str:
    """Refuse a source that is not a git repo, lacks a required file, or lacks a module package."""
    source = Path(source)
    if not (source / ".git").exists():
        raise FileNotFoundError(f"source {source} is not a git repository (no .git)")
    for name in _REQUIRED_IN_SOURCE:
        if not (source / name).is_file():
            raise FileNotFoundError(f"source {source} has no {name}")
    for m in MODULES:
        src = source / "modules" / m / "src"
        if not ((src / "delta").is_dir() or (src / "app").is_dir()):
            raise FileNotFoundError(f"source {source} has no modules/{m}/src/delta or src/app")
    namespace = "app.*-native" if is_app_native(source) else "delta.*"
    return f"{source} ({namespace})"


def _last_line(output: str) -> str:
    lines = [line for line in output.splitlines() if line.strip()]
    return lines[-1].strip() if lines else "ok"


def host_poetry_install(dest: Path) -> str:
    output = run(
        ["poetry", "install", "--no-interaction"],
        cwd=Path(dest),
        env=_host_env(),
        timeout=_POETRY_TIMEOUT,
    )
    return f"poetry install: {_last_line(output)}"


def docker_rebuild(dest: Path) -> str:
    dest = Path(dest)
    run(["docker", "compose", "down"], cwd=dest, env=_compose_env(dest), timeout=_DOCKER_TIMEOUT)
    run(
        ["docker", "compose", "up", "-d", "--build"],
        cwd=dest,
        env=_compose_env(dest),
        timeout=_DOCKER_TIMEOUT,
    )
    if not poll_container_up(dest, timeout=_CONTAINER_UP_TIMEOUT):
        raise RuntimeError(
            f"the delta container did not come Up within {_CONTAINER_UP_TIMEOUT}s"
        )
    return "down; up -d --build; delta Up"


def container_poetry_install(dest: Path, module: str) -> str:
    # `docker compose exec -T delta bash -c '…' < /dev/null`: `run` closes stdin itself.
    output = run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "delta",
            "bash",
            "-c",
            f"cd /app/modules/{module} && poetry install --no-interaction",
        ],
        cwd=Path(dest),
        env=_compose_env(Path(dest)),
        timeout=_POETRY_TIMEOUT,
    )
    return f"{module}: {_last_line(output)}"


def verify_host_import(dest: Path) -> str:
    output = run(
        ["poetry", "run", "python3", "-c", _IMPORT_CHECK],
        cwd=Path(dest),
        env=_host_env(),
        timeout=_POETRY_TIMEOUT,
    )
    return f"host import: {_last_line(output)}"


def verify_container_import(dest: Path) -> str:
    output = run(
        ["docker", "compose", "exec", "-T", "delta", "python3", "-c", _IMPORT_CHECK],
        cwd=Path(dest),
        env=_compose_env(Path(dest)),
        timeout=_POETRY_TIMEOUT,
    )
    return f"container import: {_last_line(output)}"


# --------------------------------------------------------------------------------------------
# The carve steps
# --------------------------------------------------------------------------------------------


def _git(args: list[str], cwd: Path) -> str:
    return run(["git", *args], cwd=cwd, timeout=_GIT_TIMEOUT)


def _check_destination(dest: Path) -> str:
    if not dest.parent.exists():
        raise FileNotFoundError(f"the destination's parent {dest.parent} does not exist")
    if os.path.lexists(dest):
        raise FileExistsError(f"destination {dest} already exists")
    return f"{dest} is free"


def _copy_entry(src: Path, target: Path) -> bool:
    """Copy one tracked path: a symlink as a link, a regular file with its mode; False if absent."""
    if os.path.islink(src):
        target.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(os.readlink(src), target)
        return True
    if src.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target, follow_symlinks=False)
        os.chmod(target, src.stat().st_mode & 0o777)
        return True
    return False


def _copy_tree(source: Path, dest: Path, parent: Path | None = None) -> str:
    listing = _completed(
        ["git", "ls-files", "-z"], timeout=_GIT_TIMEOUT, cwd=source, env=None, shell=False
    ).stdout
    tracked = [rel for rel in listing.split("\0") if rel]
    withheld: set[str] = set()
    from_parent: set[str] = set()
    if parent is not None:
        _carry_gate(parent)
        plan = _plan_against_build(parent, source)
        withheld = set(plan.exclude) | set(plan.remove)
        from_parent = set(plan.parent_wins)
    native = is_app_native(source)
    dest.mkdir(parents=True)  # never exist_ok: a carve never writes into an existing tree
    try:
        written = skipped = left_out = taken = 0
        for rel in tracked:
            if is_build_run_state(rel):
                skipped += 1
                continue
            carved = _carved_name(rel, native)
            if carved in withheld:
                left_out += 1
                continue
            if carved in from_parent:
                if _copy_entry(parent / carved, dest / rel):
                    written += 1
                    taken += 1
                continue
            if _copy_entry(source / rel, dest / rel):
                written += 1
        env_copied = ".env" not in tracked and _copy_entry(source / ".env", dest / ".env")
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    env_note = " + .env" if env_copied else ""
    detail = f"{written} tracked files{env_note}; {skipped} build run-state file(s) skipped"
    if parent is not None:
        detail += (
            f"; {left_out} left out by {parent.name}'s manifest; {taken} taken from {parent.name}"
        )
    return detail


def _move_packages(source: Path, dest: Path) -> str:
    if is_app_native(source):
        return "app.*-native — nothing to move"
    moved = []
    for m in MODULES:
        src = dest / "modules" / m / "src"
        old, new = src / "delta", src / "app"
        if os.path.lexists(old) and os.path.lexists(new):
            raise FileExistsError(f"modules/{m}/src holds both delta and app")
        if old.is_dir() and not old.is_symlink():
            old.rename(new)
            moved.append(f"modules/{m}/src/delta → app")
    return "; ".join(moved) if moved else "nothing to move"


def _rename_namespace(source: Path, dest: Path) -> str:
    if is_app_native(source):
        return "app.*-native — nothing to rename"
    total = changed = 0
    for path in iter_rename_targets(dest):
        total += 1
        text = path.read_text(encoding="utf-8")
        renamed = apply_namespace_rename(text)
        if renamed != text:
            path.write_text(renamed, encoding="utf-8")
            changed += 1
    return f"{changed} of {total} file(s) rewritten"


def _rewrite_pyproject(source: Path, dest: Path) -> str:
    rewritten = []
    for rel in PYPROJECT_PATHS:
        path = dest / rel
        if path.is_symlink() or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        new = rewrite_pyproject_text(text, source.name, dest.name)
        if new != text:
            path.write_text(new, encoding="utf-8")
            rewritten.append(rel)
    return f"rewrote {', '.join(rewritten)}" if rewritten else "no pyproject change"


_ENV_ROOT_RE = re.compile(r"^([ \t]*)HOST_PROJECT_ROOT=.*$", re.M)


def _rewrite_env(dest: Path) -> str:
    path = dest / ".env"
    if path.is_symlink():
        return ".env is a symlink — skipped, nothing written through it"
    if not path.exists():
        return "no .env file — skipped"
    text = path.read_text(encoding="utf-8")
    if not _ENV_ROOT_RE.search(text):
        return "no HOST_PROJECT_ROOT line in .env — nothing repointed"
    # A callable replacement writes the destination literally, backslashes included.
    path.write_text(
        _ENV_ROOT_RE.sub(lambda match: f"{match.group(1)}HOST_PROJECT_ROOT={dest}", text),
        encoding="utf-8",
    )
    return "HOST_PROJECT_ROOT repointed"


def _rewrite_compose(source: Path, dest: Path) -> str:
    for filename in _COMPOSE_FILE_NAMES:
        path = dest / filename
        if os.path.lexists(path):
            break
    else:
        raise FileNotFoundError(
            f"no compose file in {dest} (looked for {', '.join(_COMPOSE_FILE_NAMES)})"
        )
    if path.is_symlink():
        return f"{filename} is a symlink — skipped, nothing written through it"
    text, notes = rewrite_compose_text(path.read_text(encoding="utf-8"), source, dest)
    path.write_text(text, encoding="utf-8")
    return "; ".join([f"{filename} rewritten", *notes])


def _rewrite_gitignore(dest: Path) -> str:
    path = dest / ".gitignore"
    if path.is_symlink():
        return ".gitignore is a symlink — skipped, nothing written through it"
    if not path.is_file():
        return "no .gitignore — skipped"
    text = path.read_text(encoding="utf-8")
    new = rewrite_gitignore_text(text)
    path.write_text(new, encoding="utf-8")
    return "dropped poetry.lock" if new != text else "no poetry.lock line"


def _verify_namespace(dest: Path) -> str:
    findings = verify_namespace(dest)
    if findings:
        shown = "; ".join(findings[:_MAX_REPORTED_FINDINGS])
        more = len(findings) - _MAX_REPORTED_FINDINGS
        suffix = f"; … and {more} more" if more > 0 else ""
        raise RuntimeError(f"{len(findings)} delta namespace finding(s): {shown}{suffix}")
    return "no delta namespace reference left"


def _git_init(source: Path, dest: Path) -> str:
    _git(["init", "-b", "main"], dest)
    _git(["add", "-A"], dest)
    _git(["commit", "-m", _GENESIS_SUBJECT.format(source=source.name, dest=dest.name)], dest)
    return f"genesis commit {_git(['rev-parse', '--short', 'HEAD'], dest)} on main"


def _commit_lockfiles(dest: Path) -> str:
    candidates = ["poetry.lock", *(f"modules/{m}/poetry.lock" for m in MODULES)]
    present = sorted(rel for rel in candidates if (dest / rel).is_file())
    if not present:
        return "no lockfiles present — nothing to commit"
    _git(["add", "--", *present], dest)
    staged = sorted(
        _git(["diff", "--cached", "--name-only", "--", *present], dest).split("\n")
    )
    staged = [rel for rel in staged if rel]
    if not staged:
        return "lockfiles already committed — no change"
    _git(["commit", "-m", _SEAL_SUBJECT, "--", *staged], dest)
    return f"committed {len(staged)}: {', '.join(staged)}"


# --------------------------------------------------------------------------------------------
# The carry (§4.4)
# --------------------------------------------------------------------------------------------


def _git_raw(args: list[str], cwd: Path) -> str:
    """`git <args>` with `stdin` closed and the 120s bound; its stdout as it is, never stripped."""
    return _completed(["git", *args], timeout=_GIT_TIMEOUT, cwd=cwd, env=None, shell=False).stdout


def _carry_gate(parent: Path) -> None:
    """The parent's manifest has no finding, and the parent has no uncommitted tracked change."""
    report = check_assets(parent)
    if report.has_findings:
        listed = "; ".join(f"{finding.kind} {finding.subject}" for finding in report.findings)
        raise RuntimeError(
            f"the parent {parent.name} has {len(report.findings)} hard-asset finding(s): {listed}"
        )
    dirty = _git_raw(["status", "--porcelain", "--untracked-files=no"], parent)
    if dirty.strip():
        changed = "; ".join(line for line in dirty.splitlines() if line.strip())
        raise RuntimeError(f"the parent {parent.name} has uncommitted changes: {changed}")


def _plan_against_build(parent: Path, source: Path) -> CarryPlan:
    """The plan against the build as the carve will write it, its bytes read at `src/delta/`."""
    return plan_carry(
        parent,
        load_manifest(parent),
        tracked_paths(parent),
        source,
        carved_paths(source),
        other_file=carved_file(source),
    )


def _refuse_case_collisions(plan: CarryPlan) -> None:
    if plan.case_collisions:
        pairs = "; ".join(
            f"{path} (parent) vs {other} (build)" for path, other in plan.case_collisions
        )
        raise RuntimeError(
            f"{len(plan.case_collisions)} case collision(s) between the parent and the build: "
            f"{pairs}"
        )


def _nul_split(output: str) -> list[str]:
    return [item.strip("\n") for item in output.split("\0") if item.strip("\n")]


def _build_edits(source: Path) -> set[str]:
    """Every carved path a build commit changed after the build's first commit."""
    roots = _git_raw(["rev-list", "--max-parents=0", "HEAD"], source).split()
    if not roots:
        return set()
    log = _git_raw(["log", "-z", "--format=", "--name-only", f"{roots[-1]}..HEAD"], source)
    native = is_app_native(source)
    return {_carved_name(rel, native) for rel in _nul_split(log)}


def _check_carry(source: Path, parent: Path) -> str:
    _carry_gate(parent)
    rules = load_manifest(parent)
    plan = _plan_against_build(parent, source)
    _refuse_case_collisions(plan)
    edited = sorted(_build_edits(source) & set(plan.parent_wins))
    detail = f"{len(rules)} rule(s); preview against {source.name}: {plan.summary()}"
    if edited:
        detail += (
            f"; the parent's copy replaces {len(edited)} file(s) the build edited after "
            f"scaffolding: {', '.join(edited)}"
        )
    return detail


def _write_from_parent(parent: Path, dest: Path, rel: str) -> bool:
    """Write the parent's `rel` into `dest`, a link as a link; never through an existing path."""
    src, target = parent / rel, dest / rel
    if not os.path.lexists(src):
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(target):
        os.unlink(target)
    if os.path.islink(src):
        os.symlink(os.readlink(src), target)
    else:
        shutil.copyfile(src, target, follow_symlinks=False)
        os.chmod(target, src.stat().st_mode & 0o777)
    return True


def _literal(paths: Iterable[str]) -> list[str]:
    return [f":(literal){path}" for path in paths]


def _staged(dest: Path) -> list[tuple[str, str]]:
    """The index's entries against HEAD, as `(status, path)`, read with `--no-renames -z`."""
    fields = _git_raw(["diff", "--cached", "--name-status", "--no-renames", "-z"], dest).split("\0")
    entries: list[tuple[str, str]] = []
    for index in range(0, len(fields) - 1, 2):
        status, path = fields[index].strip("\n"), fields[index + 1]
        if status and path:
            entries.append((status[0], path))
    return entries


def _head_promoted(dest: Path, build: str) -> bool:
    trailers = _git_raw(
        ["log", "-1", f"--format=%(trailers:key={PROMOTED_BUILD_TRAILER},valueonly)"], dest
    )
    return build in [line.strip() for line in trailers.splitlines()]


def _carry_message(
    parent: Path,
    sha: str,
    build: str,
    plan: CarryPlan,
    staged: list[tuple[str, str]],
    rules: list,
    parent_paths: list[str],
) -> tuple[str, int, int]:
    added = sum(1 for status, _ in staged if status == "A")
    overwritten = sorted(path for status, path in staged if status in ("M", "T"))
    deleted = [path for status, path in staged if status == "D"]
    first = classify(deleted, rules)
    deleted_excluded = {
        path for path in deleted if first[path] is not None and first[path].promote == "exclude"
    }
    removed = len(deleted) - len(deleted_excluded)
    parent_own = set(parent_paths)
    excluded = len(deleted_excluded | {path for path in plan.exclude if path in parent_own})
    lines = [
        _CARRY_SUBJECT.format(parent=parent.name, sha=sha),
        "",
        f"Manifest {MANIFEST_FILENAME}: {added} carried, {len(plan.archive)} archived, "
        f"{len(plan.drop)} dropped, {excluded} excluded, {removed} removed; "
        f"{len(overwritten)} parent wins, {len(plan.build_kept)} build kept.",
    ]
    if overwritten:
        lines += ["", _PARENT_WINS_HEADING, *(f"- {path}" for path in overwritten)]
    if plan.build_kept:
        lines += ["", _BUILD_KEPT_HEADING, *(f"- {path}" for path in plan.build_kept)]
    lines += ["", f"{PROMOTED_BUILD_TRAILER}: {build}"]
    return "\n".join(lines), added, len(overwritten)


def _copy_assets(source: Path, dest: Path, parent: Path) -> str:
    _carry_gate(parent)
    rules = load_manifest(parent)
    parent_paths = tracked_paths(parent)
    dest_paths = tracked_paths(dest)
    plan = plan_carry(parent, rules, parent_paths, dest, dest_paths)
    _refuse_case_collisions(plan)
    build = source.name

    dest_tracked = set(dest_paths)
    doomed = sorted(set(plan.remove) | {path for path in plan.exclude if path in dest_tracked})
    if doomed:
        _git(["rm", "-q", "--", *_literal(doomed)], dest)
    for rel in sorted(set(plan.carry) | set(plan.parent_wins)):
        _write_from_parent(parent, dest, rel)
    _git(["add", "-u"], dest)
    if plan.carry:
        _git(["add", "-f", "--", *_literal(sorted(plan.carry))], dest)

    staged = _staged(dest)
    if not staged and _head_promoted(dest, build):
        return f"nothing to carry — {plan.summary()}"
    sha = _git(["rev-parse", "--short", "HEAD"], parent)
    message, added, overwritten = _carry_message(
        parent, sha, build, plan, staged, rules, parent_paths
    )
    _git(["commit", "-q", "--allow-empty", "-m", message], dest)
    return f"committed from {parent.name}@{sha}: {added} carried, {overwritten} parent wins"


def restart_container(dest: Path) -> str:
    """Restart the `delta` service and check it sees every `.ai/_directives` entry the host holds."""
    dest = Path(dest)
    run(
        ["docker", "compose", "restart", "delta"],
        cwd=dest,
        env=_compose_env(dest),
        timeout=_DOCKER_TIMEOUT,
    )
    if not poll_container_up(dest, timeout=_CONTAINER_UP_TIMEOUT):
        raise RuntimeError(
            f"the delta container did not come Up within {_CONTAINER_UP_TIMEOUT}s of the restart"
        )
    directives = dest / _DIRECTIVES_DIR
    if not directives.exists():
        return "container restarted"
    output = run(
        ["docker", "compose", "exec", "-T", "delta", "sh", "-c", _DIRECTIVES_COUNT],
        cwd=dest,
        env=_compose_env(dest),
        timeout=_POETRY_TIMEOUT,
    )
    host = len(list(directives.iterdir()))
    try:
        container = int(output.strip())
    except ValueError:
        raise RuntimeError(
            f"the container's count of {_DIRECTIVES_DIR} entries is not an integer: {output!r}"
        ) from None
    if container != host:
        raise RuntimeError(
            f"the container sees {container} entries of {_DIRECTIVES_DIR}, the host holds {host}: "
            "the mount is stale"
        )
    return f"container restarted; it sees all {host} entries of {_DIRECTIVES_DIR}"


def _step_check_references(dest: Path) -> str:
    """Report-only: the dangling-citation summary, or why it could not be checked; never fails."""
    from delta_console.references import find_dangling

    pointer = f"details: deltactl promote refs --framework-root {dest}"
    try:
        report = find_dangling(dest)
    except (OSError, RuntimeError) as exc:
        return f"references not checked: {exc} — {pointer}"
    return f"{report.summary()} — {pointer}"


# --------------------------------------------------------------------------------------------
# The step sequence and the entry point
# --------------------------------------------------------------------------------------------


def build_steps(source: Path, dest: Path, parent: Path | None = None) -> list[Step]:
    """The 18 steps, 11 `carve:`, 6 `wire:`, 1 `seal:`; given a parent, the carry steps too."""
    steps = [
        Step("carve:validate_source", lambda: validate_source(source), readonly=True),
        Step("carve:check_destination", lambda: _check_destination(dest), readonly=True),
        Step("carve:copy_tree", lambda: _copy_tree(source, dest, parent)),
        Step("carve:move_packages", lambda: _move_packages(source, dest)),
        Step("carve:rename_namespace", lambda: _rename_namespace(source, dest)),
        Step("carve:rewrite_pyproject", lambda: _rewrite_pyproject(source, dest)),
        Step("carve:rewrite_env", lambda: _rewrite_env(dest)),
        Step("carve:rewrite_compose", lambda: _rewrite_compose(source, dest)),
        Step("carve:rewrite_gitignore", lambda: _rewrite_gitignore(dest)),
        Step("carve:verify_namespace", lambda: _verify_namespace(dest)),
        Step("carve:git_init", lambda: _git_init(source, dest)),
        Step("wire:host_poetry_install", lambda: host_poetry_install(dest)),
        Step("wire:docker_rebuild", lambda: docker_rebuild(dest)),
        Step("wire:container_poetry_core", lambda: container_poetry_install(dest, "core")),
        Step(
            "wire:container_poetry_orchestrator",
            lambda: container_poetry_install(dest, "orchestrator"),
        ),
        Step("wire:verify_host_import", lambda: verify_host_import(dest)),
        Step("wire:verify_container_import", lambda: verify_container_import(dest)),
        Step("seal:commit_lockfiles", lambda: _commit_lockfiles(dest)),
    ]
    if parent is None:
        return steps
    steps.insert(
        2, Step("carve:check_carry", lambda: _check_carry(source, parent), readonly=True)
    )
    steps.append(Step("carry:copy_assets", lambda: _copy_assets(source, dest, parent)))
    steps.append(Step("carry:restart_container", lambda: restart_container(dest)))
    steps.append(
        Step("carry:check_references", lambda: _step_check_references(dest), readonly=False)
    )
    return steps


def _destination(dest: str | Path) -> Path:
    """`~` expanded; a relative destination made absolute LEXICALLY; never `.resolve()`d."""
    expanded = Path(dest).expanduser()
    if expanded.is_absolute():
        return expanded
    return Path(os.path.abspath(expanded))


def promote(
    source: str | Path,
    dest: str | Path,
    *,
    dry_run: bool = False,
    stop_after: str | None = None,
    resume_from: str | None = None,
    on_step: Callable[[StepResult], None] | None = None,
    parent: str | Path | None = None,
) -> RunResult:
    """Carve, wire and seal `source` into `dest`; given a `parent`, carry its hard assets."""
    source_path = Path(source).expanduser().resolve()
    dest_path = _destination(dest)
    parent_path = None if parent is None else Path(parent).expanduser().resolve()
    steps = build_steps(source_path, dest_path, parent_path)
    return run_steps(
        steps, dry_run=dry_run, stop_after=stop_after, resume_from=resume_from, on_step=on_step
    )
