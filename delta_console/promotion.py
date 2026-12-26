"""The promotion-gap detector: what does the parent code do that the directives never say?

Pure and deterministic: standard library only, no rendering, no network, no model. It matches
parent-source constant VALUES (never names) against the whitespace-normalized union of the
directive prose.

* Tier 1: module-level `_UPPER` constants (strings, `re.compile` patterns, string collections).
* Tier 1b: string literals compared (`in`, `not in`, `==`, `!=`) anywhere, grouped per function.
  `@incident: cde-41-7 Z-1`: a literal compared against external output is an empirical claim
  about a system the framework does not control, and it is what a promotion deletes without
  trace. Tier 1 cannot see it unless it was hoisted to a constant, so Tier 1b is not restricted
  to module level and does not relax `_MIN_UNIT_LEN`.
* Tier 2: symbol leads (module-level functions and classes, `_`-private ones included, and public
  methods). A lead generator: it never gates.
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


# ---------------------------------------------------------------------------------------------
# The report's shapes
# ---------------------------------------------------------------------------------------------


@dataclass
class GapUnit:
    """One literal a constant states, and whether the prose states it too."""

    text: str
    covered: bool = False


@dataclass
class ConstantGap:
    """A constant (Tier 1) or a comparison scope (Tier 1b) and the literals it holds."""

    name: str
    source_file: str
    lineno: int
    kind: str  # "string" | "collection" | "regex" | "comparison"
    units: list[GapUnit] = field(default_factory=list)
    suppressed: bool = False
    suppress_reason: str | None = None

    @property
    def verdict(self) -> str:
        covered = sum(1 for unit in self.units if unit.covered)
        if covered == len(self.units):
            return "COVERED"
        if covered == 0:
            return "GAP"
        return "PARTIAL"

    @property
    def missing(self) -> list[str]:
        return [unit.text for unit in self.units if not unit.covered]


@dataclass
class SymbolLead:
    """A Tier 2 lead: a symbol the prose never names."""

    name: str
    source_file: str
    lineno: int
    kind: str  # "function" | "class" | "method" | "private function" | "private class"


@dataclass
class PromotionGapReport:
    tree_root: Path
    constants: list[ConstantGap] = field(default_factory=list)
    symbols: list[SymbolLead] = field(default_factory=list)
    prose_root: Path | None = None

    @property
    def gaps(self) -> list[ConstantGap]:
        """The unsuppressed GAP/PARTIAL constants: the ones that gate."""
        return [c for c in self.constants if not c.suppressed and c.verdict != "COVERED"]

    @property
    def has_findings(self) -> bool:
        return bool(self.gaps)


# ---------------------------------------------------------------------------------------------
# Normalization and paths
# ---------------------------------------------------------------------------------------------


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def resolve_tree_root(framework_root: Path, build: str | None) -> Path:
    """The framework root itself (the parent), or `data/<build>`."""
    framework_root = Path(framework_root)
    if build is None:
        return framework_root
    tree_root = framework_root / "data" / build
    if not tree_root.is_dir():
        raise FileNotFoundError(f"no build {build!r} under {framework_root / 'data'}")
    return tree_root


def resolve_prose_root(framework_root: Path, tree_root: Path) -> Path:
    """The tree when it holds `.ai/_directives/`, else the framework root."""
    if (Path(tree_root) / ".ai" / "_directives").exists():
        return Path(tree_root)
    return Path(framework_root)


def _kept(path: Path, tree_root: Path) -> bool:
    parts = path.relative_to(tree_root).parts
    return "__pycache__" not in parts and "tests" not in parts


def iter_source_files(tree_root: Path) -> list[Path]:
    """The tree's source: `modules/*/{src,scripts}`, else each top-level package (flat layout)."""
    tree_root = Path(tree_root)
    found: set[Path] = set()
    modules = tree_root / "modules"
    if modules.exists():
        for module in modules.iterdir():
            if not module.is_dir():
                continue
            found.update(p for p in (module / "src").rglob("*.py") if p.is_file())
            found.update(p for p in (module / "scripts").glob("*.py") if p.is_file())
    else:
        packages = [
            child
            for child in tree_root.iterdir()
            if child.is_dir() and not child.name.startswith(".") and (child / "__init__.py").exists()
        ]
        if not packages:
            raise FileNotFoundError(
                f"no modules/ directory and no top-level package under {tree_root}"
            )
        for package in packages:
            found.update(p for p in package.rglob("*.py") if p.is_file())
    return sorted(p for p in found if _kept(p, tree_root))


