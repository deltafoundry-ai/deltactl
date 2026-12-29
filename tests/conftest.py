"""Suite isolation: no test sees the host's framework root, console checkout or git config."""

import os

import pytest


@pytest.fixture(autouse=True)
def _no_ambient_framework_root(monkeypatch):
    monkeypatch.delenv("DELTA_FRAMEWORK_ROOT", raising=False)


@pytest.fixture(autouse=True)
def _empty_console_root(monkeypatch, tmp_path_factory):
    # No test reads the host checkout's personas, git repo or records unless it arranges to.
    empty = tmp_path_factory.mktemp("empty_console_root")
    monkeypatch.setattr("delta_console.build_records.console_root", lambda: empty)


@pytest.fixture(autouse=True)
def _isolated_git_config(monkeypatch):
    # No GIT_AUTHOR_*/GIT_COMMITTER_*: they would override the identity a command passes.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
