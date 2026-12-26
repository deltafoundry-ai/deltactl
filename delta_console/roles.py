"""Role sessions: `deltactl session <role>` — every Claude role invoked the same way (framework
amendment #249).

This module owns the role constants, persona resolution, the session's working directory and
environment, the stage prompt a session starts on, and the refusal ladder that runs before any
interactive Claude session is spawned. `commands/cycle.py` only registers the command and runs
`claude`; `cli.py` and `session.py` hold none of it.
"""

import difflib
import os
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from delta_console.build_records import planned_stems, satellite_root
from delta_console.cli import did_you_mean_build
from delta_console.cycle import (
    ARCHITECT,
    INTEGRATION,
    PROJECT_ARCHITECT,
    REVIEWER,
    build_cycle,
    missing_review_givens,
    missing_satellite_givens,
    preconditions_path,
    render,
)
from delta_console.framework import SHELL_GUARD_VAR
from delta_console.session import load_session

SESSION_PERSONAS: dict[str, str] = {
    "architect": "FRAMEWORK_ARCHITECT.md",
    "reviewer": "ADVERSARIAL_REVIEWER.md",
    "integration": "INTEGRATION_ENGINEER.md",
    "coding": "CLAUDE_CODING_AGENT.md",
}
PROJECT_PERSONA: str = "PROJECT_ARCHITECT.md"
TARGET_ROLES: frozenset[str] = frozenset({"integration"})
PARENT_ROLES: frozenset[str] = frozenset({"architect", "reviewer"})
OPEN_ROLE_FORM = re.compile(r"[a-z][a-z0-9_]*")

_PERSONAS_DIR = Path("blueprints") / "personas"
_PROJECT_PREFIX = "PROJECT_"
_OWNER_BY_ROLE = {"architect": ARCHITECT, "integration": INTEGRATION}


# ---------------------------------------------------------------------------------------------
# Open roles and the near-built-in hint
# ---------------------------------------------------------------------------------------------


def is_open_role(role: str) -> bool:
    return role not in SESSION_PERSONAS


def _near_builtin(role: str) -> str:
    """` Did you mean the built-in role '<m>'?` for a name near one; a built-in never hints itself."""
    candidates = [name for name in sorted(SESSION_PERSONAS) if name != role]
    matches = difflib.get_close_matches(role, candidates, n=1, cutoff=0.8)
    return f" Did you mean the built-in role {matches[0]!r}?" if matches else ""


def project_persona(role: str) -> str:
    return f"{_PROJECT_PREFIX}{role.upper()}.md"


def offered_roles(checkout: Path) -> list[str]:
    """The roles a checkout's `blueprints/personas/PROJECT_*.md` files offer, sorted."""
    personas = Path(checkout) / _PERSONAS_DIR
    if not personas.is_dir():
        return []
    roles = []
    for path in personas.glob(f"{_PROJECT_PREFIX}*.md"):
        if not path.is_file():
            continue
        name = path.name[len(_PROJECT_PREFIX) : -len(".md")].lower()
        if OPEN_ROLE_FORM.fullmatch(name) and project_persona(name) == path.name:
            roles.append(name)
    return sorted(roles)


def persona_path(
    framework_root: Path,
    role: str,
    satellite: Path | None = None,
    build: str | None = None,
) -> Path:
    """The one place a persona path is built."""
    framework_root = Path(framework_root)
    if role == "coding" and build is not None:
        path = framework_root / "data" / build / _PERSONAS_DIR / SESSION_PERSONAS["coding"]
        if not path.exists():
            raise FileNotFoundError(
                f"the build's coding persona {path} does not exist: the coding agent of {build} "
                "runs the persona its build holds"
            )
        return path
    if satellite is not None:
        path = Path(satellite) / _PERSONAS_DIR / project_persona(role)
        if not path.exists():
            offered = ", ".join(offered_roles(satellite)) or "none"
            raise FileNotFoundError(
                f"the satellite's persona {path} does not exist. "
                f"Roles this checkout offers: {offered}.{_near_builtin(role)}"
            )
        return path
    if role not in SESSION_PERSONAS:
        raise ValueError(
            f"{role!r} is not a built-in role ({', '.join(sorted(SESSION_PERSONAS))}); "
            f"a checkout's own role needs --project <checkout>.{_near_builtin(role)}"
        )
    return framework_root / _PERSONAS_DIR / SESSION_PERSONAS[role]


