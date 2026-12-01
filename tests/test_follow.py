"""`follow`: the live build feed (DeltaConsoleCore §4.4; §7.1 [Follow] 1–10).

Every CLI-events fixture is keyed `type` and `tool_name`, as the factory's hook writes them, and
every lifecycle fixture `event_type`, flat beside it (no `payload` key). Fixtures are written by
value in each test.
"""

import asyncio
import io
import json
import os
import signal
import subprocess
from datetime import datetime, timezone

import pytest
from rich.console import Console

from delta_console import cli
from delta_console.cli import main
from delta_console.commands import core
from delta_console.follow import (
    FollowEvent,
    MilestoneRollup,
    _read_jsonl,
    attribute_milestone,
    build_feed,
    build_rollup,
    follow,
    milestone_windows,
    resolve_event_sources,
)

BUILD = "b-follow"


@pytest.fixture(autouse=True)
def core_commands_only(monkeypatch):
    """`main` discovers `delta_console.commands.core` and nothing else."""

    def discover_core(registry, package=None):
        core.register(registry)
        return ["core"]

    monkeypatch.setattr(cli, "discover_commands", discover_core)


@pytest.fixture(autouse=True)
def no_live_boundary(monkeypatch):
    """`follow` spawns nothing: any subprocess call fails the test at once."""

    def refuse_run(*args, **kwargs):
        raise AssertionError(f"subprocess.run reached: {args!r}")

    def refuse_popen(*args, **kwargs):
        raise AssertionError(f"subprocess.Popen reached: {args!r}")

    async def refuse_spawn(*args, **kwargs):
        raise AssertionError(f"create_subprocess_exec reached: {args!r}")

    monkeypatch.setattr(subprocess, "run", refuse_run)
    monkeypatch.setattr(subprocess, "Popen", refuse_popen)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse_spawn)


