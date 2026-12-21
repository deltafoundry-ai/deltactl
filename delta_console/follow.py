"""`deltactl follow`: a $0, read-only live view of a build's `.claude/` event logs.

It merges the foreman lifecycle log `{thread}.jsonl` (flat `event_type` / `milestone_index` /
`status` / `duration_seconds` records) with the cumulative `claude_code_events.jsonl` (`type`
records that carry no milestone field). A CLI event belongs to a milestone only by the timestamp
window it falls in. Nothing here writes to disk, imports factory code or asks a question.
"""

import asyncio
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Console
from rich.markup import escape

_CLI_EVENTS = "claude_code_events.jsonl"


@dataclass
class MilestoneWindow:
    index: int
    start: datetime
    end: datetime | None
    status: str
    duration_s: float | None = None


@dataclass
class FollowEvent:
    kind: str
    milestone: int | None
    label: str
    ts: datetime
    phase: int | None = None
    is_error: bool = False


@dataclass
class MilestoneRollup:
    index: int
    status: str
    duration_s: float | None
    tool_calls: int
    errors: int
    phases: int


# ---- sources and parsing -----------------------------------------------------------------------


def resolve_event_sources(project_dir: Path, thread: str | None = None) -> tuple[Path, Path]:
    """`(cli_events_path, lifecycle_path)`; FileNotFoundError when `.claude/` or the log is absent."""
    claude_dir = Path(project_dir) / ".claude"
    if not claude_dir.is_dir():
        raise FileNotFoundError(f"no .claude/ directory under {project_dir}")
    cli_events = claude_dir / _CLI_EVENTS
    if thread is not None:
        lifecycle = claude_dir / f"{thread}.jsonl"
        if not lifecycle.is_file():
            raise FileNotFoundError(f"no lifecycle log {thread}.jsonl under {claude_dir}")
        return cli_events, lifecycle
    candidates = [p for p in claude_dir.glob("*.jsonl") if p.name != _CLI_EVENTS and p.is_file()]
    if not candidates:
        raise FileNotFoundError(f"no lifecycle log (*.jsonl besides {_CLI_EVENTS}) under {claude_dir}")
    newest = max(candidates, key=lambda p: (p.stat().st_mtime, p.name))
    return cli_events, newest


