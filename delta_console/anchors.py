"""Prescription carry: do the values a contract's tagged prescriptions require reach the
synthesized milestones? Pure, deterministic and $0.

This module imports no `delta_console` module: it reads text and returns values.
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

VERDICTS = ("CARRIED", "PARTIAL", "DARK", "SHARED", "PROSE", "UNROUTED")
CARRY_HEADING = "## Carried from the directive"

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

_FENCE_LINE = re.compile(r"^\s*`{3,}")
_INLINE_CODE = re.compile(r"(`+)([^`]*)\1")
_BACKTICKED = re.compile(r"`([^`]+)`")
_HEADING = re.compile(r"^#+\s+(\d[\d.]*)")
_MILESTONE_FILE = re.compile(r"^MILESTONE_(\d+)\.md$")
_MAX_RANGE = 1000


# ---------------------------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------------------------


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _mask_code(text: str) -> str:
    """Fenced blocks and inline spans replaced by spaces: length, offsets and newlines kept."""
    out: list[str] = []
    in_fence = False
    for line in re.findall(r"[^\n]*\n|[^\n]+", text):
        if _FENCE_LINE.match(line):
            in_fence = not in_fence
            out.append(re.sub(r"[^\n\r]", " ", line))
        elif in_fence:
            out.append(re.sub(r"[^\n\r]", " ", line))
        else:
            out.append(_INLINE_CODE.sub(lambda m: " " * len(m.group(0)), line))
    return "".join(out)


def _clean_section(raw: str) -> str:
    return raw.strip(".")


def _expand_range(low: str, high: str) -> list[str]:
    a, b = low.split("."), high.split(".")
    if len(a) == len(b) and a[:-1] == b[:-1] and a[-1].isdigit() and b[-1].isdigit():
        first, last = int(a[-1]), int(b[-1])
        if first <= last and last - first <= _MAX_RANGE:
            prefix = ".".join(a[:-1])
            return [f"{prefix}.{n}" if prefix else str(n) for n in range(first, last + 1)]
    return [low, high]


def _expand_ranges(covers_text: str) -> list[str]:
    """Every `§` reference in order, a `§A-B` range expanded to the sections it spans."""
    ranges = {m.start(): m for m in _SECTION_RANGE.finditer(covers_text)}
    sections: list[str] = []
    skip_until = -1
    for match in _SECTION_REF.finditer(covers_text):
        if match.start() < skip_until:
            continue
        span = ranges.get(match.start())
        if span is not None:
            sections.extend(
                _expand_range(_clean_section(span.group(1)), _clean_section(span.group(2)))
            )
            skip_until = span.end()
            continue
        section = _clean_section(match.group(1))
        if section:
            sections.append(section)
    return sections


def _covers(held: str, wanted: str) -> bool:
    if not held or not wanted:
        return False
    return held == wanted or held.startswith(wanted + ".") or wanted.startswith(held + ".")


def _title_tokens(title: str) -> list[str]:
    tokens: list[str] = []
    for span in _BACKTICKED.findall(title):
        if len(span) >= _MIN_UNIT_LEN and span not in tokens:
            tokens.append(span)
    outside = _BACKTICKED.sub(" ", title)
    for word in re.findall(r"[A-Za-z0-9_]+", outside):
        if len(word) >= 5 and word not in tokens:
            tokens.append(word)
    return tokens


def split_carried(text: str) -> tuple[str, str | None]:
    """`(synthesized, carried)`: the text split at its first line equal to `CARRY_HEADING`."""
    head, found, tail = text.partition(f"\n{CARRY_HEADING}\n")
    if not found:
        return text, None
    return head, tail


# ---------------------------------------------------------------------------------------------
# The data
# ---------------------------------------------------------------------------------------------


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
    topic_present: bool = False

    @property
    def scoring_anchors(self) -> list[Anchor]:
        return [a for a in self.anchors if a.distinctive]

    @property
    def carry(self) -> float | None:
        scoring = self.scoring_anchors
        if not scoring:
            return None
        return sum(1 for a in scoring if a.found) / len(scoring)

    @property
    def delivered(self) -> float | None:
        scoring = self.scoring_anchors
        if not scoring:
            return None
        return sum(1 for a in scoring if a.found or a.carried) / len(scoring)

    @property
    def verdict(self) -> str:
        if not self.anchors:
            return "PROSE"
        scoring = self.scoring_anchors
        if not scoring:
            return "SHARED"
        if not self.milestones:
            return "UNROUTED"
        found = sum(1 for a in scoring if a.found)
        if found == len(scoring):
            return "CARRIED"
        if found or self.topic_present:
            return "PARTIAL"
        return "DARK"


@dataclass
class CoverageMap:
    globals: list[str]
    per_milestone: dict[int, list[str]]
    offset: int = 0
    titles: dict[int, str] = field(default_factory=dict)

    def route(self, section: str) -> list[int]:
        files = sorted({ordinal - self.offset for ordinal in self.per_milestone})
        if any(_covers(held, section) for held in self.globals):
            return files
        return [
            ordinal - self.offset
            for ordinal in sorted(self.per_milestone)
            if any(_covers(held, section) for held in self.per_milestone[ordinal])
        ]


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
        if not scored:
            return None
        return sum(p.carry for p in scored) / len(scored)

    @property
    def mean_delivered(self) -> float | None:
        scored = self.scored
        if not scored:
            return None
        return sum(p.delivered for p in scored) / len(scored)

    @property
    def weak(self) -> list[Prescription]:
        weak = [p for p in self.scored if p.carry <= self.weak_threshold]
        return sorted(weak, key=lambda p: (p.carry, p.lineno))

    @property
    def has_findings(self) -> bool:
        return bool(self.weak or any(p.verdict == "UNROUTED" for p in self.prescriptions))


# ---------------------------------------------------------------------------------------------
# Harvesting a tagged line's values
# ---------------------------------------------------------------------------------------------


def _symbols(text: str) -> list[str]:
    found: list[str] = []
    for match in _IDENT_CANDIDATE.finditer(text):
        candidate = match.group(0).strip(".")
        if len(candidate) >= _MIN_UNIT_LEN and _CODE_SYMBOL.fullmatch(candidate):
            found.append(candidate)
    return found


def _span_units(span: str) -> list[str]:
    span = _FSTRING_PREFIX.sub("", span)
    units: list[str] = []
    for match in _QUOTED.finditer(span):
        content = match.group(1) if match.group(1) is not None else match.group(2)
        for fragment in _INTERPOLATION.split(content):
            if len(_normalize(fragment)) >= _MIN_PROSE_UNIT_LEN:
                units.append(_normalize(fragment))
        for body in _INTERPOLATION.findall(content):
            units.extend(_symbols(body[1:-1]))
    units.extend(_symbols(_QUOTED.sub(" ", span)))
    return units


def harvest_anchors(line: str) -> list[str]:
    """The values one line requires: message fragments and code symbols, distinct, in order."""
    cut = _ANNOTATION_CUT.search(line)
    body = line[: cut.start()] if cut else line
    units: list[str] = []
    for span in _BACKTICKED.findall(body):
        for unit in _span_units(span):
            if unit not in units:
                units.append(unit)
    return units


def _preceding_block(lines: list[str], index: int) -> list[str]:
    """The lines above `index` up to a blank line, a heading or a prior tagged line."""
    block: list[str] = []
    for j in range(index - 1, -1, -1):
        line = lines[j]
        if not line.strip() or line.lstrip().startswith("#") or _TAG_RE.search(line):
            break
        block.append(line)
    block.reverse()
    return block


def collect_prescriptions(contract_text: str) -> list[Prescription]:
    lines = contract_text.split("\n")
    prescriptions: list[Prescription] = []
    section = ""
    for index, line in enumerate(lines):
        heading = _HEADING.match(line)
        if heading:
            section = heading.group(1).rstrip(".")
        tags = [m.group(1) for m in _TAG_RE.finditer(line)]
        if not tags:
            continue
        units = harvest_anchors(line)
        if not units:
            for earlier in _preceding_block(lines, index):
                for unit in harvest_anchors(earlier):
                    if unit not in units:
                        units.append(unit)
        for tag in tags:
            prescriptions.append(
                Prescription(
                    tag=tag,
                    section=section,
                    lineno=index + 1,
                    anchors=[Anchor(text=unit) for unit in units],
                    milestones=[],
                )
            )
    return prescriptions


# ---------------------------------------------------------------------------------------------
# Routing: the golden's coverage map and its offset
# ---------------------------------------------------------------------------------------------


def parse_coverage_map(golden_text: str) -> CoverageMap:
    masked = _mask_code(golden_text)
    global_match = _GLOBAL_SECTIONS.search(masked)
    globals_ = _expand_ranges(global_match.group(1)) if global_match else []
    per_milestone: dict[int, list[str]] = {}
    titles: dict[int, str] = {}
    for original, masked_line in zip(golden_text.split("\n"), masked.split("\n")):
        entry = _PLAN_ENTRY.match(masked_line)
        if entry is None:
            continue
        ordinal = int(entry.group(1))
        if ordinal in per_milestone:
            continue
        rest_start = entry.start(2)
        rest_masked = masked_line[rest_start:]
        rest_original = original[rest_start:]
        covers_at = rest_masked.find("(Covers")
        title_text = rest_original if covers_at < 0 else rest_original[:covers_at]
        titles[ordinal] = title_text.strip(" \t-–—:*.")
        covers = _COVERS.search(rest_masked)
        per_milestone[ordinal] = _expand_ranges(covers.group(1)) if covers else []
    if not per_milestone:
        raise ValueError("golden has no plan entry")
    return CoverageMap(globals=globals_, per_milestone=per_milestone, offset=0, titles=titles)


def resolve_offset(cmap: CoverageMap, milestones: dict[int, str]) -> int:
    """The offset (ordinal minus file) at which the golden's titles best match the files."""
    ordinals = sorted(cmap.per_milestone)
    if not ordinals:
        raise ValueError("cannot align golden ordinals: the golden has no plan entry")
    texts = {n: split_carried(text)[0] for n, text in milestones.items()}
    token_map = {o: _title_tokens(cmap.titles.get(o, "")) for o in ordinals}
    candidates = {0} | {ordinals[0] - n for n in texts}
    best: tuple[int, int, int, int] | None = None
    for offset in candidates:
        matched = tokens_present = routable = 0
        for ordinal in ordinals:
            text = texts.get(ordinal - offset)
            if text is None:
                continue
            routable += 1
            present = sum(1 for token in token_map[ordinal] if token in text)
            if present:
                matched += 1
                tokens_present += present
        score = (matched, tokens_present, routable, offset)
        if best is None or score > best:
            best = score
    assert best is not None
    matched, _, routable, offset = best
    if routable == 0:
        raise ValueError(
            "cannot align golden ordinals to the milestone files: none maps to a file"
        )
    if any(token_map.values()) and matched < max(1, routable // 2):
        raise ValueError(
            f"cannot align golden ordinals to the milestone files: only {matched} of "
            f"{routable} routable titles match"
        )
    return offset


# ---------------------------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------------------------


def build_report(
    *, stem: str, contract_text: str, golden_text: str, milestones: dict[int, str]
) -> AnchorReport:
    synthesized: dict[int, str] = {}
    carried: dict[int, str] = {}
    for number, text in milestones.items():
        head, tail = split_carried(text)
        synthesized[number] = _normalize(head)
        if tail is not None:
            carried[number] = _normalize(tail)

    cmap = parse_coverage_map(golden_text)
    cmap.offset = resolve_offset(cmap, {n: split_carried(t)[0] for n, t in milestones.items()})
    lowered = {n: text.lower() for n, text in synthesized.items()}

    prescriptions = collect_prescriptions(contract_text)
    lines_of: dict[str, set[int]] = {}
    for p in prescriptions:
        for anchor in p.anchors:
            lines_of.setdefault(anchor.text, set()).add(p.lineno)

    for p in prescriptions:
        p.milestones = [n for n in cmap.route(p.section) if n in synthesized]
        for anchor in p.anchors:
            anchor.distinctive = len(lines_of[anchor.text]) <= _MAX_SHARING
            needle = _normalize(anchor.text)
            anchor.found = any(needle in synthesized[n] for n in p.milestones)
            anchor.carried = not anchor.found and any(
                needle in carried[n] for n in p.milestones if n in carried
            )
        leaf = p.tag.rsplit("/", 1)[-1]
        words = [w.lower() for w in re.split(r"[._\-]", leaf) if len(w) >= _MIN_UNIT_LEN]
        p.topic_present = bool(words) and any(
            all(word in lowered[n] for word in words) for n in p.milestones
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
    directives = Path(directives_dir)
    contract = directives / f"{stem}.contract.md"
    golden = directives / f"{stem}.golden.md"
    for sidecar in (contract, golden):
        if not sidecar.is_file():
            raise FileNotFoundError(f"missing sidecar: {sidecar}")
    milestones: dict[int, str] = {}
    directory = Path(milestones_dir)
    if directory.is_dir():
        for path in sorted(directory.iterdir()):
            match = _MILESTONE_FILE.match(path.name)
            if match and path.is_file():
                milestones[int(match.group(1))] = path.read_text(encoding="utf-8")
    if not milestones:
        raise FileNotFoundError(f"no MILESTONE_<n>.md files in {directory}")
    return build_report(
        stem=stem,
        contract_text=contract.read_text(encoding="utf-8"),
        golden_text=golden.read_text(encoding="utf-8"),
        milestones=milestones,
    )


# ---------------------------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------------------------


def record_path(framework_root: Path, build: str, stem: str) -> Path:
    return Path(framework_root) / ".ai" / "reports" / "anchors" / build / f"{stem}.json"


def write_record(report: AnchorReport, path: Path, build: str) -> None:
    with_carried = report.carried_files > 0
    weak = []
    for p in report.weak:
        entry: dict = {
            "tag": p.tag,
            "carry": p.carry,
            "milestones": list(p.milestones),
            "missing": [a.text for a in p.scoring_anchors if not a.found],
        }
        if with_carried:
            entry["in_carried"] = [a.text for a in p.anchors if a.carried]
        weak.append(entry)
    record: dict = {
        "build": build,
        "directive": report.stem,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "milestone_count": report.milestone_count,
        "counts": {v: sum(1 for p in report.prescriptions if p.verdict == v) for v in VERDICTS},
        "mean_carry": report.mean_carry,
        "findings": report.has_findings,
        "weak": weak,
        "unrouted": [p.tag for p in report.prescriptions if p.verdict == "UNROUTED"],
    }
    if with_carried:
        record["carried_files"] = report.carried_files
        record["delivered_carry"] = report.mean_delivered
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
