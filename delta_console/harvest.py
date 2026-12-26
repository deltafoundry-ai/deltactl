"""Harvest a build's retrospective into declarations, a report and a cumulative backlog."""

import re
from dataclasses import dataclass, field
from pathlib import Path

KIND_DECLARATION = "declaration"
KIND_FUTURE = "future"
KIND_REVIEW = "review"

_KIND_ORDER = {KIND_DECLARATION: 0, KIND_FUTURE: 1, KIND_REVIEW: 2}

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
    r"`([A-Za-z0-9_./-]+\.py(?::\d+|::[A-Za-z_][A-Za-z0-9_.]*)?)`" r"|(SD-0\d[ab]?\s*§\s*[\d.]+[\d])"
)

_TRAILING_PAREN_RE = re.compile(r"\s*\([^()]*\)\s*$")
_UNESCAPED_PIPE_RE = re.compile(r"(?<!\\)\|")

_SECTION_DECLARATIONS = "Assumptions & Spec Gaps"
_SECTION_FUTURE = "Future Improvements"
_SECTION_REVIEW = "Operator Review Requested"

_WHAT_I_DID = "What I did"
_TIGHTENING = "Suggested spec tightening"

INITIAL_DISPOSITION = "open"


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _cell(text: str, limit: int) -> str:
    """One table cell: whitespace collapsed, `|` escaped, cut to `limit` characters in all."""
    escaped = _collapse(text).replace("|", "\\|")
    if len(escaped) > limit:
        return escaped[: limit - 1] + "…"
    return escaped


def _summary_key(cell: str) -> str:
    """The dedupe key of a summary cell: unescaped, whitespace collapsed, then the first 80."""
    return _collapse(cell.replace("\\|", "|"))[:80]


def _section_name(title: str) -> str:
    name = title.strip()
    while True:
        stripped = _TRAILING_PAREN_RE.sub("", name)
        if stripped == name or not stripped:
            return name
        name = stripped


def _join(earlier: str, later: str) -> str:
    return " ".join(part for part in (earlier, later) if part)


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
            return self.fields.get(_WHAT_I_DID, "")
        return self.text

    @property
    def proposal(self) -> str:
        return self.fields.get(_TIGHTENING, "")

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


def harvest_retrospective(text: str, build: str) -> list[Declaration]:
    """Every declaration, future improvement and review request a retrospective holds."""
    items: list[Declaration] = []
    milestone: int | None = None
    title = ""
    section: str | None = None

    declaration: Declaration | None = None  # open declaration
    label: str | None = None  # the active label of that declaration
    bullet: list[str] | None = None  # open future-improvement bullet, as parts
    review: list[str] = []

    def keep(item: Declaration) -> None:
        if item.fields or item.text:
            items.append(item)

    def end_declaration() -> None:
        nonlocal declaration, label
        if declaration is not None:
            keep(declaration)
        declaration = None
        label = None

    def end_bullet() -> None:
        nonlocal bullet
        if bullet is not None and milestone is not None:
            keep(Declaration(build, milestone, title, KIND_FUTURE, text=" ".join(bullet)))
        bullet = None

    def end_review() -> None:
        nonlocal review
        if review and milestone is not None:
            keep(Declaration(build, milestone, title, KIND_REVIEW, text=" ".join(review)))
        review = []

    def end_section() -> None:
        end_declaration()
        end_bullet()
        end_review()

    for line in text.splitlines():
        header = _MILESTONE_RE.match(line)
        if header is not None:
            end_section()
            milestone = int(header.group(1))
            title = header.group(2)
            section = None
            continue
        if line.startswith("## "):
            end_section()
            milestone = None
            section = None
            continue
        if milestone is None:
            continue
        heading = _SECTION_RE.match(line)
        if heading is not None:
            end_section()
            section = _section_name(heading.group(1))
            continue

        if section == _SECTION_DECLARATIONS:
            labelled = _LABEL_RE.match(line)
            if labelled is not None:
                name, value = labelled.group(1), labelled.group(2).strip()
                if name == _WHAT_I_DID:
                    end_declaration()
                if declaration is None:
                    declaration = Declaration(build, milestone, title, KIND_DECLARATION)
                declaration.fields[name] = _join(declaration.fields.get(name, ""), value)
                label = name
            elif not line.strip():
                continue
            elif line[0] in " \t":
                if declaration is not None and label is not None:
                    declaration.fields[label] = _join(declaration.fields[label], line.strip())
            else:
                label = None
        elif section == _SECTION_FUTURE:
            if _LABEL_RE.match(line) is not None:
                end_bullet()
                continue
            bulleted = _BULLET_RE.match(line)
            if bulleted is not None:
                end_bullet()
                bullet = [bulleted.group(1).strip()]
            elif not line.strip():
                continue
            elif line[0] in " \t":
                if bullet is not None:
                    bullet.append(line.strip())
            else:
                end_bullet()
        elif section == _SECTION_REVIEW:
            if line.strip():
                review.append(line.strip())

    end_section()
    return items


