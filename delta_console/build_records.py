"""The build's records (DeltaConsoleCore §4.2.1).

Pure readers over a build's tree and reports: this module writes nothing and imports no module a
later directive builds.
"""

from __future__ import annotations

import re
from pathlib import Path

CLOSE_PACKET_TRAILER = "Close-Packet"
SUPERSEDED_BY_TRAILER = "Superseded-By"

_RESULT_RE = re.compile(r"\*\*Overall Result:\*\*[ \t]*([A-Z]+)")
_ACCEPTED_RE = re.compile(r"^\*\*Accepted by the Operator:\*\*[ \t]*(.*)$", re.MULTILINE)
_NO_REASON = frozenset({"", "-", "—"})

_PLAN_PREFIX = "MILESTONE_PLAN_"
_PLAN_SUFFIX = ".md"

_SOURCE_RECORD = Path(".ai") / "source_root"
_CONSOLE_PERSONA = Path("blueprints") / "personas" / "CONSOLE_ARCHITECT.md"


def gate_result(report: str) -> str:
    """The uppercase word after `**Overall Result:**`, or `UNREADABLE`."""
    match = _RESULT_RE.search(report)
    return match.group(1) if match else "UNREADABLE"


def accepted_fail(report: str) -> str | None:
    """The Operator's stated reason for accepting a failed gate, or None when there is none."""
    match = _ACCEPTED_RE.search(report)
    if match is None:
        return None
    reason = match.group(1).strip()
    return None if reason in _NO_REASON else reason


def planned_stems(project_dir: Path) -> list[str]:
    """The stems of the plan overlays under `.ai/milestones`, sorted (never the build root's)."""
    milestones = Path(project_dir) / ".ai" / "milestones"
    if not milestones.is_dir():
        return []
    return sorted(
        path.name[len(_PLAN_PREFIX) : -len(_PLAN_SUFFIX)]
        for path in milestones.glob(f"{_PLAN_PREFIX}*{_PLAN_SUFFIX}")
        if path.is_file()
    )


def console_root() -> Path:
    """The root of this console's own checkout."""
    return Path(__file__).resolve().parent.parent


def satellite_root(project_dir: Path) -> Path | None:
    """The checkout a build was made from, when it names one, else None."""
    project_dir = Path(project_dir)
    record = project_dir / _SOURCE_RECORD
    if record.is_file():
        text = record.read_text(encoding="utf-8").strip()
        if text:
            return Path(text)
    if not (project_dir / "docker-compose.yml").exists() and (project_dir / _CONSOLE_PERSONA).exists():
        return console_root()
    return None


def satellite_gate_report(satellite: Path, stem: str, build: str) -> Path:
    """Where a satellite keeps the gate report of `build`'s plan `stem`."""
    return Path(satellite) / ".ai" / "reports" / f"GATE_{stem}_{build}.md"
