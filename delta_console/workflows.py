"""The host-orchestrated workflow commands: `init`, `plan` and `run`.

Each handler is given the framework root its dispatcher resolved, then calls `preflight` (sync) and
streams the factory's script through `run_script`. No factory Python is imported.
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
    PLAN_THREAD_TRAILER,
    SOURCE_COMMIT_TRAILER,
    _git,
    _reason,
    create_delta_branch,
    ensure_on_main_clean,
    locate_directive,
    planned_source,
    planned_thread,
    scaffold_commit,
    source_commit,
    source_has_commit,
    source_status,
)
from delta_console.scope import ScopeResult, scope_check, write_scope
from delta_console.seed import apply_seed, parse_scope, plan_seed
from delta_console.session import load_session, update_session

# The reporter a later directive installs: `(framework_root, project) -> lines to print`.
NEXT_REPORT: Callable[[Path, str], list[str]] | None = None

_THREAD_PREFIX = "Thread: "
_HOST_ROOT_LINE = re.compile(r"^HOST_PROJECT_ROOT=.*$", re.MULTILINE)


def echo(line: str) -> None:
    print(line, flush=True)


def print_next(framework_root: Path, project: str) -> None:
    """Print the reporter's lines; nothing when no reporter is installed."""
    if NEXT_REPORT is None:
        return
    for line in NEXT_REPORT(framework_root, project):
        print(line)


def seed_target_env(framework_root: Path, name: str) -> Path:
    """Write `<root>/data/<name>/.env`: the framework `.env` with `HOST_PROJECT_ROOT` overridden."""
    target_env = Path(framework_root) / "data" / name / ".env"
    host_line = f"HOST_PROJECT_ROOT={Path(framework_root) / 'data' / name}"
    framework_env = Path(framework_root) / ".env"
    if not framework_env.is_file():
        target_env.write_text(host_line + "\n", encoding="utf-8")
        return target_env.resolve()
    content = framework_env.read_text(encoding="utf-8")
    content, count = _HOST_ROOT_LINE.subn(lambda m: host_line, content)
    if count == 0:
        if content and not content.endswith("\n"):
            content += "\n"
        content += host_line + "\n"
    target_env.write_text(content, encoding="utf-8")
    return target_env.resolve()


def _template_names(scaffold: Path) -> list[str]:
    if not scaffold.is_dir():
        return []
    return sorted(path.name for path in scaffold.iterdir() if path.is_dir())


def source_template(source: Path | str, template: str | None = None) -> str:
    """The scaffold template `init` forwards: the named one, or the source's only one."""
    source_path = Path(source).resolve()
    scaffold = source_path / "scaffold"
    names = _template_names(scaffold)
    listed = ", ".join(names) if names else "none"
    if template is not None:
        if not (scaffold / template).is_dir():
            raise ValueError(
                f"{source_path}/scaffold/{template} does not exist: init.py would make a bare "
                f"project (templates in {source_path}/scaffold: {listed})"
            )
        return template
    if len(names) == 1:
        return names[0]
    raise ValueError(
        f"{source_path} holds {len(names)} templates under scaffold/ ({listed}): "
        f"name one with --template"
    )


async def cmd_init(
    name: str,
    framework_root: Path,
    *,
    source: str | None = None,
    template: str | None = None,
    scope: str | None = None,
) -> int:
    extra: list[str] = []
    seed_plan = None
    if scope is not None and source is None:
        raise ValueError("--scope needs --source: a scoped build is seeded from a checkout")
    if source is not None:
        source_path = Path(source).resolve()
        if source_path == Path(framework_root).resolve():
            raise ValueError(
                f"{source_path} is the framework root: a framework build takes no --source; "
                f"omit it"
            )
        selected = source_template(source_path, template)
        extra = ["--source", str(source_path), "--template", selected]
        if scope is not None:
            seed_plan = plan_seed(source_path, parse_scope(scope))
    elif template is not None:
        extra = ["--template", template]

    preflight(framework_root, "init")
    rc = await run_script(framework_root, "init", ["--name", name, "--no-runtime", *extra], echo)
    if rc != 0:
        return rc

    env_path = seed_target_env(framework_root, name)
    print(f"seeded {env_path}")

    target_dir = Path(framework_root) / "data" / name
    if (target_dir / ".git").is_dir():
        scaffold_commit(target_dir)
    if seed_plan is not None:
        if not (target_dir / ".git").exists():
            raise RuntimeError(
                f"{target_dir} is not a git repository: a scoped build needs its seed commit"
            )
        commit = apply_seed(target_dir, seed_plan)
        print(
            f"seeded {len(seed_plan.carried)} carried file(s) for {','.join(seed_plan.scope)} "
            f"from {seed_plan.source} at {seed_plan.head[:12]}: {commit[:12]}"
        )
    if host_direct(target_dir):
        install_rc = await venv_install(target_dir, echo)
        if install_rc != 0:
            print(
                f"[FAILED] venv install exited {install_rc}\n"
                f"Remedy: python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'"
            )
            return install_rc
    else:
        install_rc = await host_install(target_dir, echo)
        if install_rc != 0:
            print(f"[FAILED] poetry install exited {install_rc}\nRemedy: poetry install in target")
            return install_rc

    print("Next: deltactl plan")
    return 0


def _short(sha: str | None) -> str:
    return "uncommitted changes" if sha is None else sha[:7]


