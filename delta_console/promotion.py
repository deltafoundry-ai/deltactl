"""The promotion-gap detector: what the parent's code does that its directives never say.

Constants and compared string literals are matched by VALUE against the union of the directive
prose. Sources are parsed, never imported. No LLM, no network, nothing billable.
"""

import ast
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

_MIN_UNIT_LEN = 4
_CONST_NAME_RE = re.compile(r"^_[A-Z][A-Z0-9_]*$")
_SUPPRESSION_FILENAME = "promotion-gaps.toml"
_COMPARISON_OPS = (ast.In, ast.NotIn, ast.Eq, ast.NotEq)
_MODULE_SCOPE = "<module>"

_DIRECTIVES_DIR = ".ai/_directives"
_ALLOW_TABLE = "allow"
_EXCLUDED_SEGMENTS = frozenset({"__pycache__", "tests"})
_COLLECTIONS = (ast.List, ast.Tuple, ast.Set)
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass
class GapUnit:
    text: str
    covered: bool = False


@dataclass
class ConstantGap:
    name: str
    source_file: str
    lineno: int
    kind: str  # "string", "collection", "regex" or "comparison"
    units: list = field(default_factory=list)
    suppressed: bool = False
    suppress_reason: str | None = None

    @property
    def verdict(self) -> str:
        if all(unit.covered for unit in self.units):
            return "COVERED"
        if not any(unit.covered for unit in self.units):
            return "GAP"
        return "PARTIAL"

    @property
    def missing(self) -> list[str]:
        return [unit.text for unit in self.units if not unit.covered]


@dataclass
class SymbolLead:
    name: str
    source_file: str
    lineno: int
    kind: str  # "function", "class", "method", "private function" or "private class"


@dataclass
class PromotionGapReport:
    tree_root: Path
    constants: list = field(default_factory=list)
    symbols: list = field(default_factory=list)
    prose_root: Path | None = None

    @property
    def gaps(self) -> list[ConstantGap]:
        return [c for c in self.constants if not c.suppressed and c.verdict != "COVERED"]

    @property
    def has_findings(self) -> bool:
        return bool(self.gaps)


# --- Trees and files -----------------------------------------------------------------------------


def resolve_tree_root(framework_root: Path, build: str | None) -> Path:
    """The tree to scan: the framework root itself, or the build under its `data/`."""
    if build is None:
        return framework_root
    tree_root = framework_root / "data" / build
    if not tree_root.is_dir():
        raise FileNotFoundError(f"no build {build}: {tree_root} is not a directory")
    return tree_root


def resolve_prose_root(framework_root: Path, tree_root: Path) -> Path:
    """The tree when it holds directives of its own, else the framework root."""
    return tree_root if (tree_root / _DIRECTIVES_DIR).exists() else framework_root


def iter_source_files(tree_root: Path) -> list[Path]:
    """The source files of `modules/`, or with none, of each top-level package."""
    modules = tree_root / "modules"
    if modules.is_dir():
        found = [*modules.glob("*/src/**/*.py"), *modules.glob("*/scripts/*.py")]
    else:
        packages = [
            child
            for child in tree_root.iterdir()
            if not child.name.startswith(".") and (child / "__init__.py").is_file()
        ]
        if not packages:
            raise FileNotFoundError(
                f"no modules/ directory and no top-level package under {tree_root}"
            )
        found = [path for package in packages for path in package.glob("**/*.py")]
    # Judged on the relative path: the root itself may lie under a `tests` directory.
    return sorted(
        path
        for path in found
        if path.is_file() and _EXCLUDED_SEGMENTS.isdisjoint(path.relative_to(tree_root).parts)
    )


# --- Prose and suppressions ----------------------------------------------------------------------


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def load_directive_prose(tree_root: Path) -> str:
    """The normalized union of the directives; a nested directory's files are not directives."""
    directory = tree_root / _DIRECTIVES_DIR
    paths = sorted(path for path in directory.glob("*.md") if path.is_file())
    if not paths:
        raise FileNotFoundError(f"no directive prose: no *.md file in {directory}")
    return _normalize("\n".join(path.read_text(encoding="utf-8") for path in paths))


def load_suppressions(tree_root: Path) -> dict[str, str]:
    """`{constant name: reason}` of the `[allow]` table; `{}` with no file."""
    path = tree_root / _SUPPRESSION_FILENAME
    if not path.is_file():
        return {}
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    for key in data:
        if key != _ALLOW_TABLE:
            raise ValueError(f"{path}: unknown top-level key {key!r}; only [allow] is read")
    allow = data.get(_ALLOW_TABLE)
    if not isinstance(allow, dict):
        raise ValueError(f"{path}: needs an [allow] table of name = \"reason\"")
    for name, reason in allow.items():
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"{path}: [allow] {name} needs a non-blank string reason")
    return allow


# --- Extraction ----------------------------------------------------------------------------------


