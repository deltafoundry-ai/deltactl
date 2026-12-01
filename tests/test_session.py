"""Session state in `.delta/session.json` (DeltaConsoleCore §4.1, §7.1 [Session])."""

import json

import pytest

from delta_console.session import load_session, save_session, update_session

ALL_NONE = {"project": None, "thread": None, "directive": None}


@pytest.fixture
def in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_missing_file_is_all_none(in_tmp):
    assert not (in_tmp / ".delta" / "session.json").exists()
    assert load_session() == ALL_NONE


@pytest.mark.parametrize("text", ["[]", "null", "42", '"a string"'])
def test_json_that_is_not_an_object_is_all_none(in_tmp, text):
    (in_tmp / ".delta").mkdir()
    (in_tmp / ".delta" / "session.json").write_text(text)
    assert load_session() == ALL_NONE


def test_malformed_json_is_all_none(in_tmp):
    (in_tmp / ".delta").mkdir()
    (in_tmp / ".delta" / "session.json").write_text('{"project": ')
    assert load_session() == ALL_NONE


def test_unreadable_file_is_all_none(in_tmp):
    (in_tmp / ".delta" / "session.json").mkdir(parents=True)
    assert load_session() == ALL_NONE


def test_object_keys_returned_as_stored(in_tmp):
    (in_tmp / ".delta").mkdir()
    stored = {"project": "p", "thread": "t", "directive": "d", "extra": [1, 2]}
    (in_tmp / ".delta" / "session.json").write_text(json.dumps(stored))
    assert load_session() == stored


def test_save_creates_the_directory(in_tmp):
    save_session({"project": "p"})
    assert json.loads((in_tmp / ".delta" / "session.json").read_text()) == {"project": "p"}


def test_update_session_round_trips(in_tmp):
    merged = update_session(thread="x")
    assert merged["thread"] == "x"
    assert json.loads((in_tmp / ".delta" / "session.json").read_text())["thread"] == "x"
    assert load_session()["thread"] == "x"


def test_update_session_merges_into_the_stored_session(in_tmp):
    save_session({"project": "p", "thread": "old", "extra": 1})
    merged = update_session(thread="new", directive="d")
    assert merged["project"] == "p"
    assert merged["thread"] == "new"
    assert merged["directive"] == "d"
    assert merged["extra"] == 1
    assert load_session() == merged
