"""The promotion executor: carve a completed build into a fresh parent framework, then wire it.
Given the old parent, it also carries that parent's hard assets forward.

The steps run in `delta_console.steps`. The rewrites are pure text functions, and the namespace
verifier is an AST walk of its own that shares nothing with the rename rules it checks.
"""

import ast
import os
import re
import shutil
import stat
import subprocess
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from delta_console.assets import (
    CarryPlan,
    check_assets,
    classify,
    load_manifest,
    plan_carry,
    tracked_paths,
)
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
PROMOTED_BUILD_TRAILER = "Promoted-Build"
PYPROJECT_PATHS = (
    "pyproject.toml",
    "modules/core/pyproject.toml",
    "modules/orchestrator/pyproject.toml",
)

_GIT_STEP_TIMEOUT = 120
_POLL_INTERVAL = 2
_SERVICE = "delta"  # the compose service, which keeps its name
_OLD_PACKAGE = "delta"  # the package the carve renames, which the verifier hunts
_COMPOSE_FILE = "docker-compose.yml"
_LOCKFILES = ("poetry.lock", *(f"modules/{module}/poetry.lock" for module in MODULES))
_LOCKFILE_SUBJECT = "chore: add poetry.lock files from promotion"
_KEEP_BYTES = "surrogateescape"  # a rewrite gives back each byte that is no UTF-8 as it was
_IMPORT_CHECK = "import app.core; import app.orchestrator; print('OK')"
_MAX_FINDINGS_SHOWN = 8
_DIRECTIVES_COUNT = "ls -A /app/.ai/_directives | wc -l"
# Only the modules the carve moves.
_DELTA_PACKAGE_RE = re.compile(r"modules/(" + "|".join(MODULES) + r")/src/delta/(.*)", re.S)
_APP_PACKAGE_RE = re.compile(r"modules/(" + "|".join(MODULES) + r")/src/app/(.*)", re.S)

_RENAME_RULES = (
    (re.compile(r"\bdelta\.(" + "|".join(_PROMOTED_PACKAGES) + r")\b"), r"app.\1"),
    (re.compile(r"(/\s*)([\"'])delta\2"), r"\1\2app\2"),
    (re.compile(r"\bsrc/delta\b"), "src/app"),
    (re.compile(r"\bdelta/(" + "|".join(_PACKAGE_DIRS) + r")\b"), r"app/\1"),
    (re.compile(r"(\.(?:startswith|endswith)\()([\"'])delta(\.?)\2"), r"\1\2app\3\2"),
)


# --- What travels, and what is renamed -----------------------------------------------------------


def is_build_run_state(rel: str) -> bool:
    """Whether a build's tracked path records its run, and so never travels."""
    return (
        rel in _BUILD_RUN_STATE_FILES
        or rel.startswith(_BUILD_RUN_STATE_DIRS)
        or _BUILD_RUN_LOG_RE.fullmatch(rel) is not None
    )


def is_app_native(root: Path) -> bool:
    """Whether every module holds `src/app` and none holds `src/delta`."""
    sources = [Path(root) / "modules" / module / "src" for module in MODULES]
    return all((src / "app").exists() and not (src / "delta").exists() for src in sources)


def apply_namespace_rename(text: str) -> str:
    for pattern, replacement in _RENAME_RULES:
        text = pattern.sub(replacement, text)
    return text


def _regular_files(root: Path, directory: str) -> list[Path]:
    """The regular files under `root/directory`, sorted. No symlink is walked or yielded."""
    base = root / directory
    if base.is_symlink():
        return []
    found = [
        Path(parent) / name for parent, _, names in os.walk(base) for name in names
    ]
    return sorted(path for path in found if path.is_file() and not path.is_symlink())


def iter_rename_targets(root: Path):
    root = Path(root)
    for directory in _RENAME_DIRS:
        for path in _regular_files(root, directory):
            if path.suffix in _RENAME_SUFFIXES:
                yield path
    for name in _RENAME_FILES:
        path = root / name
        if path.is_file() and not path.is_symlink():
            yield path


def is_rename_target(rel: str | Path) -> bool:
    path = PurePosixPath(rel)
    if str(path) in _RENAME_FILES:
        return True
    return (
        len(path.parts) > 1
        and path.parts[0] in _RENAME_DIRS
        and path.suffix in _RENAME_SUFFIXES
    )


# --- The namespace verifier ----------------------------------------------------------------------


