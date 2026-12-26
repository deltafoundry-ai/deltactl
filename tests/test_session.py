import ast
import json
from pathlib import Path

import pytest

from delta_console import session
from delta_console.session import load_session, save_session, update_session

ALL_NONE = {"project": None, "thread": None, "directive": None}


@pytest.fixture(autouse=True)
def _cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_load_missing_file_is_all_none():
    assert load_session() == ALL_NONE


@pytest.mark.parametrize("text", ["[]", "null", "7", '"s"', "{not json", ""])
def test_load_non_object_or_malformed_is_all_none(text, tmp_path):
    (tmp_path / ".delta").mkdir()
    (tmp_path / ".delta" / "session.json").write_text(text)
    assert load_session() == ALL_NONE


def test_load_unreadable_is_all_none(tmp_path):
    (tmp_path / ".delta" / "session.json").mkdir(parents=True)  # a directory: unreadable as a file
    assert load_session() == ALL_NONE


def test_load_returns_fresh_dict_each_time():
    first = load_session()
    first["project"] = "mutated"
    assert load_session() == ALL_NONE


def test_update_round_trips_through_file(tmp_path):
    result = update_session(thread="x")
    assert result == {"project": None, "thread": "x", "directive": None}
    stored = json.loads((tmp_path / ".delta" / "session.json").read_text())
    assert stored == result
    assert load_session() == result


def test_update_keeps_earlier_fields():
    update_session(project="p")
    update_session(thread="t")
    assert load_session() == {"project": "p", "thread": "t", "directive": None}


def test_partial_stored_object_merges_over_defaults(tmp_path):
    save_session({"thread": "t", "extra": 1})
    assert load_session() == {"project": None, "thread": "t", "directive": None, "extra": 1}


def test_save_creates_directory(tmp_path):
    assert not (tmp_path / ".delta").exists()
    save_session({"project": "p"})
    assert (tmp_path / ".delta" / "session.json").is_file()


def test_session_module_holds_only_the_three_functions():
    tree = ast.parse(Path(session.__file__).read_text())
    public = {
        n.name for n in tree.body if isinstance(n, ast.FunctionDef) and not n.name.startswith("_")
    }
    assert public == {"load_session", "save_session", "update_session"}