def _ordered(items: list[Declaration]) -> list[Declaration]:
    return sorted(items, key=lambda item: (item.milestone, _KIND_ORDER.get(item.kind, 99)))


def _refs_cell(item: Declaration) -> str:
    return _cell(", ".join(item.parent_refs), 80)


def render_report(items: list[Declaration], build: str, source: str) -> str:
    counts = {kind: sum(1 for item in items if item.kind == kind) for kind in _KIND_ORDER}
    lines = [
        f"# Declarations harvested — {build}",
        "",
        f"Source: `{source}`. Declarations {counts[KIND_DECLARATION]} · "
        f"Future Improvements {counts[KIND_FUTURE]} · "
        f"Operator Review Requested {counts[KIND_REVIEW]}. "
        "Rows naming a parent symbol are findings already written.",
        "",
        "| M | kind | what | proposal | parent refs |",
        "|---|---|---|---|---|",
    ]
    for item in _ordered(items):
        lines.append(
            f"| {item.milestone} | {item.kind} | {_cell(item.summary, 160)} "
            f"| {_cell(item.proposal, 200)} | {_refs_cell(item)} |"
        )
    return "\n".join(lines) + "\n"


_BACKLOG_HEADER = """\
# Declaration backlog — spec inferences and proposals harvested from build retrospectives

Each row is one item harvested from a retrospective. `deltactl harvest` appends a row as
`open` and never rewrites or repeats a row the file already holds. Settle a row by replacing
`open` in its disposition column with one of:

- `amended <commit or #N>`
- `declined: interior — <why>`
- `declined: stated — <where>`
- `declined: moot — <commit>`
- `deferred: leaf — <defect>`
- `deferred: decision — <what>`

| build | M | kind | what | proposal | parent refs | disposition |
|---|---|---|---|---|---|---|
"""


def _held_keys(text: str) -> set[tuple[str, int, str, str]]:
    keys: set[tuple[str, int, str, str]] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        parts = _UNESCAPED_PIPE_RE.split(stripped)
        cells = [part.strip() for part in parts[1:-1]]
        if len(cells) != 7:
            continue
        try:
            number = int(cells[1])
        except ValueError:
            continue
        keys.add((cells[0], number, cells[2], _summary_key(cells[3])))
    return keys


def append_backlog(path: str | Path, items: list[Declaration]) -> int:
    """Append each item the file does not hold as an `open` row; the count appended."""
    target = Path(path)
    existing = target.read_text(encoding="utf-8") if target.exists() else None
    seen = _held_keys(existing) if existing is not None else set()
    rows: list[str] = []
    for item in _ordered(items):
        if item.key in seen:
            continue
        seen.add(item.key)
        rows.append(
            f"| {item.build} | {item.milestone} | {item.kind} | {_cell(item.summary, 160)} "
            f"| {_cell(item.proposal, 200)} | {_refs_cell(item)} | {INITIAL_DISPOSITION} |"
        )
    if existing is None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_BACKLOG_HEADER + "".join(f"{row}\n" for row in rows), encoding="utf-8")
    elif rows:
        lead = "" if not existing or existing.endswith("\n") else "\n"
        target.write_text(existing + lead + "".join(f"{row}\n" for row in rows), encoding="utf-8")
    return len(rows)
