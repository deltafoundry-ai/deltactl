"""`follow`: windows, attribution, feed, rollup, rendering and the polling tail (§7.1 [Follow])."""

import asyncio
import io
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone

import pytest
from rich.console import Console

from delta_console import follow as fl


def T(hms: str, day: str = "2026-01-01") -> str:
    return f"{day}T{hms}Z"


def dt(hms: str) -> datetime:
    return datetime.fromisoformat(T(hms))


def start(idx, hms):
    return {"event_type": "MILESTONE_START", "timestamp": T(hms), "milestone_index": idx}


def end(idx, hms, status="complete", **extra):
    return {
        "event_type": "MILESTONE_END",
        "timestamp": T(hms),
        "milestone_index": idx,
        "status": status,
        **extra,
    }


def tool(hms, name="Bash"):
    return {"type": "tool_use", "timestamp": T(hms), "tool_name": name}


def result(hms, name="Bash", is_error=False):
    return {"type": "tool_result", "timestamp": T(hms), "tool_name": name, "is_error": is_error}


def prompt(hms):
    return {"type": "user_prompt_submit", "timestamp": T(hms)}


def make_console():
    buffer = io.StringIO()
    return Console(file=buffer, width=200, force_terminal=False, color_system=None), buffer


def write_jsonl(path, records, raw_tail=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records) + raw_tail, encoding="utf-8")


# 1 ---------------------------------------------------------------------------------------------


def test_follow_1_attribution_and_history_trim():
    lifecycle = [start(1, "10:00:10"), end(1, "10:00:50"), start(2, "10:01:00")]
    cli = [tool("10:00:05", "Early"), tool("10:00:20", "InOne"), tool("10:01:30", "InTwo")]
    feed = fl.build_feed(lifecycle, cli)
    assert [e.label for e in feed if e.kind == "tool"] == ["InOne", "InTwo"]
    assert {e.label: e.milestone for e in feed if e.kind == "tool"} == {"InOne": 1, "InTwo": 2}
    full = fl.build_feed(lifecycle, cli, from_start=True)
    assert [e.label for e in full if e.kind == "tool"] == ["Early", "InOne", "InTwo"]
    assert [e for e in full if e.label == "Early"][0].milestone is None


def test_follow_1_no_start_drops_nothing():
    feed = fl.build_feed([], [tool("10:00:00", "A"), tool("10:00:01", "B")])
    assert [e.label for e in feed] == ["A", "B"]


def test_follow_1_feed_is_sorted_across_sources():
    lifecycle = [start(1, "10:00:00"), end(1, "10:00:30")]
    cli = [tool("10:00:20", "T2"), tool("10:00:10", "T1")]
    feed = fl.build_feed(lifecycle, cli)
    assert [(e.kind, e.label) for e in feed] == [
        ("milestone_start", ""),
        ("tool", "T1"),
        ("tool", "T2"),
        ("milestone_end", "complete"),
    ]


# 2 ---------------------------------------------------------------------------------------------


def test_follow_2_retry_with_start_before_each_end():
    lifecycle = [
        start(1, "10:00:00"),
        end(1, "10:01:00", "phase1_failed"),
        start(1, "10:02:00"),
        end(1, "10:03:00", "complete"),
    ]
    rows = fl.build_rollup(lifecycle, [])
    assert [(r.index, r.status) for r in rows] == [(1, "phase1_failed"), (1, "complete")]


def test_follow_2_retry_with_one_start_before_both_ends():
    lifecycle = [
        start(1, "10:00:00"),
        end(1, "10:01:00", "phase1_failed"),
        end(1, "10:03:00", "complete"),
    ]
    cli = [
        prompt("10:00:10"),
        prompt("10:00:20"),
        tool("10:00:30", "Before"),
        tool("10:02:00", "After"),
        prompt("10:02:10"),
    ]
    rows = fl.build_rollup(lifecycle, cli)
    assert [(r.status, r.tool_calls, r.phases) for r in rows] == [
        ("phase1_failed", 1, 2),
        ("complete", 1, 1),
    ]
    feed = fl.build_feed(lifecycle, cli)
    retry_prompt = [e for e in feed if e.kind == "prompt"][-1]
    assert retry_prompt.phase == 1


