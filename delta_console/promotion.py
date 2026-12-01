"""The promotion-gap detector (DeltaConsolePromote §4.1).

What does the parent code do that the directives never say? The detector matches parent-source
constant VALUES (never names) against the union of the directive prose:

- Tier 1: module-level `_UPPER` constants, each a string, a `re.compile` pattern or a collection
  of strings, split into units.
- Tier 1b: string operands of `in`/`not in`/`==`/`!=` anywhere in the tree, function bodies
  included, grouped per enclosing function (`@incident: cde-41-7 Z-1`). Gates exactly like Tier 1.
- Tier 2: module-level functions and classes (private ones included) and public methods whose
  name the prose never states: leads, never a gate.

Pure and deterministic: standard library only, no rendering (that lives in the command module).
"""

from __future__ import annotations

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

_DIRECTIVES_DIR = Path(".ai") / "_directives"
_EXCLUDED_SEGMENTS = ("__pycache__", "tests")


# --------------------------------------------------------------------------------------------
# The records
# --------------------------------------------------------------------------------------------


@dataclass
class GapUnit:
    """One literal the prose must state for its constant to be covered."""

    text: str
    covered: bool = False


@dataclass
class ConstantGap:
    """A Tier 1 constant or a Tier 1b comparison scope, and its units."""

    name: str
    source_file: str
    lineno: int
    kind: str  # "string" | "collection" | "regex" | "comparison"
    units: list = field(default_factory=list)
    suppressed: bool = False
    suppress_reason: str | None = None

    @property
    def verdict(self) -> str:
        covered = [unit.covered for unit in self.units]
        if all(covered):
            return "COVERED"
        if not any(covered):
            return "GAP"
        return "PARTIAL"

    @property
    def missing(self) -> list[str]:
        return [unit.text for unit in self.units if unit.covered is False]


@dataclass
class SymbolLead:
    """A Tier 2 symbol whose name the prose never states."""

    name: str
    source_file: str
    lineno: int
    kind: str  # "function" | "class" | "method" | "private function" | "private class"


@dataclass
class PromotionGapReport:
    tree_root: Path
    constants: list = field(default_factory=list)
    symbols: list = field(default_factory=list)
    prose_root: Path | None = None

    @property
    def gaps(self) -> list[ConstantGap]:
        return [
            gap
            for gap in self.constants
            if gap.suppressed is False and gap.verdict in ("GAP", "PARTIAL")
        ]

    @property
    def has_findings(self) -> bool:
        return len(self.gaps) > 0


# --------------------------------------------------------------------------------------------
# The tree, the prose root and the source files
# --------------------------------------------------------------------------------------------


def resolve_tree_root(framework_root: Path, build: str | None) -> Path:
    """The framework root itself, or `data/<build>` under it."""
    framework_root = Path(framework_root)
    if build is None:
        return framework_root
    tree = framework_root / "data" / build
    if not tree.is_dir():
        raise FileNotFoundError(f"no build {build} under {framework_root / 'data'}")
    return tree


def resolve_prose_root(framework_root: Path, tree_root: Path) -> Path:
    """The tree when it holds its own directives, else the framework root."""
    if (Path(tree_root) / _DIRECTIVES_DIR).is_dir():
        return Path(tree_root)
    return Path(framework_root)


def _excluded(path: Path, tree_root: Path) -> bool:
    parts = path.relative_to(tree_root).parts
    return any(segment in _EXCLUDED_SEGMENTS for segment in parts)


def iter_source_files(tree_root: Path) -> list[Path]:
    """The tree's source: `modules/*/src` and `modules/*/scripts`, else each top-level package."""
    tree_root = Path(tree_root)
    modules = tree_root / "modules"
    found: set[Path] = set()
    if modules.is_dir():
        found.update(modules.glob("*/src/**/*.py"))
        found.update(modules.glob("*/scripts/*.py"))
    else:
        packages = [
            child
            for child in tree_root.iterdir()
            if child.is_dir()
            and not child.name.startswith(".")
            and (child / "__init__.py").is_file()
        ]
        if not packages:
            raise FileNotFoundError(
                f"no modules/ directory and no top-level package under {tree_root}"
            )
        for package in packages:
            found.update(package.glob("**/*.py"))
    return sorted(path for path in found if path.is_file() and not _excluded(path, tree_root))


