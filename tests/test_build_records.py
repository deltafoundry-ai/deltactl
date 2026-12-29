from pathlib import Path

import pytest

from delta_console import build_records
from delta_console.build_records import (
    CLOSE_PACKET_TRAILER,
    SUPERSEDED_BY_TRAILER,
    accepted_fail,
    console_root,  # bound here before the suite's fixture replaces the module's name
    gate_result,
    planned_stems,
    satellite_gate_report,
    satellite_root,
)


def _write(path: Path, text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _legacy_persona(build: Path) -> None:
    _write(build / "blueprints" / "personas" / "CONSOLE_ARCHITECT.md")


@pytest.fixture
def build(tmp_path):
    path = tmp_path / "build"
    path.mkdir()
    return path


def test_trailer_names():
    assert CLOSE_PACKET_TRAILER == "Close-Packet"
    assert SUPERSEDED_BY_TRAILER == "Superseded-By"


def test_console_root_is_the_checkout_of_the_package():
    assert console_root() == Path(build_records.__file__).resolve().parents[1]


def test_the_suite_points_console_root_at_an_empty_tree():
    path = build_records.console_root()
    assert path != console_root()
    assert list(path.iterdir()) == []


# 4.2.1 case 1: satellite_root


def test_satellite_root_reads_the_source_record_whatever_else_the_build_holds(build):
    _write(build / ".ai" / "source_root", "  /some/satellite-checkout\n")
    _write(build / "docker-compose.yml")
    _legacy_persona(build)

    assert satellite_root(build) == Path("/some/satellite-checkout")


def test_a_blank_source_record_is_no_record(build):
    _write(build / ".ai" / "source_root", "  \n")

    assert satellite_root(build) is None

    _legacy_persona(build)
    assert satellite_root(build) == build_records.console_root()


def test_a_console_build_without_a_record_is_the_console_checkouts(build):
    _legacy_persona(build)

    assert satellite_root(build) == build_records.console_root()


def test_a_compose_build_without_a_record_names_no_satellite(build):
    _legacy_persona(build)
    _write(build / "docker-compose.yml")

    assert satellite_root(build) is None


def test_a_project_architect_persona_names_no_satellite(build):
    _write(build / "blueprints" / "personas" / "PROJECT_ARCHITECT.md")

    assert satellite_root(build) is None


def test_satellite_gate_report_path():
    assert satellite_gate_report(Path("/sat"), "Stem", "console-1-1") == Path(
        "/sat/.ai/reports/GATE_Stem_console-1-1.md"
    )


# 4.2.1 case 2: planned_stems


def test_planned_stems_are_the_overlay_stems_sorted(build):
    for stem in ("Zulu", "Alpha", "Mike"):
        _write(build / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md")
    _write(build / ".ai" / "milestones" / "MILESTONE_1.md")
    _write(build / "MILESTONE_PLAN_AtTheRoot.md")

    assert planned_stems(build) == ["Alpha", "Mike", "Zulu"]


def test_a_build_without_a_milestones_directory_has_no_stems(build):
    _write(build / "MILESTONE_PLAN_AtTheRoot.md")

    assert planned_stems(build) == []


# 4.2.1 case 3: gate_result


@pytest.mark.parametrize(
    ("report", "result"),
    [
        ("# Gate\n\n**Overall Result:** PASS\n", "PASS"),
        ("**Overall Result:** FAIL (2 of 9)\n", "FAIL"),
        ("# Gate\n\nnothing here\n", "UNREADABLE"),
        ("Overall Result: PASS\n", "UNREADABLE"),
    ],
)
def test_gate_result(report, result):
    assert gate_result(report) == result


# 4.2.1 case 4: accepted_fail


def test_accepted_fail_returns_the_stripped_reason():
    report = "# Gate\n**Accepted by the Operator:**  \t flaky network  \r\nmore\n"

    assert accepted_fail(report) == "flaky network"


@pytest.mark.parametrize(
    "report",
    [
        "# Gate\n",
        "**Accepted by the Operator:**\nthe next line is no reason\n",
        "**Accepted by the Operator:**   \n",
        "**Accepted by the Operator:** -\n",
        "**Accepted by the Operator:** —\n",
    ],
    ids=["no-line", "empty", "blank", "hyphen", "dash"],
)
def test_accepted_fail_without_a_reason(report):
    assert accepted_fail(report) is None