class _Scope:
    def __init__(self, kind: str, parent: "_Scope | None"):
        self.kind = kind  # "module", "function", "class", "comprehension" or "typeparams"
        self.parent = parent
        self.binds = False  # binds the name `delta`
        self.declared_global = False

    @property
    def module(self) -> "_Scope":
        return self if self.parent is None else self.parent.module

    def resolves(self) -> bool:
        """Whether a read of `delta` made here finds a binding, by Python's scoping rules."""
        if self.declared_global:
            return self.module.binds
        scope, sees_class = self, True
        while scope is not None:
            # A class's names are seen by its own body only, never by a scope nested in it.
            if scope.binds and (sees_class or scope.kind != "class"):
                return True
            sees_class = scope.kind == "typeparams"
            scope = scope.parent
        return False


def _bound_names(node: ast.AST) -> list[str | None]:
    """The names `node` binds in its own scope, `Name` targets and declarations apart."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler)):
        return [node.name]
    if isinstance(node, ast.ImportFrom):
        return [alias.asname or alias.name for alias in node.names]
    if isinstance(node, ast.Import):
        # A plain `import delta` binds the package itself: a finding, never a name of the scope's own.
        tops = [alias.name.split(".")[0] for alias in node.names if alias.asname is None]
        names = [alias.asname for alias in node.names if alias.asname is not None]
        return names + [top for top in tops if top != _OLD_PACKAGE]
    if isinstance(node, (ast.MatchAs, ast.MatchStar)):
        return [node.name]
    if isinstance(node, ast.MatchMapping):
        return [node.rest]
    return []


def _unbound_reads(tree: ast.Module) -> list[ast.Name]:
    """Each read of `delta` that no enclosing scope binds."""
    reads: list[tuple[ast.Name, _Scope]] = []
    bindings: list[_Scope] = []
    # A stack, not recursion: a long `elif` chain nests deeper than Python recurses.
    pending: list[tuple[ast.AST, _Scope]] = [(tree, _Scope("module", None))]

    def visit(nodes, scope: _Scope) -> None:
        pending.extend((node, scope) for node in nodes if node is not None)

    while pending:
        node, scope = pending.pop()
        if _OLD_PACKAGE in _bound_names(node):
            bindings.append(scope)

        if isinstance(node, ast.Name) and node.id == _OLD_PACKAGE:
            if isinstance(node.ctx, ast.Load):
                reads.append((node, scope))
            else:
                bindings.append(scope)
        elif isinstance(node, ast.Global) and _OLD_PACKAGE in node.names:
            scope.declared_global = True
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            type_params = getattr(node, "type_params", [])
            outer = scope
            if type_params:
                outer = _Scope("typeparams", scope)
                outer.binds = any(param.name == _OLD_PACKAGE for param in type_params)
                visit(type_params, outer)
            inner = _Scope("function", outer)
            spec = node.args
            args = [*spec.posonlyargs, *spec.args, spec.vararg, *spec.kwonlyargs, spec.kwarg]
            args = [arg for arg in args if arg is not None]
            inner.binds = any(arg.arg == _OLD_PACKAGE for arg in args)
            # Decorators, defaults and annotations are evaluated outside the function.
            visit([*spec.defaults, *spec.kw_defaults], scope)
            visit([arg.annotation for arg in args], outer)
            if isinstance(node, ast.Lambda):
                visit([node.body], inner)
            else:
                visit(node.decorator_list, scope)
                visit([node.returns], outer)
                visit(node.body, inner)
        elif isinstance(node, ast.ClassDef):
            type_params = getattr(node, "type_params", [])
            outer = scope
            if type_params:
                outer = _Scope("typeparams", scope)
                outer.binds = any(param.name == _OLD_PACKAGE for param in type_params)
                visit(type_params, outer)
            visit(node.decorator_list, scope)
            visit([*node.bases, *node.keywords], outer)
            visit(node.body, _Scope("class", outer))
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            inner = _Scope("comprehension", scope)
            first, *rest = node.generators
            visit([first.iter], scope)  # the first iterable is evaluated outside
            visit([first.target, *first.ifs, *rest], inner)
            if isinstance(node, ast.DictComp):
                visit([node.key, node.value], inner)
            else:
                visit([node.elt], inner)
        elif isinstance(node, ast.NamedExpr):
            # A walrus in a comprehension binds in the scope around the comprehension.
            target = scope
            while target.kind == "comprehension":
                target = target.parent
            visit([node.target], target)
            visit([node.value], scope)
        else:
            visit(ast.iter_child_nodes(node), scope)

    # Resolved after the walk: a name bound or declared global anywhere in a scope is that
    # scope's, wherever the statement stands.
    for scope in bindings:
        (scope.module if scope.declared_global else scope).binds = True
    return [node for node, scope in reads if not scope.resolves()]


def _is_package_literal(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value == _OLD_PACKAGE


def _namespace_findings(tree: ast.Module) -> list[tuple[int, int, str]]:
    """`(line, column, reason)` of each trace of the `delta` package."""
    found = [
        (node, "read of `delta`, which nothing binds") for node in _unbound_reads(tree)
    ]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [
                (node, f"import {alias.name}")
                for alias in node.names
                if alias.name.split(".")[0] == _OLD_PACKAGE
            ]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module.split(".")[0] == _OLD_PACKAGE:
                found.append((node, f"from {node.module} import"))
        elif isinstance(node, ast.Constant):
            value = node.value
            if isinstance(value, str) and ("delta/" in value or "/delta" in value):
                found.append((node, "path string naming delta"))
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            found += [
                (operand, '"delta" joined into a path')
                for operand in (node.left, node.right)
                if _is_package_literal(operand)
            ]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            # A plain function's "delta" is the compose service; only a method's is flagged.
            found += [
                (arg, f'"delta" passed to .{node.func.attr}()')
                for arg in node.args
                if _is_package_literal(arg)
            ]
    return sorted((node.lineno, node.col_offset, reason) for node, reason in found)


def _through_symlink(root: Path, rel: Path) -> bool:
    return any((root / part).is_symlink() for part in (rel, *rel.parents[:-1]))


def _listed_python_files(root: Path, paths: list[str | Path]) -> list[Path]:
    """The listed paths that are regular `.py` files under `_RENAME_DIRS`."""
    found = []
    for listed in paths:
        full = root / listed
        if not full.is_relative_to(root):
            continue
        rel = full.relative_to(root)
        if (
            rel.parts[:1]
            and rel.parts[0] in _RENAME_DIRS
            and ".." not in rel.parts
            and rel.suffix == ".py"
            and full.is_file()
            and not _through_symlink(root, rel)
        ):
            found.append(full)
    return found


def verify_namespace(root: Path, paths: list[str | Path] | None = None) -> list[str]:
    """Each place the Python under `root` still refers to the `delta` package."""
    root = Path(root)
    if paths is None:
        files = [
            path
            for directory in _RENAME_DIRS
            for path in _regular_files(root, directory)
            if path.suffix == ".py"
        ]
    else:
        files = _listed_python_files(root, paths)

    findings = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        try:
            tree = ast.parse(path.read_bytes())
        except (SyntaxError, ValueError, RecursionError) as exc:
            findings.append(f"{rel}: unparseable ({exc})")
            continue
        findings += [f"{rel}:{line}: {reason}" for line, _, reason in _namespace_findings(tree)]
    return findings


# --- Text rewrites -------------------------------------------------------------------------------


def rewrite_pyproject_text(text: str, source_name: str, dest_name: str) -> str:
    text = text.replace('{include = "delta"', '{include = "app"')
    text = re.sub(
        r"^(\s*name\s*=\s*)([\"'])" + re.escape(source_name) + r"\2[ \t]*$",
        lambda m: f"{m.group(1)}{m.group(2)}{dest_name}{m.group(2)}",
        text,
        flags=re.M,
    )
    return text.replace("{{PROJECT_NAME}}", dest_name)


def rewrite_compose_text(
    text: str, source: str | Path, dest: str | Path, name: str | None = None
) -> tuple[str, list[str]]:
    """The compose file of `dest`, with notes. A missing `name:` line is never added."""
    notes = []
    project = Path(dest).name if name is None else name
    # Only the top-level key names the project: an indented one names a volume or a network.
    text = re.sub(r"^name:[^\r\n]*", lambda _: f'name: "{project}"', text, flags=re.M)
    text = text.replace(str(source), str(dest))
    if ":/app/data" not in text:
        socket = re.search(
            r"^([ \t]*)-[ \t]+[^#\r\n]*docker\.sock[}\"']?:", text, flags=re.M
        )
        if socket is None:
            notes.append(
                "WARNING: no docker socket volume line; the /app/data mount was not added"
            )
        else:
            mount = f"{socket.group(1)}- {dest}/data:/app/data\n"
            text = text[: socket.start()] + mount + text[socket.start() :]
            notes.append(f"added the mount {dest}/data:/app/data")
    return text, notes


def rewrite_gitignore_text(text: str) -> str:
    return "".join(
        line for line in text.splitlines(keepends=True) if line.rstrip("\r\n") != "poetry.lock"
    )


# --- Subprocesses and environments ---------------------------------------------------------------


def run(
    cmd: list[str] | str,
    *,
    timeout: int,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    shell: bool = False,
) -> str:
    """The stripped stdout of `cmd`; a non-zero exit raises `RuntimeError`."""
    result = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        shell=shell,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
    )
    if result.returncode != 0:
        cmd_str = cmd if isinstance(cmd, str) else " ".join(cmd)
        tail = (result.stderr.strip() or result.stdout.strip())[-400:]
        raise RuntimeError(f"`{cmd_str}` exited {result.returncode}: {tail}")
    return result.stdout.strip()


def _git(cwd: Path, *args: str) -> str:
    return run(["git", *args], cwd=cwd, timeout=_GIT_STEP_TIMEOUT)


def _git_nul(repo: Path, *args: str) -> list[str]:
    """The NUL-separated output of a `git -z` command, read as bytes: stripping or decoding it
    would alter a file's name."""
    command = ["git", *args]
    result = subprocess.run(
        command,
        cwd=repo,
        timeout=_GIT_STEP_TIMEOUT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )
    if result.returncode != 0:
        tail = result.stderr.decode(errors="replace").strip()[-400:]
        raise RuntimeError(f"`{' '.join(command)}` exited {result.returncode}: {tail}")
    return [os.fsdecode(name) for name in result.stdout.split(b"\0") if name]


