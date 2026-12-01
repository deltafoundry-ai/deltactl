"""Scoped builds: the scope check (DeltaConsoleCore §4.9).

A seeded build may be planned only when its scope holds every directive that must be rebuilt: each
whose routed contract text (the factory's slicer, replayed here) or golden changed since the last
promotion's `Plan-Source`, and each that consumes from a changed directive a name whose tagged
section changed. `scope_check` computes that minimal scope, refuses a seeded scope that misses it,
and `write_scope` records the result as `.ai/SCOPE.json`.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from delta_console.build_records import satellite_root
from delta_console.layout import fenced_block, read_contracts
from delta_console.seed import SeedRecord, seed_record

SCOPE_RECORD = ".ai/SCOPE.json"
PLAN_SOURCE_TRAILER = "Plan-Source"

_DIRECTIVES_DIR = ".ai/_directives"
_GOLDEN_SUFFIX = ".golden.md"
_GIT_TIMEOUT = 30

_HEADING_RE = re.compile(r"^(#{2,4})\s+(\d+(?:\.\d+)*)")
_ANY_HEADING_RE = re.compile(r"^(#{1,6})\s")
_OPEN_FENCE_RE = re.compile(r"^\s*```")
_CLOSE_FENCE_RE = re.compile(r"^\s*```\s*$")
_GLOBAL_RE = re.compile(r"^\*\*Global sections:\*\*\s*(.+)$", re.MULTILINE)
_BULLET_RE = re.compile(r"^(\d+)\.\s")
_COVERS_RE = re.compile(r"\(Covers Contract\s+([^)]+)\)")
_CARRY_RE = re.compile(r"^[ \t]*\*Carry:\*[ \t]*(.+?)[ \t]*$")
_CARRY_HEAD_RE = re.compile(r"^§(\d+(?:\.\d+)*)")
_ID_RE = re.compile(r"§?(\d+(?:\.\d+)*)")
_DASHES = ("-", "–", "—")
_DASH_RE = re.compile(r"[-–—]")


@dataclass
class ScopeResult:
    """What `scope_check` found for a seeded build."""

    seed: SeedRecord
    plan_source: str | None
    changed: list[str] = field(default_factory=list)
    consumers: list[str] = field(default_factory=list)
    minimal: list[str] = field(default_factory=list)
    gates_rerun: list[str] = field(default_factory=list)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )


def _git_out(cwd: Path, *args: str) -> str:
    result = _git(cwd, *args)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: {result.stderr.strip()}")
    return result.stdout


def plan_base(source: Path, seed_source: str) -> str | None:
    """The newest `Plan-Source` trailer reachable from `seed_source` in `source`; None without one."""
    output = _git_out(
        Path(source), "log", f"--format=%x1e%(trailers:key={PLAN_SOURCE_TRAILER},valueonly)", seed_source
    )
    for record in output.split("\x1e"):
        for value in record.splitlines():
            if value.strip():
                return value.strip()
    return None


# --------------------------------------------------------------------------------------------
# Headings and spans
# --------------------------------------------------------------------------------------------


def _headings(lines: list[str]) -> list[tuple[int, int, str | None]]:
    """Each heading outside a fence as `(line index, level, numbered id or None)`."""
    found: list[tuple[int, int, str | None]] = []
    in_fence = False
    for index, line in enumerate(lines):
        if in_fence:
            if _CLOSE_FENCE_RE.match(line):
                in_fence = False
            continue
        if _OPEN_FENCE_RE.match(line):
            in_fence = True
            continue
        heading = _ANY_HEADING_RE.match(line)
        if heading is None:
            continue
        numbered = _HEADING_RE.match(line)
        found.append((index, len(heading.group(1)), numbered.group(2) if numbered else None))
    return found


def _span_bounds(lines: list[str], section: str, *, intro: bool = False) -> tuple[int, int] | None:
    """The line range of `section`: to the next heading of its level or higher, or (`intro`) any."""
    headings = _headings(lines)
    for position, (index, level, ident) in enumerate(headings):
        if ident != section:
            continue
        end = len(lines)
        for later_index, later_level, _ in headings[position + 1 :]:
            if intro or later_level <= level:
                end = later_index
                break
        return index, end
    return None


def section_span(contract_text: str, section: str) -> str | None:
    """The text of `section`'s heading through the next heading of its level or higher."""
    lines = contract_text.splitlines()
    bounds = _span_bounds(lines, section)
    if bounds is None:
        return None
    return "\n".join(lines[bounds[0] : bounds[1]])


