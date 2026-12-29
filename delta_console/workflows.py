"""The `init`, `plan` and `run` workflows over the framework boundary."""

import re
from collections.abc import Callable
from pathlib import Path

from delta_console.framework import (
    compose_up,
    host_direct,
    host_install,
    preflight,
    preflight_flag,
    run_script,
    venv_install,
)
from delta_console.gitflow import (
    PLAN_THREAD_TRAILER,
    _git,
    _reason,
    _source_status,
    create_delta_branch,
    ensure_on_main_clean,
    locate_directive,
    planned_source,
    planned_thread,
    scaffold_commit,
    source_commit,
    source_has_commit,
)
from delta_console.scope import scope_check, write_scope
from delta_console.seed import apply_seed, parse_scope, plan_seed
from delta_console.session import load_session, update_session

# A later directive sets this; with None there is no report.
NEXT_REPORT: Callable[[Path, str], list[str]] | None = None

_ROOT_LINE = re.compile(r"^HOST_PROJECT_ROOT=.*$", re.MULTILINE)
_THREAD_PREFIX = "Thread: "


def print_next(framework_root: Path, project: str) -> None:
    if NEXT_REPORT is not None:
        for line in NEXT_REPORT(framework_root, project):
            print(line)


def seed_target_env(framework_root: Path, name: str) -> Path:
    """Write the target's `.env`: the framework's, with `HOST_PROJECT_ROOT` set to the target.

    The sole writer of that file. The target directory must already exist.
    """
    target = framework_root.resolve() / "data" / name
    root_line = f"HOST_PROJECT_ROOT={target}"
    framework_env = framework_root / ".env"
    if not framework_env.exists():
        content = f"{root_line}\n"
    else:
        content = framework_env.read_text(encoding="utf-8")
        if _ROOT_LINE.search(content):
            # A callable: a backslash in the path is no escape and no group reference.
            content = _ROOT_LINE.sub(lambda _: root_line, content)
        else:
            if content and not content.endswith("\n"):
                content += "\n"
            content += f"{root_line}\n"
    env_path = target / ".env"
    env_path.write_text(content, encoding="utf-8")
    return env_path


def source_template(source: Path | str, template: str | None) -> str:
    """The template of `source` that `init` is to use; `ValueError` if it names none."""
    scaffold = Path(source) / "scaffold"
    names = sorted(p.name for p in scaffold.iterdir() if p.is_dir()) if scaffold.is_dir() else []
    listed = ", ".join(names) or "none"
    if template is not None:
        if not (scaffold / template).is_dir():
            raise ValueError(
                f"{source}/scaffold/{template} does not exist: init.py would make a bare project "
                f"(templates in {source}/scaffold: {listed})"
            )
        return template
    if len(names) != 1:
        raise ValueError(
            f"{source} holds {len(names)} templates under scaffold/ ({listed}): "
            "name one with --template"
        )
    return names[0]


async def cmd_init(
    name: str,
    root: Path,
    *,
    source: str | None = None,
    template: str | None = None,
    echo: Callable[[str], None] = print,
    scope: str | None = None,
) -> int:
    init_args = ["--name", name, "--no-runtime"]
    if source is not None:
        resolved_source = Path(source).resolve()  # against the operator's cwd, not the root
        if resolved_source == root.resolve():
            raise ValueError(
                f"{root.resolve()} is the framework root: a framework build takes no --source; "
                "omit it"
            )
        template = source_template(resolved_source, template)
        init_args += ["--source", str(resolved_source)]
    if template is not None:
        init_args += ["--template", template]

    seed = None
    if scope is not None:  # every refusal of the seed comes before anything is made
        if source is None:
            raise ValueError("--scope needs --source: a scoped build is seeded from a checkout")
        seed = plan_seed(Path(source).resolve(), parse_scope(scope))

    preflight(root, "init")
    code = await run_script(root, "init", init_args, echo)
    if code != 0:
        return code
    env_path = seed_target_env(root, name)

    target = root / "data" / name
    # Before the install: a failed one must still leave the commit `plan` needs.
    if (target / ".git").is_dir():
        scaffold_commit(target)
    elif seed is not None:
        raise RuntimeError(
            f"{target} is not a git repository: a scoped build needs its seed commit"
        )
    if seed is not None:
        commit = apply_seed(target, seed)
        echo(
            f"seeded {len(seed.carried)} carried file(s) for {','.join(seed.scope)} from "
            f"{seed.source} at {seed.head[:12]}: {commit[:12]}"
        )
    if host_direct(target):
        code = await venv_install(target, echo)
        if code != 0:
            echo(f"[FAILED] venv install exited {code}")
            echo(f"In {target}: python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'")
            return code
    else:
        code = await host_install(target, echo)
        if code != 0:
            echo(f"[FAILED] poetry install exited {code}")
            echo(f"In {target}: poetry install")
            return code

    echo(f"Seeded {env_path}")
    echo("Next: deltactl plan")
    return 0


def _uncommitted(directive: str, source: Path, files: list[str]) -> str:
    """Why `plan` refuses a directive whose files the source's `HEAD` does not hold."""
    why = ", ".join(_source_status(source, files).stdout.splitlines())
    if not why:
        if source_has_commit(source):
            why = f"HEAD holds no {files[0]}"
        else:
            why = "git found no commit there"
    return f"{directive} is not committed in {source}: {why}; commit it before planning"


