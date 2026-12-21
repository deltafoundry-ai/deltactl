"""The git branch lifecycle of a target build, and the source-commit helpers of a multi-directive plan.

Every helper shells the `git` binary inside the TARGET repository `data/<project>`: no factory
Python, no library, and no change to the host's git configuration.
"""

import subprocess
from datetime import datetime, timezone
from pathlib import Path

from delta_console.build_records import satellite_root

DELTA_BRANCH_PREFIX: str = "delta/"
SCAFFOLD_COMMIT_SUBJECT = "chore: initial project scaffold"
SEEDED_ENV_EXCLUDE = "/.env"


def _git(project_dir: Path, args: list[str]) -> subprocess.CompletedProcess:
    """Run `git <args>` in `project_dir`; the caller inspects `.returncode`."""
    return subprocess.run(
        ["git", *args],
        cwd=project_dir,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _reason(result: subprocess.CompletedProcess) -> str:
    """git's reason for a failure: stderr, else stdout (a `CONFLICT` or `nothing to commit` line)."""
    return result.stderr.strip() or result.stdout.strip()


def require_own_repo(project_dir: Path) -> None:
    """Refuse a directory git would resolve to an enclosing repository, or to none."""
    result = _git(project_dir, ["rev-parse", "--show-toplevel"])
    if result.returncode == 0 and result.stdout.strip():
        if Path(result.stdout.strip()).resolve() == Path(project_dir).resolve():
            return
        detail = f"git resolves it to {result.stdout.strip()}"
    else:
        detail = _reason(result) or "git found no repository there"
    raise RuntimeError(f"{project_dir} is not its own git repository ({detail})")


def current_branch(project_dir: Path) -> str:
    return _git(project_dir, ["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()


def is_clean(project_dir: Path) -> bool:
    """True only when `git status --porcelain` exits 0 with nothing on stdout."""
    result = _git(project_dir, ["status", "--porcelain"])
    return result.returncode == 0 and not result.stdout.strip()


def delta_branch_name(project: str, *, now: datetime | None = None) -> str:
    return f"delta/{(now or datetime.now(timezone.utc)):%Y%m%d-%H%M%S}-{project}"


def require_delta_branch(project_dir: Path, command: str) -> str:
    """The current branch, when it is a delta branch; otherwise `ValueError`, before any write."""
    require_own_repo(project_dir)
    branch = current_branch(project_dir)
    if not branch.startswith(DELTA_BRANCH_PREFIX):
        raise ValueError(f"{command} acts on a delta branch only: {branch}")
    return branch


def ensure_on_main_clean(project_dir: Path) -> None:
    """THE guard: a clean `main` of the target's own repository, or `RuntimeError`."""
    require_own_repo(project_dir)
    name = project_dir.name
    branch = current_branch(project_dir)
    if branch != "main":
        raise RuntimeError(
            f"{project_dir} is on {branch}, not main: finish it or run "
            f"`deltactl abort --build {name}` to return to main"
        )
    if not is_clean(project_dir):
        raise RuntimeError(
            f"{project_dir} has uncommitted changes on main (or git status failed): commit or clean "
            f"them first; a delta branch's work returns with `deltactl abort --build {name}`"
        )


# ---- the scaffold commit ----------------------------------------------------------------------


def has_commits(project_dir: Path) -> bool:
    return _git(project_dir, ["rev-parse", "--verify", "HEAD"]).returncode == 0


def exclude_seeded_env(project_dir: Path) -> None:
    """Add `/.env` to the build's `info/exclude`, so no commit ever stages the seeded `.env`."""
    result = _git(project_dir, ["rev-parse", "--git-path", "info/exclude"])
    if result.returncode != 0 or not result.stdout.strip():
        raise RuntimeError(
            f"git rev-parse --git-path info/exclude failed in {project_dir}: {_reason(result)}"
        )
    exclude = Path(project_dir) / result.stdout.strip()
    exclude.parent.mkdir(parents=True, exist_ok=True)
    if not exclude.exists():
        exclude.write_text(SEEDED_ENV_EXCLUDE + "\n", encoding="utf-8")
        return
    existing = exclude.read_text(encoding="utf-8")
    if SEEDED_ENV_EXCLUDE in (line.strip() for line in existing.splitlines()):
        return
    prefix = "\n" if existing and not existing.endswith("\n") else ""
    with exclude.open("a", encoding="utf-8") as handle:
        handle.write(prefix + SEEDED_ENV_EXCLUDE + "\n")


def scaffold_commit(project_dir: Path) -> bool:
    """Commit a fresh repository's scaffold on `main`; False (and no write) when it has a commit."""
    require_own_repo(project_dir)
    if has_commits(project_dir):
        return False
    result = _git(project_dir, ["branch", "-M", "main"])
    if result.returncode != 0:
        raise RuntimeError(f"git branch -M main failed in {project_dir}: {_reason(result)}")
    exclude_seeded_env(project_dir)
    result = _git(project_dir, ["add", "."])
    if result.returncode != 0:
        raise RuntimeError(f"git add . failed in {project_dir}: {_reason(result)}")
    result = _git(project_dir, ["commit", "-m", SCAFFOLD_COMMIT_SUBJECT])
    if result.returncode != 0:
        raise RuntimeError(f"git commit failed in {project_dir}: {_reason(result)}")
    return True


# ---- the branch lifecycle ---------------------------------------------------------------------


def create_delta_branch(project_dir: Path, project: str, *, now: datetime | None = None) -> str:
    name = delta_branch_name(project, now=now)
    result = _git(project_dir, ["checkout", "-b", name])
    if result.returncode != 0:
        raise RuntimeError(f"git checkout -b {name} failed: {_reason(result)}")
    return name


def abort_to_main(project_dir: Path) -> str:
    """Pin any uncommitted work on the delta branch, then return to `main`. Deletes nothing."""
    branch = require_delta_branch(project_dir, "abort")
    if not is_clean(project_dir):
        result = _git(project_dir, ["add", "-A"])
        if result.returncode != 0:
            raise RuntimeError(f"git add failed: {_reason(result)}")
        result = _git(project_dir, ["commit", "-m", f"WIP: aborted {branch}"])
        if result.returncode != 0:
            raise RuntimeError(f"git commit failed: {_reason(result)}")
    result = _git(project_dir, ["checkout", "main"])
    if result.returncode != 0:
        raise RuntimeError(f"git checkout main failed: {_reason(result)}")
    return branch


def merge_to_main(project_dir: Path, branch: str) -> None:
    """Merge `branch` into `main`; a merge that leaves `MERGE_HEAD` is aborted before the raise."""
    require_own_repo(project_dir)
    result = _git(project_dir, ["checkout", "main"])
    if result.returncode != 0:
        raise RuntimeError(f"git checkout main failed: {_reason(result)}")
    result = _git(project_dir, ["merge", branch])
    if result.returncode == 0:
        return
    merge_reason = _reason(result)
    mid_merge = _git(project_dir, ["rev-parse", "-q", "--verify", "MERGE_HEAD"])
    if mid_merge.returncode != 0:
        raise RuntimeError(f"git merge {branch} failed: {merge_reason}")
    aborted = _git(project_dir, ["merge", "--abort"])
    if aborted.returncode != 0:
        raise RuntimeError(
            f"git merge failed: {merge_reason}; git merge --abort failed too, "
            f"so main is mid-merge: {_reason(aborted)}"
        )
    raise RuntimeError(
        f"git merge {branch} failed: {merge_reason}; the merge was aborted, and main is unchanged"
    )


# ---- Source-Commit tracking -------------------------------------------------------------------


def planned_source(
    framework_root: Path, project_dir: Path, directive: str
) -> tuple[Path, list[str]] | None:
    """The repository holding the directive, and its three files relative to it; else None."""
    source = satellite_root(project_dir)
    if source is None:
        if not (Path(framework_root) / ".git").exists():
            return None
        source = Path(framework_root)
    path = Path(directive)
    if not path.is_absolute():
        path = Path(framework_root) / path
    try:
        parent = path.resolve().parent.relative_to(Path(source).resolve())
    except ValueError:
        return None
    stem = Path(directive).stem
    files = [(parent / f"{stem}{suffix}").as_posix() for suffix in (".md", ".contract.md", ".golden.md")]
    return source, files


def source_has_commit(source: Path) -> bool:
    result = _git(source, ["rev-parse", "--verify", "-q", "HEAD"])
    return result.returncode == 0 and bool(result.stdout.strip())


def source_status(source: Path, files: list[str]) -> subprocess.CompletedProcess:
    return _git(source, ["status", "--porcelain", "--untracked-files=all", "--ignored", "--", *files])


def source_commit(source: Path, files: list[str]) -> str | None:
    """The source's HEAD, when the directive's files are clean (none ignored) and HEAD holds them."""
    status = source_status(source, files)
    if status.returncode != 0 or status.stdout.strip():
        return None
    if _git(source, ["cat-file", "-e", f"HEAD:./{files[0]}"]).returncode != 0:
        return None
    head = _git(source, ["rev-parse", "HEAD"])
    if head.returncode != 0 or not head.stdout.strip():
        return None
    return head.stdout.strip()
