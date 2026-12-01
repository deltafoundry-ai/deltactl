"""The build's records (DeltaConsoleCore §4.2.1): §4.2.1 1–4 and the console-root fixture."""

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

CONSOLE_PERSONA = Path("blueprints") / "personas" / "CONSOLE_ARCHITECT.md"
PROJECT_PERSONA = Path("blueprints") / "personas" / "PROJECT_ARCHITECT.md"


def _touch(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_trailers():
    assert CLOSE_PACKET_TRAILER == "Close-Packet"
    assert SUPERSEDED_BY_TRAILER == "Superseded-By"


# --------------------------------------------------------------------------------------------
# §4.2.1 1: satellite_root
# --------------------------------------------------------------------------------------------


def test_satellite_root_reads_source_record_even_with_compose_file(tmp_path):
    build = tmp_path / "build"
    _touch(build / ".ai" / "source_root", "  /satellite-checkout-xyz  \n")
    _touch(build / "docker-compose.yml", "services: {}\n")
    _touch(build / PROJECT_PERSONA)
    assert satellite_root(build) == Path("/satellite-checkout-xyz")


def test_satellite_root_whitespace_record_is_no_record(tmp_path):
    build = tmp_path / "build"
    _touch(build / ".ai" / "source_root", "  \n")
    _touch(build / "docker-compose.yml", "services: {}\n")
    assert satellite_root(build) is None


def test_satellite_root_whitespace_record_falls_through_to_console_build(tmp_path):
    build = tmp_path / "build"
    _touch(build / ".ai" / "source_root", "  \n")
    _touch(build / CONSOLE_PERSONA)
    assert satellite_root(build) == build_records.console_root()


def test_satellite_root_pre_record_console_build_is_console_root(tmp_path):
    build = tmp_path / "build"
    _touch(build / CONSOLE_PERSONA)
    assert satellite_root(build) == build_records.console_root()


def test_satellite_root_console_persona_with_compose_file_is_none(tmp_path):
    build = tmp_path / "build"
    _touch(build / CONSOLE_PERSONA)
    _touch(build / "docker-compose.yml", "services: {}\n")
    assert satellite_root(build) is None


def test_satellite_root_project_persona_alone_names_none(tmp_path):
    build = tmp_path / "build"
    _touch(build / PROJECT_PERSONA)
    assert satellite_root(build) is None


def test_satellite_gate_report_path(tmp_path):
    assert satellite_gate_report(tmp_path, "DeltaConsoleCore", "console-54-1") == (
        tmp_path / ".ai" / "reports" / "GATE_DeltaConsoleCore_console-54-1.md"
    )


# --------------------------------------------------------------------------------------------
# §4.2.1 2: planned_stems
# --------------------------------------------------------------------------------------------


def test_planned_stems_sorted_under_milestones_never_build_root(tmp_path):
    build = tmp_path / "build"
    milestones = build / ".ai" / "milestones"
    _touch(milestones / "MILESTONE_PLAN_Zeta.md")
    _touch(milestones / "MILESTONE_PLAN_Alpha.md")
    _touch(milestones / "MILESTONE_1.md")
    _touch(build / "MILESTONE_PLAN_RootOnly.md")
    assert planned_stems(build) == ["Alpha", "Zeta"]


def test_planned_stems_without_milestones_dir_is_empty(tmp_path):
    build = tmp_path / "build"
    _touch(build / "MILESTONE_PLAN_RootOnly.md")
    assert planned_stems(build) == []


# --------------------------------------------------------------------------------------------
# §4.2.1 3: gate_result
# --------------------------------------------------------------------------------------------


def test_gate_result_reads_word_after_overall_result():
    report = "# Gate\n\n**Overall Result:** PASS\n\nmore text\n"
    assert gate_result(report) == "PASS"
    assert gate_result("**Overall Result:** FAIL — two cases\n") == "FAIL"


def test_gate_result_without_line_is_unreadable():
    assert gate_result("# Gate\n\nNo verdict here.\n") == "UNREADABLE"
    assert gate_result("**Overall Result:** pending\n") == "UNREADABLE"


# --------------------------------------------------------------------------------------------
# §4.2.1 4: accepted_fail
# --------------------------------------------------------------------------------------------


def test_accepted_fail_returns_stripped_reason():
    report = "**Overall Result:** FAIL\n**Accepted by the Operator:**   flaky network case  \n"
    assert accepted_fail(report) == "flaky network case"


def test_accepted_fail_none_without_line_or_with_empty_reason():
    assert accepted_fail("**Overall Result:** FAIL\n") is None
    for reason in ["", "   ", "-", "—", " — "]:
        assert accepted_fail(f"**Accepted by the Operator:**{reason}\n") is None, repr(reason)


# --------------------------------------------------------------------------------------------
# The second autouse fixture: console_root() is an empty tree of its own
# --------------------------------------------------------------------------------------------


def test_console_root_fixture_is_empty_tree_not_checkout_or_tmp_path(tmp_path):
    root = build_records.console_root()
    checkout = Path(build_records.__file__).resolve().parent.parent
    assert root != checkout
    assert root != tmp_path
    assert root.is_dir()
    assert list(root.iterdir()) == []
    assert build_records.console_root() == root


def test_build_records_imports_nothing_from_delta_console():
    import ast

    tree = ast.parse(Path(build_records.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("delta_console"), node.module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("delta_console"), alias.name
