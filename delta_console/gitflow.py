"""The git lifecycle of a target repository, `data/<project>`, and the sources its plans come from.

The helpers raise `RuntimeError`, `ValueError` or `FileNotFoundError`; `cli.main` reports them.
"""

import subprocess
from datetime import datetime, timezone
from pathlib import Path

from delta_console.build_records import satellite_root

DELTA_BRANCH_PREFIX: str = "delta/"
SCAFFOLD_COMMIT_SUBJECT: str = "chore: initial project scaffold"
SEEDED_ENV_EXCLUDE: str = "/.env"
PLAN_THREAD_TRAILER: str = "Plan-Thread"


def _git(project_dir: Path, args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=project_dir, capture_output=True, text=True, timeout=30
    )


def _reason(result: subprocess.CompletedProcess) -> str:
    # git writes some reasons to stdout alone: `CONFLICT`, `nothing to commit`.
    return result.stderr.strip() or result.stdout.strip()


def require_own_repo(project_dir: Path) -> None:
    """Refuse a directory git would walk up from: it would act on the enclosing repository."""
    if project_dir.is_dir():
        result = _git(project_dir, ["rev-parse", "--show-toplevel"])
        top = result.stdout.rstrip("\n")
        if result.returncode == 0 and Path(top).resolve() == project_dir.resolve():
            return
    raise RuntimeError(f"{project_dir} is not its own git repository")


