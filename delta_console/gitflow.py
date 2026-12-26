"""The target repository's git branch lifecycle.

Every function shells `git` in the target (`data/<project>`) or in a directive's source repository.
No factory Python is imported and no dependency is added.
"""

import subprocess
from datetime import datetime, timezone
from pathlib import Path

from delta_console.build_records import satellite_root

DELTA_BRANCH_PREFIX = "delta/"
SCAFFOLD_COMMIT_SUBJECT = "chore: initial project scaffold"
SEEDED_ENV_EXCLUDE = "/.env"
PLAN_THREAD_TRAILER = "Plan-Thread"
SOURCE_COMMIT_TRAILER = "Source-Commit"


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
    return result.stderr.strip() or result.stdout.strip()


# ---------------------------------------------------------------------------------------------
# Repository state
# ---------------------------------------------------------------------------------------------


def require_own_repo(project_dir: Path) -> None:
    """Refuse a directory that is not itself a git repository's top level (never walk up)."""
    result = _git(project_dir, ["rev-parse", "--show-toplevel"])
    if result.returncode != 0 or Path(result.stdout.strip()).resolve() != Path(project_dir).resolve():
        raise RuntimeError(
            f"{project_dir} is not its own git repository: git would act on an enclosing "
            f"repository, or on none"
        )


