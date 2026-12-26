"""Golden value carry: do the values a golden plan bullet prescribes reach its milestone?

Pure, deterministic and $0: text in, values out. Reads each milestone's synthesized part alone
(above `## Carried from the directive`), reusing the offset resolver, the coverage map parser and
the carried-section splitter of `anchors`.

This module imports `anchors` and no other `delta_console` module.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from delta_console import anchors

_MAX_WRAP: int = 3
_MIN_TEST_VALUE_LEN: int = 2
_MIN_VALUE_LEN: int = 3
_WEAK_THRESHOLD: float = 0.7

_ANNOTATION = re.compile(r"^@(?:produces|incident)\b")
_TEST_NAME = re.compile(r"^(?:(?:Test\w+::)?test_\w+|Test\w+)$")
_SIG = re.compile(r"^(?:self\.)?([A-Za-z_][\w.]*)\((.*)\)(?:\s*->\s*(.+))?$")
_CODE_SPAN = re.compile(r"(`+)(.+?)\1", re.DOTALL)
_TESTS_CLAUSE = re.compile(r"\b(?:REQUIRED tests|Tests)(?:\s+\(|\s+are\b|:)")
_TEST_LIST_START = re.compile(
    r"^(?:#{3,4} (?!Milestone\b).*?\b(?:test|tests|testing|acceptance criteria|verification)\b"
    r"|\*\*(?:Tests|Acceptance Criteria)\b)",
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
_ARG_TOKEN = re.compile(r"[A-Za-z_]\w*")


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
    carried_files: int = 0
    delivered: float | None = None

    @property
    def scored(self) -> list[MilestoneCarry]:
        return [m for m in self.milestones if m.file is not None and m.values]

    @property
    def carry(self) -> float | None:
        scored = self.scored
        total = sum(len(m.values) for m in scored)
        if not total:
            return None
        return sum(len(m.values) - len(m.missing) for m in scored) / total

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
    def has_findings(self) -> bool:
        return bool(
            self.weak
            or self.tests_dropped
            or self.unrouted
            or self.tests_pointer
            or self.tests_unscored
        )


# ---------------------------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------------------------


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def bullet_bodies(golden_text: str) -> dict[int, str]:
    """Each plan entry's text, from its entry line to the next entry or a column-0 `#`/`**[`."""
    bodies: dict[int, list[str]] = {}
    current: list[str] | None = None
    for line in golden_text.split("\n"):
        entry = anchors._PLAN_ENTRY.match(line)
        if entry is not None:
            ordinal = int(entry.group(1))
            if ordinal in bodies:
                current = None
            else:
                current = [line]
                bodies[ordinal] = current
            continue
        if line.startswith("#") or line.startswith("**["):
            current = None
            continue
        if current is not None:
            current.append(line)
    return {ordinal: "\n".join(lines).rstrip() for ordinal, lines in bodies.items()}


def _chunks(body: str) -> list[tuple[int, int, str]]:
    """`(start, end, text)` of each harvest chunk: a line, or lines joined to close a span.

    A line holding an odd number of backticks joins the following lines, within `_MAX_WRAP`
    lines in all, up to the first that makes the count even; found none, it stands alone.
    """
    lines = body.split("\n")
    starts: list[int] = []
    position = 0
    for line in lines:
        starts.append(position)
        position += len(line) + 1
    chunks: list[tuple[int, int, str]] = []
    i = 0
    while i < len(lines):
        last = i
        if lines[i].count("`") % 2:
            ticks = lines[i].count("`")
            for j in range(i + 1, min(i + _MAX_WRAP, len(lines))):
                ticks += lines[j].count("`")
                if ticks % 2 == 0:
                    last = j
                    break
        if last == i:
            text = lines[i]
        else:
            text = " ".join(p for p in (s.strip() for s in lines[i : last + 1]) if p)
        chunks.append((starts[i], starts[last] + len(lines[last]), text))
        i = last + 1
    return chunks


def _spans(body: str) -> list[str]:
    spans: list[str] = []
    for _, _, text in _chunks(body):
        for match in _CODE_SPAN.finditer(text):
            span = match.group(2).strip()
            if span not in spans:
                spans.append(span)
    return spans


def harvest_values(body: str, min_len: int = _MIN_VALUE_LEN) -> list[str]:
    values: list[str] = []
    for span in _spans(body):
        if len(span) < min_len or span.startswith("§"):
            continue
        if _ANNOTATION.match(span) or _TEST_NAME.fullmatch(span):
            continue
        values.append(span)
    return values


def tests_clause(body: str) -> str | None:
    chunks = _chunks(body)
    for match in _TESTS_CLAUSE.finditer(body):
        at = match.start()
        for start, end, _ in chunks:
            if start <= at <= end:
                if body[start:at].count("`") % 2 == 0:
                    return body[at:]
                break
    return None


def clause_test_names(clause: str) -> list[str]:
    return [span for span in _spans(clause) if _TEST_NAME.fullmatch(span)]


def milestone_test_list(text: str) -> str:
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if line.startswith(("### Milestone", "#### Milestone")):
            continue
        if _TEST_LIST_START.match(line):
            return "\n".join(lines[index:])
    return ""


def split_test_list(test_list: str) -> ListParts:
    spec: list[str] = []
    acceptance: list[str] = []
    verification: list[str] = []
    state: list[str] | None = None
    for line in test_list.split("\n"):
        if _AC_OPEN.match(line):
            state = acceptance
        elif _VERIFICATION_OPEN.match(line):
            state = verification
        elif state is not None and _SECTION_OPEN.match(line):
            state = None
        (state if state is not None else spec).append(line)
    spec_text = "\n".join(spec)
    if not any(_TEST_LIST_START.match(line) for line in spec):
        spec_text = ""
    return ListParts(spec_text, "\n".join(acceptance), "\n".join(verification))


