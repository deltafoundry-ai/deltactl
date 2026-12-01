"""Retrospective harvest (DeltaConsoleCycle §4.3).

Reads a build's `.ai/RETROSPECTIVE.md` and gathers, per `## Milestone N - Title` entry, the
declarations under `Assumptions & Spec Gaps`, the bullets under `Future Improvements` and the
paragraph under `Operator Review Requested`. `render_report` writes them as one table;
`append_backlog` adds each one not already held to a running backlog, disposition `open`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

KIND_DECLARATION = "declaration"
KIND_FUTURE = "future"
KIND_REVIEW = "review"

_KIND_ORDER = {KIND_DECLARATION: 0, KIND_FUTURE: 1, KIND_REVIEW: 2}

LABELS = (
    "What I did",
    "What the spec said",
    "What I inferred",
    "Why I inferred it",
    "Suggested spec tightening",
)

DISPOSITIONS = (
    "amended <commit or #N>",
    "declined: interior — <why>",
    "declined: stated — <where>",
    "declined: moot — <commit>",
    "deferred: leaf — <defect>",
    "deferred: decision — <what>",
)

_SECTION_DECLARATIONS = "Assumptions & Spec Gaps"
_SECTION_FUTURE = "Future Improvements"
_SECTION_REVIEW = "Operator Review Requested"

_MILESTONE_RE = re.compile(r"^## Milestone (\d+) - (.+?)\s*$")
_SECTION_RE = re.compile(r"^### (.+?)\s*$")
_LABEL_RE = re.compile(
    r"^-\s+\*\*(What I did|What the spec said|What I inferred|Why I inferred it|"
    r"Suggested spec tightening):\*\*\s*(.*)$"
)
_BULLET_RE = re.compile(
    r"^-\s+(?!\*\*(?:What I did|What the spec said|What I inferred|Why I inferred it|"
    r"Suggested spec tightening):\*\*)(.*)$"
)
_PARENT_REF_RE = re.compile(
    r"`([A-Za-z0-9_./-]+\.py(?::\d+|::[A-Za-z_][A-Za-z0-9_.]*)?)`"
    r"|(SD-0\d[ab]?\s*§\s*[\d.]+[\d])"
)
_PARENTHETICAL_RE = re.compile(r"\s*\([^()]*\)\s*$")
_UNESCAPED_PIPE_RE = re.compile(r"(?<!\\)\|")


@dataclass
class Declaration:
    build: str
    milestone: int
    title: str
    kind: str
    fields: dict[str, str] = field(default_factory=dict)
    text: str = ""

    @property
    def summary(self) -> str:
        if self.kind == KIND_DECLARATION:
            return self.fields.get("What I did", "")
        return self.text

    @property
    def proposal(self) -> str:
        return self.fields.get("Suggested spec tightening", "")

    @property
    def parent_refs(self) -> list[str]:
        refs: list[str] = []
        for value in [*self.fields.values(), self.text]:
            for match in _PARENT_REF_RE.finditer(value):
                ref = match.group(1) or match.group(2)
                if ref not in refs:
                    refs.append(ref)
        return refs

    @property
    def key(self) -> tuple[str, int, str, str]:
        return (self.build, self.milestone, self.kind, _summary_key(_cell(self.summary, 160)))


# --------------------------------------------------------------------------------------------
# Cells and keys
# --------------------------------------------------------------------------------------------


def _cell(text: str, limit: int) -> str:
    """`text` as one table cell: whitespace collapsed, `|` escaped, cut to `limit` with `…`."""
    escaped = " ".join(text.split()).replace("|", "\\|")
    if len(escaped) > limit:
        return escaped[: limit - 1] + "…"
    return escaped


def _summary_key(cell: str) -> str:
    """The dedup key of a summary cell as written: `\\|` unescaped, then its first 80 characters."""
    return " ".join(cell.replace("\\|", "|").split())[:80]


# --------------------------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------------------------


def _section_name(raw: str) -> str:
    """A section heading's name without a trailing parenthetical."""
    return _PARENTHETICAL_RE.sub("", raw).strip()


def _join(earlier: str, later: str) -> str:
    if not earlier:
        return later
    if not later:
        return earlier
    return f"{earlier} {later}"


def _is_indented(line: str) -> bool:
    return bool(line.strip()) and line[:1] in (" ", "\t")


