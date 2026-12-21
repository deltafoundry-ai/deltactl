"""Pure readers of a build's records: gate reports, trailers, planned stems, satellite roots.

Nothing here writes to disk or imports another directive's module.
"""

import re
from pathlib import Path

CLOSE_PACKET_TRAILER = "Close-Packet"
SUPERSEDED_BY_TRAILER = "Superseded-By"

_ACCEPTED_RE = re.compile(r"^\*\*Accepted by the Operator:\*\*[ \t]*(.*)$", re.MULTILINE)
_SOURCE_RECORD = Path(".ai") / "source_root"
_LEGACY_SATELLITE_PERSONA = Path("blueprints") / "personas" / "CONSOLE_ARCHITECT.md"


def gate_result(report: str) -> str:
    match = re.search(r"\*\*Overall Result:\*\*[ \t]*([A-Z]+)", report)
    return match.group(1) if match else "UNREADABLE"


def accepted_fail(report: str) -> str | None:
    match = _ACCEPTED_RE.search(report)
    if match is None:
        return None
    reason = match.group(1).strip()
    if reason in ("", "-", "—"):
        return None
    return reason


def planned_stems(project_dir: Path) -> list[str]:
    milestones = project_dir / ".ai" / "milestones"
    if not milestones.is_dir():
        return []
    stems = []
    for path in milestones.iterdir():
        match = re.fullmatch(r"MILESTONE_PLAN_(.+)\.md", path.name)
        if match and path.is_file():
            stems.append(match.group(1))
    return sorted(stems)


def console_root() -> Path:
    return Path(__file__).resolve().parent.parent


def satellite_root(project_dir: Path) -> Path | None:
    record = project_dir / _SOURCE_RECORD
    if record.is_file():
        content = record.read_text(encoding="utf-8").strip()
        if content:
            return Path(content)
    if (project_dir / "docker-compose.yml").exists():
        return None
    if (project_dir / _LEGACY_SATELLITE_PERSONA).exists():
        return console_root()
    return None


def satellite_gate_report(satellite: Path, stem: str, build: str) -> Path:
    return satellite / ".ai" / "reports" / f"GATE_{stem}_{build}.md"
