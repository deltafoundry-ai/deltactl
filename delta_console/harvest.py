"""`harvest`: a build retrospective's declarations, as a report and a backlog.

The retrospective is only read. The report and the backlog go under the records root: the satellite
for a satellite build, the framework root otherwise.
"""

import argparse
import re
from dataclasses import dataclass, field
from pathlib import Path

from delta_console.build_records import satellite_root

KIND_DECLARATION = "declaration"
KIND_FUTURE = "future"
KIND_REVIEW = "review"

_KIND_ORDER = {KIND_DECLARATION: 0, KIND_FUTURE: 1, KIND_REVIEW: 2}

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

_ASSUMPTIONS_SECTION = "Assumptions & Spec Gaps"
_FUTURE_SECTION = "Future Improvements"
_REVIEW_SECTION = "Operator Review Requested"

_WHAT_LIMIT = 160
_PROPOSAL_LIMIT = 200
_REFS_LIMIT = 80
_KEY_LENGTH = 80

_BACKLOG_HEADER = """\
# Declaration backlog — items harvested from build retrospectives

Each row is added `open`. Whoever settles a row replaces `open` with one of these dispositions:

- `amended <commit or #N>`: the directive was changed.
- `declined: interior — <why>`: nothing outside the code that made the choice depends on it.
- `declined: stated — <where>`: the directive already states it.
- `declined: moot — <commit>`: a later change removed the question.
- `deferred: leaf — <defect>`: a defect to repair where it is.
- `deferred: decision — <what>`: waits on a decision.

| build | M | kind | what | proposal | parent refs | disposition |
|---|---|---|---|---|---|---|
"""


def _section_name(raw: str) -> str:
    return re.sub(r"\s*\([^()]*\)\s*$", "", raw).strip()


def _cell(text: str, limit: int) -> str:
    """One markdown table cell: one line, pipes escaped, at most `limit` characters."""
    cell = " ".join(text.split()).replace("|", "\\|")
    if len(cell) > limit:
        cell = cell[: limit - 1] + "…"
    return cell


def _summary_key(cell: str) -> str:
    """The key text of a `what` cell as written: unescaped first, then cut."""
    return " ".join(cell.replace("\\|", "|").split())[:_KEY_LENGTH]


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
        if self.kind == KIND_DECLARATION:
            return self.fields.get("Suggested spec tightening", "")
        return ""

    @property
    def parent_refs(self) -> list[str]:
        refs: dict[str, None] = {}
        for value in [*self.fields.values(), self.text]:
            for match in _PARENT_REF_RE.finditer(value):
                refs.setdefault(match.group(1) or match.group(2))
        return list(refs)

    @property
    def key(self) -> tuple[str, int, str, str]:
        summary_key = _summary_key(_cell(self.summary, _WHAT_LIMIT))
        return (self.build, self.milestone, self.kind, summary_key)


def _join(earlier: str, later: str) -> str:
    return " ".join(part for part in (earlier, later) if part)


def harvest_retrospective(text: str, build: str) -> list[Declaration]:
    """Every declaration, future improvement and review request under a milestone entry."""
    items: list[Declaration] = []
    entry: tuple[int, str] | None = None
    section = ""
    current: Declaration | None = None  # the open declaration, bullet or review request
    label: str | None = None  # the label an indented line continues

    def open_item(kind: str) -> Declaration:
        item = Declaration(build=build, milestone=entry[0], title=entry[1], kind=kind)
        items.append(item)
        return item

    for line in text.splitlines():
        if line.startswith("## "):
            match = _MILESTONE_RE.match(line)
            entry = (int(match.group(1)), match.group(2)) if match else None
            section, current, label = "", None, None
            continue
        if entry is None:
            continue
        heading = _SECTION_RE.match(line)
        if heading:
            section, current, label = _section_name(heading.group(1)), None, None
            continue
        if not line.strip():
            continue
        indented = line[0].isspace()

        if section == _ASSUMPTIONS_SECTION:
            match = _LABEL_RE.match(line)
            if match:
                label = match.group(1)
                if current is None or label == "What I did":
                    current = open_item(KIND_DECLARATION)
                current.fields[label] = _join(
                    current.fields.get(label, ""), match.group(2).strip()
                )
            elif indented and label is not None:
                current.fields[label] = _join(current.fields[label], line.strip())
            else:
                label = None
        elif section == _FUTURE_SECTION:
            bullet = None if _LABEL_RE.match(line) else _BULLET_RE.match(line)
            if bullet:
                current = open_item(KIND_FUTURE)
                current.text = bullet.group(1).strip()
            elif indented and current is not None:
                current.text = _join(current.text, line.strip())
            else:
                current = None
        elif section == _REVIEW_SECTION:
            if current is None:
                current = open_item(KIND_REVIEW)
            current.text = _join(current.text, line.strip())

    return [item for item in items if any(item.fields.values()) or item.text]