def available_roles(framework_root: Path) -> list[str]:
    return sorted(
        role
        for role in SESSION_PERSONAS
        if persona_path(framework_root, role).exists()
    )


# ---------------------------------------------------------------------------------------------
# The refusal ladder: the role's name, --project, the checkout
# ---------------------------------------------------------------------------------------------


def _check_role_form(role: str) -> None:
    if not OPEN_ROLE_FORM.fullmatch(role):
        raise ValueError(
            f"{role!r} is not a role name: a role is [a-z][a-z0-9_]* "
            f"(lower case, a letter first).{_near_builtin(role)}"
        )


def refuse_project(role: str, project: str | None) -> None:
    if project is not None and role in SESSION_PERSONAS and role != "architect":
        raise ValueError(f"the {role!r} role takes no --project")


def _open_role_checkout(role: str, *, build: str | None, project: str | None) -> Path:
    _check_role_form(role)
    if build is not None:
        raise ValueError(
            f"the role {role!r} is a checkout's own role: it takes --project <checkout>, "
            "never --build"
        )
    if project is None:
        raise ValueError(
            f"{role!r} is not a built-in role ({', '.join(sorted(SESSION_PERSONAS))}); "
            f"a checkout's own role needs --project <checkout>.{_near_builtin(role)}"
        )
    resolved = Path(project).expanduser().resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(
            f"no checkout at {resolved} for the role {role!r}.{_near_builtin(role)}"
        )
    return resolved


def session_satellite(
    framework_root: Path,
    role: str,
    *,
    build: str | None = None,
    project: str | None = None,
) -> Path | None:
    """The checkout a session runs for: the architect's satellite or an open role's checkout."""
    framework_root = Path(framework_root)
    open_role = is_open_role(role)
    if open_role:
        _check_role_form(role)
    if project is not None:
        hint = did_you_mean_build(framework_root, project)
        if hint:
            raise ValueError(
                f"--project {project!r} is a build's name, not a checkout's path{hint}"
                f"{_near_builtin(role) if open_role else ''}"
            )
    if open_role:
        return _open_role_checkout(role, build=build, project=project)
    if role != "architect":
        return None
    if build is not None and project is not None:
        raise ValueError("architect takes --build or --project, not both")
    if project is not None:
        return Path(project).expanduser().resolve()
    if build is not None:
        build_dir = framework_root / "data" / build
        if not build_dir.is_dir():
            raise FileNotFoundError(f"no build directory data/{build} under {framework_root}")
        return satellite_root(build_dir)
    return None


def session_cwd(
    framework_root: Path,
    role: str,
    build: str | None = None,
    satellite: Path | None = None,
) -> Path:
    framework_root = Path(framework_root)
    if satellite is not None:
        return Path(satellite)
    if role in TARGET_ROLES or role == "coding":
        if build is None:
            if role == "coding":
                return framework_root
            raise ValueError(f"the {role!r} role runs in a build: pass --build <build>")
        build_dir = framework_root / "data" / build
        if not build_dir.is_dir():
            raise FileNotFoundError(f"no build directory data/{build} under {framework_root}")
        return build_dir
    if role in PARENT_ROLES:
        return framework_root
    raise ValueError(
        f"{role!r} is a checkout's own role: it needs --project <checkout>.{_near_builtin(role)}"
    )


# ---------------------------------------------------------------------------------------------
# Environment, banner, reach
# ---------------------------------------------------------------------------------------------


def session_env(role: str) -> dict[str, str]:
    """`os.environ` without the shell guard; `off` only for a parent role."""
    env = {key: value for key, value in os.environ.items() if key != SHELL_GUARD_VAR}
    if role in PARENT_ROLES:
        env[SHELL_GUARD_VAR] = "off"
    return env


def _home_form(path: Path) -> str:
    path = Path(path)
    home = Path.home()
    for base in (home, home.resolve()):
        try:
            relative = path.relative_to(base)
        except ValueError:
            continue
        return "~" if not relative.parts else f"~/{relative.as_posix()}"
    return str(path)


def session_banner(
    role: str, cwd: Path, satellite: Path | None, *, flagged: bool
) -> list[str]:
    if role != "architect":
        return []
    shown = _home_form(cwd)
    if satellite is not None:
        return [f"Project Architect (satellite) — {shown}"]
    lines = [f"Framework Architect (framework) — {shown}"]
    if not flagged:
        lines.append(
            "For a satellite's Project Architect: --project <satellite checkout>, "
            "or --build <satellite build>"
        )
    return lines


