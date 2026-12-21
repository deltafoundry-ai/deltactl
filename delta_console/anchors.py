"""Prescription carry: did each tagged contract prescription reach the milestones that cover it?

The unit is the value a prescription requires (a signature, a message, a symbol), never its tag.
Everything here is text matching over the contract, the golden plan and the milestones: standard
library only, nothing billable, and no `delta_console` import.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

_MIN_UNIT_LEN: int = 4
_MIN_PROSE_UNIT_LEN: int = 12
_MIN_TITLE_WORD_LEN: int = 5
_MAX_SHARING: int = 1
_WEAK_CARRY: float = 0.5
CARRY_HEADING: str = "## Carried from the directive"
VERDICTS: tuple[str, ...] = ("CARRIED", "PARTIAL", "DARK", "SHARED", "PROSE", "UNROUTED")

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
# Split in two so that no contract quoting this source mints a tag.
_TAG_RE = re.compile(r"@" r"produces:\s*([A-Za-z][^\s`]*)")
_GLOBAL_SECTIONS = re.compile(r"\*\*Global sections:\*\*\s*(.+)")
_PLAN_ENTRY = re.compile(r"^\s*\d+\.\s+\*\*M(\d+)\b(.*)$")
_SECTION_REF = re.compile(r"§\s*([\d.]+)")
_COVERS = re.compile(r"Covers Contract\s+([^)]*)")
_SECTION_RANGE = re.compile(r"§\s*(\d[\d.]*)\s*[-–—]\s*§?\s*(\d[\d.]*)")

_HEADING = re.compile(r"^#+\s")
_NUMBERED_HEADING = re.compile(r"^#+\s+(\d[\d.]*)")
_FENCE = re.compile(r"^\s*`{3,}")
_INLINE_CODE = re.compile(r"(`+)([^`]*)\1")
_MILESTONE_FILE = re.compile(r"MILESTONE_(\d+)\.md")


# ---- data ------------------------------------------------------------------------------------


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
        # PROSE and SHARED come before UNROUTED: with nothing to score, no coverage is no finding.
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
    """The golden plan's coverage. Ordinal `o` routes to milestone file `o - offset`."""

    globals: list[str]
    per_milestone: dict[int, list[str]]
    offset: int
    titles: dict[int, str]

    def route(self, section: str) -> list[int]:
        """The milestone file numbers covering `section`; a global section routes to every entry."""
        if any(_covers(held, section) for held in self.globals):
            ordinals = list(self.per_milestone)
        else:
            ordinals = [
                ordinal
                for ordinal, sections in self.per_milestone.items()
                if any(_covers(held, section) for held in sections)
            ]
        return sorted(ordinal - self.offset for ordinal in ordinals)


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
        return sorted(
            (p for p in self.scored if p.carry <= self.weak_threshold),
            key=lambda p: (p.carry, p.lineno),
        )

    @property
    def unrouted(self) -> list[Prescription]:
        return [p for p in self.prescriptions if p.verdict == "UNROUTED"]

    @property
    def counts(self) -> dict[str, int]:
        """Prescriptions per verdict; every verdict is a key, zeros included."""
        counts = dict.fromkeys(VERDICTS, 0)
        for prescription in self.prescriptions:
            counts[prescription.verdict] += 1
        return counts

    @property
    def has_findings(self) -> bool:
        return bool(self.unrouted or self.weak)


# ---- extraction ------------------------------------------------------------------------------


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _span_anchors(span: str) -> list[str]:
    """One backticked span's anchors, in the order they appear in it."""
    hits: list[tuple[int, str]] = []
    code = span  # the span with its quoted strings blanked, offsets kept
    interpolations: list[tuple[int, str]] = []

    def fragment(start: int, text: str) -> None:
        normalized = _normalize(text)
        if len(normalized) >= _MIN_PROSE_UNIT_LEN:
            hits.append((start, normalized))

    for quoted in _QUOTED.finditer(span):
        group = 1 if quoted.group(1) is not None else 2
        content, start = quoted.group(group), quoted.start(group)
        position = 0
        for interpolation in _INTERPOLATION.finditer(content):
            fragment(start + position, content[position : interpolation.start()])
            interpolations.append((start + interpolation.start(), interpolation.group(0)))
            position = interpolation.end()
        fragment(start + position, content[position:])
        code = code[: quoted.start()] + " " * len(quoted.group(0)) + code[quoted.end() :]

    for base, source in [(0, code), *interpolations]:
        for candidate in _IDENT_CANDIDATE.finditer(source):
            symbol = candidate.group(0).strip(".")
            if len(symbol) >= _MIN_UNIT_LEN and _CODE_SYMBOL.fullmatch(symbol):
                hits.append((base + candidate.start(), symbol))

    return [text for _, text in sorted(hits, key=lambda hit: hit[0])]


def harvest_anchors(line: str) -> list[str]:
    """The distinct values a line's backticked spans require, up to its first annotation."""
    cut = _ANNOTATION_CUT.search(line)
    body = line[: cut.start()] if cut else line
    found: list[str] = []
    for span in re.findall(r"`([^`]+)`", body):
        found.extend(_span_anchors(_FSTRING_PREFIX.sub("", span)))
    return list(dict.fromkeys(found))