def _tracked_files(repo: Path) -> list[str]:
    return _git_nul(repo, "ls-files", "-z")


def _host_env() -> dict[str, str]:
    """The environment without an activated virtualenv."""
    env = dict(os.environ)
    venv = env.pop("VIRTUAL_ENV", None)
    env.pop("POETRY_ACTIVE", None)
    if venv and "PATH" in env:
        venv_bin = os.path.normpath(os.path.join(venv, "bin"))
        env["PATH"] = os.pathsep.join(
            entry
            for entry in env["PATH"].split(os.pathsep)
            if os.path.normpath(entry) != venv_bin
        )
    return env


def _compose_env(dest: Path) -> dict[str, str]:
    """Compose reads the process before `.env`, so the caller's value must not survive."""
    return {**os.environ, "HOST_PROJECT_ROOT": str(Path(dest).resolve())}


# --- The container poll --------------------------------------------------------------------------


def _compose_name(root: Path) -> str:
    """The compose project name: a file's top-level `name:`, else the directory's name."""
    for filename in _COMPOSE_FILE_NAMES:
        path = root / filename
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors=_KEEP_BYTES)
        for raw in re.findall(r"^name:(.*)$", text, flags=re.M):
            value = raw.strip()
            if value[:1] in ("\"", "'"):
                value = value[1:].partition(value[0])[0]
            else:
                value = raw.split(" #")[0].strip()
            if value:
                return value
    return root.name


