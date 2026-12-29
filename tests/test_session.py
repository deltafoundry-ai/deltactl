import json

import pytest

from delta_console.session import load_session, save_session, update_session

EMPTY = {"project": None, "thread": None, "directive": None}


@pytest.fixture(autouse=True)
def _cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def _store(tmp_path, text):
    (tmp_path / ".delta").mkdir()
    (tmp_path / ".delta" / "session.json").write_text(text, encoding="utf-8")


def test_missing_file_loads_all_none():
    assert load_session() == EMPTY


@pytest.mark.parametrize("text", ["[]", "null", "7", '"thread"', "{not json", ""])
def test_a_file_that_holds_no_object_loads_all_none(tmp_path, text):
    _store(tmp_path, text)
    assert load_session() == EMPTY


def test_undecodable_file_loads_all_none(tmp_path):
    (tmp_path / ".delta").mkdir()
    (tmp_path / ".delta" / "session.json").write_bytes(b"\xff\xfe\x00")
    assert load_session() == EMPTY


def test_unreadable_path_loads_all_none(tmp_path):
    (tmp_path / ".delta" / "session.json").mkdir(parents=True)
    assert load_session() == EMPTY


def test_update_round_trips_through_the_file(tmp_path):
    returned = update_session(thread="x")

    expected = {"project": None, "thread": "x", "directive": None}
    assert returned == expected
    assert load_session() == expected
    stored = json.loads((tmp_path / ".delta" / "session.json").read_text(encoding="utf-8"))
    assert stored == expected


def test_update_keeps_the_fields_it_was_not_given():
    save_session({"project": "p", "thread": "t", "directive": None})
    assert update_session(directive="d") == {"project": "p", "thread": "t", "directive": "d"}


def test_partial_object_is_laid_over_the_base(tmp_path):
    _store(tmp_path, '{"thread": "t", "extra": 1}')
    assert load_session() == {"project": None, "thread": "t", "directive": None, "extra": 1}
