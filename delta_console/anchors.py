"""Prescription carry (DeltaConsoleCycle §4.5): did a directive's prescriptions reach its milestones?

The unit is the VALUE a tagged prescription requires the code to contain (a signature, a message, a
symbol), never its tag. Free and deterministic over an existing milestones directory: this module
synthesizes nothing, bills nothing, and imports no `delta_console` module.

Every milestone is split at its first line equal to `## Carried from the directive`: the text above
it is the planner's own and decides the offset, the found anchors, the carry, the verdicts and the
findings; the carried section below it is the directive's text, copied, and is scored apart.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

_MIN_UNIT_LEN = 4
_MIN_PROSE_UNIT_LEN = 12
_MAX_SHARING = 1
_WEAK_CARRY = 0.5

VERDICTS = ("CARRIED", "PARTIAL", "DARK", "SHARED", "PROSE", "UNROUTED")

CARRY_HEADING = "## Carried from the directive"


def _normalize(text: str) -> str:
    """Whitespace collapsed to single spaces, the ends stripped."""
    return re.sub(r"\s+", " ", text).strip()


def split_carried(text: str) -> tuple[str, str | None]:
    """`(synthesized, carried)`: the text before the first line equal to the heading, and after it."""
    head, sep, tail = text.partition(f"\n{CARRY_HEADING}\n")
    return (head, tail) if sep else (text, None)


def record_path(framework_root: str | Path, build: str, stem: str) -> Path:
    """`<framework_root>/.ai/reports/anchors/<build>/<stem>.json`: the one definition."""
    return Path(framework_root) / ".ai" / "reports" / "anchors" / build / f"{stem}.json"


# --------------------------------------------------------------------------------------------
# Harvest
# --------------------------------------------------------------------------------------------

_ANNOTATION_CUT = re.compile(r"@(?:produces|incident)\b")
_TAG_RE = re.compile(r"@" r"produces:\s*([A-Za-z][^\s`]*)")
_SPAN = re.compile(r"`([^`]+)`")
_FSTRING_PREFIX = re.compile(r"\b([frbFRB]{1,2})(?=[\"'])")
_QUOTED = re.compile(r"\"([^\"]*)\"|'([^']*)'")
_INTERPOLATION = re.compile(r"\{[^{}]*\}")
_IDENT_CANDIDATE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
_CODE_SYMBOL = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+"
    r"|[A-Za-z0-9]*_[A-Za-z0-9_]*"
    r"|[A-Za-z][A-Za-z0-9]*[A-Z][A-Za-z0-9]*"
)
_SECTION_HEADING = re.compile(r"^#+\s+(\d[\d.]*)")
_ANY_HEADING = re.compile(r"^#+\s")


def _symbols(code: str) -> list[str]:
    """The code symbols of `code`: maximal identifier-and-dot runs, outer dots stripped, filtered."""
    found = []
    for raw in _IDENT_CANDIDATE.findall(code):
        candidate = raw.strip(".")
        if len(candidate) >= _MIN_UNIT_LEN and _CODE_SYMBOL.fullmatch(candidate):
            found.append(candidate)
    return found


def _harvest_span(span: str) -> list[str]:
    span = _FSTRING_PREFIX.sub("", span)
    fragments: list[str] = []
    code: list[str] = []
    position = 0
    for match in _QUOTED.finditer(span):
        code.append(span[position : match.start()])
        position = match.end()
        literal = match.group(1) if match.group(1) is not None else match.group(2)
        for fragment in _INTERPOLATION.split(literal):
            normalized = _normalize(fragment)
            if len(normalized) >= _MIN_PROSE_UNIT_LEN:
                fragments.append(normalized)
        code.extend(body[1:-1] for body in _INTERPOLATION.findall(literal))
    code.append(span[position:])
    symbols = [symbol for part in code for symbol in _symbols(part)]
    return fragments + symbols


def harvest_anchors(line: str) -> list[str]:
    """The distinct code and prose anchors of one line's backticked spans, in first-seen order."""
    body = _ANNOTATION_CUT.split(line, 1)[0]
    anchors: list[str] = []
    for span in _SPAN.findall(body):
        for anchor in _harvest_span(span):
            if anchor not in anchors:
                anchors.append(anchor)
    return anchors


# --------------------------------------------------------------------------------------------
# Data models
# --------------------------------------------------------------------------------------------


@dataclass
class Anchor:
    text: str
    found: bool = False
    distinctive: bool = True
    carried: bool = False


