"""`follow`: a $0, read-only live view of a build's two on-disk event streams.

The foreman writes a lifecycle log `.claude/<thread>.jsonl` (`MILESTONE_START` / `MILESTONE_END`,
flat payload) and the hooks append the cumulative `.claude/claude_code_events.jsonl` (no
`milestone_index`). This module merges them by timestamp, attributes each CLI event to a milestone
window, and renders a feed and a rollup. It reads files only: nothing here writes, prompts or bills.
"""

import asyncio
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Console
from rich.markup import escape
from rich.table import Table

_CLI_EVENTS_NAME = "claude_code_events.jsonl"
_PHASE_NAMES = {1: "Implement", 2: "Finalize", 3: "Architecture"}


@dataclass
class MilestoneWindow:
    index: int
    start: datetime
    end: datetime | None
    status: str
    duration_s: float | None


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


# ---------------------------------------------------------------------------------------------
# Source resolution and ingestion
# ---------------------------------------------------------------------------------------------


def resolve_event_sources(project_dir: Path, thread: str | None = None) -> tuple[Path, Path]:
    """`(cli_events_path, lifecycle_path)`; `FileNotFoundError` when either cannot be found."""
    claude_dir = Path(project_dir) / ".claude"
    if not claude_dir.is_dir():
        raise FileNotFoundError(f"no .claude/ directory under {project_dir}")
    cli_path = claude_dir / _CLI_EVENTS_NAME
    if thread is not None:
        lifecycle = claude_dir / f"{thread}.jsonl"
        if not lifecycle.is_file():
            raise FileNotFoundError(f"no lifecycle log {thread}.jsonl under {claude_dir}")
        return cli_path, lifecycle
    candidates = [
        path
        for path in claude_dir.glob("*.jsonl")
        if path.is_file() and path.name != _CLI_EVENTS_NAME
    ]
    if not candidates:
        raise FileNotFoundError(f"no lifecycle log (*.jsonl) under {claude_dir}")
    newest = max(candidates, key=lambda path: (path.stat().st_mtime, path.name))
    return cli_path, newest


def _read_jsonl(path: Path) -> list[dict]:
    """Every parseable JSON object line; blank and malformed lines are skipped."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, NotADirectoryError):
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
    if not isinstance(value, str) or not value:
        return None
    try:
        ts = datetime.fromisoformat(value)
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts


def _index_of(record: dict) -> int | None:
    value = record.get("milestone_index")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _lifecycle_records(lifecycle: list[dict]) -> list[tuple[datetime, str, int, dict]]:
    """Flat, timestamped START/END records as `(ts, event_type, index, record)`, by time."""
    found: list[tuple[datetime, str, int, dict]] = []
    for record in lifecycle:
        event_type = record.get("event_type")
        if event_type not in ("MILESTONE_START", "MILESTONE_END"):
            continue
        ts = _parse_ts(record.get("timestamp"))
        index = _index_of(record)
        if ts is None or index is None:
            continue
        found.append((ts, event_type, index, record))
    found.sort(key=lambda item: item[0])
    return found


# ---------------------------------------------------------------------------------------------
# Windows and attribution
# ---------------------------------------------------------------------------------------------


def milestone_windows(lifecycle: list[dict]) -> list[MilestoneWindow]:
    """One window per START/END pairing; a retry's second END is a window of its own."""
    windows: list[MilestoneWindow] = []
    open_windows: dict[int, MilestoneWindow] = {}
    last_start: dict[int, datetime] = {}
    for ts, event_type, index, record in _lifecycle_records(lifecycle):
        if event_type == "MILESTONE_START":
            window = MilestoneWindow(index=index, start=ts, end=None, status="", duration_s=None)
            windows.append(window)
            open_windows[index] = window
            last_start[index] = ts
            continue
        raw_duration = record.get("duration_seconds")
        duration = float(raw_duration) if raw_duration is not None else None
        status = str(record.get("status", ""))
        window = open_windows.pop(index, None)
        if window is not None:
            window.end = ts
            window.status = status
            window.duration_s = duration
        elif index in last_start:
            windows.append(
                MilestoneWindow(
                    index=index,
                    start=last_start[index],
                    end=ts,
                    status=status,
                    duration_s=duration,
                )
            )
    return windows