def test_follow_2_event_belongs_to_first_window_containing_it():
    lifecycle = [start(1, "10:00:00"), end(1, "10:01:00", "a"), end(1, "10:03:00", "b")]
    at_boundary = [tool("10:01:00")]
    rows = fl.build_rollup(lifecycle, at_boundary)
    assert [r.tool_calls for r in rows] == [1, 0]


# 3 ---------------------------------------------------------------------------------------------


def test_follow_3_duration_verbatim_and_none_when_absent():
    lifecycle = [
        start(1, "10:00:00"),
        end(1, "10:00:07", duration_seconds=300),
        start(2, "10:01:00"),
        end(2, "10:05:00"),
    ]
    windows = fl.milestone_windows(lifecycle)
    assert windows[0].duration_s == 300.0
    assert isinstance(windows[0].duration_s, float)
    assert windows[1].duration_s is None


def test_follow_3_unclosed_window_is_open():
    windows = fl.milestone_windows([start(1, "10:00:00")])
    assert (windows[0].end, windows[0].status, windows[0].duration_s) == (None, "", None)


def test_follow_3_end_without_start_makes_no_window():
    assert fl.milestone_windows([end(1, "10:00:00")]) == []


# 4 ---------------------------------------------------------------------------------------------


def test_follow_4_error_result_emits_and_counts_success_does_not():
    lifecycle = [start(1, "10:00:00"), end(1, "10:01:00")]
    cli = [
        tool("10:00:10", "Bash"),
        result("10:00:11", "Bash", is_error=False),
        tool("10:00:20", "Edit"),
        result("10:00:21", "Edit", is_error=True),
    ]
    feed = fl.build_feed(lifecycle, cli)
    ticks = [(e.label, e.is_error) for e in feed if e.kind == "tool"]
    assert ticks == [("Bash", False), ("Edit", False), ("Edit", True)]
    row = fl.build_rollup(lifecycle, cli)[0]
    assert (row.tool_calls, row.errors) == (2, 1)


# 5 ---------------------------------------------------------------------------------------------


def test_follow_5_phase_is_ordinal_capped_at_three():
    lifecycle = [start(1, "10:00:00"), end(1, "10:10:00")]
    cli = [prompt(f"10:0{n}:00") for n in range(1, 6)]
    phases = [e.phase for e in fl.build_feed(lifecycle, cli) if e.kind == "prompt"]
    assert phases == [1, 2, 3, 3, 3]


def test_follow_5_out_of_order_prompts_count_by_timestamp():
    lifecycle = [start(1, "10:00:00"), end(1, "11:00:00")]
    cli = [prompt("10:30:00"), prompt("10:20:00")]
    feed = [e for e in fl.build_feed(lifecycle, cli) if e.kind == "prompt"]
    assert [(e.ts, e.phase) for e in feed] == [(dt("10:20:00"), 1), (dt("10:30:00"), 2)]


def test_follow_5_retry_window_restarts_and_outside_prompts_have_no_phase():
    lifecycle = [
        start(1, "10:10:00"),
        end(1, "10:20:00", "phase1_failed"),
        end(1, "10:40:00", "complete"),
    ]
    cli = [
        prompt("10:00:00"),  # before the first window
        prompt("10:11:00"),
        prompt("10:12:00"),
        prompt("10:30:00"),  # the retry's window only
    ]
    feed = fl.build_feed(lifecycle, cli, from_start=True)
    assert [(e.ts, e.phase) for e in feed if e.kind == "prompt"] == [
        (dt("10:00:00"), None),
        (dt("10:11:00"), 1),
        (dt("10:12:00"), 2),
        (dt("10:30:00"), 1),
    ]