# --------------------------------------------------------------------------------------------
# The slicer replayed
# --------------------------------------------------------------------------------------------


def _components(ident: str) -> list[str]:
    return ident.split(".")


def _expand_range(start: str, end: str) -> list[str]:
    a = _components(start)
    b = _components(end)
    if len(b) == 1 and len(a) > 1:
        b = a[:-1] + b
    if len(a) == len(b) and a[:-1] == b[:-1]:
        first, last = int(a[-1]), int(b[-1])
        if first <= last:
            return [".".join(a[:-1] + [str(n)]) for n in range(first, last + 1)]
    return [".".join(a), ".".join(b)]


def _payload_ids(payload: str) -> list[str]:
    """The section ids a `Global sections` or `Covers Contract` payload names, ranges expanded."""
    ids: list[str] = []
    for part in re.split(r"[+,]", payload):
        if any(dash in part for dash in _DASHES):
            left, right = _DASH_RE.split(part, maxsplit=1)
            start = _ID_RE.search(left)
            end = _ID_RE.search(right)
            if start is not None and end is not None:
                ids.extend(_expand_range(start.group(1), end.group(1)))
                continue
        ids.extend(match.group(1) for match in _ID_RE.finditer(part))
    return ids


def _routed_ids(golden_text: str) -> list[str]:
    ids: list[str] = []
    found = _GLOBAL_RE.search(golden_text)
    if found is not None:
        ids.extend(_payload_ids(found.group(1)))

    bullet: list[str] | None = None
    bullets: list[list[str]] = []
    for line in golden_text.splitlines():
        if _BULLET_RE.match(line):
            bullet = [line]
            bullets.append(bullet)
        elif bullet is not None:
            bullet.append(line)
    for lines in bullets:
        for payload in _COVERS_RE.findall("\n".join(lines)):
            ids.extend(_payload_ids(payload))

    for line in golden_text.splitlines():
        carry = _CARRY_RE.match(line)
        if carry is None:
            continue
        for reference in carry.group(1).split(";"):
            head = _CARRY_HEAD_RE.match(reference.strip())
            if head is not None:
                ids.append(head.group(1))
    return ids


def _ancestors(ident: str) -> list[str]:
    parts = _components(ident)
    return [".".join(parts[:n]) for n in range(1, len(parts))]


def routed_text(contract_text: str, golden_text: str) -> str:
    """The golden and the contract text the factory's slicer routes to its milestones."""
    lines = contract_text.splitlines()
    listed: list[str] = []
    for ident in _routed_ids(golden_text):
        if ident not in listed:
            listed.append(ident)

    pieces: dict[tuple[int, int], str] = {}
    for ident in listed:
        bounds = _span_bounds(lines, ident)
        if bounds is not None:
            pieces[bounds] = "\n".join(lines[bounds[0] : bounds[1]])
    for ident in listed:
        for ancestor in _ancestors(ident):
            if ancestor in listed:
                continue
            bounds = _span_bounds(lines, ancestor, intro=True)
            if bounds is not None:
                pieces[bounds] = "\n".join(lines[bounds[0] : bounds[1]])
    joined = "\n\n".join(pieces[key] for key in sorted(pieces))
    return golden_text + "\x1e" + joined


# --------------------------------------------------------------------------------------------
# Tags
# --------------------------------------------------------------------------------------------


def consumed_tags(contract_text: str) -> list[tuple[str, str | None]]:
    """The `(producer, tag)` of each §8.2 line's comment; the tag None for `untagged`."""
    try:
        block = fenced_block(contract_text, "8.2")
    except ValueError:
        return []
    if not block:
        return []
    tags: list[tuple[str, str | None]] = []
    for number, line in enumerate(block, start=1):
        if not line.strip():
            continue
        _, marker, comment = line.partition("  #")
        words = comment.split()
        if not marker or not words:
            raise ValueError(f"§8.2 line {number} names no producer: {line!r}")
        producer = words[0]
        tag = words[1].strip("`") if len(words) > 1 else None
        tags.append((producer, None if tag in (None, "untagged") else tag))
    return tags


