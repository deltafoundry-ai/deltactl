"""The scope check: which directives a scoped build must rebuild, replayed from the factory's router.

Every subprocess here is `git`, a child process: no factory Python is imported. Nothing is written
into the source checkout.
"""

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from delta_console.build_records import satellite_root
from delta_console.layout import fenced_block, read_contracts
from delta_console.seed import SeedRecord, seed_record

_GIT_TIMEOUT_S = 30
_FENCE_RE = re.compile(r"^\s*`{3,}")
_INLINE_CODE_RE = re.compile(r"(`+)([^`]*)\1")
_GLOBAL_RE = re.compile(r"^\*\*Global sections:\*\*\s*(.+)$", re.MULTILINE)
_BULLET_RE = re.compile(r"^(\d+)\.\s")
_COVERS_RE = re.compile(r"\(Covers Contract\s+([^)]+)\)")
_CARRY_RE = re.compile(r"^[ \t]*\*Carry:\*[ \t]*(.+?)[ \t]*$")
_CARRY_HEAD_RE = re.compile(r"^§(\d+(?:\.\d+)*)")
_SECTION_ID_RE = re.compile(r"§?(\d+(?:\.\d+)*)")
_NUMBERED_HEADING_RE = re.compile(r"^(#{2,4})\s+(\d+(?:\.\d+)*)")
_ANY_HEADING_RE = re.compile(r"^(#{1,6})\s")
_RANGE_SPLIT_RE = re.compile(r"[-–—]")


@dataclass
class ScopeResult:
    seed: SeedRecord
    plan_source: str | None
    changed: list[str]
    consumers: list[str]
    minimal: list[str]
    gates_rerun: list[str]


def _git(repo: Path, args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT_S,
    )


def plan_base(source: Path, seed_source: str) -> str | None:
    result = _git(source, ["log", "--format=%x1e%(trailers:key=Plan-Source,valueonly)", seed_source])
    if result.returncode != 0:
        raise RuntimeError(f"git log {seed_source} failed in {source}: {result.stderr.strip()}")
    for record in result.stdout.split("\x1e"):
        if record.strip():
            return record.strip()
    return None


# ---- masking and routing -------------------------------------------------------------------


def _blank(text: str) -> str:
    return " " * len(text)


def mask_code(text: str) -> str:
    out: list[str] = []
    in_fence = False
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        ending = line[len(body) :]
        if _FENCE_RE.match(body):
            in_fence = not in_fence
            out.append(_blank(body) + ending)
        elif in_fence:
            out.append(_blank(body) + ending)
        else:
            out.append(_INLINE_CODE_RE.sub(lambda match: _blank(match.group(0)), body) + ending)
    return "".join(out)


def _fenced_lines(lines: list[str]) -> set[int]:
    """Indexes of the lines that are a fence delimiter or inside a fenced block."""
    found: set[int] = set()
    in_fence = False
    for index, line in enumerate(lines):
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            found.add(index)
        elif in_fence:
            found.add(index)
    return found


def _ids(payload: str) -> list[str]:
    return [match.group(1) for match in _SECTION_ID_RE.finditer(payload)]


def _expand_range(low: str, high: str) -> list[str]:
    a = low.split(".")
    b = high.split(".")
    if len(b) < len(a):
        b = a[: len(a) - len(b)] + b
    if len(a) == len(b) and a[:-1] == b[:-1] and int(a[-1]) <= int(b[-1]):
        prefix = a[:-1]
        return [".".join(prefix + [str(n)]) for n in range(int(a[-1]), int(b[-1]) + 1)]
    return [low, ".".join(b)]


def _expand(payload: str) -> list[str]:
    sections: list[str] = []
    for token in re.split(r"[+,]", payload):
        parts = _RANGE_SPLIT_RE.split(token, maxsplit=1)
        if len(parts) == 2:
            low, high = _ids(parts[0]), _ids(parts[1])
            if low and high:
                sections.extend(_expand_range(low[0], high[0]))
                continue
        sections.extend(_ids(token))
    return sections