def load_directive_prose(tree_root: Path) -> str:
    """The whitespace-normalized union of `<tree>/.ai/_directives/*.md` (never a nested directory's)."""
    directory = Path(tree_root) / ".ai" / "_directives"
    files = sorted(p for p in directory.glob("*.md") if p.is_file()) if directory.is_dir() else []
    if not files:
        raise FileNotFoundError(f"no directive prose: no *.md files in {directory}")
    return _normalize("\n".join(p.read_text(encoding="utf-8") for p in files))


def load_suppressions(tree_root: Path) -> dict[str, str]:
    """The `[allow]` table of `<tree>/promotion-gaps.toml`: constant name to reason."""
    path = Path(tree_root) / _SUPPRESSION_FILENAME
    if not path.is_file():
        return {}
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    for key in data:
        if key != "allow":
            raise ValueError(
                f"{path}: unexpected top-level key {key!r}: only an [allow] table is allowed"
            )
    allow = data.get("allow", {})
    if not isinstance(allow, dict):
        raise ValueError(f"{path}: 'allow' must be a table of constant name = reason")
    allowed: dict[str, str] = {}
    for name, reason in allow.items():
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"{path}: [allow] {name!r} needs a non-empty string reason")
        allowed[name] = reason.strip()
    return allowed


# ---------------------------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------------------------


