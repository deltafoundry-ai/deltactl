"""The promotion executor: carve a completed build into a fresh parent, wire it, and seal it.

Host-direct and factory-free: it shells `git`, `poetry` and `docker compose`, and rewrites text. The
phased runner is `delta_console.steps`; this module holds the profile (the constants, the rename
engine, the AST verifier, the step helpers and the step list).
"""

import ast
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Iterable
from pathlib import Path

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
PYPROJECT_PATHS = (
    "pyproject.toml",
    "modules/core/pyproject.toml",
    "modules/orchestrator/pyproject.toml",
)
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

_LOCKFILES = ("poetry.lock", *(f"modules/{m}/poetry.lock" for m in MODULES))
_IMPORT_CHECK = "import app.core; import app.orchestrator; print('OK')"


def is_build_run_state(rel: str) -> bool:
    """True for a path that is the build's own run state, which the carve never copies."""
    return (
        rel in _BUILD_RUN_STATE_FILES
        or any(rel.startswith(prefix) for prefix in _BUILD_RUN_STATE_DIRS)
        or bool(_BUILD_RUN_LOG_RE.fullmatch(rel))
    )


# ---- the namespace rename -----------------------------------------------------------------------

_RENAME_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bdelta\.(" + "|".join(_PROMOTED_PACKAGES) + r")\b"), r"app.\1"),
    (re.compile(r"(/\s*)([\"'])delta\2"), r"\1\2app\2"),
    (re.compile(r"\bsrc/delta\b"), "src/app"),
    (re.compile(r"\bdelta/(" + "|".join(_PACKAGE_DIRS) + r")\b"), r"app/\1"),
    (re.compile(r"(\.(?:startswith|endswith)\()([\"'])delta(\.?)\2"), r"\1\2app\3\2"),
]


def is_app_native(root: Path) -> bool:
    """True when every module holds `src/app` and none holds `src/delta`."""
    root = Path(root)
    return all((root / "modules" / m / "src" / "app").exists() for m in MODULES) and not any(
        (root / "modules" / m / "src" / "delta").exists() for m in MODULES
    )


def apply_namespace_rename(text: str) -> str:
    for pattern, replacement in _RENAME_RULES:
        text = pattern.sub(replacement, text)
    return text


def _walk_files(base: Path) -> list[Path]:
    """Every regular file under `base`, never through a symlink (a linked directory is not entered)."""
    found: list[Path] = []
    if base.is_symlink() or not base.is_dir():
        return found
    for current, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames.sort()
        for name in filenames:
            path = Path(current) / name
            if path.is_file() and not path.is_symlink():
                found.append(path)
    return sorted(found)


def iter_rename_targets(root: Path) -> list[Path]:
    root = Path(root)
    targets: list[Path] = []
    for directory in _RENAME_DIRS:
        targets += [
            p for p in _walk_files(root / directory) if p.suffix in _RENAME_SUFFIXES
        ]
    for name in _RENAME_FILES:
        path = root / name
        if path.is_file() and not path.is_symlink():
            targets.append(path)
    return targets


def is_rename_target(rel: str) -> bool:
    if rel in _RENAME_FILES:
        return True
    return rel.split("/")[0] in _RENAME_DIRS and Path(rel).suffix in _RENAME_SUFFIXES


# ---- the AST verifier ---------------------------------------------------------------------------


class _Scope:
    def __init__(self, kind: str, names: set[str]) -> None:
        self.kind = kind  # "module" | "function" | "class"
        self.names = names


def _arg_names(args: ast.arguments) -> set[str]:
    names = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg is not None:
        names.add(args.vararg.arg)
    if args.kwarg is not None:
        names.add(args.kwarg.arg)
    return names


def _bound_in(nodes: Iterable[ast.AST]) -> set[str]:
    """The names a scope's own statements bind, not entering a nested scope."""
    names: set[str] = set()
    stack = list(nodes)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            continue
        if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    names.add(alias.asname)
                # a plain `import delta` binds nothing for the read rule: it is an import finding
                elif alias.name.split(".")[0] != "delta":
                    names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names.add(alias.asname or alias.name)
        elif isinstance(node, ast.MatchAs) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.MatchStar) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            names.add(node.rest)
        stack.extend(ast.iter_child_nodes(node))
    return names


