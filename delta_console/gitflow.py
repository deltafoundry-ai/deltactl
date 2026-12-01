"""The target repository's git branch lifecycle (DeltaConsoleCore §4.5).

Every helper shells the system `git` inside the TARGET repository `data/<project>`: no factory
Python, no dependency beyond the standard library. Operator work runs on a `delta/…` branch cut
from a clean `main`; `abort_to_main` pins work, never discards it, and `merge_to_main` never
leaves `main` mid-merge.

The scaffold commit — this console OWNS it (framework amendment #248 closes the
ownerless-dependency remediation on both sides).
"""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path

DELTA_BRANCH_PREFIX = "delta/"
SCAFFOLD_COMMIT_SUBJECT = "chore: initial project scaffold"
SEEDED_ENV_EXCLUDE = "/.env"

_GIT_TIMEOUT = 30


def _git(project_dir: Path, args: list[str]) -> subprocess.CompletedProcess:
    """Run `git <args>` in `project_dir`, its output captured as text."""
    return subprocess.run(
        ["git", *args],
        cwd=project_dir,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
    )


def _reason(result: subprocess.CompletedProcess) -> str:
    """Git's failure reason: its stderr, else its stdout (a `CONFLICT` or `nothing to commit`)."""
    return (result.stderr or "").strip() or (result.stdout or "").strip()


# --------------------------------------------------------------------------------------------
# Inspection and guards
# --------------------------------------------------------------------------------------------


def require_own_repo(project_dir: Path) -> None:
    """Raise unless `project_dir` is the top level of its own git repository.

    Git walks up from a directory with no `.git`: a `data/<x>` without a repository of its own
    would otherwise act on the framework root.
    """
    project_dir = Path(project_dir)
    if not project_dir.is_dir():
        raise RuntimeError(f"{project_dir} is not its own git repository: no such directory")
    result = _git(project_dir, ["rev-parse", "--show-toplevel"])
    top = result.stdout.strip()
    if result.returncode != 0 or not top or Path(top).resolve() != project_dir.resolve():
        found = top if result.returncode == 0 and top else _reason(result) or "no repository"
        raise RuntimeError(f"{project_dir} is not its own git repository (git found: {found})")


