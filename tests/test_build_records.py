from pathlib import Path

from delta_console import build_records
from delta_console.build_records import (
    CLOSE_PACKET_TRAILER,
    SUPERSEDED_BY_TRAILER,
    accepted_fail,
    gate_result,
    planned_stems,
    satellite_gate_report,
    satellite_root,
)


def write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_trailer_constants():
    assert CLOSE_PACKET_TRAILER == "Close-Packet"
    assert SUPERSEDED_BY_TRAILER == "Superseded-By"


# --- §4.2.1 1: satellite_root ---------------------------------------------------------------


def test_source_record_is_path_of_stripped_text(tmp_path):
    write(tmp_path / ".ai" / "source_root", "  /some/where \n")
    assert satellite_root(tmp_path) == Path("/some/where")


def test_source_record_wins_even_with_compose_file(tmp_path):
    write(tmp_path / ".ai" / "source_root", "/some/where\n")
    write(tmp_path / "docker-compose.yml")
    assert satellite_root(tmp_path) == Path("/some/where")


def test_whitespace_record_is_no_record_never_empty_path(tmp_path):
    write(tmp_path / ".ai" / "source_root", "  \n")
    assert satellite_root(tmp_path) is None
    assert satellite_root(tmp_path) != Path("")


def test_whitespace_record_falls_to_legacy_rule(tmp_path):
    write(tmp_path / ".ai" / "source_root", "  \n")
    write(tmp_path / "blueprints/personas/CONSOLE_ARCHITECT.md")
    assert satellite_root(tmp_path) == build_records.console_root()


def test_legacy_console_build_is_console_root(tmp_path):
    write(tmp_path / "blueprints/personas/CONSOLE_ARCHITECT.md")
    result = satellite_root(tmp_path)
    assert result == build_records.console_root()
    assert result != tmp_path


def test_legacy_console_build_with_compose_file_is_none(tmp_path):
    write(tmp_path / "blueprints/personas/CONSOLE_ARCHITECT.md")
    write(tmp_path / "docker-compose.yml")
    assert satellite_root(tmp_path) is None


def test_project_architect_alone_names_none(tmp_path):
    write(tmp_path / "blueprints/personas/PROJECT_ARCHITECT.md")
    assert satellite_root(tmp_path) is None


def test_empty_build_names_none(tmp_path):
    assert satellite_root(tmp_path) is None


def test_console_root_is_the_checkout_by_default():
    import importlib

    fresh = importlib.reload(build_records)
    try:
        assert (fresh.console_root() / "delta_console" / "build_records.py").is_file()
    finally:
        importlib.reload(build_records)


def test_console_root_fixture_is_an_empty_tree_and_not_tmp_path(tmp_path):
    root = build_records.console_root()
    assert root.is_dir() and list(root.iterdir()) == []
    assert root != tmp_path and tmp_path not in root.parents


def test_satellite_gate_report_path():
    assert satellite_gate_report(Path("/sat"), "Core", "console-1-1") == Path(
        "/sat/.ai/reports/GATE_Core_console-1-1.md"
    )


# --- §4.2.1 2: planned_stems ----------------------------------------------------------------


def test_planned_stems_sorted_and_ignores_root_files(tmp_path):
    ms = tmp_path / ".ai" / "milestones"
    write(ms / "MILESTONE_PLAN_Zeta.md")
    write(ms / "MILESTONE_PLAN_Alpha.md")
    write(ms / "MILESTONE_1.md")
    write(tmp_path / "MILESTONE_PLAN_Root.md")
    assert planned_stems(tmp_path) == ["Alpha", "Zeta"]


def test_planned_stems_without_milestones_dir(tmp_path):
    write(tmp_path / "MILESTONE_PLAN_Root.md")
    assert planned_stems(tmp_path) == []


# --- §4.2.1 3: gate_result ------------------------------------------------------------------


def test_gate_result_reads_word_after_bold_label():
    assert gate_result("# Report\n\n**Overall Result:** FAIL\n") == "FAIL"
    assert gate_result("**Overall Result:** PASS") == "PASS"


def test_gate_result_unreadable_without_line_or_bold():
    assert gate_result("nothing here") == "UNREADABLE"
    assert gate_result("Overall Result: PASS") == "UNREADABLE"
    assert gate_result("") == "UNREADABLE"


# --- §4.2.1 4: accepted_fail ----------------------------------------------------------------


def test_accepted_fail_returns_stripped_reason():
    assert accepted_fail("x\n**Accepted by the Operator:**   flaky network  \ny") == "flaky network"


def test_accepted_fail_none_without_line():
    assert accepted_fail("no such line") is None


def test_accepted_fail_none_for_empty_dash_or_emdash():
    for reason in ("", "   ", "-", " - ", "—", "—  "):
        assert accepted_fail(f"**Accepted by the Operator:** {reason}\n") is None
