"""Role sessions: `deltactl session <role>` (DeltaConsoleCycle §4.2).

`deltactl session <role> — every Claude role invoked the same way (framework amendment #249).`

Every role constant and helper of a session lives here, never in `cli.py`, `commands/cycle.py` or
Core's `session.py`. `persona_path` is the one place a persona path is built. A built-in role runs
the framework root's persona; the architect routed to a satellite, and a checkout's own role (an
open role), run the checkout's `PROJECT_<ROLE>.md`.
"""

from __future__ import annotations

import difflib
import os
import re
from pathlib import Path

from delta_console.build_records import planned_stems, satellite_root
from delta_console.cli import did_you_mean_build
from delta_console.cycle import (
    ARCHITECT,
    INTEGRATION,
    PROJECT_ARCHITECT,
    REVIEWER,
    Cycle,
    build_cycle,
    missing_review_givens,
    missing_satellite_givens,
    preconditions_path,
    render,
)
from delta_console.framework import SHELL_GUARD_VAR
from delta_console.session import load_session

SESSION_PERSONAS = {
    "architect": "FRAMEWORK_ARCHITECT.md",
    "reviewer": "ADVERSARIAL_REVIEWER.md",
    "integration": "INTEGRATION_ENGINEER.md",
    "coding": "CLAUDE_CODING_AGENT.md",
}
PROJECT_PERSONA = "PROJECT_ARCHITECT.md"
TARGET_ROLES = frozenset({"integration"})
PARENT_ROLES = frozenset({"architect", "reviewer"})
OPEN_ROLE_FORM = re.compile(r"[a-z][a-z0-9_]*")

_PERSONAS_DIR = Path("blueprints") / "personas"
_PROJECT_PREFIX = "PROJECT_"
_MODE1 = "AR_MODE1_PREREVIEW"
_MODE2 = "AR_MODE2_BUILDREVIEW"
_AD_HOC_HINT = "For other integration work, pass --ad-hoc."


# --------------------------------------------------------------------------------------------
# Personas
# --------------------------------------------------------------------------------------------


def project_persona(role: str) -> str:
    """A checkout's persona file for `role`: `PROJECT_<ROLE>.md`."""
    return f"{_PROJECT_PREFIX}{role.upper()}.md"


def persona_path(framework_root: Path, role: str, satellite: Path | None = None) -> Path:
    """The one place a persona path is built: the satellite's `PROJECT_<ROLE>.md`, else the root's."""
    if satellite is not None:
        return Path(satellite) / _PERSONAS_DIR / project_persona(role)
    return Path(framework_root) / _PERSONAS_DIR / SESSION_PERSONAS[role]


def available_roles(framework_root: Path) -> list[str]:
    """The built-in roles whose persona the framework root ships, sorted."""
    return sorted(role for role in SESSION_PERSONAS if persona_path(framework_root, role).exists())


def offered_roles(checkout: Path) -> list[str]:
    """The roles a checkout offers: each `PROJECT_<ROLE>.md` whose role is in `OPEN_ROLE_FORM`."""
    personas = Path(checkout) / _PERSONAS_DIR
    if not personas.is_dir():
        return []
    roles = set()
    for path in personas.glob(f"{_PROJECT_PREFIX}*.md"):
        if not path.is_file():
            continue
        role = path.name[len(_PROJECT_PREFIX) : -len(".md")].lower()
        if OPEN_ROLE_FORM.fullmatch(role) and project_persona(role) == path.name:
            roles.add(role)
    return sorted(roles)


def is_open_role(role: str) -> bool:
    """A role name not in `SESSION_PERSONAS`: a checkout's own role."""
    return role not in SESSION_PERSONAS


def _near_builtin(role: str) -> str:
    """A hint naming the built-in role `role` is close to; never a built-in role at itself."""
    if role in SESSION_PERSONAS:
        return ""
    match = difflib.get_close_matches(role, sorted(SESSION_PERSONAS.keys()), n=1, cutoff=0.8)
    return f" Did you mean the built-in role '{match[0]}'?" if match else ""


# --------------------------------------------------------------------------------------------
# The invocation and its environment
# --------------------------------------------------------------------------------------------