def _headings(lines: list[str]) -> list[tuple[int, int, str | None]]:
    """`(line index, level, section id or None)` of each markdown heading outside a fence."""
    fenced = _fenced_lines(lines)
    found = []
    for index, line in enumerate(lines):
        if index in fenced:
            continue
        match = _ANY_HEADING_RE.match(line)
        if match:
            numbered = _NUMBERED_HEADING_RE.match(line)
            found.append((index, len(match.group(1)), numbered.group(2) if numbered else None))
    return found


def _span_bounds(lines: list[str], section: str) -> tuple[int, int] | None:
    headings = _headings(lines)
    for position, (index, level, ident) in enumerate(headings):
        if ident != section or not _NUMBERED_HEADING_RE.match(lines[index]):
            continue
        end = len(lines)
        for later_index, later_level, _ in headings[position + 1 :]:
            if later_level <= level:
                end = later_index
                break
        return index, end
    return None


def _intro_bounds(lines: list[str], section: str) -> tuple[int, int] | None:
    headings = _headings(lines)
    for position, (index, _, ident) in enumerate(headings):
        if ident != section or not _NUMBERED_HEADING_RE.match(lines[index]):
            continue
        end = headings[position + 1][0] if position + 1 < len(headings) else len(lines)
        return index, end
    return None


def section_span(contract_text: str, section: str) -> str | None:
    lines = contract_text.splitlines()
    bounds = _span_bounds(lines, section)
    if bounds is None:
        return None
    return "\n".join(lines[bounds[0] : bounds[1]]).rstrip()


def _slice(contract_text: str, sections: list[str]) -> str:
    lines = contract_text.splitlines()
    spans: list[tuple[int, int]] = []
    for section in dict.fromkeys(sections):
        bounds = _span_bounds(lines, section)
        if bounds is None:
            continue
        spans.append(bounds)
        parts = section.split(".")
        for size in range(1, len(parts)):
            ancestor = ".".join(parts[:size])
            if ancestor in sections:
                continue
            intro = _intro_bounds(lines, ancestor)
            if intro is not None:
                spans.append(intro)
    spans.sort()
    merged: list[list[int]] = []
    for start, end in spans:
        if merged and start < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return "\n\n".join("\n".join(lines[start:end]).rstrip() for start, end in merged)


def routed_text(contract_text: str, golden_text: str) -> str:
    masked = mask_code(golden_text)
    sections: list[str] = []
    match = _GLOBAL_RE.search(masked)
    if match:
        sections.extend(_expand(match.group(1)))

    masked_lines = masked.splitlines()
    golden_lines = golden_text.splitlines()
    starts = [index for index, line in enumerate(masked_lines) if _BULLET_RE.match(line)]
    for position, start in enumerate(starts):
        end = starts[position + 1] if position + 1 < len(starts) else len(masked_lines)
        for covers in _COVERS_RE.finditer("\n".join(masked_lines[start:end])):
            sections.extend(_expand(covers.group(1)))
        for line in golden_lines[start:end]:
            carry = _CARRY_RE.match(line)
            if carry is None:
                continue
            for reference in carry.group(1).split(";"):
                head = _CARRY_HEAD_RE.match(reference.strip())
                if head:
                    sections.append(head.group(1))
    return golden_text + "\x1e" + _slice(contract_text, sections)


# ---- consumed tags -------------------------------------------------------------------------


def consumed_tags(contract_text: str) -> list[tuple[str, str | None]]:
    block = fenced_block(contract_text, "8.2")
    if block is None:
        return []
    found: list[tuple[str, str | None]] = []
    for number, line in enumerate(block, start=1):
        if not line.strip():
            continue
        _, marker, comment = line.partition("  #")
        words = comment.split()
        if not marker or not words:
            raise ValueError(f"§8.2 line {number} names no producer: {line!r}")
        tag = words[1] if len(words) > 1 else None
        found.append((words[0], None if tag == "untagged" else tag))
    return found


