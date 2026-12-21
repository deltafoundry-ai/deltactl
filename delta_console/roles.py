"""The role sessions: which persona a role runs, where, in what environment, with what prompt.

deltactl session <role> — every Claude role invoked the same way (framework amendment #249).

Everything here reads: the handler in `delta_console.commands.cycle` starts the session.
"""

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

SESSION_PERSONAS: dict[str, str] = {
    "architect": "FRAMEWORK_ARCHITECT.md",
    "reviewer": "ADVERSARIAL_REVIEWER.md",
    "integration": "INTEGRATION_ENGINEER.md",
    "coding": "CLAUDE_CODING_AGENT.md",
}
PROJECT_PERSONA = "PROJECT_ARCHITECT.md"
TARGET_ROLES = frozenset({"integration"})
PARENT_ROLES = frozenset({"architect", "reviewer"})
OPEN_ROLE_FORM = re.compile(r"[a-z][a-z0-9_]*")

_PERSONA_DIR = Path("blueprints") / "personas"
_MODE1_PREFIX = "AR_MODE1_PREREVIEW"
_MODE2_PREFIX = "AR_MODE2_BUILDREVIEW"


# ---- roles ---------------------------------------------------------------------------------------


def is_open_role(role: str) -> bool:
    return role not in SESSION_PERSONAS


def project_persona(role: str) -> str:
    return f"PROJECT_{role.upper()}.md"


def offered_roles(checkout: Path) -> list[str]:
    """The roles a checkout's `PROJECT_<ROLE>.md` files name."""
    roles = []
    for path in (Path(checkout) / _PERSONA_DIR).glob("PROJECT_*.md"):
        role = path.stem.removeprefix("PROJECT_").lower()
        if OPEN_ROLE_FORM.fullmatch(role) and project_persona(role) == path.name:
            roles.append(role)
    return sorted(roles)


def _near_builtin(role: str) -> str:
    if not is_open_role(role):
        return ""
    matches = difflib.get_close_matches(role, sorted(SESSION_PERSONAS), n=1, cutoff=0.8)
    return f" Did you mean the built-in role '{matches[0]}'?" if matches else ""


def _require_role_form(role: str) -> None:
    if not OPEN_ROLE_FORM.fullmatch(role):
        raise ValueError(
            f"{role!r} is not a role name: a role is [a-z][a-z0-9_]* (lower case, a letter first)."
            f"{_near_builtin(role)}"
        )


def _open_role_checkout(role: str, *, build: str | None, project: str | None) -> Path:
    """The checkout an open role runs in; each refusal comes before any persona path is built."""
    _require_role_form(role)
    if build is not None:
        raise ValueError(
            f"the role {role!r} is a checkout's own role: it takes --project <checkout>, never --build"
        )
    if project is None:
        raise ValueError(
            f"{role!r} is not a built-in role ({', '.join(sorted(SESSION_PERSONAS))}); "
            f"a checkout's own role needs --project <checkout>.{_near_builtin(role)}"
        )
    checkout = Path(project).expanduser().resolve()
    if not checkout.is_dir():
        raise FileNotFoundError(f"no checkout at {checkout} for the role {role!r}.{_near_builtin(role)}")
    return checkout


# ---- personas ------------------------------------------------------------------------------------


def persona_path(
    framework_root: Path, role: str, satellite: Path | None = None, build: str | None = None
) -> Path:
    if satellite is not None:
        return Path(satellite) / _PERSONA_DIR / project_persona(role)
    if role == "coding" and build is not None:
        return Path(framework_root) / "data" / build / _PERSONA_DIR / SESSION_PERSONAS[role]
    return Path(framework_root) / _PERSONA_DIR / SESSION_PERSONAS[role]


def available_roles(framework_root: Path) -> list[str]:
    return sorted(role for role in SESSION_PERSONAS if persona_path(framework_root, role).is_file())


# ---- where a session runs ------------------------------------------------------------------------


def refuse_project(role: str, project: str | None) -> None:
    if project is not None and role in (SESSION_PERSONAS.keys() - {"architect"}):
        raise ValueError(f"the {role!r} role takes no --project")