def session_argv(
    framework_root: Path, role: str, model: str | None = None, satellite: Path | None = None
) -> list[str]:
    """`claude --append-system-prompt <persona text> [--model <model>]`; a missing persona raises."""
    path = persona_path(framework_root, role, satellite)
    if not path.is_file():
        if satellite is not None:
            offered = offered_roles(satellite)
            raise FileNotFoundError(
                f"the satellite's persona {path} does not exist. "
                f"Roles this checkout offers: {', '.join(offered) or 'none'}.{_near_builtin(role)}"
            )
        available = available_roles(framework_root)
        raise FileNotFoundError(
            f"the role {role!r} has no persona here: {path} ({SESSION_PERSONAS[role]}) does not "
            f"exist. Roles available here: {', '.join(available) or 'none'}"
        )
    argv = ["claude", "--append-system-prompt", path.read_text(encoding="utf-8")]
    if model:
        argv += ["--model", model]
    return argv


def session_env(role: str) -> dict[str, str]:
    """The caller's environment without the shell guard; `off` for a parent role only."""
    env = {name: value for name, value in os.environ.items() if name != SHELL_GUARD_VAR}
    if role in PARENT_ROLES:
        env[SHELL_GUARD_VAR] = "off"
    return env


# --------------------------------------------------------------------------------------------
# Where a session runs
# --------------------------------------------------------------------------------------------


def _check_role_name(role: str) -> None:
    if not OPEN_ROLE_FORM.fullmatch(role):
        raise ValueError(
            f"{role!r} is not a role name: a role is [a-z][a-z0-9_]* (lower case, a letter first)."
        )


def _open_role_checkout(role: str, *, build: str | None, project: str | None) -> Path:
    """An open role's checkout, refused in the ladder's order before any persona path is built."""
    _check_role_name(role)
    if build is not None:
        raise ValueError(
            f"the role {role!r} is a checkout's own role: it takes --project <checkout>, never --build"
        )
    if project is None:
        raise ValueError(
            f"{role!r} is not a built-in role ({', '.join(sorted(SESSION_PERSONAS))}); a "
            f"checkout's own role needs --project <checkout>.{_near_builtin(role)}"
        )
    checkout = Path(project).expanduser().resolve()
    if not checkout.is_dir():
        raise FileNotFoundError(f"no checkout at {checkout} for the role {role!r}.{_near_builtin(role)}")
    return checkout


def session_satellite(
    framework_root: Path, role: str, *, build: str | None = None, project: str | None = None
) -> Path | None:
    """The checkout a session runs in and reads its persona from, or None for the framework's."""
    if is_open_role(role):
        _check_role_name(role)
    if project is not None:
        hint = did_you_mean_build(framework_root, project)
        if hint:
            raise ValueError(
                f"--project {project} is no checkout directory: it names a build{hint}"
                f"{_near_builtin(role)}"
            )
    if is_open_role(role):
        return _open_role_checkout(role, build=build, project=project)
    if role == "architect":
        if build is not None and project is not None:
            raise ValueError("--project <satellite checkout> and --build <build>: not both")
        if build is not None:
            return satellite_root(Path(framework_root) / "data" / build)
        if project is not None:
            return Path(project).expanduser().resolve()
        return None
    return None


def refuse_project(role: str, project: str | None) -> None:
    """Only the architect and an open role take `--project`: any other built-in role is refused it."""
    if project is not None and not is_open_role(role) and role != "architect":
        raise ValueError(f"the {role!r} role takes no --project")


def session_cwd(
    framework_root: Path, role: str, build: str | None = None, satellite: Path | None = None
) -> Path:
    """Where the session runs: the satellite, the build, or the framework root."""
    framework_root = Path(framework_root)
    if satellite is not None:
        return Path(satellite)
    if role in TARGET_ROLES or (role == "coding" and build is not None):
        if build is None:
            raise ValueError(f"the {role!r} role runs in a build: pass --build <build>")
        project = framework_root / "data" / build
        if not project.is_dir():
            raise FileNotFoundError(f"no build data/{build} under {framework_root}")
        return project
    if role in PARENT_ROLES or role == "coding":
        return framework_root
    return satellite  # an open role: its checkout, which `session_satellite` always gives