def _parse(source: str) -> ast.Module | None:
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def _is_string(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _kept(texts: list[str]) -> list[str]:
    """The stripped texts long enough to be a unit."""
    return [text for text in (t.strip() for t in texts) if len(text) >= _MIN_UNIT_LEN]


def _constant_units(value: ast.expr) -> tuple[str, list[str]] | None:
    """`(kind, unit texts)` of an assigned value, or None for a value that states nothing."""
    if isinstance(value, ast.Call):
        func = value.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "compile"
            and isinstance(func.value, ast.Name)
            and func.value.id == "re"
            and value.args
            and _is_string(value.args[0])
        ):
            return "regex", _kept([value.args[0].value])
        return None
    if _is_string(value):
        return "string", _kept(value.value.splitlines())
    if isinstance(value, _COLLECTIONS) and all(_is_string(e) for e in value.elts):
        return "collection", _kept([element.value for element in value.elts])
    return None


def extract_constants(source: str, source_file: str) -> list[ConstantGap]:
    """Tier 1: the module-level `_UPPER` constants that hold strings."""
    tree = _parse(source)
    if tree is None:
        return []
    found = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        else:
            continue
        for target in targets:
            if not (isinstance(target, ast.Name) and _CONST_NAME_RE.match(target.id)):
                continue
            extracted = _constant_units(node.value)
            if extracted is None or not extracted[1]:
                continue
            kind, texts = extracted
            units = [GapUnit(text) for text in texts]
            found.append(ConstantGap(target.id, source_file, node.lineno, kind, units))
    return found


def _compared_strings(node: ast.Compare) -> list[str]:
    """The unit texts among the operands, a literal collection's elements included."""
    texts = []
    for operand in (node.left, *node.comparators):
        values = operand.elts if isinstance(operand, _COLLECTIONS) else [operand]
        texts += [value.value for value in values if _is_string(value)]
    return _kept(texts)


def extract_comparison_literals(source: str, source_file: str) -> list[ConstantGap]:
    """Tier 1b: the strings compared anywhere, one gap per enclosing function."""
    tree = _parse(source)
    if tree is None:
        return []
    # {function node, or None for the module: [(line, column, texts)]}
    scopes: dict[ast.AST | None, list[tuple[int, int, list[str]]]] = {}
    # A stack, not recursion: a long `elif` chain nests deeper than Python recurses.
    pending: list[tuple[ast.AST, ast.AST | None]] = [(tree, None)]
    while pending:
        node, scope = pending.pop()
        if isinstance(node, _FUNCTIONS):
            scope = node  # its decorators, defaults and annotations are its children too
        elif isinstance(node, ast.Compare) and any(
            isinstance(op, _COMPARISON_OPS) for op in node.ops
        ):
            texts = _compared_strings(node)
            if texts:
                scopes.setdefault(scope, []).append((node.lineno, node.col_offset, texts))
        pending += [(child, scope) for child in ast.iter_child_nodes(node)]

    found = []
    for scope, compares in scopes.items():
        compares.sort(key=lambda compare: compare[:2])
        unique = dict.fromkeys(text for _, _, texts in compares for text in texts)
        name = _MODULE_SCOPE if scope is None else scope.name
        units = [GapUnit(text) for text in unique]
        found.append(ConstantGap(name, source_file, compares[0][0], "comparison", units))
    return sorted(found, key=lambda gap: gap.lineno)


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def extract_symbols(source: str, source_file: str) -> list[SymbolLead]:
    """Tier 2: the module-level functions and classes, and the classes' public methods."""
    tree = _parse(source)
    if tree is None:
        return []
    found = []
    for node in tree.body:
        if not isinstance(node, (*_FUNCTIONS, ast.ClassDef)) or _is_dunder(node.name):
            continue
        kind = "class" if isinstance(node, ast.ClassDef) else "function"
        if node.name.startswith("_"):
            kind = f"private {kind}"
        found.append(SymbolLead(node.name, source_file, node.lineno, kind))
        if isinstance(node, ast.ClassDef):
            found += [
                SymbolLead(child.name, source_file, child.lineno, "method")
                for child in node.body
                if isinstance(child, _FUNCTIONS) and not child.name.startswith("_")
            ]
    return found


# --- Scoring and assembly ------------------------------------------------------------------------


def _score(units: list[GapUnit], normalized_prose: str) -> None:
    for unit in units:
        unit.covered = _normalize(unit.text) in normalized_prose


def build_report(framework_root: Path, *, build: str | None = None) -> PromotionGapReport:
    """Score the tree's sources against the directive prose and the allowlist beside it."""
    tree_root = resolve_tree_root(framework_root, build)
    prose_root = resolve_prose_root(framework_root, tree_root)
    prose = load_directive_prose(prose_root)
    suppressions = load_suppressions(prose_root)

    report = PromotionGapReport(tree_root, prose_root=prose_root)
    for path in iter_source_files(tree_root):
        source = path.read_text(encoding="utf-8")
        source_file = str(path.relative_to(tree_root))
        for constant in (
            *extract_constants(source, source_file),
            *extract_comparison_literals(source, source_file),
        ):
            _score(constant.units, prose)
            if constant.name in suppressions:
                constant.suppressed = True
                constant.suppress_reason = suppressions[constant.name]
            report.constants.append(constant)
        report.symbols += [
            symbol
            for symbol in extract_symbols(source, source_file)
            if _normalize(symbol.name) not in prose
        ]
    report.constants.sort(key=lambda found: (found.source_file, found.lineno))
    report.symbols.sort(key=lambda found: (found.source_file, found.lineno))
    return report