def current_branch(project_dir: Path) -> str:
    """The checked-out branch's short name (`HEAD` when detached)."""
    return _git(project_dir, ["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()


def is_clean(project_dir: Path) -> bool:
    """True only when `git status --porcelain` succeeds and reports nothing."""
    result = _git(project_dir, ["status", "--porcelain"])
    return result.returncode == 0 and result.stdout == ""


def has_commits(project_dir: Path) -> bool:
    """True when `HEAD` names a commit."""
    return _git(project_dir, ["rev-parse", "--verify", "HEAD"]).returncode == 0


def delta_branch_name(project: str, *, now: datetime | None = None) -> str:
    """`delta/<%Y%m%d-%H%M%S, UTC>-<project>`."""
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is not None:
        now = now.astimezone(timezone.utc)
    return f"{DELTA_BRANCH_PREFIX}{now.strftime('%Y%m%d-%H%M%S')}-{project}"


def require_delta_branch(project_dir: Path, command: str) -> str:
    """The checked-out delta branch; ValueError naming any other branch, before any write."""
    require_own_repo(project_dir)
    branch = current_branch(project_dir)
    if not branch.startswith(DELTA_BRANCH_PREFIX):
        raise ValueError(f"{command} acts on a delta branch only: {branch}")
    return branch


def ensure_on_main_clean(project_dir: Path) -> None:
    """THE guard: raise unless the target is its own repository, on `main`, with a clean tree."""
    require_own_repo(project_dir)
    branch = current_branch(project_dir)
    if branch != "main":
        raise RuntimeError(
            f"{project_dir} is on {branch}, not main: finish it or run "
            f"`deltactl abort --build {Path(project_dir).name}` to return to main"
        )
    if not is_clean(project_dir):
        raise RuntimeError(
            f"{project_dir} has uncommitted changes on main (or git status failed): commit or "
            f"clean them first; a delta branch's work returns with "
            f"`deltactl abort --build {Path(project_dir).name}`"
        )


# --------------------------------------------------------------------------------------------
# The scaffold commit
# --------------------------------------------------------------------------------------------


def exclude_seeded_env(project_dir: Path) -> None:
    """Append `/.env` to the repository's `info/exclude`, once, on a line of its own."""
    result = _git(project_dir, ["rev-parse", "--git-path", "info/exclude"])
    if result.returncode != 0:
        raise RuntimeError(
            f"git rev-parse --git-path info/exclude failed in {project_dir}: {_reason(result)}"
        )
    exclude = Path(project_dir) / result.stdout.strip()
    exclude.parent.mkdir(parents=True, exist_ok=True)
    text = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    if SEEDED_ENV_EXCLUDE in text.splitlines():
        return
    if text and not text.endswith("\n"):
        text += "\n"
    exclude.write_text(text + SEEDED_ENV_EXCLUDE + "\n", encoding="utf-8")


def _scaffold_step(project_dir: Path, args: list[str]) -> None:
    result = _git(project_dir, args)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {project_dir}: {_reason(result)}")


def scaffold_commit(project_dir: Path) -> bool:
    """Commit the fresh scaffold on `main`; False when the repository already has a commit."""
    require_own_repo(project_dir)
    if has_commits(project_dir):
        return False
    _scaffold_step(project_dir, ["branch", "-M", "main"])
    exclude_seeded_env(project_dir)
    _scaffold_step(project_dir, ["add", "."])
    result = _git(project_dir, ["commit", "-m", SCAFFOLD_COMMIT_SUBJECT])
    if result.returncode != 0:
        raise RuntimeError(f"git commit failed in {project_dir}: {_reason(result)}")
    return True


# --------------------------------------------------------------------------------------------
# Branch lifecycle
# --------------------------------------------------------------------------------------------


def create_delta_branch(project_dir: Path, project: str, *, now: datetime | None = None) -> str:
    """Cut and check out a delta branch; RuntimeError when git refuses it."""
    name = delta_branch_name(project, now=now)
    result = _git(project_dir, ["checkout", "-b", name])
    if result.returncode != 0:
        raise RuntimeError(f"git checkout -b {name} failed: {_reason(result)}")
    return name


def abort_to_main(project_dir: Path) -> str:
    """Pin any uncommitted work on the delta branch, then check out `main`; return the branch.

    Non-destructive: never deletes a branch, stashes or discards work.
    """
    branch = require_delta_branch(project_dir, "abort")
    if not is_clean(project_dir):
        for step, args in (
            ("add", ["add", "-A"]),
            ("commit", ["commit", "-m", f"WIP: aborted {branch}"]),
        ):
            result = _git(project_dir, args)
            if result.returncode != 0:
                raise RuntimeError(f"git {step} failed: {_reason(result)}")
    result = _git(project_dir, ["checkout", "main"])
    if result.returncode != 0:
        raise RuntimeError(f"git checkout main failed: {_reason(result)}")
    return branch


def merge_to_main(project_dir: Path, branch: str) -> None:
    """Check out `main` and merge `branch`; a conflicting merge is aborted before the raise."""
    require_own_repo(project_dir)
    result = _git(project_dir, ["checkout", "main"])
    if result.returncode != 0:
        raise RuntimeError(f"git checkout main failed: {_reason(result)}")
    merge = _git(project_dir, ["merge", branch])
    if merge.returncode == 0:
        return
    reason = _reason(merge)
    if _git(project_dir, ["rev-parse", "-q", "--verify", "MERGE_HEAD"]).returncode == 0:
        abort = _git(project_dir, ["merge", "--abort"])
        if abort.returncode != 0:
            raise RuntimeError(
                f"git merge failed: {reason}; git merge --abort failed too, so main is "
                f"mid-merge: {_reason(abort)}"
            )
        raise RuntimeError(
            f"git merge {branch} failed: {reason}; the merge was aborted, and main is unchanged"
        )
    raise RuntimeError(f"git merge {branch} failed: {reason}")