def tag_section(contract_text: str, tag: str) -> str | None:
    """The id of the numbered heading nearest above `tag`'s `@produces:` declaration line."""
    declaration = "`@" + "produces: " + tag + "`"
    lines = contract_text.splitlines()
    numbered = [(index, ident) for index, _, ident in _headings(lines) if ident is not None]
    for index, line in enumerate(lines):
        if declaration not in line:
            continue
        above = [ident for heading_index, ident in numbered if heading_index <= index]
        return above[-1] if above else None
    return None


# --------------------------------------------------------------------------------------------
# The check
# --------------------------------------------------------------------------------------------


def _golden_now(source: Path, stem: str) -> str:
    path = source / _DIRECTIVES_DIR / f"{stem}{_GOLDEN_SUFFIX}"
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _golden_at(source: Path, commit: str, stem: str) -> str:
    result = _git(source, "show", f"{commit}:{_DIRECTIVES_DIR}/{stem}{_GOLDEN_SUFFIX}")
    return result.stdout if result.returncode == 0 else ""


def _tag_changed(producer_base: str | None, producer_now: str, tag: str | None) -> bool:
    if tag is None or producer_base is None:
        return True
    base_section = tag_section(producer_base, tag)
    now_section = tag_section(producer_now, tag)
    if base_section is None or now_section is None:
        return True
    return section_span(producer_base, base_section) != section_span(producer_now, now_section)


def _joined(stems: list[str]) -> str:
    return ", ".join(stems) or "none"


def scope_check(build_dir: Path, planned: list[str]) -> ScopeResult | None:
    """The seeded build's minimal scope; ValueError when the plan or the seed falls short of it."""
    build_dir = Path(build_dir)
    seed = seed_record(build_dir)
    if seed is None:
        return None
    source = satellite_root(build_dir)
    if source is None:
        raise RuntimeError(
            f"{build_dir} has a seed commit but no .ai/source_root: its checkout is unknown"
        )
    source = Path(source)
    base = plan_base(source, seed.source)

    contracts_now = read_contracts(source, None)
    goldens_now = {stem: _golden_now(source, stem) for stem in contracts_now}
    contracts_base: dict[str, str] = read_contracts(source, base) if base is not None else {}
    goldens_base = (
        {stem: _golden_at(source, base, stem) for stem in contracts_base} if base is not None else {}
    )

    changed: list[str] = []
    for stem in sorted(contracts_now):
        if base is None or stem not in contracts_base:
            changed.append(stem)
        elif routed_text(contracts_now[stem], goldens_now[stem]) != routed_text(
            contracts_base[stem], goldens_base[stem]
        ):
            changed.append(stem)

    consumers: list[str] = []
    for stem in sorted(contracts_now):
        if stem in changed:
            continue
        for producer, tag in consumed_tags(contracts_now[stem]):
            if producer not in changed:
                continue
            producer_now = contracts_now.get(producer, "")
            if _tag_changed(contracts_base.get(producer), producer_now, tag):
                consumers.append(stem)
                break

    minimal = sorted(set(changed) | set(consumers))
    gates_rerun = sorted(
        stem
        for stem in contracts_now
        if section_span(contracts_now[stem], "7.2")
        != section_span(contracts_base.get(stem, ""), "7.2")
    )

    if set(planned) != set(seed.scope):
        raise ValueError(
            f"the build was seeded for {', '.join(seed.scope)} (Seed-Scope) but plan names "
            f"{', '.join(planned)}: plan exactly the seeded directives"
        )
    if set(minimal) - set(seed.scope):
        base_desc = base[:12] if base is not None else "the first promotion"
        union = ",".join(sorted(set(seed.scope) | set(minimal)))
        raise ValueError(
            f"the seeded scope {','.join(seed.scope)} is smaller than the minimal scope "
            f"{','.join(minimal)}: changed since {base_desc}: {_joined(sorted(changed))}; "
            f"consumers of a changed item: {_joined(sorted(consumers))}; "
            f"seed a new build with --scope {union}"
        )
    return ScopeResult(
        seed=seed,
        plan_source=base,
        changed=sorted(changed),
        consumers=sorted(consumers),
        minimal=minimal,
        gates_rerun=gates_rerun,
    )


def write_scope(build_dir: Path, result: ScopeResult) -> Path:
    """Write `.ai/SCOPE.json`, its seven keys in order and every list sorted; return its path."""
    path = Path(build_dir) / SCOPE_RECORD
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
