"""Prescription carry: did a directive's tagged values reach its milestone files?

The unit is the literal value a prescription requires (a symbol, a message, a signature), never its
tag. Pure text analysis, standard library only: this module imports nothing of the console's.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

_MIN_UNIT_LEN = 4
_MIN_PROSE_UNIT_LEN = 12
_MAX_SHARING = 1
_WEAK_CARRY = 0.5
CARRY_HEADING = "## Carried from the directive"
VERDICTS = ("CARRIED", "PARTIAL", "DARK", "SHARED", "PROSE", "UNROUTED")

_ANNOTATION_CUT = re.compile(r"@(?:produces|incident)\b")
_FSTRING_PREFIX = re.compile(r"\b([frbFRB]{1,2})(?=[\"'])")
_QUOTED = re.compile(r"\"([^\"]*)\"|'([^']*)'")
_INTERPOLATION = re.compile(r"\{[^{}]*\}")
_IDENT_CANDIDATE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
_CODE_SYMBOL = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+"
    r"|[A-Za-z0-9]*_[A-Za-z0-9_]*"
    r"|[A-Za-z][A-Za-z0-9]*[A-Z][A-Za-z0-9]*"
)
_TAG_RE = re.compile(r"@" r"produces:\s*([A-Za-z][^\s`]*)")
_GLOBAL_SECTIONS = re.compile(r"\*\*Global sections:\*\*\s*(.+)")
_PLAN_ENTRY = re.compile(r"^\s*\d+\.\s+\*\*M(\d+)\b(.*)$")
_SECTION_REF = re.compile(r"§\s*([\d.]+)")
_COVERS = re.compile(r"Covers Contract\s+([^)]*)")
_SECTION_RANGE = re.compile(r"§\s*(\d[\d.]*)\s*[-–—]\s*§?\s*(\d[\d.]*)")

_SPAN = re.compile(r"`([^`]+)`")
_HEADING = re.compile(r"#+ (\d[\d.]*)")
_ANY_HEADING = re.compile(r"\s*#+\s")
# DeltaConsoleCore §4.9's `mask_code`, by value: the planning engine reads a golden this way.
_FENCE_LINE = re.compile(r"^\s*`{3,}")
_INLINE_CODE = re.compile(r"(`+)([^`]*)\1")
_TITLE_WORD = re.compile(r"[A-Za-z0-9_]+")
_MILESTONE_FILE = re.compile(r"MILESTONE_(\d+)\.md")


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
    anchors: list[Anchor]
    milestones: list[int]
    topic_present: bool

    @property
    def scoring_anchors(self) -> list[Anchor]:
        return [anchor for anchor in self.anchors if anchor.distinctive]

    @property
    def carry(self) -> float | None:
        scoring = self.scoring_anchors
        if not scoring:
            return None
        return sum(anchor.found for anchor in scoring) / len(scoring)

    @property
    def delivered(self) -> float | None:
        scoring = self.scoring_anchors
        if not scoring:
            return None
        return sum(anchor.found or anchor.carried for anchor in scoring) / len(scoring)

    @property
    def verdict(self) -> str:
        if not self.anchors:
            return "PROSE"
        scoring = self.scoring_anchors
        if not scoring:
            return "SHARED"
        if not self.milestones:
            return "UNROUTED"
        if all(anchor.found for anchor in scoring):
            return "CARRIED"
        if any(anchor.found for anchor in scoring) or self.topic_present:
            return "PARTIAL"
        return "DARK"


@dataclass
class CoverageMap:
    globals: list[str]
    per_milestone: dict[int, list[str]]
    offset: int
    titles: dict[int, str]

    def route(self, section: str) -> list[int]:
        """The milestone file numbers a section belongs to: golden ordinal minus the offset."""
        everywhere = any(_covers(held, section) for held in self.globals)
        return sorted(
            ordinal - self.offset
            for ordinal, held_sections in self.per_milestone.items()
            if everywhere or any(_covers(held, section) for held in held_sections)
        )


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
        scored = self.scored
        return sum(p.carry for p in scored) / len(scored) if scored else None

    @property
    def mean_delivered(self) -> float | None:
        scored = self.scored
        return sum(p.delivered for p in scored) / len(scored) if scored else None

    @property
    def weak(self) -> list[Prescription]:
        weak = [p for p in self.scored if p.carry <= self.weak_threshold]
        return sorted(weak, key=lambda p: (p.carry, p.lineno))

    @property
    def has_findings(self) -> bool:
        return bool(self.weak) or any(p.verdict == "UNROUTED" for p in self.prescriptions)


# --- Harvesting ----------------------------------------------------------------------------------


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _symbols(code: str) -> list[str]:
    words = (match.group().strip(".") for match in _IDENT_CANDIDATE.finditer(code))
    return [w for w in words if len(w) >= _MIN_UNIT_LEN and _CODE_SYMBOL.fullmatch(w)]


def _span_units(span: str) -> list[str]:
    """The literals of one backticked span, in the order they appear."""
    span = _FSTRING_PREFIX.sub("", span)
    units: list[str] = []
    done = 0
    for quoted in _QUOTED.finditer(span):
        units += _symbols(span[done : quoted.start()])
        done = quoted.end()
        content = quoted.group(1) if quoted.group(1) is not None else quoted.group(2)
        position = 0
        for body in _INTERPOLATION.finditer(content):
            units += _fragment(content[position : body.start()])
            units += _symbols(body.group())
            position = body.end()
        units += _fragment(content[position:])
    units += _symbols(span[done:])
    return units


def _fragment(static: str) -> list[str]:
    fragment = _normalize(static)
    return [fragment] if len(fragment) >= _MIN_PROSE_UNIT_LEN else []


def harvest_anchors(line: str) -> list[str]:
    """The distinct literal values a line's backticked spans require, in first-seen order."""
    cut = _ANNOTATION_CUT.search(line)
    if cut:
        line = line[: cut.start()]
    units = [unit for span in _SPAN.findall(line) for unit in _span_units(span)]
    return list(dict.fromkeys(units))


