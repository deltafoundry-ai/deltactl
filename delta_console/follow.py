"""The live build feed: a read-only view of the two event logs in a build's `.claude/`.

The foreman writes `{thread}.jsonl` (milestone starts and ends) and the event hook writes
`claude_code_events.jsonl` (tools, prompts, stops). The latter names no milestone, so its events
are attributed by timestamp. Nothing here writes a file or starts a process.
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

_CLI_EVENTS = "claude_code_events.jsonl"
_START = "MILESTONE_START"
_END = "MILESTONE_END"
_LAST_PHASE = 3


@dataclass
class FollowEvent:
    kind: str
    milestone: int | None
    label: str
    ts: datetime
    phase: int | None = None
    is_error: bool = False


@dataclass
class MilestoneWindow:
    index: int
    start: datetime
    end: datetime | None
    status: str
    duration_s: float | None


@dataclass
class MilestoneRollup:
    index: int
    status: str
    duration_s: float | None
    tool_calls: int
    errors: int
    phases: int


def resolve_event_sources(project_dir: Path, thread: str | None = None) -> tuple[Path, Path]:
    """`(cli_events_path, lifecycle_path)`; without a thread, the newest lifecycle log."""
    claude_dir = project_dir / ".claude"
    if not claude_dir.is_dir():
        raise FileNotFoundError(f"no .claude/ directory: {claude_dir}")
    if thread is not None:
        lifecycle = claude_dir / f"{thread}.jsonl"
        if not lifecycle.is_file():
            raise FileNotFoundError(f"no lifecycle log: {lifecycle}")
    else:
        logs = [p for p in claude_dir.glob("*.jsonl") if p.name != _CLI_EVENTS and p.is_file()]
        if not logs:
            raise FileNotFoundError(f"no lifecycle log (*.jsonl) in {claude_dir}")
        lifecycle = max(logs, key=lambda p: p.stat().st_mtime)
    return claude_dir / _CLI_EVENTS, lifecycle


def _read_jsonl(path: Path) -> list[dict]:
    """The JSON objects of `path`, one per line; a line still being written is skipped."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    records = []
    # Not splitlines(): a JSON string may hold U+2028 as written.
    for line in text.split("\n"):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _timestamp(record: dict) -> datetime | None:
    raw = record.get("timestamp")
    if not isinstance(raw, str):
        return None
    try:
        ts = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _stamped(records: list[dict]) -> list[tuple[datetime, dict]]:
    """The records that have a timestamp, in time order."""
    stamped = [(ts, record) for record in records if (ts := _timestamp(record)) is not None]
    return sorted(stamped, key=lambda pair: pair[0])


def _milestone_records(lifecycle: list[dict]) -> list[tuple[datetime, str, int, dict]]:
    """`(ts, event_type, milestone_index, record)` of each start and end, in time order."""
    found = []
    for ts, record in _stamped(lifecycle):
        event_type, index = record.get("event_type"), record.get("milestone_index")
        if event_type in (_START, _END) and type(index) is int:
            found.append((ts, event_type, index, record))
    return found


def _status(record: dict) -> str:
    return str(record.get("status") or "")


def _duration(record: dict) -> float | None:
    value = record.get("duration_seconds")
    return float(value) if isinstance(value, (int, float)) else None


def milestone_windows(lifecycle: list[dict]) -> list[MilestoneWindow]:
    """One window per milestone attempt, in the order attribution is to try them."""
    windows: list[MilestoneWindow] = []
    last_start: dict[int, datetime] = {}
    unclosed: dict[int, MilestoneWindow] = {}
    for ts, event_type, index, record in _milestone_records(lifecycle):
        if event_type == _START:
            if index in unclosed:
                # An attempt that never ended must not take the events of the next one.
                unclosed[index].end = ts
            last_start[index] = ts
            unclosed[index] = MilestoneWindow(index, ts, None, "", None)
            windows.append(unclosed[index])
        elif index in last_start:
            window = unclosed.pop(index, None)
            if window is None:  # a recovery retry: a second END over the same START
                window = MilestoneWindow(index, last_start[index], None, "", None)
                windows.append(window)
            window.end = ts
            window.status = _status(record)
            window.duration_s = _duration(record)
    return windows


def _window_position(ts: datetime, windows: list[MilestoneWindow]) -> int | None:
    for position, window in enumerate(windows):
        if window.start <= ts and (window.end is None or ts <= window.end):
            return position
    return None


def attribute_milestone(ts: datetime, windows: list[MilestoneWindow]) -> int | None:
    """The index of the first window containing `ts`, or None."""
    position = _window_position(ts, windows)
    return None if position is None else windows[position].index