def test_follow_5_prompt_between_two_windows_has_no_phase():
    lifecycle = [start(1, "10:00:00"), end(1, "10:01:00"), start(2, "10:05:00")]
    feed = fl.build_feed(lifecycle, [prompt("10:03:00")])
    assert [e.phase for e in feed if e.kind == "prompt"] == [None]


# 6 ---------------------------------------------------------------------------------------------


def test_follow_6_records_without_timestamp_are_omitted():
    lifecycle = [
        {"event_type": "MILESTONE_START", "milestone_index": 1},
        start(2, "10:00:00"),
        end(2, "10:05:00"),
    ]
    cli = [{"type": "tool_use", "tool_name": "NoClock"}, tool("10:01:00", "Clocked")]
    feed = fl.build_feed(lifecycle, cli, from_start=True)
    assert [e.label for e in feed if e.kind == "tool"] == ["Clocked"]
    assert [e.milestone for e in feed if e.kind == "milestone_start"] == [2]
    rows = fl.build_rollup(lifecycle, cli)
    assert [(r.index, r.tool_calls) for r in rows] == [(2, 1)]


# 7 ---------------------------------------------------------------------------------------------


def test_follow_7_read_jsonl_skips_malformed_blank_and_missing(tmp_path):
    path = tmp_path / "log.jsonl"
    path.write_text('{"a": 1}\n\n   \n{"b": 2}\n{"c": ', encoding="utf-8")
    assert fl._read_jsonl(path) == [{"a": 1}, {"b": 2}]
    assert fl._read_jsonl(tmp_path / "missing.jsonl") == []


# 8 ---------------------------------------------------------------------------------------------


def _build_dir(tmp_path, lifecycle, cli, thread="t1"):
    build = tmp_path / "build"
    write_jsonl(build / ".claude" / f"{thread}.jsonl", lifecycle)
    write_jsonl(build / ".claude" / "claude_code_events.jsonl", cli)
    return build


def test_follow_8_once_renders_snapshot_and_returns_zero(tmp_path):
    build = _build_dir(
        tmp_path,
        [start(1, "10:00:00"), end(1, "10:02:00", duration_seconds=120)],
        [tool("10:01:00", "Grep")],
    )
    console, buffer = make_console()

    async def never(_):
        raise AssertionError("once must not sleep")

    rc = asyncio.run(fl.follow(build, once=True, console=console, sleep=never))
    out = buffer.getvalue()
    assert rc == 0
    assert "Grep" in out
    assert "120.0" in out


# 9 ---------------------------------------------------------------------------------------------


def test_follow_9_real_sigint_returns_zero_with_rollup(tmp_path):
    build = _build_dir(
        tmp_path, [start(1, "10:00:00"), end(1, "10:02:00")], [tool("10:01:00", "Grep")]
    )
    console, buffer = make_console()
    calls = []

    async def sleep(seconds):
        calls.append(seconds)
        signal.raise_signal(signal.SIGINT)
        await asyncio.sleep(1)

    rc = asyncio.run(fl.follow(build, poll_s=0.25, console=console, sleep=sleep))
    assert rc == 0
    assert calls == [0.25]
    assert "milestone rollup" in buffer.getvalue()


def test_follow_9_keyboard_interrupt_from_sleep_returns_zero_with_rollup(tmp_path):
    build = _build_dir(tmp_path, [start(1, "10:00:00")], [])
    console, buffer = make_console()

    async def sleep(seconds):
        raise KeyboardInterrupt

    assert asyncio.run(fl.follow(build, console=console, sleep=sleep)) == 0
    assert "milestone rollup" in buffer.getvalue()


# 10 --------------------------------------------------------------------------------------------