class _NamespaceVisitor:
    def __init__(self, rel: str) -> None:
        self.rel = rel
        self.findings: list[tuple[int, str]] = []

    def add(self, node: ast.AST, reason: str) -> None:
        self.findings.append((getattr(node, "lineno", 0), f"{self.rel}:{getattr(node, 'lineno', 0)}: {reason}"))

    @staticmethod
    def _bound(scopes: tuple[_Scope, ...], name: str) -> bool:
        for depth, scope in enumerate(reversed(scopes)):
            if scope.kind == "class" and depth != 0:
                continue  # a class body's names are visible to that body only
            if name in scope.names:
                return True
        return False

    def visit_all(self, nodes: Iterable[ast.AST], scopes: tuple[_Scope, ...]) -> None:
        for node in nodes:
            self.visit(node, scopes)

    def visit(self, node: ast.AST, scopes: tuple[_Scope, ...]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self.visit_all(node.decorator_list, scopes)
            self._visit_signature(node.args, scopes)
            if node.returns is not None:
                self.visit(node.returns, scopes)
            inner = scopes + (_Scope("function", _arg_names(node.args) | _bound_in(node.body)),)
            self.visit_all(node.body, inner)
        elif isinstance(node, ast.Lambda):
            self._visit_signature(node.args, scopes)
            inner = scopes + (_Scope("function", _arg_names(node.args)),)
            self.visit(node.body, inner)
        elif isinstance(node, ast.ClassDef):
            self.visit_all(node.decorator_list, scopes)
            self.visit_all(node.bases, scopes)
            self.visit_all([k.value for k in node.keywords], scopes)
            inner = scopes + (_Scope("class", _bound_in(node.body)),)
            self.visit_all(node.body, inner)
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            self.visit(node.generators[0].iter, scopes)
            targets: set[str] = set()
            for generator in node.generators:
                targets |= _bound_in([generator.target])
            inner = scopes + (_Scope("function", targets),)
            for position, generator in enumerate(node.generators):
                self.visit(generator.target, inner)
                if position:
                    self.visit(generator.iter, inner)
                self.visit_all(generator.ifs, inner)
            if isinstance(node, ast.DictComp):
                self.visit(node.key, inner)
                self.visit(node.value, inner)
            else:
                self.visit(node.elt, inner)
        else:
            self._visit_plain(node, scopes)
            for child in ast.iter_child_nodes(node):
                self.visit(child, scopes)

    def _visit_signature(self, args: ast.arguments, scopes: tuple[_Scope, ...]) -> None:
        self.visit_all(args.defaults, scopes)
        self.visit_all([d for d in args.kw_defaults if d is not None], scopes)
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
            if arg is not None and arg.annotation is not None:
                self.visit(arg.annotation, scopes)

    def _visit_plain(self, node: ast.AST, scopes: tuple[_Scope, ...]) -> None:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "delta" or alias.name.startswith("delta."):
                    self.add(node, f"import of the delta package ({alias.name})")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level == 0 and (module == "delta" or module.startswith("delta.")):
                self.add(node, f"import from the delta package ({module})")
        elif isinstance(node, ast.Name):
            if node.id == "delta" and isinstance(node.ctx, ast.Load) and not self._bound(scopes, "delta"):
                self.add(node, "read of an unbound name delta")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "delta/" in node.value or "/delta" in node.value:
                self.add(node, f"string constant holds a delta path ({node.value!r})")
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            for operand in (node.left, node.right):
                if isinstance(operand, ast.Constant) and operand.value == "delta":
                    self.add(operand, 'the path segment "delta" in a / operation')
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            for arg in node.args:
                if isinstance(arg, ast.Constant) and arg.value == "delta":
                    self.add(arg, 'the string "delta" passed to a method call')


def _verify_file(root: Path, rel: str) -> list[str]:
    try:
        tree = ast.parse((root / rel).read_bytes(), filename=rel)
    except (SyntaxError, ValueError, RecursionError, OSError) as exc:
        return [f"{rel}: unparseable ({exc})"]
    visitor = _NamespaceVisitor(rel)
    scopes = (_Scope("module", _bound_in(tree.body)),)
    visitor.visit_all(tree.body, scopes)
    return [text for _, text in sorted(visitor.findings, key=lambda f: f[0])]


def _is_sweepable(root: Path, rel: str) -> bool:
    parts = rel.split("/")
    if ".." in parts or parts[0] not in _RENAME_DIRS or not rel.endswith(".py"):
        return False
    path = root / rel
    return path.is_file() and not path.is_symlink()


def verify_namespace(root: Path, paths: list[str] | None = None) -> list[str]:
    """Findings of every `.py` file under `modules/` and `scripts/` (or just `paths`) still naming `delta`."""
    root = Path(root)
    if paths is None:
        rels = [
            p.relative_to(root).as_posix()
            for directory in _RENAME_DIRS
            for p in _walk_files(root / directory)
            if p.suffix == ".py"
        ]
    else:
        rels = [rel for rel in paths if _is_sweepable(root, rel)]
    findings: list[str] = []
    for rel in rels:
        findings += _verify_file(root, rel)
    return findings


# ---- pure text rewrites -------------------------------------------------------------------------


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
    text: str, source: Path | str, dest: Path | str, name: str | None = None
) -> tuple[str, list[str]]:
    dest_name = name if name is not None else Path(dest).name
    notes: list[str] = []
    if str(source):
        text = text.replace(str(source), str(dest))
    text = re.sub(r"^name:[^\r\n]*", lambda m: f'name: "{dest_name}"', text, flags=re.M)
    if ":/app/data" not in text:
        lines = text.splitlines(keepends=True)
        for index, line in enumerate(lines):
            if "/var/run/docker.sock" in line:
                indent = line[: len(line) - len(line.lstrip())]
                ending = line[len(line.rstrip("\r\n")) :] or "\n"
                lines.insert(index, f"{indent}- {dest}/data:/app/data{ending}")
                text = "".join(lines)
                notes.append("injected data mount")
                break
        else:
            notes.append("WARNING: no docker socket line — the /app/data mount was not injected")
    return text, notes