def build_feed(
    lifecycle: list[dict], cli_events: list[dict], *, from_start: bool = False
) -> list[FollowEvent]:
    """Both logs as one feed in time order, from the first milestone start unless `from_start`."""
    windows = milestone_windows(lifecycle)
    events = []
    first_start = None
    for ts, event_type, index, record in _milestone_records(lifecycle):
        if event_type == _START and first_start is None:
            first_start = ts
        events.append(FollowEvent(event_type.lower(), index, _status(record), ts))

    prompts: Counter[int] = Counter()  # by window position, so a retry counts from 1 again
    for ts, record in _stamped(cli_events):
        event_type = record.get("type")
        position = _window_position(ts, windows)
        milestone = None if position is None else windows[position].index
        name = str(record.get("tool_name") or "")
        if event_type == "tool_use":
            events.append(FollowEvent("tool", milestone, name, ts))
        elif event_type == "tool_result" and record.get("is_error") is True:
            events.append(FollowEvent("tool", milestone, name, ts, is_error=True))
        elif event_type == "user_prompt_submit":
            phase = None
            if position is not None:
                prompts[position] += 1
                phase = min(prompts[position], _LAST_PHASE)
            events.append(FollowEvent("prompt", milestone, "", ts, phase=phase))
        elif event_type == "stop":
            events.append(FollowEvent("stop", milestone, "", ts))

    if first_start is not None and not from_start:
        events = [event for event in events if event.ts >= first_start]
    return sorted(events, key=lambda event: event.ts)


def build_rollup(lifecycle: list[dict], cli_events: list[dict]) -> list[MilestoneRollup]:
    """One row per window: its tool calls, failed tool results and prompts."""
    windows = milestone_windows(lifecycle)
    rollups = [
        MilestoneRollup(w.index, w.status, w.duration_s, tool_calls=0, errors=0, phases=0)
        for w in windows
    ]
    for ts, record in _stamped(cli_events):
        position = _window_position(ts, windows)
        if position is None:
            continue
        event_type = record.get("type")
        if event_type == "tool_use":
            rollups[position].tool_calls += 1
        elif event_type == "tool_result" and record.get("is_error") is True:
            rollups[position].errors += 1
        elif event_type == "user_prompt_submit":
            rollups[position].phases += 1
    return rollups


def _describe(event: FollowEvent) -> str:
    label = escape(event.label)
    if event.kind == "tool":
        return f"[red]error[/red] {label}" if event.is_error else f"tool {label}"
    if event.kind == "prompt":
        return "prompt" if event.phase is None else f"prompt (phase {event.phase})"
    if event.kind == "stop":
        return "stop"
    return f"{event.kind.removeprefix('milestone_')} {label}"


def render_feed(events: list[FollowEvent], console: Console | None = None) -> None:
    """One line per event, in the host's local time."""
    console = Console() if console is None else console
    for event in events:
        milestone = "-" if event.milestone is None else f"M{event.milestone}"
        console.print(
            f"{event.ts.astimezone():%H:%M:%S} {milestone} {_describe(event)}",
            highlight=False,
            emoji=False,
            soft_wrap=True,
        )


def render_rollup(rollups: list[MilestoneRollup], console: Console | None = None) -> None:
    console = Console() if console is None else console
    table = Table(title="Rollup")
    for header in ("Milestone", "Status", "Duration", "Tool calls", "Errors", "Phases"):
        table.add_column(header)
    for rollup in rollups:
        table.add_row(
            f"M{rollup.index}",
            escape(rollup.status),
            "-" if rollup.duration_s is None else f"{rollup.duration_s:.1f}s",
            str(rollup.tool_calls),
            str(rollup.errors),
            str(rollup.phases),
        )
    console.print(table)


def _unrendered(events: list[FollowEvent], rendered: Counter) -> list[FollowEvent]:
    """The events not yet in `rendered`, which is updated to hold them.

    An event is known by what its record says, never by its attribution: a record appended later
    can move an event to another window or phase. Identical records are counted.
    """
    current: Counter = Counter()
    fresh = []
    for event in events:
        own_milestone = event.milestone if event.kind.startswith("milestone_") else None
        key = (event.kind, own_milestone, event.label, event.ts, event.is_error)
        current[key] += 1
        if current[key] > rendered[key]:
            fresh.append(event)
    rendered |= current
    return fresh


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
    """Show the build's feed and rollup: one snapshot, or a tail that runs until interrupted."""
    cli_path, lifecycle_path = resolve_event_sources(project_dir, thread)
    console = Console() if console is None else console

    def read() -> tuple[list[dict], list[dict]]:
        return _read_jsonl(lifecycle_path), _read_jsonl(cli_path)

    if once:
        lifecycle, cli_events = read()
        render_feed(build_feed(lifecycle, cli_events, from_start=from_start), console)
    else:
        rendered: Counter = Counter()
        try:
            while True:
                feed = build_feed(*read(), from_start=from_start)
                render_feed(_unrendered(feed, rendered), console)
                await sleep(poll_s)
                # A pending cancel (SIGINT) lands here even if `sleep` never yielded.
                await asyncio.sleep(0)
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass
        lifecycle, cli_events = read()
    render_rollup(build_rollup(lifecycle, cli_events), console)
    return 0
