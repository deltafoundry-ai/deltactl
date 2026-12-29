"""The live build feed: the carried cases [Follow] 1-15, then the command."""

import asyncio
import io
import json
import os
import signal
import subprocess
import time
from datetime import datetime

import pytest
from rich.console import Console

from delta_console import cli
from delta_console.follow import (
    MilestoneWindow,
    _read_jsonl,
    attribute_milestone,
    build_feed,
    build_rollup,
    follow,
    milestone_windows,
    render_feed,
    render_rollup,
    resolve_event_sources,
)


def stamp(clock):
    return f"2026-01-05T{clock}+00:00"


def at(clock):
    return datetime.fromisoformat(stamp(clock))


def start(index, clock):
    return {"event_type": "MILESTONE_START", "timestamp": stamp(clock), "milestone_index": index}


def end(index, clock, status="complete", **extra):
    return {
        "event_type": "MILESTONE_END",
        "timestamp": stamp(clock),
        "milestone_index": index,
        "status": status,
        **extra,
    }


def tool(clock, name="Bash"):
    return {"type": "tool_use", "timestamp": stamp(clock), "tool_name": name}


def result(clock, is_error, name="Bash"):
    return {
        "type": "tool_result",
        "timestamp": stamp(clock),
        "tool_name": name,
        "is_error": is_error,
    }


def prompt(clock):
    return {"type": "user_prompt_submit", "timestamp": stamp(clock)}


