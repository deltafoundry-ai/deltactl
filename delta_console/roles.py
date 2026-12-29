"""`deltactl session <role>` — every Claude role invoked the same way (framework amendment #249).

The role constants and helpers: which persona a session appends, where it runs, what environment
it gets and which stage prompt it starts on. Every refusal is raised here, before any session
starts. Nothing here writes or bills.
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
    uncommitted_givens,
    uncommitted_records,
)
from delta_console.framework import SHELL_GUARD_VAR
from delta_console.session import load_session

SESSION_PERSONAS = {
    "architect": "FRAMEWORK_ARCHITECT.md",
    "reviewer": "ADVERSARIAL_REVIEWER.md",
    "integration": "INTEGRATION_ENGINEER.md",
    "coding": "CLAUDE_CODING_AGENT.md",
}
TARGET_ROLES = frozenset({"integration"})
PARENT_ROLES = frozenset({"architect", "reviewer"})
PROJECT_PERSONA = "PROJECT_ARCHITECT.md"
OPEN_ROLE_FORM = re.compile(r"[a-z][a-z0-9_]*")

_PLAN_REVIEW = "AR_MODE1_PREREVIEW"
_BUILD_REVIEW = "AR_MODE2_BUILDREVIEW"


# --- Roles ---------------------------------------------------------------------------------------


def is_open_role(role: str) -> bool:
    """Whether `role` is a checkout's own: any name the console does not build in."""
    return role not in SESSION_PERSONAS


def _near_builtin(role: str) -> str:
    match = difflib.get_close_matches(role, sorted(SESSION_PERSONAS), n=1, cutoff=0.8)
    return f" Did you mean the built-in role '{match[0]}'?" if match else ""


def project_persona(role: str) -> str:
    return f"PROJECT_{role.upper()}.md"


def offered_roles(checkout: Path) -> list[str]:
    """The roles whose `PROJECT_<ROLE>.md` the checkout holds."""
    roles = []
    for path in (checkout / "blueprints" / "personas").glob("PROJECT_*.md"):
        role = path.stem.removeprefix("PROJECT_").lower()
        if OPEN_ROLE_FORM.fullmatch(role) and project_persona(role) == path.name:
            roles.append(role)
    return sorted(roles)


def _require_role_name(role: str) -> None:
    if not OPEN_ROLE_FORM.fullmatch(role):
        raise ValueError(
            f"{role!r} is not a role name: a role is [a-z][a-z0-9_]* (lower case, a letter first)."
            f"{_near_builtin(role)}"
        )


def _open_role_checkout(role: str, *, build: str | None, project: str | None) -> Path:
    """The checkout of an open role; every refusal comes before any persona path is built."""
    _require_role_name(role)
    if build is not None:
        raise ValueError(
            f"the role {role!r} is a checkout's own role: it takes --project <checkout>, never "
            "--build"
        )
    if project is None:
        raise ValueError(
            f"{role!r} is not a built-in role ({', '.join(sorted(SESSION_PERSONAS))}); a "
            f"checkout's own role needs --project <checkout>.{_near_builtin(role)}"
        )
    checkout = Path(project).expanduser().resolve()
    if not checkout.is_dir():
        raise FileNotFoundError(
            f"no checkout at {checkout} for the role {role!r}.{_near_builtin(role)}"
        )
    return checkout


# --- Routing -------------------------------------------------------------------------------------


def refuse_project(role: str, project: str | None) -> None:
    if project is not None and role in SESSION_PERSONAS and role != "architect":
        raise ValueError(f"the {role!r} role takes no --project")


def session_satellite(
    framework_root: Path, role: str, *, build: str | None = None, project: str | None = None
) -> Path | None:
    """The checkout the session is routed to, or None for one that stays with the framework."""
    if is_open_role(role):
        _require_role_name(role)
    if project is not None and (hint := did_you_mean_build(framework_root, project)):
        near = _near_builtin(role) if is_open_role(role) else ""
        raise ValueError(f"--project takes a checkout's path, not a build's name{hint}{near}")
    if is_open_role(role):
        return _open_role_checkout(role, build=build, project=project)
    if role != "architect":
        return None
    if build is not None and project is not None:
        raise ValueError("not both")
    if build is not None:
        return satellite_root(framework_root / "data" / build)
    if project is not None:
        return Path(project).expanduser().resolve()
    return None