def poll_container_up(root: Path, timeout: int = _CONTAINER_UP_TIMEOUT) -> bool:
    """Whether the `delta` service of `root`'s stack reads `Up` within `timeout` seconds."""
    root = Path(root)
    command = [
        "docker",
        "ps",
        "--filter",
        f"label=com.docker.compose.project={_compose_name(root)}",
        "--filter",
        f"label=com.docker.compose.service={_SERVICE}",
        "--format",
        "{{.Status}}",
    ]
    deadline = time.monotonic() + timeout
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            status = run(command, cwd=root, env=_compose_env(root), timeout=remaining)
        except subprocess.TimeoutExpired:
            return False
        except RuntimeError:  # a failed probe is not `Up`, whatever it printed
            status = ""
        if status.startswith("Up"):
            return True
        time.sleep(max(0, min(_POLL_INTERVAL, deadline - time.monotonic())))
    return False


# --- The carve, predicted ------------------------------------------------------------------------


def _carved_name(rel: str, native: bool) -> str:
    """Where the carve puts the build's `rel`."""
    match = None if native else _DELTA_PACKAGE_RE.fullmatch(rel)
    return f"modules/{match[1]}/src/app/{match[2]}" if match else rel


def carved_paths(source: Path) -> list[str]:
    """The paths a carve of `source` puts in its destination, sorted."""
    source = Path(source)
    tracked = tracked_paths(source)
    native = is_app_native(source)
    return sorted(_carved_name(rel, native) for rel in tracked if not is_build_run_state(rel))