def reviewed_satellite(
    framework_root: Path,
    role: str,
    *,
    plan: str | None = None,
    build: str | None = None,
) -> Path | None:
    """The satellite a reviewer's session reaches into: only for a satellite build's review."""
    if role == "reviewer" and (plan or build):
        return satellite_root(Path(framework_root) / "data" / (plan or build))
    return None


# ---------------------------------------------------------------------------------------------
# Report paths and prompts
# ---------------------------------------------------------------------------------------------


def _report_path(root: Path, prefix: str, build: str) -> Path:
    reports = Path(root) / ".ai" / "reports"
    first = reports / f"{prefix}_{build}.md"
    if not first.exists():
        return first
    n = 2
    while (reports / f"{prefix}_{build}_r{n}.md").exists():
        n += 1
    return reports / f"{prefix}_{build}_r{n}.md"


def review_brief(satellite: Path, build: str) -> Path:
    return Path(satellite) / ".ai" / "reports" / f"REVIEW_BRIEF_{build}.md"


def step_prompt(cycle: Any) -> str:
    return (
        f"Build {cycle.build} (data/{cycle.build}), stage '{cycle.next.stage}'. "
        f"Your step: {cycle.next.action}."
    )


def plan_review_prompt(build: str, path: Path) -> str:
    return (
        f"Mode 1 plan review of {build} (data/{build}): its synthesized milestones, "
        f"before the build. Write the report to {path}."
    )


def satellite_plan_review_prompt(
    framework_root: Path, satellite: Path, build: str, path: Path
) -> str:
    return (
        f"Mode 1 plan review of {build} ({framework_root}/data/{build}), a build of the "
        f"satellite {satellite}: its synthesized milestones, before the build. "
        f"Read the brief {review_brief(satellite, build)} first. "
        f"The directives are in {satellite}/.ai/_directives. Write the report to {path}."
    )


def review_prompt(framework_root: Path, build: str, path: Path) -> str:
    return (
        f"Mode 2 build review of {build} (data/{build}): the preconditions are "
        f"{preconditions_path(framework_root, build)}, the anchor records are in "
        f"{framework_root}/.ai/reports/anchors/{build}. Write the report to {path}."
    )


def satellite_review_prompt(
    framework_root: Path, satellite: Path, build: str, path: Path
) -> str:
    return (
        f"Mode 2 build review of {build} ({framework_root}/data/{build}), a build of the "
        f"satellite {satellite}. Read the brief {review_brief(satellite, build)} first. "
        f"The directives are in {satellite}/.ai/_directives, the anchor records in "
        f"{satellite}/.ai/reports/anchors/{build}, and the gate reports are "
        f"{satellite}/.ai/reports/GATE_<directive>_{build}.md. Write the report to {path}."
    )


def _another_owners_step(cycle: Any, owner: str) -> RuntimeError:
    lines = "\n".join(f"  {line}" for line in render(cycle)[-2:])
    return RuntimeError(f"the next step on {cycle.build} is not the {owner}'s:\n{lines}")


def _require_dir(framework_root: Path, build: str) -> Path:
    build_dir = Path(framework_root) / "data" / build
    if not build_dir.is_dir():
        raise FileNotFoundError(f"no build directory data/{build} under {framework_root}")
    return build_dir


def _plan_prompt(framework_root: Path, plan: str) -> str:
    build_dir = _require_dir(framework_root, plan)
    cycle = build_cycle(framework_root, plan)
    if not any(stage.name == "plan" and stage.status == "done" for stage in cycle.stages):
        raise RuntimeError(f"no plan yet (deltactl plan --directive <directive> ... --build {plan})")
    if cycle.started:
        raise RuntimeError(
            f"build {plan} has already started: use deltactl session reviewer --build {plan}"
        )
    satellite = satellite_root(build_dir)
    if satellite is not None:
        brief = review_brief(satellite, plan)
        if not brief.exists():
            raise RuntimeError(
                f"the Mode 1 review of {plan} has no brief yet: {brief} "
                "(the Project Architect's review brief)"
            )
        return satellite_plan_review_prompt(
            framework_root, satellite, plan, _report_path(satellite, "AR_MODE1_PREREVIEW", plan)
        )
    return plan_review_prompt(plan, _report_path(framework_root, "AR_MODE1_PREREVIEW", plan))


