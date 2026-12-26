"""`deltactl reap`: remove the Docker stacks a framework's finished builds left on the daemon.

A stack is the containers, compose networks and project image of one compose project. Every
listing goes through `gate._docker_lines` (DEVNULL, 30 s) and `gate.docker_container_mounts`; every
removal runs here with DEVNULL and 60 s. Nothing on disk is ever removed.
"""

import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from delta_console import gate

_GATE_SUBJECT = re.compile(r"/data/[^/]+/data/[^/]+/modules$")
_REMOVAL_TIMEOUT_S = 60


@dataclass(frozen=True)
class Stack:
    project: str
    root: str
    containers: list[str]
    running: bool
    networks: list[str]
    image: str | None


def framework_stacks(run=subprocess.run) -> list[Stack]:
    """The compose stacks on the daemon whose containers mount a framework's `modules`."""
    groups: dict[str, list[gate.ContainerMount]] = {}
    for mount in gate.docker_container_mounts(run):
        if not mount.project:
            continue
        if not mount.modules_source.endswith("/modules"):
            continue
        if _GATE_SUBJECT.search(mount.modules_source):
            continue
        groups.setdefault(mount.project, []).append(mount)

    stacks = []
    for project, mounts in groups.items():
        root = mounts[0].modules_source[: -len("/modules")]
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
        has_image = bool(gate._docker_lines(run, "image", "ls", "-q", image_name))
        stacks.append(
            Stack(
                project=project,
                root=root,
                containers=sorted(m.name.lstrip("/") for m in mounts),
                running=any(m.state == "running" for m in mounts),
                networks=sorted(networks),
                image=image_name if has_image else None,
            )
        )
    return sorted(stacks, key=lambda s: s.project)


def keep_reason(stack: Stack, framework_root: Path) -> str | None:
    """Why a stack must be kept, in priority order, or None when it may be reaped."""
    root = Path(stack.root).resolve()
    framework = Path(framework_root).resolve()
    if root == framework:
        return "the current framework root"
    if framework / "data" in root.parents:
        return "a build of the current framework root"
    if stack.running:
        return "a container is running"
    return None


def reap_stack(stack: Stack, run) -> list[str]:
    """Remove a stack's containers, then networks, then image; return each failure."""
    argvs = [["rm", "-f", name] for name in stack.containers]
    argvs += [["network", "rm", name] for name in stack.networks]
    if stack.image is not None:
        argvs.append(["image", "rm", stack.image])
    errors: list[str] = []
    for argv in argvs:
        label = " ".join(argv)
        try:
            result = run(
                ["docker", *argv],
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


def cmd_reap(
    framework_root: Path, *, yes: bool = False, out=None, run=subprocess.run
) -> int:
    out = sys.stdout if out is None else out
    stacks = framework_stacks(run=run)
    out.write(f"=== deltactl reap (framework root {framework_root})\n")
    reapable: list[Stack] = []
    for stack in stacks:
        reason = keep_reason(stack, framework_root)
        prefix = "[reap]" if reason is None else f"[keep ({reason})]"
        if reason is None:
            reapable.append(stack)
        out.write(
            f"{prefix} {stack.project}  {stack.root}  containers {len(stack.containers)}, "
            f"networks {len(stack.networks)}, image {stack.image or '—'}\n"
        )
    if not yes:
        out.write(f"=== {len(reapable)} stack(s) to reap; pass --yes to remove them\n")
        return 0
    failed = 0
    for stack in reapable:
        for error in reap_stack(stack, run):
            failed += 1
            out.write(f"[FAILED] {stack.project}: {error}\n")
    remaining = len(gate._docker_lines(run, "network", "ls", "-q"))
    out.write(
        f"=== reaped {len(reapable)} stack(s), {failed} removal(s) failed; "
        f"{remaining} networks on the daemon\n"
    )
    return 1 if failed else 0
