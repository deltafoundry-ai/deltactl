"""The persisted session context, `<cwd>/.delta/session.json`."""

import json
from pathlib import Path

_SESSION_FILE = Path(".delta") / "session.json"  # relative: it follows the cwd of each call


def load_session() -> dict:
    """The stored session over an all-None base; the base alone if no JSON object can be read."""
    base = {"project": None, "thread": None, "directive": None}
    try:
        stored = json.loads(_SESSION_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return base
    if not isinstance(stored, dict):
        return base
    return {**base, **stored}


def save_session(data: dict) -> None:
    _SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    _SESSION_FILE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def update_session(**fields) -> dict:
    data = {**load_session(), **fields}
    save_session(data)
    return data