def rewrite_gitignore_text(text: str) -> str:
    return "".join(
        line for line in text.splitlines(keepends=True) if line.strip() != "poetry.lock"
    )


# ---- subprocess primitives ----------------------------------------------------------------------


def _run_raw(
    cmd: list[str] | str,
    *,
    timeout: int,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    shell: bool = False,
    text: bool = True,
) -> subprocess.CompletedProcess:
    cmd_str = " ".join(cmd) if isinstance(cmd, list) else cmd
    result = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        shell=shell,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=text,
        timeout=timeout,
    )
    if result.returncode != 0:
        out, err = result.stdout, result.stderr
        if not text:
            out, err = os.fsdecode(out or b""), os.fsdecode(err or b"")
        tail = (err or "").strip() or (out or "").strip()
        raise RuntimeError(f"`{cmd_str}` exited {result.returncode}: {tail[-400:]}")
    return result


def run(
    cmd: list[str] | str,
    *,
    timeout: int,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    shell: bool = False,
) -> str:
    """Run a command with stdin closed; its stripped stdout, or a RuntimeError on a non-zero exit."""
    return (_run_raw(cmd, timeout=timeout, cwd=cwd, env=env, shell=shell).stdout or "").strip()


def _host_env() -> dict[str, str]:
    env = dict(os.environ)
    venv = env.pop("VIRTUAL_ENV", None)
    env.pop("POETRY_ACTIVE", None)
    if venv and "PATH" in env:
        venv_bin = os.path.normpath(f"{venv}/bin")
        env["PATH"] = os.pathsep.join(
            entry for entry in env["PATH"].split(os.pathsep) if os.path.normpath(entry) != venv_bin
        )
    return env