# --------------------------------------------------------------------------------------------
# The prose and the allowlist
# --------------------------------------------------------------------------------------------


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def load_directive_prose(tree_root: Path) -> str:
    """The whitespace-normalized union of `.ai/_directives/*.md`; nested directories state nothing."""
    directory = Path(tree_root) / _DIRECTIVES_DIR
    if not directory.is_dir():
        raise FileNotFoundError(f"no directives directory {directory}")
    files = sorted(path for path in directory.glob("*.md") if path.is_file())
    if not files:
        raise FileNotFoundError(f"no directive (*.md) in {directory}")
    union = "\n".join(path.read_text(encoding="utf-8") for path in files)
    return _normalize(union)


def load_suppressions(tree_root: Path) -> dict[str, str]:
    """`promotion-gaps.toml`'s `[allow]` table: name → the reason it was reviewed."""
    path = Path(tree_root) / _SUPPRESSION_FILENAME
    if not path.is_file():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    extra = sorted(key for key in data if key != "allow")
    if extra:
        raise ValueError(f"{path}: unknown top-level key(s) {', '.join(extra)}; only [allow]")
    allow = data.get("allow", {})
    if not isinstance(allow, dict):
        raise ValueError(f"{path}: allow must be a table")
    for name, reason in allow.items():
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"{path}: allow.{name} needs a non-blank string reason")
    return dict(allow)


# --------------------------------------------------------------------------------------------
# Tier 1: module-level constants
# --------------------------------------------------------------------------------------------


def _unit(text: str) -> GapUnit | None:
    stripped = text.strip()
    if len(stripped) < _MIN_UNIT_LEN:
        return None
    return GapUnit(stripped)


def _keep(texts: list[str]) -> list[GapUnit]:
    return [unit for unit in (_unit(text) for text in texts) if unit is not None]


