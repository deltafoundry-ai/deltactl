"""Framework stack reaping (DeltaConsoleCore §4.7).

`reap` finds every compose-managed framework stack on the Docker daemon (a container mounting a
tree's `modules/` at `/app/modules`), keeps the current framework root's stack, a build of it and
any stack with a running container, and with `--yes` removes the rest: containers, then networks,
then the stack's image. It never removes a tree on disk.
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, TextIO

from delta_console import gate

_GATE_SUBJECT_RE = re.compile(r"/data/[^/]+/data/[^/]+/modules$")
_MODULES_SUFFIX = "/modules"
_REMOVE_TIMEOUT = 60


@dataclass(frozen=True)
class Stack:
    project: str
    root: str
    containers: list[str]
    running: bool
    networks: list[str]
    image: str | None


def framework_stacks(
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> list[Stack]:
    """Every framework stack on the daemon, sorted by compose project."""
    grouped: dict[str, list[gate.ContainerMount]] = {}
    for mount in gate.docker_container_mounts(run):
        if not mount.project:
            continue
        if not mount.modules_source.endswith(_MODULES_SUFFIX):
            continue
        if _GATE_SUBJECT_RE.search(mount.modules_source):
            continue
        grouped.setdefault(mount.project, []).append(mount)

    stacks = []
    for project in sorted(grouped):
        mounts = grouped[project]
        root = mounts[0].modules_source[: -len(_MODULES_SUFFIX)]
        networks = gate._docker_lines(
            run,
            "network",
            "ls",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--format",
            "{{.Name}}",
        )
        image_name = f"{project}-delta"
        image = image_name if gate._docker_lines(run, "image", "ls", "-q", image_name) else None
        stacks.append(
            Stack(
                project=project,
                root=root,
                containers=sorted(m.name for m in mounts),
                running=any(m.state == "running" for m in mounts),
                networks=sorted(networks),
                image=image,
            )
        )
    return stacks


def keep_reason(stack: Stack, framework_root: Path) -> str | None:
    """Why `stack` is kept, or None when it may be reaped; paths compared resolved."""
    root = Path(stack.root).resolve()
    framework = Path(framework_root).resolve()
    if root == framework:
        return "the current framework root"
    if framework / "data" in root.parents:
        return "a build of the current framework root"
    if stack.running:
        return "a container is running"
    return None


def _remove(argv: list[str], run: Callable[..., subprocess.CompletedProcess]) -> str | None:
    """Run one removal; its failure line, or None when it succeeded."""
    label = " ".join(argv[1:])
    try:
        result = run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_REMOVE_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return f"{label}: timed out after {_REMOVE_TIMEOUT}s"
    if result.returncode != 0:
        return f"{label}: {(result.stderr or '').strip()}"
    return None


def reap_stack(stack: Stack, run: Callable[..., subprocess.CompletedProcess]) -> list[str]:
    """Remove the stack's containers, then networks, then image; every failure, none stopping."""
    argvs = [["docker", "rm", "-f", name] for name in stack.containers]
    argvs += [["docker", "network", "rm", name] for name in stack.networks]
    if stack.image is not None:
        argvs.append(["docker", "image", "rm", stack.image])
    failures = []
    for argv in argvs:
        failure = _remove(argv, run)
        if failure is not None:
            failures.append(failure)
    return failures


def cmd_reap(
    framework_root: Path,
    *,
    yes: bool = False,
    out: TextIO | None = None,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> int:
    """List each stack with its verdict; with `yes`, reap the reapable ones."""
    stream = out if out is not None else sys.stdout

    def emit(line: str) -> None:
        print(line, file=stream, flush=True)

    emit(f"=== deltactl reap (framework root {Path(framework_root).resolve()})")
    reapable = []
    for stack in framework_stacks(run):
        reason = keep_reason(stack, framework_root)
        prefix = f"[keep ({reason})]" if reason is not None else "[reap]"
        if reason is None:
            reapable.append(stack)
        emit(
            f"{prefix} {stack.project}  {stack.root}  containers {len(stack.containers)}, "
            f"networks {len(stack.networks)}, image {stack.image or '—'}"
        )

    if not yes:
        emit(f"=== {len(reapable)} stack(s) to reap; pass --yes to remove them")
        return 0

    failed = 0
    for stack in reapable:
        for failure in reap_stack(stack, run):
            failed += 1
            emit(f"[FAILED] {stack.project}: {failure}")
    remaining = len(gate._docker_lines(run, "network", "ls", "-q"))
    emit(
        f"=== reaped {len(reapable)} stack(s), {failed} removal(s) failed; "
        f"{remaining} networks on the daemon"
    )
    return 1 if failed else 0