# --------------------------------------------------------------------------------------------
# The banner
# --------------------------------------------------------------------------------------------


def _home_written(path: Path) -> str:
    home = Path.home()
    for base in (home, home.resolve()):
        if path == base:
            return "~"
        try:
            rest = path.relative_to(base)
        except ValueError:
            continue
        return f"~/{rest.as_posix()}"
    return str(path)


def session_banner(role: str, cwd: Path, satellite: Path | None, *, flagged: bool) -> list[str]:
    """The architect's banner lines; no line for any other role."""
    if role != "architect":
        return []
    where = _home_written(Path(cwd))
    if satellite is not None:
        return [f"Project Architect (satellite) — {where}"]
    lines = [f"Framework Architect (framework) — {where}"]
    if not flagged:
        lines.append(
            "For a satellite's Project Architect: --project <satellite checkout>, or "
            "--build <satellite build>"
        )
    return lines


# --------------------------------------------------------------------------------------------
# Stage prompts
# --------------------------------------------------------------------------------------------


def _report_path(root: Path, prefix: str, build: str) -> Path:
    """`<prefix>_<build>.md`, or the first free `_r<n>` (n ≥ 2): never an existing report."""
    reports = Path(root) / ".ai" / "reports"
    path = reports / f"{prefix}_{build}.md"
    n = 2
    while path.exists():
        path = reports / f"{prefix}_{build}_r{n}.md"
        n += 1
    return path


def review_brief(satellite: Path, build: str) -> Path:
    return Path(satellite) / ".ai" / "reports" / f"REVIEW_BRIEF_{build}.md"


def step_prompt(cycle: Cycle) -> str:
    return (
        f"Build {cycle.build} (data/{cycle.build}), stage '{cycle.next.stage}'. "
        f"Your step: {cycle.next.action}."
    )


def plan_review_prompt(build: str, path: Path) -> str:
    return (
        f"Mode 1 plan review of {build} (data/{build}): its synthesized milestones, before the "
        f"build. Write the report to {path}."
    )


def satellite_plan_review_prompt(framework_root: Path, satellite: Path, build: str, path: Path) -> str:
    return (
        f"Mode 1 plan review of {build} ({framework_root}/data/{build}), a build of the satellite "
        f"{satellite}: its synthesized milestones, before the build. Read the brief "
        f"{review_brief(satellite, build)} first. The directives are in {satellite}/.ai/_directives. "
        f"Write the report to {path}."
    )


def review_prompt(framework_root: Path, build: str, path: Path) -> str:
    return (
        f"Mode 2 build review of {build} (data/{build}): the preconditions are "
        f"{preconditions_path(framework_root, build)}, the anchor records are in "
        f"{framework_root}/.ai/reports/anchors/{build}. Write the report to {path}."
    )


def satellite_review_prompt(framework_root: Path, satellite: Path, build: str, path: Path) -> str:
    return (
        f"Mode 2 build review of {build} ({framework_root}/data/{build}), a build of the satellite "
        f"{satellite}. Read the brief {review_brief(satellite, build)} first. The directives are in "
        f"{satellite}/.ai/_directives, the anchor records in {satellite}/.ai/reports/anchors/{build}, "
        f"and the gate reports are {satellite}/.ai/reports/GATE_<directive>_{build}.md. Write the "
        f"report to {path}."
    )


def _other_owners_step(cycle: Cycle, owner: str) -> str:
    """The refusal on another owner's step: the owner, its action and its command."""
    lines = [f"the next step on {cycle.build} is not the {owner}'s:"]
    lines += [f"  {line}" for line in render(cycle)[-2:]]
    return "\n".join(lines)


def _build_dir(framework_root: Path, build: str) -> Path:
    project = Path(framework_root) / "data" / build
    if not project.is_dir():
        raise FileNotFoundError(f"no build data/{build} under {framework_root}")
    return project


