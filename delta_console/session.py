"""Operator session state, persisted to `<cwd>/.delta/session.json` (DeltaConsoleCore §4.1)."""

import json
from pathlib import Path


def load_session() -> dict:
    """The stored session; all-None when the file is missing, unreadable or not a JSON object."""
    path = Path.cwd() / ".delta" / "session.json"
    empty = {"project": None, "thread": None, "directive": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return empty
    if not isinstance(data, dict):
        return empty
    return {**empty, **data}


def save_session(data: dict) -> None:
    """Write `data` to `<cwd>/.delta/session.json`, creating `.delta/` when absent."""
    directory = Path.cwd() / ".delta"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "session.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def update_session(**fields) -> dict:
    """Merge `fields` into the stored session, save it and return the merged session."""
    data = load_session()
    data.update(fields)
    save_session(data)
    return data
