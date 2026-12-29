"""The scope check: the least a scoped build must rebuild.

It replays the planning engine's slice of each contract, at the source's newest `Plan-Source` and
in the source's working tree. It reads the source and never writes there.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path

from delta_console.build_records import satellite_root
from delta_console.layout import DIRECTIVES_DIR, fenced_block, read_contracts
from delta_console.seed import SeedRecord, _git_text, seed_record

_PLAN_SOURCE_FORMAT = "%x1e%(trailers:key=Plan-Source,valueonly)"
_FENCE_RE = re.compile(r"^\s*`{3,}")
_CODE_SPAN_RE = re.compile(r"(`+)([^`]*)\1")
_HEADING_RE = re.compile(r"^(#{2,4})\s+(\d+(?:\.\d+)*)")
_GLOBALS_RE = re.compile(r"^\*\*Global sections:\*\*\s*(.+)$")
_BULLET_RE = re.compile(r"^(\d+)\.\s")
_COVERS_RE = re.compile(r"\(Covers Contract\s+([^)]+)\)")
_CARRY_RE = re.compile(r"^[ \t]*\*Carry:\*[ \t]*(.+?)[ \t]*$")
_CARRY_HEAD_RE = re.compile(r"^§(\d+(?:\.\d+)*)")
_ID_RE = re.compile(r"§?(\d+(?:\.\d+)*)")
# A range is a dash with nothing but blanks around it: a hyphenated word between two ids is none.
_RANGE_DASH_RE = re.compile(r"\s*[-–—]\s*")


@dataclass
class ScopeResult:
    seed: SeedRecord
    plan_source: str | None
    changed: list[str]
    consumers: list[str]
    minimal: list[str]
    gates_rerun: list[str]


def plan_base(source: Path, seed_source: str) -> str | None:
    """The `Plan-Source` of the newest commit reachable from `seed_source` that carries one."""
    log = _git_text(source, "log", f"--format={_PLAN_SOURCE_FORMAT}", seed_source)
    values = (line.strip() for line in log.replace("\x1e", "\n").split("\n"))
    return next((value for value in values if value), None)


# --- The slice -----------------------------------------------------------------------------------


def mask_code(text: str) -> str:
    """`text` with its code blanked: the same length, offsets and newlines."""
    masked, fenced = [], False
    for line in text.split("\n"):
        if _FENCE_RE.match(line):
            fenced = not fenced
            masked.append(" " * len(line))
        elif fenced:
            masked.append(" " * len(line))
        else:
            masked.append(_CODE_SPAN_RE.sub(lambda span: " " * len(span[0]), line))
    return "\n".join(masked)


def _section_ids(payload: str) -> list[str]:
    """Every section id a coverage payload holds, its ranges expanded."""
    ids: list[str] = []
    for part in re.split(r"[+,]", payload):
        previous = None
        for match in _ID_RE.finditer(part):
            section = match[1]
            if previous and _RANGE_DASH_RE.fullmatch(part, previous.end(), match.start()):
                start = ids[-1]
                if "." in start and "." not in section:  # `§4.2–5` ends at 4.5
                    section = f"{start.rpartition('.')[0]}.{section}"
                head, dot, first = start.rpartition(".")
                end_head, _, last = section.rpartition(".")
                if head == end_head:
                    ids += [f"{head}{dot}{n}" for n in range(int(first) + 1, int(last))]
            ids.append(section)
            previous = match
    return ids


def _covered_sections(golden_text: str) -> set[str]:
    """The ids a golden routes: its global sections, and its bullets' markers and carry lines."""
    lines = golden_text.split("\n")
    masked = mask_code(golden_text).split("\n")
    covered: set[str] = set()
    for line in masked:
        found = _GLOBALS_RE.match(line)
        if found:
            covered.update(_section_ids(found[1]))
            break

    in_bullet = False  # a bullet runs to the next one, the last to the end of the file
    for line, shown in zip(lines, masked):
        in_bullet = in_bullet or bool(_BULLET_RE.match(shown))
        if not in_bullet:
            continue
        for marker in _COVERS_RE.finditer(shown):
            covered.update(_section_ids(marker[1]))
        carry = _CARRY_RE.match(line)  # unmasked
        for reference in carry[1].split(";") if carry else []:
            head = _CARRY_HEAD_RE.match(reference.strip())
            if head:
                covered.add(head[1])
    return covered


def _headings(contract_text: str) -> list[tuple[str, int, int]]:
    """`(id, level, offset)` of each numbered heading outside code; no other heading ends a span."""
    headings, offset = [], 0
    for line in mask_code(contract_text).split("\n"):
        found = _HEADING_RE.match(line)
        if found:
            headings.append((found[2], len(found[1]), offset))
        offset += len(line) + 1
    return headings


def _bounds(
    headings: list[tuple[str, int, int]], section: str, length: int, *, intro: bool = False
) -> tuple[int, int] | None:
    """Where section `section` starts and ends; with `intro`, only up to the next heading."""
    for index, (number, level, start) in enumerate(headings):
        if number == section:
            end = next(
                (at for _, other, at in headings[index + 1 :] if intro or other <= level), length
            )
            return start, end
    return None


def section_span(contract_text: str, section: str) -> str | None:
    """The text of section `section`, its subsections included; None with no such heading."""
    bounds = _bounds(_headings(contract_text), section, len(contract_text))
    return None if bounds is None else contract_text[bounds[0] : bounds[1]]


