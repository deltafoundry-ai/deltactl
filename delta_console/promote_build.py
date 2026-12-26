"""The promotion executor: carve a build into a new parent framework, wire it, and seal it.

Pure text rewriters, the namespace rename and its AST verifier, the shared subprocess runner, the
container poll, and the 18 steps `promote` runs through `delta_console.steps`. No factory Python is
imported: the factory is reached only through `git`, `poetry` and `docker compose`.
"""

import ast
import os
import re
import shutil
import stat
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath

from delta_console.assets import CarryPlan, check_assets, classify, load_manifest, plan_carry, tracked_paths
from delta_console.steps import RunResult, Step, StepResult, run_steps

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
_GIT_STEP_TIMEOUT = 120
_POLL_INTERVAL = 2
PROMOTED_BUILD_TRAILER = "Promoted-Build"
PYPROJECT_PATHS = (
    "pyproject.toml",
    "modules/core/pyproject.toml",
    "modules/orchestrator/pyproject.toml",
)

_IMPORT_CHECK = "import app.core; import app.orchestrator; print('OK')"
_SEAL_SUBJECT = "chore: add poetry.lock files from promotion"
_SYMLINK_ENV_NOTE = ".env is a symlink — skipped, nothing written through it"
_NO_HOST_ROOT_NOTE = "no HOST_PROJECT_ROOT line in .env — nothing repointed"


# ---------------------------------------------------------------------------------------------
# Run state
# ---------------------------------------------------------------------------------------------


def is_build_run_state(rel: str) -> bool:
    """True for a path the Foreman writes while it builds: it never travels into a parent."""
    return (
        rel in _BUILD_RUN_STATE_FILES
        or any(rel.startswith(prefix) for prefix in _BUILD_RUN_STATE_DIRS)
        or _BUILD_RUN_LOG_RE.fullmatch(rel) is not None
    )


# ---------------------------------------------------------------------------------------------
# The namespace rename
# ---------------------------------------------------------------------------------------------

_RENAME_RULES = (
    (re.compile(r"\bdelta\.(" + "|".join(_PROMOTED_PACKAGES) + r")\b"), r"app.\1"),
    (re.compile(r"(/\s*)([\"'])delta\2"), r"\1\2app\2"),
    (re.compile(r"\bsrc/delta\b"), "src/app"),
    (re.compile(r"\bdelta/(" + "|".join(_PACKAGE_DIRS) + r")\b"), r"app/\1"),
    (re.compile(r"(\.(?:startswith|endswith)\()([\"'])delta(\.?)\2"), r"\1\2app\3\2"),
)


def apply_namespace_rename(text: str) -> str:
    """The five rename rules, in contract order. Never a blanket `delta` -> `app`."""
    for pattern, replacement in _RENAME_RULES:
        text = pattern.sub(replacement, text)
    return text


def is_app_native(root: Path) -> bool:
    """`src/app` in every module and `src/delta` in none."""
    root = Path(root)
    return all((root / "modules" / m / "src" / "app").exists() for m in MODULES) and not any(
        (root / "modules" / m / "src" / "delta").exists() for m in MODULES
    )


def iter_rename_targets(root: Path) -> Iterator[Path]:
    """Regular files the rename rewrites: `.py`/`.md` under `modules/` and `scripts/` (sorted
    within each), then the root's `CLAUDE.md` and `README.md`. Never a symlink."""
    root = Path(root)
    for name in _RENAME_DIRS:
        top = root / name
        if top.is_symlink() or not top.is_dir():
            continue
        found: list[Path] = []
        for dirpath, _dirnames, filenames in os.walk(top, followlinks=False):
            for filename in filenames:
                path = Path(dirpath) / filename
                if path.suffix in _RENAME_SUFFIXES and not path.is_symlink() and path.is_file():
                    found.append(path)
        yield from sorted(found)
    for name in _RENAME_FILES:
        path = root / name
        if path.is_file() and not path.is_symlink():
            yield path


def is_rename_target(rel: str) -> bool:
    """Whether `rel` (a path relative to the root) is one `iter_rename_targets` yields."""
    parts = PurePosixPath(rel).parts
    if len(parts) == 1:
        return parts[0] in _RENAME_FILES
    return (
        len(parts) > 1
        and parts[0] in _RENAME_DIRS
        and PurePosixPath(rel).suffix in _RENAME_SUFFIXES
    )


# ---------------------------------------------------------------------------------------------
# The namespace verifier: an AST walk with Python's scoping
# ---------------------------------------------------------------------------------------------


class _Scope:
    __slots__ = ("kind", "bound")

    def __init__(self, kind: str, bound: set[str]) -> None:
        self.kind = kind
        self.bound = bound


def _arg_names(args: ast.arguments) -> set[str]:
    names = {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]}
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    return names