def _run_main(root, *args):
    env = {**os.environ, "DELTA_FRAMEWORK_ROOT": str(root)}
    return subprocess.run(
        [sys.executable, "-m", "delta_console.cli", *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_follow_10_missing_thread_exits_two_and_renders_nothing(tmp_path):
    root = tmp_path / "root"
    build = root / "data" / "b1"
    write_jsonl(build / ".claude" / "other.jsonl", [start(1, "10:00:00")])
    write_jsonl(build / ".claude" / "claude_code_events.jsonl", [tool("10:00:01")])
    done = _run_main(root, "follow", "b1", "--once", "--thread", "wanted")
    assert done.returncode == 2
    assert "wanted.jsonl" in done.stderr
    assert "rollup" not in done.stdout
    assert done.stdout == ""
    with pytest.raises(FileNotFoundError):
        fl.resolve_event_sources(build, "wanted")


def test_follow_10_no_thread_without_lifecycle_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        fl.resolve_event_sources(tmp_path / "nothing")
    only_cli = tmp_path / "only"
    write_jsonl(only_cli / ".claude" / "claude_code_events.jsonl", [])
    with pytest.raises(FileNotFoundError):
        fl.resolve_event_sources(only_cli)


def test_follow_10_cli_once_renders_through_main_with_every_flag(tmp_path):
    root = tmp_path / "root"
    build = root / "data" / "b1"
    write_jsonl(build / ".claude" / "t1.jsonl", [start(1, "10:00:00"), end(1, "10:01:00")])
    write_jsonl(build / ".claude" / "claude_code_events.jsonl", [tool("10:00:30", "Glob")])
    done = _run_main(
        root, "follow", "b1", "--once", "--from-start", "--thread", "t1", "--poll", "0.5"
    )
    assert done.returncode == 0, done.stderr
    assert "Glob" in done.stdout
    assert "milestone rollup" in done.stdout


# 11 --------------------------------------------------------------------------------------------


def test_follow_11_nested_payload_opens_no_window():
    nested = {
        "event_type": "MILESTONE_START",
        "timestamp": T("10:00:00"),
        "payload": {"milestone_index": 1},
    }
    assert fl.milestone_windows([nested]) == []


# 12 --------------------------------------------------------------------------------------------


def test_follow_12_explicit_thread_resolves_by_value(tmp_path):
    build = tmp_path / "build"
    write_jsonl(build / ".claude" / "abc.jsonl", [])
    write_jsonl(build / ".claude" / "zzz-newer.jsonl", [])
    write_jsonl(build / ".claude" / "claude_code_events.jsonl", [])
    os.utime(build / ".claude" / "zzz-newer.jsonl", (time.time() + 50, time.time() + 50))
    assert fl.resolve_event_sources(build, "abc") == (
        build / ".claude" / "claude_code_events.jsonl",
        build / ".claude" / "abc.jsonl",
    )
    # and with no thread the newest lifecycle file wins, never the cli-events file
    assert fl.resolve_event_sources(build)[1] == build / ".claude" / "zzz-newer.jsonl"


# 13 --------------------------------------------------------------------------------------------


def test_follow_13_labels_are_escaped():
    console, buffer = make_console()
    event = fl.FollowEvent(kind="tool", milestone=1, label="[bold]x[/bold]", ts=dt("10:00:00"))
    ending = fl.FollowEvent(
        kind="milestone_end", milestone=1, label="[red]bad[/red", ts=dt("10:00:01")
    )
    fl.render_feed([event, ending], console)
    out = buffer.getvalue()
    assert "[bold]x[/bold]" in out
    assert "[red]bad[/red" in out


def test_follow_13_rollup_status_is_escaped():
    console, buffer = make_console()
    fl.render_rollup([fl.MilestoneRollup(1, "[bold]s[/bold]", None, 0, 0, 0)], console)
    assert "[bold]s[/bold]" in buffer.getvalue()


def test_follow_13_rollup_columns_and_dash_for_missing_duration():
    console, buffer = make_console()
    fl.render_rollup(
        [fl.MilestoneRollup(1, "complete", None, 4, 2, 3), fl.MilestoneRollup(2, "x", 9.0, 0, 0, 0)],
        console,
    )
    out = buffer.getvalue()
    assert "-" in out and "9.0" in out and "complete" in out


# 14 --------------------------------------------------------------------------------------------


def test_follow_14_each_event_printed_once_across_retry_reattribution(tmp_path):
    build = tmp_path / "build"
    life = build / ".claude" / "t1.jsonl"
    cli_path = build / ".claude" / "claude_code_events.jsonl"
    write_jsonl(life, [start(1, "10:00:10"), end(1, "10:00:20", "phase1_failed")])
    write_jsonl(cli_path, [tool("10:00:15", "ToolAlpha"), tool("10:00:30", "ToolBravo")])
    console, buffer = make_console()
    ticks = []

    async def sleep(seconds):
        ticks.append(seconds)
        if len(ticks) == 1:
            write_jsonl(
                life,
                [
                    start(1, "10:00:10"),
                    end(1, "10:00:20", "phase1_failed"),
                    end(1, "10:00:40", "complete"),
                ],
            )
        elif len(ticks) == 3:
            raise KeyboardInterrupt
        await asyncio.sleep(0)

    rc = asyncio.run(fl.follow(build, console=console, sleep=sleep, from_start=True))
    out = buffer.getvalue()
    assert rc == 0
    assert out.count("ToolAlpha") == 1
    assert out.count("ToolBravo") == 1
    # the retry's END is a new event, printed once as well
    assert out.count("milestone ended: complete") == 1


def test_follow_14_events_appended_between_polls_are_printed(tmp_path):
    build = tmp_path / "build"
    life = build / ".claude" / "t1.jsonl"
    cli_path = build / ".claude" / "claude_code_events.jsonl"
    write_jsonl(life, [start(1, "10:00:00")])
    write_jsonl(cli_path, [tool("10:00:05", "First")])
    console, buffer = make_console()
    ticks = []

    async def sleep(seconds):
        ticks.append(seconds)
        if len(ticks) == 1:
            write_jsonl(cli_path, [tool("10:00:05", "First"), tool("10:00:06", "Second")])
        else:
            raise KeyboardInterrupt

    asyncio.run(fl.follow(build, console=console, sleep=sleep))
    out = buffer.getvalue()
    assert out.count("First") == 1
    assert out.count("Second") == 1


def test_follow_14_two_identical_ticks_both_print(tmp_path):
    build = _build_dir(
        tmp_path, [start(1, "10:00:00")], [tool("10:00:05", "Same"), tool("10:00:05", "Same")]
    )
    console, buffer = make_console()

    async def sleep(seconds):
        raise KeyboardInterrupt

    asyncio.run(fl.follow(build, console=console, sleep=sleep))
    assert buffer.getvalue().count("Same") == 2


# 15 --------------------------------------------------------------------------------------------


@pytest.fixture
def kolkata(monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("no tzset on this platform")
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_follow_15_timestamps_are_local_time(kolkata):
    lifecycle = [start(1, "10:00:00"), end(1, "10:05:00")]
    feed = fl.build_feed(lifecycle, [tool("10:01:07", "Bash")])
    console, buffer = make_console()
    fl.render_feed(feed, console)
    lines = buffer.getvalue().splitlines()
    assert lines[0].split()[:2] == ["15:30:00", "M1"]
    assert lines[1].split()[:2] == ["15:31:07", "M1"]
    assert "10:00:00" not in buffer.getvalue()
    assert "10:01:07" not in buffer.getvalue()


def test_follow_15_naive_utc_instant_converts(kolkata):
    # an aware UTC datetime built directly, not parsed from a log
    ts = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    console, buffer = make_console()
    fl.render_feed([fl.FollowEvent("stop", None, "", ts)], console)
    assert buffer.getvalue().split()[0] == "15:30:00"