def _plan_review(framework_root: Path, build: str) -> str:
    project = _build_dir(framework_root, build)
    cycle = build_cycle(framework_root, build)
    plan = next((s for s in cycle.stages if s.name == "plan"), None)
    if plan is None or plan.status != "done":
        raise RuntimeError(
            f"the Mode 1 review of {build} has no plan to review: no plan yet "
            f"(deltactl plan --directive <directive> ... --build {build})"
        )
    if cycle.started:
        raise RuntimeError(
            f"{build} has started, so its plan review is past: its review is the Mode 2 build "
            f"review, deltactl session reviewer --build {build}"
        )
    satellite = satellite_root(project)
    if satellite is None:
        return plan_review_prompt(build, _report_path(framework_root, _MODE1, build))
    brief = review_brief(satellite, build)
    if not brief.is_file():
        raise RuntimeError(
            f"the Mode 1 review of {build} has no brief yet: {brief} (the Project Architect's review brief)"
        )
    path = _report_path(satellite, _MODE1, build)
    return satellite_plan_review_prompt(framework_root, satellite, build, path)


def _build_review(framework_root: Path, build: str) -> str:
    project = _build_dir(framework_root, build)
    satellite = satellite_root(project)
    if satellite is None:
        missing = missing_review_givens(framework_root, build)
    else:
        missing = missing_satellite_givens(build, satellite, planned_stems(project))
    if missing:
        raise RuntimeError(
            f"the Mode 2 review of {build} is missing its givens:\n"
            + "\n".join(f"  {line}" for line in missing)
        )
    if satellite is None:
        return review_prompt(framework_root, build, _report_path(framework_root, _MODE2, build))
    path = _report_path(satellite, _MODE2, build)
    return satellite_review_prompt(framework_root, satellite, build, path)


def _architect_step(framework_root: Path, build: str) -> str:
    project = _build_dir(framework_root, build)
    owner = ARCHITECT if satellite_root(project) is None else PROJECT_ARCHITECT
    cycle = build_cycle(framework_root, build)
    if cycle.next.owner != owner:
        raise RuntimeError(_other_owners_step(cycle, owner))
    return step_prompt(cycle)


def _integration_step(framework_root: Path, build: str) -> str:
    project = _build_dir(framework_root, build)
    satellite = satellite_root(project)
    if satellite is not None:
        raise RuntimeError(
            f"the next step on {build} is not the {INTEGRATION}'s: {build} is a build of the "
            f"satellite {satellite}, whose gate span is the {PROJECT_ARCHITECT}'s: "
            f"deltactl session architect --build {build}\n{_AD_HOC_HINT}"
        )
    cycle = build_cycle(framework_root, build)
    if cycle.next.owner != INTEGRATION:
        raise RuntimeError(f"{_other_owners_step(cycle, INTEGRATION)}\n{_AD_HOC_HINT}")
    return step_prompt(cycle)


def _review_due(framework_root: Path) -> None:
    """A bare reviewer is refused while its session build has a review due."""
    build = load_session().get("project")
    if not build or not isinstance(build, str):
        return
    if not (Path(framework_root) / "data" / build).is_dir():
        return
    cycle = build_cycle(framework_root, build)
    if cycle.next.owner == REVIEWER:
        raise RuntimeError(
            f"the session build {build} has a review due: {cycle.next.command}\n"
            "For a review of no stage, pass --ad-hoc."
        )


def session_stage_prompt(
    framework_root: Path,
    role: str,
    *,
    plan: str | None = None,
    build: str | None = None,
    ad_hoc: bool = False,
) -> str | None:
    """The stage prompt the session starts with, or None for a bare session; refusals raise."""
    framework_root = Path(framework_root)
    if ad_hoc and (plan is not None or (build is not None and role in ("reviewer", "architect"))):
        raise ValueError("--ad-hoc starts no stage")
    if plan is not None:
        if role != "reviewer":
            raise ValueError(f"--plan <build> starts the plan review: the 'reviewer' role, not {role!r}")
        return _plan_review(framework_root, plan)
    if is_open_role(role):
        return None
    if build is not None:
        if role == "reviewer":
            return _build_review(framework_root, build)
        if role == "architect":
            return _architect_step(framework_root, build)
        if role == "integration" and not ad_hoc:
            return _integration_step(framework_root, build)
        return None
    if role == "reviewer" and not ad_hoc:
        _review_due(framework_root)
    return None
