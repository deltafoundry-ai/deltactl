"""Reap the Docker stacks that Directive Loop runs leave on the daemon. No tree on disk is touched.

`cli.main` reports the `RuntimeError` a failed listing raises.
"""

import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from delta_console import gate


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
    """The compose projects that mount a tree's `modules/`, gate subjects excluded."""
    groups: dict[str, list[gate.ContainerMount]] = {}
    # Listing order is kept: a stack's root comes from the container the daemon lists first.
    for mount in gate.docker_container_mounts(run):
        source = mount.modules_source
        if not mount.project or not source.endswith("/modules"):
            continue
        if gate._FOREIGN_MOUNT_RE.search(source):  # a gate subject: `gate cleanup` removes it
            continue
        groups.setdefault(mount.project, []).append(mount)

    stacks = []
    for project, mounts in sorted(groups.items()):
        label = f"label=com.docker.compose.project={project}"
        networks = gate._docker_lines(
            run, "network", "ls", "--filter", label, "--format", "{{.Name}}"
        )
        image = f"{project}-delta"
        stacks.append(
            Stack(
                project=project,
                root=mounts[0].modules_source.removesuffix("/modules"),
                containers=sorted(mount.name for mount in mounts),
                running=any(mount.state == "running" for mount in mounts),
                networks=sorted(networks),
                image=image if gate._docker_lines(run, "image", "ls", "-q", image) else None,
            )
        )
    return stacks


def keep_reason(stack: Stack, framework_root: Path) -> str | None:
    """Why the stack is kept, or None when it is reapable."""
    root = Path(stack.root).resolve()
    current = framework_root.resolve()
    if root == current:
        return "the current framework root"
    if current / "data" in root.parents:
        return "a build of the current framework root"
    if stack.running:
        return "a container is running"
    return None


def reap_stack(
    stack: Stack, run: Callable[..., subprocess.CompletedProcess] = subprocess.run
) -> list[str]:
    """Remove the containers, networks and image, past any failure; return the errors."""
    removals = [("rm", "-f", name) for name in stack.containers]
    removals += [("network", "rm", name) for name in stack.networks]
    if stack.image is not None:
        removals.append(("image", "rm", stack.image))

    errors = []
    for args in removals:
        command = " ".join(args)
        try:
            result = gate._docker(run, ["docker", *args], 60)
        except subprocess.TimeoutExpired:
            errors.append(f"{command}: timed out after 60s")
            continue
        if result.returncode != 0:
            errors.append(f"{command}: {result.stderr.strip()}")
    return errors


def cmd_reap(
    framework_root: Path,
    *,
    yes: bool = False,
    out: TextIO | None = None,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> int:
    """List every framework stack with its verdict; with `yes`, remove the reapable ones."""
    out = out or sys.stdout
    print(f"=== deltactl reap (framework root {framework_root})", file=out)

    reapable = []
    for stack in framework_stacks(run=run):
        reason = keep_reason(stack, framework_root)
        if reason is None:
            reapable.append(stack)
        verdict = "reap" if reason is None else f"keep ({reason})"
        print(
            f"[{verdict}] {stack.project}  {stack.root}  containers {len(stack.containers)}, "
            f"networks {len(stack.networks)}, image {stack.image or '—'}",
            file=out,
        )

    if not yes:
        print(f"=== {len(reapable)} stack(s) to reap; pass --yes to remove them", file=out)
        return 0

    failed = 0
    for stack in reapable:
        for error in reap_stack(stack, run):
            print(f"[FAILED] {stack.project}: {error}", file=out)
            failed += 1

    networks = len(gate._docker_lines(run, "network", "ls", "-q"))
    print(
        f"=== reaped {len(reapable)} stack(s), {failed} removal(s) failed; "
        f"{networks} networks on the daemon",
        file=out,
    )
    return 1 if failed else 0
