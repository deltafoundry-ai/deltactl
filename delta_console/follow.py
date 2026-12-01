"""`deltactl follow`: a $0, read-only live view of a build (DeltaConsoleCore §4.4).

It merges the two files the factory already writes to a build's `.claude/`: the foreman's
lifecycle log `{thread}.jsonl` (`MILESTONE_START` / `MILESTONE_END`, payload flat beside
`event_type`) and the cumulative `claude_code_events.jsonl` (`tool_use`, `tool_result`,
`user_prompt_submit`, `stop`). A CLI event carries no milestone: it is attributed to the FIRST
milestone window whose `[start, end]` contains its timestamp. Nothing here writes to disk, spawns a
process or reaches the network.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Console
from rich.markup import escape
from rich.table import Table

CLI_EVENTS_NAME = "claude_code_events.jsonl"
_START = "MILESTONE_START"
_END = "MILESTONE_END"
_PHASE_NAMES = {1: "Implement", 2: "Finalize", 3: "Architecture"}


# --------------------------------------------------------------------------------------------
# Data models
# --------------------------------------------------------------------------------------------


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


# --------------------------------------------------------------------------------------------
# Ingestion
# --------------------------------------------------------------------------------------------


def resolve_event_sources(project_dir: Path, thread: str | None = None) -> tuple[Path, Path]:
    """`(cli_events_path, lifecycle_path)` under `project_dir/.claude`."""
    claude_dir = Path(project_dir) / ".claude"
    if not claude_dir.is_dir():
        raise FileNotFoundError(f"no .claude/ directory under {project_dir}")
    cli_events_path = claude_dir / CLI_EVENTS_NAME
    if thread is not None:
        lifecycle_path = claude_dir / f"{thread}.jsonl"
        if not lifecycle_path.is_file():
            raise FileNotFoundError(f"no lifecycle log {thread}.jsonl under {claude_dir}")
        return cli_events_path, lifecycle_path
    candidates = [
        path
        for path in claude_dir.glob("*.jsonl")
        if path.name != CLI_EVENTS_NAME and path.is_file()
    ]
    if not candidates:
        raise FileNotFoundError(f"no lifecycle log (*.jsonl) under {claude_dir}")
    lifecycle_path = max(candidates, key=lambda path: (path.stat().st_mtime, path.name))
    return cli_events_path, lifecycle_path


def _read_jsonl(path: Path) -> list[dict]:
    """Every JSON-object line of `path`; blank, malformed or partial lines are skipped."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    records: list[dict] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _timestamp(record: dict) -> datetime | None:
    """The record's `timestamp` as an aware datetime (naive read as UTC), else None."""
    raw = record.get("timestamp")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)


def _milestone_index(record: dict) -> int | None:
    value = record.get("milestone_index")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _duration(record: dict) -> float | None:
    value = record.get("duration_seconds")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


# --------------------------------------------------------------------------------------------
# Windows and attribution
# --------------------------------------------------------------------------------------------


def milestone_windows(lifecycle: list[dict]) -> list[MilestoneWindow]:
    """One window per `MILESTONE_END` over its index's latest START, plus the final open one."""
    windows: list[MilestoneWindow] = []
    open_by_index: dict[int, MilestoneWindow] = {}
    last_start: dict[int, datetime] = {}
    final_start: MilestoneWindow | None = None
    for record in lifecycle:
        ts = _timestamp(record)
        index = _milestone_index(record)
        if ts is None or index is None:
            continue
        event_type = record.get("event_type")
        if event_type == _START:
            window = MilestoneWindow(index=index, start=ts, end=None, status="", duration_s=None)
            windows.append(window)
            open_by_index[index] = window
            last_start[index] = ts
            final_start = window
        elif event_type == _END:
            if index not in last_start:
                continue
            window = open_by_index.pop(index, None)
            if window is None:
                window = MilestoneWindow(
                    index=index, start=last_start[index], end=None, status="", duration_s=None
                )
                windows.append(window)
            window.end = ts
            window.status = str(record.get("status") or "")
            window.duration_s = _duration(record)
    # Only the final milestone may stay open; a START superseded without an END has no window.
    return [w for w in windows if w.end is not None or w is final_start]


def _window_position(ts: datetime, windows: list[MilestoneWindow]) -> int | None:
    for position, window in enumerate(windows):
        if window.start <= ts and (window.end is None or ts <= window.end):
            return position
    return None


def attribute_milestone(ts: datetime, windows: list[MilestoneWindow]) -> int | None:
    """The index of the FIRST window whose `[start, end]` contains `ts`, else None."""
    position = _window_position(ts, windows)
    return None if position is None else windows[position].index


# --------------------------------------------------------------------------------------------
# Feed and rollup
# --------------------------------------------------------------------------------------------


def _timed(records: list[dict]) -> list[tuple[datetime, dict]]:
    timed = [(ts, record) for record in records if (ts := _timestamp(record)) is not None]
    timed.sort(key=lambda pair: pair[0])
    return timed