def carved_file(source: Path) -> Callable[[str], Path]:
    """Where `source` holds the bytes of a path `carved_paths` names."""
    source = Path(source)
    native = is_app_native(source)

    def locate(path: str) -> Path:
        match = None if native else _APP_PACKAGE_RE.fullmatch(path)
        if match:
            package_root = source / "modules" / match[1] / "src"
            if os.path.lexists(package_root / "delta"):  # the carve moves only such a module
                return package_root / "delta" / match[2]
        return source / path

    return locate


# --- The carry's gate and plan -------------------------------------------------------------------


def _carry_gate(parent: Path) -> None:
    """Refuse a parent with a manifest finding or an uncommitted tracked change."""
    report = check_assets(parent)
    if report.has_findings:
        named = ", ".join(f"{found.kind} {found.subject}" for found in report.findings)
        raise RuntimeError(f"{parent} has {len(report.findings)} hard-asset finding(s): {named}")
    changed = _git(parent, "status", "--porcelain", "--untracked-files=no")
    if changed:
        paths = ", ".join(line.split(maxsplit=1)[1] for line in changed.splitlines())
        raise RuntimeError(f"{parent} has uncommitted changes: {paths}")


def _plan_against_build(parent: Path, source: Path) -> CarryPlan:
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
        pairs = ", ".join(f"{mine} and {other}" for mine, other in plan.case_collisions)
        raise RuntimeError(f"paths that differ only in case: {pairs}")


def _edited_since_first_commit(source: Path) -> set[str]:
    """The carved names of the paths a build commit after its first one touched."""
    root = _git(source, "rev-list", "--max-parents=0", "HEAD").split()[-1]
    logged = _git_nul(source, "log", "-z", "--format=", "--name-only", f"{root}..HEAD")
    native = is_app_native(source)
    return {_carved_name(rel, native) for rel in logged}


# --- Step bodies ---------------------------------------------------------------------------------


def validate_source(source: Path) -> str:
    source = Path(source)
    if not (source / ".git").exists():
        raise FileNotFoundError(
            f"{source} is not a git repository: no .git, and the carve copies tracked files"
        )
    for name in _REQUIRED_IN_SOURCE:
        if not (source / name).is_file():
            raise FileNotFoundError(f"{source} has no {name}")
    missing = [
        f"modules/{module}/src/delta (or src/app)"
        for module in MODULES
        if not any((source / "modules" / module / "src" / p).exists() for p in ("delta", "app"))
    ]
    if missing:
        raise FileNotFoundError(f"{source} lacks {', '.join(missing)}")
    return f"{source} is a build"


def _check_destination(dest: Path) -> str:
    if os.path.lexists(dest):
        raise FileExistsError(f"destination already exists: {dest}")
    if not dest.parent.exists():
        raise FileNotFoundError(f"destination's parent directory does not exist: {dest.parent}")
    return f"{dest} is free"


def _copy_entry(source: Path, target: Path) -> bool:
    """Copy one file or symlink; False for a path the working tree holds neither at."""
    if source.is_symlink():
        target.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(os.readlink(source), target)
    elif source.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        os.chmod(target, stat.S_IMODE(source.stat().st_mode) & 0o777)
    else:
        return False
    return True


def _check_carry(source: Path, parent: Path) -> str:
    _carry_gate(parent)
    rules = load_manifest(parent)
    plan = _plan_against_build(parent, source)
    _refuse_case_collisions(plan)
    detail = f"{len(rules)} rule(s); preview against {source.name}: {plan.summary()}"
    # Report only: the parent's copy still wins.
    replaced = sorted(_edited_since_first_commit(source) & set(plan.parent_wins))
    if replaced:
        detail += (
            f"; the parent's copy replaces {len(replaced)} file(s) the build edited after "
            f"scaffolding: {', '.join(replaced)}"
        )
    return detail


def _copy_tree(source: Path, dest: Path, parent: Path | None = None) -> str:
    withheld: set[str] = set()
    from_parent: set[str] = set()
    if parent is not None:
        _carry_gate(parent)
        plan = _plan_against_build(parent, source)
        withheld = {*plan.exclude, *plan.remove}
        from_parent = set(plan.parent_wins)

    dest.mkdir(parents=True)  # never into a directory that was already there
    try:
        tracked = _tracked_files(source)
        travelling = [rel for rel in tracked if not is_build_run_state(rel)]
        native = is_app_native(source)
        copied = left_out = taken = 0
        for rel in travelling:
            carved = _carved_name(rel, native)  # the plan speaks in carved names
            if carved in withheld:
                left_out += 1
            elif carved in from_parent:
                # Put at the build's own name, so the move takes it where the plan said. The
                # later rewrites treat it as any file; the carry restores the parent's bytes.
                taken += _copy_entry(parent / carved, dest / rel)
            else:
                copied += _copy_entry(source / rel, dest / rel)
        # A tracked .env has travelled already, and is counted as a tracked file.
        env = ".env" not in travelling and _copy_entry(source / ".env", dest / ".env")
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    detail = (
        f"{copied + taken} tracked files{' + .env' if env else ''}; "
        f"{len(tracked) - len(travelling)} build run-state file(s) skipped"
    )
    if parent is not None:
        detail += f"; {left_out} left out by {parent.name}'s manifest"
        detail += f"; {taken} taken from {parent.name}"
    return detail