class _Collector(ast.NodeVisitor):
    """The names a scope's own statements bind, never descending into a nested scope."""

    def __init__(self) -> None:
        self.bound: set[str] = set()
        self.globals: set[str] = set()

    def _visit_def_exprs(self, args: ast.arguments) -> None:
        for default in [*args.defaults, *(d for d in args.kw_defaults if d is not None)]:
            self.visit(default)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.bound.add(node.name)
        for decorator in node.decorator_list:
            self.visit(decorator)
        self._visit_def_exprs(node.args)

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.bound.add(node.name)
        for expr in [*node.decorator_list, *node.bases, *(k.value for k in node.keywords)]:
            self.visit(expr)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._visit_def_exprs(node.args)

    def _comprehension(self, node: ast.AST) -> None:
        # A comprehension's targets are its own; only a walrus binds in the enclosing scope.
        for sub in ast.walk(node):
            if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                self.bound.add(sub.target.id)

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _comprehension  # type: ignore[assignment]

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.bound.add(node.id)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.bound.add(node.name)
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.asname:
                self.bound.add(alias.asname)
            else:
                top = alias.name.split(".")[0]
                if top != "delta":  # an import of `delta` is not a binding of it
                    self.bound.add(top)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            name = alias.asname or alias.name
            if name == "*" or (alias.asname is None and name == "delta"):
                continue
            self.bound.add(name)

    def visit_Global(self, node: ast.Global) -> None:
        self.globals.update(node.names)

    def visit_MatchAs(self, node: ast.AST) -> None:
        if getattr(node, "name", None):
            self.bound.add(node.name)  # type: ignore[attr-defined]
        self.generic_visit(node)

    visit_MatchStar = visit_MatchAs  # type: ignore[assignment]

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        if node.rest:
            self.bound.add(node.rest)
        self.generic_visit(node)


def _collect(body: list[ast.stmt]) -> set[str]:
    collector = _Collector()
    for statement in body:
        collector.visit(statement)
    return collector.bound - collector.globals


class _Checker(ast.NodeVisitor):
    def __init__(self) -> None:
        self.findings: set[tuple[int, str]] = set()
        self.stack: list[_Scope] = []

    def check(self, tree: ast.Module) -> list[tuple[int, str]]:
        self.stack = [_Scope("module", _collect(tree.body))]
        for statement in tree.body:
            self.visit(statement)
        return sorted(self.findings)

    def _flag(self, node: ast.AST, reason: str) -> None:
        self.findings.add((getattr(node, "lineno", 0), reason))

    def _is_bound(self, name: str) -> bool:
        innermost = len(self.stack) - 1
        for index in range(innermost, -1, -1):
            scope = self.stack[index]
            if scope.kind == "class" and index != innermost:
                continue  # a class body's names are not visible to a nested scope
            if name in scope.bound:
                return True
        return False

    # -- scopes ------------------------------------------------------------------------------

    def _visit_arg_exprs(self, args: ast.arguments) -> None:
        every = [*args.posonlyargs, *args.args, *args.kwonlyargs]
        if args.vararg:
            every.append(args.vararg)
        if args.kwarg:
            every.append(args.kwarg)
        for arg in every:
            if arg.annotation is not None:
                self.visit(arg.annotation)
        for default in [*args.defaults, *(d for d in args.kw_defaults if d is not None)]:
            self.visit(default)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        self._visit_arg_exprs(node.args)
        if node.returns is not None:
            self.visit(node.returns)
        self.stack.append(_Scope("function", _arg_names(node.args) | _collect(node.body)))
        try:
            for statement in node.body:
                self.visit(statement)
        finally:
            self.stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for expr in [*node.decorator_list, *node.bases, *(k.value for k in node.keywords)]:
            self.visit(expr)
        self.stack.append(_Scope("class", _collect(node.body)))
        try:
            for statement in node.body:
                self.visit(statement)
        finally:
            self.stack.pop()

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._visit_arg_exprs(node.args)
        self.stack.append(_Scope("function", _arg_names(node.args)))
        try:
            self.visit(node.body)
        finally:
            self.stack.pop()

    def _comprehension(self, node: ast.AST) -> None:
        generators: list[ast.comprehension] = node.generators  # type: ignore[attr-defined]
        self.visit(generators[0].iter)  # evaluated in the enclosing scope
        targets = {
            sub.id
            for gen in generators
            for sub in ast.walk(gen.target)
            if isinstance(sub, ast.Name)
        }
        self.stack.append(_Scope("function", targets))
        try:
            for index, gen in enumerate(generators):
                if index:
                    self.visit(gen.iter)
                for condition in gen.ifs:
                    self.visit(condition)
            if isinstance(node, ast.DictComp):
                self.visit(node.key)
                self.visit(node.value)
            else:
                self.visit(node.elt)  # type: ignore[attr-defined]
        finally:
            self.stack.pop()

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _comprehension  # type: ignore[assignment]

    # -- findings ----------------------------------------------------------------------------

    def visit_Name(self, node: ast.Name) -> None:
        if node.id == "delta" and isinstance(node.ctx, ast.Load) and not self._is_bound("delta"):
            self._flag(node, "`delta` is read but bound nowhere in scope (the package is `app`)")

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name == "delta" or alias.name.startswith("delta."):
                self._flag(node, f"imports `{alias.name}` (the package is `app`)")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        if node.level == 0 and (module == "delta" or module.startswith("delta.")):
            self._flag(node, f"imports from `{module}` (the package is `app`)")

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            found = [frag for frag in ("delta/", "/delta") if frag in node.value]
            if found:
                self._flag(node, "string constant contains " + " and ".join(f"`{f}`" for f in found))

    @staticmethod
    def _is_delta_literal(node: ast.AST) -> bool:
        return isinstance(node, ast.Constant) and node.value == "delta"

    def visit_BinOp(self, node: ast.BinOp) -> None:
        if isinstance(node.op, ast.Div):
            for side in (node.left, node.right):
                if self._is_delta_literal(side):
                    self._flag(side, 'the string "delta" is an operand of a `/` path join')
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Attribute):
            for arg in node.args:
                if self._is_delta_literal(arg):
                    self._flag(
                        arg, 'the string "delta" is a positional argument of a method call'
                    )
        self.generic_visit(node)