def _preceding_block(lines: list[str], index: int) -> list[str]:
    """The lines directly above `index`, back to a blank line, a heading or a tagged line."""
    start = index
    while start > 0:
        above = lines[start - 1]
        if not above.strip() or _ANY_HEADING.match(above) or _TAG_RE.search(above):
            break
        start -= 1
    return lines[start:index]


def collect_prescriptions(contract_text: str) -> list[Prescription]:
    """One prescription per tag of the contract, unrouted and unscored."""
    lines = contract_text.splitlines()
    prescriptions: list[Prescription] = []
    section = ""
    for index, line in enumerate(lines):
        heading = _HEADING.match(line)
        if heading:
            section = heading.group(1).rstrip(".")
        tags = _TAG_RE.findall(line)
        if not tags:
            continue
        units = harvest_anchors(line)
        if not units:
            block = _preceding_block(lines, index)
            units = list(dict.fromkeys(u for above in block for u in harvest_anchors(above)))
        for tag in tags:
            anchors = [Anchor(unit) for unit in units]
            prescriptions.append(Prescription(tag, section, index + 1, anchors, [], False))
    return prescriptions


# --- The coverage map ----------------------------------------------------------------------------


def _blank(text: str) -> str:
    return " " * len(text)


def _mask_code(text: str) -> str:
    """`text` with its fenced blocks and code spans blanked, every offset and newline kept."""
    masked: list[str] = []
    fenced = False
    for line in text.split("\n"):
        if _FENCE_LINE.match(line):
            fenced = not fenced  # any fence line toggles, one with an info string too
            masked.append(_blank(line))
        elif fenced:
            masked.append(_blank(line))
        else:
            masked.append(_INLINE_CODE.sub(lambda match: _blank(match.group()), line))
    return "\n".join(masked)


def _covers(held: str, wanted: str) -> bool:
    """Whether one section holds the other, by whole components."""
    if not held or not wanted:
        return False
    return held == wanted or held.startswith(wanted + ".") or wanted.startswith(held + ".")