def _window_position(ts: datetime, windows: list[MilestoneWindow]) -> int | None:
    for position, window in enumerate(windows):
        if window.start <= ts and (window.end is None or ts <= window.end):
            return position
    return None


def attribute_milestone(ts: datetime, windows: list[MilestoneWindow]) -> int | None:
    """The index of the FIRST window whose `[start, end]` contains `ts`, else `None`."""
    position = _window_position(ts, windows)
    return None if position is None else windows[position].index


_CLI_TYPES = ("tool_use", "tool_result", "user_prompt_submit", "stop")


def _cli_records(cli_events: list[dict]) -> list[tuple[datetime, dict]]:
    """Timestamped CLI records of a known type, ordered by timestamp."""
    found = []
    for record in cli_events:
        if record.get("type") not in _CLI_TYPES:
            continue
        ts = _parse_ts(record.get("timestamp"))
        if ts is None:
            continue
        found.append((ts, record))
    found.sort(key=lambda item: item[0])
    return found


def _attribute_all(
    records: list[tuple[datetime, dict]], windows: list[MilestoneWindow]
) -> list[tuple[int | None, int | None]]:
    """Per record: `(window position, phase)`; phase is set for a prompt inside a window."""
    seen: Counter[int] = Counter()
    result: list[tuple[int | None, int | None]] = []
    for ts, record in records:
        position = _window_position(ts, windows)
        phase = None
        if position is not None and record.get("type") == "user_prompt_submit":
            seen[position] += 1
            phase = min(seen[position], 3)
        result.append((position, phase))
    return result


# ---------------------------------------------------------------------------------------------
# Feed and rollup
# ---------------------------------------------------------------------------------------------


def build_feed(
    lifecycle: list[dict], cli_events: list[dict], *, from_start: bool = False
) -> list[FollowEvent]:
    """Both streams merged and sorted by time, each CLI event attributed by its timestamp."""
    windows = milestone_windows(lifecycle)
    life = _lifecycle_records(lifecycle)
    events: list[FollowEvent] = []
    for ts, event_type, index, record in life:
        if event_type == "MILESTONE_START":
            events.append(FollowEvent(kind="milestone_start", milestone=index, label="", ts=ts))
        else:
            events.append(
                FollowEvent(
                    kind="milestone_end",
                    milestone=index,
                    label=str(record.get("status", "")),
                    ts=ts,
                )
            )
    records = _cli_records(cli_events)
    for (ts, record), (position, phase) in zip(records, _attribute_all(records, windows)):
        milestone = None if position is None else windows[position].index
        kind = record["type"]
        tool_name = str(record.get("tool_name", ""))
        if kind == "tool_use":
            events.append(FollowEvent(kind="tool", milestone=milestone, label=tool_name, ts=ts))
        elif kind == "tool_result":
            if record.get("is_error") is True:
                events.append(
                    FollowEvent(
                        kind="tool", milestone=milestone, label=tool_name, ts=ts, is_error=True
                    )
                )
        elif kind == "user_prompt_submit":
            events.append(
                FollowEvent(kind="prompt", milestone=milestone, label="", ts=ts, phase=phase)
            )
        else:
            events.append(FollowEvent(kind="stop", milestone=milestone, label="", ts=ts))
    events.sort(key=lambda event: event.ts)
    starts = [ts for ts, event_type, _, _ in life if event_type == "MILESTONE_START"]
    if starts and not from_start:
        first = min(starts)
        events = [event for event in events if event.ts >= first]
    return events