def _preceding_block(lines: list[str], index: int) -> list[str]:
    """The lines directly above `lines[index]`, up to a blank line, heading or tagged line."""
    block: list[str] = []
    for line in reversed(lines[:index]):
        if not line.strip() or _HEADING.match(line) or _TAG_RE.search(line):
            break
        block.append(line)
    return block[::-1]


def collect_prescriptions(contract_text: str) -> list[Prescription]:
    """One prescription per tag; a line with no anchor of its own takes the block above it."""
    lines = contract_text.splitlines()
    section = ""
    prescriptions: list[Prescription] = []
    for index, line in enumerate(lines):
        heading = _NUMBERED_HEADING.match(line)
        if heading:
            section = heading.group(1).rstrip(".")
        tags = _TAG_RE.findall(line)
        if not tags:
            continue
        texts = harvest_anchors(line)
        if not texts:
            block = _preceding_block(lines, index)
            texts = list(dict.fromkeys(text for above in block for text in harvest_anchors(above)))
        for tag in tags:
            prescriptions.append(
                Prescription(
                    tag=tag,
                    section=section,
                    lineno=index + 1,
                    anchors=[Anchor(text) for text in texts],
                    milestones=[],
                )
            )
    return prescriptions


# ---- the coverage map ------------------------------------------------------------------------


def _blank(match: re.Match) -> str:
    return re.sub(r"[^\n]", " ", match.group(0))


def _mask_code(text: str) -> str:
    """Fenced blocks and inline code spans as spaces, so offsets and line breaks stay put.

    Inline spans are paired within one line: paired over the whole text, one span wrapped or left
    open would invert every pairing after it and hide later plan entries.
    """
    lines = text.split("\n")
    fenced = False
    for index, line in enumerate(lines):
        if _FENCE.match(line):
            fenced = not fenced
            lines[index] = " " * len(line)
        elif fenced:
            lines[index] = " " * len(line)
        else:
            lines[index] = _INLINE_CODE.sub(_blank, line)
    return "\n".join(lines)


def _refs(text: str) -> list[str]:
    return [ref.rstrip(".") for ref in _SECTION_REF.findall(text) if ref.rstrip(".")]


def _expand_ranges(covers_text: str) -> list[str]:
    """Every section a coverage text names, a range within one parent spelled out."""
    sections: list[str] = []
    position = 0
    for match in _SECTION_RANGE.finditer(covers_text):
        sections.extend(_refs(covers_text[position : match.start()]))
        low, high = match.group(1).rstrip("."), match.group(2).rstrip(".")
        low_parent, _, low_last = low.rpartition(".")
        high_parent, _, high_last = high.rpartition(".")
        if (
            low_parent == high_parent
            and low_last.isdigit()
            and high_last.isdigit()
            and int(low_last) <= int(high_last)
        ):
            prefix = f"{low_parent}." if low_parent else ""
            sections.extend(f"{prefix}{n}" for n in range(int(low_last), int(high_last) + 1))
        else:
            sections.extend((low, high))
        position = match.end()
    sections.extend(_refs(covers_text[position:]))
    return sections


def _covers(held: str, wanted: str) -> bool:
    """Either section holds the other, by whole components: `4.1` covers `4.1.2`, never `4.10`."""
    return held == wanted or held.startswith(wanted + ".") or wanted.startswith(held + ".")


def parse_coverage_map(golden_text: str) -> CoverageMap:
    """The plan's global sections and, per entry, its sections and title. The offset is left 0."""
    global_sections: list[str] | None = None
    per_milestone: dict[int, list[str]] = {}
    titles: dict[int, str] = {}
    for raw, masked in zip(golden_text.split("\n"), _mask_code(golden_text).split("\n")):
        found = _GLOBAL_SECTIONS.search(masked)
        if found and global_sections is None:
            global_sections = _expand_ranges(found.group(1))
        entry = _PLAN_ENTRY.match(masked)
        if not entry:
            continue
        ordinal = int(entry.group(1))
        covers = _COVERS.search(masked)
        per_milestone[ordinal] = _expand_ranges(covers.group(1)) if covers else []
        end = masked.find("(Covers", entry.start(2))
        title = raw[entry.start(2) : end if end >= 0 else len(raw)]
        titles[ordinal] = title.strip().lstrip("-–—:").strip()
    if not per_milestone:
        raise ValueError("no plan entries (`N. **M<n> ...`) in the golden plan")
    return CoverageMap(
        globals=global_sections or [], per_milestone=per_milestone, offset=0, titles=titles
    )


def _title_tokens(title: str) -> list[str]:
    spans = [span for span in re.findall(r"`([^`]+)`", title) if len(span) >= _MIN_UNIT_LEN]
    words = [
        word
        for word in re.findall(r"[A-Za-z0-9_]+", re.sub(r"`[^`]+`", " ", title))
        if len(word) >= _MIN_TITLE_WORD_LEN
    ]
    return list(dict.fromkeys(spans + words))