def _refuse_uncommitted(source: Path, files: list[str], stem: str) -> None:
    """Raise the reason `source_commit` found no commit for a directive's files."""
    status = source_status(source, files)
    lines = [line for line in status.stdout.splitlines() if line.strip()] if status.returncode == 0 else []
    if lines:
        raise RuntimeError(
            f"directive {stem} in {source} is not committed: {'; '.join(lines)}; "
            f"commit it before planning"
        )
    if source_has_commit(source):
        raise RuntimeError(
            f"directive {stem} in {source}: HEAD holds no {files[0]}; commit it before planning"
        )
    raise RuntimeError(
        f"directive {stem} in {source}: git found no commit there; commit it before planning"
    )


async def cmd_plan(
    directives: list[str],
    name: str,
    framework_root: Path,
    *,
    scope: Callable[[Path, list[str]], ScopeResult | None] = scope_check,
) -> int:
    root = Path(framework_root)
    flag = preflight_flag(root, "plan")
    project_dir = root / "data" / name
    ensure_on_main_clean(project_dir)

    located = [locate_directive(root, project_dir, d) for d in directives]
    sources = [planned_source(root, project_dir, d) for d in located]
    for d, source in zip(located, sources):
        if source is not None and source_commit(*source) is None:
            _refuse_uncommitted(source[0], source[1], Path(d).stem)

    scope_res = scope(project_dir, [Path(d).stem for d in directives])
    if scope_res is not None:
        base = scope_res.plan_source[:12] if scope_res.plan_source else "none"
        print(
            f"[deltactl plan] scope: seeded for {', '.join(scope_res.seed.scope)} at "
            f"{scope_res.seed.source[:12]}; base {base}; "
            f"changed: {', '.join(scope_res.changed) or 'none'}; "
            f"consumers: {', '.join(scope_res.consumers) or 'none'}; "
            f"minimal: {', '.join(scope_res.minimal) or 'none'}"
        )
        if scope_res.gates_rerun:
            print(
                f"[deltactl plan] gates to run again (§7.2 changed): "
                f"{', '.join(scope_res.gates_rerun)}"
            )

    for d in located:
        stem = Path(d).stem
        golden = Path(d).with_suffix(".golden.md")
        if not golden.is_absolute():
            golden = root / golden
        if not golden.is_file():
            print(f"[deltactl plan] carry check skipped for {stem}: no golden sidecar")
            continue
        rc = await run_script(root, "check_carry", ["--directive", d], echo)
        if rc != 0:
            print(
                f"[deltactl plan] carry check failed for {stem} (exit {rc}): "
                f"no branch made, no planner run"
            )
            return rc

    create_delta_branch(project_dir, name)
    if scope_res is not None:
        write_scope(project_dir, scope_res)

    for d, source in zip(located, sources):
        stem = Path(d).stem
        before = source_commit(*source) if source is not None else None
        captured: list[str] = []

        def collector(line: str) -> None:
            echo(line)
            if line.startswith(_THREAD_PREFIX):
                thread = line[len(_THREAD_PREFIX) :].strip()
                if thread:
                    captured.append(thread)
                    update_session(project=name, directive=d, thread=thread)

        rc = await run_script(root, "plan", ["--directive", d, flag, name], collector)
        if rc != 0:
            return rc

        trailers: list[str] = []
        if source is not None:
            after = source_commit(*source)
            if before is not None and before == after:
                trailers.append(f"{SOURCE_COMMIT_TRAILER}: {before}")
            else:
                print(
                    f"{source[0]} changed during the plan of {stem} "
                    f"({_short(before)} -> {_short(after)}): no Source-Commit recorded"
                )
        if captured:
            trailers.append(f"{PLAN_THREAD_TRAILER}: {captured[-1]}")

        added = _git(project_dir, ["add", "-A"])
        if added.returncode != 0:
            raise RuntimeError(f"git add -A failed in {project_dir}: {_reason(added)}")
        message = ["commit", "-m", f"plan: {stem}"]
        if trailers:
            message += ["-m", "\n".join(trailers)]
        committed = _git(project_dir, message)
        if committed.returncode != 0:
            raise RuntimeError(f"git commit failed in {project_dir}: {_reason(committed)}")

    print(f"milestones: {project_dir / '.ai' / 'milestones'}")
    if NEXT_REPORT is not None:
        print_next(root, name)
    else:
        print(f"Next: deltactl run --build {name}")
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
    session = load_session()
    if not name:
        name = session.get("project")
    if not name:
        raise ValueError("no project")
    if not thread:
        thread = planned_thread(Path(framework_root) / "data" / name)
    if not thread and session.get("project") == name:
        thread = session.get("thread")
    if not thread:
        raise ValueError(f"no thread recorded for {name} — plan it first or pass --thread")

    flag = preflight_flag(framework_root, "foreman")

    target_dir = Path(framework_root) / "data" / name
    if host_direct(target_dir):
        echo(f"{target_dir} has no docker-compose.yml: a host-direct build, no container to start")
    else:
        up_rc = await compose_up(target_dir, echo)
        if up_rc != 0:
            return up_rc

    foreman_args = ["--thread", thread, flag, name]
    if phase1_model is not None:
        foreman_args += ["--phase1-model", phase1_model]
    if phase1_model_map is not None:
        foreman_args += ["--phase1-model-map", phase1_model_map]
    if model is not None:
        foreman_args += ["--model", model]
    if effort is not None:
        foreman_args += ["--effort", effort]
    if phase1_effort is not None:
        foreman_args += ["--phase1-effort", phase1_effort]

    rc = await run_script(framework_root, "foreman", foreman_args, echo)
    if rc in (0, 2):
        print_next(framework_root, name)
    return rc