def current_branch(project_dir: Path) -> str:
    return _git(project_dir, ["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()


def is_clean(project_dir: Path) -> bool:
    result = _git(project_dir, ["status", "--porcelain"])
    return result.returncode == 0 and not result.stdout


def delta_branch_name(project: str, *, now: datetime | None = None) -> str:
    return f"delta/{(now or datetime.now(timezone.utc)):%Y%m%d-%H%M%S}-{project}"


def require_delta_branch(project_dir: Path, command: str) -> str:
    require_own_repo(project_dir)
    branch = current_branch(project_dir)
    if not branch.startswith(DELTA_BRANCH_PREFIX):
        raise ValueError(f"{command} acts on a delta branch only: {branch}")
    return branch


def ensure_on_main_clean(project_dir: Path) -> None:
    require_own_repo(project_dir)
    branch = current_branch(project_dir)
    build = project_dir.name
    if branch != "main":
        raise RuntimeError(
            f"{project_dir} is on {branch}, not main: finish it or run "
            f"`deltactl abort --build {build}` to return to main"
        )
    if not is_clean(project_dir):
        raise RuntimeError(
            f"{project_dir} has uncommitted changes on main (or git status failed): commit or "
            "clean them first; a delta branch's work returns with "
            f"`deltactl abort --build {build}`"
        )


def has_commits(project_dir: Path) -> bool:
    return _git(project_dir, ["rev-parse", "--verify", "HEAD"]).returncode == 0


def exclude_seeded_env(project_dir: Path) -> None:
    """Keep the seeded `.env` out of every commit, whatever the `.gitignore` says."""
    result = _git(project_dir, ["rev-parse", "--git-path", "info/exclude"])
    if result.returncode != 0:
        raise RuntimeError(
            f"git rev-parse --git-path info/exclude failed in {project_dir}: {_reason(result)}"
        )
    path = project_dir / result.stdout.rstrip("\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Bytes: the lines already there are kept as they are, whatever their encoding.
    content = path.read_bytes() if path.exists() else b""
    line = SEEDED_ENV_EXCLUDE.encode()
    if line in content.splitlines():
        return
    if content and not content.endswith(b"\n"):
        content += b"\n"
    path.write_bytes(content + line + b"\n")


def scaffold_commit(project_dir: Path) -> bool:
    """Make the repository's first commit, on `main`; `False` if it already has one."""
    require_own_repo(project_dir)
    if has_commits(project_dir):
        return False

    def step(name: str, args: list[str]) -> None:
        result = _git(project_dir, args)
        if result.returncode != 0:
            raise RuntimeError(f"git {name} failed in {project_dir}: {_reason(result)}")

    step("branch -M main", ["branch", "-M", "main"])
    exclude_seeded_env(project_dir)
    step("add .", ["add", "."])
    step("commit", ["commit", "-m", SCAFFOLD_COMMIT_SUBJECT])
    return True


def create_delta_branch(project_dir: Path, project: str, *, now: datetime | None = None) -> str:
    name = delta_branch_name(project, now=now)
    result = _git(project_dir, ["checkout", "-b", name])
    if result.returncode != 0:
        raise RuntimeError(f"git checkout -b {name} failed: {_reason(result)}")
    return name


def _checkout_main(project_dir: Path) -> None:
    # The `--` keeps `main` a branch: in a repository with no `main` but a tracked path of that
    # name, git would restore the path, exit 0 and stay on the delta branch.
    result = _git(project_dir, ["checkout", "main", "--"])
    if result.returncode != 0:
        raise RuntimeError(f"git checkout main failed: {_reason(result)}")


def abort_to_main(project_dir: Path) -> str:
    """Return to `main`, pinning uncommitted work on the delta branch. Deletes nothing."""
    branch = require_delta_branch(project_dir, "abort")
    if not is_clean(project_dir):
        for step, args in (
            ("add -A", ["add", "-A"]),
            ("commit", ["commit", "-m", f"WIP: aborted {branch}"]),
        ):
            result = _git(project_dir, args)
            if result.returncode != 0:
                raise RuntimeError(f"git {step} failed: {_reason(result)}")
    _checkout_main(project_dir)
    return branch


def merge_to_main(project_dir: Path, branch: str) -> None:
    require_own_repo(project_dir)
    _checkout_main(project_dir)
    result = _git(project_dir, ["merge", branch])
    if result.returncode == 0:
        return
    merge_reason = _reason(result)
    if _git(project_dir, ["rev-parse", "-q", "--verify", "MERGE_HEAD"]).returncode != 0:
        raise RuntimeError(f"git merge {branch} failed: {merge_reason}")
    abort = _git(project_dir, ["merge", "--abort"])
    if abort.returncode != 0:
        raise RuntimeError(
            f"git merge failed: {merge_reason}; git merge --abort failed too, so main is "
            f"mid-merge: {_reason(abort)}"
        )
    raise RuntimeError(
        f"git merge {branch} failed: {merge_reason}; the merge was aborted, and main is unchanged"
    )


def planned_thread(project_dir: Path) -> str | None:
    """The thread of the newest plan commit on `HEAD` that records one."""
    if not (project_dir / ".git").exists():
        return None
    trailer = f"%(trailers:key={PLAN_THREAD_TRAILER},valueonly)"
    result = _git(project_dir, ["log", f"--format={trailer}", "HEAD"])
    if result.returncode != 0:
        return None
    return next((line.strip() for line in result.stdout.splitlines() if line.strip()), None)


def locate_directive(framework_root: Path, project_dir: Path, directive: str) -> str:
    """The directive as the factory is to receive it; `FileNotFoundError` if it is not a file.

    A satellite build's is made absolute against the satellite. A factory build's stays as given,
    relative to the framework root.
    """
    satellite = satellite_root(project_dir)
    if satellite is None or Path(directive).is_absolute():
        located = directive
    elif "/" not in directive and not directive.endswith(".md"):
        located = str(satellite / ".ai" / "_directives" / f"{directive}.md")
    else:
        located = str(satellite / directive)

    path = framework_root / located  # an absolute `located` stands alone
    if not path.is_file():
        if satellite is None:
            against = f"the framework root {framework_root}"
        else:
            against = f"the satellite {satellite}, and a bare name against its .ai/_directives/"
        raise FileNotFoundError(
            f"no directive file {path}: nothing planned (a relative --directive resolves against "
            f"{against})"
        )
    return located


def source_has_commit(source: Path) -> bool:
    result = _git(source, ["rev-parse", "--verify", "-q", "HEAD"])
    return result.returncode == 0 and bool(result.stdout.strip())


def planned_source(
    framework_root: Path, project_dir: Path, directive: str
) -> tuple[Path, list[str]] | None:
    """The checkout that holds the directive and its files there, or None if no checkout does."""
    source = satellite_root(project_dir)
    if source is None:
        if not (framework_root / ".git").exists():
            return None
        source = framework_root
    path = framework_root / directive
    # The directory is resolved, the file is not: a symlinked directive is the source's own entry.
    path = path.parent.resolve() / path.name
    if not path.is_relative_to(source.resolve()):
        return None
    front = path.relative_to(source.resolve())
    sidecars = [front.with_suffix(suffix) for suffix in (".contract.md", ".golden.md")]
    return source, [str(file) for file in (front, *sidecars)]


def _source_status(source: Path, files: list[str]) -> subprocess.CompletedProcess:
    # `--ignored`: an ignored file is no more in HEAD than an untracked one.
    return _git(
        source, ["status", "--porcelain", "--untracked-files=all", "--ignored", "--", *files]
    )


def source_commit(source: Path, files: list[str]) -> str | None:
    """The source's `HEAD`, if it holds `files` exactly as they are on disk."""
    status = _source_status(source, files)
    if status.returncode != 0 or status.stdout.strip():
        return None
    if _git(source, ["cat-file", "-e", f"HEAD:./{files[0]}"]).returncode != 0:
        return None
    head = _git(source, ["rev-parse", "HEAD"])
    return head.stdout.strip() if head.returncode == 0 else None
