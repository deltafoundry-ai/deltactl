"""The scope check: which directives a scoped build must rebuild.

A directive is *changed* when what the planning engine would hand its planner (its golden and the
contract sections the golden routes) differs from the last promotion's. A directive that consumes
a changed directive's tagged item whose section moved is a *consumer*. The seeded scope must
hold both. This module reads files and runs `git` in the source checkout, and writes nothing there.
"""

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from delta_console.build_records import satellite_root
from delta_console.layout import fenced_block, read_contracts
from delta_console.seed import SeedRecord, seed_record

_GIT_TIMEOUT = 30
_DIRECTIVES_DIR = ".ai/_directives"
_FENCE_LINE_RE = re.compile(r"^\s*`{3,}")
_INLINE_CODE_RE = re.compile(r"(`+)([^`]*)\1")
_HEADING_RE = re.compile(r"^(#{2,4})\s+(\d+(?:\.\d+)*)")
_GLOBAL_RE = re.compile(r"^\*\*Global sections:\*\*\s*(.+)$")
_BULLET_RE = re.compile(r"^(\d+)\.\s")
_COVERS_RE = re.compile(r"\(Covers Contract\s+([^)]+)\)")
_CARRY_RE = re.compile(r"^[ \t]*\*Carry:\*[ \t]*(.+?)[ \t]*$")
_CARRY_HEAD_RE = re.compile(r"^§(\d+(?:\.\d+)*)")
_SECTION_ID_RE = re.compile(r"§?(\d+(?:\.\d+)*)")
_DASH_RE = re.compile(r"[-–—]")


def _git(source: Path, args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=source,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )


def plan_base(source: Path, seed_source: str) -> str | None:
    result = _git(
        source, ["log", "--format=%x1e%(trailers:key=Plan-Source,valueonly)", seed_source]
    )
    if result.returncode != 0:
        reason = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"git log {seed_source} failed in {source}: {reason}")
    for record in result.stdout.split("\x1e"):
        for line in record.splitlines():
            if line.strip():
                return line.strip()
    return None


# ---------------------------------------------------------------------------------------------
# Reading a contract's sections
# ---------------------------------------------------------------------------------------------


def _lines(text: str) -> list[str]:
    """Lines split on `\\n` only, each keeping its newline."""
    return re.findall(r"[^\n]*\n|[^\n]+", text)


def _blank(text: str) -> str:
    return re.sub(r"[^\n\r]", " ", text)


def _fenced_flags(lines: list[str]) -> list[bool]:
    flags: list[bool] = []
    in_fence = False
    for line in lines:
        if _FENCE_LINE_RE.match(line):
            in_fence = not in_fence
            flags.append(True)
        else:
            flags.append(in_fence)
    return flags


def mask_code(text: str) -> str:
    lines = _lines(text)
    masked: list[str] = []
    for line, fenced in zip(lines, _fenced_flags(lines)):
        if fenced:
            masked.append(_blank(line))
        else:
            masked.append(_INLINE_CODE_RE.sub(lambda match: " " * len(match.group(0)), line))
    return "".join(masked)


def _headings(masked_lines: list[str]) -> list[tuple[int, int, str]]:
    """`(line index, level, section id)` for each numbered heading, in order."""
    found = []
    for index, line in enumerate(masked_lines):
        match = _HEADING_RE.match(line)
        if match:
            found.append((index, len(match.group(1)), match.group(2)))
    return found


def _span_lines(headings: list[tuple[int, int, str]], total: int, section: str) -> tuple[int, int] | None:
    for position, (index, level, found) in enumerate(headings):
        if found != section:
            continue
        end = total
        for later_index, later_level, _ in headings[position + 1 :]:
            if later_level <= level:
                end = later_index
                break
        return index, end
    return None


def _intro_lines(headings: list[tuple[int, int, str]], total: int, section: str) -> tuple[int, int] | None:
    for position, (index, _, found) in enumerate(headings):
        if found == section:
            end = headings[position + 1][0] if position + 1 < len(headings) else total
            return index, end
    return None


def section_span(contract_text: str, section: str) -> str | None:
    lines = _lines(contract_text)
    span = _span_lines(_headings(_lines(mask_code(contract_text))), len(lines), section)
    if span is None:
        return None
    return "".join(lines[span[0] : span[1]])