def session_satellite(
    framework_root: Path, role: str, *, build: str | None = None, project: str | None = None
) -> Path | None:
    """The checkout whose `PROJECT_<ROLE>.md` the session runs, or None for the framework's own."""
    if is_open_role(role):
        _require_role_form(role)
    if project is not None:
        hint = did_you_mean_build(framework_root, project)
        if hint:
            raise ValueError(
                f"--project takes a checkout's path, and {project!r} is no directory here"
                f"{hint}{_near_builtin(role)}"
            )
    if is_open_role(role):
        return _open_role_checkout(role, build=build, project=project)
    if role != "architect":
        return None
    if build is not None and project is not None:
        raise ValueError("--build and --project each name the architect's satellite: pass one, not both")
    if build is not None:
        return satellite_root(Path(framework_root) / "data" / build)
    if project is not None:
        return Path(project).expanduser().resolve()
    return None


def _build_dir(framework_root: Path, build: str) -> Path:
    project = Path(framework_root) / "data" / build
    if not build or not project.is_dir():
        raise FileNotFoundError(f"no build directory data/{build} under {framework_root}")
    return project


def session_cwd(
    framework_root: Path, role: str, build: str | None = None, satellite: Path | None = None
) -> Path:
    if satellite is not None:
        return satellite
    if role in TARGET_ROLES:
        if build is None:
            raise ValueError(f"the {role!r} role runs in a build: pass --build <build>")
        return _build_dir(framework_root, build)
    if role == "coding" and build is not None:
        return _build_dir(framework_root, build)
    if role == "coding" or role in PARENT_ROLES:
        return Path(framework_root)
    return satellite


def session_env(role: str) -> dict[str, str]:
    """The environment with the shell guard off for a parent role and unset for every other."""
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
) -> list[str]:
    path = persona_path(framework_root, role, satellite=satellite, build=build)
    if not path.is_file():
        if satellite is not None:
            offered = ", ".join(offered_roles(satellite)) or "none"
            raise FileNotFoundError(
                f"the satellite's persona {path} does not exist. "
                f"Roles this checkout offers: {offered}.{_near_builtin(role)}"
            )
        if role == "coding" and build is not None:
            raise FileNotFoundError(
                f"the build's coding persona {path} does not exist: "
                f"the coding agent of {build} runs the persona its build holds"
            )
        available = ", ".join(available_roles(framework_root)) or "none"
        raise FileNotFoundError(
            f"role {role!r} persona {path} does not exist. Roles available here: {available}"
        )
    argv = ["claude", "--append-system-prompt", path.read_text(encoding="utf-8")]
    if model is not None:
        argv += ["--model", model]
    return argv


def session_banner(role: str, cwd: Path, satellite: Path | None, *, flagged: bool) -> list[str]:
    """Which architect is starting; nothing for any other role."""
    if role != "architect":
        return []
    shown = str(cwd)
    # The home as `$HOME` writes it and as it resolves: a `--project` path arrives resolved.
    for home in (Path.home(), Path.home().resolve()):
        if Path(cwd).is_relative_to(home):
            rest = Path(cwd).relative_to(home)
            shown = "~" if rest == Path(".") else f"~/{rest}"
            break
    if satellite is not None:
        return [f"Project Architect (satellite) — {shown}"]
    lines = [f"Framework Architect (framework) — {shown}"]
    if not flagged:
        lines.append(
            "For a satellite's Project Architect: --project <satellite checkout>, "
            "or --build <satellite build>"
        )
    return lines


# ---- stage prompts -------------------------------------------------------------------------------


def _report_path(root: Path, prefix: str, build: str) -> Path:
    """The report to write: never one that exists."""
    reports = Path(root) / ".ai" / "reports"
    path = reports / f"{prefix}_{build}.md"
    number = 2
    while path.exists():
        path = reports / f"{prefix}_{build}_r{number}.md"
        number += 1
    return path


def review_brief(satellite: Path, build: str) -> Path:
    return Path(satellite) / ".ai" / "reports" / f"REVIEW_BRIEF_{build}.md"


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
        f"and the gate reports are {satellite}/.ai/reports/GATE_<directive>_{build}.md. "
        f"Write the report to {path}."
    )


def step_prompt(cycle: Cycle) -> str:
    return (
        f"Build {cycle.build} (data/{cycle.build}), stage '{cycle.next.stage}'. "
        f"Your step: {cycle.next.action}."
    )


