"""§4.4 [Follow] 1-15: the live build feed, on synthetic lifecycle and CLI-events records."""

import asyncio
import io
import json
import signal
import time
from datetime import datetime, timezone

import pytest
from rich.console import Console

from delta_console import cli, follow as follow_mod
from delta_console.commands import core
from delta_console.follow import (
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


@pytest.fixture(autouse=True)
def _no_boundary(monkeypatch):
    """`follow` never starts a subprocess: any attempt fails at once."""
    import subprocess

    def unreachable(*args, **kwargs):
        raise AssertionError("a subprocess boundary was reached")

    monkeypatch.setattr(subprocess, "run", unreachable)
    monkeypatch.setattr(subprocess, "Popen", unreachable)


def at(hms: str) -> str:
    return f"2026-01-01T{hms}Z"


def dt(hms: str) -> datetime:
    return datetime.fromisoformat(at(hms))


def start(index, hms):
    return {"event_type": "MILESTONE_START", "timestamp": at(hms), "milestone_index": index}


def end(index, hms, status="complete", duration=None):
    record = {"event_type": "MILESTONE_END", "timestamp": at(hms), "milestone_index": index, "status": status}
    if duration is not None:
        record["duration_seconds"] = duration
    return record


def tool(hms, name="Bash"):
    return {"type": "tool_use", "timestamp": at(hms), "tool_name": name}


def result(hms, is_error=False, name="Bash"):
    return {"type": "tool_result", "timestamp": at(hms), "tool_name": name, "is_error": is_error}


def prompt(hms):
    return {"type": "user_prompt_submit", "timestamp": at(hms)}


def make_console():
    buffer = io.StringIO()
    return Console(file=buffer, width=200, force_terminal=False, color_system=None), buffer


def write_jsonl(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


# ---- 1 ----------------------------------------------------------------------------------------


def test_1_tool_use_is_attributed_by_window_and_pre_start_events_drop():
    lifecycle = [start(1, "10:00:00"), end(1, "10:10:00"), start(2, "10:10:30"), end(2, "10:20:00")]
    cli_events = [tool("09:00:00", "Early"), tool("10:05:00", "InOne"), tool("10:15:00", "InTwo")]
    feed = build_feed(lifecycle, cli_events)
    tools = {e.label: e.milestone for e in feed if e.kind == "tool"}
    assert tools == {"InOne": 1, "InTwo": 2}
    full = build_feed(lifecycle, cli_events, from_start=True)
    assert {e.label: e.milestone for e in full if e.kind == "tool"}["Early"] is None


def test_1_with_no_milestone_start_nothing_drops():
    feed = build_feed([], [tool("09:00:00", "A"), tool("09:00:05", "B")])
    assert [e.label for e in feed] == ["A", "B"]


# ---- 2 ----------------------------------------------------------------------------------------


def test_2_two_ends_with_a_start_before_each_give_two_rows():
    lifecycle = [
        start(1, "10:00:00"),
        end(1, "10:10:00", "phase1_failed"),
        start(1, "10:11:00"),
        end(1, "10:20:00", "complete"),
    ]
    rows = build_rollup(lifecycle, [tool("10:05:00"), tool("10:15:00"), tool("10:16:00")])
    assert [(r.index, r.status, r.tool_calls) for r in rows] == [(1, "phase1_failed", 1), (1, "complete", 2)]


def test_2_two_ends_after_one_start_split_by_the_first_end_and_the_retry_prompt_is_phase_1():
    lifecycle = [start(1, "10:00:00"), end(1, "10:10:00", "phase1_failed"), end(1, "10:20:00", "complete")]
    cli_events = [prompt("10:01:00"), tool("10:05:00"), prompt("10:12:00"), tool("10:15:00")]
    rows = build_rollup(lifecycle, cli_events)
    assert [(r.status, r.tool_calls, r.phases) for r in rows] == [("phase1_failed", 1, 1), ("complete", 1, 1)]
    prompts = [e for e in build_feed(lifecycle, cli_events) if e.kind == "prompt"]
    assert [e.phase for e in prompts] == [1, 1]


# ---- 3 ----------------------------------------------------------------------------------------


def test_3_duration_is_the_ends_own_value_or_none():
    windows = milestone_windows(
        [start(1, "10:00:00"), end(1, "10:01:00", duration=300), start(2, "11:00:00"), end(2, "11:05:00")]
    )
    assert windows[0].duration_s == 300.0
    assert isinstance(windows[0].duration_s, float)
    assert windows[1].duration_s is None


# ---- 4 ----------------------------------------------------------------------------------------


def test_4_an_errored_result_counts_and_emits_while_a_successful_one_emits_nothing():
    lifecycle = [start(1, "10:00:00"), end(1, "10:10:00")]
    cli_events = [tool("10:01:00"), result("10:01:01", False), tool("10:02:00"), result("10:02:01", True)]
    feed = build_feed(lifecycle, cli_events)
    ticks = [e for e in feed if e.kind == "tool"]
    assert [e.is_error for e in ticks] == [False, False, True]
    assert build_rollup(lifecycle, cli_events)[0].errors == 1
    assert build_rollup(lifecycle, cli_events)[0].tool_calls == 2


# ---- 5 ----------------------------------------------------------------------------------------


def test_5_phase_is_the_window_ordinal_capped_at_3_by_timestamp():
    lifecycle = [start(1, "10:00:00"), end(1, "11:00:00", "phase1_failed"), end(1, "12:00:00")]
    cli_events = [prompt("10:30:00"), prompt("10:20:00"), prompt("10:40:00"), prompt("10:50:00"), prompt("11:30:00")]
    prompts = [e for e in build_feed(lifecycle, cli_events) if e.kind == "prompt"]
    assert [(e.ts, e.phase) for e in prompts] == [
        (dt("10:20:00"), 1),
        (dt("10:30:00"), 2),
        (dt("10:40:00"), 3),
        (dt("10:50:00"), 3),
        (dt("11:30:00"), 1),
    ]


def test_5_a_prompt_outside_every_window_has_no_phase():
    lifecycle = [start(1, "10:00:00"), end(1, "10:10:00"), start(2, "10:30:00"), end(2, "10:40:00")]
    feed = build_feed(lifecycle, [prompt("10:20:00"), prompt("10:35:00")], from_start=True)
    assert [e.phase for e in feed if e.kind == "prompt"] == [None, 1]
    assert attribute_milestone(dt("10:20:00"), milestone_windows(lifecycle)) is None


# ---- 6 ----------------------------------------------------------------------------------------


def test_6_records_without_a_timestamp_are_in_neither_feed_nor_rollup():
    lifecycle = [
        {"event_type": "MILESTONE_START", "milestone_index": 7},
        start(1, "10:00:00"),
        end(1, "10:10:00"),
    ]
    stamped = tool("10:05:00", "Stamped")
    bare = {"type": "tool_use", "tool_name": "Bare"}
    feed = build_feed(lifecycle, [stamped, bare], from_start=True)
    assert [e.label for e in feed if e.kind == "tool"] == ["Stamped"]
    assert [e.milestone for e in feed if e.kind == "milestone_start"] == [1]
    rows = build_rollup(lifecycle, [stamped, bare])
    assert [(r.index, r.tool_calls) for r in rows] == [(1, 1)]


# ---- 7 ----------------------------------------------------------------------------------------


def test_7_a_malformed_trailing_line_is_skipped(tmp_path):
    path = tmp_path / "log.jsonl"
    path.write_text('{"a": 1}\n\n{"b": 2}\n{"c": ')
    assert _read_jsonl(path) == [{"a": 1}, {"b": 2}]
    assert _read_jsonl(tmp_path / "missing.jsonl") == []


# ---- 8 ----------------------------------------------------------------------------------------


def make_build(tmp_path, lifecycle, cli_events, thread="abc"):
    build = tmp_path / "data" / "b1"
    write_jsonl(build / ".claude" / f"{thread}.jsonl", lifecycle)
    write_jsonl(build / ".claude" / "claude_code_events.jsonl", cli_events)
    return build


def test_8_once_renders_one_snapshot_and_returns_0(tmp_path):
    build = make_build(tmp_path, [start(1, "10:00:00"), end(1, "10:10:00")], [tool("10:05:00", "SnapTool")])
    console, buffer = make_console()

    async def no_sleep(_):
        raise AssertionError("once never sleeps")

    assert asyncio.run(follow(build, once=True, console=console, sleep=no_sleep)) == 0
    out = buffer.getvalue()
    assert "SnapTool" in out
    assert "rollup" in out
    assert "M1 complete" in out


# ---- 9 ----------------------------------------------------------------------------------------


def test_9_a_real_sigint_while_polling_renders_the_rollup_and_returns_0(tmp_path):
    build = make_build(tmp_path, [start(1, "10:00:00")], [tool("10:05:00")])
    console, buffer = make_console()
    polls = []

    async def sleep(_):
        polls.append(1)
        signal.raise_signal(signal.SIGINT)

    assert asyncio.run(follow(build, console=console, sleep=sleep)) == 0
    assert polls
    assert "rollup" in buffer.getvalue()


def test_9_a_keyboard_interrupt_from_sleep_renders_the_rollup_and_returns_0(tmp_path):
    build = make_build(tmp_path, [start(1, "10:00:00")], [tool("10:05:00")])
    console, buffer = make_console()

    async def sleep(_):
        raise KeyboardInterrupt

    assert asyncio.run(follow(build, console=console, sleep=sleep)) == 0
    assert "rollup" in buffer.getvalue()


# ---- 10 ---------------------------------------------------------------------------------------


def test_10_a_missing_thread_log_exits_2_naming_it_and_renders_nothing(tmp_path, capsys):
    root = tmp_path / "fw"
    write_jsonl(root / "data" / "b1" / ".claude" / "other.jsonl", [start(1, "10:00:00")])
    assert cli.main(["--framework-root", str(root), "follow", "b1", "--once", "--thread", "t9"]) == 2
    captured = capsys.readouterr()
    assert "t9.jsonl" in captured.err
    assert "rollup" not in captured.out


def test_10_resolve_raises_for_each_missing_source(tmp_path):
    build = tmp_path / "b"
    write_jsonl(build / ".claude" / "other.jsonl", [])
    with pytest.raises(FileNotFoundError, match="t9.jsonl"):
        resolve_event_sources(build, "t9")
    bare = tmp_path / "bare"
    bare.mkdir()
    with pytest.raises(FileNotFoundError):
        resolve_event_sources(bare)
    only_cli = tmp_path / "only-cli"
    write_jsonl(only_cli / ".claude" / "claude_code_events.jsonl", [])
    with pytest.raises(FileNotFoundError):
        resolve_event_sources(only_cli)


def test_10_the_command_runs_through_main_and_reads_the_build(tmp_path, capsys):
    root = tmp_path / "fw"
    make_build(root, [start(1, "10:00:00"), end(1, "10:10:00")], [tool("10:05:00", "ViaMain")])
    assert cli.main(["--framework-root", str(root), "follow", "b1", "--once"]) == 0
    out = capsys.readouterr().out
    assert "ViaMain" in out and "rollup" in out


# ---- 11 ---------------------------------------------------------------------------------------


def test_11_a_nested_payload_index_opens_no_window():
    nested = {"event_type": "MILESTONE_START", "timestamp": at("10:00:00"), "payload": {"milestone_index": 1}}
    assert milestone_windows([nested]) == []


# ---- 12 ---------------------------------------------------------------------------------------


def test_12_an_explicit_thread_resolves_to_its_log_by_value(tmp_path):
    build = tmp_path / "b"
    write_jsonl(build / ".claude" / "abc.jsonl", [])
    write_jsonl(build / ".claude" / "claude_code_events.jsonl", [])
    assert resolve_event_sources(build, "abc") == (
        build / ".claude" / "claude_code_events.jsonl",
        build / ".claude" / "abc.jsonl",
    )


def test_12_with_no_thread_the_newest_non_cli_log_is_chosen(tmp_path):
    build = tmp_path / "b"
    write_jsonl(build / ".claude" / "old.jsonl", [])
    write_jsonl(build / ".claude" / "new.jsonl", [])
    write_jsonl(build / ".claude" / "claude_code_events.jsonl", [])
    import os

    os.utime(build / ".claude" / "old.jsonl", (1000, 1000))
    os.utime(build / ".claude" / "new.jsonl", (2000, 2000))
    os.utime(build / ".claude" / "claude_code_events.jsonl", (3000, 3000))
    assert resolve_event_sources(build)[1] == build / ".claude" / "new.jsonl"


# ---- 13 ---------------------------------------------------------------------------------------


def test_13_a_label_is_printed_as_written_never_parsed_as_markup():
    feed = build_feed([start(1, "10:00:00")], [tool("10:01:00", "[bold]x[/bold]")])
    console, buffer = make_console()
    render_feed(feed, console)
    assert "[bold]x[/bold]" in buffer.getvalue()


def test_13_a_status_in_the_rollup_is_escaped_too():
    rows = build_rollup([start(1, "10:00:00"), end(1, "10:01:00", "[/bold]")], [])
    console, buffer = make_console()
    render_rollup(rows, console)
    assert "[/bold]" in buffer.getvalue()


# ---- 14 ---------------------------------------------------------------------------------------


def test_14_each_event_prints_once_though_a_later_record_moves_it_to_another_window(tmp_path):
    lifecycle_path_records = [start(1, "10:00:10"), end(1, "10:00:20", "phase1_failed")]
    cli_events = [tool("10:00:15", "ToolAlpha"), tool("10:00:30", "ToolBravo")]
    build = make_build(tmp_path, lifecycle_path_records, cli_events)
    lifecycle_file = build / ".claude" / "abc.jsonl"
    console, buffer = make_console()
    calls = []

    async def sleep(_):
        calls.append(1)
        if len(calls) == 1:
            with lifecycle_file.open("a") as handle:
                handle.write(json.dumps(end(1, "10:00:40", "complete")) + "\n")
        elif len(calls) == 3:
            raise KeyboardInterrupt

    assert asyncio.run(follow(build, console=console, sleep=sleep)) == 0
    out = buffer.getvalue()
    assert out.count("ToolAlpha") == 1
    assert out.count("ToolBravo") == 1
    assert "complete" in out
    rows = build_rollup(_read_jsonl(lifecycle_file), cli_events)
    assert [(r.status, r.tool_calls) for r in rows] == [("phase1_failed", 1), ("complete", 1)]


def test_14_an_event_appended_between_polls_prints_on_the_next_poll(tmp_path):
    build = make_build(tmp_path, [start(1, "10:00:00")], [tool("10:00:05", "First")])
    cli_file = build / ".claude" / "claude_code_events.jsonl"
    console, buffer = make_console()
    calls = []

    async def sleep(_):
        calls.append(1)
        if len(calls) == 1:
            with cli_file.open("a") as handle:
                handle.write(json.dumps(tool("10:00:06", "Second")) + "\n")
        else:
            raise KeyboardInterrupt

    asyncio.run(follow(build, console=console, sleep=sleep))
    out = buffer.getvalue()
    assert out.count("First") == 1 and out.count("Second") == 1


# ---- 15 ---------------------------------------------------------------------------------------


@pytest.fixture
def kolkata():
    import os

    previous = os.environ.get("TZ")
    os.environ["TZ"] = "Asia/Kolkata"
    time.tzset()
    yield
    if previous is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = previous
    time.tzset()


def test_15_the_clock_is_the_hosts_local_zone(kolkata):
    feed = build_feed(
        [{"event_type": "MILESTONE_START", "timestamp": "2026-01-01T10:00:00Z", "milestone_index": 1}],
        [{"type": "tool_use", "timestamp": "2026-01-01T10:01:07Z", "tool_name": "Bash"}],
    )
    console, buffer = make_console()
    render_feed(feed, console)
    first, second = buffer.getvalue().splitlines()
    assert first.split()[:2] == ["15:30:00", "M1"]
    assert second.split()[:2] == ["15:31:07", "M1"]
    assert "10:00:00" not in buffer.getvalue()
    assert "10:01:07" not in buffer.getvalue()


# ---- registration -----------------------------------------------------------------------------


def test_follow_flags_parse_and_reach_follow(tmp_path, monkeypatch):
    root = tmp_path / "fw"
    (root / "data" / "b1").mkdir(parents=True)
    seen = {}

    async def fake(project_dir, **kwargs):
        seen["dir"] = project_dir
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(core, "follow", fake)
    argv = ["--framework-root", str(root), "follow", "b1", "--thread", "t", "--once", "--from-start", "--poll", "0.5"]
    assert cli.main(argv) == 0
    assert seen == {
        "dir": root.resolve() / "data" / "b1",
        "thread": "t",
        "poll_s": 0.5,
        "once": True,
        "from_start": True,
    }