def _move_packages(source: Path, dest: Path) -> str:
    if is_app_native(source):
        return "native build — nothing moved"
    moves = []
    for module in MODULES:
        src = dest / "modules" / module / "src"
        if not os.path.lexists(src / "delta"):
            continue
        if os.path.lexists(src / "app"):
            raise FileExistsError(f"cannot move src/delta: {src / 'app'} already exists")
        moves.append((module, src))
    # Every module is checked before any is moved.
    for _, src in moves:
        os.rename(src / "delta", src / "app")
    return f"src/delta moved to src/app in: {', '.join(m for m, _ in moves) or 'no module'}"


def _rewrite_file(path: Path, rewrite: Callable[[str], str]) -> bool:
    """Rewrite a file in place, its line endings and undecodable bytes kept; whether it changed."""
    with open(path, encoding="utf-8", errors=_KEEP_BYTES, newline="") as handle:
        text = handle.read()
    rewritten = rewrite(text)
    if rewritten == text:
        return False
    with open(path, "w", encoding="utf-8", errors=_KEEP_BYTES, newline="") as handle:
        handle.write(rewritten)
    return True


def _rename_namespace(source: Path, dest: Path) -> str:
    if is_app_native(source):
        return "native build — nothing renamed"
    count = sum(_rewrite_file(path, apply_namespace_rename) for path in iter_rename_targets(dest))
    return f"{count} file(s) renamed to app"


def _rewrite_pyproject(source: Path, dest: Path) -> str:
    rewritten, links = [], []
    for rel in PYPROJECT_PATHS:
        path = dest / rel
        if path.is_symlink():
            links.append(f"{rel} is a symlink — skipped")
        elif path.is_file():
            # Universal newlines: the name pattern ends at a bare "\n".
            text = path.read_text(encoding="utf-8", errors=_KEEP_BYTES)
            text = rewrite_pyproject_text(text, source.name, dest.name)
            path.write_text(text, encoding="utf-8", errors=_KEEP_BYTES)
            rewritten.append(rel)
    return "; ".join([f"rewrote {', '.join(rewritten) or 'nothing'}", *links])


def _rewrite_env(dest: Path) -> str:
    path = dest / ".env"
    if path.is_symlink():
        return ".env is a symlink — skipped, nothing written through it"
    if not path.is_file():
        return "no .env — nothing repointed"
    line = re.compile(r"^([ \t]*(?:export[ \t]+)?HOST_PROJECT_ROOT[ \t]*=)[^\r\n]*", re.M)
    found = 0

    def repoint(text: str) -> str:
        nonlocal found
        text, found = line.subn(lambda m: f"{m.group(1)}{dest}", text)
        return text

    _rewrite_file(path, repoint)
    if not found:
        return "no HOST_PROJECT_ROOT line in .env — nothing repointed"
    return f"HOST_PROJECT_ROOT repointed to {dest}"


def _rewrite_compose(source: Path, dest: Path) -> str:
    path = dest / _COMPOSE_FILE
    if path.is_symlink():
        return f"{_COMPOSE_FILE} is a symlink — skipped, nothing written through it"
    if not path.is_file():
        raise FileNotFoundError(f"no {_COMPOSE_FILE} in {dest}")
    text = path.read_text(encoding="utf-8", errors=_KEEP_BYTES)
    text, notes = rewrite_compose_text(text, source, dest)
    path.write_text(text, encoding="utf-8", errors=_KEEP_BYTES)
    return "; ".join([f"{_COMPOSE_FILE} rewritten", *notes])


def _rewrite_gitignore(dest: Path) -> str:
    path = dest / ".gitignore"
    if path.is_symlink():
        return ".gitignore is a symlink — skipped, nothing written through it"
    if not path.is_file():
        return "no .gitignore"
    changed = _rewrite_file(path, rewrite_gitignore_text)
    return "poetry.lock no longer ignored" if changed else "no poetry.lock line in .gitignore"


