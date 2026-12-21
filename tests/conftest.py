"""Suite isolation: no ambient framework root, no host git configuration."""

import os

import pytest


@pytest.fixture(autouse=True)
def _purge_framework_root(monkeypatch):
    monkeypatch.delenv("DELTA_FRAMEWORK_ROOT", raising=False)


@pytest.fixture(autouse=True)
def _isolate_git_config(monkeypatch):
    # No GIT_AUTHOR_* / GIT_COMMITTER_* here: they would override the identity a command passes.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture(autouse=True)
def _isolate_console_root(monkeypatch, tmp_path_factory):
    # An empty tree of its own, outside the test's tmp_path: no test reads the live console's records.
    from delta_console import build_records

    empty = tmp_path_factory.mktemp("empty-console-root")
    monkeypatch.setattr(build_records, "console_root", lambda: empty)