# ---------------------------------------------------------------------------------------------
# The slicer, replayed
# ---------------------------------------------------------------------------------------------


def _expand_range(start: str, end: str) -> list[str]:
    first = start.split(".")
    last = end.split(".")
    if len(last) == 1 and len(first) > 1:
        last = first[:-1] + last
    ends = [".".join(first), ".".join(last)]
    if len(first) == len(last) and first[:-1] == last[:-1]:
        low, high = int(first[-1]), int(last[-1])
        if low <= high:
            prefix = first[:-1]
            return [".".join(prefix + [str(n)]) for n in range(low, high + 1)]
    return ends


def _expand_spec(spec: str) -> list[str]:
    sections: list[str] = []
    for token in re.split(r"[+,]", spec):
        ends = [_SECTION_ID_RE.findall(part) for part in _DASH_RE.split(token, maxsplit=1)]
        if len(ends) == 2 and all(ends):
            low, high = ends
            sections += [*low[:-1], *_expand_range(low[-1], high[0]), *high[1:]]
        else:
            sections += [section for part in ends for section in part]
    return sections


def _targets(golden_text: str) -> list[str]:
    lines = _lines(golden_text)
    flags = _fenced_flags(lines)
    masked = _lines(mask_code(golden_text))

    targets: list[str] = []
    for line in masked:
        match = _GLOBAL_RE.match(line.rstrip("\r\n"))
        if match:
            targets.extend(_expand_spec(match.group(1)))
            break

    in_bullet = False
    for index, line in enumerate(masked):
        if _BULLET_RE.match(line):
            in_bullet = True
        if not in_bullet:
            continue
        for covers in _COVERS_RE.finditer(line):
            targets.extend(_expand_spec(covers.group(1)))
        if not flags[index]:
            carry = _CARRY_RE.match(lines[index].rstrip("\r\n"))
            if carry:
                for part in carry.group(1).split(";"):
                    head = _CARRY_HEAD_RE.match(part.strip())
                    if head:
                        targets.append(head.group(1))
    return targets


def routed_text(contract_text: str, golden_text: str) -> str:
    contract_lines = _lines(contract_text)
    headings = _headings(_lines(mask_code(contract_text)))
    total = len(contract_lines)

    targets = _targets(golden_text)
    spans: list[tuple[int, int]] = []
    for section in dict.fromkeys(targets):
        span = _span_lines(headings, total, section)
        if span is None:
            continue
        spans.append(span)
        parts = section.split(".")
        for depth in range(1, len(parts)):
            ancestor = ".".join(parts[:depth])
            if ancestor in targets:
                continue
            intro = _intro_lines(headings, total, ancestor)
            if intro is not None:
                spans.append(intro)

    merged: list[list[int]] = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    joined = "\n\n".join("".join(contract_lines[start:end]) for start, end in merged)
    return f"{golden_text}\x1e{joined}"


# ---------------------------------------------------------------------------------------------
# Consumed tags
# ---------------------------------------------------------------------------------------------


def consumed_tags(contract_text: str) -> list[tuple[str, str | None]]:
    block = fenced_block(contract_text, "8.2")
    if block is None:
        return []
    found: list[tuple[str, str | None]] = []
    for number, line in enumerate(block, start=1):
        if not line.strip():
            continue
        _, marker, comment = line.partition("  #")
        tokens = comment.split()
        if not marker or not tokens:
            raise ValueError(f"§8.2 line {number} names no producer: {line!r}")
        tag = tokens[1] if len(tokens) > 1 else None
        found.append((tokens[0], None if tag in (None, "untagged") else tag))
    return found


def tag_section(contract_text: str, tag: str) -> str | None:
    declaration = "`@" "produces: " + tag + "`"
    lines = _lines(contract_text)
    at = next((index for index, line in enumerate(lines) if declaration in line), None)
    if at is None:
        return None
    nearest = None
    for index, _, section in _headings(_lines(mask_code(contract_text))):
        if index > at:
            break
        nearest = section
    return nearest


# ---------------------------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------------------------