def _parse(source: str) -> ast.Module | None:
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def _str_value(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _long_enough(text: str) -> bool:
    return len(text.strip()) >= _MIN_UNIT_LEN


def _is_re_compile(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "compile"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "re"
    )


def _constant_units(value: ast.AST) -> tuple[str, list[str]] | None:
    """`(kind, unit texts)` for a constant's value, or `None` when it states nothing."""
    if _is_re_compile(value):
        pattern = _str_value(value.args[0]) if value.args else None
        if pattern is None or not _long_enough(pattern):
            return None
        return "regex", [pattern.strip()]
    text = _str_value(value)
    if text is not None:
        lines = [line.strip() for line in text.splitlines()]
        return "string", [line for line in lines if line and _long_enough(line)]
    if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
        items = [_str_value(element) for element in value.elts]
        return "collection", [i.strip() for i in items if i is not None and _long_enough(i)]
    return None


def extract_constants(source: str, source_file: str) -> list[ConstantGap]:
    """Tier 1: the module-level `_UPPER` constants and the literals they state."""
    tree = _parse(source)
    if tree is None:
        return []
    gaps: list[ConstantGap] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        found = _constant_units(value)
        if found is None:
            continue
        kind, texts = found
        if not texts:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and _CONST_NAME_RE.match(target.id):
                gaps.append(
                    ConstantGap(
                        name=target.id,
                        source_file=source_file,
                        lineno=node.lineno,
                        kind=kind,
                        units=[GapUnit(text) for text in texts],
                    )
                )
    return gaps


def _operand_strings(node: ast.AST) -> list[tuple[int, int, str]]:
    """Each string of an operand (a literal collection's elements too) with its source position."""
    nodes = node.elts if isinstance(node, (ast.List, ast.Tuple, ast.Set)) else [node]
    return [
        (n.lineno, n.col_offset, n.value)
        for n in nodes
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]


class _ScopeCollector(ast.NodeVisitor):
    """Collects each comparison's literals under its innermost enclosing function node."""

    def __init__(self) -> None:
        self.stack: list[ast.AST | None] = [None]
        # scope node (None for the module) -> [name, min lineno, {unit text: first position}]
        self.scopes: dict[ast.AST | None, list] = {}

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        # The def is the scope of its decorators, defaults and annotations as well as its body.
        self.stack.append(node)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = _visit_function
    visit_AsyncFunctionDef = _visit_function

    def visit_Compare(self, node: ast.Compare) -> None:
        found: list[tuple[int, int, str]] = []
        if any(isinstance(op, _COMPARISON_OPS) for op in node.ops):
            for operand in (node.left, *node.comparators):
                found.extend(p for p in _operand_strings(operand) if _long_enough(p[2]))
        if found:
            scope = self.stack[-1]
            if scope not in self.scopes:
                name = _MODULE_SCOPE if scope is None else scope.name
                self.scopes[scope] = [name, node.lineno, {}]
            entry = self.scopes[scope]
            entry[1] = min(entry[1], node.lineno)
            for line, col, text in found:
                text = text.strip()
                if text not in entry[2] or (line, col) < entry[2][text]:
                    entry[2][text] = (line, col)
        self.generic_visit(node)


def extract_comparison_literals(source: str, source_file: str) -> list[ConstantGap]:
    """Tier 1b: string literals compared anywhere in the tree, one gap per enclosing function."""
    tree = _parse(source)
    if tree is None:
        return []
    collector = _ScopeCollector()
    collector.visit(tree)
    gaps = [
        ConstantGap(
            name=name,
            source_file=source_file,
            lineno=lineno,
            kind="comparison",
            units=[GapUnit(text) for text in sorted(positions, key=positions.get)],
        )
        for name, lineno, positions in collector.scopes.values()
    ]
    return sorted(gaps, key=lambda gap: gap.lineno)


def extract_symbols(source: str, source_file: str) -> list[SymbolLead]:
    """Tier 2: module-level functions and classes (private ones too) and public methods."""
    tree = _parse(source)
    if tree is None:
        return []

    def dunder(name: str) -> bool:
        return name.startswith("__") and name.endswith("__")

    leads: list[SymbolLead] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            noun = "function"
        elif isinstance(node, ast.ClassDef):
            noun = "class"
        else:
            continue
        if dunder(node.name):
            continue
        kind = f"private {noun}" if node.name.startswith("_") else noun
        leads.append(SymbolLead(node.name, source_file, node.lineno, kind))
        if isinstance(node, ast.ClassDef):
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if not member.name.startswith("_"):
                        leads.append(SymbolLead(member.name, source_file, member.lineno, "method"))
    return leads


# ---------------------------------------------------------------------------------------------
# Scoring and assembly
# ---------------------------------------------------------------------------------------------


def _score(units: list[GapUnit], normalized_prose: str) -> None:
    for unit in units:
        unit.covered = _normalize(unit.text) in normalized_prose


def build_report(framework_root: Path, *, build: str | None = None) -> PromotionGapReport:
    framework_root = Path(framework_root)
    tree_root = resolve_tree_root(framework_root, build)
    prose_root = resolve_prose_root(framework_root, tree_root)
    prose = load_directive_prose(prose_root)
    allowed = load_suppressions(prose_root)

    constants: list[ConstantGap] = []
    symbols: list[SymbolLead] = []
    for path in iter_source_files(tree_root):
        rel = path.relative_to(tree_root).as_posix()
        source = path.read_text(encoding="utf-8")
        constants.extend(extract_constants(source, rel))
        constants.extend(extract_comparison_literals(source, rel))
        symbols.extend(lead for lead in extract_symbols(source, rel) if lead.name not in prose)

    for constant in constants:
        _score(constant.units, prose)
        if constant.name in allowed:
            constant.suppressed = True
            constant.suppress_reason = allowed[constant.name]

    constants.sort(key=lambda c: (c.source_file, c.lineno))
    symbols.sort(key=lambda s: (s.source_file, s.lineno))
    return PromotionGapReport(
        tree_root=tree_root, constants=constants, symbols=symbols, prose_root=prose_root
    )
