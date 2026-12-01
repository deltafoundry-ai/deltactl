"""Golden value carry (DeltaConsoleCycle §4.6): did each golden bullet's values reach its milestone?

The unit is a backticked value of a golden plan entry's bullet. It counts as carried only in that
bullet's own milestone file (`ordinal - offset`), read above `## Carried from the directive`; the
carried section below the heading is scored apart. A bullet's Tests clause is scored a second time,
against the milestone's test list alone. Free and deterministic: this module imports `anchors` and
no other `delta_console` module.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from delta_console import anchors

_MAX_WRAP = 3
_MIN_VALUE_LEN = 3
_MIN_TEST_VALUE_LEN = 2
_WEAK_THRESHOLD = 0.7

_CODE_SPAN = re.compile(r"(`+)(.+?)\1", re.DOTALL)
_ANNOTATION = re.compile(r"^@(?:produces|incident)\b")
_TEST_NAME = re.compile(r"^(?:(?:Test\w+::)?test_\w+|Test\w+)$")
_SIGNATURE_RE = re.compile(r"^(?:self\.)?([A-Za-z_][\w.]*)\((.*)\)(?:\s*->\s*(.+))?$")
_IDENTIFIER_RE = re.compile(r"[A-Za-z_]\w*")
_TESTS_CLAUSE = re.compile(r"\b(?:REQUIRED tests|Tests)(?:\s+\(|\s+are\b|:)")
_TEST_LIST_START = re.compile(
    r"^(?:#{3,4}\s+(?!Milestone\b).*\b(?:test|tests|testing|acceptance\s+criteria|verification)\b.*"
    r"|(?:\*\*(?:Tests|Acceptance Criteria).*))",
    re.IGNORECASE,
)
_AC_OPEN = re.compile(r"^(?:#{3,4} |\*\*)Acceptance Criteria\b", re.IGNORECASE)
_VERIFICATION_OPEN = re.compile(r"^(?:#{3,4} |\*\*)Verification\b", re.IGNORECASE)
_SECTION_OPEN = re.compile(r"^(?:#{2,4} |\*\*[A-Za-z])")
_CONTRACT_POINTER = re.compile(
    r"\bContract\s+§[\d.]+\S*\s+(?:items?|required\s+(?:tests|properties))\b"
    r"|\brequired\s+(?:tests|properties)\s+(?:from|of|in)\s+(?:the\s+)?Contract\s+§",
    re.IGNORECASE,
)
_CARRY_LINE_RE = re.compile(r"^[ \t]*\*Carry:\*[ \t]*(.+?)[ \t]*$")

_MILESTONE_FILE = re.compile(r"^MILESTONE_(\d+)\.md$")


# --------------------------------------------------------------------------------------------
# Data models
# --------------------------------------------------------------------------------------------


class ListParts(NamedTuple):
    spec: str
    acceptance: str
    verification: str


@dataclass
class MilestoneCarry:
    ordinal: int
    file: int | None
    title: str
    values: list[str]
    missing: list[str]
    carry: float | None
    test_values: list[str] = field(default_factory=list)
    tests_missing: list[str] = field(default_factory=list)
    tests_carry: float | None = None
    tests_ac_only: list[str] = field(default_factory=list)
    tests_pointer: str | None = None
    tests_unscored: bool = False
    has_carried: bool = False
    in_carried: list[str] = field(default_factory=list)
    tests_in_carried: list[str] = field(default_factory=list)
    delivered: float | None = None


@dataclass
class GoldenCarryReport:
    stem: str
    offset: int
    milestones: list[MilestoneCarry]
    weak_threshold: float = _WEAK_THRESHOLD

    @property
    def scored(self) -> list[MilestoneCarry]:
        return [m for m in self.milestones if m.file is not None and m.values]

    @property
    def carry(self) -> float | None:
        total = sum(len(m.values) for m in self.scored)
        if not total:
            return None
        return sum(len(m.values) - len(m.missing) for m in self.scored) / total

    @property
    def weak(self) -> list[MilestoneCarry]:
        return [m for m in self.scored if m.carry is not None and m.carry < self.weak_threshold]

    @property
    def unrouted(self) -> list[MilestoneCarry]:
        return [m for m in self.milestones if m.values and m.file is None]

    @property
    def tests_dropped(self) -> list[MilestoneCarry]:
        return [m for m in self.milestones if m.tests_carry is not None and m.tests_missing]

    @property
    def tests_ac_only(self) -> list[MilestoneCarry]:
        return [m for m in self.milestones if m.tests_ac_only]

    @property
    def tests_pointer(self) -> list[MilestoneCarry]:
        return [m for m in self.milestones if m.tests_pointer is not None]

    @property
    def tests_unscored(self) -> list[MilestoneCarry]:
        return [m for m in self.milestones if m.tests_unscored]

    @property
    def carried_files(self) -> int:
        return sum(1 for m in self.milestones if m.has_carried)

    @property
    def delivered(self) -> float | None:
        total = sum(len(m.values) for m in self.scored)
        if not total:
            return None
        delivered = sum(len(m.values) - len(m.missing) + len(m.in_carried) for m in self.scored)
        return delivered / total

    @property
    def has_findings(self) -> bool:
        return bool(
            self.weak
            or self.tests_dropped
            or self.unrouted
            or self.tests_pointer
            or self.tests_unscored
        )


# --------------------------------------------------------------------------------------------
# Extraction
# --------------------------------------------------------------------------------------------


def bullet_bodies(golden_text: str) -> dict[int, str]:
    """Each plan entry's ordinal and its bullet: to the next entry or a column-0 `#` or `**[` line."""
    bodies: dict[int, str] = {}
    current: int | None = None
    lines: list[str] = []

    def close() -> None:
        if current is not None and current not in bodies:
            bodies[current] = "\n".join(lines)

    for line in golden_text.splitlines():
        entry = anchors._PLAN_ENTRY.match(line)
        if entry:
            close()
            current, lines = int(entry.group(1)), [line]
        elif current is not None and (line.startswith("#") or line.startswith("**[")):
            close()
            current, lines = None, []
        elif current is not None:
            lines.append(line)
    close()
    return bodies


