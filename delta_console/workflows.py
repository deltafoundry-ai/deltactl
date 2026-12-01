"""The workflow handlers `init`, `plan` and `run` (DeltaConsoleCore §4.3).

Each handler is given the framework root its `_cmd_*` dispatcher resolved, runs the factory's
preflight synchronously, then streams the factory script through `run_script`. No handler
resolves the root, calls `sys.exit` or prints an `error:` line: errors propagate to `cli.main`.
`NEXT_REPORT` is the one seam a later directive sets to report the build's next step; Core never
imports the module that sets it. `plan` works on a delta branch cut from the target's clean `main`
(§4.5), and records the commit of the source it planned from as a `Source-Commit` trailer.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

from delta_console.build_records import satellite_root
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
    scaffold_commit,
)
from delta_console.scope import ScopeResult, scope_check, write_scope
from delta_console.seed import apply_seed, parse_scope, plan_seed
from delta_console.session import load_session, update_session

NEXT_REPORT: Callable[[Path, str], list[str]] | None = None

_HOST_PROJECT_ROOT_LINE = re.compile(r"^HOST_PROJECT_ROOT=[^\r\n]*", re.MULTILINE)
_VENV_REMEDY = "python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'"
_THREAD_PREFIX = "Thread: "
_DIRECTIVE_SUFFIXES = (".md", ".contract.md", ".golden.md")
_SOURCE_COMMIT_TRAILER = "Source-Commit"


def _echo(line: str) -> None:
    print(line, flush=True)


def print_next(framework_root: Path, project: str) -> None:
    """Print each line `NEXT_REPORT` gives for `project`; nothing when no reporter is set."""
    if NEXT_REPORT is None:
        return
    for line in NEXT_REPORT(framework_root, project):
        print(line, flush=True)


# --------------------------------------------------------------------------------------------
# init's inputs: the source's template and the target's .env
# --------------------------------------------------------------------------------------------


def source_template(source: Path | str, template: str | None = None) -> str:
    """The template `init` forwards for `source`: the named one, or the source's only one."""
    scaffold = Path(source) / "scaffold"
    names = sorted(p.name for p in scaffold.iterdir() if p.is_dir()) if scaffold.is_dir() else []
    listed = ", ".join(names) or "none"
    if template is not None:
        if (scaffold / template).is_dir():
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


def seed_target_env(framework_root: Path, name: str) -> Path:
    """Write `<root>/data/<name>/.env`: the framework `.env` with `HOST_PROJECT_ROOT` the target's."""
    framework_root = Path(framework_root)
    target_root = str((framework_root / "data" / name).resolve())
    line = f"HOST_PROJECT_ROOT={target_root}"
    source = framework_root / ".env"
    if source.is_file():
        text = source.read_bytes().decode("utf-8")
        if _HOST_PROJECT_ROOT_LINE.search(text):
            text = _HOST_PROJECT_ROOT_LINE.sub(lambda m: line, text)
        else:
            if text and not text.endswith("\n"):
                text += "\n"
            text += line + "\n"
    else:
        text = line + "\n"
    target_env = framework_root / "data" / name / ".env"
    target_env.write_bytes(text.encode("utf-8"))
    return target_env


# --------------------------------------------------------------------------------------------
# The handlers
# --------------------------------------------------------------------------------------------


