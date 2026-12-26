"""Suite isolation: no ambient framework root, no host git configuration."""

import os

import pytest


@pytest.fixture(autouse=True)
def _no_ambient_framework_root(monkeypatch):
    monkeypatch.delenv("DELTA_FRAMEWORK_ROOT", raising=False)


@pytest.fixture(autouse=True)
def _isolated_git_config(monkeypatch):
    # No git identity variable here: it would override the identity a command passes.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture(autouse=True)
def _empty_console_root(monkeypatch, tmp_path_factory):
    # Never the checkout this suite runs from, and never the test's own tmp_path.
    from delta_console import build_records

    root = tmp_path_factory.mktemp("empty-console-root")
    monkeypatch.setattr(build_records, "console_root", lambda: root)