@dataclass
class ScopeResult:
    seed: SeedRecord
    plan_source: str | None
    changed: list[str]
    consumers: list[str]
    minimal: list[str]
    gates_rerun: list[str]


def _working_goldens(source: Path, stems: list[str]) -> dict[str, str]:
    goldens: dict[str, str] = {}
    for stem in stems:
        path = source / _DIRECTIVES_DIR / f"{stem}.golden.md"
        goldens[stem] = path.read_text(encoding="utf-8") if path.is_file() else ""
    return goldens


def _base_goldens(source: Path, base: str, stems: list[str]) -> dict[str, str]:
    goldens: dict[str, str] = {}
    for stem in stems:
        shown = _git(source, ["show", f"{base}:{_DIRECTIVES_DIR}/{stem}.golden.md"])
        goldens[stem] = shown.stdout if shown.returncode == 0 else ""
    return goldens


def scope_check(build_dir: Path, planned: list[str]) -> ScopeResult | None:
    seed = seed_record(build_dir)
    if seed is None:
        return None
    source = satellite_root(build_dir)
    if source is None:
        raise RuntimeError(
            f"{build_dir} has a seed commit but no .ai/source_root: its checkout is unknown"
        )

    base = plan_base(source, seed.source)
    now_contracts = read_contracts(source, None)
    now_goldens = _working_goldens(source, sorted(now_contracts))
    if base is not None:
        base_contracts = read_contracts(source, base)
        base_goldens = _base_goldens(source, base, sorted(base_contracts))
    else:
        base_contracts, base_goldens = {}, {}

    changed = sorted(
        stem
        for stem, text in now_contracts.items()
        if stem not in base_contracts
        or routed_text(text, now_goldens[stem])
        != routed_text(base_contracts[stem], base_goldens.get(stem, ""))
    )

    consumers: list[str] = []
    for stem in sorted(now_contracts):
        if stem in changed:
            continue
        for producer, tag in consumed_tags(now_contracts[stem]):
            if producer not in changed:
                continue
            if tag is None or _tag_moved(now_contracts[producer], base_contracts.get(producer), tag):
                consumers.append(stem)
                break

    minimal = sorted(set(changed) | set(consumers))
    gates_rerun = sorted(
        stem
        for stem, text in now_contracts.items()
        if section_span(text, "7.2") != section_span(base_contracts.get(stem, ""), "7.2")
    )

    if set(planned) != set(seed.scope):
        raise ValueError(
            f"the build was seeded for {', '.join(seed.scope)} (Seed-Scope) but plan names "
            f"{', '.join(planned)}: plan exactly the seeded directives"
        )
    if set(minimal) - set(seed.scope):
        base_str = base[:12] if base else "the first promotion"
        changed_str = ", ".join(changed) if changed else "none"
        consumers_str = ", ".join(consumers) if consumers else "none"
        union_str = ",".join(sorted(set(seed.scope) | set(minimal)))
        raise ValueError(
            f"the seeded scope {','.join(seed.scope)} is smaller than the minimal scope "
            f"{','.join(minimal)}: changed since {base_str}: {changed_str}; consumers of a "
            f"changed item: {consumers_str}; seed a new build with --scope {union_str}"
        )
    return ScopeResult(
        seed=seed,
        plan_source=base,
        changed=changed,
        consumers=consumers,
        minimal=minimal,
        gates_rerun=gates_rerun,
    )


def _tag_moved(now_text: str, base_text: str | None, tag: str) -> bool:
    """True when a tag names no section at either end, or its section's text differs."""
    if base_text is None:
        return True
    now_section = tag_section(now_text, tag)
    base_section = tag_section(base_text, tag)
    if now_section is None or base_section is None:
        return True
    return section_span(now_text, now_section) != section_span(base_text, base_section)


def write_scope(build_dir: Path, result: ScopeResult) -> Path:
    payload = {
        "seed_source": result.seed.source,
        "plan_source": result.plan_source,
        "seed_scope": sorted(result.seed.scope),
        "changed": sorted(result.changed),
        "consumers": sorted(result.consumers),
        "minimal": sorted(result.minimal),
        "gates_rerun": sorted(result.gates_rerun),
    }
    path = Path(build_dir) / ".ai" / "SCOPE.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path
