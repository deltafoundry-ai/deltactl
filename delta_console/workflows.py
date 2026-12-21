"""The workflow commands `init`, `plan` and `run`: factory scripts behind the framework seam.

Each handler is given the framework root its dispatcher resolved and never resolves one itself. No
handler exits the process or prints `error:`: an exception propagates to `main`.
"""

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
    _git,
    _reason,
    create_delta_branch,
    ensure_on_main_clean,
    planned_source,
    scaffold_commit,
    source_commit,
    source_has_commit,
    source_status,
)
from delta_console.scope import scope_check, write_scope
from delta_console.seed import apply_seed, parse_scope, plan_seed
from delta_console.session import load_session, update_session

# DeltaConsoleCycle sets this to a reporter: `(framework_root, project) -> lines`. Core never
# imports `cycle`.
NEXT_REPORT: Callable[[Path, str], list[str]] | None = None

_HOST_ROOT_VAR = "HOST_PROJECT_ROOT"
_HOST_ROOT_LINE = re.compile(rf"^{_HOST_ROOT_VAR}=[^\r\n]*", re.MULTILINE)
_THREAD_PREFIX = "Thread: "


def echo(line: str) -> None:
    print(line, flush=True)


def print_next(framework_root: Path, project: str) -> None:
    """Print the reporter's lines; nothing when no reporter is set."""
    report = NEXT_REPORT
    if report is None:
        return
    for line in report(framework_root, project):
        print(line)


def seed_target_env(framework_root: Path, name: str) -> Path:
    """Write `<root>/data/<name>/.env`: the framework's `.env` with `HOST_PROJECT_ROOT` overridden."""
    target = framework_root / "data" / name
    line = f"{_HOST_ROOT_VAR}={target}"
    source = framework_root / ".env"
    if source.is_file():
        text = source.read_bytes().decode("utf-8")
        # A callable replacement: a `\` in the path is neither an escape nor a group reference.
        if _HOST_ROOT_LINE.search(text):
            text = _HOST_ROOT_LINE.sub(lambda _match: line, text)
        else:
            if text and not text.endswith("\n"):
                text += "\n"
            text += line + "\n"
    else:
        text = line + "\n"
    env_path = target / ".env"
    env_path.write_bytes(text.encode("utf-8"))
    return env_path.resolve()


def _template_names(source: Path) -> list[str]:
    scaffold = source / "scaffold"
    if not scaffold.is_dir():
        return []
    return sorted(entry.name for entry in scaffold.iterdir() if entry.is_dir())


def source_template(source: Path, template: str | None) -> str:
    """The template `init.py` is given for `source`; `ValueError` when none can be named."""
    names = _template_names(source)
    listed = ", ".join(names) if names else "none"
    if template is not None:
        if (source / "scaffold" / template).is_dir():
            return template
        raise ValueError(
            f"{source}/scaffold/{template} does not exist: init.py would make a bare project "
            f"(templates in {source}/scaffold: {listed})"
        )
    if len(names) == 1:
        return names[0]
    raise ValueError(
        f"{source} holds {len(names)} templates under scaffold/ ({listed}): "
        "name one with --template"
    )


async def cmd_init(
    name: str,
    root: Path,
    *,
    source: str | None = None,
    template: str | None = None,
    scope: str | None = None,
) -> int:
    if scope is not None and source is None:
        raise ValueError("--scope needs --source: a scoped build is seeded from a checkout")
    source_path: Path | None = None
    seed_plan = None
    if source is not None:
        source_path = Path(source).resolve()
        if source_path == root.resolve():
            raise ValueError(
                f"{root.resolve()} is the framework root: a framework build takes no --source; "
                "omit it"
            )
        if scope is not None:
            seed_plan = plan_seed(source_path, parse_scope(scope))
        template = source_template(source_path, template)
    preflight(root, "init")
    argv = ["--name", name, "--no-runtime"]
    if source_path is not None:
        argv += ["--source", str(source_path), "--template", template]
    elif template is not None:
        argv += ["--template", template]
    code = await run_script(root, "init", argv, echo)
    if code != 0:
        return code
    env_path = seed_target_env(root, name)
    target_dir = root / "data" / name
    # The commit comes before the install: a failed install must still leave a committed scaffold.
    if (target_dir / ".git").is_dir():
        scaffold_commit(target_dir)
    if seed_plan is not None:
        if not (target_dir / ".git").exists():
            raise RuntimeError(
                f"{name} is not a git repository: a scoped build needs its seed commit"
            )
        commit = apply_seed(target_dir, seed_plan)
        echo(
            f"seeded {len(seed_plan.carried)} carried file(s) for {','.join(seed_plan.scope)} "
            f"from {seed_plan.source} at {seed_plan.head[:12]}: {commit[:12]}"
        )
    if host_direct(target_dir):
        code = await venv_install(target_dir, echo)
        if code != 0:
            echo(f"[FAILED] venv install exited {code}")
            echo("  remedy: python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'")
            return code
    else:
        code = await host_install(target_dir, echo)
        if code != 0:
            echo(f"[FAILED] poetry install exited {code}")
            echo("  remedy: poetry install")
            return code
    echo(f"Seeded {env_path}")
    echo("Next: deltactl plan")
    return 0