def _chunks(lines: list[str]) -> list[tuple[int, int]]:
    """`(first, last)` line indexes of each harvest chunk: a line, or a wrap that closes its count."""
    chunks: list[tuple[int, int]] = []
    index = 0
    while index < len(lines):
        count = lines[index].count("`")
        last = index
        if count % 2:
            for ahead in range(index + 1, min(index + _MAX_WRAP, len(lines))):
                count += lines[ahead].count("`")
                if count % 2 == 0:
                    last = ahead
                    break
        chunks.append((index, last))
        index = last + 1
    return chunks


def _chunk_texts(body: str) -> list[str]:
    lines = body.splitlines()
    return [
        lines[first] if first == last else " ".join(line.strip() for line in lines[first : last + 1])
        for first, last in _chunks(lines)
    ]


def _spans(body: str) -> list[str]:
    """Every code span of `body`, stripped, in order, paired within its harvest chunk."""
    return [
        match.group(2).strip() for chunk in _chunk_texts(body) for match in _CODE_SPAN.finditer(chunk)
    ]


def harvest_values(body: str, min_len: int = _MIN_VALUE_LEN) -> list[str]:
    """The distinct backticked values of `body`, in first-seen order."""
    values: list[str] = []
    for span in _spans(body):
        if (
            len(span) < min_len
            or span.startswith("§")
            or _ANNOTATION.match(span)
            or _TEST_NAME.match(span)
        ):
            continue
        if span not in values:
            values.append(span)
    return values


def tests_clause(body: str) -> str | None:
    """From the first Tests-clause opener outside every code span to the end of the bullet."""
    lines = body.splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
    chunk_start: list[int] = [0] * len(lines)
    for first, last in _chunks([line.rstrip("\r\n") for line in lines]):
        for index in range(first, last + 1):
            chunk_start[index] = starts[first]
    for match in _TESTS_CLAUSE.finditer(body):
        line_index = max(i for i in range(len(lines)) if starts[i] <= match.start())
        before = body[chunk_start[line_index] : match.start()]
        if before.count("`") % 2 == 0:
            return body[match.start() :]
    return None


def clause_test_names(clause: str) -> list[str]:
    """The clause's code spans that are test names."""
    names: list[str] = []
    for span in _spans(clause):
        if _TEST_NAME.match(span) and span not in names:
            names.append(span)
    return names


def milestone_test_list(text: str) -> str:
    """From the milestone's first test-list line to its end; `""` when it has none."""
    position = 0
    for line in text.splitlines(keepends=True):
        if _TEST_LIST_START.match(line.rstrip("\r\n")):
            return text[position:]
        position += len(line)
    return ""


def split_test_list(test_list: str) -> ListParts:
    """The test list's spec, its Acceptance Criteria blocks and its Verification blocks."""
    parts: dict[str, list[str]] = {"spec": [], "acceptance": [], "verification": []}
    block = "spec"
    for line in test_list.splitlines(keepends=True):
        bare = line.rstrip("\r\n")
        if _AC_OPEN.match(bare):
            block = "acceptance"
        elif _VERIFICATION_OPEN.match(bare):
            block = "verification"
        elif block != "spec" and _SECTION_OPEN.match(bare):
            block = "spec"
        parts[block].append(line)
    spec_lines = parts["spec"]
    spec = "".join(spec_lines)
    if not any(_TEST_LIST_START.match(line.rstrip("\r\n")) for line in spec_lines):
        spec = ""
    return ListParts(spec, "".join(parts["acceptance"]), "".join(parts["verification"]))


