"""Synthetic git repositories for the suite (DeltaConsoleCore §7.1).

Imported only as `from tests.gitrepo import …`. Every helper runs the real `git` in a temporary
directory, with a timeout.
"""

from __future__ import annotations

import subprocess
from pathlib import Path


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    """Run `git <args>` in `cwd`; with `check`, a non-zero exit is an AssertionError."""
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=10
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed in {cwd} (exit {result.returncode}):\n"
            f"{result.stdout}{result.stderr}"
        )
    return result


def init_repo(path: Path, *, branch: str = "main", commit: bool = True) -> Path:
    """A fresh repository at `path` on `branch`, with a committed `README.md` unless `commit=False`."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", branch)
    if commit:
        commit_file(path, "README.md", "base\n", "base")
    return path


def commit_file(path: Path, name: str, text: str, message: str | None = None) -> str:
    """Write `path/name`, stage everything and commit; return the new HEAD."""
    target = Path(path) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    git(path, "add", "-A")
    git(path, "commit", "-m", message or f"edit {name}")
    return head(path)


def head(path: Path) -> str:
    return git(path, "rev-parse", "HEAD").stdout.strip()


def status(path: Path) -> str:
    return git(path, "status", "--porcelain").stdout


def branch_of(path: Path) -> str:
    return git(path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def log(path: Path) -> str:
    return git(path, "log", "--all", "--format=%H %s").stdout


def snapshot(path: Path) -> tuple:
    """The repository's branch, status and log: equal snapshots mean nothing changed."""
    return (branch_of(path), status(path), log(path))