def _range_sections(first: str, last: str) -> list[str]:
    """Every section from `first` to `last` under one parent, else the two endpoints."""
    parent, _, low = first.rpartition(".")
    far_parent, _, high = last.rpartition(".")
    if parent != far_parent or int(low) > int(high):
        return [first, last]
    prefix = f"{parent}." if parent else ""
    return [f"{prefix}{number}" for number in range(int(low), int(high) + 1)]


def _plain_refs(text: str) -> list[str]:
    return [ref.strip(".") for ref in _SECTION_REF.findall(text) if ref.strip(".")]


def _expand_ranges(covers_text: str) -> list[str]:
    """Every section a coverage text names, its ranges spelled out."""
    sections: list[str] = []
    done = 0
    for match in _SECTION_RANGE.finditer(covers_text):
        sections += _plain_refs(covers_text[done : match.start()])
        sections += _range_sections(match.group(1).rstrip("."), match.group(2).rstrip("."))
        done = match.end()
    sections += _plain_refs(covers_text[done:])
    return list(dict.fromkeys(sections))


def parse_coverage_map(golden_text: str) -> CoverageMap:
    """The golden's global sections and plan entries, at offset 0."""
    masked = _mask_code(golden_text)
    found = _GLOBAL_SECTIONS.search(masked)
    global_sections = _expand_ranges(found.group(1)) if found else []

    per_milestone: dict[int, list[str]] = {}
    titles: dict[int, str] = {}
    for line, hidden in zip(golden_text.split("\n"), masked.split("\n")):
        entry = _PLAN_ENTRY.match(hidden)
        if not entry:
            continue
        ordinal = int(entry.group(1))
        if ordinal in per_milestone:
            continue
        covers = _COVERS.search(hidden)
        per_milestone[ordinal] = _expand_ranges(covers.group(1)) if covers else []
        # The masked line finds the clause; the title is read from the line as written.
        end = hidden.find("(Covers")
        title = line[entry.start(2) : end if end >= 0 else len(line)].strip()
        titles[ordinal] = title.lstrip("-–—:. ").removesuffix("**").strip()
    if not per_milestone:
        raise ValueError("no plan entries in the golden: expected lines like `1. **M1 - …`")
    return CoverageMap(global_sections, per_milestone, 0, titles)


def _title_tokens(title: str) -> list[str]:
    spans = [span for span in _SPAN.findall(title) if len(span) >= _MIN_UNIT_LEN]
    words = [word for word in _TITLE_WORD.findall(_SPAN.sub(" ", title)) if len(word) >= 5]
    return list(dict.fromkeys(spans + words))