async def cmd_init(
    name: str,
    framework_root: Path,
    *,
    source: str | None = None,
    template: str | None = None,
    scope: str | None = None,
) -> int:
    """Scaffold `data/<name>` (no runtime), seed its `.env` and install its host environment.

    With `scope`, the build is seeded from `source`: every directive outside the scope has its
    §8.1 files carried from the source's `HEAD` in one `seed:` commit, before the install.
    """
    if scope is not None and source is None:
        raise ValueError("--scope needs --source: a scoped build is seeded from a checkout")
    source_path: Path | None = None
    if source is not None:
        source_path = Path(source).resolve()
        checked = source_template(source_path, template)
        if template is None:
            template = checked
    seed_plan = None
    if scope is not None:
        seed_plan = plan_seed(Path(source).resolve(), parse_scope(scope))
    preflight(framework_root, "init")
    init_args = ["--name", name, "--no-runtime"]
    if source_path is not None:
        init_args += ["--source", str(source_path)]
    if template is not None:
        init_args += ["--template", template]
    rc = await run_script(framework_root, "init", init_args, _echo)
    if rc != 0:
        return rc
    target_env = seed_target_env(framework_root, name)
    target_dir = framework_root / "data" / name
    if (target_dir / ".git").is_dir():
        scaffold_commit(target_dir)
    if seed_plan is not None:
        if not (target_dir / ".git").exists():
            raise RuntimeError(
                f"{target_dir} is not a git repository: a scoped build needs its seed commit"
            )
        commit_hash = apply_seed(target_dir, seed_plan)
        print(
            f"seeded {len(seed_plan.carried)} carried file(s) for {','.join(seed_plan.scope)} "
            f"from {source} at {seed_plan.head[:12]}: {commit_hash[:12]}",
            flush=True,
        )
    if host_direct(target_dir):
        rc = await venv_install(target_dir, _echo)
        if rc != 0:
            print(f"[FAILED] venv install exited {rc}", flush=True)
            print(f"  remedy: cd {target_dir} && {_VENV_REMEDY}", flush=True)
            return rc
    else:
        rc = await host_install(target_dir, _echo)
        if rc != 0:
            print(f"[FAILED] poetry install exited {rc}", flush=True)
            print(f"  remedy: cd {target_dir} && poetry install", flush=True)
            return rc
    print(f"Seeded {target_env}", flush=True)
    print("Next: deltactl plan", flush=True)
    return 0


# --------------------------------------------------------------------------------------------
# plan's source: the checkout a directive is planned from, and its commit
# --------------------------------------------------------------------------------------------


def planned_source(
    framework_root: Path, project_dir: Path, directive: str
) -> tuple[Path, list[str]] | None:
    """The source repository `directive` is planned from and its three files, relative to it.

    The source is a satellite build's satellite, else the framework root when it holds a `.git`;
    a relative directive is located against the framework root. None when there is no source or
    the directive lies outside it.
    """
    framework_root = Path(framework_root)
    satellite = satellite_root(project_dir)
    if satellite is not None:
        source = Path(satellite).resolve()
    elif (framework_root / ".git").exists():
        source = framework_root.resolve()
    else:
        return None
    path = Path(directive)
    if not path.is_absolute():
        path = framework_root / path
    path = path.resolve()
    try:
        relative = path.relative_to(source)
    except ValueError:
        return None
    stem = Path(directive).stem
    files = [(relative.parent / f"{stem}{suffix}").as_posix() for suffix in _DIRECTIVE_SUFFIXES]
    return source, files


def _source_status(source: Path, files: list[str]):
    return _git(
        source, ["status", "--porcelain", "--untracked-files=all", "--ignored", "--", *files]
    )


def source_commit(source: Path, files: list[str]) -> str | None:
    """The source's HEAD when `files` are committed as they stand and HEAD holds the front door."""
    status = _source_status(source, files)
    if status.returncode != 0 or status.stdout.strip():
        return None
    head = _git(source, ["rev-parse", "HEAD"])
    if head.returncode != 0 or not head.stdout.strip():
        return None
    sha = head.stdout.strip()
    if _git(source, ["cat-file", "-e", f"{sha}:./{files[0]}"]).returncode != 0:
        return None
    return sha


def source_has_commit(source: Path) -> bool:
    """True when the source's HEAD names a commit."""
    result = _git(source, ["rev-parse", "--verify", "-q", "HEAD"])
    return result.returncode == 0 and bool(result.stdout.strip())


def _source_refusal(directive: str, source: Path, files: list[str]) -> str:
    status = _source_status(source, files)
    lines = [line for line in status.stdout.splitlines() if line.strip()]
    if lines:
        detail = "uncommitted directive files:\n" + "\n".join(f"  {line}" for line in lines)
    elif source_has_commit(source):
        detail = f"HEAD holds no {files[0]}"
    else:
        detail = "git found no commit there"
    return f"{directive} cannot be planned from {source}: {detail}\ncommit it before planning"


