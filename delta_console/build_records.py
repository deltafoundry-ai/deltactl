"""Readers of what a build records about itself. Nothing here writes."""

import re
from pathlib import Path

CLOSE_PACKET_TRAILER = "Close-Packet"
SUPERSEDED_BY_TRAILER = "Superseded-By"

_ACCEPTED_RE = re.compile(r"^\*\*Accepted by the Operator:\*\*[ \t]*(.*)$", re.MULTILINE)
_SOURCE_RECORD = Path(".ai") / "source_root"
_LEGACY_SATELLITE_PERSONA = Path("blueprints/personas/CONSOLE_ARCHITECT.md")


def gate_result(report: str) -> str:
    """The word after `**Overall Result:**` in a gate report, else `UNREADABLE`."""
    match = re.search(r"\*\*Overall Result:\*\*\s*([A-Z]+)", report)
    return match.group(1) if match else "UNREADABLE"


def accepted_fail(report: str) -> str | None:
    """The reason the Operator accepted a failed gate for, if the report gives one."""
    match = _ACCEPTED_RE.search(report)
    if match is None:
        return None
    reason = match.group(1).strip()
    return None if reason in ("", "-", "—") else reason


def planned_stems(project_dir: Path) -> list[str]:
    """The stems of the build's `.ai/milestones/MILESTONE_PLAN_<stem>.md` overlays, sorted."""
    milestones = project_dir / ".ai" / "milestones"
    if not milestones.is_dir():
        return []
    return sorted(
        path.stem.removeprefix("MILESTONE_PLAN_")
        for path in milestones.glob("MILESTONE_PLAN_?*.md")
    )


def console_root() -> Path:
    """The checkout the running console is installed from."""
    return Path(__file__).resolve().parent.parent


def satellite_root(project_dir: Path) -> Path | None:
    """The satellite checkout a build was made from, or None for a factory build."""
    record = project_dir / _SOURCE_RECORD
    if record.is_file():
        source = record.read_text(encoding="utf-8").strip()
        if source:  # a blank record is no record: Path("") would name the cwd
            return Path(source)
    if (project_dir / "docker-compose.yml").exists():
        return None
    # A console build from before the record existed.
    if (project_dir / _LEGACY_SATELLITE_PERSONA).exists():
        return console_root()
    return None


def satellite_gate_report(satellite: Path, stem: str, build: str) -> Path:
    return satellite / ".ai" / "reports" / f"GATE_{stem}_{build}.md"