@dataclass
class Prescription:
    tag: str
    section: str
    lineno: int
    anchors: list[Anchor] = field(default_factory=list)
    milestones: list[int] = field(default_factory=list)
    topic_present: bool = False

    @property
    def scoring_anchors(self) -> list[Anchor]:
        return [anchor for anchor in self.anchors if anchor.distinctive]

    @property
    def carry(self) -> float | None:
        scoring = self.scoring_anchors
        if not scoring:
            return None
        return sum(1 for anchor in scoring if anchor.found) / len(scoring)

    @property
    def delivered(self) -> float | None:
        scoring = self.scoring_anchors
        if not scoring:
            return None
        return sum(1 for anchor in scoring if anchor.found or anchor.carried) / len(scoring)

    @property
    def missing(self) -> list[Anchor]:
        """The scoring anchors not found."""
        return [anchor for anchor in self.scoring_anchors if not anchor.found]

    @property
    def verdict(self) -> str:
        if not self.anchors:
            return "PROSE"
        scoring = self.scoring_anchors
        if not scoring:
            return "SHARED"
        if not self.milestones:
            return "UNROUTED"
        found = sum(1 for anchor in scoring if anchor.found)
        if found == len(scoring):
            return "CARRIED"
        if found or self.topic_present:
            return "PARTIAL"
        return "DARK"


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


@dataclass
class AnchorReport:
    stem: str
    prescriptions: list[Prescription]
    milestone_count: int
    offset: int
    weak_threshold: float = _WEAK_CARRY
    carried_files: int = 0

    @property
    def scored(self) -> list[Prescription]:
        return [p for p in self.prescriptions if p.milestones and p.carry is not None]

    @property
    def mean_carry(self) -> float | None:
        return _mean([p.carry for p in self.scored])

    @property
    def mean_delivered(self) -> float | None:
        return _mean([p.delivered for p in self.scored])

    @property
    def weak(self) -> list[Prescription]:
        weak = [p for p in self.scored if p.carry <= self.weak_threshold]
        return sorted(weak, key=lambda p: (p.carry, p.lineno))

    @property
    def unrouted(self) -> list[Prescription]:
        return [p for p in self.prescriptions if p.verdict == "UNROUTED"]

    @property
    def counts(self) -> dict[str, int]:
        counts = {verdict: 0 for verdict in VERDICTS}
        for p in self.prescriptions:
            counts[p.verdict] += 1
        return counts

    @property
    def has_findings(self) -> bool:
        return bool(self.weak or any(p.verdict == "UNROUTED" for p in self.prescriptions))


# --------------------------------------------------------------------------------------------
# Prescriptions
# --------------------------------------------------------------------------------------------


def _preceding_block(lines: list[str], index: int) -> list[str]:
    """The anchors of the lines directly above `lines[index]`, up to a blank, heading or tag line."""
    block: list[str] = []
    cursor = index - 1
    while cursor >= 0:
        line = lines[cursor]
        if not line.strip() or _ANY_HEADING.match(line) or _TAG_RE.search(line):
            break
        block.append(line)
        cursor -= 1
    anchors: list[str] = []
    for line in reversed(block):
        for anchor in harvest_anchors(line):
            if anchor not in anchors:
                anchors.append(anchor)
    return anchors


def collect_prescriptions(contract_text: str) -> list[Prescription]:
    """One `Prescription` per tag on each tagged line, holding that line's (or its block's) anchors."""
    lines = contract_text.splitlines()
    section = ""
    prescriptions: list[Prescription] = []
    for index, line in enumerate(lines):
        heading = _SECTION_HEADING.match(line)
        if heading:
            section = heading.group(1).rstrip(".")
        tags = _TAG_RE.findall(line)
        if not tags:
            continue
        anchors = harvest_anchors(line) or _preceding_block(lines, index)
        for tag in tags:
            prescriptions.append(
                Prescription(
                    tag=tag,
                    section=section,
                    lineno=index + 1,
                    anchors=[Anchor(text) for text in anchors],
                    milestones=[],
                )
            )
    return prescriptions


# --------------------------------------------------------------------------------------------
# Routing
# --------------------------------------------------------------------------------------------

_GLOBAL_SECTIONS = re.compile(r"\*\*Global sections:\*\*\s*(.+)")
_PLAN_ENTRY = re.compile(r"^\s*\d+\.\s+\*\*M(\d+)\b(.*)$")
_COVERS = re.compile(r"Covers Contract\s+([^)]*)")
_SECTION_REF = re.compile(r"§\s*([\d.]+)")
_SECTION_RANGE = re.compile(r"§\s*(\d[\d.]*)\s*[-–—]\s*§?\s*(\d[\d.]*)")
_TITLE_CUT = re.compile(r"\(?\s*Covers\b")
_TITLE_SPAN = re.compile(r"`([^`]+)`")
_TITLE_WORD = re.compile(r"[A-Za-z0-9_]+")
_TITLE_WORD_LEN = 5


