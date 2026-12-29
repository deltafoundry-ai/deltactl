"""The declarations of a build's retrospective: parsed, reported and kept in one backlog."""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

KIND_DECLARATION = "declaration"
KIND_FUTURE = "future"
KIND_REVIEW = "review"

_MILESTONE_RE = re.compile(r"^## Milestone (\d+) - (.+?)\s*$")
_SECTION_RE = re.compile(r"^### (.+?)\s*$")
_LABEL_RE = re.compile(
    r"^-\s+\*\*(What I did|What the spec said|What I inferred|Why I inferred it"
    r"|Suggested spec tightening):\*\*\s*(.*)$"
)
_BULLET_RE = re.compile(
    r"^-\s+(?!\*\*(?:What I did|What the spec said|What I inferred|Why I inferred it"
    r"|Suggested spec tightening):\*\*)(.*)$"
)
_PARENT_REF_RE = re.compile(
    r"`([A-Za-z0-9_./-]+\.py(?::\d+|::[A-Za-z_][A-Za-z0-9_.]*)?)`"
    r"|(SD-0\d[ab]?\s*§\s*[\d.]+[\d])"
)

_PARENTHETICAL_RE = re.compile(r"(?:\s*\([^()]*\))+$")
_UNESCAPED_PIPE_RE = re.compile(r"(?<!\\)\|")

_SECTION_KINDS = {
    "Assumptions & Spec Gaps": KIND_DECLARATION,
    "Future Improvements": KIND_FUTURE,
    "Operator Review Requested": KIND_REVIEW,
}
_KIND_ORDER = {KIND_DECLARATION: 0, KIND_FUTURE: 1, KIND_REVIEW: 2}

_BACKLOG_HEADER = """\
# Declaration backlog — what builds declared, across harvests

`deltactl harvest` appends a row for each item of a build's retrospective that is not already
here, and never edits a row. A new row's disposition is `open`; set it by hand to one of:

- `amended <commit or #N>`
- `declined: interior — <why>`
- `declined: stated — <where>`
- `declined: moot — <commit>`
- `deferred: leaf — <defect>`
- `deferred: decision — <what>`

| build | M | kind | what | proposal | parent refs | disposition |
|---|---|---|---|---|---|---|
"""


@dataclass
class Declaration:
    """One harvested item of one milestone's retrospective entry."""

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
        if self.kind == KIND_DECLARATION:
            return self.fields.get("Suggested spec tightening", "")
        return ""

    @property
    def parent_refs(self) -> list[str]:
        found: dict[str, None] = {}
        for value in (*self.fields.values(), self.text):
            for match in _PARENT_REF_RE.finditer(value):
                found[match.group(1) or match.group(2)] = None
        return list(found)

    @property
    def key(self) -> tuple[str, int, str, str]:
        return (self.build, self.milestone, self.kind, _summary_key(_cell(self.summary, 160)))


def _join(earlier: str, later: str) -> str:
    return " ".join(part for part in (earlier, later) if part)