def _verify_namespace(dest: Path) -> str:
    findings = verify_namespace(dest)
    if findings:
        shown = "; ".join(findings[:_MAX_FINDINGS_SHOWN])
        raise RuntimeError(f"{len(findings)} namespace finding(s): {shown}")
    return "no namespace findings"


def _git_init(source: Path, dest: Path) -> str:
    message = f"feat: promote {source.name} to {dest.name}"
    _git(dest, "init", "-b", "main")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-m", message)
    return message


def host_poetry_install(dest: Path) -> str:
    run(
        ["poetry", "install", "--no-interaction"],
        cwd=dest,
        env=_host_env(),
        timeout=_POETRY_TIMEOUT,
    )
    return "host dependencies installed"


def docker_rebuild(dest: Path) -> str:
    for args in (["down"], ["up", "-d", "--build"]):
        run(["docker", "compose", *args], cwd=dest, env=_compose_env(dest), timeout=_DOCKER_TIMEOUT)
    if not poll_container_up(dest):
        raise RuntimeError(
            f"the {_SERVICE} container was not Up within {_CONTAINER_UP_TIMEOUT} seconds"
        )
    return "stack rebuilt; the container is Up"


def _exec_in_container(dest: Path, *command: str) -> str:
    return run(
        ["docker", "compose", "exec", "-T", _SERVICE, *command],
        cwd=dest,
        env=_compose_env(dest),
        timeout=_POETRY_TIMEOUT,
    )


def container_poetry_install(dest: Path, module: str) -> str:
    _exec_in_container(
        dest, "bash", "-c", f"cd /app/modules/{module} && poetry install --no-interaction"
    )
    return f"{module} dependencies installed in the container"


def verify_host_import(dest: Path) -> str:
    run(
        ["poetry", "run", "python3", "-c", _IMPORT_CHECK],
        cwd=dest,
        env=_host_env(),
        timeout=_POETRY_TIMEOUT,
    )
    return "app imports on the host"


def verify_container_import(dest: Path) -> str:
    _exec_in_container(dest, "python3", "-c", _IMPORT_CHECK)
    return "app imports in the container"


def _commit_lockfiles(dest: Path) -> str:
    present = sorted(rel for rel in _LOCKFILES if (dest / rel).is_file())
    if not present:
        return "no lockfiles present — nothing to commit"
    _git(dest, "add", "--", *present)  # never -f: an ignored lockfile must fail here
    changed = _git(dest, "diff", "--cached", "--name-only", "--", *present).splitlines()
    if not changed:
        return "lockfiles already committed — no change"
    # The paths again: whatever else is staged stays out of this commit.
    _git(dest, "commit", "-m", _LOCKFILE_SUBJECT, "--", *changed)
    return f"committed {len(changed)}: {', '.join(changed)}"


# --- The carry -----------------------------------------------------------------------------------


def _literal(paths: list[str]) -> list[str]:
    """Pathspecs git never reads as globs."""
    return [f":(literal){path}" for path in paths]


def _place_from_parent(parent: Path, dest: Path, rel: str) -> None:
    """Put the parent's file or link at `dest/rel`, writing through no link."""
    for ancestor in list(PurePosixPath(rel).parents)[:-1]:
        if (dest / ancestor).is_symlink():
            raise RuntimeError(f"cannot carry {rel}: {dest / ancestor} is a symlink")
    target = dest / rel
    if os.path.lexists(target):
        os.unlink(target)
    _copy_entry(parent / rel, target)


