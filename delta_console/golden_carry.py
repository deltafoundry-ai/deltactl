"""Golden value carry: did each golden bullet's values and required tests reach its milestone?

The unit is a backticked value of one golden plan bullet, looked for in that bullet's own milestone
file. Everything here is text matching: standard library and `anchors` only, nothing billable.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from delta_console import anchors

_MAX_WRAP: int = 3
_MIN_VALUE_LEN: int = 3
_MIN_TEST_VALUE_LEN: int = 2
_ANNOTATION: re.Pattern = re.compile(r"^@(?:produces|incident)\b")
_TEST_NAME: re.Pattern = re.compile(r"^(?:(?:Test\w+::)?test_\w+|Test\w+)$")
_TESTS_CLAUSE: re.Pattern = re.compile(r"\b(?:REQUIRED tests|Tests)(?:\s+\(|\s+are\b|:)")
# The prescribed pattern. It pairs equal runs in well-formed text; beside a longer run (`a``b`) it
# can close early, short of the milestone's "a run closes only at an equal run".
_CODE_SPAN: re.Pattern = re.compile(r"(`+)(.+?)\1", re.DOTALL)
_TEST_LIST_START: re.Pattern = re.compile(
    r"^(?:#{3,4}\s+(?!Milestone\b).*\b(?:test|tests|testing|acceptance\s+criteria|verification)\b"
    r"|\*\*Tests\b|\*\*Acceptance\s+Criteria\b)",
    re.IGNORECASE,
)
_AC_OPEN: re.Pattern = re.compile(r"^(?:#{3,4} |\*\*)Acceptance Criteria\b", re.IGNORECASE)
_VERIFICATION_OPEN: re.Pattern = re.compile(r"^(?:#{3,4} |\*\*)Verification\b", re.IGNORECASE)
_SECTION_OPEN: re.Pattern = re.compile(r"^(?:#{2,4} |\*\*[A-Za-z])")
_CONTRACT_POINTER: re.Pattern = re.compile(
    r"\bContract\s+§[\d.]+\S*\s+(?:items?|required\s+(?:tests|properties))\b"
    r"|\brequired\s+(?:tests|properties)\s+(?:from|of|in)\s+(?:the\s+)?Contract\s+§",
    re.IGNORECASE,
)
_CARRY_LINE_RE: re.Pattern = re.compile(r"^[ \t]*\*Carry:\*[ \t]*(.+?)[ \t]*$")
_SIGNATURE_RE: re.Pattern = re.compile(
    r"^(?:self\.)?([A-Za-z_][\w.]*)\((.*)\)(?:\s*->\s*(.+))?$"
)
_IDENTIFIER_RUN: re.Pattern = re.compile(r"[A-Za-z_]\w*")


# ---- data ------------------------------------------------------------------------------------


class ListParts(NamedTuple):
    """A milestone's test list, its Acceptance Criteria and Verification blocks set apart."""

    spec: str
    acceptance: str
    verification: str


@dataclass
class MilestoneCarry:
    """One golden bullet's carry into its own milestone file."""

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
    weak_threshold: float = 0.7

    @property
    def scored(self) -> list[MilestoneCarry]:
        return [m for m in self.milestones if m.values and m.file is not None]

    @property
    def carry(self) -> float | None:
        total = sum(len(m.values) for m in self.scored)
        if not total:
            return None
        return sum(len(m.values) - len(m.missing) for m in self.scored) / total

    @property
    def delivered(self) -> float | None:
        # Only beside a carried section: without one there is nothing delivered apart from `carry`.
        total = sum(len(m.values) for m in self.scored)
        if not total or not self.carried_files:
            return None
        return sum(len(m.values) - len(m.missing) + len(m.in_carried) for m in self.scored) / total

    @property
    def weak(self) -> list[MilestoneCarry]:
        return [m for m in self.scored if m.carry < self.weak_threshold]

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
        # A count, as carried case (19) writes it ("`carried_files` 1"). The data model above it
        # says a list; the carried text governs.
        return sum(m.has_carried for m in self.milestones)