def _expand_range(start: str, end: str) -> list[str]:
    first, last = start.split("."), end.split(".")
    if (
        len(first) == len(last)
        and first[:-1] == last[:-1]
        and first[-1].isdigit()
        and last[-1].isdigit()
        and int(first[-1]) <= int(last[-1])
    ):
        parent = ".".join(first[:-1])
        return [
            f"{parent}.{n}" if parent else str(n) for n in range(int(first[-1]), int(last[-1]) + 1)
        ]
    return [start, end]


def _expand_ranges(covers_text: str) -> list[str]:
    """The coverage text's sections in order, each range expanded when its endpoints share a parent."""
    sections: list[str] = []

    def add(section: str) -> None:
        section = section.strip(".")
        if section and section not in sections:
            sections.append(section)

    position = 0
    while True:
        start = covers_text.find("§", position)
        if start < 0:
            break
        ranged = _SECTION_RANGE.match(covers_text, start)
        if ranged:
            for section in _expand_range(ranged.group(1).strip("."), ranged.group(2).strip(".")):
                add(section)
            position = ranged.end()
            continue
        ref = _SECTION_REF.match(covers_text, start)
        if ref:
            add(ref.group(1))
            position = ref.end()
        else:
            position = start + 1
    return sections


def _covers(held: str, wanted: str) -> bool:
    """Covering by whole components: the section itself, an ancestor or a descendant."""
    if not held or not wanted:
        return False
    return held == wanted or held.startswith(wanted + ".") or wanted.startswith(held + ".")


@dataclass
class CoverageMap:
    globals: list[str]
    per_milestone: dict[int, list[str]]
    offset: int = 0
    titles: dict[int, str] = field(default_factory=dict)

    def route(self, section: str) -> list[int]:
        """The file numbers (ordinal minus offset) a section routes to."""
        if any(_covers(held, section) for held in self.globals):
            ordinals = list(self.per_milestone)
        else:
            ordinals = [
                ordinal
                for ordinal, sections in self.per_milestone.items()
                if any(_covers(held, section) for held in sections)
            ]
        return sorted(ordinal - self.offset for ordinal in ordinals)


def parse_coverage_map(golden_text: str) -> CoverageMap:
    """The golden's globals (its first `**Global sections:**` line) and each plan entry's coverage."""
    globals_: list[str] = []
    match = _GLOBAL_SECTIONS.search(golden_text)
    if match:
        globals_ = _expand_ranges(match.group(1))
    per_milestone: dict[int, list[str]] = {}
    titles: dict[int, str] = {}
    for line in golden_text.splitlines():
        entry = _PLAN_ENTRY.match(line)
        if not entry:
            continue
        ordinal = int(entry.group(1))
        if ordinal in per_milestone:
            continue
        rest = entry.group(2)
        covers = _COVERS.search(rest)
        per_milestone[ordinal] = _expand_ranges(covers.group(1)) if covers else []
        cut = _TITLE_CUT.search(rest)
        title = rest[: cut.start()] if cut else rest
        titles[ordinal] = title.strip().strip("-–—*. ").strip()
    if not per_milestone:
        raise ValueError("the golden has no plan entry (`N. **M<n> …`)")
    return CoverageMap(globals=globals_, per_milestone=per_milestone, offset=0, titles=titles)


def _title_tokens(title: str) -> list[str]:
    """A title's backticked spans of at least `_MIN_UNIT_LEN`, then its words of five or more."""
    tokens: list[str] = []
    for span in _TITLE_SPAN.findall(title):
        span = span.strip()
        if len(span) >= _MIN_UNIT_LEN and span not in tokens:
            tokens.append(span)
    for word in _TITLE_WORD.findall(_TITLE_SPAN.sub(" ", title)):
        if len(word) >= _TITLE_WORD_LEN and word not in tokens:
            tokens.append(word)
    return tokens