def _refuse_uncommitted_source(directive: str, source: Path, files: list[str]) -> None:
    """Raise when `source_commit` found nothing to record; the message names the cause."""
    status = source_status(source, files)
    lines = status.stdout.strip().splitlines() if status.returncode == 0 else []
    if lines:
        raise RuntimeError(
            f"{directive}: {source} holds uncommitted or ignored directive files: "
            + "; ".join(line.strip() for line in lines)
            + ": commit it before planning"
        )
    if source_has_commit(source):
        raise RuntimeError(
            f"{directive}: {source} HEAD holds no {files[0]}: commit it before planning"
        )
    raise RuntimeError(f"{directive}: git found no commit there ({source}): commit it before planning")


def _sha_text(sha: str | None) -> str:
    return sha[:7] if sha else "uncommitted changes"


async def cmd_plan(
    directives: list[str], name: str, framework_root: Path, *, scope=scope_check
) -> int:
    flag = preflight_flag(framework_root, "plan")
    project_dir = framework_root / "data" / name
    ensure_on_main_clean(project_dir)

    for directive in directives:
        planned = planned_source(framework_root, project_dir, directive)
        if planned is not None and source_commit(*planned) is None:
            _refuse_uncommitted_source(directive, *planned)

    res = scope(project_dir, [Path(d).stem for d in directives])
    if res is not None:
        echo(
            f"[deltactl plan] scope: seeded for {','.join(res.seed.scope)} at {res.seed.source[:12]}; "
            f"base {res.plan_source[:12] if res.plan_source else 'none'}; "
            f"changed: {', '.join(res.changed) if res.changed else 'none'}; "
            f"consumers: {', '.join(res.consumers) if res.consumers else 'none'}; "
            f"minimal: {', '.join(res.minimal) if res.minimal else 'none'}"
        )
        if res.gates_rerun:
            echo(f"[deltactl plan] gates to run again (§7.2 changed): {', '.join(res.gates_rerun)}")

    for directive in directives:
        stem = Path(directive).stem
        sidecar = Path(directive).with_suffix(".golden.md")
        if not sidecar.is_absolute():
            sidecar = framework_root / sidecar
        if not sidecar.exists():
            echo(f"[deltactl plan] carry check skipped for {stem}: no golden sidecar")
            continue
        code = await run_script(framework_root, "check_carry", ["--directive", directive], echo)
        if code != 0:
            echo(f"[deltactl plan] carry check failed for {stem} (exit {code}): no branch made, no planner run")
            return code

    create_delta_branch(project_dir, name)
    if res is not None:
        write_scope(project_dir, res)

    for directive in directives:
        stem = Path(directive).stem
        planned = planned_source(framework_root, project_dir, directive)
        sha_before = source_commit(*planned) if planned is not None else None

        def collect(line: str, directive: str = directive) -> None:
            echo(line)
            if line.startswith(_THREAD_PREFIX):
                thread = line[len(_THREAD_PREFIX) :].strip()
                if thread:
                    update_session(project=name, directive=directive, thread=thread)

        code = await run_script(
            framework_root, "plan", ["--directive", directive, flag, name], collect
        )
        if code != 0:
            return code

        trailer: list[str] = []
        if planned is not None:
            sha_after = source_commit(*planned)
            if sha_before is not None and sha_before == sha_after:
                trailer = ["-m", f"Source-Commit: {sha_before}"]
            else:
                echo(
                    f"{planned[0]} changed during the plan of {stem} "
                    f"({_sha_text(sha_before)} -> {_sha_text(sha_after)}): no Source-Commit recorded"
                )
        result = _git(project_dir, ["add", "-A"])
        if result.returncode != 0:
            raise RuntimeError(f"git add -A failed in {project_dir}: {_reason(result)}")
        result = _git(project_dir, ["commit", "-m", f"plan: {stem}", *trailer])
        if result.returncode != 0:
            raise RuntimeError(f"git commit failed in {project_dir}: {_reason(result)}")

    echo(f"Milestones: {project_dir / '.ai' / 'milestones'}")
    if NEXT_REPORT is not None:
        print_next(framework_root, name)
    else:
        echo(f"Next: deltactl run --build {name}")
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
) -> int:
    if not name:
        name = load_session().get("project")
    if not name:
        raise ValueError("no project")
    if not thread:
        thread = load_session().get("thread")
    if not thread:
        raise ValueError("no thread — run `deltactl plan` first or pass --thread")
    flag = preflight_flag(framework_root, "foreman")
    target_dir = framework_root / "data" / name
    if host_direct(target_dir):
        echo(f"{target_dir} has no docker-compose.yml: a host-direct build, no container to start")
    else:
        code = await compose_up(target_dir, echo)
        if code != 0:
            return code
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
