"""build_records: pure readers of a build's records."""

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


def _write(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_trailer_names():
    assert CLOSE_PACKET_TRAILER == "Close-Packet"
    assert SUPERSEDED_BY_TRAILER == "Superseded-By"


def test_satellite_root_reads_the_source_record_even_with_a_compose_file(tmp_path):
    _write(tmp_path / ".ai" / "source_root", "  /sat-root-a\n")
    _write(tmp_path / "docker-compose.yml")
    assert satellite_root(tmp_path) == Path("/sat-root-a")


def test_satellite_root_whitespace_record_is_no_record(tmp_path):
    _write(tmp_path / ".ai" / "source_root", "  \n")
    assert satellite_root(tmp_path) is None
    assert satellite_root(tmp_path) != Path("")


def test_satellite_root_whitespace_record_falls_through_to_legacy_persona(tmp_path):
    _write(tmp_path / ".ai" / "source_root", "  \n")
    _write(tmp_path / "blueprints" / "personas" / "CONSOLE_ARCHITECT.md")
    assert satellite_root(tmp_path) == build_records.console_root()


def test_satellite_root_legacy_persona_without_compose_is_console_root(tmp_path):
    _write(tmp_path / "blueprints" / "personas" / "CONSOLE_ARCHITECT.md")
    assert satellite_root(tmp_path) == build_records.console_root()


def test_satellite_root_legacy_persona_with_compose_is_none(tmp_path):
    _write(tmp_path / "blueprints" / "personas" / "CONSOLE_ARCHITECT.md")
    _write(tmp_path / "docker-compose.yml")
    assert satellite_root(tmp_path) is None


def test_satellite_root_project_architect_alone_names_none(tmp_path):
    _write(tmp_path / "blueprints" / "personas" / "PROJECT_ARCHITECT.md")
    assert satellite_root(tmp_path) is None


def test_satellite_root_bare_build_is_none(tmp_path):
    assert satellite_root(tmp_path) is None


def test_conftest_isolates_console_root(tmp_path):
    root = build_records.console_root()
    assert root.is_dir()
    assert list(root.iterdir()) == []
    assert tmp_path not in root.parents


def test_satellite_gate_report_path():
    assert satellite_gate_report(Path("/sat-x"), "S1", "b-1") == Path("/sat-x/.ai/reports/GATE_S1_b-1.md")


def test_planned_stems_sorted_from_milestones_dir(tmp_path):
    ms = tmp_path / ".ai" / "milestones"
    _write(ms / "MILESTONE_PLAN_zeta.md")
    _write(ms / "MILESTONE_PLAN_alpha.md")
    _write(ms / "MILESTONE_1.md")
    assert planned_stems(tmp_path) == ["alpha", "zeta"]


def test_planned_stems_ignores_build_root_plan(tmp_path):
    _write(tmp_path / "MILESTONE_PLAN_root.md")
    _write(tmp_path / ".ai" / "milestones" / "MILESTONE_PLAN_real.md")
    assert planned_stems(tmp_path) == ["real"]


def test_planned_stems_without_milestones_dir_is_empty(tmp_path):
    _write(tmp_path / "MILESTONE_PLAN_root.md")
    assert planned_stems(tmp_path) == []


def test_gate_result_reads_word_after_bold_label():
    assert gate_result("# r\n**Overall Result:** PASS\n") == "PASS"
    assert gate_result("**Overall Result:**FAIL (2)") == "FAIL"


def test_gate_result_unreadable_without_line_or_without_bold():
    assert gate_result("nothing here") == "UNREADABLE"
    assert gate_result("Overall Result: PASS") == "UNREADABLE"


def test_accepted_fail_returns_stripped_reason():
    assert accepted_fail("x\n**Accepted by the Operator:**   flaky env  \ny") == "flaky env"


def test_accepted_fail_none_without_line_or_empty_or_dash():
    assert accepted_fail("no line") is None
    assert accepted_fail("**Accepted by the Operator:**") is None
    assert accepted_fail("**Accepted by the Operator:**   \n") is None
    assert accepted_fail("**Accepted by the Operator:** -") is None
    assert accepted_fail("**Accepted by the Operator:** —") is None