def _verify_file(root: Path, rel: str) -> list[str]:
    path = root / rel
    try:
        tree = ast.parse(path.read_bytes(), filename=rel)
    except (SyntaxError, ValueError, UnicodeDecodeError, RecursionError) as exc:
        message = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        return [f"{rel}: unparseable ({message})"]
    return [f"{rel}:{line}: {reason}" for line, reason in _Checker().check(tree)]


def _walk_python(root: Path) -> list[str]:
    found: list[str] = []
    for name in _RENAME_DIRS:
        top = root / name
        if top.is_symlink() or not top.is_dir():
            continue
        for dirpath, _dirnames, filenames in os.walk(top, followlinks=False):
            for filename in filenames:
                path = Path(dirpath) / filename
                if filename.endswith(".py") and not path.is_symlink() and path.is_file():
                    found.append(path.relative_to(root).as_posix())
    return sorted(found)


def _listed_python(root: Path, paths: list[str]) -> list[str]:
    found: list[str] = []
    for raw in paths:
        candidate = Path(raw)
        if candidate.is_absolute():
            try:
                candidate = candidate.relative_to(root)
            except ValueError:
                continue
        rel = os.path.normpath(candidate.as_posix()).replace(os.sep, "/")
        parts = PurePosixPath(rel).parts
        if not parts or parts[0] not in _RENAME_DIRS or parts[0] == ".." or len(parts) < 2:
            continue
        if not rel.endswith(".py"):
            continue
        path = root / rel
        if path.is_symlink() or not path.is_file():
            continue
        if rel not in found:
            found.append(rel)
    return sorted(found)


def verify_namespace(root: Path, paths: list[str] | None = None) -> list[str]:
    """`<file>:<line>: <reason>` for each `delta` package reference left in a `.py` file.

    Given `paths`, only the listed regular `.py` files under the rename directories are parsed.
    """
    root = Path(root)
    files = _walk_python(root) if paths is None else _listed_python(root, paths)
    findings: list[str] = []
    for rel in files:
        findings.extend(_verify_file(root, rel))
    return findings


# ---------------------------------------------------------------------------------------------
# Pure text rewriters
# ---------------------------------------------------------------------------------------------


def rewrite_pyproject_text(text: str, source_name: str, dest_name: str) -> str:
    """`{include = "delta"` -> `"app"`, a whole-value `name` -> `dest_name`, the placeholder
    filled. Never the source name throughout."""
    text = text.replace('{include = "delta"', '{include = "app"')
    text = re.sub(
        r"^(\s*name\s*=\s*)([\"'])" + re.escape(source_name) + r"\2[ \t]*$",
        lambda m: f"{m.group(1)}{m.group(2)}{dest_name}{m.group(2)}",
        text,
        flags=re.M,
    )
    return text.replace("{{PROJECT_NAME}}", dest_name)


def rewrite_compose_text(
    text: str, source: Path | str, dest: Path | str, name: str | None = None
) -> tuple[str, list[str]]:
    """Name the stack, repoint the source path, and mount `<dest>/data` at `/app/data` unless
    the file already mounts `:/app/data`. Returns `(text, notes)`."""
    notes: list[str] = []
    dest_text = str(dest)
    stack_name = name if name is not None else Path(dest).name
    text = re.sub(r"^name:[^\r\n]*", lambda _m: f'name: "{stack_name}"', text, flags=re.M)
    if str(source):
        text = text.replace(str(source), dest_text)
    if ":/app/data" not in text:
        lines = text.split("\n")
        for index, line in enumerate(lines):
            if "docker.sock" in line:
                indent = line[: len(line) - len(line.lstrip())]
                lines.insert(index, f"{indent}- {dest_text}/data:/app/data")
                text = "\n".join(lines)
                notes.append(f"injected mount {dest_text}/data:/app/data")
                break
        else:
            notes.append("WARNING: no docker-socket line — the /app/data mount was not injected")
    return text, notes


def rewrite_gitignore_text(text: str) -> str:
    """Drop every line that is exactly `poetry.lock`."""
    return "".join(
        line for line in text.splitlines(keepends=True) if line.rstrip("\r\n") != "poetry.lock"
    )


# ---------------------------------------------------------------------------------------------
# Subprocesses and their environments
# ---------------------------------------------------------------------------------------------