def reviewed_satellite(
    framework_root: Path, role: str, *, plan: str | None = None, build: str | None = None
) -> Path | None:
    """The satellite a review session is given reach into."""
    if role == "reviewer" and (plan or build):
        return satellite_root(framework_root / "data" / (plan or build))
    return None


# --- Persona, directory, environment and argv ----------------------------------------------------


def persona_path(
    framework_root: Path, role: str, satellite: Path | None = None, build: str | None = None
) -> Path:
    if satellite is not None:
        return satellite / "blueprints" / "personas" / project_persona(role)
    if role == "coding" and build is not None:
        # The file the Foreman appends for that build.
        return framework_root / "data" / build / "blueprints" / "personas" / SESSION_PERSONAS[role]
    return framework_root / "blueprints" / "personas" / SESSION_PERSONAS[role]


def available_roles(framework_root: Path) -> list[str]:
    return sorted(
        role for role in SESSION_PERSONAS if persona_path(framework_root, role).exists()
    )


def session_cwd(
    framework_root: Path, role: str, build: str | None = None, satellite: Path | None = None
) -> Path:
    if satellite is not None:
        return satellite
    if build is None:
        if role in TARGET_ROLES:
            raise ValueError(f"the {role!r} role requires --build <build>")
        return framework_root
    target = framework_root / "data" / build
    if not target.is_dir():
        raise FileNotFoundError(f"build directory not found: {target}")
    return framework_root if role in PARENT_ROLES else target


def session_env(role: str) -> dict[str, str]:
    """The host's environment, with the shell guard off for a parent role and unset otherwise."""
    env = dict(os.environ)
    env.pop(SHELL_GUARD_VAR, None)
    if role in PARENT_ROLES:
        env[SHELL_GUARD_VAR] = "off"
    return env


def session_argv(
    framework_root: Path,
    role: str,
    model: str | None = None,
    satellite: Path | None = None,
    build: str | None = None,
    reviewed: Path | None = None,
) -> list[str]:
    persona = persona_path(framework_root, role, satellite=satellite, build=build)
    if not persona.exists():
        if satellite is not None:
            # A built-in role is never hinted at itself.
            near = _near_builtin(role) if is_open_role(role) else ""
            raise FileNotFoundError(
                f"the satellite's persona {persona} does not exist. Roles this checkout offers: "
                f"{', '.join(offered_roles(satellite)) or 'none'}.{near}"
            )
        if build is not None and role == "coding":
            raise FileNotFoundError(
                f"the build's coding persona {persona} does not exist: the coding agent of {build} "
                "runs the persona its build holds"
            )
        raise FileNotFoundError(
            f"persona file {persona} for role {role!r} does not exist. Roles available here: "
            f"{', '.join(available_roles(framework_root)) or 'none'}"
        )

    argv = ["claude"]
    if reviewed is not None:
        # Never last: `--allowedTools` takes every following value up to the next flag.
        # The second leading slash marks the rule's path as absolute.
        argv += ["--add-dir", str(reviewed), "--allowedTools", f"Edit(/{reviewed}/.ai/reports/**)"]
    argv += ["--append-system-prompt", persona.read_text(encoding="utf-8")]
    if model is not None:
        argv += ["--model", model]
    return argv


