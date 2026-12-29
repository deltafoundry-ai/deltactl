"""Golden value carry: did each plan bullet's verbatim values and tests reach its milestone file?

Pure and deterministic text analysis: standard library, and of the console only `anchors`.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from delta_console import anchors

_MAX_WRAP: int = 3
_MIN_TEST_VALUE_LEN: int = 2
_ANNOTATION: re.Pattern = re.compile(r"^@(?:produces|incident)\b")
_TEST_NAME: re.Pattern = re.compile(r"^(?:Test\w+::)?test_\w+|Test\w+$")
_TESTS_CLAUSE: re.Pattern = re.compile(r"\b(?:REQUIRED tests|Tests)(?:\s+\(|\s+are\b|:)")
_TEST_LIST_START: re.Pattern = re.compile(
    r"^(?:#{3,4}\s+(?!Milestone\b).*?\b(?:tests?|testing|acceptance\s+criteria|verification)\b"
    r"|\*\*(?:Tests|Acceptance\s+Criteria)\b)",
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
_ARG_IDENT_RE: re.Pattern = re.compile(r"[A-Za-z_]\w*")

# A code span closes only on a backtick run as long as the one that opened it.
_PAIRED_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
_MILESTONE_FILE = re.compile(r"MILESTONE_(\d+)\.md")


@dataclass
class ListParts:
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
    milestones: dict[int, MilestoneCarry]
    weak_threshold: float = 0.7
    scored: list[MilestoneCarry] = field(default_factory=list)
    carry: float | None = None
    weak: list[MilestoneCarry] = field(default_factory=list)
    unrouted: list[MilestoneCarry] = field(default_factory=list)
    tests_dropped: list[MilestoneCarry] = field(default_factory=list)
    tests_ac_only: list[MilestoneCarry] = field(default_factory=list)
    tests_pointer: list[MilestoneCarry] = field(default_factory=list)
    tests_unscored: list[MilestoneCarry] = field(default_factory=list)
    carried_files: int = 0
    delivered: float | None = None


# --- Harvesting ----------------------------------------------------------------------------------


def bullet_bodies(golden_text: str) -> dict[int, str]:
    """Each plan entry's ordinal and its bullet: the entry line up to the next entry or section."""
    bodies: dict[int, list[str]] = {}
    current: list[str] | None = None
    for line in golden_text.split("\n"):
        entry = anchors._PLAN_ENTRY.match(line)
        if entry:
            ordinal = int(entry.group(1))
            # A repeated number: the first entry holds, as in the coverage map.
            current = None if ordinal in bodies else bodies.setdefault(ordinal, [])
        elif line.startswith(("#", "**[")):
            current = None
        if current is not None:
            current.append(line)
    return {ordinal: "\n".join(lines) for ordinal, lines in bodies.items()}


class _Chunk(NamedTuple):
    """One line, or the lines a code span wraps over, joined."""

    text: str
    positions: list[int]  # where each character of `text` stands in the whole


def _chunks(text: str) -> list[_Chunk]:
    lines = text.split("\n")
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line) + 1)

    chunks: list[_Chunk] = []
    index = 0
    while index < len(lines):
        last = index
        ticks = lines[index].count("`")
        if ticks % 2:
            for later in range(index + 1, min(index + _MAX_WRAP, len(lines))):
                ticks += lines[later].count("`")
                if ticks % 2 == 0:
                    last = later
                    break
        if last == index:
            line = lines[index]
            chunks.append(_Chunk(line, list(range(starts[index], starts[index] + len(line)))))
        else:
            parts: list[str] = []
            positions: list[int] = []
            for number in range(index, last + 1):
                stripped = lines[number].strip()
                begin = starts[number] + len(lines[number]) - len(lines[number].lstrip())
                if parts:
                    positions.append(starts[number] - 1)  # the joining space: the line break
                parts.append(stripped)
                positions.extend(range(begin, begin + len(stripped)))
            chunks.append(_Chunk(" ".join(parts), positions))
        index = last + 1
    return chunks