def resolve_offset(cmap: CoverageMap, milestones: dict[int, str]) -> int:
    """The golden ordinal minus the file number, inferred from content (file = ordinal - offset)."""
    ordinals = sorted(cmap.per_milestone)
    tokens = {ordinal: _title_tokens(cmap.titles.get(ordinal, "")) for ordinal in ordinals}
    candidates = {0} | {min(ordinals) - n for n in milestones}
    scores = []
    for offset in candidates:
        matched = present = routable = 0
        for ordinal in ordinals:
            text = milestones.get(ordinal - offset)
            if text is None:
                continue
            routable += 1
            hits = sum(1 for token in tokens[ordinal] if token in text)
            present += hits
            matched += 1 if hits else 0
        scores.append((matched, present, routable, offset))
    matched, _, routable, offset = max(scores)
    any_tokens = any(tokens.values())
    if routable == 0 or (any_tokens and matched < max(1, routable // 2)):
        raise ValueError(
            f"cannot align golden ordinals {ordinals} to milestone files {sorted(milestones)}: "
            f"the best offset {offset} matches {matched} of {routable} routable titles"
        )
    return offset


# --------------------------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------------------------

_TOPIC_SPLIT = re.compile(r"[._-]")


def _topic_matches(tag: str, texts: list[str]) -> bool:
    """Every word (at least `_MIN_UNIT_LEN`) of the tag's leaf appears in one of `texts`."""
    leaf = tag.rsplit("/", 1)[-1]
    words = [word.lower() for word in _TOPIC_SPLIT.split(leaf) if len(word) >= _MIN_UNIT_LEN]
    if not words:
        return False
    return any(all(word in text.lower() for word in words) for text in texts)


def build_report(
    *, stem: str, contract_text: str, golden_text: str, milestones: dict[int, str]
) -> AnchorReport:
    """Grade each tagged prescription of `contract_text` against the milestones it routes to."""
    synthesized: dict[int, str] = {}
    carried: dict[int, str] = {}
    for number, text in milestones.items():
        above, below = split_carried(text)
        synthesized[number] = above
        if below is not None:
            carried[number] = below
    cmap = parse_coverage_map(golden_text)
    cmap.offset = resolve_offset(cmap, synthesized)

    prescriptions = collect_prescriptions(contract_text)
    lines_of: dict[str, set[int]] = defaultdict(set)
    for p in prescriptions:
        for anchor in p.anchors:
            lines_of[anchor.text].add(p.lineno)

    normalized = {number: _normalize(text) for number, text in synthesized.items()}
    normalized_carried = {number: _normalize(text) for number, text in carried.items()}
    for p in prescriptions:
        p.milestones = [number for number in cmap.route(p.section) if number in synthesized]
        for anchor in p.anchors:
            text = _normalize(anchor.text)
            anchor.distinctive = len(lines_of[anchor.text]) <= _MAX_SHARING
            anchor.found = any(text in normalized[number] for number in p.milestones)
            anchor.carried = not anchor.found and any(
                text in normalized_carried.get(number, "") for number in p.milestones
            )
        p.topic_present = _topic_matches(p.tag, [synthesized[number] for number in p.milestones])

    return AnchorReport(
        stem=stem,
        prescriptions=prescriptions,
        milestone_count=len(milestones),
        offset=cmap.offset,
        carried_files=len(carried),
    )


_MILESTONE_FILE = re.compile(r"^MILESTONE_(\d+)\.md$")


def load_and_report(
    *, directives_dir: str | Path, stem: str, milestones_dir: str | Path
) -> AnchorReport:
    """Read `<stem>.contract.md`, `<stem>.golden.md` and every `MILESTONE_<n>.md`, and grade them."""
    directives_dir, milestones_dir = Path(directives_dir), Path(milestones_dir)
    if not milestones_dir.is_dir():
        raise FileNotFoundError(f"no milestones directory: {milestones_dir}")
    sidecars = []
    for suffix in ("contract", "golden"):
        path = directives_dir / f"{stem}.{suffix}.md"
        if not path.is_file():
            raise FileNotFoundError(f"missing sidecar: {path}")
        sidecars.append(path.read_text(encoding="utf-8"))
    milestones: dict[int, str] = {}
    for path in milestones_dir.iterdir():
        match = _MILESTONE_FILE.match(path.name)
        if match and path.is_file():
            milestones[int(match.group(1))] = path.read_text(encoding="utf-8")
    if not milestones:
        raise FileNotFoundError(f"no MILESTONE_<n>.md file in {milestones_dir}")
    contract_text, golden_text = sidecars
    return build_report(
        stem=stem, contract_text=contract_text, golden_text=golden_text, milestones=milestones
    )


# --------------------------------------------------------------------------------------------
# The record
# --------------------------------------------------------------------------------------------


def write_record(report: AnchorReport, path: Path, build: str) -> None:
    """Write the anchors record a build review reads, creating its parents."""
    with_carried = report.carried_files > 0
    weak = []
    for p in report.weak:
        entry = {
            "tag": p.tag,
            "carry": p.carry,
            "milestones": list(p.milestones),
            "missing": [anchor.text for anchor in p.missing],
        }
        if with_carried:
            entry["in_carried"] = [anchor.text for anchor in p.scoring_anchors if anchor.carried]
        weak.append(entry)
    record = {
        "build": build,
        "directive": report.stem,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "milestone_count": report.milestone_count,
        "counts": report.counts,
        "mean_carry": report.mean_carry,
        "findings": report.has_findings,
        "weak": weak,
        "unrouted": [p.tag for p in report.unrouted],
    }
    if with_carried:
        record["carried_files"] = report.carried_files
        record["delivered_carry"] = report.mean_delivered
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