def build_feed(
    lifecycle: list[dict], cli_events: list[dict], *, from_start: bool = False
) -> list[FollowEvent]:
    """Both logs merged into one feed, sorted by timestamp."""
    windows = milestone_windows(lifecycle)
    events: list[FollowEvent] = []
    first_start: datetime | None = None

    for ts, record in _timed(lifecycle):
        event_type = record.get("event_type")
        index = _milestone_index(record)
        if event_type == _START:
            if index is None:
                continue
            events.append(FollowEvent(kind="milestone_start", milestone=index, label="", ts=ts))
            if first_start is None or ts < first_start:
                first_start = ts
        elif event_type == _END:
            if index is None:
                continue
            label = str(record.get("status") or "")
            events.append(FollowEvent(kind="milestone_end", milestone=index, label=label, ts=ts))

    prompts_seen: Counter[int] = Counter()
    for ts, record in _timed(cli_events):
        kind = record.get("type")
        position = _window_position(ts, windows)
        milestone = None if position is None else windows[position].index
        tool_name = str(record.get("tool_name") or "")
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
            phase = None
            if position is not None:
                prompts_seen[position] += 1
                phase = min(prompts_seen[position], 3)
            events.append(
                FollowEvent(kind="prompt", milestone=milestone, label="", ts=ts, phase=phase)
            )
        elif kind == "stop":
            events.append(FollowEvent(kind="stop", milestone=milestone, label="", ts=ts))

    if not from_start and first_start is not None:
        events = [event for event in events if event.ts >= first_start]
    events.sort(key=lambda event: event.ts)
    return events


def build_rollup(lifecycle: list[dict], cli_events: list[dict]) -> list[MilestoneRollup]:
    """One row per window: its tool calls, errors and prompts, attributed by timestamp."""
    windows = milestone_windows(lifecycle)
    tool_calls: Counter[int] = Counter()
    errors: Counter[int] = Counter()
    phases: Counter[int] = Counter()
    for ts, record in _timed(cli_events):
        position = _window_position(ts, windows)
        if position is None:
            continue
        kind = record.get("type")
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


# --------------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------------


def _feed_line(event: FollowEvent) -> str:
    clock = event.ts.strftime("%H:%M:%S")
    where = "M-" if event.milestone is None else f"M{event.milestone}"
    label = escape(event.label)
    if event.kind == "milestone_start":
        body = "[bold cyan]▶ milestone start[/]"
    elif event.kind == "milestone_end":
        body = f"[bold cyan]■ milestone end[/] {label}"
    elif event.kind == "tool" and event.is_error:
        body = f"[bold red]✗ {label} error[/]"
    elif event.kind == "tool":
        body = f"· {label}"
    elif event.kind == "prompt":
        if event.phase is None:
            body = "[yellow]› prompt[/]"
        else:
            body = f"[yellow]› prompt: phase {event.phase} ({_PHASE_NAMES[event.phase]})[/]"
    elif event.kind == "stop":
        body = "[dim]◼ stop[/]"
    else:
        body = f"{escape(event.kind)} {label}"
    return f"[dim]{clock}[/] {where:>4} {body}"


def render_feed(events: list[FollowEvent], console) -> None:
    for event in events:
        console.print(_feed_line(event), highlight=False)


def render_rollup(rollups: list[MilestoneRollup], console) -> None:
    table = Table(title="milestone rollup")
    for column in ("index", "status", "duration_s", "tool_calls", "errors", "phases"):
        table.add_column(column)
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


# --------------------------------------------------------------------------------------------
# The view
# --------------------------------------------------------------------------------------------


def _event_key(event: FollowEvent) -> tuple:
    """An event's identity across polls; attribution may change as windows close, so not it."""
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
    """Render the build's feed and rollup once, or tail both logs until interrupted."""
    cli_events_path, lifecycle_path = resolve_event_sources(Path(project_dir), thread)
    if console is None:
        console = Console()

    if once:
        lifecycle = _read_jsonl(lifecycle_path)
        cli_events = _read_jsonl(cli_events_path)
        render_feed(build_feed(lifecycle, cli_events, from_start=from_start), console)
        render_rollup(build_rollup(lifecycle, cli_events), console)
        return 0

    rendered: Counter[tuple] = Counter()
    try:
        while True:
            lifecycle = _read_jsonl(lifecycle_path)
            cli_events = _read_jsonl(cli_events_path)
            seen: Counter[tuple] = Counter()
            fresh: list[FollowEvent] = []
            for event in build_feed(lifecycle, cli_events, from_start=from_start):
                key = _event_key(event)
                seen[key] += 1
                if seen[key] > rendered[key]:
                    rendered[key] += 1
                    fresh.append(event)
            render_feed(fresh, console)
            await sleep(poll_s)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    lifecycle = _read_jsonl(lifecycle_path)
    cli_events = _read_jsonl(cli_events_path)
    render_rollup(build_rollup(lifecycle, cli_events), console)
    return 0
