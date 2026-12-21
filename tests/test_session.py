import json

import pytest

from delta_console.session import load_session, save_session, update_session

ALL_NONE = {"project": None, "thread": None, "directive": None}


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_load_session_missing_file_is_all_none(work):
    assert load_session() == ALL_NONE


@pytest.mark.parametrize("text", ["[]", "null", "42", '"s"', "{not json", ""])
def test_load_session_non_object_or_corrupt_is_all_none(work, text):
    (work / ".delta").mkdir()
    (work / ".delta" / "session.json").write_text(text)
    assert load_session() == ALL_NONE


def test_load_session_unreadable_is_all_none(work):
    (work / ".delta").mkdir()
    (work / ".delta" / "session.json").mkdir()  # a directory cannot be read as a file
    assert load_session() == ALL_NONE


def test_update_session_round_trips_through_the_file(work):
    result = update_session(thread="x")
    assert result == {**ALL_NONE, "thread": "x"}
    stored = json.loads((work / ".delta" / "session.json").read_text())
    assert stored["thread"] == "x"
    assert load_session() == result


def test_load_session_overlays_a_partial_object(work):
    save_session({"thread": "t", "extra": 1})
    assert load_session() == {"project": None, "thread": "t", "directive": None, "extra": 1}


def test_save_session_creates_the_directory(work):
    assert not (work / ".delta").exists()
    save_session(dict(ALL_NONE))
    assert (work / ".delta" / "session.json").is_file()