def ts(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def capture_console():
    return Console(file=io.StringIO(), width=200, color_system=None)


def write_jsonl(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


# --------------------------------------------------------------------------------------------
# Case 1: attribution by window, and the pre-first-START drop
# --------------------------------------------------------------------------------------------


def test_build_feed_attributes_tool_use_by_window_and_drops_before_first_start():
    lifecycle = [
        {"timestamp": "2026-01-01T10:00:00Z", "thread_id": "t", "event_type": "MILESTONE_START",
         "milestone_index": 1, "milestone_path": "m1"},
        {"timestamp": "2026-01-01T10:10:00Z", "thread_id": "t", "event_type": "MILESTONE_END",
         "milestone_index": 1, "status": "complete", "duration_seconds": 600},
        {"timestamp": "2026-01-01T10:20:00Z", "thread_id": "t", "event_type": "MILESTONE_START",
         "milestone_index": 2, "milestone_path": "m2"},
    ]
    cli_events = [
        {"timestamp": "2026-01-01T09:59:00Z", "type": "tool_use", "tool_name": "Early",
         "is_error": False, "session_id": "s"},
        {"timestamp": "2026-01-01T10:05:00Z", "type": "tool_use", "tool_name": "Read",
         "is_error": False, "session_id": "s"},
        {"timestamp": "2026-01-01T10:15:00Z", "type": "tool_use", "tool_name": "Between",
         "is_error": False, "session_id": "s"},
        {"timestamp": "2026-01-01T10:25:00Z", "type": "tool_use", "tool_name": "Edit",
         "is_error": False, "session_id": "s"},
    ]

    feed = build_feed(lifecycle, cli_events)
    tools = {e.label: e.milestone for e in feed if e.kind == "tool"}
    assert tools == {"Read": 1, "Between": None, "Edit": 2}
    assert [e.ts for e in feed] == sorted(e.ts for e in feed)
    assert feed[0] == FollowEvent(
        kind="milestone_start", milestone=1, label="", ts=ts("2026-01-01T10:00:00Z")
    )

    with_start = build_feed(lifecycle, cli_events, from_start=True)
    early = [e for e in with_start if e.label == "Early"]
    assert early == [
        FollowEvent(kind="tool", milestone=None, label="Early", ts=ts("2026-01-01T09:59:00Z"))
    ]
    assert with_start[0].label == "Early"


# --------------------------------------------------------------------------------------------
# Case 2: a recovery retry's second END
# --------------------------------------------------------------------------------------------


def test_retry_end_pair_with_a_start_before_each_end_yields_two_rows():
    lifecycle = [
        {"timestamp": "2026-01-01T10:00:00Z", "thread_id": "t", "event_type": "MILESTONE_START",
         "milestone_index": 3, "milestone_path": "m3"},
        {"timestamp": "2026-01-01T10:10:00Z", "thread_id": "t", "event_type": "MILESTONE_END",
         "milestone_index": 3, "status": "phase1_failed", "duration_seconds": 600},
        {"timestamp": "2026-01-01T10:20:00Z", "thread_id": "t", "event_type": "MILESTONE_START",
         "milestone_index": 3, "milestone_path": "m3"},
        {"timestamp": "2026-01-01T10:30:00Z", "thread_id": "t", "event_type": "MILESTONE_END",
         "milestone_index": 3, "status": "complete", "duration_seconds": 600},
    ]
    cli_events = [
        {"timestamp": "2026-01-01T10:05:00Z", "type": "tool_use", "tool_name": "Read",
         "is_error": False},
        {"timestamp": "2026-01-01T10:25:00Z", "type": "tool_use", "tool_name": "Edit",
         "is_error": False},
        {"timestamp": "2026-01-01T10:26:00Z", "type": "tool_use", "tool_name": "Bash",
         "is_error": False},
    ]

    rows = build_rollup(lifecycle, cli_events)
    assert [(r.index, r.status, r.tool_calls) for r in rows] == [
        (3, "phase1_failed", 1),
        (3, "complete", 2),
    ]


def test_retry_end_pair_under_one_start_splits_events_at_the_first_end():
    lifecycle = [
        {"timestamp": "2026-01-01T10:00:00Z", "thread_id": "t", "event_type": "MILESTONE_START",
         "milestone_index": 3, "milestone_path": "m3"},
        {"timestamp": "2026-01-01T10:10:00Z", "thread_id": "t", "event_type": "MILESTONE_END",
         "milestone_index": 3, "status": "phase1_failed", "duration_seconds": 600},
        {"timestamp": "2026-01-01T10:30:00Z", "thread_id": "t", "event_type": "MILESTONE_END",
         "milestone_index": 3, "status": "complete", "duration_seconds": 1800},
    ]
    cli_events = [
        {"timestamp": "2026-01-01T10:01:00Z", "type": "user_prompt_submit", "tool_name": None,
         "is_error": False},
        {"timestamp": "2026-01-01T10:05:00Z", "type": "tool_use", "tool_name": "Read",
         "is_error": False},
        {"timestamp": "2026-01-01T10:15:00Z", "type": "user_prompt_submit", "tool_name": None,
         "is_error": False},
        {"timestamp": "2026-01-01T10:20:00Z", "type": "tool_use", "tool_name": "Edit",
         "is_error": False},
        {"timestamp": "2026-01-01T10:21:00Z", "type": "tool_use", "tool_name": "Bash",
         "is_error": False},
    ]

    windows = milestone_windows(lifecycle)
    assert [(w.start, w.end) for w in windows] == [
        (ts("2026-01-01T10:00:00Z"), ts("2026-01-01T10:10:00Z")),
        (ts("2026-01-01T10:00:00Z"), ts("2026-01-01T10:30:00Z")),
    ]
    rows = build_rollup(lifecycle, cli_events)
    assert rows == [
        MilestoneRollup(index=3, status="phase1_failed", duration_s=600.0, tool_calls=1,
                        errors=0, phases=1),
        MilestoneRollup(index=3, status="complete", duration_s=1800.0, tool_calls=2,
                        errors=0, phases=1),
    ]
    prompts = [e for e in build_feed(lifecycle, cli_events) if e.kind == "prompt"]
    assert [p.phase for p in prompts] == [1, 1]


# --------------------------------------------------------------------------------------------
# Case 3: duration comes from the END, never end - start
# --------------------------------------------------------------------------------------------


def test_window_duration_is_the_ends_duration_seconds_never_end_minus_start():
    lifecycle = [
        {"timestamp": "2026-01-01T10:00:00Z", "thread_id": "t", "event_type": "MILESTONE_START",
         "milestone_index": 1, "milestone_path": "m1"},
        {"timestamp": "2026-01-01T10:10:00Z", "thread_id": "t", "event_type": "MILESTONE_END",
         "milestone_index": 1, "status": "complete", "duration_seconds": 300},
        {"timestamp": "2026-01-01T10:20:00Z", "thread_id": "t", "event_type": "MILESTONE_START",
         "milestone_index": 2, "milestone_path": "m2"},
        {"timestamp": "2026-01-01T10:30:00Z", "thread_id": "t", "event_type": "MILESTONE_END",
         "milestone_index": 2, "status": "complete"},
        {"timestamp": "2026-01-01T10:40:00Z", "thread_id": "t", "event_type": "MILESTONE_START",
         "milestone_index": 3, "milestone_path": "m3"},
    ]

    windows = milestone_windows(lifecycle)
    assert windows[0].duration_s == 300.0
    assert isinstance(windows[0].duration_s, float)
    assert windows[1].end == ts("2026-01-01T10:30:00Z")
    assert windows[1].duration_s is None
    assert (windows[2].end, windows[2].status, windows[2].duration_s) == (None, "", None)
    assert [r.duration_s for r in build_rollup(lifecycle, [])] == [300.0, None, None]


# --------------------------------------------------------------------------------------------
# Case 4: tool_result errors tick; successes do not
# --------------------------------------------------------------------------------------------


def test_error_tool_result_counts_and_ticks_while_a_success_emits_nothing():
    lifecycle = [
        {"timestamp": "2026-01-01T10:00:00Z", "thread_id": "t", "event_type": "MILESTONE_START",
         "milestone_index": 1, "milestone_path": "m1"},
    ]
    cli_events = [
        {"timestamp": "2026-01-01T10:01:00Z", "type": "tool_use", "tool_name": "Bash",
         "is_error": False},
        {"timestamp": "2026-01-01T10:02:00Z", "type": "tool_result", "tool_name": "Bash",
         "is_error": True},
        {"timestamp": "2026-01-01T10:03:00Z", "type": "tool_use", "tool_name": "Read",
         "is_error": False},
        {"timestamp": "2026-01-01T10:04:00Z", "type": "tool_result", "tool_name": "Read",
         "is_error": False},
    ]

    tools = [e for e in build_feed(lifecycle, cli_events) if e.kind == "tool"]
    assert tools == [
        FollowEvent(kind="tool", milestone=1, label="Bash", ts=ts("2026-01-01T10:01:00Z")),
        FollowEvent(kind="tool", milestone=1, label="Bash", ts=ts("2026-01-01T10:02:00Z"),
                    is_error=True),
        FollowEvent(kind="tool", milestone=1, label="Read", ts=ts("2026-01-01T10:03:00Z")),
    ]
    [row] = build_rollup(lifecycle, cli_events)
    assert (row.tool_calls, row.errors) == (2, 1)


# --------------------------------------------------------------------------------------------
# Case 5: phase inference per window
# --------------------------------------------------------------------------------------------


def test_prompt_ordinal_infers_phase_per_window_and_none_outside_windows():
    lifecycle = [
        {"timestamp": "2026-01-01T10:00:00Z", "thread_id": "t", "event_type": "MILESTONE_START",
         "milestone_index": 1, "milestone_path": "m1"},
        {"timestamp": "2026-01-01T10:10:00Z", "thread_id": "t", "event_type": "MILESTONE_END",
         "milestone_index": 1, "status": "phase1_failed", "duration_seconds": 600},
        {"timestamp": "2026-01-01T10:20:00Z", "thread_id": "t", "event_type": "MILESTONE_START",
         "milestone_index": 1, "milestone_path": "m1"},
        {"timestamp": "2026-01-01T10:30:00Z", "thread_id": "t", "event_type": "MILESTONE_END",
         "milestone_index": 1, "status": "complete", "duration_seconds": 600},
    ]
    cli_events = [
        {"timestamp": "2026-01-01T09:50:00Z", "type": "user_prompt_submit", "tool_name": None},
        {"timestamp": "2026-01-01T10:01:00Z", "type": "user_prompt_submit", "tool_name": None},
        {"timestamp": "2026-01-01T10:02:00Z", "type": "user_prompt_submit", "tool_name": None},
        {"timestamp": "2026-01-01T10:03:00Z", "type": "user_prompt_submit", "tool_name": None},
        {"timestamp": "2026-01-01T10:04:00Z", "type": "user_prompt_submit", "tool_name": None},
        {"timestamp": "2026-01-01T10:15:00Z", "type": "user_prompt_submit", "tool_name": None},
        {"timestamp": "2026-01-01T10:21:00Z", "type": "user_prompt_submit", "tool_name": None},
        {"timestamp": "2026-01-01T10:22:00Z", "type": "user_prompt_submit", "tool_name": None},
    ]

    prompts = [e for e in build_feed(lifecycle, cli_events, from_start=True) if e.kind == "prompt"]
    assert [(p.ts.strftime("%H:%M"), p.milestone, p.phase) for p in prompts] == [
        ("09:50", None, None),
        ("10:01", 1, 1),
        ("10:02", 1, 2),
        ("10:03", 1, 3),
        ("10:04", 1, 3),
        ("10:15", None, None),
        ("10:21", 1, 1),
        ("10:22", 1, 2),
    ]
    assert [r.phases for r in build_rollup(lifecycle, cli_events)] == [4, 2]


# --------------------------------------------------------------------------------------------
# Case 6: no timestamp, no event
# --------------------------------------------------------------------------------------------


def test_records_without_timestamp_are_in_neither_feed_nor_rollup():
    lifecycle = [
        {"thread_id": "t", "event_type": "MILESTONE_START", "milestone_index": 9,
         "milestone_path": "m9"},
        {"timestamp": "2026-01-01T10:00:00Z", "thread_id": "t", "event_type": "MILESTONE_START",
         "milestone_index": 1, "milestone_path": "m1"},
    ]
    cli_events = [
        {"type": "tool_use", "tool_name": "Ghost", "is_error": False},
        {"timestamp": "2026-01-01T10:01:00Z", "type": "tool_use", "tool_name": "Read",
         "is_error": False},
    ]

    feed = build_feed(lifecycle, cli_events, from_start=True)
    assert [(e.kind, e.milestone, e.label) for e in feed] == [
        ("milestone_start", 1, ""),
        ("tool", 1, "Read"),
    ]
    rows = build_rollup(lifecycle, cli_events)
    assert [(r.index, r.tool_calls) for r in rows] == [(1, 1)]


# --------------------------------------------------------------------------------------------
# Case 7: the tolerant reader
# --------------------------------------------------------------------------------------------


def test_read_jsonl_skips_a_malformed_trailing_line(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text(
        '{"timestamp": "2026-01-01T10:00:00Z", "type": "tool_use", "tool_name": "Read"}\n'
        "\n"
        '{"timestamp": "2026-01-01T10:01:00Z", "type": "tool_use", "tool_na',
        encoding="utf-8",
    )
    assert _read_jsonl(path) == [
        {"timestamp": "2026-01-01T10:00:00Z", "type": "tool_use", "tool_name": "Read"}
    ]
    assert _read_jsonl(tmp_path / "absent.jsonl") == []


# --------------------------------------------------------------------------------------------
# Case 8: one snapshot
# --------------------------------------------------------------------------------------------


async def test_follow_once_renders_feed_and_rollup_and_returns_zero(tmp_path):
    project = tmp_path / BUILD
    write_jsonl(project / ".claude" / "thread-a.jsonl", [
        {"timestamp": "2026-01-01T10:00:00Z", "thread_id": "thread-a",
         "event_type": "MILESTONE_START", "milestone_index": 1, "milestone_path": "m1"},
        {"timestamp": "2026-01-01T10:10:00Z", "thread_id": "thread-a",
         "event_type": "MILESTONE_END", "milestone_index": 1, "status": "complete",
         "duration_seconds": 300},
    ])
    write_jsonl(project / ".claude" / "claude_code_events.jsonl", [
        {"timestamp": "2026-01-01T10:05:00Z", "type": "tool_use", "tool_name": "SpecialTool",
         "is_error": False},
    ])
    console = capture_console()
    sleeps = []

    async def no_sleep(seconds):
        sleeps.append(seconds)
        raise AssertionError("follow(once=True) entered its loop")

    assert await follow(project, once=True, console=console, sleep=no_sleep) == 0
    out = console.file.getvalue()
    assert "SpecialTool" in out
    assert "milestone rollup" in out
    assert "300.0" in out
    assert sleeps == []


# --------------------------------------------------------------------------------------------
# Case 9: interrupting the live tail
# --------------------------------------------------------------------------------------------


def _live_project(tmp_path):
    project = tmp_path / BUILD
    write_jsonl(project / ".claude" / "thread-a.jsonl", [
        {"timestamp": "2026-01-01T10:00:00Z", "thread_id": "thread-a",
         "event_type": "MILESTONE_START", "milestone_index": 7, "milestone_path": "m7"},
    ])
    write_jsonl(project / ".claude" / "claude_code_events.jsonl", [
        {"timestamp": "2026-01-01T10:05:00Z", "type": "tool_use", "tool_name": "LiveTool",
         "is_error": False},
    ])
    return project


def test_live_tail_returns_zero_after_rollup_on_a_real_sigint(tmp_path):
    project = _live_project(tmp_path)
    console = capture_console()
    polls = []

    async def interrupting_sleep(seconds):
        polls.append(seconds)
        signal.raise_signal(signal.SIGINT)
        await asyncio.sleep(0)
        raise AssertionError("SIGINT did not cancel the tail")

    previous = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        code = asyncio.run(
            follow(project, poll_s=0.25, console=console, sleep=interrupting_sleep)
        )
    finally:
        signal.signal(signal.SIGINT, previous)

    assert code == 0
    assert polls == [0.25]
    out = console.file.getvalue()
    assert "LiveTool" in out
    assert "milestone rollup" in out
    assert out.index("LiveTool") < out.index("milestone rollup")


def test_live_tail_returns_zero_after_rollup_when_sleep_raises_keyboard_interrupt(tmp_path):
    project = _live_project(tmp_path)
    console = capture_console()
    polls = []

    async def ctrl_c_sleep(seconds):
        polls.append(seconds)
        if len(polls) == 2:
            raise KeyboardInterrupt
        await asyncio.sleep(0)

    code = asyncio.run(follow(project, poll_s=0.5, console=console, sleep=ctrl_c_sleep))

    assert code == 0
    assert polls == [0.5, 0.5]
    out = console.file.getvalue()
    assert out.count("LiveTool") == 1
    assert "milestone rollup" in out


async def test_live_tail_renders_lines_appended_between_polls_once(tmp_path):
    project = _live_project(tmp_path)
    events_path = project / ".claude" / "claude_code_events.jsonl"
    console = capture_console()
    polls = []

    async def appending_sleep(seconds):
        polls.append(seconds)
        if len(polls) == 1:
            with events_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"timestamp": "2026-01-01T10:06:00Z", "type": "tool_use",
                                         "tool_name": "AppendedTool", "is_error": False}) + "\n")
        else:
            raise KeyboardInterrupt

    assert await follow(project, console=console, sleep=appending_sleep) == 0
    out = console.file.getvalue()
    assert out.count("LiveTool") == 1
    assert out.count("AppendedTool") == 1