def _require_step_of(cycle: Cycle, owner: str, *extra: str) -> None:
    if cycle.next.owner == owner:
        return
    lines = [f"the next step on {cycle.build} is not the {owner}'s:"]
    # `render` already indents its command line, so the command sits at four spaces here.
    lines += [f"  {line}" for line in render(cycle)[-2:]]
    raise RuntimeError("\n".join([*lines, *extra]))


def _plan_stage_prompt(framework_root: Path, build: str) -> str:
    project = _build_dir(framework_root, build)
    cycle = build_cycle(framework_root, build)
    if not any(stage.name == "plan" and stage.status == "done" for stage in cycle.stages):
        raise RuntimeError(
            f"no plan yet (deltactl plan --directive <directive> ... --build {build})"
        )
    if cycle.started:
        raise RuntimeError(
            f"the build {build} has started: its review is now "
            f"`deltactl session reviewer --build {build}`"
        )
    satellite = satellite_root(project)
    if satellite is None:
        return plan_review_prompt(build, _report_path(framework_root, _MODE1_PREFIX, build))
    brief = review_brief(satellite, build)
    if not brief.is_file():
        raise RuntimeError(
            f"the Mode 1 review of {build} has no brief yet: {brief} "
            "(the Project Architect's review brief)"
        )
    path = _report_path(satellite, _MODE1_PREFIX, build)
    return satellite_plan_review_prompt(framework_root, satellite, build, path)


def _build_review_prompt(framework_root: Path, build: str) -> str:
    project = _build_dir(framework_root, build)
    satellite = satellite_root(project)
    if satellite is None:
        missing = missing_review_givens(framework_root, build)
    else:
        missing = missing_satellite_givens(build, satellite, planned_stems(project))
    if missing:
        raise RuntimeError(
            "\n".join([f"the Mode 2 review of {build} is missing:", *(f"  {line}" for line in missing)])
        )
    if satellite is None:
        path = _report_path(framework_root, _MODE2_PREFIX, build)
        return review_prompt(framework_root, build, path)
    path = _report_path(satellite, _MODE2_PREFIX, build)
    return satellite_review_prompt(framework_root, satellite, build, path)


def _architect_prompt(framework_root: Path, build: str) -> str:
    satellite = satellite_root(_build_dir(framework_root, build))
    cycle = build_cycle(framework_root, build)
    _require_step_of(cycle, ARCHITECT if satellite is None else PROJECT_ARCHITECT)
    return step_prompt(cycle)


def _integration_prompt(framework_root: Path, build: str) -> str:
    if satellite_root(_build_dir(framework_root, build)) is not None:
        raise RuntimeError(
            f"{build} is a satellite build, whose gates are the Project Architect's: "
            f"deltactl session architect --build {build}"
        )
    cycle = build_cycle(framework_root, build)
    _require_step_of(cycle, INTEGRATION, "For other integration work, pass --ad-hoc.")
    return step_prompt(cycle)


def _refuse_review_due(framework_root: Path) -> None:
    """A bare reviewer is refused while the session's build waits on a review.

    A review is due when that build's next step is the Adversarial Reviewer's.
    """
    build = load_session().get("project")
    if not isinstance(build, str) or not build or not (Path(framework_root) / "data" / build).is_dir():
        return
    step = build_cycle(framework_root, build).next
    if step.owner == REVIEWER:
        raise RuntimeError(
            f"a review of {build} is due: {step.command} (or pass --ad-hoc for other review work)"
        )


def session_stage_prompt(
    framework_root: Path,
    role: str,
    *,
    plan: str | None = None,
    build: str | None = None,
    ad_hoc: bool = False,
) -> str | None:
    """The first prompt of a session started for a stage; None for a session started bare."""
    if ad_hoc:
        if plan is not None or (build is not None and role in PARENT_ROLES):
            raise ValueError("--ad-hoc starts no stage")
        return None
    if plan is not None:
        if role != "reviewer":
            raise ValueError(f"--plan starts a plan review: it takes the 'reviewer' role, not {role!r}")
        return _plan_stage_prompt(framework_root, plan)
    if build is None:
        if role == "reviewer":
            _refuse_review_due(framework_root)
        return None
    if role == "reviewer":
        return _build_review_prompt(framework_root, build)
    if role == "architect":
        return _architect_prompt(framework_root, build)
    if role == "integration":
        return _integration_prompt(framework_root, build)
    return None