def _golden_sidecar(framework_root: Path, directive: str) -> Path:
    golden = Path(directive).with_suffix(".golden.md")
    return golden if golden.is_absolute() else Path(framework_root) / golden


# --------------------------------------------------------------------------------------------
# plan
# --------------------------------------------------------------------------------------------


async def cmd_plan(
    directives: list[str],
    name: str,
    framework_root: Path,
    *,
    scope: Callable[[Path, list[str]], ScopeResult | None] = scope_check,
) -> int:
    """Plan each directive into build `name` on one delta branch, one commit per directive."""
    root = Path(framework_root)
    flag = preflight_flag(root, "plan")
    project_dir = root / "data" / name
    ensure_on_main_clean(project_dir)

    sources: list[tuple[Path, list[str]] | None] = []
    for directive in directives:
        planned = planned_source(root, project_dir, directive)
        if planned is not None and source_commit(*planned) is None:
            raise RuntimeError(_source_refusal(directive, *planned))
        sources.append(planned)

    res = scope(project_dir, [Path(d).stem for d in directives])
    if res is not None:
        base = res.plan_source[:12] if res.plan_source else "none"
        print(
            f"[deltactl plan] scope: seeded for {','.join(res.seed.scope)} at "
            f"{res.seed.source[:12]}; base {base}; changed: {', '.join(res.changed) or 'none'}; "
            f"consumers: {', '.join(res.consumers) or 'none'}; "
            f"minimal: {', '.join(res.minimal) or 'none'}",
            flush=True,
        )
        if res.gates_rerun:
            print(
                f"[deltactl plan] gates to run again (§7.2 changed): {', '.join(res.gates_rerun)}",
                flush=True,
            )

    for directive in directives:
        stem = Path(directive).stem
        if not _golden_sidecar(root, directive).is_file():
            print(f"[deltactl plan] carry check skipped for {stem}: no golden sidecar", flush=True)
            continue
        rc = await run_script(root, "check_carry", ["--directive", directive], _echo)
        if rc != 0:
            print(
                f"[deltactl plan] carry check failed for {stem} (exit {rc}): "
                "no branch made, no planner run",
                flush=True,
            )
            return rc

    create_delta_branch(project_dir, name)
    if res is not None:
        write_scope(project_dir, res)

    for directive, planned in zip(directives, sources):
        stem = Path(directive).stem
        before = source_commit(*planned) if planned is not None else None

        def collect(line: str, directive: str = directive) -> None:
            _echo(line)
            if line.startswith(_THREAD_PREFIX):
                rest = line[len(_THREAD_PREFIX):]
                update_session(project=name, directive=directive, thread=rest.strip())

        rc = await run_script(root, "plan", ["--directive", directive, flag, name], collect)
        if rc != 0:
            return rc

        message = ["-m", f"plan: {stem}"]
        if planned is not None:
            after = source_commit(*planned)
            if before is not None and after == before:
                message += ["-m", f"{_SOURCE_COMMIT_TRAILER}: {after}"]
            else:
                was = before[:7] if before else "uncommitted changes"
                now = after[:7] if after else "uncommitted changes"
                print(
                    f"{planned[0]} changed during the plan of {stem} ({was} -> {now}): "
                    "no Source-Commit recorded",
                    flush=True,
                )
        for step, args in (("add -A", ["add", "-A"]), ("commit", ["commit", *message])):
            result = _git(project_dir, args)
            if result.returncode != 0:
                raise RuntimeError(f"git {step} failed in {project_dir}: {_reason(result)}")

    print(f"Milestones: {project_dir / '.ai' / 'milestones'}", flush=True)
    if NEXT_REPORT is not None:
        print_next(root, name)
    else:
        print(f"Next: deltactl run --build {name}", flush=True)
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
    """Bring the target's runtime up when it has one, then run the foreman on `thread`.

    An omitted (or empty) build or thread is the session's; the build is resolved first.
    """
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
        _echo(f"{target_dir} has no docker-compose.yml: a host-direct build, no container to start")
    else:
        up_rc = await compose_up(target_dir, _echo)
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
    rc = await run_script(framework_root, "foreman", foreman_args, _echo)
    if rc in (0, 2):
        print_next(framework_root, name)
    return rc
