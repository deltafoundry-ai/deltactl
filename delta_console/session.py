"""Session state: the operator's current project, thread and directive, in `.delta/session.json`."""

import json
from pathlib import Path


def _session_path() -> Path:
    return Path.cwd() / ".delta" / "session.json"


def _defaults() -> dict:
    return {"project": None, "thread": None, "directive": None}


def load_session() -> dict:
    """The stored session over all-None defaults; never raises on a missing or malformed file."""
    try:
        stored = json.loads(_session_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _defaults()
    if not isinstance(stored, dict):
        return _defaults()
    return {**_defaults(), **stored}


def save_session(data: dict) -> None:
    path = _session_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def update_session(**fields) -> dict:
    session = load_session()
    session.update(fields)
    save_session(session)
    return session