def run(
    cmd: list[str] | str,
    *,
    timeout: int,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    shell: bool = False,
    strip: bool = True,
) -> str:
    """Run `cmd` to completion with stdin closed and return its stripped stdout (`strip=False`
    keeps it as it is, for NUL-separated output).

    A non-zero exit raises `RuntimeError`; a string reaches a shell only with `shell=True`.
    """
    result = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        shell=shell,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        timeout=timeout,
    )
    if result.returncode != 0:
        shown = cmd if isinstance(cmd, str) else " ".join(str(part) for part in cmd)
        tail = (result.stderr or "").strip() or (result.stdout or "").strip()
        tail = tail[-400:].encode("utf-8", "replace").decode("utf-8")
        raise RuntimeError(f"`{shown}` exited {result.returncode}: {tail}")
    stdout = result.stdout or ""
    return stdout.strip() if strip else stdout


def _host_env() -> dict[str, str]:
    """The caller's environment without an activated virtualenv: no `VIRTUAL_ENV` or
    `POETRY_ACTIVE`, and the venv's `bin/` off `PATH` (compared by `os.path.normpath`)."""
    env = dict(os.environ)
    venv = env.pop("VIRTUAL_ENV", None)
    env.pop("POETRY_ACTIVE", None)
    if venv and "PATH" in env:
        venv_bin = os.path.normpath(os.path.join(venv, "bin"))
        kept = [p for p in env["PATH"].split(os.pathsep) if os.path.normpath(p) != venv_bin]
        env["PATH"] = os.pathsep.join(kept)
    return env


def _compose_env(dest: Path) -> dict[str, str]:
    """The caller's environment with `HOST_PROJECT_ROOT` pointed at the destination."""
    env = dict(os.environ)
    env["HOST_PROJECT_ROOT"] = str(Path(dest).resolve())
    return env


# ---------------------------------------------------------------------------------------------
# The container poll
# ---------------------------------------------------------------------------------------------


def _scalar(raw: str) -> str:
    raw = raw.strip()
    if raw[:1] in ("'", '"'):
        end = raw.find(raw[0], 1)
        if end != -1:
            return raw[1:end]
    if raw.startswith("#"):
        return ""
    cut = raw.find(" #")
    if cut != -1:
        raw = raw[:cut]
    return raw.strip()


def _compose_name(root: Path) -> str:
    """The `name:` of the first compose file that holds a non-empty one, else the directory's."""
    for filename in _COMPOSE_FILE_NAMES:
        path = root / filename
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="surrogateescape")
        match = re.search(r"^name:[ \t]*([^\r\n]*)", text, flags=re.M)
        if match and _scalar(match.group(1)):
            return _scalar(match.group(1))
    return root.name


def poll_container_up(root: Path, timeout: int = _CONTAINER_UP_TIMEOUT) -> bool:
    """Whether the stack's `delta` container reports `Up` within `timeout` seconds.

    The probe filters on the two compose labels, each an exact match. Each probe's own timeout is
    what is left of `timeout`; a probe that times out ends the poll, a non-zero one polls on.
    """
    root = Path(root)
    argv = [
        "docker",
        "ps",
        "--filter",
        f"label=com.docker.compose.project={_compose_name(root)}",
        "--filter",
        "label=com.docker.compose.service=delta",
        "--format",
        "{{.Status}}",
    ]
    env = _compose_env(root)
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        try:
            result = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                timeout=remaining,
            )
        except subprocess.TimeoutExpired:
            return False
        if result.returncode == 0 and result.stdout.strip().startswith("Up"):
            return True
        time.sleep(_POLL_INTERVAL)


# ---------------------------------------------------------------------------------------------
# Public step helpers (DeltaConsoleRelease reuses them)
# ---------------------------------------------------------------------------------------------


def validate_source(source: Path) -> str:
    """Refuse a source that is not a git repository of a factory tree; return its detail."""
    source = Path(source)
    if not source.is_dir() or not (source / ".git").exists():
        raise FileNotFoundError(
            f"{source} is not a git repository: the carve copies tracked files "
            "(`git ls-files`), so the source must hold a .git"
        )
    missing = [name for name in _REQUIRED_IN_SOURCE if not (source / name).exists()]
    for module in MODULES:
        base = source / "modules" / module / "src"
        if not (base / "delta").exists() and not (base / "app").exists():
            missing.append(f"modules/{module}/src/delta (or src/app)")
    if missing:
        raise FileNotFoundError(f"{source} is missing: " + ", ".join(missing))
    package = "app.*-native" if is_app_native(source) else "delta.*"
    return f"{source.name}: a git repository, {package} packages"


def host_poetry_install(dest: Path) -> str:
    run(
        ["poetry", "install", "--no-interaction"],
        cwd=dest,
        env=_host_env(),
        timeout=_POETRY_TIMEOUT,
    )
    return "poetry install complete"


def docker_rebuild(dest: Path) -> str:
    env = _compose_env(dest)
    run(["docker", "compose", "down"], cwd=dest, env=env, timeout=_DOCKER_TIMEOUT)
    run(
        ["docker", "compose", "up", "-d", "--build"],
        cwd=dest,
        env=env,
        timeout=_DOCKER_TIMEOUT,
    )
    if not poll_container_up(dest):
        raise RuntimeError(
            f"the `delta` container of {dest} was not Up within {_CONTAINER_UP_TIMEOUT}s"
        )
    return "container Up"