# ---- extraction ------------------------------------------------------------------------------


def bullet_bodies(golden_text: str) -> dict[int, str]:
    """Each plan entry's text, to the next entry or a column-0 `#` or `**[` line."""
    bodies: dict[int, list[str]] = {}
    current: list[str] | None = None
    for line in golden_text.split("\n"):
        entry = anchors._PLAN_ENTRY.match(line)
        if entry:
            current = bodies[int(entry.group(1))] = [line]
        elif line.startswith(("#", "**[")):
            current = None
        elif current is not None:
            current.append(line)
    return {ordinal: "\n".join(lines) for ordinal, lines in bodies.items()}


def _chunks(lines: list[str]) -> Iterator[list[str]]:
    """Each line alone, or joined to the one that closes its backtick count within `_MAX_WRAP`."""
    index = 0
    while index < len(lines):
        size, count = 1, 0
        if lines[index].count("`") % 2:
            for width, line in enumerate(lines[index : index + _MAX_WRAP], 1):
                count += line.count("`")
                if count % 2 == 0:
                    size = width
                    break
        yield lines[index : index + size]
        index += size


def _spans(text: str) -> list[str]:
    """Every code span's content, stripped, a wrapped span's lines joined by one space."""
    found: list[str] = []
    for chunk in _chunks(text.split("\n")):
        if len(chunk) == 1:
            joined = chunk[0]
        else:
            joined = " ".join(filter(None, (line.strip() for line in chunk)))
        found.extend(match.group(2).strip() for match in _CODE_SPAN.finditer(joined))
    return found


def harvest_values(body: str, min_len: int = _MIN_VALUE_LEN) -> list[str]:
    """The distinct values of a bullet's code spans, in first-seen order."""
    return list(
        dict.fromkeys(
            span
            for span in _spans(body)
            if len(span) >= min_len
            and not span.startswith("§")
            and not _ANNOTATION.match(span)
            and not _TEST_NAME.match(span)
        )
    )


def tests_clause(body: str) -> str | None:
    """The body from its first Tests opener outside every code span, or None."""
    starts: list[int] = []
    position = 0
    for chunk in _chunks(body.split("\n")):
        starts.append(position)
        position += sum(len(line) + 1 for line in chunk)
    for match in _TESTS_CLAUSE.finditer(body):
        chunk_start = max(start for start in starts if start <= match.start())
        if body.count("`", chunk_start, match.start()) % 2 == 0:
            return body[match.start() :]
    return None


def clause_test_names(clause: str) -> list[str]:
    return [span for span in _spans(clause) if _TEST_NAME.match(span)]


def milestone_test_list(text: str) -> str:
    """The milestone from its first test-list opener to its end, or `""`."""
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if _TEST_LIST_START.match(line):
            return "\n".join(lines[index:])
    return ""


def split_test_list(test_list: str) -> ListParts:
    spec: list[str] = []
    acceptance: list[str] = []
    verification: list[str] = []
    block = spec
    for line in test_list.split("\n"):
        if _AC_OPEN.match(line):
            block = acceptance
        elif _VERIFICATION_OPEN.match(line):
            block = verification
        elif _SECTION_OPEN.match(line):
            block = spec
        block.append(line)
    if not any(_TEST_LIST_START.match(line) for line in spec):
        spec = []
    return ListParts("\n".join(spec), "\n".join(acceptance), "\n".join(verification))


# ---- scoring ---------------------------------------------------------------------------------


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _carries(text: str, value: str) -> bool:
    """`text` holds `value` up to whitespace, or one of its lines holds a signature's shorthand."""
    if _collapse(value) in _collapse(text):
        return True
    signature = _SIGNATURE_RE.match(value)
    if not signature:
        return False
    name, arguments, returns = signature.groups()
    words = [re.compile(rf"\b{word}\b") for word in _IDENTIFIER_RUN.findall(arguments)]
    return any(
        f"{name}(" in line
        and all(word.search(line) for word in words)
        and (returns is None or returns in line)
        for line in text.split("\n")
    )