def _reviewer_build_prompt(framework_root: Path, build: str, build_dir: Path) -> str:
    satellite = satellite_root(build_dir)
    if satellite is not None:
        missing = missing_satellite_givens(build, satellite, planned_stems(build_dir))
    else:
        missing = missing_review_givens(framework_root, build)
    if missing:
        raise RuntimeError(
            f"the Mode 2 review of {build} lacks its givens:\n"
            + "\n".join(f"  {line}" for line in missing)
        )
    if satellite is not None:
        return satellite_review_prompt(
            framework_root,
            satellite,
            build,
            _report_path(satellite, "AR_MODE2_BUILDREVIEW", build),
        )
    return review_prompt(
        framework_root, build, _report_path(framework_root, "AR_MODE2_BUILDREVIEW", build)
    )


def _architect_build_prompt(framework_root: Path, build: str, build_dir: Path) -> str:
    on_satellite = satellite_root(build_dir) is not None
    owner = PROJECT_ARCHITECT if on_satellite else ARCHITECT
    cycle = build_cycle(framework_root, build)
    if cycle.next.owner != owner and not cycle.next.handback:
        raise _another_owners_step(cycle, owner)
    if cycle.next.handback:
        cycle = replace(cycle, next=replace(cycle.next, action=cycle.next.handback))
    return step_prompt(cycle)


def _integration_build_prompt(framework_root: Path, build: str, build_dir: Path) -> str:
    if satellite_root(build_dir) is not None:
        raise RuntimeError(
            f"{build} is a satellite build: its gate span is the Project Architect's — "
            f"deltactl session architect --build {build}"
        )
    cycle = build_cycle(framework_root, build)
    if cycle.next.owner != INTEGRATION:
        error = _another_owners_step(cycle, INTEGRATION)
        raise RuntimeError(f"{error}\nFor other integration work, pass --ad-hoc.")
    return step_prompt(cycle)


def session_stage_prompt(
    framework_root: Path,
    role: str,
    *,
    plan: str | None = None,
    build: str | None = None,
    ad_hoc: bool = False,
) -> str | None:
    """The prompt a session starts on, or None; a refusal raises before any session starts."""
    framework_root = Path(framework_root)
    if ad_hoc:
        if plan is not None or (build is not None and role in ("reviewer", "architect")):
            raise ValueError("--ad-hoc starts no stage")
        return None
    if plan is not None:
        if role != "reviewer":
            raise ValueError("the 'reviewer' role takes --plan")
        return _plan_prompt(framework_root, plan)
    if is_open_role(role):
        return None
    if build is not None:
        build_dir = _require_dir(framework_root, build)
        if role == "reviewer":
            return _reviewer_build_prompt(framework_root, build, build_dir)
        if role == "architect":
            return _architect_build_prompt(framework_root, build, build_dir)
        if role == "integration":
            return _integration_build_prompt(framework_root, build, build_dir)
        return None
    if role == "reviewer":
        due = load_session().get("project")
        if due and (framework_root / "data" / str(due)).is_dir():
            cycle = build_cycle(framework_root, str(due))
            if cycle.next.owner == REVIEWER:
                raise RuntimeError(
                    f"a review is due on {due}: {cycle.next.command} — or pass --ad-hoc "
                    "to start the reviewer with no stage"
                )
    return None


# ---------------------------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------------------------


def session_argv(
    framework_root: Path,
    role: str,
    model: str | None = None,
    satellite: Path | None = None,
    build: str | None = None,
    reviewed: Path | None = None,
) -> list[str]:
    path = persona_path(framework_root, role, satellite=satellite, build=build)
    if not path.exists():
        raise FileNotFoundError(
            f"the role {role!r} has no persona here: {path.name} ({path}) does not exist. "
            f"Roles available here: {', '.join(available_roles(framework_root)) or 'none'}"
        )
    argv = ["claude"]
    if reviewed is not None:
        argv += [
            "--add-dir",
            str(reviewed),
            "--allowedTools",
            f"Edit(/{Path(reviewed).resolve()}/.ai/reports/**)",
        ]
    argv += ["--append-system-prompt", path.read_text()]
    if model is not None:
        argv += ["--model", model]
    return argv