def write_jsonl(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")


def append_jsonl(path, record):
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


def make_build(build, lifecycle=(), cli_events=(), thread="t1"):
    write_jsonl(build / ".claude" / f"{thread}.jsonl", list(lifecycle))
    write_jsonl(build / ".claude" / "claude_code_events.jsonl", list(cli_events))
    return build


def recording_console():
    buffer = io.StringIO()
    return Console(file=buffer, width=120, force_terminal=False), buffer


def tools_of(feed):
    return [(event.label, event.milestone) for event in feed if event.kind == "tool"]


def test_case_1_tools_attributed_by_window_and_pre_start_events_dropped():
    lifecycle = [start(1, "10:00:10"), end(1, "10:00:20"), start(2, "10:00:30")]
    events = [
        tool("10:00:05", "Before"),
        tool("10:00:10", "AtStart"),
        tool("10:00:20", "AtEnd"),
        tool("10:00:35", "Open"),
    ]
    inside = [("AtStart", 1), ("AtEnd", 1), ("Open", 2)]
    assert tools_of(build_feed(lifecycle, events)) == inside
    assert tools_of(build_feed(lifecycle, events, from_start=True)) == [("Before", None), *inside]
    alone = build_feed([], [tool("10:00:01", "One"), tool("10:00:02", "Two")])
    assert tools_of(alone) == [("One", None), ("Two", None)]


@pytest.mark.parametrize("starts_before_each_end", [True, False])
def test_case_2_a_retry_is_a_window_of_its_own(starts_before_each_end):
    lifecycle = [start(1, "10:00:00"), end(1, "10:00:20", "phase1_failed")]
    if starts_before_each_end:
        lifecycle.append(start(1, "10:00:25"))
    lifecycle.append(end(1, "10:00:40", "complete"))
    events = [prompt("10:00:05"), tool("10:00:10"), prompt("10:00:30"), tool("10:00:31")]
    events.append(tool("10:00:32"))

    rows = build_rollup(lifecycle, events)

    assert [(row.index, row.status) for row in rows] == [(1, "phase1_failed"), (1, "complete")]
    assert [row.tool_calls for row in rows] == [1, 2]
    assert [row.phases for row in rows] == [1, 1]
    feed = build_feed(lifecycle, events)
    assert [event.phase for event in feed if event.kind == "prompt"] == [1, 1]


def test_case_3_duration_is_the_ends_field_alone():
    lifecycle = [
        start(1, "10:00:00"),
        end(1, "10:00:10", duration_seconds=300),
        start(2, "10:00:20"),
        end(2, "10:00:50"),
        start(3, "10:01:00"),
    ]
    windows = milestone_windows(lifecycle)
    assert [window.duration_s for window in windows] == [300.0, None, None]
    assert isinstance(windows[0].duration_s, float)
    assert (windows[2].end, windows[2].status) == (None, "")


def test_case_4_only_a_failed_tool_result_counts_and_ticks():
    lifecycle = [start(1, "10:00:00"), end(1, "10:01:00")]
    events = [
        tool("10:00:01", "Good"),
        result("10:00:02", False, "Good"),
        tool("10:00:03", "Bad"),
        result("10:00:04", True, "Bad"),
    ]
    feed = build_feed(lifecycle, events)
    assert [(e.label, e.is_error) for e in feed if e.kind == "tool"] == [
        ("Good", False),
        ("Bad", False),
        ("Bad", True),
    ]
    [row] = build_rollup(lifecycle, events)
    assert (row.tool_calls, row.errors) == (2, 1)


def test_case_5_phases_count_per_window_by_timestamp():
    lifecycle = [
        start(1, "10:00:00"),
        end(1, "10:40:00", "phase1_failed"),
        start(1, "10:50:00"),
        end(1, "11:00:00"),
    ]
    events = [
        prompt("09:00:00"),  # before the first window
        prompt("10:30:00"),  # recorded before the earlier 10:20
        prompt("10:20:00"),
        prompt("10:31:00"),
        prompt("10:32:00"),
        prompt("10:45:00"),  # between two windows
        prompt("10:55:00"),
    ]
    feed = build_feed(lifecycle, events, from_start=True)
    phases = [(e.ts, e.phase) for e in feed if e.kind == "prompt"]
    assert phases == [
        (at("09:00:00"), None),
        (at("10:20:00"), 1),
        (at("10:30:00"), 2),
        (at("10:31:00"), 3),
        (at("10:32:00"), 3),
        (at("10:45:00"), None),
        (at("10:55:00"), 1),
    ]


def test_case_6_records_without_a_timestamp_are_ignored():
    lifecycle = [{"event_type": "MILESTONE_START", "milestone_index": 1}]
    events = [{"type": "tool_use", "tool_name": "Bash"}]
    assert build_feed(lifecycle, events, from_start=True) == []
    assert build_rollup(lifecycle, events) == []


def test_case_7_read_jsonl_skips_a_malformed_trailing_line(tmp_path):
    path = tmp_path / "log.jsonl"
    path.write_text('{"a": 1}\n\n   \n{"b": 2}\n{"c": ', encoding="utf-8")
    assert _read_jsonl(path) == [{"a": 1}, {"b": 2}]
    assert _read_jsonl(tmp_path / "absent.jsonl") == []


def test_case_8_once_renders_one_snapshot(tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("no subprocess and no sleep in a snapshot")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    build = make_build(tmp_path, [start(1, "10:00:00")], [tool("10:00:01", "ToolAlpha")])
    console, out = recording_console()

    code = asyncio.run(follow(build, once=True, console=console, sleep=refuse))

    assert code == 0
    assert "ToolAlpha" in out.getvalue()
    assert "Rollup" in out.getvalue()


@pytest.fixture
def default_sigint():
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, previous)


def tail_until(build, sleep):
    console, out = recording_console()
    code = asyncio.run(follow(build, console=console, sleep=sleep))
    return code, out.getvalue()


@pytest.mark.parametrize("yields", [True, False])
def test_case_9_a_real_sigint_ends_the_tail_with_the_rollup(tmp_path, default_sigint, yields):
    build = make_build(tmp_path, [start(1, "10:00:00")])

    async def interrupt(seconds):
        signal.raise_signal(signal.SIGINT)
        if yields:
            await asyncio.sleep(0)

    code, out = tail_until(build, interrupt)

    assert code == 0
    assert "Rollup" in out


def test_case_9_a_keyboard_interrupt_ends_the_tail_with_the_rollup(tmp_path):
    build = make_build(tmp_path, [start(1, "10:00:00")])

    async def interrupt(seconds):
        raise KeyboardInterrupt

    code, out = tail_until(build, interrupt)

    assert code == 0
    assert "Rollup" in out


def test_case_10_a_missing_source_exits_2_and_renders_nothing(tmp_path, capsys):
    build = make_build(tmp_path / "data" / "b1", [start(1, "10:00:00")], thread="other")
    argv = ["follow", "b1", "--once", "--thread", "wanted", "--framework-root", str(tmp_path)]

    assert cli.main(argv) == 2

    captured = capsys.readouterr()
    assert "wanted.jsonl" in captured.err
    assert "Rollup" not in captured.out
    assert captured.out == ""
    with pytest.raises(FileNotFoundError):
        resolve_event_sources(build, "wanted")
    with pytest.raises(FileNotFoundError):
        resolve_event_sources(tmp_path / "no-claude")
    only_events = tmp_path / "only-events"
    write_jsonl(only_events / ".claude" / "claude_code_events.jsonl", [])
    with pytest.raises(FileNotFoundError):
        resolve_event_sources(only_events)


def test_case_11_a_nested_payload_opens_no_window():
    record = {
        "event_type": "MILESTONE_START",
        "timestamp": stamp("10:00:00"),
        "payload": {"milestone_index": 1},
    }
    assert milestone_windows([record]) == []


def test_case_12_sources_are_cli_events_then_the_thread_log(tmp_path):
    make_build(tmp_path, thread="abc")
    assert resolve_event_sources(tmp_path, "abc") == (
        tmp_path / ".claude" / "claude_code_events.jsonl",
        tmp_path / ".claude" / "abc.jsonl",
    )


def test_case_13_labels_are_printed_as_written():
    console, out = recording_console()
    render_feed(build_feed([], [tool("10:00:00", "[bold]x[/bold]")]), console)
    assert "[bold]x[/bold]" in out.getvalue()


def test_case_14_a_tail_prints_each_event_once_across_a_window_shift(tmp_path):
    build = make_build(
        tmp_path,
        [start(1, "10:00:10"), end(1, "10:00:20", "phase1_failed")],
        [tool("10:00:15", "ToolAlpha"), tool("10:00:30", "ToolBravo")],
    )
    log = build / ".claude" / "t1.jsonl"
    polls = []

    async def poll(seconds):
        polls.append(seconds)
        if len(polls) == 1:
            append_jsonl(log, end(1, "10:00:40", "complete"))
        else:
            raise KeyboardInterrupt

    code, out = tail_until(build, poll)

    assert code == 0
    assert polls == [1.0, 1.0]
    assert out.count("ToolAlpha") == 1
    assert out.count("ToolBravo") == 1
    assert "end complete" in out
    retry = build_feed(_read_jsonl(log), _read_jsonl(log.with_name("claude_code_events.jsonl")))
    assert tools_of(retry) == [("ToolAlpha", 1), ("ToolBravo", 1)]


@pytest.fixture
def kolkata(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_case_15_times_are_local(kolkata):
    assert os.environ["TZ"] == "Asia/Kolkata"
    console, out = recording_console()

    render_feed(build_feed([start(1, "10:00:00")], [tool("10:01:07")]), console)

    lines = [line.split()[:2] for line in out.getvalue().splitlines()]
    assert lines == [["15:30:00", "M1"], ["15:31:07", "M1"]]
    assert "10:00:00" not in out.getvalue()
    assert "10:01:07" not in out.getvalue()


def test_attribute_milestone_takes_the_first_containing_window():
    windows = [
        MilestoneWindow(1, at("10:00:00"), at("10:00:20"), "complete", None),
        MilestoneWindow(2, at("10:00:20"), None, "", None),
    ]
    assert attribute_milestone(at("10:00:20"), windows) == 1
    assert attribute_milestone(at("12:00:00"), windows) == 2
    assert attribute_milestone(at("09:00:00"), windows) is None


def test_an_end_with_no_start_opens_no_window():
    assert milestone_windows([end(1, "10:00:00")]) == []


def test_the_newest_lifecycle_log_is_chosen_without_a_thread(tmp_path):
    make_build(tmp_path, thread="aaa")
    write_jsonl(tmp_path / ".claude" / "zzz.jsonl", [])
    claude = tmp_path / ".claude"
    os.utime(claude / "aaa.jsonl", (2000, 2000))
    os.utime(claude / "zzz.jsonl", (1000, 1000))
    os.utime(claude / "claude_code_events.jsonl", (3000, 3000))
    assert resolve_event_sources(tmp_path)[1] == claude / "aaa.jsonl"


def test_rollup_table_shows_each_column():
    lifecycle = [start(7, "10:00:00"), end(7, "10:01:00", "[done]", duration_seconds=12.5)]
    events = [prompt("10:00:01"), tool("10:00:02"), tool("10:00:03"), tool("10:00:04")]
    events += [result("10:00:05", True), result("10:00:06", True)]
    console, out = recording_console()

    render_rollup(build_rollup(lifecycle, events), console)

    [row] = [line for line in out.getvalue().splitlines() if "M7" in line]
    assert row.replace("│", " ").split() == ["M7", "[done]", "12.5s", "3", "2", "1"]


@pytest.mark.parametrize("build_argument", ["b1", "path"])
def test_follow_command_renders_a_build_and_exits_0(tmp_path, capsys, build_argument):
    build = make_build(
        tmp_path / "data" / "b1", [start(1, "10:00:00")], [tool("10:00:01", "ToolAlpha")]
    )
    given = str(build) if build_argument == "path" else build_argument

    assert cli.main(["follow", given, "--once", "--framework-root", str(tmp_path)]) == 0

    out = capsys.readouterr().out
    assert "ToolAlpha" in out
    assert "Rollup" in out


@pytest.mark.parametrize(
    "flags, wanted",
    [
        ([], {"thread": None, "poll_s": 1.0, "once": False, "from_start": False}),
        (
            ["--thread", "t9", "--poll", "0.25", "--once", "--from-start"],
            {"thread": "t9", "poll_s": 0.25, "once": True, "from_start": True},
        ),
    ],
)
def test_follow_command_passes_its_flags_and_returns_the_code(
    tmp_path, monkeypatch, flags, wanted
):
    calls = []

    async def fake_follow(project_dir, **kwargs):
        calls.append((project_dir, kwargs))
        return 7

    monkeypatch.setattr("delta_console.commands.core.follow", fake_follow)

    assert cli.main(["--framework-root", str(tmp_path), "follow", "b1", *flags]) == 7
    assert calls == [(tmp_path.resolve() / "data" / "b1", wanted)]


def test_case_14_both_logs_are_read_again_on_each_poll(tmp_path):
    build = make_build(tmp_path / "b", [start(1, "10:00:00")], [tool("10:00:05", "First")])
    console, buffer = recording_console()
    polls = []

    async def sleep(seconds):
        polls.append(seconds)
        if len(polls) == 1:
            append_jsonl(build / ".claude" / "claude_code_events.jsonl", tool("10:00:06", "Second"))
        elif len(polls) == 2:
            append_jsonl(build / ".claude" / "t1.jsonl", end(1, "10:00:07"))
        else:
            raise KeyboardInterrupt

    asyncio.run(follow(build, console=console, sleep=sleep))

    printed = buffer.getvalue()
    assert (printed.count("First"), printed.count("Second")) == (1, 1)
    assert "complete" in printed.split("Second")[1].splitlines()[1]