def _copy_assets(source: Path, dest: Path, parent: Path) -> str:
    _carry_gate(parent)  # again: a resume from `carry` never ran `carve:check_carry`
    rules = load_manifest(parent)
    parent_paths = tracked_paths(parent)
    dest_paths = tracked_paths(dest)
    plan = plan_carry(parent, rules, parent_paths, dest, dest_paths)
    _refuse_case_collisions(plan)

    held = set(dest_paths)
    removals = [path for path in (*plan.remove, *plan.exclude) if path in held]
    if removals:
        _git(dest, "rm", "-q", "--", *_literal(removals))
    for rel in (*plan.carry, *plan.parent_wins):
        _place_from_parent(parent, dest, rel)
    _git(dest, "add", "-u")  # also what an earlier, failed carry had copied over
    if plan.carry:
        _git(dest, "add", "-f", "--", *_literal(plan.carry))

    fields = _git_nul(dest, "diff", "--cached", "--name-status", "--no-renames", "-z")
    staged = list(zip(fields[::2], fields[1::2]))
    if not staged:
        promoted = _git(
            dest, "log", "-1", f"--format=%(trailers:key={PROMOTED_BUILD_TRAILER},valueonly)"
        )
        if promoted == source.name:
            return f"nothing to carry — {plan.summary()}"

    # What was done is read off the index: a resumed carry's fresh plan no longer shows it.
    carried = [path for status, path in staged if status == "A"]
    won = [path for status, path in staged if status in ("M", "T")]
    deleted = [path for status, path in staged if status == "D"]
    excluded_here = {
        path
        for path, rule in classify(deleted, rules).items()
        if rule is not None and rule.promote == "exclude"
    }
    excluded = excluded_here | (set(plan.exclude) & set(parent_paths))

    origin = f"{parent.name}@{_git(parent, 'rev-parse', '--short', 'HEAD')}"
    paragraphs = [
        f"chore: carry the hard assets forward from {origin}",
        f"Manifest hard-assets.toml: {len(carried)} carried, {len(plan.archive)} archived, "
        f"{len(plan.drop)} dropped, {len(excluded)} excluded, "
        f"{len(deleted) - len(excluded_here)} removed; {len(won)} parent wins, "
        f"{len(plan.build_kept)} build kept.",
    ]
    for heading, paths in (
        ("Parent wins (overwrote the build's copy):", won),
        ("Build kept (differs from the parent; the build's copy stays):", plan.build_kept),
    ):
        if paths:
            paragraphs.append("\n".join([heading, *(f"- {path}" for path in paths)]))
    paragraphs.append(f"{PROMOTED_BUILD_TRAILER}: {source.name}")
    _git(dest, "commit", "--allow-empty", "-m", "\n\n".join(paragraphs))
    return f"committed from {origin}: {len(carried)} carried, {len(won)} parent wins"


def restart_container(dest: Path) -> str:
    """Restart the stack and check that it sees every directive the host holds."""
    run(
        ["docker", "compose", "restart", _SERVICE],
        cwd=dest,
        env=_compose_env(dest),
        timeout=_DOCKER_TIMEOUT,
    )
    if not poll_container_up(dest):
        raise RuntimeError(
            f"the {_SERVICE} container was not Up within {_CONTAINER_UP_TIMEOUT} seconds"
        )
    directives = dest / ".ai" / "_directives"
    if not directives.exists():
        return "container restarted"
    output = _exec_in_container(dest, "sh", "-c", _DIRECTIVES_COUNT)
    try:
        seen = int(output)
    except ValueError:
        raise RuntimeError(
            f"the container's count of .ai/_directives is not a number: {output!r}"
        ) from None
    held = len(list(directives.iterdir()))
    if seen != held:
        raise RuntimeError(
            f".ai/_directives holds {held} entries on the host but {seen} in the container"
        )
    return f"container restarted; it sees all {held} entries of .ai/_directives"


def _check_references(dest: Path) -> str:
    """Report `dest`'s dangling citations. Report only: this step never fails a promotion."""
    from delta_console.references import find_dangling  # `references` imports this module

    try:
        said = find_dangling(dest).summary()
    except (OSError, RuntimeError) as exc:
        said = f"references not checked: {exc}"
    return f"{said} — details: deltactl promote refs --framework-root {dest}"


# --- The promotion-------------------------------------------------------------------------------


def build_steps(source: Path, dest: Path, parent: Path | None = None) -> list[Step]:
    """The steps that carve `source` into `dest`, wire it and seal it; with a `parent`, also
    those that check and carry its hard assets and report the citations left dangling."""
    source, dest = Path(source), Path(dest)
    parent = None if parent is None else Path(parent)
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
    if parent is not None:
        steps.insert(
            2, Step("carve:check_carry", lambda: _check_carry(source, parent), readonly=True)
        )
        steps += [
            Step("carry:copy_assets", lambda: _copy_assets(source, dest, parent)),
            Step("carry:restart_container", lambda: restart_container(dest)),
            Step("carry:check_references", lambda: _check_references(dest)),
        ]
    return steps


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
    """Promote the build at `source` into a new framework at `dest`."""
    # Lexical only: resolving would follow a broken-symlink destination past its own check.
    dest_path = Path(dest).expanduser()
    if not dest_path.is_absolute():
        dest_path = Path(os.path.abspath(dest_path))
    source_path = Path(source).expanduser().resolve()
    parent_path = None if parent is None else Path(parent).expanduser().resolve()
    return run_steps(
        build_steps(source_path, dest_path, parent_path),
        dry_run=dry_run,
        stop_after=stop_after,
        resume_from=resume_from,
        on_step=on_step,
    )