def _compose_env(dest: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOST_PROJECT_ROOT"] = str(Path(dest).resolve())
    return env


# ---- step helpers -------------------------------------------------------------------------------


def validate_source(source: Path) -> str:
    source = Path(source)
    if not source.is_dir() or not (source / ".git").exists():
        raise FileNotFoundError("source must be a git repository (carve copies tracked files)")
    missing = [name for name in _REQUIRED_IN_SOURCE if not (source / name).is_file()]
    if missing:
        raise FileNotFoundError(f"source is missing {', '.join(missing)}")
    missing = [
        f"modules/{m}/src/delta (or src/app)"
        for m in MODULES
        if not (source / "modules" / m / "src" / "delta").exists()
        and not (source / "modules" / m / "src" / "app").exists()
    ]
    if missing:
        raise FileNotFoundError(f"source is missing {', '.join(missing)}")
    return f"valid source {source.name}"


def host_poetry_install(dest: Path) -> str:
    run(
        ["poetry", "install", "--no-interaction"],
        cwd=dest,
        env=_host_env(),
        timeout=_POETRY_TIMEOUT,
    )
    return "host poetry install complete"


def docker_rebuild(dest: Path) -> str:
    env = _compose_env(dest)
    run(["docker", "compose", "down"], cwd=dest, env=env, timeout=_DOCKER_TIMEOUT)
    run(["docker", "compose", "up", "-d", "--build"], cwd=dest, env=env, timeout=_DOCKER_TIMEOUT)
    if not poll_container_up(dest, timeout=_CONTAINER_UP_TIMEOUT):
        raise RuntimeError("container failed to reach Up status")
    return "container rebuilt and Up"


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
    return f"container poetry install complete for {module}"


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


def _compose_project_name(root: Path) -> str:
    """The `name:` of the first compose file holding a non-empty one, else the directory's name."""
    for file_name in _COMPOSE_FILE_NAMES:
        path = Path(root) / file_name
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in re.finditer(r"^name:([^\r\n]*)", text, flags=re.M):
            raw = match.group(1)
            value = raw.strip()
            if value[:1] in ("'", '"') and value.find(value[0], 1) > 0:
                value = value[1 : value.find(value[0], 1)]
            else:
                value = raw.split(" #", 1)[0].strip()
            if value:
                return value
    return Path(root).name


def poll_container_up(root: Path, timeout: int = _CONTAINER_UP_TIMEOUT) -> bool:
    """Poll the stack's `delta` service until it is `Up`; False when `timeout` runs out."""
    project = _compose_project_name(root)
    argv = [
        "docker",
        "ps",
        "--filter",
        f"label=com.docker.compose.project={project}",
        "--filter",
        "label=com.docker.compose.service=delta",
        "--format",
        "{{.Status}}",
    ]
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        try:
            probe = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=_compose_env(root),
                timeout=left,
            )
        except subprocess.TimeoutExpired:
            return False
        if probe.returncode == 0 and (probe.stdout or "").strip().startswith("Up"):
            return True
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        time.sleep(min(_POLL_INTERVAL, left))


# ---- carve steps --------------------------------------------------------------------------------


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8", errors="surrogateescape")