def session_banner(
    role: str, cwd: Path, satellite: Path | None = None, *, flagged: bool
) -> list[str]:
    """Which architect is starting; nothing for another role."""
    if role != "architect":
        return []
    where = str(cwd)
    home = os.environ.get("HOME")
    if home and cwd.is_relative_to(home):
        rest = cwd.relative_to(home).as_posix()
        where = "~" if rest == "." else f"~/{rest}"
    if satellite is not None:
        return [f"Project Architect (satellite) — {where}"]
    lines = [f"Framework Architect (framework) — {where}"]
    if not flagged:
        lines.append(
            "For a satellite's Project Architect: --project <satellite checkout>, or --build "
            "<satellite build>"
        )
    return lines


# --- Report paths and stage prompts --------------------------------------------------------------


def _report_path(root: Path, prefix: str, build: str) -> Path:
    """The report to write: the first name not already taken."""
    reports = root / ".ai" / "reports"
    path = reports / f"{prefix}_{build}.md"
    round_number = 2
    while path.exists():
        path = reports / f"{prefix}_{build}_r{round_number}.md"
        round_number += 1
    return path


def review_brief(satellite: Path, build: str) -> Path:
    return satellite / ".ai" / "reports" / f"REVIEW_BRIEF_{build}.md"


def plan_review_prompt(build: str, path: Path) -> str:
    return (
        f"Mode 1 plan review of {build} (data/{build}): its synthesized milestones, before the "
        f"build. Write the report to {path}."
    )


def satellite_plan_review_prompt(
    framework_root: Path, satellite: Path, build: str, path: Path
) -> str:
    return (
        f"Mode 1 plan review of {build} ({framework_root}/data/{build}), a build of the satellite "
        f"{satellite}: its synthesized milestones, before the build. Read the brief "
        f"{review_brief(satellite, build)} first. The directives are in "
        f"{satellite}/.ai/_directives. Write the report to {path}."
    )


def review_prompt(framework_root: Path, build: str, path: Path) -> str:
    return (
        f"Mode 2 build review of {build} (data/{build}): the preconditions are "
        f"{preconditions_path(framework_root, build)}, the anchor records are in "
        f"{framework_root}/.ai/reports/anchors/{build}. Write the report to {path}."
    )


def satellite_review_prompt(framework_root: Path, satellite: Path, build: str, path: Path) -> str:
    return (
        f"Mode 2 build review of {build} ({framework_root}/data/{build}), a build of the "
        f"satellite {satellite}. Read the brief {review_brief(satellite, build)} first. The "
        f"directives are in {satellite}/.ai/_directives, the anchor records in "
        f"{satellite}/.ai/reports/anchors/{build}, and the gate reports are "
        f"{satellite}/.ai/reports/GATE_<directive>_{build}.md. Write the report to {path}."
    )


def step_prompt(cycle: Any) -> str:
    return (
        f"Build {cycle.build} (data/{cycle.build}), stage '{cycle.next.stage}'. Your step: "
        f"{cycle.next.action}."
    )


def _require_build_dir(framework_root: Path, build: str) -> Path:
    project = framework_root / "data" / build
    if not project.is_dir():
        raise FileNotFoundError(f"build directory not found: {project}")
    return project


def _not_the_step_of(cycle: Any, owner: str) -> str:
    lines = [f"the next step on {cycle.build} is not the {owner}'s:"]
    lines += [f"  {line}" for line in render(cycle)[-2:]]
    return "\n".join(lines)


def _plan_stage_prompt(framework_root: Path, build: str) -> str:
    project = _require_build_dir(framework_root, build)
    cycle = build_cycle(framework_root, build)
    if not any(stage.name == "plan" and stage.status == "done" for stage in cycle.stages):
        # `<directive>` is printed as it stands; the build's own name is filled in (case 28).
        raise RuntimeError(
            f"no plan yet (deltactl plan --directive <directive> ... --build {build})"
        )
    if cycle.started:
        raise RuntimeError(f"deltactl session reviewer --build {build}")

    satellite = satellite_root(project)
    if satellite is None:
        return plan_review_prompt(build, _report_path(framework_root, _PLAN_REVIEW, build))
    brief = review_brief(satellite, build)
    if not brief.exists():
        raise RuntimeError(
            f"the Mode 1 review of {build} has no brief yet: {brief} (the Project Architect's "
            "review brief)"
        )
    if uncommitted_records(satellite, [brief]):
        raise RuntimeError(
            f"the Mode 1 review of {build} reads its brief as committed: commit {brief}"
        )
    report = _report_path(satellite, _PLAN_REVIEW, build)
    return satellite_plan_review_prompt(framework_root, satellite, build, report)


