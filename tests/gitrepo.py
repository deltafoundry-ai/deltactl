"""Synthetic git repositories for tests. Import as `from tests.gitrepo import ...`."""

import subprocess
from pathlib import Path


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, timeout=10)
    if check and result.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} exited {result.returncode} in {cwd}:\n"
            f"{result.stdout}{result.stderr}"
        )
    return result


def init_repo(path: Path, *, branch: str = "main", commit: bool = True) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", branch)
    # The suite reads no global config: the identity is the repository's own.
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.invalid")
    if commit:
        commit_file(path, "README.md", "base\n")
    return path


def commit_file(path: Path, name: str, text: str, message: str | None = None) -> str:
    target = path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    git(path, "add", ".")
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
    return (branch_of(path), status(path), log(path))