def build_rollup(lifecycle: list[dict], cli_events: list[dict]) -> list[MilestoneRollup]:
    """One row per window: its tool calls, tool errors and prompts."""
    windows = milestone_windows(lifecycle)
    tool_calls = [0] * len(windows)
    errors = [0] * len(windows)
    phases = [0] * len(windows)
    records = _cli_records(cli_events)
    for (_, record), (position, _) in zip(records, _attribute_all(records, windows)):
        if position is None:
            continue
        kind = record["type"]
        if kind == "tool_use":
            tool_calls[position] += 1
        elif kind == "tool_result" and record.get("is_error") is True:
            errors[position] += 1
        elif kind == "user_prompt_submit":
            phases[position] += 1
    return [
        MilestoneRollup(
            index=window.index,
            status=window.status,
            duration_s=window.duration_s,
            tool_calls=tool_calls[position],
            errors=errors[position],
            phases=phases[position],
        )
        for position, window in enumerate(windows)
    ]


# ---------------------------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------------------------


def _describe(event: FollowEvent) -> str:
    if event.kind == "milestone_start":
        return "milestone started"
    if event.kind == "milestone_end":
        return f"milestone ended: {escape(event.label)}"
    if event.kind == "tool":
        if event.is_error:
            return f"tool error: {escape(event.label)}"
        return f"tool: {escape(event.label)}"
    if event.kind == "prompt":
        if event.phase is None:
            return "prompt"
        return f"prompt: phase {event.phase} {_PHASE_NAMES.get(event.phase, '')}".rstrip()
    return "stop"


def render_feed(events: list[FollowEvent], console) -> None:
    """One line per event: local `HH:MM:SS`, the milestone, then what happened."""
    for event in events:
        clock = event.ts.astimezone().strftime("%H:%M:%S")
        milestone = "M-" if event.milestone is None else f"M{event.milestone}"
        console.print(f"{clock} {milestone} {_describe(event)}", highlight=False)


def render_rollup(rollups: list[MilestoneRollup], console) -> None:
    table = Table(title="milestone rollup")
    table.add_column("milestone")
    table.add_column("status")
    table.add_column("duration (s)")
    table.add_column("tool calls")
    table.add_column("errors")
    table.add_column("phases")
    for row in rollups:
        duration = "-" if row.duration_s is None else f"{row.duration_s:.1f}"
        table.add_row(
            str(row.index),
            escape(row.status),
            duration,
            str(row.tool_calls),
            str(row.errors),
            str(row.phases),
        )
    console.print(table)


def _event_key(event: FollowEvent) -> tuple:
    """An event's identity across polls: not its milestone, which a later record can move."""
    return (event.kind, event.label, event.ts, event.is_error)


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
    """Render the feed and rollup once, or tail the logs until interrupted. Always `0`."""
    cli_path, lifecycle_path = resolve_event_sources(Path(project_dir), thread)
    if console is None:
        console = Console()

    def snapshot() -> tuple[list[dict], list[dict]]:
        return _read_jsonl(lifecycle_path), _read_jsonl(cli_path)

    if once:
        lifecycle, cli_events = snapshot()
        render_feed(build_feed(lifecycle, cli_events, from_start=from_start), console)
        render_rollup(build_rollup(lifecycle, cli_events), console)
        return 0

    rendered: Counter = Counter()
    try:
        while True:
            lifecycle, cli_events = snapshot()
            fresh: list[FollowEvent] = []
            tick: Counter = Counter()
            for event in build_feed(lifecycle, cli_events, from_start=from_start):
                key = _event_key(event)
                tick[key] += 1
                if tick[key] > rendered[key]:
                    fresh.append(event)
            for key, count in tick.items():
                rendered[key] = max(rendered[key], count)
            render_feed(fresh, console)
            await sleep(poll_s)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    lifecycle, cli_events = snapshot()
    render_rollup(build_rollup(lifecycle, cli_events), console)
    return 0