def harvest_retrospective(text: str, build: str) -> list[Declaration]:
    """Every declaration, future improvement and review request of each milestone entry."""
    items: list[Declaration] = []
    milestone: tuple[int, str] | None = None
    section: str | None = None
    current: Declaration | None = None
    active: str | None = None  # the label (or future bullet) an indented line continues
    review: list[str] = []

    def close_item() -> None:
        nonlocal current, active
        if current is not None and (current.fields or current.text):
            items.append(current)
        current = None
        active = None

    def close_section() -> None:
        close_item()
        if milestone is not None and review:
            items.append(
                Declaration(build, milestone[0], milestone[1], KIND_REVIEW, text=" ".join(review))
            )
        review.clear()

    def new(kind: str) -> Declaration:
        assert milestone is not None
        return Declaration(build, milestone[0], milestone[1], kind)

    for line in text.splitlines():
        header = _MILESTONE_RE.match(line)
        if header:
            close_section()
            milestone = (int(header.group(1)), header.group(2).strip())
            section = None
            continue
        if line.startswith("## "):
            close_section()
            milestone = None
            section = None
            continue
        if milestone is None:
            continue
        heading = _SECTION_RE.match(line)
        if heading:
            close_section()
            section = _section_name(heading.group(1))
            continue
        if not line.strip():
            continue

        if section == _SECTION_DECLARATIONS:
            labelled = _LABEL_RE.match(line)
            if labelled:
                label, value = labelled.group(1), labelled.group(2).strip()
                if label == "What I did" or current is None:
                    close_item()
                    current = new(KIND_DECLARATION)
                current.fields[label] = _join(current.fields.get(label, ""), value)
                active = label
            elif _is_indented(line):
                if current is not None and active is not None:
                    current.fields[active] = _join(current.fields.get(active, ""), line.strip())
            else:
                active = None
        elif section == _SECTION_FUTURE:
            if _LABEL_RE.match(line):
                close_item()
                continue
            bullet = _BULLET_RE.match(line)
            if bullet:
                close_item()
                current = new(KIND_FUTURE)
                current.text = bullet.group(1).strip()
                active = "text"
            elif _is_indented(line):
                if current is not None and active is not None:
                    current.text = _join(current.text, line.strip())
            else:
                close_item()
        elif section == _SECTION_REVIEW:
            review.append(line.strip())

    close_section()
    return items


# --------------------------------------------------------------------------------------------
# The report and the backlog
# --------------------------------------------------------------------------------------------


def _ordered(items: list[Declaration]) -> list[Declaration]:
    return sorted(items, key=lambda item: (item.milestone, _KIND_ORDER.get(item.kind, 99)))


def _count(items: list[Declaration], kind: str) -> int:
    return sum(1 for item in items if item.kind == kind)


def render_report(items: list[Declaration], build: str, source: str) -> str:
    """The per-build report: counts by kind, then one table row per item."""
    lines = [
        f"# Declarations harvested — {build}",
        "",
        f"Source: `{source}`. Declarations {_count(items, KIND_DECLARATION)} · "
        f"Future Improvements {_count(items, KIND_FUTURE)} · "
        f"Operator Review Requested {_count(items, KIND_REVIEW)}. "
        "Rows naming a parent symbol are findings already written: the parent refs column "
        "names the site.",
        "",
        "| M | kind | what | proposal | parent refs |",
        "|---|---|---|---|---|",
    ]
    for item in _ordered(items):
        lines.append(
            f"| {item.milestone} | {item.kind} | {_cell(item.summary, 160)} | "
            f"{_cell(item.proposal, 200)} | {_cell(', '.join(item.parent_refs), 80)} |"
        )
    return "\n".join(lines) + "\n"


_BACKLOG_TABLE_HEADER = "| build | M | kind | what | proposal | parent refs | disposition |"


def _backlog_header() -> str:
    lines = [
        "# Declaration backlog — every harvested declaration, one row each, until disposed",
        "",
        "Each row starts `open`. Its disposition becomes one of:",
        "",
        *[f"- `{label}`" for label in DISPOSITIONS],
        "",
        _BACKLOG_TABLE_HEADER,
        "|---|---|---|---|---|---|---|",
    ]
    return "\n".join(lines) + "\n"


def _held_keys(text: str) -> set[tuple[str, int, str, str]]:
    keys: set[tuple[str, int, str, str]] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in _UNESCAPED_PIPE_RE.split(stripped)]
        cells = cells[1:-1] if stripped.endswith("|") else cells[1:]
        if len(cells) < 4:
            continue
        try:
            milestone = int(cells[1])
        except ValueError:
            continue
        keys.add((cells[0], milestone, cells[2], _summary_key(cells[3])))
    return keys


def append_backlog(path: Path, items: list[Declaration]) -> int:
    """Append each item the backlog does not hold, disposition `open`; the count appended."""
    path = Path(path)
    created = not path.exists()
    existing = _backlog_header() if created else path.read_text(encoding="utf-8")
    held = _held_keys(existing)
    rows: list[str] = []
    for item in _ordered(items):
        key = item.key
        if key in held:
            continue
        held.add(key)
        rows.append(
            f"| {item.build} | {item.milestone} | {item.kind} | "
            f"{_cell(item.summary, 160)} | {_cell(item.proposal, 200)} | "
            f"{_cell(', '.join(item.parent_refs), 80)} | open |"
        )
    if created or rows:
        body = existing if not existing or existing.endswith("\n") else existing + "\n"
        path.write_text(body + "".join(f"{row}\n" for row in rows), encoding="utf-8")
    return len(rows)