def _spans(text: str) -> list[str]:
    """Every code span's content, stripped, in the order they stand."""
    return [
        match.group(2).strip()
        for chunk in _chunks(text)
        for match in _PAIRED_SPAN.finditer(chunk.text)
    ]


def harvest_values(body: str, min_len: int = 3) -> list[str]:
    """The distinct verbatim values of a text's code spans, in first-seen order."""
    values = (
        value
        for value in _spans(body)
        if len(value) >= min_len
        and not value.startswith("§")
        and not _ANNOTATION.match(value)
        and not _TEST_NAME.fullmatch(value)
    )
    return list(dict.fromkeys(values))


def tests_clause(body: str) -> str | None:
    """The bullet from its first Tests opener outside every code span to its end, or None."""
    quoted = [
        (chunk.positions[match.start()], chunk.positions[match.end() - 1])
        for chunk in _chunks(body)
        for match in _PAIRED_SPAN.finditer(chunk.text)
    ]
    for opener in _TESTS_CLAUSE.finditer(body):
        if not any(first < opener.start() <= last for first, last in quoted):
            return body[opener.start() :]
    return None


def clause_test_names(clause: str) -> list[str]:
    return [span for span in _spans(clause) if _TEST_NAME.fullmatch(span)]


def milestone_test_list(text: str) -> str:
    """A milestone from the line that opens its test list to its end, or ""."""
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if _TEST_LIST_START.match(line):
            return "\n".join(lines[index:])
    return ""


def split_test_list(test_list: str) -> ListParts:
    """A test list's specification apart from its Acceptance Criteria and Verification blocks."""
    parts: dict[str, list[str]] = {"spec": [], "acceptance": [], "verification": []}
    block = "spec"
    for line in test_list.split("\n"):
        if _AC_OPEN.match(line):
            block = "acceptance"
        elif _VERIFICATION_OPEN.match(line):
            block = "verification"
        elif _SECTION_OPEN.match(line):
            block = "spec"
        parts[block].append(line)
    opens = any(_TEST_LIST_START.match(line) for line in parts["spec"])
    return ListParts(
        spec="\n".join(parts["spec"]) if opens else "",
        acceptance="\n".join(parts["acceptance"]),
        verification="\n".join(parts["verification"]),
    )


# --- Scoring -------------------------------------------------------------------------------------


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _carries(value: str, text: str) -> bool:
    """Whether `text` holds the value, verbatim or, for a signature, by its shorthand."""
    wanted = _collapse(value)
    if wanted in _collapse(text):
        return True
    signature = _SIGNATURE_RE.match(wanted)
    if not signature:
        return False
    name, arguments, returns = signature.groups()
    identifiers = set(_ARG_IDENT_RE.findall(arguments))
    return any(
        f"{name}(" in line
        and all(re.search(rf"\b{identifier}\b", line) for identifier in identifiers)
        and (returns is None or returns in line)
        for line in map(_collapse, text.split("\n"))
    )


def _ratio(found: int, total: int) -> float | None:
    return found / total if total else None


def _score_tests(result: MilestoneCarry, clause: str, synthesized: str, has_carried: bool) -> None:
    test_list = milestone_test_list(synthesized)
    values = result.test_values
    result.tests_missing = [v for v in values if not _carries(v, test_list)]
    result.tests_carry = _ratio(len(values) - len(result.tests_missing), len(values))

    parts = split_test_list(test_list)
    if not parts.spec:
        return
    result.tests_ac_only = [
        v
        for v in values
        if v not in result.tests_missing
        and not _carries(v, parts.spec)
        and not _carries(v, parts.verification)
    ]
    # A carried section delivers what a `*Carry:*` line points at.
    if has_carried and _has_carry_line(clause):
        return
    if not any(_carries(v, parts.spec) for v in values):
        result.tests_pointer = next(
            (line for line in parts.spec.split("\n") if _CONTRACT_POINTER.search(line)), None
        )


def _has_carry_line(clause: str) -> bool:
    return any(_CARRY_LINE_RE.match(line) for line in clause.split("\n"))