def container_poetry_install(dest: Path, module: str) -> str:
    run(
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
        cwd=dest,
        env=_compose_env(dest),
        timeout=_POETRY_TIMEOUT,
    )
    return f"poetry install complete in modules/{module}"


def verify_host_import(dest: Path) -> str:
    return run(
        ["poetry", "run", "python3", "-c", _IMPORT_CHECK],
        cwd=dest,
        env=_host_env(),
        timeout=_POETRY_TIMEOUT,
    )


def verify_container_import(dest: Path) -> str:
    return run(
        ["docker", "compose", "exec", "-T", "delta", "python3", "-c", _IMPORT_CHECK],
        cwd=dest,
        env=_compose_env(dest),
        timeout=_POETRY_TIMEOUT,
    )


# ---------------------------------------------------------------------------------------------
# The carve steps
# ---------------------------------------------------------------------------------------------


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8", errors="surrogateescape")


def _write(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8", errors="surrogateescape"))


def _git(dest: Path, *args: str) -> str:
    return run(["git", *args], cwd=dest, timeout=_GIT_STEP_TIMEOUT)


def _check_destination(dest: Path) -> str:
    if os.path.lexists(dest):
        raise FileExistsError(f"destination {dest} already exists")
    if not dest.parent.exists():
        raise FileNotFoundError(f"destination parent {dest.parent} does not exist")
    return f"{dest} is free"


def _copy_one(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_symlink():
        os.symlink(os.readlink(src), dst)
    else:
        shutil.copyfile(src, dst)
        os.chmod(dst, stat.S_IMODE(src.stat().st_mode) & 0o777)


def _tracked_paths(source: Path) -> list[str]:
    listing = run(["git", "ls-files", "-z"], cwd=source, timeout=_GIT_STEP_TIMEOUT)
    return [p for p in listing.split("\0") if p]


def _copy_tree(source: Path, dest: Path, parent: Path | None = None) -> str:
    plan: CarryPlan | None = None
    if parent is not None:
        _carry_gate(parent)
        plan = _plan_against_build(parent, source)
    withheld: set[str] = set()
    taken: set[str] = set()
    to_carved = _carved_namer(source)
    if plan is not None:
        withheld = set(plan.exclude) | set(plan.remove)
        taken = set(plan.parent_wins)
    dest.mkdir(parents=True)  # no exist_ok: a destination that exists is never written into
    try:
        copied = 0
        skipped = 0
        left_out = 0
        from_parent = 0
        env_copied = False
        for rel in _tracked_paths(source) if parent is None else tracked_paths(source):
            if is_build_run_state(rel):
                skipped += 1
                continue
            carved = to_carved(rel)
            if carved in withheld:
                left_out += 1
                continue
            src = source / rel
            if parent is not None and carved in taken:
                src = parent / carved  # the parent's copy, placed where the build's would be
                from_parent += 1
            if not os.path.lexists(src):
                continue  # tracked, deleted from the working tree and uncommitted
            if not src.is_symlink() and not src.is_file():
                continue  # a gitlink or another non-file entry
            _copy_one(src, dest / rel)
            copied += 1
        env = source / ".env"
        if os.path.lexists(env) and not os.path.lexists(dest / ".env"):
            if env.is_symlink() or env.is_file():
                _copy_one(env, dest / ".env")
                env_copied = True
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    detail = (
        f"{copied} tracked files{' + .env' if env_copied else ''}; "
        f"{skipped} build run-state file(s) skipped"
    )
    if parent is not None:
        detail += (
            f"; {left_out} left out by {parent.name}'s manifest; "
            f"{from_parent} taken from {parent.name}"
        )
    return detail


def _move_packages(source: Path, dest: Path) -> str:
    if is_app_native(source):
        return "already app.* — nothing to move"
    moved = []
    for module in MODULES:
        old = dest / "modules" / module / "src" / "delta"
        new = dest / "modules" / module / "src" / "app"
        if not old.exists():
            continue
        if new.exists():
            raise FileExistsError(f"{new} exists: cannot move {old} onto it")
        old.rename(new)
        moved.append(module)
    return f"moved {len(moved)} package(s) to src/app: {', '.join(moved)}"


def _rename_namespace(source: Path, dest: Path) -> str:
    # Decided by the source: once the packages have moved, the destination is always `app.*`.
    if is_app_native(source):
        return "already app.* — nothing to rename"
    changed = 0
    for path in iter_rename_targets(dest):
        text = _read(path)
        new = apply_namespace_rename(text)
        if new != text:
            _write(path, new)
            changed += 1
    return f"{changed} file(s) rewritten"


def _rewrite_pyproject(source: Path, dest: Path) -> str:
    changed = 0
    seen = 0
    for rel in PYPROJECT_PATHS:
        path = dest / rel
        if path.is_symlink() or not path.is_file():
            continue
        seen += 1
        text = _read(path)
        new = rewrite_pyproject_text(text, source.name, dest.name)
        if new != text:
            _write(path, new)
            changed += 1
    return f"{changed} of {seen} pyproject file(s) rewritten"


def _rewrite_env(dest: Path) -> str:
    path = dest / ".env"
    if path.is_symlink():
        return _SYMLINK_ENV_NOTE
    if not path.is_file():
        return "no .env — nothing repointed"
    text = _read(path)
    new, count = re.subn(
        r"^HOST_PROJECT_ROOT=[^\r\n]*", lambda _m: f"HOST_PROJECT_ROOT={dest}", text, flags=re.M
    )
    if not count:
        return _NO_HOST_ROOT_NOTE
    _write(path, new)
    return f"HOST_PROJECT_ROOT repointed to {dest}"


def _rewrite_compose(source: Path, dest: Path) -> str:
    filename = _REQUIRED_IN_SOURCE[0]
    path = dest / filename
    if path.is_symlink():
        return f"{filename} is a symlink — skipped, nothing written through it"
    if not path.is_file():
        raise FileNotFoundError(f"{filename} not found in {dest}")
    text, notes = rewrite_compose_text(_read(path), source, dest)
    _write(path, text)
    return "; ".join([f"{filename} rewritten", *notes])


def _rewrite_gitignore(dest: Path) -> str:
    path = dest / ".gitignore"
    if path.is_symlink():
        return ".gitignore is a symlink — skipped, nothing written through it"
    if not path.is_file():
        return "no .gitignore — nothing to rewrite"
    text = _read(path)
    new = rewrite_gitignore_text(text)
    if new == text:
        return ".gitignore holds no poetry.lock line"
    _write(path, new)
    return "dropped the poetry.lock line(s) from .gitignore"


def _verify_namespace_step(dest: Path) -> str:
    findings = verify_namespace(dest)
    if findings:
        more = f" (+{len(findings) - 8} more)" if len(findings) > 8 else ""
        raise RuntimeError(
            f"{len(findings)} namespace finding(s): " + "; ".join(findings[:8]) + more
        )
    return "no `delta` package reference left"


def _git_init(source: Path, dest: Path) -> str:
    _git(dest, "init", "-b", "main")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-m", f"feat: promote {source.name} to {dest.name}")
    return f"genesis commit on main: promote {source.name} to {dest.name}"


def _commit_lockfiles(dest: Path) -> str:
    candidates = ["poetry.lock", *(f"modules/{m}/poetry.lock" for m in MODULES)]
    present = sorted(rel for rel in candidates if (dest / rel).is_file())
    if not present:
        return "no lockfiles present — nothing to commit"
    _git(dest, "add", "--", *present)
    listing = _git(dest, "diff", "--cached", "--name-only", "-z", "--", *present)
    staged = sorted(p for p in listing.split("\0") if p)
    if not staged:
        return "lockfiles already committed — no change"
    _git(dest, "commit", "-m", _SEAL_SUBJECT, "--", *staged)
    return f"committed {len(staged)}: {', '.join(staged)}"


# ---------------------------------------------------------------------------------------------
# The carry: carved paths, the gate, the preview, the copy and the restart
# ---------------------------------------------------------------------------------------------

_DELTA_SRC_RE = re.compile(r"^modules/(" + "|".join(MODULES) + r")/src/delta/")
_APP_SRC_RE = re.compile(r"^modules/(" + "|".join(MODULES) + r")/src/app/")
_MANIFEST_NAME = "hard-assets.toml"
_LISTED_FINDINGS = 8
_PREVIEW_LIMIT = 20


def _carved_namer(source: Path) -> Callable[[str], str]:
    """Map a path of `source` to its name in the carved tree (`src/delta/` -> `src/app/`)."""
    if is_app_native(source):
        return lambda rel: rel
    return lambda rel: _DELTA_SRC_RE.sub(lambda m: f"modules/{m.group(1)}/src/app/", rel)


def carved_paths(source: Path) -> list[str]:
    """The source's tracked paths less run state, under the names the carve gives them."""
    source = Path(source)
    to_carved = _carved_namer(source)
    return sorted(to_carved(rel) for rel in tracked_paths(source) if not is_build_run_state(rel))


def carved_file(source: Path) -> Callable[[str], Path]:
    """The inverse of `carved_paths`: where in `source` a carved path's bytes are held."""
    source = Path(source)
    native = is_app_native(source)

    def resolve(carved_rel: str) -> Path:
        if native:
            return source / carved_rel
        return source / _APP_SRC_RE.sub(lambda m: f"modules/{m.group(1)}/src/delta/", carved_rel)

    return resolve


def _carry_gate(parent: Path) -> None:
    """The parent must classify cleanly and hold no uncommitted change to a tracked file."""
    report = check_assets(parent)
    if report.has_findings:
        listed = ", ".join(f"{f.kind} {f.subject}" for f in report.findings[:_LISTED_FINDINGS])
        more = (
            f" (+{len(report.findings) - _LISTED_FINDINGS} more)"
            if len(report.findings) > _LISTED_FINDINGS
            else ""
        )
        raise RuntimeError(
            f"{parent.name} has {len(report.findings)} hard-asset finding(s): {listed}{more}"
        )
    changes = run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=parent,
        timeout=_GIT_STEP_TIMEOUT,
    )
    if changes:
        raise RuntimeError(
            f"{parent.name} has uncommitted changes to tracked files — commit them first: "
            + "; ".join(changes.splitlines()[:_LISTED_FINDINGS])
        )


def _plan_against_build(parent: Path, source: Path) -> CarryPlan:
    return plan_carry(
        parent,
        load_manifest(parent),
        tracked_paths(parent),
        source,
        carved_paths(source),
        other_file=carved_file(source),
    )


def _case_collision_error(plan: CarryPlan, other: str) -> RuntimeError:
    pairs = ", ".join(f"{p} / {o}" for p, o in plan.case_collisions)
    return RuntimeError(f"{len(plan.case_collisions)} case-only path collision(s) with {other}: {pairs}")


def _build_edits(source: Path, parent_wins: list[str]) -> list[str]:
    """The parent-wins paths a commit of `source` after its first commit changed, sorted."""
    roots = run(["git", "rev-list", "--max-parents=0", "HEAD"], cwd=source, timeout=_GIT_STEP_TIMEOUT)
    root_commit = roots.splitlines()[0]
    log = run(
        ["git", "log", "-z", "--format=", "--name-only", f"{root_commit}..HEAD"],
        cwd=source,
        timeout=_GIT_STEP_TIMEOUT,
        strip=False,
    )
    to_carved = _carved_namer(source)
    wanted = set(parent_wins)
    return sorted({to_carved(p) for p in log.split("\0") if p} & wanted)


def _check_carry(source: Path, parent: Path) -> str:
    _carry_gate(parent)
    rules = load_manifest(parent)
    plan = _plan_against_build(parent, source)
    if plan.case_collisions:
        raise _case_collision_error(plan, source.name)
    detail = f"{len(rules)} rule(s); preview against {source.name}: {plan.summary()}"
    if plan.parent_wins:
        edited = _build_edits(source, plan.parent_wins)
        if edited:
            detail += (
                f"; the parent's copy replaces {len(edited)} file(s) the build edited "
                f"after scaffolding: {', '.join(edited)}"
            )
    return detail


def _commit_message(
    subject: str,
    plan: CarryPlan,
    added: int,
    removed: int,
    excluded: int,
    wins: list[str],
    build: str,
) -> str:
    first = (
        f"Manifest {_MANIFEST_NAME}: {added} carried, {len(plan.archive)} archived, "
        f"{len(plan.drop)} dropped, {excluded} excluded, {removed} removed; "
        f"{len(wins)} parent wins, {len(plan.build_kept)} build kept."
    )
    blocks = [subject, first]
    if wins:
        blocks.append("\n".join(["Parent wins (overwrote the build's copy):", *(f"- {p}" for p in wins)]))
    if plan.build_kept:
        blocks.append(
            "\n".join(
                [
                    "Build kept (differs from the parent; the build's copy stays):",
                    *(f"- {p}" for p in plan.build_kept),
                ]
            )
        )
    blocks.append(f"{PROMOTED_BUILD_TRAILER}: {build}")
    return "\n\n".join(blocks)


def _literal(path: str) -> str:
    return f":(literal){path}"


def _copy_assets(source: Path, dest: Path, parent: Path) -> str:
    _carry_gate(parent)
    rules = load_manifest(parent)
    dest_tracked = tracked_paths(dest)
    parent_tracked = tracked_paths(parent)
    plan = plan_carry(parent, rules, parent_tracked, dest, dest_tracked)
    if plan.case_collisions:
        raise _case_collision_error(plan, dest.name)

    held = set(dest_tracked)
    doomed = sorted(set(plan.remove) | (set(plan.exclude) & held))
    if doomed:
        run(
            ["git", "rm", "-q", "--", *(_literal(p) for p in doomed)],
            cwd=dest,
            timeout=_GIT_STEP_TIMEOUT,
        )

    for rel in sorted([*plan.carry, *plan.parent_wins]):
        src = parent / rel
        if not os.path.lexists(src) or (not src.is_symlink() and not src.is_file()):
            continue  # a gitlink or another non-file entry
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.unlink(missing_ok=True)  # never written through: a link here is replaced
        _copy_one(src, target)

    run(["git", "add", "-u"], cwd=dest, timeout=_GIT_STEP_TIMEOUT)
    if plan.carry:
        run(
            ["git", "add", "-f", "--", *(_literal(p) for p in plan.carry)],
            cwd=dest,
            timeout=_GIT_STEP_TIMEOUT,
        )

    listing = run(
        ["git", "diff", "--cached", "--name-status", "--no-renames", "-z"],
        cwd=dest,
        timeout=_GIT_STEP_TIMEOUT,
        strip=False,
    )
    tokens = [tok for tok in listing.split("\0")]
    staged = [(tokens[i], tokens[i + 1]) for i in range(0, len(tokens) - 1, 2)]
    added = [path for status, path in staged if status == "A"]
    wins = sorted(path for status, path in staged if status in ("M", "T"))
    deleted = [path for status, path in staged if status == "D"]

    if not staged:
        trailers = run(
            ["git", "log", "-1", f"--format=%(trailers:key={PROMOTED_BUILD_TRAILER},valueonly)"],
            cwd=dest,
            timeout=_GIT_STEP_TIMEOUT,
        )
        if source.name in [line.strip() for line in trailers.splitlines()]:
            return f"nothing to carry — {plan.summary()}"

    classified = classify(deleted, rules)
    staged_excluded = {p for p in deleted if classified[p] is not None and classified[p].promote == "exclude"}
    parent_excluded = set(plan.exclude) & set(parent_tracked)
    excluded = len(staged_excluded | parent_excluded)
    removed = len(deleted) - len(staged_excluded)

    sha = run(["git", "rev-parse", "--short", "HEAD"], cwd=parent, timeout=_GIT_STEP_TIMEOUT)
    label = f"{parent.name}@{sha}"
    message = _commit_message(
        f"chore: carry the hard assets forward from {label}",
        plan,
        len(added),
        removed,
        excluded,
        wins,
        source.name,
    )
    run(["git", "commit", "--allow-empty", "-m", message], cwd=dest, timeout=_GIT_STEP_TIMEOUT)
    return f"committed from {label}: {len(added)} carried, {len(wins)} parent wins"


def _restart_container(dest: Path) -> str:
    env = _compose_env(dest)
    run(["docker", "compose", "restart", "delta"], cwd=dest, env=env, timeout=_DOCKER_TIMEOUT)
    if not poll_container_up(dest, timeout=_CONTAINER_UP_TIMEOUT):
        raise RuntimeError(
            f"the `delta` container of {dest} was not Up within {_CONTAINER_UP_TIMEOUT}s "
            "after the restart"
        )
    directives = dest / ".ai" / "_directives"
    if not directives.exists():
        return "container restarted"
    host_count = len(list(directives.iterdir()))
    output = run(
        ["docker", "compose", "exec", "-T", "delta", "sh", "-c", "ls -A /app/.ai/_directives | wc -l"],
        cwd=dest,
        env=env,
        timeout=_POETRY_TIMEOUT,
    ).strip()
    if re.fullmatch(r"[0-9]+", output) is None:
        raise RuntimeError(
            f"the container's count of /app/.ai/_directives is not an integer: {output!r}"
        )
    container_count = int(output)
    if container_count != host_count:
        raise RuntimeError(
            f"the container sees {container_count} entries of .ai/_directives but the host "
            f"holds {host_count}"
        )
    return f"container restarted; it sees all {host_count} entries of .ai/_directives"


def _check_references(dest: Path) -> str:
    """Report-only: a dangling citation never fails the step, and neither does a scan that cannot
    run. `find_dangling` is imported here, never at module level (`references` imports this
    module)."""
    from delta_console.references import find_dangling

    details = f"deltactl promote refs --framework-root {dest}"
    try:
        report = find_dangling(dest)
    except (OSError, RuntimeError) as exc:
        return f"references not checked: {exc} — details: {details}"
    return f"{report.summary()} — details: {details}"


# ---------------------------------------------------------------------------------------------
# Step construction and the entry point
# ---------------------------------------------------------------------------------------------


def build_steps(source: Path, dest: Path, parent: Path | None = None) -> list[Step]:
    """The 18 steps: 11 `carve:`, 6 `wire:`, 1 `seal:`. Given a `parent`, `carve:check_carry`
    (read-only) goes third and `carry:copy_assets`, `carry:restart_container` and
    `carry:check_references` are appended."""
    source = Path(source)
    dest = Path(dest)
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
        Step("carve:verify_namespace", lambda: _verify_namespace_step(dest)),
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
    if parent is not None:
        parent = Path(parent)
        steps.insert(
            2, Step("carve:check_carry", lambda: _check_carry(source, parent), readonly=True)
        )
        steps.append(Step("carry:copy_assets", lambda: _copy_assets(source, dest, parent)))
        steps.append(Step("carry:restart_container", lambda: _restart_container(dest)))
        steps.append(Step("carry:check_references", lambda: _check_references(dest)))
    return steps


def promote(
    source: Path | str,
    dest: Path | str,
    *,
    dry_run: bool = False,
    stop_after: str | None = None,
    resume_from: str | None = None,
    on_step: Callable[[StepResult], None] | None = None,
    parent: Path | None = None,
) -> RunResult:
    """Carve `source` into `dest` and wire it.

    The source and the parent are resolved (their names are real); the destination is only made
    absolute, lexically and once, so a broken-symlink destination reaches the check as the link.
    """
    source_path = Path(source).expanduser().resolve()
    dest_path = Path(dest).expanduser()
    if not dest_path.is_absolute():
        dest_path = Path(os.path.abspath(dest_path))
    parent_path = None if parent is None else Path(parent).expanduser().resolve()
    steps = build_steps(source_path, dest_path, parent_path)
    return run_steps(
        steps,
        dry_run=dry_run,
        stop_after=stop_after,
        resume_from=resume_from,
        on_step=on_step,
    )
