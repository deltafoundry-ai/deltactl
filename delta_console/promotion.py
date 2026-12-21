"""The promotion-gap detector: what does the parent code do that the directives never say?

Pure standard library, and no `rich`: rendering lives in `delta_console.commands.promote`. Parent
source is read as text and parsed with `ast`, never imported. Parent-source constant VALUES (not
names) are matched against the whitespace-normalized union of the directive prose.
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

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)


# ---- data models -------------------------------------------------------------------------------


@dataclass
class GapUnit:
    text: str
    covered: bool = False


@dataclass
class ConstantGap:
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
        return [unit.text for unit in self.units if not unit.covered]


@dataclass
class SymbolLead:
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
        return [c for c in self.constants if not c.suppressed and c.verdict in ("GAP", "PARTIAL")]

    @property
    def has_findings(self) -> bool:
        return bool(self.gaps)


# ---- tree and prose resolution -----------------------------------------------------------------


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def resolve_tree_root(framework_root: Path, build: str | None) -> Path:
    if build is None:
        return framework_root
    tree = framework_root / "data" / build
    if not tree.is_dir():
        raise FileNotFoundError(f"no build {build!r} under {framework_root / 'data'}")
    return tree


def resolve_prose_root(framework_root: Path, tree_root: Path) -> Path:
    if (tree_root / ".ai" / "_directives").is_dir():
        return tree_root
    return framework_root


def _kept(path: Path, tree_root: Path) -> bool:
    """False for a path whose segment RELATIVE to the root is `__pycache__` or `tests`."""
    return not ({"__pycache__", "tests"} & set(path.relative_to(tree_root).parts))


def iter_source_files(tree_root: Path) -> list[Path]:
    found: set[Path] = set()
    modules = tree_root / "modules"
    if modules.exists():
        found.update(modules.glob("*/src/**/*.py"))
        found.update(modules.glob("*/scripts/*.py"))
    else:
        packages = [
            child
            for child in sorted(tree_root.iterdir())
            if child.is_dir() and not child.name.startswith(".") and (child / "__init__.py").is_file()
        ]
        if not packages:
            raise FileNotFoundError(f"no modules/ directory and no top-level package under {tree_root}")
        for package in packages:
            found.update(package.rglob("*.py"))
    return sorted(path for path in found if path.is_file() and _kept(path, tree_root))


def load_directive_prose(tree_root: Path) -> str:
    directory = tree_root / ".ai" / "_directives"
    if not directory.is_dir():
        raise FileNotFoundError(f"no directives directory: {directory}")
    files = sorted(path for path in directory.glob("*.md") if path.is_file())
    if not files:
        raise FileNotFoundError(f"no directive .md files under {directory}")
    return _normalize("\n".join(path.read_text(encoding="utf-8") for path in files))


def load_suppressions(tree_root: Path) -> dict[str, str]:
    path = tree_root / _SUPPRESSION_FILENAME
    if not path.is_file():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    for key in data:
        if key != "allow":
            raise ValueError(f"{path}: unknown top-level key {key!r}: only [allow] is read")
    allow = data.get("allow", {})
    if not isinstance(allow, dict):
        raise ValueError(f"{path}: `allow` must be a table of name = \"reason\"")
    suppressions: dict[str, str] = {}
    for name, reason in allow.items():
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"{path}: the reason for {name!r} must be a non-empty string")
        suppressions[name] = reason
    return suppressions


# ---- extraction --------------------------------------------------------------------------------


def _parse(source: str) -> ast.Module | None:
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def _units(texts: list[str]) -> list[GapUnit]:
    """Strip each text, then drop the ones shorter than `_MIN_UNIT_LEN`."""
    stripped = (text.strip() for text in texts)
    return [GapUnit(text) for text in stripped if len(text) >= _MIN_UNIT_LEN]


def _is_re_compile(call: ast.Call) -> bool:
    func = call.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "compile"
        and isinstance(func.value, ast.Name)
        and func.value.id == "re"
    )


def _constant_units(value: ast.expr) -> tuple[str, list[GapUnit]] | None:
    if isinstance(value, ast.Call) and _is_re_compile(value):
        if value.args and isinstance(value.args[0], ast.Constant) and isinstance(value.args[0].value, str):
            return "regex", _units([value.args[0].value])
        return None
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return "string", _units(value.value.splitlines())
    if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
        elements = [
            element.value
            for element in value.elts
            if isinstance(element, ast.Constant) and isinstance(element.value, str)
        ]
        return "collection", _units(elements)
    return None


def extract_constants(source: str, source_file: str) -> list[ConstantGap]:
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
            gaps.append(
                ConstantGap(
                    name=name,
                    source_file=source_file,
                    lineno=node.lineno,
                    kind=kind,
                    units=[GapUnit(unit.text) for unit in units],
                )
            )
    return gaps


def _compare_strings(node: ast.Compare) -> list[tuple[int, int, str]]:
    """`(line, column, text)` of each string operand of a comparison, left to right."""
    texts: list[tuple[int, int, str]] = []
    for operand in [node.left, *node.comparators]:
        if isinstance(operand, ast.Constant) and isinstance(operand.value, str):
            texts.append((operand.lineno, operand.col_offset, operand.value))
        elif isinstance(operand, (ast.List, ast.Tuple, ast.Set)):
            for element in operand.elts:
                if isinstance(element, ast.Constant) and isinstance(element.value, str):
                    texts.append((element.lineno, element.col_offset, element.value))
    return texts


def extract_comparison_literals(source: str, source_file: str) -> list[ConstantGap]:
    tree = _parse(source)
    if tree is None:
        return []
    # One entry per scope: the function node (None for the module) -> (name, [(compare line, units)]).
    scopes: dict[int | None, tuple[str, list[tuple[int, int, int, str]]]] = {}

    def visit(node: ast.AST, scope: tuple[int | None, str]) -> None:
        if isinstance(node, _FUNCTION_NODES):
            # A `def` is the scope of its decorators, defaults and annotations as well as its body.
            scope = (id(node), node.name)
        if isinstance(node, ast.Compare) and any(isinstance(op, _COMPARISON_OPS) for op in node.ops):
            entries = [
                (node.lineno, line, column, text.strip())
                for line, column, text in _compare_strings(node)
                if len(text.strip()) >= _MIN_UNIT_LEN
            ]
            if entries:
                scopes.setdefault(scope[0], (scope[1], []))[1].extend(entries)
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, (None, _MODULE_SCOPE))

    gaps: list[ConstantGap] = []
    for name, entries in scopes.values():
        seen: set[str] = set()
        units: list[GapUnit] = []
        for _compare_line, _line, _column, text in sorted(entries, key=lambda e: (e[1], e[2])):
            if text not in seen:
                seen.add(text)
                units.append(GapUnit(text))
        gaps.append(
            ConstantGap(
                name=name,
                source_file=source_file,
                lineno=min(entry[0] for entry in entries),
                kind="comparison",
                units=units,
            )
        )
    gaps.sort(key=lambda gap: gap.lineno)
    return gaps


def _is_dunder(name: str) -> bool:
    return len(name) > 4 and name.startswith("__") and name.endswith("__")


def extract_symbols(source: str, source_file: str) -> list[SymbolLead]:
    tree = _parse(source)
    if tree is None:
        return []
    leads: list[SymbolLead] = []
    for node in tree.body:
        if isinstance(node, _FUNCTION_NODES + (ast.ClassDef,)):
            if _is_dunder(node.name):
                continue
            noun = "class" if isinstance(node, ast.ClassDef) else "function"
            kind = f"private {noun}" if node.name.startswith("_") else noun
            leads.append(SymbolLead(node.name, source_file, node.lineno, kind))
        if isinstance(node, ast.ClassDef) and not _is_dunder(node.name):
            for member in node.body:
                if isinstance(member, _FUNCTION_NODES) and not member.name.startswith("_"):
                    leads.append(SymbolLead(member.name, source_file, member.lineno, "method"))
    return leads


# ---- scoring and assembly ----------------------------------------------------------------------


def _score(units: list[GapUnit], normalized_prose: str) -> None:
    for unit in units:
        unit.covered = _normalize(unit.text) in normalized_prose


def build_report(framework_root: Path, *, build: str | None = None) -> PromotionGapReport:
    tree_root = resolve_tree_root(framework_root, build)
    prose_root = resolve_prose_root(framework_root, tree_root)
    prose = load_directive_prose(prose_root)
    suppressions = load_suppressions(prose_root)

    constants: list[ConstantGap] = []
    symbols: list[SymbolLead] = []
    for path in iter_source_files(tree_root):
        relative = path.relative_to(tree_root).as_posix()
        source = path.read_text(encoding="utf-8", errors="replace")
        for gap in extract_constants(source, relative) + extract_comparison_literals(source, relative):
            _score(gap.units, prose)
            if gap.name in suppressions:
                gap.suppressed = True
                gap.suppress_reason = suppressions[gap.name]
            constants.append(gap)
        symbols.extend(lead for lead in extract_symbols(source, relative) if lead.name not in prose)

    constants.sort(key=lambda gap: (gap.source_file, gap.lineno))
    symbols.sort(key=lambda lead: (lead.source_file, lead.lineno))
    return PromotionGapReport(
        tree_root=tree_root, constants=constants, symbols=symbols, prose_root=prose_root
    )
