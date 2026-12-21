"""`reap`: find the framework's dangling Docker Compose stacks and remove them.

A stack is a Compose project whose containers mount a `<root>/modules` tree. Only the daemon's
containers, networks and images are removed: no tree on disk is ever touched.
"""

import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from delta_console import gate

_GATE_SUBJECT_RE = re.compile(r"/data/[^/]+/data/[^/]+/modules$")
_REMOVAL_TIMEOUT_S = 60


@dataclass(frozen=True)
class Stack:
    project: str
    root: str
    containers: list[str]
    running: bool
    networks: list[str]
    image: str | None


def framework_stacks(run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> list[Stack]:
    """The daemon's framework stacks, grouped by Compose project and sorted by project."""
    groups: dict[str, list[gate.ContainerMount]] = {}
    for mount in gate.docker_container_mounts(run):
        if not mount.project:
            continue
        if not mount.modules_source.endswith("/modules"):
            continue
        if _GATE_SUBJECT_RE.search(mount.modules_source):
            continue
        groups.setdefault(mount.project, []).append(mount)

    stacks = []
    for project in sorted(groups):
        members = groups[project]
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
        images = gate._docker_lines(run, "image", "ls", "-q", image_name)
        stacks.append(
            Stack(
                project=project,
                root=members[0].modules_source[: -len("/modules")],
                containers=sorted(m.name for m in members),
                running=any(m.state == "running" for m in members),
                networks=sorted(networks),
                image=image_name if images else None,
            )
        )
    return stacks


def keep_reason(stack: Stack, framework_root: Path) -> str | None:
    """Why a stack is kept, or None when it is reapable."""
    root = Path(stack.root).resolve()
    framework = Path(framework_root).resolve()
    if root == framework:
        return "the current framework root"
    if framework / "data" in root.parents:
        return "a build of the current framework root"
    if stack.running:
        return "a container is running"
    return None


def reap_stack(stack: Stack, run: Callable[..., subprocess.CompletedProcess]) -> list[str]:
    """Remove a stack's containers, networks and image; return one line per failed removal."""
    argvs = [["rm", "-f", name] for name in stack.containers]
    argvs += [["network", "rm", name] for name in stack.networks]
    if stack.image is not None:
        argvs.append(["image", "rm", stack.image])
    errors = []
    for args in argvs:
        label = " ".join(args)
        try:
            result = run(
                ["docker", *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=_REMOVAL_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            errors.append(f"{label}: timed out after {_REMOVAL_TIMEOUT_S}s")
            continue
        if result.returncode != 0:
            errors.append(f"{label}: {(result.stderr or '').strip()}")
    return errors


def _describe(stack: Stack) -> str:
    return (
        f"{stack.project}  {stack.root}  containers {len(stack.containers)}, "
        f"networks {len(stack.networks)}, image {stack.image or '—'}"
    )


def cmd_reap(
    framework_root: Path,
    *,
    yes: bool = False,
    out: TextIO | None = None,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> int:
    stream = out if out is not None else sys.stdout

    def emit(text: str) -> None:
        print(text, file=stream)

    emit(f"=== deltactl reap (framework root {framework_root})")
    reapable = []
    for stack in framework_stacks(run=run):
        reason = keep_reason(stack, framework_root)
        if reason is None:
            reapable.append(stack)
            emit(f"[reap] {_describe(stack)}")
        else:
            emit(f"[keep ({reason})] {_describe(stack)}")

    if not yes:
        emit(f"=== {len(reapable)} stack(s) to reap; pass --yes to remove them")
        return 0

    failed = 0
    for stack in reapable:
        for error in reap_stack(stack, run=run):
            failed += 1
            emit(f"[FAILED] {stack.project}: {error}")
    networks = gate._docker_lines(run, "network", "ls", "-q")
    emit(
        f"=== reaped {len(reapable)} stack(s), {failed} removal(s) failed; "
        f"{len(networks)} networks on the daemon"
    )
    return 1 if failed else 0