def tag_section(contract_text: str, tag: str) -> str | None:
    declaration = f"`@produces: {tag}`"
    lines = contract_text.splitlines()
    fenced = _fenced_lines(lines)
    for index, line in enumerate(lines):
        if declaration not in line:
            continue
        for above in range(index, -1, -1):
            if above in fenced:
                continue
            heading = _NUMBERED_HEADING_RE.match(lines[above])
            if heading:
                return heading.group(2)
        return None
    return None


# ---- the check -----------------------------------------------------------------------------


def _current_texts(source: Path) -> tuple[dict[str, str], dict[str, str]]:
    contracts = read_contracts(source, None)
    directory = source / ".ai" / "_directives"
    goldens = {}
    for stem in contracts:
        golden = directory / f"{stem}.golden.md"
        goldens[stem] = golden.read_text(encoding="utf-8") if golden.is_file() else ""
    return contracts, goldens


def _base_texts(source: Path, base: str | None) -> tuple[dict[str, str], dict[str, str]]:
    if base is None:
        return {}, {}
    contracts = read_contracts(source, base)
    goldens = {}
    for stem in contracts:
        shown = _git(source, ["show", f"{base}:.ai/_directives/{stem}.golden.md"])
        goldens[stem] = shown.stdout if shown.returncode == 0 else ""
    return contracts, goldens


def _joined(items: list[str], sep: str = ", ") -> str:
    return sep.join(items)


def scope_check(build_dir: Path, planned: list[str]) -> ScopeResult | None:
    seed = seed_record(build_dir)
    if seed is None:
        return None
    source = satellite_root(build_dir)
    if source is None:
        raise RuntimeError(f"{build_dir} has a seed commit but no .ai/source_root: its checkout is unknown")
    base = plan_base(source, seed.source)

    now_contracts, now_goldens = _current_texts(source)
    then_contracts, then_goldens = _base_texts(source, base)

    changed = []
    for stem in sorted(now_contracts):
        if stem not in then_contracts:
            changed.append(stem)
            continue
        if routed_text(now_contracts[stem], now_goldens[stem]) != routed_text(
            then_contracts[stem], then_goldens.get(stem, "")
        ):
            changed.append(stem)

    consumers = []
    for stem in sorted(now_contracts):
        if stem in changed:
            continue
        for producer, tag in consumed_tags(now_contracts[stem]):
            if producer not in changed:
                continue
            if tag is None:
                consumers.append(stem)
                break
            now_text = now_contracts.get(producer, "")
            then_text = then_contracts.get(producer, "")
            now_id = tag_section(now_text, tag)
            then_id = tag_section(then_text, tag)
            if (
                now_id is None
                or then_id is None
                or now_id != then_id
                or section_span(now_text, now_id) != section_span(then_text, then_id)
            ):
                consumers.append(stem)
                break

    minimal = sorted(set(changed) | set(consumers))
    gates_rerun = sorted(
        stem
        for stem in now_contracts
        if section_span(now_contracts[stem], "7.2") != section_span(then_contracts.get(stem, ""), "7.2")
    )

    if set(planned) != set(seed.scope):
        raise ValueError(
            f"the build was seeded for {_joined(seed.scope)} (Seed-Scope) but plan names "
            f"{_joined(planned)}: plan exactly the seeded directives"
        )
    if set(minimal) - set(seed.scope):
        union = sorted(set(seed.scope) | set(minimal))
        raise ValueError(
            f"the seeded scope {_joined(seed.scope, ',')} is smaller than the minimal scope "
            f"{_joined(minimal, ',')}: changed since {base[:12] if base else 'the first promotion'}: "
            f"{_joined(changed) or 'none'}; consumers of a changed item: "
            f"{_joined(consumers) or 'none'}; seed a new build with --scope {_joined(union, ',')}"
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
    path = build_dir / ".ai" / "SCOPE.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "seed_source": result.seed.source,
        "plan_source": result.plan_source,
        "seed_scope": sorted(result.seed.scope),
        "changed": sorted(result.changed),
        "consumers": sorted(result.consumers),
        "minimal": sorted(result.minimal),
        "gates_rerun": sorted(result.gates_rerun),
    }
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return path