def _report_order(items: list[Declaration]) -> list[Declaration]:
    return sorted(items, key=lambda item: (item.milestone, _KIND_ORDER[item.kind]))


def _count(items: list[Declaration], kind: str) -> int:
    return sum(1 for item in items if item.kind == kind)


def _cells(item: Declaration) -> tuple[str, str, str]:
    return (
        _cell(item.summary, _WHAT_LIMIT),
        _cell(item.proposal, _PROPOSAL_LIMIT),
        _cell(", ".join(item.parent_refs), _REFS_LIMIT),
    )


def _row(*cells: object) -> str:
    return "| " + " | ".join(str(cell) for cell in cells) + " |"


def render_report(items: list[Declaration], build: str, source: str) -> str:
    lines = [
        f"# Declarations harvested — {build}",
        "",
        f"Source: `{source}`. Declarations {_count(items, KIND_DECLARATION)} · "
        f"Future Improvements {_count(items, KIND_FUTURE)} · "
        f"Operator Review Requested {_count(items, KIND_REVIEW)}. "
        "A row that names a parent symbol is a finding already written.",
        "",
        "| M | kind | what | proposal | parent refs |",
        "|---|---|---|---|---|",
    ]
    lines += [_row(item.milestone, item.kind, *_cells(item)) for item in _report_order(items)]
    return "\n".join(lines) + "\n"


def _held_keys(backlog: str) -> set[tuple[str, int, str, str]]:
    """The key of each table row the backlog holds, however its disposition reads."""
    keys = set()
    for line in backlog.splitlines():
        if not line.startswith("|"):
            continue
        parts = [part.strip() for part in re.split(r"(?<!\\)\|", line)]
        if len(parts) < 5 or not parts[2].isdecimal():
            continue
        keys.add((parts[1], int(parts[2]), parts[3], _summary_key(parts[4])))
    return keys


def append_backlog(path: Path | str, items: list[Declaration]) -> int:
    """Add each item the backlog does not hold as an `open` row; return how many were added."""
    path = Path(path)
    exists = path.exists()
    content = path.read_text(encoding="utf-8") if exists else _BACKLOG_HEADER

    held = _held_keys(content)
    rows = []
    for item in _report_order(items):
        if item.key in held:
            continue
        held.add(item.key)
        rows.append(_row(item.build, item.milestone, item.kind, *_cells(item), "open") + "\n")

    if not exists:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content + "".join(rows), encoding="utf-8")
    elif rows:
        # Appended, never rewritten: the rows already there keep their dispositions.
        separator = "" if not content or content.endswith("\n") else "\n"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(separator + "".join(rows))
    return len(rows)


def cmd_harvest(root: Path, args: argparse.Namespace) -> int:
    if args.retrospective:
        source = Path(args.retrospective).resolve()
        build = args.build or source.parent.parent.name
    elif args.build:
        build = args.build
        source = (root / "data" / build / ".ai" / "RETROSPECTIVE.md").resolve()
    else:
        raise ValueError("harvest needs --build or --retrospective")
    if not source.is_file():
        raise FileNotFoundError(f"no retrospective at {source}")

    records_root = satellite_root(root / "data" / build) or root
    report_path = (
        Path(args.out) if args.out else records_root / ".ai" / "reports" / f"DECLARATIONS_{build}.md"
    )
    backlog_path = None
    if not args.no_backlog:
        backlog_path = (
            Path(args.backlog) if args.backlog else records_root / ".ai" / "DECLARATION_BACKLOG.md"
        )

    items = harvest_retrospective(source.read_text(encoding="utf-8"), build)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(render_report(items, build, str(source)), encoding="utf-8")
    added = append_backlog(backlog_path, items) if backlog_path is not None else 0

    named = sum(1 for item in items if item.parent_refs)
    print(
        f"harvested {len(items)} item(s) from {source}: "
        f"{_count(items, KIND_DECLARATION)} declaration(s), "
        f"{_count(items, KIND_FUTURE)} future-improvement(s), "
        f"{_count(items, KIND_REVIEW)} operator-review request(s); {named} name a parent symbol"
    )
    print(f"report: {report_path}")
    if backlog_path is not None:
        print(f"backlog: {backlog_path} (+{added} new row(s))")
    return 0
