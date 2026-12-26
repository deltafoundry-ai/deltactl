"""Synthetic git repositories for the suite. Import as `from tests.gitrepo import ...`."""

import subprocess
from pathlib import Path


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=10
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed in {cwd}: {result.stdout}{result.stderr}"
        )
    return result


def init_repo(path: Path, *, branch: str = "main", commit: bool = True) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", branch)
    # A repository-local identity: the suite's global git configuration is empty.
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.invalid")
    if commit:
        (path / "README.md").write_text("base\n")
        git(path, "add", "README.md")
        git(path, "commit", "-m", "initial commit")
    return path


def commit_file(path: Path, name: str, text: str, message: str | None = None) -> str:
    target = path / name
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


def snapshot(path: Path) -> tuple[str, str, str]:
    return (branch_of(path), status(path), log(path))