def _score_bullet(
    ordinal: int, title: str, body: str, file: int | None, parts: tuple[str, str | None] | None
) -> MilestoneCarry:
    values = harvest_values(body)
    clause = tests_clause(body)
    result = MilestoneCarry(ordinal, file, title, values, [], None)
    if clause is not None:
        result.test_values = harvest_values(clause, min_len=_MIN_TEST_VALUE_LEN)
        result.tests_unscored = not (
            result.test_values or clause_test_names(clause) or _has_carry_line(clause)
        )
    if parts is None:
        return result

    synthesized, carried = parts
    result.missing = [v for v in values if not _carries(v, synthesized)]
    result.carry = _ratio(len(values) - len(result.missing), len(values))
    if clause is not None:
        _score_tests(result, clause, synthesized, carried is not None)

    result.delivered = result.carry
    if carried is not None:
        result.has_carried = True
        result.in_carried = [v for v in result.missing if _carries(v, carried)]
        result.tests_in_carried = [v for v in result.tests_missing if _carries(v, carried)]
        result.delivered = _ratio(
            len(values) - len(result.missing) + len(result.in_carried), len(values)
        )
    return result


def score(
    stem: str, golden_text: str, milestones: dict[int, str], *, weak_threshold: float = 0.7
) -> GoldenCarryReport:
    """Grade each golden plan bullet against its own milestone, above any carried section."""
    cmap = anchors.parse_coverage_map(golden_text)
    parts = {number: anchors.split_carried(text) for number, text in milestones.items()}
    offset = anchors.resolve_offset(cmap, {number: above for number, (above, _) in parts.items()})

    results: dict[int, MilestoneCarry] = {}
    for ordinal, body in bullet_bodies(golden_text).items():
        number = ordinal - offset
        results[ordinal] = _score_bullet(
            ordinal,
            cmap.titles.get(ordinal, ""),
            body,
            number if number in parts else None,
            parts.get(number),
        )

    bullets = list(results.values())
    report = GoldenCarryReport(stem, offset, results, weak_threshold)
    report.scored = [m for m in bullets if m.file is not None and m.values]
    total = sum(len(m.values) for m in report.scored)
    carried_here = total - sum(len(m.missing) for m in report.scored)
    report.carry = _ratio(carried_here, total)
    report.weak = [m for m in report.scored if m.carry < weak_threshold]
    report.unrouted = [m for m in bullets if m.file is None and m.values]
    report.tests_dropped = [m for m in bullets if m.tests_carry is not None and m.tests_missing]
    report.tests_ac_only = [m for m in bullets if m.tests_ac_only]
    report.tests_pointer = [m for m in bullets if m.tests_pointer is not None]
    report.tests_unscored = [m for m in bullets if m.tests_unscored]
    report.carried_files = sum(m.has_carried for m in bullets)
    if report.carried_files:
        report.delivered = _ratio(
            carried_here + sum(len(m.in_carried) for m in report.scored), total
        )
    return report


def load_and_score(
    *,
    directives_dir: Path | str,
    stem: str,
    milestones_dir: Path | str,
    weak_threshold: float = 0.7,
) -> GoldenCarryReport:
    """Read a directive's golden and a directory's milestone files, and grade them."""
    golden = Path(directives_dir) / f"{stem}.golden.md"
    if not golden.is_file():
        raise FileNotFoundError(f"missing sidecar: {golden}")
    folder = Path(milestones_dir)
    if not folder.is_dir():
        raise FileNotFoundError(f"no milestones directory: {folder}")
    milestones: dict[int, str] = {}
    for path in folder.glob("MILESTONE_*.md"):
        match = _MILESTONE_FILE.fullmatch(path.name)
        if match:
            milestones[int(match.group(1))] = path.read_text(encoding="utf-8")
    if not milestones:
        raise FileNotFoundError(f"no milestone files in {folder}")
    return score(
        stem,
        golden.read_text(encoding="utf-8"),
        dict(sorted(milestones.items())),
        weak_threshold=weak_threshold,
    )