def _score_tests(result: MilestoneCarry, clause: str, synthesized: str | None) -> None:
    """Fill `result`'s test fields; `synthesized` is None for a bullet with no milestone file."""
    values = result.test_values = harvest_values(clause, min_len=_MIN_TEST_VALUE_LEN)
    carry_line = any(_CARRY_LINE_RE.match(line) for line in clause.split("\n"))
    result.tests_unscored = not (values or clause_test_names(clause) or carry_line)
    if synthesized is None:
        return
    test_list = milestone_test_list(synthesized)
    result.tests_missing = [value for value in values if not _carries(test_list, value)]
    if values:
        result.tests_carry = (len(values) - len(result.tests_missing)) / len(values)

    parts = split_test_list(test_list)
    if not parts.spec:
        return
    result.tests_ac_only = [
        value
        for value in values
        if value not in result.tests_missing
        and not _carries(parts.spec, value)
        and not _carries(parts.verification, value)
    ]
    # A `*Carry:*` clause's cases arrive in the carried section, so the pointer is then no loss.
    if carry_line and result.has_carried:
        return
    if not any(_carries(parts.spec, value) for value in values):
        result.tests_pointer = next(
            (line for line in parts.spec.split("\n") if _CONTRACT_POINTER.search(line)), None
        )


def score(
    stem: str, golden_text: str, milestones: dict[int, str], weak_threshold: float = 0.7
) -> GoldenCarryReport:
    """Grade each bullet on the synthesized part of its milestone; the carried part only annotates."""
    split = {number: anchors.split_carried(text) for number, text in milestones.items()}
    synthesized = {number: head for number, (head, _) in split.items()}

    cmap = anchors.parse_coverage_map(golden_text)
    offset = anchors.resolve_offset(cmap, synthesized)
    bodies = bullet_bodies(golden_text)

    results: list[MilestoneCarry] = []
    for ordinal in sorted(cmap.per_milestone):
        body = bodies[ordinal]
        number = ordinal - offset
        file = number if number in synthesized else None
        values = harvest_values(body)
        missing = (
            []
            if file is None
            else [value for value in values if not _carries(synthesized[file], value)]
        )
        scored = bool(values) and file is not None
        carried = split[file][1] if file is not None else None
        result = MilestoneCarry(
            ordinal=ordinal,
            file=file,
            title=cmap.titles.get(ordinal, ""),
            values=values,
            missing=missing,
            carry=(len(values) - len(missing)) / len(values) if scored else None,
            has_carried=carried is not None,
        )
        clause = tests_clause(body)
        if clause is not None:
            _score_tests(result, clause, None if file is None else synthesized[file])
        if carried is not None:
            result.in_carried = [value for value in missing if _carries(carried, value)]
            result.tests_in_carried = [v for v in result.tests_missing if _carries(carried, v)]
            if scored:
                result.delivered = (
                    len(values) - len(missing) + len(result.in_carried)
                ) / len(values)
        results.append(result)

    return GoldenCarryReport(
        stem=stem, offset=offset, milestones=results, weak_threshold=weak_threshold
    )


def load_and_score(
    *, directives_dir: str | Path, stem: str, milestones_dir: str | Path, threshold: float = 0.7
) -> GoldenCarryReport:
    golden = Path(directives_dir) / f"{stem}.golden.md"
    if not golden.is_file():
        raise FileNotFoundError(f"missing sidecar: {golden}")
    milestones = {
        int(match.group(1)): path.read_text(encoding="utf-8")
        for path in Path(milestones_dir).glob("MILESTONE_*.md")
        if (match := anchors._MILESTONE_FILE.fullmatch(path.name))
    }
    if not milestones:
        raise FileNotFoundError(f"missing sidecar: no MILESTONE_<n>.md in {milestones_dir}")
    return score(stem, golden.read_text(encoding="utf-8"), milestones, weak_threshold=threshold)