def _is_str(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _is_re_compile(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "compile"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "re"
    )


def _constant_units(value: ast.AST) -> tuple[str, list[GapUnit]] | None:
    if _is_re_compile(value):
        if value.args and _is_str(value.args[0]):
            return "regex", _keep([value.args[0].value])
        return None
    if _is_str(value):
        return "string", _keep(value.value.splitlines())
    if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
        return "collection", _keep([elt.value for elt in value.elts if _is_str(elt)])
    return None


def extract_constants(source: str, source_file: str) -> list[ConstantGap]:
    """Each module-level `_UPPER` string, regex or string collection, as units."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    found: list[ConstantGap] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        names = [t.id for t in targets if isinstance(t, ast.Name) and _CONST_NAME_RE.match(t.id)]
        if not names:
            continue
        extracted = _constant_units(value)
        if extracted is None:
            continue
        kind, units = extracted
        if not units:
            continue
        for name in names:
            found.append(
                ConstantGap(
                    name=name,
                    source_file=source_file,
                    lineno=node.lineno,
                    kind=kind,
                    units=[GapUnit(unit.text) for unit in units],
                )
            )
    return found


# --------------------------------------------------------------------------------------------
# Tier 1b: comparison literals, wherever they sit
# --------------------------------------------------------------------------------------------


def _operand_texts(node: ast.AST) -> list[str]:
    if _is_str(node):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [elt.value for elt in node.elts if _is_str(elt)]
    return []


def _collect_compares(
    node: ast.AST,
    scope: ast.AST | None,
    out: dict[int, tuple[ast.AST | None, list[ast.Compare]]],
) -> None:
    """Record each qualifying compare under its innermost enclosing `def` (None: the module)."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        scope = node  # a def scopes its decorators, defaults and annotations as well as its body
    if isinstance(node, ast.Compare) and any(isinstance(op, _COMPARISON_OPS) for op in node.ops):
        out.setdefault(id(scope), (scope, []))[1].append(node)
    for child in ast.iter_child_nodes(node):
        _collect_compares(child, scope, out)


def extract_comparison_literals(source: str, source_file: str) -> list[ConstantGap]:
    """One `comparison` gap per enclosing function (or the module) of its compared strings."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    scopes: dict[int, tuple[ast.AST | None, list[ast.Compare]]] = {}
    _collect_compares(tree, None, scopes)
    found: list[ConstantGap] = []
    for scope, compares in scopes.values():
        units: list[GapUnit] = []
        seen: set[str] = set()
        first_line: int | None = None
        for compare in sorted(compares, key=lambda c: (c.lineno, c.col_offset)):
            texts = []
            for operand in (compare.left, *compare.comparators):
                texts.extend(_operand_texts(operand))
            contributed = _keep(texts)
            if not contributed:
                continue
            if first_line is None or compare.lineno < first_line:
                first_line = compare.lineno
            for unit in contributed:
                if unit.text not in seen:
                    seen.add(unit.text)
                    units.append(unit)
        if not units:
            continue
        found.append(
            ConstantGap(
                name=_MODULE_SCOPE if scope is None else scope.name,
                source_file=source_file,
                lineno=first_line,
                kind="comparison",
                units=units,
            )
        )
    found.sort(key=lambda gap: gap.lineno)
    return found


# --------------------------------------------------------------------------------------------
# Tier 2: symbol leads
# --------------------------------------------------------------------------------------------


def _is_dunder(name: str) -> bool:
    return len(name) > 4 and name.startswith("__") and name.endswith("__")


def extract_symbols(source: str, source_file: str) -> list[SymbolLead]:
    """Module-level functions and classes, private ones included, and public methods."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    found: list[SymbolLead] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            base = "function"
        elif isinstance(node, ast.ClassDef):
            base = "class"
        else:
            continue
        if not _is_dunder(node.name):
            kind = f"private {base}" if node.name.startswith("_") else base
            found.append(SymbolLead(node.name, source_file, node.lineno, kind))
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and not (
                    item.name.startswith("_")
                ):
                    found.append(SymbolLead(item.name, source_file, item.lineno, "method"))
    return found


# --------------------------------------------------------------------------------------------
# Scoring and the report
# --------------------------------------------------------------------------------------------


def _score(units: list[GapUnit], normalized_prose: str) -> None:
    for unit in units:
        unit.covered = _normalize(unit.text) in normalized_prose


def build_report(framework_root: Path, *, build: str | None = None) -> PromotionGapReport:
    """Score the tree's constants and comparison scopes against its prose and allowlist."""
    framework_root = Path(framework_root)
    tree_root = resolve_tree_root(framework_root, build)
    prose_root = resolve_prose_root(framework_root, tree_root)
    prose = load_directive_prose(prose_root)
    allow = load_suppressions(prose_root)

    constants: list[ConstantGap] = []
    symbols: list[SymbolLead] = []
    for path in iter_source_files(tree_root):
        rel = str(path.relative_to(tree_root))
        source = path.read_text(encoding="utf-8", errors="replace")
        for gap in [*extract_constants(source, rel), *extract_comparison_literals(source, rel)]:
            _score(gap.units, prose)
            if gap.name in allow:
                gap.suppressed = True
                gap.suppress_reason = allow[gap.name]
            constants.append(gap)
        for lead in extract_symbols(source, rel):
            if lead.name not in prose:
                symbols.append(lead)

    constants.sort(key=lambda gap: (gap.source_file, gap.lineno))
    symbols.sort(key=lambda lead: (lead.source_file, lead.lineno))
    return PromotionGapReport(
        tree_root=tree_root, constants=constants, symbols=symbols, prose_root=prose_root
    )
