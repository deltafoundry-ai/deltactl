"""The suite's isolation from the shell that runs it (DeltaConsoleCore §7.1)."""

import os

import pytest


@pytest.fixture(autouse=True)
def no_ambient_framework_root(monkeypatch):
    """No test sees the running shell's `$DELTA_FRAMEWORK_ROOT`: a test that needs a root sets one."""
    monkeypatch.delenv("DELTA_FRAMEWORK_ROOT", raising=False)


@pytest.fixture(autouse=True)
def no_host_git_config(monkeypatch):
    """No test reads the host's global or system git config; no author or committer is set."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture(autouse=True)
def empty_console_root(monkeypatch, tmp_path_factory):
    """`console_root()` is an empty tree of its own: no test reads this checkout's personas or records."""
    from delta_console import build_records

    root = tmp_path_factory.mktemp("empty-console-root")
    monkeypatch.setattr(build_records, "console_root", lambda: root)