def _write(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8", errors="surrogateescape"))


def _is_regular(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def check_destination(dest: Path) -> str:
    if os.path.lexists(dest):
        raise FileExistsError(f"destination already exists: {dest}")
    if not dest.parent.exists():
        raise FileNotFoundError(f"destination's parent directory does not exist: {dest.parent}")
    return f"{dest} is free"


def _copy_entry(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_symlink():
        os.symlink(os.readlink(src), dst)
    else:
        shutil.copyfile(src, dst)
        os.chmod(dst, src.stat().st_mode & 0o777)


def copy_tree(source: Path, dest: Path, parent: Path | None = None) -> str:
    left_out: set[str] = set()
    taken: set[str] = set()
    plan: CarryPlan | None = None
    native = is_app_native(source)
    if parent is not None:
        # The gate and the plan run before the mkdir: a refused carve leaves no destination.
        _carry_gate(parent)
        plan = _plan_against_build(parent, source)
        left_out = set(plan.exclude) | set(plan.remove)
        taken = set(plan.parent_wins)
    dest.mkdir(parents=True)  # no exist_ok: an existing destination is refused, never written into
    done = False
    try:
        listing = _run_raw(
            ["git", "ls-files", "-z"], cwd=source, timeout=_GIT_STEP_TIMEOUT, text=False
        ).stdout
        tracked = [os.fsdecode(p) for p in listing.split(b"\0") if p] if isinstance(
            listing, bytes
        ) else [p for p in listing.split("\0") if p]
        written = 0
        skipped = 0
        withheld = 0
        taken_count = 0
        copied: set[str] = set()
        for rel in tracked:
            if is_build_run_state(rel):
                skipped += 1
                continue
            carved = _carved_name(rel, native)
            if carved in left_out:
                withheld += 1
                continue
            src = source / rel
            if parent is not None and carved in taken:
                _copy_entry(parent / carved, dest / rel)
                copied.add(rel)
                written += 1
                taken_count += 1
                continue
            if not os.path.lexists(src):
                continue  # tracked, deleted from the working tree
            if not src.is_symlink() and src.is_dir():
                continue  # a gitlink: no file to copy
            _copy_entry(src, dest / rel)
            copied.add(rel)
            written += 1
        env_note = ""
        env_src = source / ".env"
        if ".env" not in copied and os.path.lexists(env_src) and (
            env_src.is_symlink() or env_src.is_file()
        ):
            _copy_entry(env_src, dest / ".env")
            env_note = " + .env"
        done = True
        detail = f"{written} tracked files{env_note}; {skipped} build run-state file(s) skipped"
        if parent is not None:
            detail += (
                f"; {withheld} left out by {parent.name}'s manifest; "
                f"{taken_count} taken from {parent.name}"
            )
        return detail
    finally:
        if not done:
            shutil.rmtree(dest, ignore_errors=True)


def move_packages(source: Path, dest: Path) -> str:
    if is_app_native(source):
        return "native build — no package to move"
    moved = 0
    for m in MODULES:
        old = dest / "modules" / m / "src" / "delta"
        new = dest / "modules" / m / "src" / "app"
        if not os.path.lexists(old):
            continue
        if os.path.lexists(new):
            raise FileExistsError(f"both {old} and {new} exist")
        old.rename(new)
        moved += 1
    return f"moved {moved} package(s) to app"


def rename_namespace(source: Path, dest: Path) -> str:
    if is_app_native(source):
        return "native build — nothing to rename"
    targets = iter_rename_targets(dest)
    changed = 0
    for path in targets:
        text = _read(path)
        new = apply_namespace_rename(text)
        if new != text:
            _write(path, new)
            changed += 1
    return f"rewrote {changed} of {len(targets)} files"


def rewrite_pyproject(source: Path, dest: Path) -> str:
    changed = 0
    seen = 0
    for rel in PYPROJECT_PATHS:
        path = dest / rel
        if not _is_regular(path):
            continue
        seen += 1
        text = _read(path)
        new = rewrite_pyproject_text(text, source.name, dest.name)
        if new != text:
            _write(path, new)
            changed += 1
    return f"rewrote {changed} of {seen} pyproject files"


def rewrite_env(dest: Path) -> str:
    path = dest / ".env"
    if path.is_symlink():
        return ".env is a symlink — skipped, nothing written through it"
    if not path.is_file():
        return "no .env — nothing repointed"
    text = _read(path)
    pattern = re.compile(r"^HOST_PROJECT_ROOT=[^\r\n]*", flags=re.M)
    if not pattern.search(text):
        return "no HOST_PROJECT_ROOT line in .env — nothing repointed"
    _write(path, pattern.sub(lambda m: f"HOST_PROJECT_ROOT={dest}", text))
    return "HOST_PROJECT_ROOT repointed"


def rewrite_compose(source: Path, dest: Path) -> str:
    for file_name in _COMPOSE_FILE_NAMES:
        path = dest / file_name
        if os.path.lexists(path):
            break
    else:
        raise FileNotFoundError(
            f"no compose file in the destination (looked for {', '.join(_COMPOSE_FILE_NAMES)})"
        )
    if path.is_symlink():
        return f"{file_name} is a symlink — skipped, nothing written through it"
    text, notes = rewrite_compose_text(_read(path), source, dest)
    _write(path, text)
    return "; ".join([f"{file_name} rewritten", *notes])


def rewrite_gitignore(dest: Path) -> str:
    path = dest / ".gitignore"
    if not _is_regular(path):
        return "no .gitignore — nothing to rewrite"
    text = _read(path)
    _write(path, rewrite_gitignore_text(text))
    return ".gitignore rewritten"


def verify_carve_namespace(dest: Path) -> str:
    findings = verify_namespace(dest)
    if findings:
        more = f" (and {len(findings) - 8} more)" if len(findings) > 8 else ""
        raise RuntimeError(
            f"{len(findings)} namespace finding(s): " + "; ".join(findings[:8]) + more
        )
    return "no delta references remain"


def git_init(source: Path, dest: Path) -> str:
    run(["git", "init", "-b", "main"], cwd=dest, timeout=_GIT_STEP_TIMEOUT)
    run(["git", "add", "-A"], cwd=dest, timeout=_GIT_STEP_TIMEOUT)
    run(
        ["git", "commit", "-m", f"feat: promote {source.name} to {dest.name}"],
        cwd=dest,
        timeout=_GIT_STEP_TIMEOUT,
    )
    return "genesis commit on main"


def commit_lockfiles(dest: Path) -> str:
    present = [rel for rel in _LOCKFILES if (dest / rel).is_file()]
    if not present:
        return "no lockfiles present — nothing to commit"
    run(["git", "add", "--", *present], cwd=dest, timeout=_GIT_STEP_TIMEOUT)
    staged = sorted(
        line
        for line in run(
            ["git", "diff", "--cached", "--name-only", "--", *present],
            cwd=dest,
            timeout=_GIT_STEP_TIMEOUT,
        ).splitlines()
        if line
    )
    if not staged:
        return "lockfiles already committed — no change"
    run(
        ["git", "commit", "-m", "chore: add poetry.lock files from promotion", "--", *staged],
        cwd=dest,
        timeout=_GIT_STEP_TIMEOUT,
    )
    return f"committed {len(staged)}: {', '.join(staged)}"


# ---- the hard-asset carry -----------------------------------------------------------------------


def _carved_name(path: str, native: bool) -> str:
    """The name a build path has once carved: `modules/<m>/src/delta/` becomes `src/app/`."""
    if native:
        return path
    for m in MODULES:
        old = f"modules/{m}/src/delta/"
        if path.startswith(old):
            return f"modules/{m}/src/app/" + path[len(old) :]
    return path


def carved_paths(source: Path) -> list[str]:
    """What the carve will produce from `source`: its tracked files minus run state, carved names."""
    source = Path(source)
    native = is_app_native(source)
    return sorted(
        {_carved_name(rel, native) for rel in tracked_paths(source) if not is_build_run_state(rel)}
    )


def carved_file(source: Path) -> Callable[[str], Path]:
    """The inverse of `carved_paths`: where a carved path's bytes are read in `source`."""
    source = Path(source)
    native = is_app_native(source)

    def locate(path: str) -> Path:
        if not native:
            for m in MODULES:
                new = f"modules/{m}/src/app/"
                if path.startswith(new):
                    return source / f"modules/{m}/src/delta/{path[len(new):]}"
        return source / path

    return locate


def _plan_against_build(parent: Path, source: Path) -> CarryPlan:
    return plan_carry(
        parent,
        load_manifest(parent),
        tracked_paths(parent),
        source,
        carved_paths(source),
        other_file=carved_file(source),
    )


def _carry_gate(parent: Path) -> None:
    """The parent must hold no manifest finding and no uncommitted tracked change."""
    report = check_assets(parent)
    if report.findings:
        listed = "; ".join(f"{f.kind} {f.subject}" for f in report.findings)
        raise RuntimeError(f"{parent.name} has {len(report.findings)} hard-asset finding(s): {listed}")
    dirty = run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=parent,
        timeout=_GIT_STEP_TIMEOUT,
    )
    if dirty:
        raise RuntimeError(
            f"{parent.name} has uncommitted changes to tracked files: "
            + "; ".join(line.strip() for line in dirty.splitlines())
        )


def _git_lines_z(cmd: list[str], cwd: Path) -> list[str]:
    out = _run_raw(cmd, cwd=cwd, timeout=_GIT_STEP_TIMEOUT, text=False).stdout
    return [name for name in out.decode("utf-8", errors="surrogateescape").split("\0") if name]


def _build_edits(source: Path, wins: set[str]) -> list[str]:
    """The parent-wins paths a build commit edited after the build's first commit."""
    if not wins:
        return []
    roots = run(["git", "rev-list", "--max-parents=0", "HEAD"], cwd=source, timeout=_GIT_STEP_TIMEOUT)
    if not roots:
        return []
    first = roots.splitlines()[0].strip()
    native = is_app_native(source)
    edited = {
        _carved_name(name.strip("\n"), native)
        for name in _git_lines_z(["git", "log", "-z", "--format=", "--name-only", f"{first}..HEAD"], source)
    }
    return sorted(edited & wins)


def check_carry(source: Path, parent: Path) -> str:
    _carry_gate(parent)
    plan = _plan_against_build(parent, source)
    if plan.case_collisions:
        pairs = ", ".join(f"{a} / {b}" for a, b in plan.case_collisions)
        raise RuntimeError(f"{len(plan.case_collisions)} case-only collision(s): {pairs}")
    detail = (
        f"{len(load_manifest(parent))} rule(s); preview against {source.name}: {plan.summary()}"
    )
    edits = _build_edits(source, set(plan.parent_wins))
    if edits:
        detail += (
            f"; the parent's copy replaces {len(edits)} file(s) the build edited after "
            f"scaffolding: {', '.join(edits)}"
        )
    return detail


def _literal(path: str) -> str:
    return f":(literal){path}"


def _chunks(items: list[str], size: int = 500) -> Iterable[list[str]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _place(src: Path, dst: Path) -> None:
    """Copy one tracked entry, unlinking the destination first so nothing is written through a link."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(dst):
        if dst.is_dir() and not dst.is_symlink():
            shutil.rmtree(dst)
        else:
            os.unlink(dst)
    if src.is_symlink():
        os.symlink(os.readlink(src), dst)
    else:
        shutil.copyfile(src, dst)
        os.chmod(dst, src.stat().st_mode & 0o777)


def _staged_changes(dest: Path) -> list[tuple[str, str]]:
    out = _run_raw(
        ["git", "diff", "--cached", "--name-status", "--no-renames", "-z"],
        cwd=dest,
        timeout=_GIT_STEP_TIMEOUT,
        text=False,
    ).stdout
    fields = out.decode("utf-8", errors="surrogateescape").split("\0")
    if fields and fields[-1] == "":
        fields.pop()
    return [(fields[i], fields[i + 1]) for i in range(0, len(fields) - 1, 2)]


def copy_assets(source: Path, dest: Path, parent: Path) -> str:
    _carry_gate(parent)
    rules = load_manifest(parent)
    parent_paths = tracked_paths(parent)
    dest_paths = tracked_paths(dest)
    plan = plan_carry(parent, rules, parent_paths, dest, dest_paths)
    if plan.case_collisions:
        pairs = ", ".join(f"{a} / {b}" for a, b in plan.case_collisions)
        raise RuntimeError(f"{len(plan.case_collisions)} case-only collision(s): {pairs}")

    held = set(dest_paths)
    deletions = sorted((set(plan.remove) | set(plan.exclude)) & held)
    for chunk in _chunks(deletions):
        run(["git", "rm", "-q", "--", *map(_literal, chunk)], cwd=dest, timeout=_GIT_STEP_TIMEOUT)

    for rel in sorted({*plan.carry, *plan.parent_wins}):
        _place(parent / rel, dest / rel)

    run(["git", "add", "-u"], cwd=dest, timeout=_GIT_STEP_TIMEOUT)
    for chunk in _chunks(plan.carry):
        run(["git", "add", "-f", "--", *map(_literal, chunk)], cwd=dest, timeout=_GIT_STEP_TIMEOUT)

    staged = _staged_changes(dest)
    added = [path for code, path in staged if code == "A"]
    wins = sorted(path for code, path in staged if code in ("M", "T"))
    deleted = sorted(path for code, path in staged if code == "D")

    build = source.name
    trailers = run(
        ["git", "log", "-1", f"--format=%(trailers:key={PROMOTED_BUILD_TRAILER},valueonly)"],
        cwd=dest,
        timeout=_GIT_STEP_TIMEOUT,
    )
    if not staged and build in [line.strip() for line in trailers.splitlines()]:
        return f"nothing to carry — {plan.summary()}"

    verdicts = classify(deleted, rules)
    staged_excluded = {p for p, rule in verdicts.items() if rule is not None and rule.promote == "exclude"}
    parent_excluded = {
        p for p, rule in classify(parent_paths, rules).items() if rule is not None and rule.promote == "exclude"
    }
    excluded = len(staged_excluded | parent_excluded)
    removed = len(deleted) - len(staged_excluded)

    sha = run(["git", "rev-parse", "--short", "HEAD"], cwd=parent, timeout=_GIT_STEP_TIMEOUT)
    origin = f"{parent.name}@{sha}"
    paragraphs = [
        f"chore: carry the hard assets forward from {origin}",
        f"Manifest hard-assets.toml: {len(added)} carried, {len(plan.archive)} archived, "
        f"{len(plan.drop)} dropped, {excluded} excluded, {removed} removed; "
        f"{len(wins)} parent wins, {len(plan.build_kept)} build kept.",
    ]
    if wins:
        paragraphs.append(
            "\n".join(["Parent wins (overwrote the build's copy):", *(f"- {p}" for p in wins)])
        )
    if plan.build_kept:
        paragraphs.append(
            "\n".join(
                [
                    "Build kept (differs from the parent; the build's copy stays):",
                    *(f"- {p}" for p in sorted(plan.build_kept)),
                ]
            )
        )
    paragraphs.append(f"{PROMOTED_BUILD_TRAILER}: {build}")
    command = ["git", "commit", "--allow-empty"]
    for paragraph in paragraphs:
        command += ["-m", paragraph]
    run(command, cwd=dest, timeout=_GIT_STEP_TIMEOUT)
    return f"committed from {origin}: {len(added)} carried, {len(wins)} parent wins"


def restart_container(dest: Path) -> str:
    env = _compose_env(dest)
    run(["docker", "compose", "restart", "delta"], cwd=dest, env=env, timeout=_DOCKER_TIMEOUT)
    if not poll_container_up(dest):
        raise RuntimeError("container failed to reach Up status after the restart")
    directives = Path(dest) / ".ai" / "_directives"
    if not directives.is_dir():
        return "container restarted"
    host_count = len(list(directives.iterdir()))
    output = run(
        ["docker", "compose", "exec", "-T", "delta", "sh", "-c", "ls -A /app/.ai/_directives | wc -l"],
        cwd=dest,
        env=env,
        timeout=_POETRY_TIMEOUT,
    ).strip()
    try:
        seen = int(output)
    except ValueError:
        raise RuntimeError(
            f"could not read the container's .ai/_directives entry count from {output!r}"
        ) from None
    if seen != host_count:
        raise RuntimeError(
            f"the container sees {seen} entries of .ai/_directives, the host holds {host_count}"
        )
    return f"container restarted; it sees all {host_count} entries of .ai/_directives"


def check_references(dest: Path) -> str:
    """Report the dangling citations of the new parent; never fails (it is a report, not a gate)."""
    from delta_console.references import find_dangling  # inside the step: references imports this module

    details = f"deltactl promote refs --framework-root {dest}"
    try:
        report = find_dangling(dest)
    except (OSError, RuntimeError) as exc:
        return f"references not checked: {exc} — details: {details}"
    return f"{report.summary()} — details: {details}"


def build_steps(source: Path, dest: Path, parent: Path | None = None) -> list[Step]:
    """The 18 steps: 11 carve, 6 wire, 1 seal. A `parent` adds `carve:check_carry` and the carry steps."""
    steps = [
        Step("carve:validate_source", lambda: validate_source(source), readonly=True),
        Step("carve:check_destination", lambda: check_destination(dest), readonly=True),
        Step("carve:copy_tree", lambda: copy_tree(source, dest, parent)),
        Step("carve:move_packages", lambda: move_packages(source, dest)),
        Step("carve:rename_namespace", lambda: rename_namespace(source, dest)),
        Step("carve:rewrite_pyproject", lambda: rewrite_pyproject(source, dest)),
        Step("carve:rewrite_env", lambda: rewrite_env(dest)),
        Step("carve:rewrite_compose", lambda: rewrite_compose(source, dest)),
        Step("carve:rewrite_gitignore", lambda: rewrite_gitignore(dest)),
        Step("carve:verify_namespace", lambda: verify_carve_namespace(dest)),
        Step("carve:git_init", lambda: git_init(source, dest)),
        Step("wire:host_poetry_install", lambda: host_poetry_install(dest)),
        Step("wire:docker_rebuild", lambda: docker_rebuild(dest)),
        Step("wire:container_poetry_core", lambda: container_poetry_install(dest, "core")),
        Step(
            "wire:container_poetry_orchestrator",
            lambda: container_poetry_install(dest, "orchestrator"),
        ),
        Step("wire:verify_host_import", lambda: verify_host_import(dest)),
        Step("wire:verify_container_import", lambda: verify_container_import(dest)),
        Step("seal:commit_lockfiles", lambda: commit_lockfiles(dest)),
    ]
    if parent is not None:
        steps.insert(2, Step("carve:check_carry", lambda: check_carry(source, parent), readonly=True))
        steps += [
            Step("carry:copy_assets", lambda: copy_assets(source, dest, parent)),
            Step("carry:restart_container", lambda: restart_container(dest)),
            Step("carry:check_references", lambda: check_references(dest)),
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
    # A relative destination is made absolute LEXICALLY, once (`os.path.abspath`: `.` and `..`
    # collapsed); an absolute one is handed over as given, its `..` not collapsed past a symlinked
    # directory. Neither is ever `.resolve()`d, so a broken-symlink destination reaches
    # `carve:check_destination` as the link.
    expanded = os.path.expanduser(str(dest))
    abs_dest = Path(expanded) if os.path.isabs(expanded) else Path(os.path.abspath(expanded))
    resolved_source = Path(source).expanduser().resolve()
    resolved_parent = Path(parent).expanduser().resolve() if parent is not None else None
    return run_steps(
        build_steps(resolved_source, abs_dest, resolved_parent),
        dry_run=dry_run,
        stop_after=stop_after,
        resume_from=resume_from,
        on_step=on_step,
    )