def routed_text(contract_text: str, golden_text: str) -> str:
    """What the planner reads of a directive: the golden and the contract sections it routes."""
    headings = _headings(contract_text)
    length = len(contract_text)
    spans = []
    for section in _covered_sections(golden_text):
        full = _bounds(headings, section, length)
        if full is None:
            continue
        spans.append(full)
        parts = section.split(".")
        for depth in range(1, len(parts)):
            intro = _bounds(headings, ".".join(parts[:depth]), length, intro=True)
            if intro is not None:
                spans.append(intro)

    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:  # spans that only touch stay apart
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    joined = "\n\n".join(contract_text[start:end] for start, end in merged)
    return f"{golden_text}\x1e{joined}"


# --- What a contract consumes --------------------------------------------------------------------


def consumed_tags(contract_text: str) -> list[tuple[str, str | None]]:
    """The `(producer, tag)` of each §8.2 line, the tag None when untagged; `[]` with no §8.2."""
    block = fenced_block(contract_text, "8.2")
    consumed: list[tuple[str, str | None]] = []
    for number, line in enumerate(block or [], 1):
        if not line.strip():
            continue
        words = line.partition("  #")[2].split()
        if not words:
            raise ValueError(f"§8.2 line {number} names no producer: {line!r}")
        tag = words[1] if len(words) > 1 else None
        consumed.append((words[0], None if tag == "untagged" else tag))
    return consumed


def tag_section(contract_text: str, tag: str) -> str | None:
    """The section that declares `tag`, or None."""
    declaration = "`@" + "produces: " + tag + "`"
    offset = 0
    for line in contract_text.split("\n"):
        if declaration in line:
            above = [number for number, _, at in _headings(contract_text) if at <= offset]
            return above[-1] if above else None
        offset += len(line) + 1
    return None


# --- The check -----------------------------------------------------------------------------------


def _current_golden(source: Path, stem: str) -> str:
    path = source / DIRECTIVES_DIR / f"{stem}.golden.md"
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _golden_at(source: Path, commit: str, stem: str) -> str:
    name = f"{DIRECTIVES_DIR}/{stem}.golden.md"
    if not _git_text(source, "ls-tree", "--name-only", commit, "--", name):
        return ""
    return _git_text(source, "show", f"{commit}:{name}")


def _reaches_change(tag: str | None, before: str, now: str) -> bool:
    """Whether what `tag` names differs between two texts of a changed producer's contract."""
    if tag is None:
        return True
    then, today = tag_section(before, tag), tag_section(now, tag)
    if then is None or today is None:
        return True
    return section_span(before, then) != section_span(now, today)


def scope_check(build_dir: Path, planned: list[str]) -> ScopeResult | None:
    """Check a seeded build's scope against what changed; None for a build that was not seeded."""
    seed = seed_record(build_dir)
    if seed is None:
        return None
    source = satellite_root(build_dir)
    if source is None:
        raise RuntimeError(
            f"{build_dir} has a seed commit but no .ai/source_root: its checkout is unknown"
        )

    base = plan_base(source, seed.source)
    contracts = read_contracts(source, None)
    old = {} if base is None else read_contracts(source, base)

    changed = sorted(
        stem
        for stem, text in contracts.items()
        if stem not in old
        or routed_text(text, _current_golden(source, stem))
        != routed_text(old[stem], _golden_at(source, base, stem))
    )
    consumers = sorted(
        stem
        for stem, text in contracts.items()
        if stem not in changed
        and any(
            producer in changed
            and _reaches_change(tag, old.get(producer, ""), contracts[producer])
            for producer, tag in consumed_tags(text)
        )
    )
    minimal = sorted(set(changed) | set(consumers))
    gates_rerun = sorted(
        stem
        for stem, text in contracts.items()
        if section_span(text, "7.2") != section_span(old.get(stem, ""), "7.2")
    )

    if set(planned) != set(seed.scope):
        raise ValueError(
            f"the build was seeded for {', '.join(seed.scope)} (Seed-Scope) but plan names "
            f"{', '.join(planned)}: plan exactly the seeded directives"
        )
    if set(minimal) - set(seed.scope):
        raise ValueError(
            f"the seeded scope {','.join(seed.scope)} is smaller than the minimal scope "
            f"{','.join(minimal)}: changed since {base[:12] if base else 'the first promotion'}: "
            f"{', '.join(changed) if changed else 'none'}; consumers of a changed item: "
            f"{', '.join(consumers) if consumers else 'none'}; seed a new build with --scope "
            f"{','.join(sorted(set(seed.scope) | set(minimal)))}"
        )
    return ScopeResult(
        seed=seed,
        plan_source=base,
        changed=changed,
        consumers=consumers,
        minimal=minimal,
        gates_rerun=gates_rerun,
    )


def write_scope(build_dir: Path, result: ScopeResult) -> Path:
    """Record the scope check in the build's `.ai/SCOPE.json`."""
    path = build_dir / ".ai" / "SCOPE.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "seed_source": result.seed.source,
        "plan_source": result.plan_source or None,
        "seed_scope": sorted(result.seed.scope),
        "changed": sorted(result.changed),
        "consumers": sorted(result.consumers),
        "minimal": sorted(result.minimal),
        "gates_rerun": sorted(result.gates_rerun),
    }
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return path