async def _check_carry(
    framework_root: Path, directives: list[str], echo: Callable[[str], None]
) -> int:
    """Run the carry check on each directive with a golden sidecar; return a failure's code."""
    for directive in directives:
        stem = Path(directive).stem
        if not (framework_root / directive).with_suffix(".golden.md").is_file():
            echo(f"[deltactl plan] carry check skipped for {stem}: no golden sidecar")
            continue
        code = await run_script(framework_root, "check_carry", ["--directive", directive], echo)
        if code != 0:
            echo(
                f"[deltactl plan] carry check failed for {stem} (exit {code}): "
                "no branch made, no planner run"
            )
            return code
    return 0


async def cmd_plan(
    directives: list[str],
    name: str,
    framework_root: Path,
    echo: Callable[[str], None] = print,
    scope: Callable = scope_check,
) -> int:
    """Plan each directive on one new delta branch of the build, one commit each."""
    # Every refusal comes before the branch: a failed one must leave none behind.
    flag = preflight_flag(framework_root, "plan")
    project_dir = framework_root / "data" / name
    ensure_on_main_clean(project_dir)

    plans = []
    for given in directives:
        directive = locate_directive(framework_root, project_dir, given)
        plans.append((directive, planned_source(framework_root, project_dir, directive)))
    for directive, source in plans:
        if source is not None and source_commit(*source) is None:
            raise RuntimeError(_uncommitted(directive, *source))
    scoped = scope(project_dir, [Path(d).stem for d in directives])
    if scoped is not None:
        echo(
            f"[deltactl plan] scope: seeded for {', '.join(scoped.seed.scope)} at "
            f"{scoped.seed.source[:12]}; base "
            f"{scoped.plan_source[:12] if scoped.plan_source else 'none'}; "
            f"changed: {', '.join(scoped.changed) if scoped.changed else 'none'}; "
            f"consumers: {', '.join(scoped.consumers) if scoped.consumers else 'none'}; "
            f"minimal: {', '.join(scoped.minimal) if scoped.minimal else 'none'}"
        )
        if scoped.gates_rerun:
            echo(
                "[deltactl plan] gates to run again (§7.2 changed): "
                f"{', '.join(scoped.gates_rerun)}"
            )
    code = await _check_carry(framework_root, [directive for directive, _ in plans], echo)
    if code != 0:
        return code

    create_delta_branch(project_dir, name)
    if scoped is not None:
        write_scope(project_dir, scoped)  # the first `plan:` commit holds it
    for directive, source in plans:
        code = await _plan_one(framework_root, name, directive, source, flag, echo)
        if code != 0:
            return code

    echo(f"Milestones: {project_dir / '.ai' / 'milestones'}")
    if NEXT_REPORT is not None:
        print_next(framework_root, name)
    else:
        echo(f"Next: deltactl run --build {name}")
    return 0


async def _plan_one(
    framework_root: Path,
    name: str,
    directive: str,
    source: tuple[Path, list[str]] | None,
    flag: str,
    echo: Callable[[str], None],
) -> int:
    """Run the planner on one directive and commit its plan; a non-zero code commits nothing."""
    project_dir = framework_root / "data" / name
    stem = Path(directive).stem
    threads: list[str] = []

    def collect(line: str) -> None:
        echo(line)
        if line.startswith(_THREAD_PREFIX):
            thread = line.removeprefix(_THREAD_PREFIX).strip()
            threads.append(thread)
            update_session(project=name, directive=directive, thread=thread)

    before = source_commit(*source) if source is not None else None
    code = await run_script(
        framework_root, "plan", ["--directive", directive, flag, name], collect
    )
    if code != 0:
        return code

    trailers = []
    if source is not None:
        after = source_commit(*source)
        if before is not None and before == after:
            trailers.append(f"Source-Commit: {before}")
        else:
            was, now = (sha[:7] if sha else "uncommitted changes" for sha in (before, after))
            echo(
                f"{source[0]} changed during the plan of {stem} ({was} -> {now}): "
                "no Source-Commit recorded"
            )
    if threads and threads[-1]:
        trailers.append(f"{PLAN_THREAD_TRAILER}: {threads[-1]}")

    commit = ["commit", "-m", f"plan: {stem}"]
    if trailers:
        commit += ["-m", "\n".join(trailers)]
    for step, args in (("add -A", ["add", "-A"]), ("commit", commit)):
        result = _git(project_dir, args)
        if result.returncode != 0:
            raise RuntimeError(f"git {step} failed in {project_dir}: {_reason(result)}")
    return 0


async def cmd_run(
    name: str | None,
    thread: str | None,
    framework_root: Path,
    phase1_model: str | None = None,
    phase1_model_map: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    phase1_effort: str | None = None,
    echo: Callable[[str], None] = print,
) -> int:
    session = load_session()
    name = name or session["project"]
    if not name:
        raise ValueError("no project")
    # The build's own record of its plan outranks the session, which follows the cwd.
    thread = thread or planned_thread(framework_root / "data" / name)
    # Only this build's thread: another project's is never lent.
    if not thread and session["project"] == name:
        thread = session["thread"]
    if not thread:
        raise ValueError(f"no thread recorded for {name} — plan it first or pass --thread")

    flag = preflight_flag(framework_root, "foreman")
    target = framework_root / "data" / name
    if host_direct(target):
        echo(f"{target} has no docker-compose.yml: a host-direct build, no container to start")
    else:
        up_code = await compose_up(target, echo)
        if up_code != 0:
            return up_code

    # Passed through as given: the factory's foreman owns precedence and defaults.
    foreman_args = ["--thread", thread, flag, name]
    for option, value in (
        ("--phase1-model", phase1_model),
        ("--phase1-model-map", phase1_model_map),
        ("--model", model),
        ("--effort", effort),
        ("--phase1-effort", phase1_effort),
    ):
        if value is not None:
            foreman_args += [option, value]

    code = await run_script(framework_root, "foreman", foreman_args, echo)
    if code in (0, 2):
        print_next(framework_root, name)
    return code