def harvest_retrospective(text: str, build: str) -> list[Declaration]:
    """The items of every `## Milestone N - Title` entry, in the order they are written."""
    items: list[Declaration] = []
    entry: tuple[int, str] | None = None
    kind: str | None = None
    item: Declaration | None = None  # the one a later line may add to
    label: str | None = None  # the declaration label an indented line continues

    def start(text: str = "") -> Declaration:
        items.append(Declaration(build, entry[0], entry[1], kind, text=text))
        return items[-1]

    for line in text.splitlines():
        header = _MILESTONE_RE.match(line)
        if header or line.startswith("## "):
            entry = (int(header.group(1)), header.group(2)) if header else None
            kind = item = label = None
            continue
        if entry is None:
            continue
        section = _SECTION_RE.match(line)
        if section:
            kind = _SECTION_KINDS.get(_PARENTHETICAL_RE.sub("", section.group(1)))
            item = label = None
            continue
        stripped = line.strip()
        if kind is None or not stripped:
            continue

        if kind == KIND_REVIEW:
            item = item or start()
            item.text = _join(item.text, stripped)
        elif kind == KIND_DECLARATION:
            match = _LABEL_RE.match(line)
            if match:
                label = match.group(1)
                if item is None or label == "What I did":
                    item = start()
                item.fields[label] = _join(item.fields.get(label, ""), match.group(2).strip())
            elif not line[0].isspace():
                label = None
            elif label:
                item.fields[label] = _join(item.fields[label], stripped)
        else:
            # The label test comes first: `_BULLET_RE` backtracks into a widely spaced label line.
            bullet = None if _LABEL_RE.match(line) else _BULLET_RE.match(line)
            if bullet:
                item = start(bullet.group(1).strip())
            elif not line[0].isspace():
                item = None
            elif item:
                item.text = _join(item.text, stripped)

    return [found for found in items if found.text or any(found.fields.values())]


def _cell(text: str, limit: int) -> str:
    """`text` as one table cell of at most `limit` characters."""
    cell = " ".join(text.split()).replace("|", r"\|")
    return cell if len(cell) <= limit else cell[: limit - 1] + "…"


def _summary_key(cell: str) -> str:
    """What tells two summaries apart, read from the cell as written."""
    return " ".join(cell.replace(r"\|", "|").split())[:80]


def _report_order(items: list[Declaration]) -> list[Declaration]:
    return sorted(items, key=lambda item: (item.milestone, _KIND_ORDER[item.kind]))


def _cells(item: Declaration) -> list[str]:
    return [
        str(item.milestone),
        item.kind,
        _cell(item.summary, 160),
        _cell(item.proposal, 200),
        _cell(", ".join(item.parent_refs), 80),
    ]


def _row(cells: list[str]) -> str:
    return f"| {' | '.join(cells)} |"


def render_report(items: list[Declaration], build: str, source: str | Path) -> str:
    """One build's harvest as markdown: the counts and one row per item."""
    counts = {kind: sum(item.kind == kind for item in items) for kind in _KIND_ORDER}
    lines = [
        f"# Declarations harvested — {build}",
        "",
        f"Source: `{source}`. Declarations {counts[KIND_DECLARATION]} · "
        f"Future Improvements {counts[KIND_FUTURE]} · "
        f"Operator Review Requested {counts[KIND_REVIEW]}. "
        "A row that names a parent symbol is a finding already written.",
        "",
        "| M | kind | what | proposal | parent refs |",
        "|---|---|---|---|---|",
        *(_row(_cells(item)) for item in _report_order(items)),
    ]
    return "\n".join(lines) + "\n"


def _held_keys(backlog: str) -> Iterator[tuple[str, int, str, str]]:
    for line in backlog.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in _UNESCAPED_PIPE_RE.split(line)]
        # cells[0] is what precedes the first pipe; the header and rule rows have no number.
        if len(cells) >= 5 and cells[2].isdecimal():
            yield (cells[1], int(cells[2]), cells[3], _summary_key(cells[4]))


def append_backlog(path: Path | str, items: list[Declaration]) -> int:
    """Append the items the backlog does not hold yet; return how many rows were added."""
    path = Path(path)
    exists = path.is_file()
    content = path.read_text(encoding="utf-8") if exists else _BACKLOG_HEADER
    held = set(_held_keys(content))
    rows = []
    for item in _report_order(items):
        if item.key not in held:
            held.add(item.key)
            rows.append(_row([item.build, *_cells(item), "open"]) + "\n")

    if not exists:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content + "".join(rows), encoding="utf-8")
    elif rows:
        # Appended, never rewritten: the dispositions already there are written by hand.
        separator = "" if not content or content.endswith("\n") else "\n"
        with path.open("a", encoding="utf-8") as backlog:
            backlog.write(separator + "".join(rows))
    return len(rows)