# --------------------------------------------------------------------------------------------
# Presence
# --------------------------------------------------------------------------------------------


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _whole_word(word: str, line: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", line) is not None


def _present(value: str, text: str) -> bool:
    """`value` in `text`, whitespace collapsed, or a signature's shorthand on one line of it."""
    if _collapse(value) in _collapse(text):
        return True
    signature = _SIGNATURE_RE.match(value.strip())
    if not signature:
        return False
    name, arguments, returns = signature.groups()
    identifiers = _IDENTIFIER_RE.findall(arguments)
    returns = returns.strip() if returns else None
    for line in text.splitlines():
        if (
            f"{name}(" in line
            and all(_whole_word(identifier, line) for identifier in identifiers)
            and (returns is None or returns in line)
        ):
            return True
    return False


# --------------------------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------------------------


def _ratio(total: int, kept: int) -> float | None:
    return kept / total if total else None


def score(
    stem: str,
    golden_text: str,
    milestones: dict[int, str],
    weak_threshold: float = _WEAK_THRESHOLD,
) -> GoldenCarryReport:
    """Grade each golden bullet's values against its own milestone's synthesized text."""
    synthesized: dict[int, str] = {}
    carried: dict[int, str] = {}
    for number, text in milestones.items():
        above, below = anchors.split_carried(text)
        synthesized[number] = above
        if below is not None:
            carried[number] = below
    cmap = anchors.parse_coverage_map(golden_text)
    offset = anchors.resolve_offset(cmap, synthesized)

    results: list[MilestoneCarry] = []
    for ordinal, body in bullet_bodies(golden_text).items():
        number = ordinal - offset
        file = number if number in synthesized else None
        values = harvest_values(body)
        clause = tests_clause(body)
        entry = MilestoneCarry(
            ordinal=ordinal,
            file=file,
            title=cmap.titles.get(ordinal, ""),
            values=values,
            missing=[],
            carry=None,
        )
        if clause is not None:
            entry.test_values = harvest_values(clause, _MIN_TEST_VALUE_LEN)
            has_carry_line = any(_CARRY_LINE_RE.match(line) for line in clause.splitlines())
            entry.tests_unscored = not (
                entry.test_values or clause_test_names(clause) or has_carry_line
            )
        else:
            has_carry_line = False
        results.append(entry)
        if file is None:
            continue

        text = synthesized[file]
        below = carried.get(file)
        entry.has_carried = below is not None
        entry.missing = [value for value in values if not _present(value, text)]
        entry.carry = _ratio(len(values), len(values) - len(entry.missing))
        if below is not None:
            entry.in_carried = [value for value in entry.missing if _present(value, below)]
        if values:
            entry.delivered = (len(values) - len(entry.missing) + len(entry.in_carried)) / len(
                values
            )

        if clause is None:
            continue
        test_list = milestone_test_list(text)
        parts = split_test_list(test_list)
        test_values = entry.test_values
        if test_values:
            entry.tests_missing = [v for v in test_values if not _present(v, test_list)]
            entry.tests_carry = _ratio(len(test_values), len(test_values) - len(entry.tests_missing))
            if below is not None:
                entry.tests_in_carried = [v for v in entry.tests_missing if _present(v, below)]
        if parts.spec:
            entry.tests_ac_only = [
                v
                for v in test_values
                if v not in entry.tests_missing
                and _present(v, parts.acceptance)
                and not _present(v, parts.spec)
                and not _present(v, parts.verification)
            ]
            if not any(_present(v, parts.spec) for v in test_values) and not (
                has_carry_line and entry.has_carried
            ):
                for line in parts.spec.splitlines():
                    if _CONTRACT_POINTER.search(line):
                        entry.tests_pointer = line.strip()
                        break

    return GoldenCarryReport(
        stem=stem, offset=offset, milestones=results, weak_threshold=weak_threshold
    )


def load_and_score(
    *,
    directives_dir: str | Path,
    stem: str,
    milestones_dir: str | Path,
    weak_threshold: float = _WEAK_THRESHOLD,
) -> GoldenCarryReport:
    """Read `<stem>.golden.md` and every `MILESTONE_<n>.md`, and grade them."""
    directives_dir, milestones_dir = Path(directives_dir), Path(milestones_dir)
    if not milestones_dir.is_dir():
        raise FileNotFoundError(f"no milestones directory: {milestones_dir}")
    golden = directives_dir / f"{stem}.golden.md"
    if not golden.is_file():
        raise FileNotFoundError(f"missing golden: {golden}")
    milestones: dict[int, str] = {}
    for path in milestones_dir.iterdir():
        match = _MILESTONE_FILE.match(path.name)
        if match and path.is_file():
            milestones[int(match.group(1))] = path.read_text(encoding="utf-8")
    if not milestones:
        raise FileNotFoundError(f"no MILESTONE_<n>.md file in {milestones_dir}")
    return score(stem, golden.read_text(encoding="utf-8"), milestones, weak_threshold)