def _build_review_prompt(framework_root: Path, build: str) -> str:
    project = framework_root / "data" / build
    satellite = satellite_root(project)
    stems = planned_stems(project)
    if satellite is None:
        missing = missing_review_givens(framework_root, build)
    else:
        missing = missing_satellite_givens(build, satellite, stems)
    uncommitted = uncommitted_givens(framework_root, build, satellite, stems)
    if missing or uncommitted:
        givens = [*missing, *(f"{path} (not committed)" for path in uncommitted)]
        lines = [f"the Mode 2 review of {build} lacks its givens:"]
        raise RuntimeError("\n".join(lines + [f"  {given}" for given in givens]))

    if satellite is None:
        report = _report_path(framework_root, _BUILD_REVIEW, build)
        return review_prompt(framework_root, build, report)
    report = _report_path(satellite, _BUILD_REVIEW, build)
    return satellite_review_prompt(framework_root, satellite, build, report)


def _architect_stage_prompt(framework_root: Path, build: str) -> str:
    satellite = satellite_root(framework_root / "data" / build)
    owner = ARCHITECT if satellite is None else PROJECT_ARCHITECT
    cycle = build_cycle(framework_root, build)
    if cycle.next.handback:
        # An Operator step whose results the architect records: the prompt names that part.
        return step_prompt(replace(cycle, next=replace(cycle.next, action=cycle.next.handback)))
    if cycle.next.owner != owner:
        raise RuntimeError(_not_the_step_of(cycle, owner))
    return step_prompt(cycle)


def _integration_stage_prompt(framework_root: Path, build: str) -> str:
    if satellite_root(framework_root / "data" / build) is not None:
        raise RuntimeError(
            f"{build} is a satellite build, whose gate span is its Project Architect's: "
            f"deltactl session architect --build {build}"
        )
    cycle = build_cycle(framework_root, build)
    if cycle.next.owner != INTEGRATION:
        raise RuntimeError(
            f"{_not_the_step_of(cycle, INTEGRATION)}\nFor other integration work, pass --ad-hoc."
        )
    return step_prompt(cycle)


def _refuse_a_due_review(framework_root: Path) -> None:
    """A bare reviewer is refused while its session build waits for a review."""
    build = load_session().get("project")
    if not build or not (framework_root / "data" / str(build)).is_dir():
        return
    cycle = build_cycle(framework_root, str(build))
    if cycle.next.owner == REVIEWER:
        raise RuntimeError(
            f"a review of {build} is due: {cycle.next.command} (for other work, pass --ad-hoc)"
        )


def session_stage_prompt(
    framework_root: Path,
    role: str,
    *,
    plan: str | None = None,
    build: str | None = None,
    ad_hoc: bool = False,
) -> str | None:
    """The prompt the session starts on, None to start bare; raises for a stage it must not."""
    if ad_hoc and (plan is not None or (build is not None and role in PARENT_ROLES)):
        raise ValueError("--ad-hoc starts no stage")

    if plan is not None:
        if role != "reviewer":
            raise ValueError("the 'reviewer' role")
        return _plan_stage_prompt(framework_root, plan)

    if build is not None:
        _require_build_dir(framework_root, build)
        if role == "reviewer":
            return _build_review_prompt(framework_root, build)
        if role == "architect":
            return _architect_stage_prompt(framework_root, build)
        if role == "integration":
            return None if ad_hoc else _integration_stage_prompt(framework_root, build)
        if role == "coding":
            return None
        raise ValueError("the 'reviewer' role")

    if role == "reviewer" and not ad_hoc:
        _refuse_a_due_review(framework_root)
    return None