# --------------------------------------------------------------------------------------------
# Case 10: a missing thread file, through main
# --------------------------------------------------------------------------------------------


def test_follow_once_with_a_missing_thread_exits_two_naming_it_and_renders_nothing(
    tmp_path, capsys
):
    root = tmp_path / "fw-root"
    build_dir = root / "data" / BUILD
    write_jsonl(build_dir / ".claude" / "other-thread.jsonl", [
        {"timestamp": "2026-01-01T10:00:00Z", "thread_id": "other-thread",
         "event_type": "MILESTONE_START", "milestone_index": 1, "milestone_path": "m1"},
    ])

    code = main(["follow", BUILD, "--once", "--thread", "missing-thread",
                 "--framework-root", str(root)])

    captured = capsys.readouterr()
    assert code == 2
    assert "missing-thread.jsonl" in captured.err
    assert captured.out == ""
    assert "rollup" not in captured.err
    with pytest.raises(FileNotFoundError, match="missing-thread.jsonl"):
        resolve_event_sources(build_dir, "missing-thread")


# --------------------------------------------------------------------------------------------
# Beyond the carried cases
# --------------------------------------------------------------------------------------------


def test_follow_once_through_main_renders_and_exits_zero(tmp_path, capsys):
    root = tmp_path / "fw-root"
    build_dir = root / "data" / BUILD
    write_jsonl(build_dir / ".claude" / "thread-a.jsonl", [
        {"timestamp": "2026-01-01T10:00:00Z", "thread_id": "thread-a",
         "event_type": "MILESTONE_START", "milestone_index": 4, "milestone_path": "m4"},
    ])
    write_jsonl(build_dir / ".claude" / "claude_code_events.jsonl", [
        {"timestamp": "2026-01-01T10:05:00Z", "type": "tool_use", "tool_name": "MainTool",
         "is_error": False},
    ])

    assert main(["follow", BUILD, "--once", "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "MainTool" in out
    assert "milestone rollup" in out


def test_follow_parser_passes_its_flags_to_follow(tmp_path, monkeypatch):
    root = tmp_path / "fw-root"
    (root / "data" / BUILD).mkdir(parents=True)
    calls = []

    async def spy(project_dir, **kwargs):
        calls.append((project_dir, kwargs))
        return 0

    monkeypatch.setattr(core, "follow", spy)
    argv = ["follow", BUILD, "--thread", "t-9", "--from-start", "--poll", "2.5",
            "--framework-root", str(root)]
    assert main(argv) == 0
    assert calls == [(root.resolve() / "data" / BUILD,
                      {"thread": "t-9", "poll_s": 2.5, "once": False, "from_start": True})]


def test_resolve_event_sources_picks_the_newest_lifecycle_log(tmp_path):
    claude_dir = tmp_path / ".claude"
    write_jsonl(claude_dir / "old-thread.jsonl", [])
    write_jsonl(claude_dir / "new-thread.jsonl", [])
    write_jsonl(claude_dir / "claude_code_events.jsonl", [])
    os.utime(claude_dir / "old-thread.jsonl", (1_000, 1_000))
    os.utime(claude_dir / "new-thread.jsonl", (2_000, 2_000))
    os.utime(claude_dir / "claude_code_events.jsonl", (3_000, 3_000))

    assert resolve_event_sources(tmp_path) == (
        claude_dir / "claude_code_events.jsonl",
        claude_dir / "new-thread.jsonl",
    )
    with pytest.raises(FileNotFoundError):
        resolve_event_sources(tmp_path / "no-build")


def test_attribute_milestone_returns_the_first_containing_window():
    lifecycle = [
        {"timestamp": "2026-01-01T10:00:00Z", "thread_id": "t", "event_type": "MILESTONE_START",
         "milestone_index": 5, "milestone_path": "m5"},
        {"timestamp": "2026-01-01T10:10:00Z", "thread_id": "t", "event_type": "MILESTONE_END",
         "milestone_index": 5, "status": "phase1_failed"},
        {"timestamp": "2026-01-01T10:20:00Z", "thread_id": "t", "event_type": "MILESTONE_END",
         "milestone_index": 6, "status": "complete"},
    ]
    windows = milestone_windows(lifecycle)
    assert [w.index for w in windows] == [5]
    assert attribute_milestone(ts("2026-01-01T10:10:00Z"), windows) == 5
    assert attribute_milestone(ts("2026-01-01T10:10:01Z"), windows) is None
    assert attribute_milestone(ts("2026-01-01T09:59:59Z"), windows) is None


# --------------------------------------------------------------------------------------------
# Mode 2 ports (console-54-1): CO-3a06, CO-3w36
# --------------------------------------------------------------------------------------------


def test_a_nested_payload_milestone_index_is_never_read():
    nested = {
        "event_type": "MILESTONE_START",
        "timestamp": "2026-01-01T10:00:00Z",
        "payload": {"milestone_index": 1},
    }
    assert milestone_windows([nested]) == []


def test_an_explicit_threads_log_is_dot_claude_thread_jsonl(tmp_path):
    claude_dir = tmp_path / ".claude"
    write_jsonl(claude_dir / "abc.jsonl", [])
    write_jsonl(claude_dir / "claude_code_events.jsonl", [])
    assert resolve_event_sources(tmp_path, "abc") == (
        claude_dir / "claude_code_events.jsonl",
        claude_dir / "abc.jsonl",
    )