def current_branch(project_dir: Path) -> str:
    return _git(project_dir, ["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()


def is_clean(project_dir: Path) -> bool:
    """True only when `git status --porcelain` succeeds and prints nothing."""
    result = _git(project_dir, ["status", "--porcelain"])
    return result.returncode == 0 and result.stdout == ""


def delta_branch_name(project: str, *, now: datetime | None = None) -> str:
    stamp = now or datetime.now(timezone.utc)
    return f"{DELTA_BRANCH_PREFIX}{stamp:%Y%m%d-%H%M%S}-{project}"


def require_delta_branch(project_dir: Path, command: str) -> str:
    """The current branch, refused before any write unless it is a delta branch."""
    require_own_repo(project_dir)
    branch = current_branch(project_dir)
    if not branch.startswith(DELTA_BRANCH_PREFIX):
        raise ValueError(f"{command} acts on a delta branch only: {branch}")
    return branch


def ensure_on_main_clean(project_dir: Path) -> None:
    require_own_repo(project_dir)
    branch = current_branch(project_dir)
    p = project_dir
    if branch != "main":
        raise RuntimeError(
            f"{p} is on {branch}, not main: finish it or run "
            f"`deltactl abort --build {project_dir.name}` to return to main"
        )
    if not is_clean(project_dir):
        raise RuntimeError(
            f"{p} has uncommitted changes on main (or git status failed): commit or clean them "
            f"first; a delta branch's work returns with `deltactl abort --build {project_dir.name}`"
        )


# ---------------------------------------------------------------------------------------------
# The scaffold commit
# ---------------------------------------------------------------------------------------------


def has_commits(project_dir: Path) -> bool:
    return _git(project_dir, ["rev-parse", "--verify", "HEAD"]).returncode == 0


def exclude_seeded_env(project_dir: Path) -> None:
    """Append `/.env` to the repository's `info/exclude`, keeping what is already there."""
    result = _git(project_dir, ["rev-parse", "--git-path", "info/exclude"])
    if result.returncode != 0:
        raise RuntimeError(
            f"git rev-parse --git-path info/exclude failed in {project_dir}: {_reason(result)}"
        )
    exclude = Path(project_dir) / result.stdout.strip()
    existing = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    if SEEDED_ENV_EXCLUDE in existing.splitlines():
        return
    if existing and not existing.endswith("\n"):
        existing += "\n"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text(existing + SEEDED_ENV_EXCLUDE + "\n", encoding="utf-8")


def scaffold_commit(project_dir: Path) -> bool:
    """Commit a fresh target's tree on `main`; `False` when it already has a commit."""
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


# ---------------------------------------------------------------------------------------------
# Branch lifecycle
# ---------------------------------------------------------------------------------------------


def create_delta_branch(project_dir: Path, project: str, *, now: datetime | None = None) -> str:
    name = delta_branch_name(project, now=now)
    result = _git(project_dir, ["checkout", "-b", name])
    if result.returncode != 0:
        raise RuntimeError(f"git checkout -b {name} failed: {_reason(result)}")
    return name


def abort_to_main(project_dir: Path) -> str:
    """Return to `main`, pinning uncommitted work on the delta branch first. Destroys nothing."""
    branch = require_delta_branch(project_dir, "abort")
    if not is_clean(project_dir):
        result = _git(project_dir, ["add", "-A"])
        if result.returncode != 0:
            raise RuntimeError(f"git add -A failed: {_reason(result)}")
        result = _git(project_dir, ["commit", "-m", f"WIP: aborted {branch}"])
        if result.returncode != 0:
            raise RuntimeError(f"git commit failed: {_reason(result)}")
    result = _git(project_dir, ["checkout", "main"])
    if result.returncode != 0:
        raise RuntimeError(f"git checkout main failed: {_reason(result)}")
    return branch


def merge_to_main(project_dir: Path, branch: str) -> None:
    """Merge `branch` into `main`; a merge that fails is aborted so `main` is never mid-merge."""
    require_own_repo(project_dir)
    result = _git(project_dir, ["checkout", "main"])
    if result.returncode != 0:
        raise RuntimeError(f"git checkout main failed: {_reason(result)}")
    result = _git(project_dir, ["merge", branch])
    if result.returncode == 0:
        return
    reason = _reason(result)
    if _git(project_dir, ["rev-parse", "-q", "--verify", "MERGE_HEAD"]).returncode == 0:
        aborted = _git(project_dir, ["merge", "--abort"])
        if aborted.returncode != 0:
            raise RuntimeError(
                f"git merge failed: {reason}; git merge --abort failed too, so main is "
                f"mid-merge: {_reason(aborted)}"
            )
        raise RuntimeError(
            f"git merge {branch} failed: {reason}; the merge was aborted, and main is unchanged"
        )
    raise RuntimeError(f"git merge {branch} failed: {reason}")


# ---------------------------------------------------------------------------------------------
# Directives: locating, thread and source tracking
# ---------------------------------------------------------------------------------------------


def _directive_path(framework_root: Path, project_dir: Path, directive: str) -> Path:
    """Where a directive is, by the build's kind (existence not checked)."""
    path = Path(directive)
    if path.is_absolute():
        return path
    satellite = satellite_root(project_dir)
    if satellite is None:
        return Path(framework_root) / path
    if len(path.parts) == 1 and not directive.endswith(".md"):
        return satellite / ".ai" / "_directives" / f"{directive}.md"
    return satellite / path


def locate_directive(framework_root: Path, project_dir: Path, directive: str) -> str:
    """The directive as the planner and the carry check are given it; its front door must exist."""
    located = _directive_path(framework_root, project_dir, directive)
    if not located.is_file():
        satellite = satellite_root(project_dir)
        if satellite is None:
            raise FileNotFoundError(
                f"no directive file {located}: nothing planned (a relative --directive "
                f"resolves against the framework root {framework_root})"
            )
        raise FileNotFoundError(
            f"no directive file {located}: nothing planned (a relative --directive resolves "
            f"against the satellite {satellite}, and a bare name against its .ai/_directives/)"
        )
    if Path(directive).is_absolute():
        return directive
    satellite = satellite_root(project_dir)
    return directive if satellite is None else str(located)


def planned_thread(project_dir: Path) -> str | None:
    """The `Plan-Thread` of the build's newest plan commit; `None` with no repository of its own."""
    if not (Path(project_dir) / ".git").exists():
        return None
    result = _git(
        project_dir,
        ["log", f"--format=%(trailers:key={PLAN_THREAD_TRAILER},valueonly)", "HEAD"],
    )
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        if line.strip():
            return line.strip()
    return None


def planned_source(
    framework_root: Path, project_dir: Path, directive: str
) -> tuple[Path, list[str]] | None:
    """The repository holding a directive's files, and those files relative to it."""
    source = satellite_root(project_dir)
    if source is None:
        if not (Path(framework_root) / ".git").exists():
            return None
        source = Path(framework_root)
    located = _directive_path(framework_root, project_dir, directive)
    try:
        relative = located.resolve().relative_to(source.resolve())
    except ValueError:
        return None
    folder = relative.parent
    stem = relative.stem
    return source, [
        (folder / f"{stem}{suffix}").as_posix() for suffix in (".md", ".contract.md", ".golden.md")
    ]


def source_has_commit(source: Path) -> bool:
    result = _git(source, ["rev-parse", "--verify", "-q", "HEAD"])
    return result.returncode == 0 and bool(result.stdout.strip())


def source_status(source: Path, files: list[str]) -> subprocess.CompletedProcess:
    """`git status` over a directive's files, ignored and untracked ones included."""
    return _git(source, ["status", "--porcelain", "--untracked-files=all", "--ignored", "--", *files])


def source_commit(source: Path, files: list[str]) -> str | None:
    """The source's HEAD when its directive files are committed, unmodified and not ignored."""
    status = source_status(source, files)
    if status.returncode != 0 or status.stdout.strip():
        return None
    if _git(source, ["cat-file", "-e", f"HEAD:./{files[0]}"]).returncode != 0:
        return None
    head = _git(source, ["rev-parse", "HEAD"])
    if head.returncode != 0 or not head.stdout.strip():
        return None
    return head.stdout.strip()
