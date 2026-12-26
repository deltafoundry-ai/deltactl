"""Read-only readers for the records a directive run leaves in a build."""

import re
from pathlib import Path

CLOSE_PACKET_TRAILER = "Close-Packet"
SUPERSEDED_BY_TRAILER = "Superseded-By"

_SOURCE_RECORD = Path(".ai") / "source_root"
_LEGACY_SATELLITE_PERSONA = "blueprints/personas/CONSOLE_ARCHITECT.md"
_ACCEPTED_RE = re.compile(r"^\*\*Accepted by the Operator:\*\*[ \t]*(.*)$", re.MULTILINE)
_RESULT_RE = re.compile(r"\*\*Overall Result:\*\*[ \t]*([A-Z]+)")


def gate_result(report: str) -> str:
    match = _RESULT_RE.search(report)
    return match.group(1) if match else "UNREADABLE"


def accepted_fail(report: str) -> str | None:
    match = _ACCEPTED_RE.search(report)
    if match is None:
        return None
    reason = match.group(1).strip()
    return None if reason in ("", "-", "—") else reason


def planned_stems(project_dir: Path) -> list[str]:
    milestones = project_dir / ".ai" / "milestones"
    if not milestones.is_dir():
        return []
    prefix = "MILESTONE_PLAN_"
    return sorted(
        path.name[len(prefix) : -len(".md")]
        for path in milestones.glob(f"{prefix}*.md")
        if path.is_file()
    )


def console_root() -> Path:
    return Path(__file__).resolve().parent.parent


def satellite_root(project_dir: Path) -> Path | None:
    record = project_dir / _SOURCE_RECORD
    if record.is_file():
        text = record.read_text(encoding="utf-8").strip()
        if text:
            return Path(text)
        # An empty record is no record: fall through to the pre-record rule.
    if (
        not (project_dir / "docker-compose.yml").exists()
        and (project_dir / _LEGACY_SATELLITE_PERSONA).is_file()
    ):
        return console_root()
    return None


def satellite_gate_report(satellite: Path, stem: str, build: str) -> Path:
    return satellite / ".ai" / "reports" / f"GATE_{stem}_{build}.md"