def _read_jsonl(path: Path) -> list[dict]:
    """Every well-formed JSON object line of `path`; blank and malformed lines are skipped."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    records: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _parse_ts(value) -> datetime | None:
    """An aware datetime from a record's `timestamp`; None when absent or unreadable."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, tz=timezone.utc)
        parsed = datetime.fromisoformat(str(value).strip())
    except (ValueError, OverflowError, OSError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _index_of(record: dict) -> int | None:
    """The flat `milestone_index` of a lifecycle record; a nested `payload` is never read."""
    value = record.get("milestone_index")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _duration_of(record: dict) -> float | None:
    value = record.get("duration_seconds")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _lifecycle_records(lifecycle: list[dict]) -> list[tuple[datetime, dict]]:
    """Timestamped START/END records with a flat index, in ascending timestamp order."""
    found = []
    for record in lifecycle:
        if record.get("event_type") not in ("MILESTONE_START", "MILESTONE_END"):
            continue
        ts = _parse_ts(record.get("timestamp"))
        if ts is None or _index_of(record) is None:
            continue
        found.append((ts, record))
    found.sort(key=lambda pair: pair[0])
    return found


def _cli_records(cli_events: list[dict]) -> list[tuple[datetime, dict]]:
    found = []
    for record in cli_events:
        ts = _parse_ts(record.get("timestamp"))
        if ts is None:
            continue
        found.append((ts, record))
    found.sort(key=lambda pair: pair[0])
    return found


# ---- windows and attribution -------------------------------------------------------------------


def milestone_windows(lifecycle: list[dict]) -> list[MilestoneWindow]:
    last_start: dict[int, datetime] = {}
    still_open: set[int] = set()
    windows: list[MilestoneWindow] = []
    for ts, record in _lifecycle_records(lifecycle):
        index = _index_of(record)
        if record["event_type"] == "MILESTONE_START":
            last_start[index] = ts
            still_open.add(index)
            continue
        if index not in last_start:
            continue
        status = record.get("status")
        windows.append(
            MilestoneWindow(
                index=index,
                start=last_start[index],
                end=ts,
                status=status if isinstance(status, str) else "",
                duration_s=_duration_of(record),
            )
        )
        still_open.discard(index)
    for index in still_open:
        windows.append(MilestoneWindow(index=index, start=last_start[index], end=None, status=""))
    windows.sort(key=lambda w: (w.start, w.end is None, w.end or w.start))
    return windows


def _window_position(ts: datetime, windows: list[MilestoneWindow]) -> int | None:
    for position, window in enumerate(windows):
        if ts >= window.start and (window.end is None or ts <= window.end):
            return position
    return None


def attribute_milestone(ts: datetime, windows: list[MilestoneWindow]) -> int | None:
    position = _window_position(ts, windows)
    return None if position is None else windows[position].index


def _classify_cli(
    cli_events: list[dict], windows: list[MilestoneWindow]
) -> list[tuple[datetime, dict, int | None, int | None]]:
    """`(ts, record, window position, phase)` per timestamped CLI record, in timestamp order."""
    prompts_seen: Counter[int] = Counter()
    rows = []
    for ts, record in _cli_records(cli_events):
        position = _window_position(ts, windows)
        phase = None
        if record.get("type") == "user_prompt_submit" and position is not None:
            prompts_seen[position] += 1
            phase = min(prompts_seen[position], 3)
        rows.append((ts, record, position, phase))
    return rows


# ---- feed and rollup ---------------------------------------------------------------------------


def build_feed(
    lifecycle: list[dict], cli_events: list[dict], *, from_start: bool = False
) -> list[FollowEvent]:
    windows = milestone_windows(lifecycle)
    records = _lifecycle_records(lifecycle)
    events: list[FollowEvent] = []
    for ts, record in records:
        kind = "milestone_start" if record["event_type"] == "MILESTONE_START" else "milestone_end"
        status = record.get("status")
        events.append(
            FollowEvent(
                kind=kind,
                milestone=_index_of(record),
                label=status if isinstance(status, str) else "",
                ts=ts,
            )
        )
    for ts, record, position, phase in _classify_cli(cli_events, windows):
        milestone = None if position is None else windows[position].index
        kind = record.get("type")
        name = record.get("tool_name")
        name = name if isinstance(name, str) else ""
        if kind == "tool_use":
            events.append(FollowEvent(kind="tool", milestone=milestone, label=name, ts=ts))
        elif kind == "tool_result":
            if record.get("is_error") is True:
                events.append(
                    FollowEvent(
                        kind="tool", milestone=milestone, label=name or "tool_result", ts=ts, is_error=True
                    )
                )
        elif kind == "user_prompt_submit":
            events.append(FollowEvent(kind="prompt", milestone=milestone, label="", ts=ts, phase=phase))
        elif kind == "stop":
            events.append(FollowEvent(kind="stop", milestone=milestone, label="", ts=ts))
    events.sort(key=lambda event: event.ts)
    if not from_start:
        starts = [ts for ts, record in records if record["event_type"] == "MILESTONE_START"]
        if starts:
            first = min(starts)
            events = [event for event in events if event.ts >= first]
    return events


def build_rollup(lifecycle: list[dict], cli_events: list[dict]) -> list[MilestoneRollup]:
    windows = milestone_windows(lifecycle)
    tools = Counter()
    errors = Counter()
    phases = Counter()
    for _ts, record, position, _phase in _classify_cli(cli_events, windows):
        if position is None:
            continue
        kind = record.get("type")
        if kind == "tool_use":
            tools[position] += 1
        elif kind == "tool_result" and record.get("is_error") is True:
            errors[position] += 1
        elif kind == "user_prompt_submit":
            phases[position] += 1
    return [
        MilestoneRollup(
            index=window.index,
            status=window.status,
            duration_s=window.duration_s,
            tool_calls=tools[position],
            errors=errors[position],
            phases=phases[position],
        )
        for position, window in enumerate(windows)
    ]


# ---- rendering ---------------------------------------------------------------------------------


def _clock(ts: datetime) -> str:
    return ts.astimezone().strftime("%H:%M:%S")


def render_feed(events: list[FollowEvent], console) -> None:
    for event in events:
        milestone = "M-" if event.milestone is None else f"M{event.milestone}"
        label = escape(event.label)
        head = f"{_clock(event.ts)} {milestone}"
        if event.kind == "milestone_start":
            line = f"{head} [bold]start[/bold] {label}"
        elif event.kind == "milestone_end":
            line = f"{head} [bold]end[/bold] {label}"
        elif event.kind == "tool":
            line = f"{head} [red]error[/red] {label}" if event.is_error else f"{head} tool {label}"
        elif event.kind == "prompt":
            phase = "-" if event.phase is None else str(event.phase)
            line = f"{head} prompt phase {phase}"
        elif event.kind == "stop":
            line = f"{head} stop"
        else:
            line = f"{head} {escape(event.kind)} {label}"
        console.print(line.rstrip())


def render_rollup(rollups: list[MilestoneRollup], console) -> None:
    console.print("[bold]rollup[/bold]")
    for row in rollups:
        status = escape(row.status) if row.status else "open"
        duration = "-" if row.duration_s is None else f"{row.duration_s:g}s"
        console.print(
            f"M{row.index} {status} {duration} tools {row.tool_calls} "
            f"errors {row.errors} phases {row.phases}"
        )


# ---- the loop ----------------------------------------------------------------------------------


def _event_key(event: FollowEvent) -> tuple:
    """Identity of a feed event that survives a later record moving it to another window."""
    return (event.kind, event.ts, event.label, event.is_error)


async def follow(
    project_dir: Path,
    *,
    thread: str | None = None,
    poll_s: float = 1.0,
    once: bool = False,
    from_start: bool = False,
    console=None,
    sleep=asyncio.sleep,
) -> int:
    cli_path, lifecycle_path = resolve_event_sources(project_dir, thread)
    if console is None:
        console = Console(emoji=False, highlight=False)

    def read() -> tuple[list[dict], list[dict]]:
        return _read_jsonl(lifecycle_path), _read_jsonl(cli_path)

    lifecycle, cli_events = read()
    feed = build_feed(lifecycle, cli_events, from_start=from_start)
    render_feed(feed, console)
    if once:
        render_rollup(build_rollup(lifecycle, cli_events), console)
        return 0

    printed = Counter(_event_key(event) for event in feed)
    try:
        while True:
            await sleep(poll_s)
            # Yield once so a cancellation raised by SIGINT lands even when `sleep` never suspends.
            await asyncio.sleep(0)
            lifecycle, cli_events = read()
            seen: Counter = Counter()
            fresh = []
            for event in build_feed(lifecycle, cli_events, from_start=from_start):
                key = _event_key(event)
                seen[key] += 1
                if seen[key] > printed[key]:
                    fresh.append(event)
            for event in fresh:
                printed[_event_key(event)] += 1
            render_feed(fresh, console)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    lifecycle, cli_events = read()
    render_rollup(build_rollup(lifecycle, cli_events), console)
    return 0