def resolve_offset(cmap: CoverageMap, milestones: dict[int, str]) -> int:
    """The offset (golden ordinal minus file number) the files' content supports best."""
    ordinals = sorted(cmap.per_milestone)
    tokens = {ordinal: _title_tokens(cmap.titles.get(ordinal, "")) for ordinal in ordinals}
    candidates = {0} | {ordinals[0] - number for number in milestones}

    def score(offset: int) -> tuple[int, int, int, int]:
        routable = [ordinal for ordinal in ordinals if ordinal - offset in milestones]
        hits = [
            sum(token in milestones[ordinal - offset] for token in tokens[ordinal])
            for ordinal in routable
        ]
        return sum(hit > 0 for hit in hits), sum(hits), len(routable), offset

    matched, _, routable, offset = max(score(candidate) for candidate in candidates)
    floor = max(1, routable // 2)
    if not routable or (any(tokens.values()) and matched < floor):
        raise ValueError(
            f"cannot align golden ordinals with the milestone files: the best offset ({offset}) "
            f"routes {routable} and matches {matched} titles"
        )
    return offset


# --- Scoring -------------------------------------------------------------------------------------


def split_carried(text: str) -> tuple[str, str | None]:
    """A milestone as (what the planner synthesized, the carried section or None)."""
    synthesized, heading, carried = text.partition(f"\n{CARRY_HEADING}\n")
    return synthesized, carried if heading else None


def _topic_present(tag: str, texts: list[str]) -> bool:
    leaf = tag.rsplit("/", 1)[-1]
    words = [w.lower() for w in re.split(r"[._-]", leaf) if len(w) >= _MIN_UNIT_LEN]
    return bool(words) and any(all(word in text.lower() for word in words) for text in texts)


def build_report(
    *, stem: str, contract_text: str, golden_text: str, milestones: dict[int, str]
) -> AnchorReport:
    """Grade each prescription of one directive against its milestones' texts."""
    parts = {number: split_carried(text) for number, text in milestones.items()}
    synthesized = {number: above for number, (above, _) in parts.items()}
    carried = {number: below for number, (_, below) in parts.items() if below is not None}

    cmap = parse_coverage_map(golden_text)
    cmap.offset = resolve_offset(cmap, synthesized)
    prescriptions = collect_prescriptions(contract_text)

    tagged_lines: dict[str, set[int]] = {}
    for prescription in prescriptions:
        for anchor in prescription.anchors:
            tagged_lines.setdefault(anchor.text, set()).add(prescription.lineno)

    normalized = {number: _normalize(text) for number, text in synthesized.items()}
    normalized_carried = {number: _normalize(text) for number, text in carried.items()}
    for prescription in prescriptions:
        routed = [n for n in cmap.route(prescription.section) if n in milestones]
        prescription.milestones = routed
        prescription.topic_present = _topic_present(
            prescription.tag, [synthesized[n] for n in routed]
        )
        for anchor in prescription.anchors:
            anchor.distinctive = len(tagged_lines[anchor.text]) <= _MAX_SHARING
            anchor.found = any(anchor.text in normalized[n] for n in routed)
            anchor.carried = not anchor.found and any(
                anchor.text in normalized_carried.get(n, "") for n in routed
            )
    return AnchorReport(
        stem=stem,
        prescriptions=prescriptions,
        milestone_count=len(milestones),
        offset=cmap.offset,
        carried_files=len(carried),
    )


def load_and_report(
    *, directives_dir: str | Path, stem: str, milestones_dir: str | Path
) -> AnchorReport:
    """Read a directive's sidecars and a directory's milestone files, and grade them."""
    sidecars = []
    for kind in ("contract", "golden"):
        path = Path(directives_dir) / f"{stem}.{kind}.md"
        if not path.is_file():
            raise FileNotFoundError(f"missing sidecar: {path}")
        sidecars.append(path.read_text(encoding="utf-8"))

    milestones: dict[int, str] = {}
    for path in Path(milestones_dir).glob("MILESTONE_*.md"):
        match = _MILESTONE_FILE.fullmatch(path.name)
        if match:
            milestones[int(match.group(1))] = path.read_text(encoding="utf-8")
    if not milestones:
        raise FileNotFoundError(f"no milestone files in {milestones_dir}")

    contract_text, golden_text = sidecars
    return build_report(
        stem=stem,
        contract_text=contract_text,
        golden_text=golden_text,
        milestones=dict(sorted(milestones.items())),
    )


# --- The record ----------------------------------------------------------------------------------


def record_path(framework_root: str | Path, build: str, stem: str) -> Path:
    return Path(framework_root) / ".ai" / "reports" / "anchors" / build / f"{stem}.json"


def write_record(report: AnchorReport, path: Path, build: str) -> None:
    """The audit record the build review reads."""
    counts = {verdict: 0 for verdict in VERDICTS}
    for prescription in report.prescriptions:
        counts[prescription.verdict] += 1

    weak = []
    for prescription in report.weak:
        entry = {
            "tag": prescription.tag,
            "carry": prescription.carry,
            "milestones": prescription.milestones,
            "missing": [a.text for a in prescription.scoring_anchors if not a.found],
        }
        if report.carried_files:
            entry["in_carried"] = [a.text for a in prescription.scoring_anchors if a.carried]
        weak.append(entry)

    record = {
        "build": build,
        "directive": report.stem,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "milestone_count": report.milestone_count,
        "counts": counts,
        "mean_carry": report.mean_carry,
        "findings": report.has_findings,
        "weak": weak,
        "unrouted": [p.tag for p in report.prescriptions if p.verdict == "UNROUTED"],
    }
    if report.carried_files:
        record["carried_files"] = report.carried_files
        record["delivered_carry"] = report.mean_delivered
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