# ---------------------------------------------------------------------------------------------
# Presence
# ---------------------------------------------------------------------------------------------


def _sig_on_line(match: re.Match[str], line: str) -> bool:
    name, args, returns = match.group(1), match.group(2), match.group(3)
    if not re.search(r"(?<![\w])" + re.escape(name) + r"\(", line):
        return False
    for token in _ARG_TOKEN.findall(args):
        if not re.search(r"\b" + re.escape(token) + r"\b", line):
            return False
    if returns is not None:
        wanted = returns.strip()
        if not re.search(r"(?<![\w.])" + re.escape(wanted) + r"(?![\w])", line):
            return False
    return True


def _present(value: str, text: str) -> bool:
    needle = _collapse(value)
    if needle in _collapse(text):
        return True
    sig = _SIG.match(needle)
    if sig is None:
        return False
    return any(_sig_on_line(sig, line) for line in text.split("\n"))


def _ratio(found: int, total: int) -> float | None:
    return found / total if total else None


# ---------------------------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------------------------


def _score_bullet(
    ordinal: int,
    title: str,
    body: str,
    file: int | None,
    milestone: str | None,
) -> MilestoneCarry:
    values = harvest_values(body, min_len=_MIN_VALUE_LEN)
    result = MilestoneCarry(
        ordinal=ordinal, file=file, title=title, values=values, missing=[], carry=None
    )
    clause = tests_clause(body)
    has_carry_line = False
    if clause is not None:
        result.test_values = harvest_values(clause, min_len=_MIN_TEST_VALUE_LEN)
        has_carry_line = any(_CARRY_LINE_RE.match(line) for line in clause.split("\n"))
        result.tests_unscored = (
            not result.test_values
            and not clause_test_names(clause)
            and not has_carry_line
        )
    if file is None or milestone is None:
        return result

    synthesized, carried = anchors.split_carried(milestone)
    result.has_carried = carried is not None
    result.missing = [v for v in values if not _present(v, synthesized)]
    result.carry = _ratio(len(values) - len(result.missing), len(values))

    if clause is not None:
        test_list = milestone_test_list(synthesized)
        result.tests_missing = [v for v in result.test_values if not _present(v, test_list)]
        result.tests_carry = _ratio(
            len(result.test_values) - len(result.tests_missing), len(result.test_values)
        )
        parts = split_test_list(test_list)
        if parts.spec:
            result.tests_ac_only = [
                v
                for v in result.test_values
                if _present(v, parts.acceptance)
                and not _present(v, parts.spec)
                and not _present(v, parts.verification)
            ]
            spec_lines = parts.spec.split("\n")
            pointer = next((s for s in spec_lines if _CONTRACT_POINTER.search(s)), None)
            holds_value = any(_present(v, parts.spec) for v in result.test_values)
            exempt = has_carry_line and carried is not None
            if pointer is not None and not holds_value and not exempt:
                result.tests_pointer = pointer.strip()

    if carried is not None:
        result.in_carried = [v for v in result.missing if _present(v, carried)]
        result.tests_in_carried = [v for v in result.tests_missing if _present(v, carried)]
        result.delivered = _ratio(
            len(values) - len(result.missing) + len(result.in_carried), len(values)
        )
    else:
        result.delivered = result.carry
    return result


def score(
    stem: str,
    golden_text: str,
    milestones: dict[int, str],
    weak_threshold: float = _WEAK_THRESHOLD,
) -> GoldenCarryReport:
    cmap = anchors.parse_coverage_map(golden_text)
    offset = anchors.resolve_offset(cmap, milestones)
    bodies = bullet_bodies(golden_text)
    results: list[MilestoneCarry] = []
    for ordinal in sorted(bodies):
        if ordinal not in cmap.per_milestone:
            continue
        number = ordinal - offset
        text = milestones.get(number)
        results.append(
            _score_bullet(
                ordinal,
                cmap.titles.get(ordinal, ""),
                bodies[ordinal],
                number if text is not None else None,
                text,
            )
        )
    # The directive's own milestones: a build holds every planned directive's files.
    carried_files = sum(m.has_carried for m in results)
    report = GoldenCarryReport(
        stem=stem,
        offset=offset,
        milestones=results,
        weak_threshold=weak_threshold,
        carried_files=carried_files,
    )
    if carried_files > 0:
        scored = report.scored
        report.delivered = _ratio(
            sum(
                len(m.values) - len(m.missing) + len(m.in_carried) for m in scored
            ),
            sum(len(m.values) for m in scored),
        )
    return report


def load_and_score(
    *,
    directives_dir: str | Path,
    stem: str,
    milestones_dir: str | Path,
    threshold: float = _WEAK_THRESHOLD,
) -> GoldenCarryReport:
    golden = Path(directives_dir) / f"{stem}.golden.md"
    if not golden.is_file():
        raise FileNotFoundError(f"missing golden: {golden}")
    directory = Path(milestones_dir)
    if not directory.is_dir():
        raise FileNotFoundError(f"missing milestones directory: {directory}")
    milestones: dict[int, str] = {}
    for path in sorted(directory.iterdir()):
        match = _MILESTONE_FILE.match(path.name)
        if match and path.is_file():
            milestones[int(match.group(1))] = path.read_text(encoding="utf-8")
    if not milestones:
        raise FileNotFoundError(f"no MILESTONE_<n>.md files in {directory}")
    return score(
        stem,
        golden.read_text(encoding="utf-8"),
        milestones,
        weak_threshold=threshold,
    )