def resolve_offset(cmap: CoverageMap, milestones: dict[int, str]) -> int:
    """The `ordinal - file` offset whose files best hold the plan titles' tokens."""
    ordinals = sorted(cmap.per_milestone)
    tokens = {ordinal: _title_tokens(cmap.titles.get(ordinal, "")) for ordinal in ordinals}
    best: tuple[int, int, int, int] | None = None
    for offset in {0} | {ordinals[0] - number for number in milestones}:
        routable = [o for o in ordinals if o - offset in milestones]
        present = [sum(token in milestones[o - offset] for token in tokens[o]) for o in routable]
        key = (sum(count > 0 for count in present), sum(present), len(routable), offset)
        if best is None or key > best:
            best = key
    matched, _, routable_count, offset = best
    if not routable_count or (any(tokens.values()) and matched < max(1, routable_count // 2)):
        raise ValueError(
            f"cannot align golden ordinals {ordinals} with milestone files {sorted(milestones)}"
        )
    return offset


# ---- grading ---------------------------------------------------------------------------------


def split_carried(text: str) -> tuple[str, str | None]:
    """`(synthesized, carried)`; `carried` is None without a `CARRY_HEADING` line."""
    head, separator, tail = text.partition(f"\n{CARRY_HEADING}\n")
    return head, tail if separator else None


def record_path(framework_root: Path | str, build: str, stem: str) -> Path:
    return Path(framework_root) / ".ai" / "reports" / "anchors" / build / f"{stem}.json"


def _topic_present(tag: str, texts: list[str]) -> bool:
    """True when one text holds every long enough word of the tag's leaf, in any case."""
    leaf = tag.rsplit("/", 1)[-1]
    words = [word.lower() for word in re.split(r"[._\-]", leaf) if len(word) >= _MIN_UNIT_LEN]
    return bool(words) and any(all(word in text.lower() for word in words) for text in texts)


def build_report(
    *, stem: str, contract_text: str, golden_text: str, milestones: dict[int, str]
) -> AnchorReport:
    """Grade the synthesized part of each milestone; the carried sections only mark `carried`."""
    split = {number: split_carried(text) for number, text in milestones.items()}
    synthesized = {number: head for number, (head, _) in split.items()}
    carried = {number: tail for number, (_, tail) in split.items() if tail is not None}

    cmap = parse_coverage_map(golden_text)
    cmap.offset = resolve_offset(cmap, synthesized)

    prescriptions = collect_prescriptions(contract_text)
    # Sharing is counted by tagged line: two tags on one line share its anchors freely.
    tagged_lines: dict[str, set[int]] = {}
    for prescription in prescriptions:
        for anchor in prescription.anchors:
            tagged_lines.setdefault(anchor.text, set()).add(prescription.lineno)

    normalized = {number: _normalize(text) for number, text in synthesized.items()}
    normalized_carried = {number: _normalize(text) for number, text in carried.items()}
    for prescription in prescriptions:
        files = [n for n in cmap.route(prescription.section) if n in synthesized]
        prescription.milestones = files
        prescription.topic_present = _topic_present(
            prescription.tag, [synthesized[n] for n in files]
        )
        for anchor in prescription.anchors:
            anchor.distinctive = len(tagged_lines[anchor.text]) <= _MAX_SHARING
            anchor.found = any(anchor.text in normalized[n] for n in files)
            anchor.carried = not anchor.found and any(
                anchor.text in normalized_carried.get(n, "") for n in files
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
    sidecars = [Path(directives_dir) / f"{stem}.{kind}.md" for kind in ("contract", "golden")]
    for sidecar in sidecars:
        if not sidecar.is_file():
            raise FileNotFoundError(f"missing sidecar: {sidecar}")
    milestones = {
        int(match.group(1)): path.read_text(encoding="utf-8")
        for path in Path(milestones_dir).glob("MILESTONE_*.md")
        if (match := _MILESTONE_FILE.fullmatch(path.name))
    }
    if not milestones:
        raise FileNotFoundError(f"missing sidecar: no MILESTONE_<n>.md in {milestones_dir}")
    contract_text, golden_text = (sidecar.read_text(encoding="utf-8") for sidecar in sidecars)
    return build_report(
        stem=stem, contract_text=contract_text, golden_text=golden_text, milestones=milestones
    )


def write_record(report: AnchorReport, path: Path | str, build: str) -> None:
    """The JSON record of one directive's grade for one build."""
    carried = report.carried_files > 0
    weak = []
    for prescription in report.weak:
        missing = [anchor for anchor in prescription.scoring_anchors if not anchor.found]
        entry = {
            "tag": prescription.tag,
            "carry": prescription.carry,
            "milestones": prescription.milestones,
            "missing": [anchor.text for anchor in missing],
        }
        if carried:
            entry["in_carried"] = [anchor.text for anchor in missing if anchor.carried]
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
        "unrouted": [prescription.tag for prescription in report.unrouted],
    }
    if carried:
        record["carried_files"] = report.carried_files
        record["delivered_carry"] = report.mean_delivered
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
