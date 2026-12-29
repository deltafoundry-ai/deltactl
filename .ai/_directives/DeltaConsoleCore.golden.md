# Plan: DeltaConsoleCore

**Source:** DeltaConsoleCore Contract `.contract.md` — source of truth for all prescriptions
(signatures, constants, dataclass fields, argv, algorithms, `@produces` surfaces). This overlay
carries milestone structure only; **when overlay and Contract disagree on any prescriptive detail,
follow the Contract.**

**Starting Number:** 1

**Global sections:** §1 + §2 + §3 + §5.1 + §5.2 + §5.3 + §5.5 + §6 + §7.1 + §8

(§5.1 canonical CLI signature and §5.2 single error boundary are cross-cutting CLI discipline every
command milestone respects, so they are global. §5.3 (all Core commands are `$0`) is likewise
cross-cutting discipline — Core owns no billable path — so it is global too, and so is §5.5 (a path
argument, the framework root included, resolved once on entry). §5.4 maps to M2 (framework). §7.2 is the
operator functional gate, intentionally mapped to no milestone. §9, the factory interface, only
declares items other sections prescribe, and is mapped to no milestone.)

**Milestones:**

1. **M1 - CLI Shell + Session State (Covers Contract §4.1).** Author `delta_console/cli.py`, an
   empty `delta_console/commands/__init__.py` and `delta_console/session.py`: the `argparse` shell — `parse_arguments(argv)` with
   `subparsers(dest="command", required=True)`, sync `main(argv) -> int` as the SOLE error boundary
   (`FrameworkUnavailable`→3; `(FileNotFoundError, ValueError, RuntimeError, CalledProcessError, TimeoutExpired)`→2
   with an `error:` line; `SystemExit` propagates), `resolve_framework_root(arg)` from
   `--framework-root`/`$DELTA_FRAMEWORK_ROOT` (SystemExit if unset/not-dir), resolved to an absolute path, NEVER returned as given; every command takes a build as `--build <name>` through `add_build_flag(parser, *, required=False, help=…)` (`--build`, NEVER argparse-required, plus the retired `--project`, `dest="retired_project"`, `help=argparse.SUPPRESS`; `--project` NEVER names a build); `main`, before dispatch, refuses a retired `--project` naming `did you mean --build <value>?`, then a missing required `--build`, then turns a `--build` given as a
   path under `<root>/data/` (`~` expanded) into the build's name and refuses any other path, a bare `.` or `..` included (`_resolve_build_arg(args) -> None`: it rewrites `args.build` once; NO handler calls it, every handler receives the build's name); `did_you_mean_build(framework_root, value)` is the shared hint; a subparser takes
   `--framework-root` only through `_add_framework_root` (`default=argparse.SUPPRESS`), so the
   top-level value survives every subcommand; `prog="deltactl"`; and the console-script
   `deltactl = "delta_console.cli:main"`, NEVER a script named `delta`. The command registry: `CommandRegistry` (`command`,
   `group`, `names`), `CommandGroup.command`, `build_parser()` (the top-level parser and an empty
   registry: how a test registers one module's commands), `discover_commands(registry, package=None)` importing
   each `delta_console.commands` module in sorted name order and calling its `register(registry)`,
   and `main` dispatching `args._handler(args)`; every leaf gets `_add_framework_root` and its
   handler from the registry, so a command module NEVER calls `_add_framework_root` itself: argparse
   refuses the duplicate option. `cli.py` holds NO handler, subparser or dispatch table, and names NO
   command module. M1 registers NO command: each later milestone adds its commands to
   `delta_console/commands/core.py`'s `register(registry)`, with their `_cmd_*` handlers there
   (`init`/`plan`/`run` M3, `follow` M4, `abort`/`finish` M5, `gate` M6, `reap` M7; every other
   directive registers from its own command module): NEVER a stub registered ahead of its owner. Session state in `.delta/session.json`
   (`project`/`thread`/`directive`) via `load_session` (missing, unreadable or not a JSON object→all-None, never raises) /
   `save_session` / `update_session`. The `--help` `context:` block per §4.1. `session.py` holds
   only the three session functions; the role constants and helpers are DeltaConsoleCycle's. `cli.py` imports `FrameworkUnavailable`
   and `SHELL_GUARD_VAR` from `framework.py` (stub them there before M2), never a second class.
   Tests (one test per case, every fixture by value), in `tests/test_cli.py`; the later milestones'
   command tests go to `tests/test_commands_core.py`. At M1 the subcommand flag's (1) runs on a
   leaf the test registers through the registry, and the project path's (2) on a handler the test
   registers; M7 runs both over every Core command. (2) of the subcommand flag
   walks EVERY subparser at any depth: each later milestone's subcommand takes the flag too.
   `tests/conftest.py` autouse-removes `$DELTA_FRAMEWORK_ROOT`, so a test that needs a root sets one,
   and autouse-isolates git config (`GIT_CONFIG_GLOBAL` = `os.devnull`, `GIT_CONFIG_NOSYSTEM=1`):
   NEVER the host's global or system git config, and NEVER a `GIT_AUTHOR_*`/`GIT_COMMITTER_*`
   variable, which would override the identity a command under test passes.
   *Carry:* §7.1 [CLI] 1–7; §7.1 [Session] 1–2, 4; §7.1 [Suite isolation] 1–2
   *Carry:* §4.1 [The help block] (1)–(7); §4.1 [The framework root] (1); §4.1 [A build given as a path] (1)–(8); §4.1 [The subcommand flag] (1)–(2)
   *Carry:* §4.1 [The command registry] (1)–(7)
   `@produces: DeltaConsole/cli.main` `@produces: DeltaConsole/cli.error_boundary` `@produces: DeltaConsole/cli.framework_root` `@produces: DeltaConsole/cli.registry` `@produces: DeltaConsole/cli.build_flag` `@produces: DeltaConsole/session.state`

2. **M2 - Framework Boundary and the Build's Records (Covers Contract §4.2 + §5.4).** Author `delta_console/framework.py`:
   the single shell-into-the-factory seam (no factory Python imported). `SCRIPTS` registry
   (init/plan/foreman → `modules/orchestrator/scripts/*.py`), `class FrameworkUnavailable(RuntimeError)`,
   `SHELL_GUARD_VAR = "DELTA_SHELL_GUARD"`, `is_claude_session_var(name)` (`CLAUDECODE`,
   `CLAUDE_PID`, `CLAUDE_EFFORT`, any `CLAUDE_CODE_*`, but NEVER a name in `CLAUDE_LOGIN_VARS`,
   `CLAUDE_CODE_OAUTH_TOKEN`: the user's login reaches every child), `agent_env()` (`os.environ` without
   `SHELL_GUARD_VAR` and the session variables; every other variable kept),
   `_framework_env()` (start from `agent_env()`, **pop `VIRTUAL_ENV` and `POETRY_ACTIVE`**),
   `_factory_env(root)` (`_framework_env()` + `DELTA_FRAMEWORK_ROOT=str(root.resolve())`: the
   factory's scripts read that variable first, so NEVER let the shell's exported value reach them),
   `resolve_script` (FrameworkUnavailable if missing), `preflight` (`poetry run python <script>
   --help`, cwd=root, env=`_factory_env(root)`, timeout=120, output captured as bytes and the
   stderr tail decoded with `errors="replace"`, clear FrameworkUnavailable on poetry-missing /
   timeout / non-zero; Do NOT capture with `text=True`: a non-UTF-8 byte would exit 2, not 3; its probe `_probe(root, key) -> (script, help)`), `script_build_flag(help_text, script_name)` (`--build` when an argparse option row `^  (?:-\w, )?--build(?![\w-])` declares it, else `--project` when one declares that, else FrameworkUnavailable naming the script; NEVER a substring match: a usage line, description or wrapped help line naming the flag is no option row) and `preflight_flag(root, key)` (the preflight and that flag from ONE `--help` run), async `run_script` (`poetry run python <script> <args>`,
   cwd=root, env=`_factory_env(root)`, stderr→stdout, stream lines to `on_line`, return exit code), and async `compose_up(target_dir, on_line)` — the on-demand runtime bring-up used by
   `run`: spawns `docker compose up -d --build` (cwd=target_dir,
   env=`{**_framework_env(), "HOST_PROJECT_ROOT": str(target_dir.resolve())}` — the override is
   load-bearing: Compose reads the process environment BEFORE the target's `.env`, so the shell's
   ambient `HOST_PROJECT_ROOT` would otherwise win and mis-mount; `target_dir` is the host-absolute
   target root, stderr→stdout, stream lines, return exit code), raising `FrameworkUnavailable` when
   docker is missing; idempotent (already-up → exit 0). And async `host_install(target_dir, on_line)`:
   spawns `poetry install --no-interaction` (cwd=target_dir, env=`_framework_env()`, stdin=DEVNULL,
   stderr→stdout, stream lines, return exit code), raising `FrameworkUnavailable` when poetry is
   missing. `host_direct(target_dir)` (no `docker-compose.yml`) and async `venv_install(target_dir,
   on_line)` (`sys.executable -m venv .venv`, then `.venv/bin/pip install -e .[dev]`, stopping at the
   first failure). All four spawn through one `_stream` helper whose `finally` kills and reaps a
   child still running when the stream ends early: never orphan it. `_stream` splits lines on `\n`
   itself, so a line past 64 KiB is one line, NEVER the `StreamReader`'s `async for`, which
   raises on it. Tests (one test per case, every fixture by value):
   *Carry:* §7.1 [Framework] 1–16; §7.1 [The installers] 1–6
   Then `delta_console/build_records.py` (§4.2.1), pure readers importing no later directive's
   module: `CLOSE_PACKET_TRAILER`, `SUPERSEDED_BY_TRAILER`, `gate_result`, `accepted_fail`,
   `planned_stems` (under `.ai/milestones`, NEVER the build root), `satellite_gate_report` and
   `satellite_root` (the path in the build's `.ai/source_root`, `Path(text.strip())`, whatever else the build holds; an empty or whitespace-only record is NO record, NEVER `Path("")`; with no record a factory build, a replicated `PROJECT_ARCHITECT.md` NEVER naming a satellite, except a pre-record console build: no compose file and the BUILD's own `blueprints/personas/CONSOLE_ARCHITECT.md` → `console_root()`),
   and the second autouse conftest fixture (`console_root()` at an empty tree), added HERE, where
   `console_root` is authored, NEVER before it. Tests, each its own test:
   *Carry:* §4.2.1 1–4
   `@produces: DeltaConsole/build_records.readers` `@produces: DeltaConsole/framework.script_registry` `@produces: DeltaConsole/framework.env_isolation` `@produces: DeltaConsole/framework.preflight` `@produces: DeltaConsole/framework.run_script` `@produces: DeltaConsole/framework.compose_up` `@produces: DeltaConsole/framework.host_install` `@produces: DeltaConsole/framework.venv_install`

3. **M3 - Workflow Commands init/plan/run (Covers Contract §4.3).** Author
   `delta_console/workflows.py`: the three async handlers (dispatched via `asyncio.run`), each
   given the root its `_cmd_*` resolved (`root = resolve_framework_root(args.framework_root)`,
   then `asyncio.run(cmd_<x>(…, root, …))`; a handler NEVER resolves it), then `preflight` (sync:
   called, never awaited) then streaming via `run_script`. `init <name>` → init script **with
   `--no-runtime`** (skeleton only, no docker), then — on exit 0 — `seed_target_env(root, name)`,
   the SOLE writer of the target `.env`: copy framework `.env` secrets into
   `<root>/data/<name>/.env` and **override `HOST_PROJECT_ROOT` to `<root>/data/<name>`** (append if
   the framework `.env` lacks it; minimal `.env` if the framework `.env` is absent), written literally
   (a callable `re.sub` replacement, so a `\` in the path is no group reference). `init` forwards
   `--source` (made absolute against the operator's cwd, never the framework root) and `--template` only when given, but with `--source` the template is ALWAYS checked
   first (`source_template`: the named one must exist under `<source>/scaffold/`, or the source's
   only one is forwarded; else `ValueError`, with neither `preflight` nor the script run). `scaffold/console/` is an input no
   milestone authors, edits or tests: NEVER write a test that reads `scaffold/`. `plan --directive --build` → plan script with `["--directive", d, <flag>, name]`, `<flag>` from `preflight_flag(root, "plan")` (NEVER a hardcoded `--project` or `--build`: an older framework root's scripts take `--project`), and the line collector scans for `Thread:
   <uuid>` and calls `update_session(project=name, directive=d, thread=<uuid>)`, by keyword; `run --build [--thread]
   [--phase1-model] [--phase1-model-map] [--model] [--effort] [--phase1-effort]` → thread from arg,
   else the session's ONLY when its `project` is this build (NEVER another build's thread), `ValueError` if neither, then `<flag> = preflight_flag(root, "foreman")` BEFORE any bring-up, then `compose_up(<root>/data/<name>, …)` on demand (return
   its code without running foreman if non-zero), then foreman script. The foreman argv is
   `["--thread", thread, <flag>, name]` with the Phase-1 routing flags **appended only when
   set** (`--phase1-model <v>` iff `phase1_model is not None`; `--phase1-model-map <p>` iff
   `phase1_model_map is not None`) — a verbatim single-writer passthrough: the console picks
   whether/which, the factory foreman owns the 4-tier resolution `map[n] > map["default"] >
   --phase1-model > --model`; the console never parses the map nor injects a default. `cmd_run`
   gains `phase1_model`/`phase1_model_map` params; `_cmd_run` threads
   `args.phase1_model`/`args.phase1_model_map`. `init`/`plan` need no docker; `run` is the only
   command that brings the container up. `init`, `plan` and `run` each get `--framework-root` from the registry (M1), NEVER from a second `_add_framework_root` call. After the seed and the scaffold commit, `init` awaits
   `host_install(<root>/data/<name>, echo)`; a non-zero install prints `[FAILED] poetry install
   exited <rc>` and returns it without `Next: deltactl plan`. A `host_direct` target gets `venv_install`
   instead, and `run` never calls `compose_up` for it. `workflows.NEXT_REPORT` (None) and `print_next(root, project)`: `plan` prints the reporter's lines
   in place of the fixed next command when it is set, and `run` after a foreman exit 0 or 2, NOT 1;
   a None reporter prints nothing (DeltaConsoleCycle sets it): NEVER import `cycle` from Core.
   *Settled:* how an indented, commented or exported form of the root line in the factory's `.env` is
   read, and whether spaces around the captured thread are stripped, are the builder's: the factory
   writes neither form. Any reading is accepted without a declaration.
   Tests (one test per case, every fixture by value; this milestone HAS a Tests section, its ACs are not one):
   *Carry:* §7.1 [Workflows] 1–8, 10–14; §4.3 1–7
   `@produces: DeltaConsole/commands.core_init` `@produces: DeltaConsole/commands.core_plan` `@produces: DeltaConsole/commands.core_run` `@produces: DeltaConsole/workflows.next_report` `@produces: DeltaConsole/plan.thread_capture` `@produces: DeltaConsole/workflows.seed_env` `@produces: DeltaConsole/workflows.run_compose_up` `@produces: DeltaConsole/run.phase1_routing_passthrough`

4. **M4 - Live Build Feed `follow` (Covers Contract §4.4).** Author
   `delta_console/follow.py`: a `$0`, read-only live view that merges the two files the factory
   already writes to the target's `.claude/` — the foreman lifecycle log `{thread}.jsonl`
   (`event_type` ∈ `MILESTONE_START`/`MILESTONE_END` only; a recovery retry emits a SECOND `MILESTONE_END` per index;
   its payload is FLAT, read as `record["milestone_index"]`, `record["status"]`, `record["duration_seconds"]`, NEVER under a `payload` key)
   and the cumulative `claude_code_events.jsonl` (`type` ∈ tool_use/tool_result/user_prompt_submit/stop;
   **no `milestone_index` field**); both stamp each record `timestamp`. `@dataclass` `MilestoneWindow`/`FollowEvent`/`MilestoneRollup`
   (`field(default_factory=…)`); `resolve_event_sources(project_dir, thread=None)` → `(cli_events_path, lifecycle_path)`, in that order (thread file else
   newest non-cli-events `*.jsonl`; FileNotFoundError if absent); tolerant `_read_jsonl` (skip
   malformed/blank, missing→[]); `milestone_windows` (a closed window's `duration_s` = its END's `duration_seconds`, `None` when absent, never `end - start`) + `attribute_milestone` (FIRST `[start,end]`
   window containing the ts, by TIMESTAMP not a field; a retry's second END with no START between is a window of its own over its index's last START, and an event belongs to the FIRST window containing it in the feed, the phases and the rollup alike); phase inferred from `user_prompt_submit`
   ordinal `min(k,3)` per WINDOW (a retry's window restarts at 1; do NOT count per index; a prompt in no window: `phase=None`); `build_feed(..., from_start=False)` (merge+sort, tool_use→tick, tool_result
   is_error→error, drop pre-first-`MILESTONE_START` unless from_start) + `build_rollup` (per-window
   tool_calls/errors/phases); `render_feed`/`render_rollup` (rich); `async follow(project_dir, *,
   thread=None, poll_s=1.0, once=False, from_start=False, console=None, sleep=asyncio.sleep) -> int`
   (once→one snapshot+rollup→0; else poll-tail via injected `sleep` until Ctrl-C→rollup→0: catch
   `KeyboardInterrupt` AND `asyncio.CancelledError`, the form `asyncio.run` delivers SIGINT in).
   Command `follow <build> [--thread --once --from-start --poll --framework-root]` (`--framework-root` from M1's registry, NEVER a second `_add_framework_root` call) → `project_dir =
   root/data/<build>` → the handler returns `asyncio.run(follow(...))`'s value, NEVER `sys.exit` (§5.2: a handler returns its code), exit 0 on every rendered path (a missing source is `FileNotFoundError`, exit 2 through `main`), never prompts. `args.build` (the positional `build`) is already the build's name (M1's `main` resolved it): do NOT call `_resolve_build_arg` here.
   *Settled:* how the feed reads records no factory writer produces (a second START with no END
   between, a timestamp with no zone or that does not parse) and how it orders equal timestamps or
   shows an event outside every window are the builder's: only this milestone's own render reads
   them. Any reading that keeps the cases below is accepted without a declaration.
   Tests (one test per case, every fixture by value):
   *Carry:* §7.1 [Follow] 1–15
   `@produces: DeltaConsole/follow.event_sources` `@produces: DeltaConsole/follow.merge` `@produces: DeltaConsole/follow.rollup` `@produces: DeltaConsole/commands.core_follow`

5. **M5 - Git Branch Lifecycle + Multi-Directive Plan (Covers Contract §4.5).** This milestone also
   revises the §4.3 `plan`/`run` handlers (those revisions are prescribed inside §4.5). Author
   `delta_console/gitflow.py` (shells `git` in the TARGET repo `data/<project>`,
   no factory Python, no new deps): `_git(project_dir, args)` (`cwd`, capture_output, text,
   timeout=30), `require_own_repo` (RuntimeError naming `not its own git repository` unless
   `git rev-parse --show-toplevel` resolves to the directory itself; called first by
   `ensure_on_main_clean`, `scaffold_commit`, `require_delta_branch`, `merge_to_main`, and through it `abort_to_main` and `finish`.
   Do NOT let git walk up: a `data/<x>` with no `.git` resolves to the framework root),
   `current_branch`, `is_clean` (`git status --porcelain` exits 0 AND is empty: a failed status, empty stdout, is NOT clean),
   `delta_branch_name(project, *, now=None)` → `delta/{%Y%m%d-%H%M%S UTC}-{project}` (now injectable),
   `ensure_on_main_clean` (RuntimeError if branch≠main OR dirty — THE guard),
   `require_delta_branch(project_dir, command)` (ValueError naming the branch unless it starts with
   `DELTA_BRANCH_PREFIX = "delta/"` — `main` and detached `HEAD` included — before any write; returns it),
   `create_delta_branch(project_dir, project, *, now=None)` (`checkout -b`; RuntimeError on a
   non-zero checkout, so a plan never commits on `main`),
   `abort_to_main(project_dir)` (`require_delta_branch(…, "abort")` first, so abort NEVER commits onto `main`; **non-destructive**: if dirty, PIN via `add -A`+`commit -m "WIP:
   aborted <branch>"`, RuntimeError naming a failed `add` or `commit` with NO checkout after it, then `checkout main`, RuntimeError on a non-zero checkout — never
   report "now on main" from the branch; return branch; NEVER delete/stash/discard),
   `merge_to_main(project_dir, branch)` (`checkout main`+`merge`, RuntimeError on either non-zero:
   a failed checkout must never fall through to merging the branch into itself; a merge that
   leaves `MERGE_HEAD` is aborted (`git merge --abort`) BEFORE the raise, which says
   `the merge was aborted, and main is unchanged`: NEVER leave `main` mid-merge),
   `scaffold_commit` (`branch -M main`, `exclude_seeded_env` (`/.env` appended to the build's
   `info/exclude`, so NO commit ever stages the seeded `.env`, whatever the `.gitignore` says),
   `add .`, `commit`: a non-zero rename or `add` raises `git <step> failed in <dir>: <reason>` with
   NO commit after it). Then
   REVISE the §4.3 handlers, keeping `cmd_plan(directives: list[str], name, framework_root)` and
   `cmd_run(name, thread, framework_root, …)` in that argument order: `plan` takes `--directive nargs="+"` — call `preflight_flag(root, "plan")` FIRST (Do NOT cut the
   branch before it: a broken factory would leave an empty delta branch) → `ensure_on_main_clean` →
   `locate_directive` on every directive (a satellite build's bare name is `<satellite>/.ai/_directives/<name>.md`, its relative path `<satellite>/<path>`, NEVER the framework root's or the cwd's; a missing front door is `FileNotFoundError` before any branch, NEVER `commit it`) →
   per directive with a golden sidecar (`Path(d).with_suffix(".golden.md")`, relative to the root)
   the factory's carry check, `run_script(root, "check_carry", ["--directive", d], echo)` with its
   lines streamed, a non-zero exit returned at once with NO branch and NO planner run; a directive
   with no golden runs NO check, printing `[deltactl plan] carry check skipped for <stem>: no golden
   sidecar`, and is planned → `create_delta_branch` once → per directive shell `plan` with the directive as located (a factory build's relative one as given, NEVER resolved) (capture Thread into session) + `git add -A`+`commit -m "plan: <stem>"` (RuntimeError
   naming git's stderr when either fails); the commit adds a second `-m`
   `Source-Commit: <full sha>`, the source's HEAD read before and after the planner, the source
   being a satellite build's satellite (M2's `satellite_root(project_dir)`, a pre-record console
   build included, NEVER reading `.ai/source_root` itself) or, for a factory build, the framework root when `<root>/.git`
   exists (`planned_source`: `<stem>.md`/`.contract.md`/`.golden.md`, a relative directive located
   against the ROOT; `source_commit`: `git status --porcelain --untracked-files=all --ignored --
   <those files>` empty, else None, so an IGNORED file refuses like an untracked one):
   a directive whose files HEAD does not hold is REFUSED before the branch is cut (`commit it before
   planning`); a HEAD that moved, or a None after, commits the plan with NO trailer and prints `changed
   during the plan of <stem>`; a directive outside its source, and a factory build whose root is
   not its own repository, get no trailer and no refusal; a non-zero
   plan exit returns its code at once, with no commit and no later directive; `run`'s `--build` is optional (`add_build_flag`, not required, NO `nargs`: a bare `--build` stays an argparse error), defaulting from
   `load_session().get("project")` (ValueError if neither); each plan commit also records `Plan-Thread: <thread>`, the last its planner printed, in the same trailer
   paragraph, and `run`'s thread is `--thread`, else `planned_thread(<root>/data/<name>)` (None with no `<build>/.git`),
   else the session's as §4.3 says; the revision keeps §4.3's `ValueError(f"no thread recorded for {name} — plan it first or pass --thread")`, NEVER a shorter message, and the project's error says `no project`. Add CLI subcommands `abort --build`
   (→ `abort_to_main`, exit 0) and `finish --build` (→ `require_delta_branch(…, "finish")`, so finish NEVER
   merges a non-delta branch, `merge_to_main`, exit 0); a refusal is exit 2; both never
   prompt/bill; `abort` and `finish` each get `--framework-root` from the registry, as every leaf does, NEVER from a second `_add_framework_root` call. `init` calls `scaffold_commit` only when `data/<name>/.git` is a directory, after the
   seed and BEFORE `host_install`/`venv_install`: Do NOT commit after the install, or a failed one
   leaves no commit and `plan` refused. Foreman loop unchanged — no QA.
   Author `tests/gitrepo.py`, §7.1's test helper (`git`, `init_repo`, `commit_file`, `head`, `status`, `branch_of`, `log`, `snapshot`), imported ONLY as
   `from tests.gitrepo import …`, never `from gitrepo import …`.
   Tests (one test per case, every fixture by value, all on synthetic git repos / stubs):
   *Carry:* §7.1 [Gitflow] 1–18; §4.5 (1)–(29); §4.5 [Scaffold commit tests] (1)–(9)
   *Carry:* §7.1 [Workflows] 9; §7.1 [Session] 3
   `@produces: DeltaConsole/tests.gitrepo` `@produces: DeltaConsole/gitflow.helpers` `@produces: DeltaConsole/gitflow.lifecycle` `@produces: DeltaConsole/commands.core_workflow_git` `@produces: DeltaConsole/commands.core_abort_finish`

6. **M6 - Operator Gate Runs `gate` (Covers Contract §4.6).** Author `delta_console/gate.py` and
   the `gate run` / `gate status` / `gate preflight` / `gate cleanup` subcommands. Discover `scripts/verify_sd<NN><x>_<title>.py` by
   `GATE_SCRIPT_RE`, in `(num, suffix)` order; select by any spelling of a directive id. Before each
   script runs, MOVE every directory in `<build>/data/` to `data/.gate-archive/<stamp>_<script stem>/`
   (files stay; refuse before moving anything while a `<subject>-delta-1` container runs, or when that archive already exists). The stamp is `%Y%m%dT%H%M%SZ`, or `<stamp>-2`, `-3`, … when a run of the same script in that second already took its log or archive: NEVER overwrite a log or merge an archive. Run the
   script from the build root under `python or sys.executable` (Do NOT default to `python3` on
   `PATH`; a `--python` holding a separator is made absolute against the cwd as parsed, `os.path.abspath`, NEVER resolved through its symlink), with
   `stdin=DEVNULL`, stdout+stderr piped, env `{**_framework_env() without GATE_STRIPPED_VARS
   ("PYENV_VERSION", "PYENV_DIR"), "PYTHONUNBUFFERED": "1", "HOST_PROJECT_ROOT": root, "DELTA_FRAMEWORK_ROOT": root}`
   with `root = str(build_dir.resolve())`, even through `cmd_gate_run`, which passes the framework
   root for a satellite build's scripts (below);
   tee each line (read as bytes, decoded with `errors="replace"`) to the terminal and to `.ai/reports/gate_runs/<script stem>_<stamp>.log`; append ONE
   row per run to `.ai/reports/gate_runs/RUNS.md` with its attempt number (rows already recorded for
   that script + 1), outcome (`exit <rc>` or `interrupted`), its archive (`—` when `--no-archive` or nothing moved: NEVER a label naming no archive), the script's sha256 and the mode (`operator` when `DELTA_GATE_OPERATOR` is `1`, else `—`; an older index gains the header, NEVER its rows). `operator_run_ended(build_dir, stem) -> datetime | None` is the END (start plus duration) of the newest `operator` run of `verify_<snake_case(stem)>.py`, whatever its outcome; an unparsable row is passed over, NEVER raised. `cmd_gate_run`'s `clock` defaults to a zero-argument callable returning the UTC now (`lambda: datetime.now(timezone.utc)`), NEVER a naive `datetime.now`: the stamp ends `Z` and the column reads `started (UTC)`. An interruption, a second Ctrl-C while the child is waited for included (then `kill()`, NEVER `terminate()`), is recorded and stops
   the sequence (return 130), and the summary prints `<script file name>: not run` for each script after it; a script
   that exits non-zero does NOT stop it, and the next script runs; otherwise 0 iff every script
   exited 0, else 1. M6's `cmd_gate_run` takes NO `layout` or `carried` keyword: M8 adds
   `layout=check_layout` and M9 `carried=check_carried`, each defaulting to the real check, NEVER
   `None`. `gate status` prints, per
   script, `<sd_id> <file>: runs: <n>, last: <started> attempt <attempt> <outcome>, report: <yes or MISSING>` (`last: never run` with no row), the report being `GATE_<SD_ID>_OPERATOR_PASS.md`: NEVER the outcome without its start and attempt.
   Do NOT delete a subject, overwrite a log, or rewrite a `RUNS.md` row. ONE gate run of a build at
   a time: before the layout check, any archive or any script, take the lock
   `.ai/reports/gate_runs/RUNNING` exclusively, holding the run's pid; a lock whose pid is alive
   refuses the run (`RuntimeError`, nothing archived, run or recorded), a dead or empty one is taken
   over with its `[deltactl gate] stale lock` line, and the run removes its own lock in a `finally`.
   NEVER archive or run while another live run holds the lock.
   `gate preflight` runs nine checks in order, each a `PreflightCheck(name, status, detail, remedy)`
   with status `PASS`, `FAIL` (the span applies the remedy) or `STOP` (the operator's): `.env`
   (`GOOGLE_API_KEY`, `HOST_PROJECT_ROOT` set; `HOST_PROJECT_ROOT == str(build_dir.resolve())`),
   `shell`, `tools` (`claude`, `poetry`, `git`, `docker`), `host venv` (`poetry env info -p` with
   `env=_framework_env()`), `runtime` (`<project>-delta-1` running with this build's `modules/` at
   `/app/modules`), `own subjects`, `foreign subjects`, `networks`
   (`GATE_NETWORK_HEADROOM = 8`) and `stubs` (`gate-stub*` in `/tmp`). Classify a gate-subject
   container by its `/app/modules` mount source: under `<build>/data/` is this build's (FAIL);
   matching `/data/[^/]+/data/[^/]+/modules$` otherwise is another build's (STOP). The `own
   subjects` and `stubs` remedy is `deltactl gate cleanup --build <build>`. Measure network
   headroom by creating up to `needed` bridge networks (`delta-preflight-<pid>-<i>` by default) and
   removing every one created in a `finally`; a removal refused or timed out is a STOP naming them
   (remedy `docker network rm <names>`), NEVER a PASS; a create that times out is a STOP naming that network, and an `OSError` from either command is a STOP too, NEVER a traceback. Return 0 iff every check passes, else 1. Do NOT change the host: preflight names a
   remedy and never applies one, and leaves no probe network. Do NOT print a `.env` value. Do NOT
   classify a subject by its container name or compose labels. Without `docker` on PATH, run no
   `docker` command. The `docker` STOP replaces `runtime`, `own subjects`, `foreign subjects` and
   `networks`, NEVER `stubs`. A container's name is `.Name` without its leading `/`.
   `gate cleanup [--dry-run]` plans, in order: each own subject container (`docker rm -f`); for each
   project in `subject_projects(build_dir)` (the compose `name:` of every subject in `data/` and in
   `data/.gate-archive/<run>/`, ending at whitespace or `#`: `name: p  # a note` is `p`) and the own containers' `com.docker.compose.project` labels, its
   networks (`docker network rm`) and its `<project>-delta` image (`docker image rm`), each only
   when every container using it (`docker ps -a --filter network=<n>` / `ancestor=<image>`,
   each with `--format {{.Names}}`) is an own subject, each listing through
   `_docker_lines` (DEVNULL, timeout 30, `RuntimeError` on a non-zero exit); each removal timeout 60, and a removal that times out is that action's recorded failure (`timed out after 60 s`), the later ones still run;
   each `gate-stub*` in `/tmp`; and each top-level, untracked, non-empty `data/` file byte-identical
   to a tracked file under any name. A dry run prints `[would remove]` lines and removes nothing. A
   run applies the plan (`apply_cleanup` returns the failures only, one `(action, error)` pair per failed action, NEVER one per action), prints `[FAILED]` per failure and any own subject container left, then
   `git status: clean` or `not clean` (`git -C <build> status --short`; a non-zero status is NOT clean, recorded `git status: not clean (git status failed: <stderr>)`; a status that times out or cannot start is NOT clean too, `git status timed out after 30 s` / `git status failed: <error>`, NEVER a traceback, and the record is still committed), then `=== cleanup: <n> removed, <m> failed`, with ` — not clean` appended unless the run returns 0 (any failure, a container left or a dirty tree), then appends a
   `## <stamp> UTC — exit <rc>` section to `.ai/reports/gate_runs/CLEANUP.md` (the summary first,
   each removal with its target in backticks, each failure, the containers left, the status)
   and commits that file alone (`gate: cleanup record (exit <rc>)`; an `add` or `commit` that fails, times out or cannot start prints `[FAILED] cleanup record <path> not committed: <git error>`, exit 1, never a traceback); it returns 0 only when nothing
   failed, none remains, the tree was clean and the record committed. A dry run writes no record.
   Every git call cleanup makes (`ls-files -z`, `status --short`, `add`, `commit`) runs with `stdin=DEVNULL`, captured text and `timeout=30`, by value; the clock is injectable (`clock=`).
   `--build` is REQUIRED on each of `gate run`, `status`, `preflight` and `cleanup` (`add_build_flag(…, required=True)`; no session fallback). Each `gate` leaf gets `--framework-root` from the registry, NEVER from its own `_add_framework_root` call. Each `gate` leaf's handler receives `args.build` as the build's name (M1's `main` resolved it): do NOT call `_resolve_build_arg` here; its root is `resolve_framework_root(args.framework_root)`.
   Cleanup lists, then plans, then prints. Do NOT read a failed listing as none: the first, the
   re-list after the removals, a `docker` listing the plan runs, or `git ls-files`; its
   `RuntimeError` reaches `main` (exit 2) and no record is written. Split each inspect line on `\t` only, never on
   whitespace: an empty mount source is a field.
   Every gate run's log and output begin with `[deltactl gate] calling-session variables stripped:
   <sorted names or none>`, names only. Do NOT remove a subject, `data/.gate-archive/`,
   `data/threads.db` (`staged_inputs` skips it by name, whatever its bytes), the runtime container, or anything another build's container uses; do NOT
   force an image removal. A satellite build's gates (M2's `satellite_root` and `planned_stems`: `verify_<snake_case stem>.py`, its no-scripts line `no gate scripts (scripts/verify_<snake_case stem>.py) in <build>` in `gate status` and the same pattern in `gate run`'s refusal, NEVER `verify_sd*.py`, where `snake_case` splits camel
   case: `DeltaConsoleCore` → `scripts/verify_delta_console_core.py`, Do NOT merely lowercase;
   REQUIRED 38's fixture uses that camel-case stem by value; `DELTA_FRAMEWORK_ROOT` the
   framework root resolved (`str(framework_root.resolve())`: the script's cwd is the build) for a
   satellite script ONLY (`script.stem` set), a factory script keeping the build's root even
   through `cmd_gate_run`; a
   five-check preflight running no docker or poetry, its `tools` probing all four `PREFLIGHT_TOOLS`, or
   `HOST_DIRECT_TOOLS` (`claude`, `git`) when the build has no `docker-compose.yml`: for that build, unless a gate subject in `data/` or the archive
   has a compose file (`uses_docker`), `gate run`'s archive and `gate cleanup` run NO docker command, while cleanup still removes stubs and staged inputs;
   its host venv needing
   executable `.venv/bin/python` and `pytest`).
   REQUIRED tests (one test per case, every fixture by value; names are not prescribed):
   *Carry:* §4.6 1–48
   `@produces: DeltaConsole/gate.discovery` `@produces: DeltaConsole/gate.subject_archive` `@produces: DeltaConsole/gate.run_record` `@produces: DeltaConsole/gate.preflight` `@produces: DeltaConsole/gate.cleanup` `@produces: DeltaConsole/commands.core_gate`

7. **M7 - Framework Stack Reaping `reap` (Covers Contract §4.7).** Author `delta_console/reap.py`
   and the top-level `reap [--yes]` subcommand. `framework_stacks(run)` groups
   `gate.docker_container_mounts(run)` by compose `project` into
   `Stack(project, root, containers, running, networks, image)`, skipping a container with no
   project, a `modules_source` not ending in `/modules`, or a gate subject
   (`/data/[^/]+/data/[^/]+/modules$`); `root` is the source without `/modules`; `image` is
   `<project>-delta` when it exists. `keep_reason(stack, framework_root)` keeps the current root
   (`Path(root).resolve() == framework_root.resolve()`), a build of it (`framework_root.resolve() /
   "data"` in `Path(root).resolve().parents`) and a stack with a running container; containment by
   path, never by string prefix; resolve BOTH sides (a root through a symlink is still kept). `reap_stack` runs `docker rm -f` per container, then `docker network rm` per network, then
   `docker image rm` (no `-f`), and reports each failure without stopping, a removal's
   `TimeoutExpired` included (a `timed out` line, never a traceback). `cmd_reap` prints a
   `[reap]` or `[keep (<reason>)]` line per stack; without `--yes` it removes nothing and returns 0;
   with `--yes` it reaps every reapable stack and returns 1 iff a removal failed. Every listing
   `reap` itself runs (each `network ls` and `image ls`, and the closing `network ls -q` count)
   goes through `gate._docker_lines(run, *args)`, which prepends `docker` (`gate._docker_lines(run, "network", "ls", "-q")`, never a list) (DEVNULL, timeout 30); a stack's `running` is True when any of its `ContainerMount`s has `state == "running"` (a `ContainerMount` has `state`, never `running`); `docker ps -aq` (30 s) and `docker
   inspect` (60 s) are M6's `gate.docker_container_mounts`, called unchanged (do NOT edit M6's
   helpers or give `_docker_lines` a timeout parameter); each removal 60 (REQUIRED 8 by value); a
   failed listing raises, never a count of 0. Do NOT remove a
   tree on disk.
   REQUIRED tests (one test per case, every fixture by value; names are not prescribed):
   *Carry:* §4.7 1–8
   With every Core command now present, M1's three staged cases run over all of them, in
   `tests/test_commands_core.py`, each handler replaced (`plan` given `--directive d`):
   *Carry:* §4.1 [A build given as a path] (2), (5); §4.1 [The subcommand flag] (1)
   `@produces: DeltaConsole/reap.stacks` `@produces: DeltaConsole/commands.core_reap`

8. **M8 - The Directive Layout and the Gate's Layout Check (Covers Contract §4.8).** Author
   `delta_console/layout.py` and `tests/test_layout.py`: `fenced_block(contract_text, section)`
   (the first fenced block under the heading whose id EQUALS `section`, before the next heading of
   its level; `None` with no heading; `ValueError` `§<section> has no fenced block`),
   `owned_paths` (§8.1: each line's text before the first `#` that follows whitespace, stripped; a
   path ending `/` owns everything under it), `consumed_names` (§8.2: each line before its first
   `  #` parsed by `ast.parse`, one absolute `ImportFrom` or `Import`, else `ValueError` with its
   line number), the frozen `Layout` (`owners`, `consumes`, `owner_of`, `roots`), `read_layout`
   (one owner per path, `<path> is owned by both <first> and <second>`), `tracked_files` (`git
   ls-files -z`, timeout 30), `layout_files` (the same with `--cached --others --exclude-standard`:
   the suite's own layout test reads it, NEVER `tracked_files` alone, so a module a milestone adds
   is checked before its commit), `coverage_violations` and `boundary_violations` (every import node,
   function-local ones included; a relative import made absolute from the importer's path; a module
   reaches a tracked file from the tree's root only, `from delta_console import X` of a module X
   being an import of X; a module reaching no tracked file is NOT checked, unless it resolves
   beside the importer (`from gitrepo import …`: the violation says `import it as tests.gitrepo`);
   imports within one stem are free; a listed module import covers every attribute read from it),
   with their messages by value, `plan_source_commit` (the newest `plan: ` commit's `Source-Commit` trailer, or None),
   `layout_source` (M2's `satellite_root`, else the framework root), `read_contracts` (at that
   commit by `git ls-tree` and `git show`, never `_archived/`; the working tree with no commit), and
   `check_layout` returning `LayoutResult`. Then, in M6's `gate.py`, `cmd_gate_run` gains
   `layout=check_layout` and calls it once AFTER M6's run lock is taken, inside its `try` (a live
   lock refuses before any check), and before the first stamp, archive or script, printing the
   `nothing checked`, `clean` or violation lines by value; a violation returns 1 with no script run,
   nothing archived and no `RUNS.md` row. Do NOT edit any other part of `cmd_gate_run` or
   `run_gate_script`. Do NOT read the directives from the build's own tree. There is NO flag that
   skips the check.
   *Settled:* an import that reaches a file no directive owns is no boundary violation, since the
   coverage check reports that file. How M6's earlier gate tests are kept from the real layout check
   (a fixture, a wrapper, an argument) is the builder's. Neither needs a declaration.
   REQUIRED tests (one test per case, every fixture by value, on git repositories the test makes;
   names are not prescribed):
   *Carry:* §4.8 1–17
   `@produces: DeltaConsole/layout.declarations` `@produces: DeltaConsole/layout.check`

9. **M9 - Scoped Builds: the Seed, the Scope Check, the Carried Paths (Covers Contract §4.9).**
   Author `delta_console/seed.py`, `delta_console/scope.py`, `tests/test_seed.py` and
   `tests/test_scope.py`. In `seed.py`: `parse_scope`, `plan_seed` (contracts and layout by M8's
   `read_contracts(source, head)` and `read_layout`, NEVER re-implemented; the carried files from
   `git ls-tree -r HEAD`; its three refusals by value, checked before anything is made),
   `apply_seed` (each file from `git cat-file blob`, NEVER the source's working tree; the mode
   `100755` executable; `.ai/carried` as `<blob>  <path>` lines; ONE commit, subject `seed: carry
   <n> file(s) for <Stem,…>`, trailers `Seed-Source: <40-hex>` and `Seed-Scope: <Stem>,…`),
   `carried_paths`, `carried_changes` (missing → `<path> (missing)`; ONE `git hash-object
   --stdin-paths`; sorted; `[]` with no listing), `check_carried` and `seed_record`. In
   `scope.py`: `plan_base` (the newest `Plan-Source` reachable from the seed's source),
   `routed_text` (the factory's slicer replayed: global sections, then each bullet's `(Covers
   Contract …)` markers on ANY of its lines and each section at the head of a `;`-separated
   `*Carry:*` reference, stripped, on an indented `*Carry:*` line too, ranges expanded, EVERY id a part written in prose holds (`§4.1 and §4.2` is both), spans and
   ancestor intros merged),
   `section_span`, `consumed_tags` (§8.2's comment: producer, bare tag, `None` for `untagged`; a §8.2 with no fenced block RAISES, NEVER `[]`),
   `tag_section` (the tag's declaration line, NEVER the bare backticked tag), `ScopeResult`, `scope_check` (the changed set, the consumers, the minimal scope,
   `gates_rerun` always a sorted list of stems; its two refusals by value) and `write_scope`
   (`.ai/SCOPE.json`, the seven keys in order). Then three handlers gain one keyword each, and
   nothing else in them changes: M3's `cmd_init` gains `scope`, which the `init` leaf passes as `scope=args.scope` (refusals before `preflight`; the
   seed after the scaffold commit, before the install); M5's `cmd_plan` gains `scope=scope_check`
   (after (1a), before the branch; `SCOPE.json` written right after the branch, so the first
   `plan:` commit holds it); M6's `cmd_gate_run` gains `carried=check_carried` (right after M8's
   layout step, before the first stamp, archive or script; a change returns 1 with no script run,
   nothing archived and no `RUNS.md` row). Do NOT check a build with no seed commit. Do NOT write
   into the source. The template's root `conftest.py` is a repository asset: do NOT author or test
   it.
   *Settled:* a §8.2 comment holding a producer and no second word may be read as untagged or
   refused: no contract holds one. Either is accepted without a declaration.
   REQUIRED tests (one test per case, every fixture by value, on git repositories the test makes;
   names are not prescribed):
   *Carry:* §4.9 1–26
   `@produces: DeltaConsole/seed.seed` `@produces: DeltaConsole/seed.carried` `@produces: DeltaConsole/scope.check`
