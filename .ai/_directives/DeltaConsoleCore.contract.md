# Strategic Directive: DeltaConsoleCore — Contract

## 1. Project Goal

Build **`deltactl`** — **DeltaConsoleCore**, the operator CLI shell + host-orchestration + git
workflow foundation for the Directive Loop console: **`init / plan / run / follow / abort /
finish`**, and the operator's `gate / reap`. This is the **first of four directives** (Core → Promote → Release → Cycle);
DeltaConsolePromote, DeltaConsoleRelease and DeltaConsoleCycle extend this base. It is a *clean-slate* directive-driven build — the functionality
is curated from a reference implementation, not ported; every behavior below is prescribed fresh.

The console is a **thin host orchestrator**: it never imports the factory's Python. It reaches the
factory by shelling into the factory repo's own scripts (via `poetry run`), and it drives the
target repo's `git` for the branch lifecycle — all with **`rich`** + the Python standard library
only. The prescription lives in the sidecars, which the synthesis engine derives from this file's
path.

## 2. Target Scope

A Python 3.11 package `delta_console`, console command `deltactl`, host-executed (no Docker).
DeltaConsoleCore ships these commands:

- **Workflow** (shell to the factory / target-repo git): `init`, `plan`, `run`, `follow`, `abort`,
  `finish`.
- **Operator** (a build's gates, the framework's stacks): `gate`, `reap`.

It also reads a build's records for every directive that acts on a build (§4.2.1), checks a build
against every directive's declared layout (§4.8), and seeds and checks a scoped build, one that
rebuilds some directives and carries the rest (§4.9).

The **`promote …`** commands and the operator's process surface are SEPARATE directives
(DeltaConsolePromote, DeltaConsoleRelease for a satellite's `promote satellite / release /
publish`, and DeltaConsoleCycle for `next`, `session`, `harvest` and `eval anchors`) that register their commands into the
same shell, each from its own command module (§4.1's registry). No Core module imports a later
directive's module.

Runtime dependencies: **`rich`** + the Python standard library only. No pydantic (all data shapes
are `@dataclass`), no `anthropic`, no factory-Python imports. The workflow path shells `poetry` into
the factory; the git branch lifecycle shells the `git` binary in the target repo. Out of scope for
Core (later directives / the flywheel): the promotion commands, a satellite's release, the
operator's process surface and the carry checks, and any TUI.

## 3. Implementation Strategy

Layered, host-direct. The dependency spine is: CLI shell (§4.1) → framework boundary and the
build's records (§4.2) → workflow commands (§4.3); then the live build feed `follow` (§4.4) and the git branch lifecycle
(§4.5) layer onto that base, then the gate (§4.6), reaping (§4.7), the directive layout check
(§4.8) and scoped builds (§4.9). Each milestone is thin and builds on a green layer below it. The
factory the console drives is located at runtime via `$DELTA_FRAMEWORK_ROOT`.

## 4. Bounding Box Constraints

### 4.1 CLI Shell + Session (`delta_console/cli.py`, `delta_console/commands/`, `delta_console/session.py`)

**CLI.** `parse_arguments(argv: list[str] | None = None) -> argparse.Namespace` builds a single
`argparse.ArgumentParser` with `subparsers(dest="command", required=True)`, wraps the subparsers
in a `CommandRegistry` and calls `discover_commands(registry)` before parsing:
`build_parser() -> tuple[argparse.ArgumentParser, CommandRegistry]` builds the top-level parser
(the global `--framework-root`, the epilog's formatter, the subparsers) and a `CommandRegistry`
over its subparsers with no command registered, and `parse_arguments` is `build_parser()`, then
`discover_commands`, then `parser.parse_args(argv)`. A test that registers one directive's commands
alone calls `build_parser()`, passes the registry to that module's `register`, and parses with the
returned parser. `main(argv:
list[str] | None = None) -> int` parses, dispatches to the leaf's handler (`args._handler(args)`,
its value returned), and is the SOLE error boundary:

- `FrameworkUnavailable` → print `error: <msg>` to stderr, return **3**. It is a `RuntimeError`,
  so `main` catches it before the exit-2 tuple.
- `(FileNotFoundError, ValueError, RuntimeError, subprocess.CalledProcessError,
  subprocess.TimeoutExpired)` → print `error: <msg>`, return **2**. A child's timeout that a
  handler does not catch is this `error:` line, naming the command and its timeout, never a
  traceback.
- `SystemExit` (argparse, bad root) propagates unchanged.

**The command registry.** No handler, subparser or dispatch table lives in `cli.py`. Each
directive's commands live in its own command module, `delta_console/commands/<name>.py`, where
`<name>` is the directive's stem without `DeltaConsole`, lowercased (`core`, `promote`, `release`,
`cycle`); a directive that owns a group of its own beside its top-level commands may hold it in a
second module named for the group (DeltaConsoleCycle's `eval`). Each module defines
`register(registry: CommandRegistry) -> None`. `delta_console/commands/__init__.py` is empty. Core's commands, and their `_cmd_*`
handlers, are `delta_console/commands/core.py`'s.
- `discover_commands(registry: CommandRegistry, package: types.ModuleType | None = None) ->
  list[str]` imports every module that `pkgutil.iter_modules(package.__path__)` lists (`package`
  defaults to `delta_console.commands`, imported when called), in sorted name order, calls each
  one's `register(registry)`, and returns the module names in that order. A module with no callable
  `register` raises `TypeError(f"{package.__name__}.{name} has no register()")`. `cli.py` names no
  command module and imports none at module scope, so a command module may import from `cli.py`.
- `CommandRegistry(subparsers: argparse._SubParsersAction)` wraps a parser's subparsers;
  `build_parser` is how anything but `parse_arguments` makes one. `command(name: str, *, help: str, handler: Callable[[argparse.Namespace],
  int]) -> argparse.ArgumentParser` adds the top-level leaf `name`. `group(name: str, *, help: str |
  None = None) -> CommandGroup` returns the top-level group `name`, adding it when absent: its
  parser, with `add_subparsers(dest=f"{name}_subcommand", required=True)`. A group asked for again
  is the same `CommandGroup`, whichever module asks: DeltaConsoleRelease adds its leaves to
  DeltaConsolePromote's `promote` group with `group("promote")`. `CommandGroup.command(name, *,
  help, handler) -> argparse.ArgumentParser` adds a leaf to the group. `names() -> list[str]`
  returns the top-level names, sorted, and `CommandGroup.names() -> list[str]` the group's leaf
  names, sorted. A test reads a registry through these and `group(name)`, the registry's
  attributes being its own.
- Every leaf the registry adds gets `_add_framework_root(parser)` and
  `parser.set_defaults(_handler=handler)`; a group's own parser gets neither. The module that
  receives the leaf's parser adds its arguments.
- A path registered twice raises `ValueError(f"command {path!r} registered twice")`, where `path` is
  the top-level name, or `f"{group} {name}"` for a group's leaf: a command added under a taken name,
  a group named as an existing command, a command named as an existing group, and a group's leaf
  added twice. The group's creator fixes its help by value (DeltaConsolePromote's `promote`); any
  other module calls `group(name)` with no help. A `group` call whose `help` differs from the
  group's existing non-None `help` raises `ValueError(f"group {name!r} already has help
  {existing!r}")`. A group created with no help adopts the first `help` a later call gives, on
  its line in `deltactl --help` too, so the group's help never depends on the order the modules
  register; otherwise the existing help stands.

- **The command registry, REQUIRED tests, by property:**
  (1) over a temporary package holding command modules `b` and `a`, `discover_commands` calls `a`'s
      `register` before `b`'s and returns `["a", "b"]`;
  (2) a module in that package with no `register` raises the `TypeError` naming the module, and so
      does one whose `register` is not callable: `register = 5` in module `m` of package
      `cmdpkg_noncall` raises exactly `cmdpkg_noncall.m has no register()`;
  (3) a leaf added by `command` and one added by `group(...).command` each reach their own handler
      through `main`, with the parsed arguments, and its return value is `main`'s; each leaf declares
      `--framework-root` with `default=argparse.SUPPRESS`;
  (4) a second `group("promote")` with no help is the same group: a leaf it adds is parsed under
      `promote` beside the first caller's leaves; asking for it with a different help raises; a
      group first created with no help, then asked for with help `h`, is the same group and
      `deltactl --help` shows `h` on its line;
  (5) each duplicate, a command twice, a group named as a command, a command named as a group and
      a leaf twice in one group, raises exactly `command '<path>' registered twice`: a group named
      as the existing command `x` raises `command 'x' registered twice`, and a leaf `leaf` twice
      in a group `g`, `command 'g leaf' registered twice`;
  (6) over `cli.py`'s AST, no import names a `delta_console.commands.` module, and `cli.py` defines
      no `_DISPATCH` and no `_cmd_` function;
  (7) `names()` lists the top-level names sorted (a leaf `zeta` and a group `alpha` give `["alpha",
      "zeta"]`), and a group's `names()` its leaves sorted (`two`, `one`, `three` added in that order give
      `["one", "three", "two"]`; a group with no leaf gives `[]`).

**`deltactl session <role>`** is DeltaConsoleCycle §4.2's: the roles, their personas and the stage a
session starts for. Its command module registers it through the registry, like every later
directive's command.

**`deltactl --help` prints a `context:` block (epilog; top-level help only).** Three lines, so an
operator can see what a command would act on before running it: `console` — the checkout this
`deltactl` runs from (`Path(__file__).resolve().parent.parent`) with `(git <short sha>)` when it is a
repo; `framework root` — resolved with `resolve_framework_root`'s precedence (`--framework-root`
> `$DELTA_FRAMEWORK_ROOT`) and its source named after it, `(from $DELTA_FRAMEWORK_ROOT)` or `(from
--framework-root)` (the spacing before it is the builder's), but REPORTED, never exiting (`not set — …`, or
`— NOT A DIRECTORY`); `target project` — the session's `project` and `thread` (what `run` falls back
to without `--build`), flagged `— not under <framework root>/data/` when absent, followed by the
cwd-relative session-file path, `  [session: .delta/session.json]` (the session is per-directory,
so the path is part of the answer),
or `none — …` naming where no session was found. Computed only when `-h`/`--help` precedes any
registered top-level name (`_wants_top_level_help(argv, names)`, `names` the registry's `names()`),
so ordinary commands never shell `git`; the formatter is `RawDescriptionHelpFormatter`. No list of
subcommand names is kept beside the registry.

- **The help block, REQUIRED tests, by property:**
  (1) the three lines from a session and an env root, the root's line naming its source
      `(from $DELTA_FRAMEWORK_ROOT)`; with `cli.__file__` in a directory that is no repository, the
      console line is `console: <that checkout>`, whole, and once it is one, `console: <checkout> (git
      <short sha>)`; a session with a project and no thread reads `target project: <project> (thread:
      none)  [session: .delta/session.json]`;
  (2) with no root and no session the block reports `not set — …` and `none — …`, and help still
      exits 0;
  (3) with `--framework-root` and a different `$DELTA_FRAMEWORK_ROOT`, the root line shows the
      flag's path and `(from --framework-root)`;
  (4) a session project with no directory under the root's `data/` is flagged;
  (5) `run --help` has no block;
  (6) `_wants_top_level_help(argv, names)` is True for `["-h"]` and for `["--framework-root", "x",
      "--help"]`, and False for `["run", "--help"]` with `"run"` among `names`;
  (7) with a session naming a project, the target line ends with `  [session: .delta/session.json]`,
      by value.

The console-script entry point is `deltactl = "delta_console.cli:main"`, the only script the
distribution `deltactl` installs: no script is named `delta`. The top-level parser is
`argparse.ArgumentParser(prog="deltactl", description="deltactl: the operator console for Directive
Loop.")`, and every `--framework-root` option's help reads `the Directive Loop root (default:
$DELTA_FRAMEWORK_ROOT)`. `main` is **sync**; command handlers that need async (workflow shells)
call `asyncio.run(...)` internally.

**Framework root.** `resolve_framework_root(arg: str | None) -> Path` returns the factory repo
root from `--framework-root` (a global option) else `$DELTA_FRAMEWORK_ROOT`, resolved once to an
absolute path (`Path(raw).resolve()`, §5.5) after the directory check. An empty `--framework-root ""` counts as not given: `arg or $DELTA_FRAMEWORK_ROOT`. If it is unset or not a directory, the resolver itself prints `error: <msg>` to stderr
and raises `SystemExit(2)`, which passes the error boundary unchanged: the one `error:` line written
outside `main` (§5.2). Every `_cmd_*` handler that acts on a root calls
`resolve_framework_root(args.framework_root)` itself and hands the resolved `Path` on; no handler
receives `args.framework_root` or the `Namespace` to resolve. Derived default paths: builds at
`<root>/data/<build>/`, absolute because the root is.

- **The framework root, REQUIRED:**
  (1) a relative root, given as the flag or as `$DELTA_FRAMEWORK_ROOT` from an unrelated cwd,
      resolves to that directory's absolute path.

**One meaning per flag.** `--build <name>` names a build, always `<root>/data/<name>`;
`--project <path>` names a project directory by its filesystem path (DeltaConsoleCycle's
`session`: a satellite checkout, the architect's and a checkout's own role's) and never a build.
Every Core command that takes a build by flag takes it as `--build`, declared with
`add_build_flag(parser, *, required=False, help="build name under data/") -> None`, defined in
`cli.py`: it adds `--build` (`default=None`; its help ends ` (required)` when required) and the
retired `--project` (`dest="retired_project"`, `help=argparse.SUPPRESS`), and sets the parser
default `build_required=required`. A required `--build` is never argparse-required. `main`, after
parsing and before dispatch, runs in order:
1. `_refuse_retired_project(args)`: a `retired_project` value is a `ValueError`: `--project names a
   project directory by its path; this command takes its build as --build <name> — did you mean
   --build <value>?`, so an old command fails with its correction and never means something else;
2. `_require_build(args)`: with `build_required` true and no `--build`, `ValueError("--build <name>
   is required: the build under data/")`;
3. `_resolve_build_arg(args)`, which rewrites `args.build` in place and returns nothing (no handler
   calls it, so every handler receives the build's name as `args.build`, a positional `build`
   included).

**A build given as a path.** Every `--build`, of any directive's command, and `follow`'s positional
`build`, names a build under `<root>/data/`. `_resolve_build_arg` resolves a value naming a path
(absolute, holding `/`, or starting with `~`) against the cwd, `~` expanded
(`Path(raw).expanduser().resolve()`); a directory directly under `<root>/data/` becomes that
build's name, and any other path is a `ValueError` whose message holds the literal text `directly under
<root>/data`, `<root>` unsubstituted (exit `2`). A bare `.` or
`..` is a path too, refused the same way and before it is resolved, so a `.` given from inside
`<root>/data/<b>`, where it resolves to that build, is refused too: `<root>/data/..` is the framework root, its own git top
level, so a handler given it would act on every build (`gate cleanup --build ..` would plan the
removal of every build's containers). Any other plain name is taken as given.
`did_you_mean_build(framework_root, value) -> str`, defined in `cli.py`, is ` — did you mean
--build <value>?` when `value` is not a path, names no directory from the cwd, and
`<root>/data/<value>` is a directory, and `""` otherwise; DeltaConsoleCycle §4.2 appends it where a
`--project` names a build.

- **A build given as a path, REQUIRED tests, by property:**
  (1) an absolute path, a cwd-relative `data/<b>` and a `~/…` path to `data/<b>` (with `HOME` set
      to a tree holding the root) each reach the handler as `<b>`;
  (2) the cwd-relative form does so for EVERY command that takes a build (parametrized over
      Core's: `plan`, `run`, `abort`, `finish`, each `gate` subcommand, and `follow`'s positional;
      DeltaConsoleCycle tests `next`, `harvest` and `session integration`), each with its handler
      replaced so that only `main` can have resolved it;
  (3) a path outside `data/`, one below a build, one escaping by `..`, a bare `.` and a bare `..`
      each exit `2` naming `directly under <root>/data` with no handler run;
  (4) a plain name passes unchanged;
  (5) for EVERY Core command that takes `--build` (parametrized as (2), `follow` aside),
      `--project <b>` with `<root>/data/<b>` present exits `2` naming `did you mean --build <b>?`
      with no handler run, on a leaf whose `--build` is required as on one whose is not; the
      retired flag is absent from the leaf's help;
  (6) a required `--build` that is absent exits `2` naming `--build <name> is required`;
  (7) `did_you_mean_build` names `--build <b>` for a build that is no directory from the cwd, and is
      empty for a name with no build and for an existing directory;
  (8) from the cwd `<root>/data/<b>`, where `.` resolves to that build, a bare `.` and a bare `..`
      each exit `2` naming `directly under <root>/data` with no handler run.

**`--framework-root` on a subcommand.** The top-level parser declares `--framework-root` with
`default=None`. Every leaf declares it through `_add_framework_root(parser)`, which the registry
calls, with `default=argparse.SUPPRESS`: argparse copies a subcommand's namespace over the top-level one, so a
subparser default of `None` would erase the top-level value (`deltactl --framework-root X promote gaps`
lost X). With SUPPRESS the top-level value survives, a flag given after the subcommand still wins,
and the attribute is `None` when the flag is given nowhere. Since the registry adds it to every
leaf, every subcommand takes the flag: in Core, `init`, `plan`, `run`, `follow`, `abort`, `finish`,
every `gate` subcommand and `reap`, so no command that resolves a root rejects the flag.

- **The subcommand flag, REQUIRED tests, by property:**
  (1) for each Core subcommand that takes the flag, parametrized by name over `init`, `plan`,
      `run`, `follow`, `abort`, `finish`, every `gate` subcommand and `reap`, four cases, each by
      value: a value given only before the subcommand survives; one given in both places, the
      subcommand's wins; one given only after the subcommand is the value; and given nowhere,
      `framework_root` is `None`, present and never a missing attribute (Promote's, Release's and
      Cycle's subcommands take the same four cases, each directive testing its own);
  (2) walking every subparser at any depth, each leaf (a subparser with no subcommands of its own)
      declares the flag, and none declares it with a default other than SUPPRESS.

**Session.** `session.py` persists operator context to a JSON file at `<cwd>/.delta/session.json`:
fields `project: str | None`, `thread: str | None`, `directive: str | None`. Functions:
`load_session() -> dict` (missing/unreadable file, or valid JSON that is not an object → all-None
dict, never raises; an object's keys, unknown ones included, are returned over the all-None
defaults, `{"project": None, "thread": None, "directive": None, **stored}`, so a partial object
still holds all three fields),
`save_session(data: dict) -> None` (creates `.delta/` if absent), `update_session(**fields) ->
dict` (merge + save + return). Session lets `run` leave out `--build` after a `plan` in the same
directory; the thread it holds serves only the build it names (§4.3).
`session.py` holds these three functions only; the role constants and helpers are
DeltaConsoleCycle §4.2's (`roles.py`).

`DeltaConsole/cli.main` covers `main` and `parse_arguments`; `DeltaConsole/cli.framework_root`
covers `resolve_framework_root`; `DeltaConsole/cli.registry` covers `build_parser`,
`CommandRegistry`, `CommandGroup` and `discover_commands`; `DeltaConsole/cli.build_flag`
covers `add_build_flag` and `did_you_mean_build`.

`@produces: DeltaConsole/cli.main`
`@produces: DeltaConsole/cli.error_boundary`
`@produces: DeltaConsole/cli.framework_root`
`@produces: DeltaConsole/cli.registry`
`@produces: DeltaConsole/cli.build_flag`
`@produces: DeltaConsole/session.state`

### 4.2 Framework Boundary (`delta_console/framework.py`)

The single seam that shells into the factory. No factory Python is imported.

- `SCRIPTS: dict[str, str]` maps a key to a repo-relative script path:
  `{"init": "modules/orchestrator/scripts/init.py", "plan": "modules/orchestrator/scripts/plan.py",
  "foreman": "modules/orchestrator/scripts/foreman.py", "check_carry":
  "modules/orchestrator/scripts/check_carry.py"}`.
- `class FrameworkUnavailable(RuntimeError)` — operator-facing; the CLI maps it to exit 3.
- `SHELL_GUARD_VAR = "DELTA_SHELL_GUARD"`. `is_claude_session_var(name) -> bool` is True for
  `CLAUDECODE`, `CLAUDE_PID`, `CLAUDE_EFFORT` and every name starting `CLAUDE_CODE_`, except a name
  in `CLAUDE_LOGIN_VARS: tuple[str, ...] = ("CLAUDE_CODE_OAUTH_TOKEN",)`: a login the user sets
  (`claude setup-token`), not the calling session's, so every child keeps it, its value unchanged.
  `agent_env() -> dict` is `os.environ` without `SHELL_GUARD_VAR` and without every Claude Code
  session variable; any other variable, `CLAUDE_`-prefixed ones included, passes through.
- `_framework_env() -> dict` starts from `agent_env()` and **pops `VIRTUAL_ENV` and `POETRY_ACTIVE`** so
  the nested `poetry run` resolves the *factory's* environment from its cwd, not the console's.
  A process started with it, and every coding agent it reaches, runs with the shell guard on and
  not as a child of the operator's Claude Code session.
- `_factory_env(root: Path) -> dict` is `{**_framework_env(), "DELTA_FRAMEWORK_ROOT":
  str(root.resolve())}`: the env of every factory script the console runs. The factory's scripts
  resolve their root from that variable before their cwd, so the root the console resolved (§4.1,
  `--framework-root` included) reaches them; the shell's exported value never does.
- `resolve_script(root: Path, key: str) -> Path` maps `key` → `root / SCRIPTS[key]`; raises
  `FrameworkUnavailable` if the file does not exist, its message exactly `framework script not
  found: <root / SCRIPTS[key]>`.
- `preflight(root: Path, key: str) -> Path` runs `["poetry", "run", "python", str(script),
  "--help"]` with `cwd=root`, `env=_factory_env(root)`, `timeout=120`, capturing output. Raises
  `FrameworkUnavailable` with a clear message on: `FileNotFoundError` ("poetry not found on PATH"),
  `subprocess.TimeoutExpired` (exactly "framework environment unresponsive — try `poetry install`"), or non-zero
  return code (include a tail of stderr; suggest `poetry install`). The output is captured as bytes
  (no `text=True`) and the tail decoded with `errors="replace"`, so a stderr byte that is not UTF-8
  is still the exit-3 `FrameworkUnavailable`, never a codec error. Returns the script path.
  Called before any billable/long factory work so a broken factory fails early and cleanly. Its
  probe is `_probe(root, key) -> tuple[Path, str]`, the script and its `--help` stdout decoded
  with `errors="replace"`; `preflight` returns `_probe(root, key)[0]`. `_probe` runs the `--help`
  and raises the three `FrameworkUnavailable`s above itself, so `preflight` and `preflight_flag`
  share them.
- **The flag a script takes its build by is read from that script, per framework root.** The
  factory renamed its scripts' `--project` to `--build` in one generation; the console serves
  every generation, so it never assumes either. `script_build_flag(help_text: str, script_name:
  str) -> str` returns `"--build"` when an argparse option row of `help_text` declares it, else
  `"--project"` when one declares that, else raises `FrameworkUnavailable` naming `<script_name>
  takes its build by neither --build nor --project (read from its --help)`. An option row is a
  line matching `_OPTION_ROW = r"^  (?:-\w, )?{flag}(?![\w-])"`, formatted with `re.escape(flag)` and
  searched with `re.MULTILINE`: argparse indents each option exactly two
  spaces, so a usage line, a description, or a wrapped help line (indented further) that mentions
  the flag is never one, and the lookahead keeps a longer option that starts with the flag's name
  (`--build-dir`) from being one. It is the rule the factory's parent-only guard applies. `preflight_flag(root: Path, key: str) -> str` is
  `script_build_flag(<_probe's help>, <the script's name>)`: the preflight and the flag from ONE
  `--help` run, never a second probe. `plan` and `run` (§4.3) call it in place of `preflight` and
  pass the flag it returns.
- `async _stream(argv, cwd, env, on_line, *, devnull_stdin=False) -> int`: the one
  spawn-and-stream helper. It spawns `argv` with `stdout=PIPE`, `stderr=STDOUT` (and
  `stdin=DEVNULL` when asked; otherwise the child inherits the console's stdin, as `run_script`'s
  and `compose_up`'s do), feeds each line to `on_line` as it arrives, decoded UTF-8 with
  `errors="replace"` and its trailing `\n` removed, and returns the exit code. A line of any length
  is one line: `_stream` splits the output on `\n` itself (a last line with no `\n` is fed too),
  never through the `StreamReader`'s line iteration, whose 64 KiB limit raises and ends the run on a
  longer line (console-50-4 M2's backlog row). When the stream ends early (`on_line` raises, the task is cancelled), a child still running
  is killed and reaped in a `finally`, never orphaned. `run_script`, `compose_up`, `host_install`
  and `venv_install` each spawn through it.
- `async run_script(root: Path, key: str, script_args: list[str], on_line: Callable[[str], None])
  -> int` spawns `poetry run python <script> <script_args...>` with `cwd=root`,
  `env=_factory_env(root)`, `stdout=PIPE`, `stderr=STDOUT`; streams stdout **line by line** to
  `on_line` as it arrives; returns the process exit code.
- `async compose_up(target_dir: Path, on_line: Callable[[str], None]) -> int` spawns `docker
  compose up -d --build` with `cwd=target_dir`,
  `env={**_framework_env(), "HOST_PROJECT_ROOT": str(target_dir.resolve())}`, `stdout=PIPE`,
  `stderr=STDOUT`; streams output line by line; returns the exit code. Raises
  `FrameworkUnavailable("docker not found on PATH — cannot start the target runtime")` on
  `FileNotFoundError`. This is the on-demand runtime bring-up used by `run` (§4.3) — idempotent
  (re-running when the container is already up is a no-op exit 0). **The `HOST_PROJECT_ROOT`
  override on the compose child's environment is load-bearing.** Docker Compose resolves
  `${HOST_PROJECT_ROOT}` in the compose file from the **process environment FIRST** and the
  project-directory `.env` (seeded by `init`, §4.3) **SECOND** — so if the shell that runs `deltactl`
  already exports `HOST_PROJECT_ROOT` (e.g. the framework root), the `.env` value is IGNORED and the
  bind mounts source the wrong tree. `target_dir` IS this target's host-absolute root (the console
  runs on the host, not in a container), so handing it to Compose through the child environment —
  the side Compose actually reads — makes the mount correct regardless of the ambient shell. Do NOT
  rely on the `.env` alone, and do NOT rewrite the compose file or pre-expand `${HOST_PROJECT_ROOT}`;
  only the child process's environment is set. NOTE: this shells `docker compose` directly rather
  than the factory `start_target_runtime` — an agile-leaf compose-up whose single-writer
  reconciliation with the factory (which pins the same `env=HOST_PROJECT_ROOT` override) is deferred
  to the fixed-point rebuild (ledger #143).
- `async host_install(target_dir: Path, on_line: Callable[[str], None]) -> int` spawns `poetry install
  --no-interaction` with `cwd=target_dir`, `env=_framework_env()`, `stdin=DEVNULL`, `stdout=PIPE`,
  `stderr=STDOUT`; streams output line by line; returns the exit code. Raises
  `FrameworkUnavailable("poetry not found on PATH — cannot install the target's host environment")`
  on `FileNotFoundError`. It installs the target's host environment, which the §7.2 gates'
  `poetry run` steps use; the root project installs editable, so module code a build writes later
  imports without a reinstall. Do NOT pass the console's own `VIRTUAL_ENV`: it would install into
  the console's environment.
- `host_direct(target_dir: Path) -> bool`: True when `target_dir` has no `docker-compose.yml`. Such
  a build has no container (a satellite build, such as the console's own rebuild).
- `async venv_install(target_dir: Path, on_line) -> int`: a host-direct build's environment. Runs
  `[sys.executable, "-m", "venv", ".venv"]`, then `[<target>/.venv/bin/pip, "install", "-e",
  ".[dev]"]`, each with `cwd=target_dir`, `env=_framework_env()`, `stdin=DEVNULL`, stdout and stderr
  streamed line by line; returns the first non-zero exit code without running the next step, else 0.
  It is how the build's coding persona runs tests (`.venv/bin/pytest`).

`@produces: DeltaConsole/framework.script_registry`
`@produces: DeltaConsole/framework.env_isolation`
`@produces: DeltaConsole/framework.preflight`
`@produces: DeltaConsole/framework.run_script`
`@produces: DeltaConsole/framework.compose_up`
`@produces: DeltaConsole/framework.host_install`
`@produces: DeltaConsole/framework.venv_install`

#### 4.2.1 The Build's Records (`delta_console/build_records.py`)

What a build has recorded, read wherever a command acts on a build: `planned_source` (§4.5), a
satellite build's gates (§4.6), DeltaConsoleRelease's promotion, and DeltaConsoleCycle's `next`
and `harvest`. Each is a reader: it writes nothing, and the module imports no module a later
directive builds.

- `CLOSE_PACKET_TRAILER = "Close-Packet"` and `SUPERSEDED_BY_TRAILER = "Superseded-By"`: the
  trailers that close a build's cycle and end it by supersession (§9.5).
- `gate_result(report)`: the word after `**Overall Result:**` (`[A-Z]+`), else `"UNREADABLE"`.
- `accepted_fail(report)`: the reason on a gate report's line `**Accepted by the
  Operator:** <reason>` (`_ACCEPTED_RE = re.compile(r"^\*\*Accepted by the Operator:\*\*[ \t]*(.*)$",
  re.MULTILINE)`, the reason stripped), or None when there is no such line or its reason is
  empty, `-` or `—`. The Operator's acceptance of a `FAIL` the gate found (fix it at promotion,
  or accept the variance) is written there by the architect who records the gates (a satellite
  build's Project Architect, or the factory's).
- `planned_stems(project_dir) -> list[str]`: the `MILESTONE_PLAN_<stem>.md` names in
  `project_dir / ".ai" / "milestones"` (never the build root), sorted, `[]` when that directory is
  absent.
- `console_root() -> Path` is the console checkout `deltactl` runs from,
  `Path(__file__).resolve().parent.parent`, a module-level function the tests' second autouse
  fixture re-points.
- `satellite_root(project_dir) -> Path | None` is the satellite root that
  `init.py --source` recorded: `_SOURCE_RECORD = Path(".ai") / "source_root"`, one line, the root
  as an absolute path, then `\n`; read as `Path(text.strip())` when `project_dir / _SOURCE_RECORD`
  is a file, whatever else the build holds. A record whose text is empty or whitespace only is no
  record, NEVER `Path("")` (the current directory). With no record, a build is a factory build, except a
  console build made before the record: no `docker-compose.yml` and the replicated
  `project_dir / "blueprints/personas/CONSOLE_ARCHITECT.md"` (`_LEGACY_SATELLITE_PERSONA`, read
  from the BUILD, never the checkout) make `console_root()` its satellite, the console checkout
  `deltactl` runs from (`Path(__file__).resolve().parent.parent`). A replicated
  `PROJECT_ARCHITECT.md` names no satellite: every satellite's architect has that file. A build whose `satellite_root` is not None is a
  satellite build: its records live in its satellite.
- `satellite_gate_report(satellite, stem, build) -> Path` =
  `<satellite>/.ai/reports/GATE_<stem>_<build>.md`.
- **Tests.** A second autouse fixture in `tests/conftest.py` points `console_root()` at an empty
  temporary tree, so no test reads this checkout's own personas or records; a test that needs a
  satellite builds one, and records it in the build's `.ai/source_root`.

REQUIRED tests, each specified by the property it asserts (names are not prescribed):
1. `satellite_root` reads `.ai/source_root` as `Path(text.strip())`, a build holding a compose
   file included; a record holding only whitespace (`"  \n"`) is no record, never `Path("")`;
   with no record, a build with no `docker-compose.yml` and the replicated `CONSOLE_ARCHITECT.md`
   is `console_root()`'s, and with a compose file it is None; a replicated `PROJECT_ARCHITECT.md`
   alone names none.
2. `planned_stems` is the plan overlays' stems, sorted; a `MILESTONE_PLAN_<stem>.md` at the build
   root is not one, and a build with no `.ai/milestones` has none.
3. `gate_result` reads the word after `**Overall Result:**`, and `UNREADABLE` from a report
   without the line; the bold is part of the line, by value: `Overall Result: PASS` without it
   reads `UNREADABLE`.
4. `accepted_fail` returns the stripped reason, and None with no line, or with a reason that is
   empty, `-` or `—`.

`@produces: DeltaConsole/build_records.readers`

### 4.3 Workflow Commands — `init` / `plan` / `run` (`delta_console/workflows.py`)

Each command's `_cmd_*` dispatcher, in `delta_console/commands/core.py` (§4.1), resolves the framework root
(`root = resolve_framework_root(args.framework_root)`, §4.1) and passes that `Path` to its
handler, which runs `preflight` for its script (sync, §4.2: called, never awaited), then streams
via `run_script` (§4.2). Handlers are async and invoked through `asyncio.run` from the `_cmd_*`
dispatcher, and never resolve the root themselves. Streamed factory lines are echoed to the operator.

- **`init <name>`** → `run_script(root, "init", ["--name", name, "--no-runtime"], echo)`, then —
  on exit 0 — `seed_target_env(root, name)`. Returns the factory exit code (non-zero
  short-circuits before the seed). **`init` does NOT start the Docker runtime.** It passes
  `--no-runtime` so the factory scaffolds the skeleton (and its empty `.env`) without a `docker
  compose up`, then the console seeds that `.env` (below). Rationale for the decouple: scaffolding
  a target must not require a Docker daemon, and the runtime should spin only when a build needs it
  (`run`, below) — this also structurally dissolves the empty-`.env` mount trap, since the seed
  happens before any runtime guard exists. After the seed and the scaffold commit (§4.5), `init`
  awaits `host_install(<root>/data/<name>, echo)` (§4.2), or, for a `host_direct` target,
  `venv_install` (a non-zero one prints `[FAILED] venv install exited <rc>` with the remedy
  `python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'` and returns it); a non-zero install prints
  `[FAILED] poetry install exited <rc>` with the remedy (`poetry install` in the target) and returns
  that code without the next-step hint. `init` prints the seeded `.env` path and a next-step hint
  (`Next: deltactl plan`). With `--scope <Stem>[,<Stem>…]`, `init` seeds a scoped build: its
  refusals run before `preflight`, and its seed commit follows the scaffold commit and comes before
  the install. That flag, its handler steps and its messages are §4.9's, built after this section.
  - **`init <name> [--source <root>] [--template <t>]`**: `cmd_init(name, root, *, source=None,
    template=None)` appends `--source <root resolved to an absolute path>` (the script's cwd is the
    framework root, so a relative path would name the wrong tree). The base is the operator's
    current directory, never the framework root: `Path(source).resolve()` and `--template <t>`, each only
    when given; without either the argv is unchanged. `init.py --source` takes the build's template
    and its `blueprints/` and `scaffold/` from that root. A source that resolves to the framework
    root is refused first, before `source_template`, `preflight` and the script (`<root> is the
    framework root: a framework build takes no --source; omit it`): `init.py` would record the root
    as a satellite in `.ai/source_root`, and every role of the build would then be routed to it. With a source, the template is
    `source_template(source, template) -> str`, checked before `preflight` and the script:
    `template` when `<source>/scaffold/<template>/` is a directory, else `ValueError` (`<source>/scaffold/<t>
    does not exist: init.py would make a bare project (templates in <source>/scaffold: <names or
    none>)`); with no `template`, the source's one directory under `scaffold/`, forwarded as
    `--template <it>`, else `ValueError` (`<source> holds <n> templates under scaffold/ (<names or
    none>): name one with --template`). `init.py`'s own default template is the factory's, and from
    a source that lacks it the script makes a bare project and exits 0.
  - **The console's build template, `scaffold/console/`**, is a repository asset that no milestone
    authors or edits: `init.py --source <console checkout> --template console` replicates `scaffold/` into
    every console build. It holds `pyproject.toml` (setuptools, `rich`, the `dev` extras, the
    `deltactl` script), `pytest.ini`, a role-free `CLAUDE.md` naming `{{PROJECT_NAME}}`, an empty
    `delta_console/__init__.py`, a root `conftest.py` (§4.9's carried-path guard: at session start it compares each `.ai/carried` line with `git hash-object`
    and stops pytest with exit 4, naming each changed or missing path; a build with no `.ai/carried`
    is unaffected), and a `.gitignore` that keeps
    `.env` (the seeded secrets), `.venv/`, `*.egg-info/`, `.delta/` and `.claude/` out of the
    scaffold commit. It has no `docker-compose.yml`. Its guards are this repository's own,
    unpublished like the template: no milestone writes a test that reads `scaffold/`.
  - `seed_target_env(framework_root: Path, name: str) -> Path` is the SOLE writer of the target
    `.env` (the old console's `create_env`). It copies the framework `.env` (secrets) into
    `<root>/data/<name>/.env`, **overriding `HOST_PROJECT_ROOT` to `<root>/data/<name>`** — the
    load-bearing rewrite: docker-compose interpolates `${HOST_PROJECT_ROOT}` for its bind mounts,
    and inheriting the framework's value would mount the framework tree into the target container.
    Every `HOST_PROJECT_ROOT=` line is rewritten, a duplicate included, and the value is
    `<root>/data/<name>` built from the root as §4.1 returns it, written literally (a callable
    `re.sub` replacement): a `\` in the path is never read as a group reference or escape. If the framework `.env` lacks a
    `HOST_PROJECT_ROOT` line it is appended on a line of its own, after a newline when the file
    does not end in one; if the framework `.env` is absent, a minimal `.env`
    with only `HOST_PROJECT_ROOT` is written. The target directory is the one `init.py` made, never
    created here. Returns the target `.env` path.
- **`plan --directive <path> --build <name>`** → `run_script(root, "plan", ["--directive",
  directive, <flag>, name], collector)`, `<flag>` being `preflight_flag(root, "plan")` (§4.2). The collector echoes each line, and a line that
  starts with `Thread: ` gives the rest of the line as the thread, unvalidated: it calls
  `update_session(project=name, directive=directive, thread=<rest>)`, so a later such line
  overwrites an earlier one. §4.5's revision first locates the directive, and passes on what
  `locate_directive` returns. §4.5 also records the thread with the build. (`plan.py` prints exactly `Thread: <uuid>` on success.) `plan` needs no container.
- **`run --build <name> [--thread <uuid>] [--phase1-model <name>] [--phase1-model-map <path>]`**
  → `cmd_run(name: str | None, thread: str | None, framework_root: Path, phase1_model=None,
  phase1_model_map=None, model=None, effort=None, phase1_effort=None) -> int`, positional in that
  order through §4.5's revision: the thread is the `--thread` argument if given,
  else the one the build's own plan recorded (`planned_thread`, §4.5, from that revision on), else
  `load_session()["thread"]` only when the session's `project` is this build; if none, raise
  `ValueError(f"no thread recorded for {name} — plan it first or pass --thread")`. A session naming
  another build, or none, lends no thread: the foreman would run this build on another's thread. Then `<flag> = preflight_flag(root, "foreman")`, BEFORE the runtime bring-up, so
  a broken factory fails before any `compose_up`. Then, because `run` is the only Core command that needs the
  container (the target's tests execute via `docker compose exec`), bring the runtime up on demand:
  `up_rc = await compose_up(root / "data" / name, echo)` (§4.2); if `up_rc != 0`, return it WITHOUT
  invoking foreman. A `host_direct` target has no container: `run` echoes `<target> has no
  docker-compose.yml: a host-direct build, no container to start`, never calls `compose_up`, and
  starts the foreman. On success, `run_script(root, "foreman", <foreman_args>, echo)` where
  `<foreman_args>` is `["--thread", thread, <flag>, name]` with the Phase-1 routing flags
  appended **only when set**: `+ ["--phase1-model", phase1_model]` when `phase1_model is not None`,
  then `+ ["--phase1-model-map", phase1_model_map]` when `phase1_model_map is not None`.
  - **Phase-1 model routing is a verbatim passthrough (single-writer).** The console owns ONLY the
    decision of *whether/which* — it forwards the two flags unparsed and unresolved. The factory
    foreman is the SOLE resolver: it owns the 4-tier precedence
    `map[n] > map["default"] > --phase1-model > --model` and the `--phase1-model-map` JSON
    load/validate. The console MUST NOT parse the map, reconstruct the precedence, or inject a
    default model. Each flag is forwarded **iff non-None** — an absent flag stays absent so the
    foreman applies its own model default; the console MUST NOT pass an empty/sentinel routing value
    that would make an unrouted build *look* routed (the silent-false-success trap). `cmd_run` gains
    `phase1_model: str | None = None` and `phase1_model_map: str | None = None`; the `_cmd_run`
    dispatcher threads `args.phase1_model` / `args.phase1_model_map` through.
  - **Run-wide model and effort are the same passthrough (framework amendment #237).** `run`
    also takes `--model` (run-wide: Phase 2 always, Phase 1 unless routed), `--effort` and
    `--phase1-effort` (both `choices=("low", "medium", "high", "xhigh", "max")` — the Claude CLI's
    levels — so a typo fails at parse). `cmd_run` gains `model`, `effort`, `phase1_effort`
    (each `str | None = None`); after the Phase-1 flags it appends `["--model", model]`,
    `["--effort", effort]`, `["--phase1-effort", phase1_effort]`, each **iff non-None**. The
    foreman resolves effort exactly as it resolves the model (its `--effort` default is
    `workflow.yaml defaults.claude_effort`; unset passes no `--effort`, the CLI's own default), so
    the console MUST NOT inject a default level.
  - REQUIRED tests for `run`, each specified by the property it asserts (names are not
    prescribed):
    1. Each of `--phase1-model`, `--phase1-model-map` and `--model` given to `main(["run", …])`
       reaches `cmd_run` with its value through the `_cmd_run` dispatcher, and one not given
       reaches it as `None`: a dispatcher that drops `args.phase1_model` fails this property.
    2. `--effort high` and `--phase1-effort medium` given to `main(["run", …])` reach `cmd_run`
       with both.
    3. `--effort extreme` → `SystemExit`.
    4. `cmd_run` forwards both effort flags when set and neither when absent.
    5. A `preflight` raising `FrameworkUnavailable` propagates out of `cmd_run`, and neither
       `compose_up` nor the foreman is called.
    6. With `NEXT_REPORT` set to a reporter, `plan` ends with its lines in place of the fixed
       next command, and `run` prints them after a foreman exit 0 and 2 and nothing after 1;
       with `NEXT_REPORT` None, `plan` ends with the fixed next command, the line `Next:
       deltactl run --build <name>`, and `run` prints no report.
    7. Core's command tests see Core's registrations alone, whatever command modules the tree
       holds: `main`'s discovery under them registers `commands.core` only, so a later
       directive's `register` (Cycle's sets `NEXT_REPORT` on every parse) never changes the hook a
       test set. With the hook None and `commands/cycle.py` present, `plan` through `main` prints
       the fixed next command.
  - **Handing the build on.** `workflows.NEXT_REPORT: Callable[[Path, str], list[str]] | None =
    None` is the hook DeltaConsoleCycle §4.4's `register` sets to `deltactl next`'s report.
    `print_next(framework_root, project)` prints each line `NEXT_REPORT(framework_root,
    project)` returns, and is a no-op when it is None. `plan`, after its last directive, prints
    it in place of the fixed next command (`Next: deltactl run --build <name>`) when it is set;
    `run` calls it after a foreman exit 0
    (a finished build) or 2 (a pause). After exit 1, a failed milestone whose next step is its
    diagnosis, `run` prints none. No Core module imports `cycle`: the hook is the one way in.

These are the BASE handlers. §4.5 later layers git branch discipline onto `plan` (accept an array of
directives; cut a delta branch from a clean `main`; commit per directive) and a session default onto
`run`'s `--build` — those revisions are owned by M5, not this section.

`@produces: DeltaConsole/commands.core_init`
`@produces: DeltaConsole/commands.core_plan`
`@produces: DeltaConsole/commands.core_run`
`@produces: DeltaConsole/workflows.next_report`
`@produces: DeltaConsole/plan.thread_capture`
`@produces: DeltaConsole/workflows.seed_env`
`@produces: DeltaConsole/workflows.run_compose_up`
`@produces: DeltaConsole/run.phase1_routing_passthrough`

### 4.4 Live Build Feed — `follow` (`delta_console/follow.py`)

A **`$0`, read-only** live view of a build in progress (or a finished one). The factory already
streams execution to disk under the target's `.claude/`; `follow` merges those two files and renders
them to the operator terminal. It imports zero factory Python and **emits nothing back** — it only
reads. It never prompts and never bills.

**Two on-disk sources (consume the EXISTING schema — do NOT assume fields that are not there).**

1. **Lifecycle** — `{project}/.claude/{thread_id}.jsonl` (the foreman observability log). One JSON
   object per line with keys `timestamp` (ISO-8601, `Z` suffix), `thread_id`, `event_type`, and a
   flat payload: the payload keys sit at the top level beside `event_type`
   (`record["milestone_index"]`, `record["duration_seconds"]`), and there is NO `payload` key. The ONLY two `event_type` values are `MILESTONE_START` (payload `milestone_index`,
   `milestone_path`) and `MILESTONE_END` (payload `milestone_index`, `status`, `duration_seconds`).
   A build-recovery retry emits a SECOND `MILESTONE_END` for the same `milestone_index` (e.g.
   `phase1_failed` then `complete`) — both are kept, so recovery is visible.
2. **CLI events** — `{project}/.claude/claude_code_events.jsonl` (the `claude` CLI's own event log,
   cumulative and cwd-keyed). Keys per line: `timestamp`, `type`, `tool_name`, `is_error`,
   `session_id`, `cwd`, `transcript_path`. The `type` values are `tool_use`, `tool_result`,
   `user_prompt_submit`, `stop`. **These records carry NO `milestone_index`** — attribution to a
   milestone is BY TIMESTAMP WINDOW (below), never by a field read off the event.

**Resolution.** `resolve_event_sources(project_dir: Path, thread: str | None = None) -> tuple[Path,
Path]` returns `(cli_events_path, lifecycle_path)`, in that order. `cli_events_path = project_dir/".claude"/
"claude_code_events.jsonl"`. `lifecycle_path = project_dir/".claude"/f"{thread}.jsonl"` when `thread`
is given, else the newest `*.jsonl` under `.claude/` that is NOT `claude_code_events.jsonl`.
`FileNotFoundError` if the `.claude/` dir or the resolved lifecycle file is absent. A tolerant reader
`_read_jsonl(path) -> list[dict]` skips blank/unparseable lines and returns `[]` for a missing file
(a live file is mid-append; a half-written trailing line must not crash the tail).

**Windows + attribution.** `milestone_windows(lifecycle) -> list[MilestoneWindow]` pairs each
`MILESTONE_END` with the most-recent `MILESTONE_START` of the same index → `MilestoneWindow(index,
start: datetime, end: datetime | None, status: str, duration_s: float | None)`; an unclosed final
milestone has `end=None`, `status=""`. A closed window's `duration_s` is its `MILESTONE_END`'s
`duration_seconds` as written, `None` when the record has none, and never derived from `end -
start` (the rollup shows `-`). A recovery retry's second `MILESTONE_END` with no
`MILESTONE_START` between is a window of its own: it starts at its index's last START and ends at
the second END, so both statuses are rows. A `MILESTONE_END` whose index has had no
`MILESTONE_START` makes no window, and a record of either source with no `timestamp` is skipped.
Every CLI event belongs to the FIRST window that contains it, in the feed, the phase count and the
rollup alike: a retry window that shares its start with the first owns only what follows the first
END.
`attribute_milestone(ts, windows) -> int | None` returns the
index of the FIRST window whose `[start, end]` contains `ts` (`end=None` ⇒ open-ended), else `None`.
Phase within a window is inferred from `user_prompt_submit` ordinal: the k-th prompt in a window, the
prompts counted in timestamp order whatever order the records come in, maps
to phase `min(k, 3)` (1 Implement / 2 Finalize / 3 Architecture) — best-effort, not asserted against
a fixed count (recovery may repeat Phase 1). The count is per window, never per milestone index: a
recovery retry's window starts again at Phase 1. A prompt in no window has `phase=None`.

**Merge + rollup.**
- `build_feed(lifecycle, cli_events, *, from_start: bool = False) -> list[FollowEvent]` merges both
  sources into one list sorted by `ts`. `MILESTONE_START`/`MILESTONE_END` → `FollowEvent(kind=
  "milestone_start"|"milestone_end", milestone, label=status)`; `tool_use` → `kind="tool"` with
  `label=tool_name`; `tool_result` emits a `kind="tool"` event **ONLY when `is_error=True`** (an
  error line, `is_error=True`) — a successful result does NOT tick, because its `tool_use` already
  did (emitting a blank tick per result is a defect); `user_prompt_submit` → `kind="prompt"` with the
  inferred `phase`; `stop` → `kind="stop"`. Each event carries its attributed `milestone`. Unless `from_start`, events before
  the first `MILESTONE_START` are dropped (the cumulative CLI-events file holds prior-run history;
  a live run windows from its own first milestone); with no `MILESTONE_START` at all, none is
  dropped.
- `build_rollup(lifecycle, cli_events) -> list[MilestoneRollup]` → one `MilestoneRollup(index,
  status, duration_s, tool_calls, errors, phases)` per window: `tool_calls` = `tool_use` count
  attributed to the window, `errors` = `tool_result` with `is_error` count, `phases` =
  `user_prompt_submit` count.

`FollowEvent`, `MilestoneWindow`, and `MilestoneRollup` are `@dataclass`; any list/dict default uses
`field(default_factory=…)`. `FollowEvent(kind: str, milestone: int | None, label: str, ts: datetime,
phase: int | None = None, is_error: bool = False)`.

**Render + loop.** `render_feed(events, console)` and `render_rollup(rollups, console)` draw with
`rich` (milestone banners + per-tool ticks; a status/duration/tool-count rollup table). Each feed
line opens with the event's time in the host's local zone, `event.ts.astimezone()` as `%H:%M:%S`,
never the UTC the logs record: the Operator compares it with their own clock. Each label
and status reaches `rich` as literal text, through `rich.markup.escape`, never as markup: a tool
named `[bold]x[/bold]` prints as written, and one holding `[/` cannot raise a `MarkupError`. `async def
follow(project_dir: Path, *, thread: str | None = None, poll_s: float = 1.0, once: bool = False,
from_start: bool = False, console=None, sleep=asyncio.sleep) -> int` is the entry: resolve sources,
then — if `once`, read + `build_feed` + `render_feed` + `render_rollup` a single snapshot and return
`0`; else poll every `poll_s` (via the injectable `sleep`), re-reading and rendering only
newly-appended feed events, until interrupted, then render the rollup and return `0`. Under
`asyncio.run` Ctrl-C cancels the task, so the interruption arrives as `asyncio.CancelledError`;
`follow` catches it as it catches `KeyboardInterrupt`, and neither reaches the operator as a
traceback. `sleep` is injected so tests drive/terminate the loop without wall-clock waits.

**Command.** `follow <build> [--thread <uuid>] [--once] [--from-start] [--poll <seconds>]
[--framework-root]` (`add_argument("build", …)`, with no `dest=`: the name makes the dest
`build`, so §4.1's resolver reaches it) → resolve
`project_dir = resolve_framework_root(...) / "data" / <build>` →
`asyncio.run(follow(...))`. Exit `0` on every path that renders (a snapshot, a tail ended by
Ctrl-C); a missing `.claude/` or lifecycle file is `resolve_event_sources`'s `FileNotFoundError`,
exit `2` through `main`'s boundary, before anything renders. Non-billable: it never prompts and never passes through
the confirm gate (§5.3).

`@produces: DeltaConsole/follow.event_sources`
`@produces: DeltaConsole/follow.merge`
`@produces: DeltaConsole/follow.rollup`
`@produces: DeltaConsole/commands.core_follow`

### 4.5 Git Branch Lifecycle + Multi-Directive Plan (`delta_console/gitflow.py`; revises §4.3 `plan`/`run`)

An operator build lives on a **delta branch cut from `main`** in the TARGET repo (`data/<project>`),
merged back on completion; an incomplete plan or build is discarded simply by returning to `main`.
This section adds `delta_console/gitflow.py` and layers that discipline onto the §4.3 `plan`/`run`
handlers. All git access shells the `git` binary in the target repo — **no factory Python, no new
runtime deps**. These commands are `$0`.

**gitflow.py — git-in-target helpers.**
- `_git(project_dir: Path, args: list[str]) -> subprocess.CompletedProcess` — run `git` with
  `cwd=project_dir`, `capture_output=True`, `text=True`, `timeout=30`. Callers inspect `.returncode`.
  Every `RuntimeError` below that names a failed git command carries git's reason,
  `_reason(result)`: its stderr stripped, else its stdout stripped (`stderr.strip() or
  stdout.strip()`: a whitespace-only stderr is no reason and gives way to stdout). git writes some
  failures to stdout only: `git merge`'s `CONFLICT` lines and `git commit`'s `nothing to commit`.
- `require_own_repo(project_dir) -> None` — raise `RuntimeError` naming `not its own git
  repository` unless `git rev-parse --show-toplevel` exits 0 and resolves to
  `project_dir.resolve()`. A directory with no `.git` of its own resolves to its enclosing
  repository, which for `data/<project>` is the framework root. `ensure_on_main_clean`,
  `scaffold_commit`, `require_delta_branch` and `merge_to_main` each call it first, and
  `abort_to_main` and `finish` reach it through `require_delta_branch` before they read the
  branch, so a refusal writes nothing anywhere.
- `current_branch(project_dir) -> str` — `git rev-parse --abbrev-ref HEAD`, stripped.
- `is_clean(project_dir) -> bool` — `git status --porcelain` exits 0 AND produces empty output.
  A failed status (a corrupt index) prints nothing on stdout, and is not clean: `_git` never
  raises, so reading stdout alone would let `ensure_on_main_clean` pass and `abort_to_main` skip
  its WIP commit.
- `delta_branch_name(project: str, *, now: datetime | None = None) -> str` — returns
  `f"delta/{(now or datetime.now(timezone.utc)):%Y%m%d-%H%M%S}-{project}"` (UTC). `now` is injectable
  so tests are deterministic (reuses the existing console convention `delta/{timestamp}-{project}`).
- `require_delta_branch(project_dir, command: str) -> str` — `require_own_repo`, then
  `current_branch`. A branch that does not start with `DELTA_BRANCH_PREFIX = "delta/"` (the prefix
  `delta_branch_name` writes), `main` and a detached `HEAD` included, raises
  `ValueError(f"{command} acts on a delta branch only: …")` naming the branch, before any write.
  Return the branch.
- `ensure_on_main_clean(project_dir) -> None` — raise `RuntimeError` (clear message, points at
  `deltactl abort`) if `current_branch(project_dir) != "main"` OR not `is_clean(project_dir)`. THIS IS
  THE GUARD that prevents branching off an aborted delta branch.
- **The scaffold commit — this console OWNS it (framework amendment #248 closes the ownerless-dependency
  remediation on both sides).** `SCAFFOLD_COMMIT_SUBJECT = "chore: initial project scaffold"`;
  `has_commits(project_dir) -> bool` — `git rev-parse --verify HEAD` returns 0;
  `scaffold_commit(project_dir) -> bool` — idempotent: return `False` when `has_commits`; else
  `git branch -M main` (git's default initial branch is a per-machine setting — without the rename a
  `master` host fails `ensure_on_main_clean` far from its cause), `exclude_seeded_env(project_dir)`,
  `git add .`, `git commit -m SCAFFOLD_COMMIT_SUBJECT`. `exclude_seeded_env(project_dir) -> None`
  appends the line `SEEDED_ENV_EXCLUDE = "/.env"` to the build's exclude file (the path `git
  rev-parse --git-path info/exclude` prints, relative to `project_dir`; its directory made when
  missing), after a newline when the file does not end with one, keeping every line already there,
  and writes nothing when the line is present. A non-zero `rev-parse` raises `RuntimeError` naming
  it, with no later step. So no commit in the build, the scaffold commit's `add .` and every later
  `add -A` alike, ever stages the `.env` that `seed_target_env` wrote, whatever the template's
  `.gitignore` says. A non-zero rename or `add` raises `RuntimeError(f"git <branch -M
  main|add .> failed in <project_dir>: <reason>")` at once, with no later step: a commit after a
  failed rename lands on `master`, and one after a failed `add` commits a partial tree. Raise
  `RuntimeError` with git's reason on a non-zero commit, return
  `True`. The `init` handler calls it after the factory's `init.py` succeeds and after the seed,
  and BEFORE `host_install`/`venv_install` (§4.3), only when `<root>/data/<name>/.git` is a
  directory; a target with no `.git` gets no commit and `init` goes on. So a failed install leaves
  the scaffold committed on `main`, and its remedy (`… then deltactl plan`) works. The factory's
  `init_project` never commits (SD-02 names this console as the owner), so a target initialised
  without `deltactl init` has no scaffold commit.

- **Scaffold commit tests, REQUIRED:**
  (1) creates the commit on a fresh repo;
  (2) returns `False` on a repo with a commit;
  (3) renames a `master` default to `main`;
  (4) a failed rename (a held `HEAD.lock`) and a failed `add` (a held `index.lock`) each raise
      naming that step, with no commit;
  (5) leaves the repo clean on `main`;
  (6) `init` on a target with no `.git` exits 0 with no commit;
  (7) `init` on a git target whose install exits non-zero returns that code, and the target has
      the scaffold commit on `main`: for a containerized target's `host_install` and a host-direct
      target's `venv_install` alike.
  (8) on a tree holding a `.env` and a `.gitignore` that does not list it, the scaffold commit
      tracks no `.env` and leaves the repo clean, and a later `add -A` commit (`abort_to_main`'s pin)
      tracks none either; a `.git/info/exclude` that already holds lines keeps each of them, in
      order, with `/.env` after them on a line of its own; with no `.git/info/exclude` at all,
      `exclude_seeded_env` creates it holding exactly `/.env\n`;
  (9) `exclude_seeded_env` on a directory that is no git repository raises `RuntimeError` starting
      `git rev-parse --git-path info/exclude failed in `, and writes nothing there.
- `create_delta_branch(project_dir, project, *, now=None) -> str` — compute the name via
  `delta_branch_name`, `git checkout -b <name>`, return the name; a non-zero checkout raises
  `RuntimeError(f"git checkout -b <name> failed: <reason>")`, so `plan` never commits on `main`.
- `abort_to_main(project_dir) -> str` — **NON-DESTRUCTIVE.** Capture the branch first with
  `require_delta_branch(project_dir, "abort")`, so it acts on a delta branch only. Then, if not
  `is_clean`, PIN the uncommitted work with `git add -A` then `git commit -m f"WIP: aborted {branch}"`
  (so the record stays ON the delta branch). A non-zero `add` or `commit` raises
  `RuntimeError(f"git <add|commit> failed: <reason>")` at once, with no later step and no checkout,
  so `HEAD` stays on the delta branch with the work in its tree. Then `git checkout main`, a
  non-zero checkout raising `RuntimeError(f"git checkout main failed: <reason>")`. Return the
  branch left behind.
  It NEVER deletes a branch and NEVER discards work.
- `merge_to_main(project_dir, branch) -> None` — `git checkout main` then `git merge <branch>`; raise
  `RuntimeError` surfacing git's reason on a non-zero checkout (`git checkout main failed: …`, and
  no merge is attempted) or a non-zero merge (`git merge <branch> failed: …`, a conflict's
  `CONFLICT` lines included). A merge that stopped mid-way (`git rev-parse -q --verify MERGE_HEAD` succeeds) is
  aborted with `git merge --abort` before the raise, whose message then ends `; the merge was
  aborted, and main is unchanged`: `main` is left at its commit, clean, with no `MERGE_HEAD`, and
  the branch is unchanged, so the next `plan` is not refused far from its cause. An abort that
  fails raises, naming no branch, `git merge failed: <reason>; git merge --abort failed too, so main is mid-merge:
  <reason>`. The caller prints the operator reminder.

**§4.3 `plan` revision — multi-directive + branch lifecycle.** `plan`'s `--directive` becomes
`nargs="+"` (ONE OR MORE directive paths — a convenience batch), and the handler is
`cmd_plan(directives: list[str], name: str, framework_root: Path) -> int`, a list, never a bare
`str`. Handler order: (0) `<flag> = preflight_flag(root, "plan")` (§4.2, §4.3), BEFORE the guard and the branch, so a
broken factory leaves the target on `main` with no empty delta branch; (1)
`ensure_on_main_clean(project_dir)` — refuse a dirty tree or non-`main` branch BEFORE any synthesis;
(1') locate every directive of the batch (below), refusing one whose front door does not exist;
(1a) refuse a directive its source's HEAD does not hold (below), both still BEFORE the
branch; (1b) on a seeded build, §4.9's scope check, built after this section, still BEFORE the
branch, its record written right after (2); (1c) the factory's carry check on each directive, still
BEFORE the branch (below); (2) `create_delta_branch(project_dir, project)` ONCE; (3) for EACH directive, shell the `plan` script
with §4.3's argv, the directive as located (below), and the §4.3 collector still capturing `Thread: <uuid>` into the session; a non-zero exit
returns that code at once, with no `plan:` commit and no later directive; on exit 0 commit that
plan onto the delta branch with `_git(project_dir, ["add", "-A"])` + `_git(project_dir, ["commit",
"-m", f"plan: {Path(directive).stem}"])`, plus one more `-m` paragraph of trailers, one per line,
when there is any: `Source-Commit: {sha}` for a directive with a source, then `Plan-Thread:
{thread}` when the planner printed one (both below), either one exiting non-zero raising `RuntimeError(f"git <step> failed in
<project_dir>: <reason>")`, `<step>` being `add -A` or `commit`. The whole span lands on the one branch. Finish by printing the
milestone directory, then `print_next(root, <build>)` when `workflows.NEXT_REPORT` is set (§4.3),
else the fixed next command, the line `Next: deltactl run --build <name>` (§4.3).

**Locating a directive.** `locate_directive(framework_root, project_dir, directive) -> str`
(`gitflow.py`) returns what every later step takes as the directive: the argv, the carry check, the
source check, the session and the commit's stem. An absolute path is returned as given. On a factory
build a relative one is too, its front door read against the framework root, the planner's cwd. On a
satellite build (`satellite_root(project_dir)`, §4.2.1, is `<satellite>`):
- a bare name, one path component not ending `.md` (`SD_01_Web`), is
  `<satellite>/.ai/_directives/SD_01_Web.md`;
- any other relative path is `<satellite>/<path>`.
Each is returned as that absolute path, never looked up in the framework root or the console's cwd.
A front door that is no file raises `FileNotFoundError` (exit 2), before the source check, the carry
check and the branch, with nothing written to the build. The file is missing, so the message never
says `commit it`. By value: `no directive file <path>: nothing planned (a relative --directive
resolves against the framework root <root>)`, or on a satellite build `… (a relative --directive
resolves against the satellite <satellite>, and a bare name against its .ai/_directives/)`.

**The carry check.** At (1c), `cmd_plan` runs the factory's carry check once per directive that
has a golden sidecar, in order: `run_script(root, "check_carry", ["--directive", directive],
echo)`, the directive as located, each line the check prints streamed as it arrives. The sidecar is
`Path(directive).with_suffix(".golden.md")`, resolved against the root when relative, as the
planner reads it. A directive with no golden sidecar runs no check: `cmd_plan`
prints `[deltactl plan] carry check skipped for <stem>: no golden sidecar` and goes on, and the
planner plans it as it plans any directive without a golden. The check resolves the golden's
`*Carry:*` lines with the planning engine's own resolver (§9.1), so an unresolvable reference
stops the plan before the planner starts, and its warnings reach the Operator. A non-zero exit
returns that code at once, after `[deltactl plan] carry check failed for <stem> (exit <rc>): no branch
made, no planner run`, with the target on `main` and no `delta/*` branch. An exit of 0 lets the
plan go on, warnings included. The console parses none of the check's output.

**The thread a plan ran on.** Each `plan: <stem>` commit records the last thread its planner
printed (§4.3's collector) as the trailer `Plan-Thread: <thread>` (`PLAN_THREAD_TRAILER`), so the
build names its own thread wherever the Operator stands. `planned_thread(project_dir: Path) -> str
| None` (`gitflow.py`) reads the newest one: the first non-blank value of `git log
--format=%(trailers:key=Plan-Thread,valueonly) HEAD`. It is `None` when the log exits non-zero,
when no commit carries the trailer (a build planned before it), and when `<project_dir>/.git` does
not exist, checked first: git would read an enclosing repository's log. A `plan:` hand-edit
carries none and hides none. An `abort` leaves the plan's branch, and its thread with it.

**The commit a plan was planned from.** The planner reads a directive from the working tree of
the repository that holds it, its **source**, so each `plan: <stem>` commit records the source
commit the planner read, as the trailer `Source-Commit: <full sha>`, in the commit's second `-m`
paragraph, the subject unchanged. A satellite build's source (`satellite_root(project_dir)`, §4.2.1,
is not `None`) is its satellite. A factory build's source is the framework root, when the root is
its own git repository (`<root>/.git` exists).
- `planned_source(framework_root, project_dir, directive) -> tuple[Path, list[str]] | None`: the
  source, and the directive's files `<stem>.md`, `<stem>.contract.md` and `<stem>.golden.md` in
  the directive's folder, relative to the source. It takes the directive as located: a relative
  one, a factory build's, is read against the framework root, the planner's cwd, whatever the
  console's cwd. `None` for a directive outside its source, and for a factory build whose root is not its
  own git repository: such a directive is planned with no check and no trailer.
- `source_commit(source, files) -> str | None`: the source's `git rev-parse HEAD` when `git
  status --porcelain --untracked-files=all --ignored -- <files>` exits 0 and prints nothing, and
  that HEAD holds the front door, `files[0]` (`git cat-file -e <HEAD>:./<front door>` exits 0),
  else `None`. Only the directive's own files count, never the rest of the source's tree; a
  modified, staged, untracked, ignored or deleted one each makes it `None`, and so does a front
  door that neither the tree nor HEAD holds, which the porcelain alone does not show. An ignored
  file is in no commit, as an untracked one is not. A front door in a submodule is one the porcelain
  prints nothing for and HEAD does not hold. A sidecar that neither the tree nor HEAD holds
  is no sidecar, and makes nothing `None`.
- **The refusal (1a).** Every directive of the batch with a source is checked before the branch is
  cut. One whose `source_commit` is `None` raises `RuntimeError` naming the directive, the source
  and each porcelain line, ending `commit it before planning`. With no porcelain line it names
  `HEAD holds no <front door>` when the source has a commit (`source_has_commit(source) -> bool`,
  `git rev-parse --verify -q HEAD` exiting 0 with output), and `git found no commit there` when it
  has none. The planner never runs, and the build stays on `main` with no delta branch.
- **A source that moves.** `source_commit` is read right before each directive's planner and
  again after it exits 0. The trailer is written only when both are the same SHA. Otherwise the
  plan is still committed, with no trailer, and the line `<source> changed during the plan of
  <stem> (<before[:7]> -> <after[:7]>): no Source-Commit recorded` is printed, `uncommitted
  changes` standing for a `None`. Each directive of a batch is judged on its own two reads.

**§4.3 `run` revision — session default.** `run`'s `--build` is OPTIONAL
(`add_build_flag(run, help=…)`, not required, with no `nargs`: a bare `--build` with no value stays
argparse's `expected one argument`, never a silent fall-back to the session); when omitted it
resolves from `load_session().get("project")` (raise `ValueError` if the build is neither passed
nor in the session). An empty `--build` or `--thread` counts as omitted and falls back as the
omitted flag does, as an empty `--framework-root` does (§4.1). The thread resolves in §4.3's
order: `--thread`, then `planned_thread(<root>/data/<name>)`, then the session's when the session
names this build. The project resolves before the thread, so
with neither one the error is `no project`. The foreman loop is otherwise unchanged — **no QA step** (QA is a future,
separate command).

**`abort` and `finish` take a required `--build`** (`add_build_flag(parser, required=True, help=…)`),
never the session's build: only `run`'s `--build` defaults from the session (§4.3 `run` revision).
A bare `deltactl abort` or `deltactl finish` is `main`'s `--build <name> is required` refusal (§4.1).

**`abort` command.** `abort --build <name> [--framework-root]` → `abort_to_main(project_dir)` →
print `aborted <branch> — WIP pinned (if any); now on main`. Exit `0`; a refused directory
(`require_own_repo`), a branch that is not a delta branch, or a git failure is exit `2` through
the error boundary. Never prompts, never
bills.

**`finish` command.** `finish --build <name> [--framework-root]` → resolve the delta branch with
`require_delta_branch(project_dir, "finish")` (any branch that is not a delta branch, `main`
included, is a `ValueError`) → `merge_to_main(...)` → print a reminder that `<branch>` merged to
`main` and may be cleaned up. Exit `0`; a refused directory, a branch that is not a delta branch,
or a git failure is exit `2`. Never prompts, never bills.

REQUIRED tests for the git lifecycle, each specified by the property it asserts (names are not
prescribed):
(1) with a framework root on a branch, holding an uncommitted edit and a `data/<x>` with no `.git`,
    each of `ensure_on_main_clean`, `scaffold_commit`, `abort_to_main` and `merge_to_main` on
    `data/<x>` raises naming `not its own git repository`, and the root's branch, status and log are
    unchanged;
(2) `deltactl abort --build <x>` and `deltactl finish --build <x>` there exit 2 naming it, whether the root is on a
    branch or on `main`, and leave the root unchanged;
(3) a project repository nested inside another repository is its own, and `abort_to_main` acts on it
    alone;
(4) `create_delta_branch` where a branch named `delta` exists raises, HEAD still on `main`;
(5) `abort_to_main` in a repository with no `main` raises, HEAD still on the delta branch;
(6) `abort_to_main` on a branch that is not a delta branch (`main` dirty, `main` clean, another
    branch dirty) raises naming it, and the branch, status and log are unchanged; `deltactl abort
    --build <x>` on a dirty `main` exits 2 and commits nothing;
(7) `abort_to_main` on a dirty delta branch whose WIP `add`, or whose WIP `commit`, fails raises
    naming that step, runs no checkout, and leaves `HEAD` on the delta branch with no new commit and
    the work in its tree;
(8) `deltactl finish` on a branch that is not a delta branch (`main`, another branch with a commit)
    exits 2 naming it, and the branch, status, log and `main`'s commit are unchanged;
(9) `plan` on a clean target on `main` whose preflight raises `FrameworkUnavailable` propagates it
    and leaves the target on `main`, clean, with no delta branch;
(10) a reason git writes only to stdout reaches the error: `merge_to_main` on a real conflict raises
    naming the `CONFLICT` and the file, and a `plan:` commit failing with `nothing to commit` on
    stdout and an empty stderr raises naming it, and so does one whose stderr is whitespace only
    (`"  \n"`);
(11) a conflicting merge never leaves `main` mid-merge: `merge_to_main` on a real conflict raises
    saying the merge was aborted, and `main` is at its commit, clean, with no `MERGE_HEAD` and its
    file as `main` had it, byte for byte, the branch unchanged, and `ensure_on_main_clean` passes;
(12) on a repository whose `.git/index` is corrupt, so `git status --porcelain` exits non-zero with
    empty stdout, `is_clean` is `False` and `ensure_on_main_clean` raises;
(13) on a satellite build of two committed directives, with an uncommitted file elsewhere in the
    satellite, each `plan: <stem>` commit's `Source-Commit` trailer is the satellite's HEAD, its
    subject unchanged, and the planner's argv carries each absolute directive as given;
(14) a satellite build planned from a directive outside its satellite, a factory build whose
    framework root is not its own git repository, and a factory build planned from a directive
    outside the framework root are not refused and commit with no trailer;
(15) a factory build's relative directive is located against the framework root, with the console's cwd elsewhere,
    and its commit carries the trailer;
(16) a modified front door, a staged contract, an untracked golden or a deleted golden of the
    batch's second directive raises naming that file, with no planner run and the build on `main`,
    clean, with no `delta/*` branch; so does a second directive whose front door is in a submodule of
    the source, its message naming `HEAD holds no <front door>`, and one whose source is a directory
    that is no repository, its message naming `git found no commit there`, each ending `commit it
    before planning`, while a directive whose golden exists in neither tree nor HEAD is planned;
(17) a satellite that gets a new commit, or an uncommitted edit to the planning directive's
    contract, while the first of two directives plans: that plan is committed with no trailer and
    the printed line is exactly `<source> changed during the plan of <stem> (<before[:7]> ->
    <after[:7]>): no Source-Commit recorded`, `uncommitted changes` standing for the second SHA after
    the edit, and the second directive's commit carries the satellite's HEAD
    at its own plan;
(18) on a factory build (no `.ai/source_root`) whose framework root is its own repository, ignoring
    `data/`, with an uncommitted file elsewhere in the root, the `plan: <stem>` commit of a relative
    directive carries the root's HEAD as `Source-Commit`;
(19) on that factory build, a modified contract, and a directive under an ignored path of the root,
    each raise naming the file, with no planner run and the build on `main`, clean, with no
    `delta/*` branch;
(20) with `run_script` replaced by a recorder, a plan of two directives runs `check_carry` once for
    each, in order, with `["--directive", <the directive as given>]`, both before the delta branch
    is cut and before the first `plan` script, and each line a check prints is printed;
(21) a carry check that exits 1 for the second directive makes `plan` return 1 and print `[deltactl
    plan] carry check failed for <stem> (exit 1): no branch made, no planner run`, with no `plan`
    script run and the build on `main`, clean, with no `delta/*` branch;
(22) a plan of two directives, the first with no golden sidecar and the second with one, runs
    `check_carry` for the second alone, prints `[deltactl plan] carry check skipped for <first stem>:
    no golden sidecar`, and plans both;
(23) a console build made before the record (no `.ai/source_root`, no `docker-compose.yml`, the
    replicated `blueprints/personas/CONSOLE_ARCHITECT.md`), under a framework root that is its own
    git repository, planned from a directive in `console_root()`'s checkout: `planned_source` is
    that checkout and the directive's three files, by value, never `None` and never the framework
    root, since it reads the record only through §4.2.1's `satellite_root`;
(24) with a session file naming a build `b1` in the cwd and `<root>/data/b1` present, `deltactl plan
    --directive d`, `deltactl abort` and `deltactl finish`, each given no `--build`, exit 2 naming
    `--build <name> is required`, and no handler runs: only `run` takes its build from the session.
(25) `planned_source(<root>, <root>/data/b, "d.md")` with `<root>/.git` a FILE (`gitdir: elsewhere`,
    as a worktree's or a submodule's is) returns `(<root>, ["d.md", "d.contract.md",
    "d.golden.md"])`: a `.git` that exists, file or directory, makes the root the source.
(26) `source_commit(<a directory that is no git repository>, ["d.md"])`, where `git status`
    exits non-zero with nothing on stdout, is `None`, never `""`.
(27) a satellite build planned from a bare name, `SD_01_Web`, and from the relative
    `.ai/_directives/SD_01_Web.md`, each its own case, beside a second bare or absolute directive,
    with a decoy of each spelling in the framework root and in the cwd: `check_carry` and the
    planner each receive `<satellite>/.ai/_directives/SD_01_Web.md`, no `carry check skipped` line
    prints, and the commit is `plan: SD_01_Web` with the satellite's HEAD as `Source-Commit`;
(28) on a satellite build, a batch whose second directive is `SD_09_None`, `SD_09_None.md`, `docs/x.md`
    or a directory (`.ai/_directives`), each its own case, raises `FileNotFoundError` whose text is
    exactly `no directive file <path>: nothing planned (a relative --directive resolves against the
    satellite <satellite>, and a bare name against its .ai/_directives/)`, `<path>` being
    `<satellite>/.ai/_directives/SD_09_None.md` for the bare
    name and `<satellite>/<as given>` for the others; no script runs, and the build is on `main`,
    clean, with no `delta/*` branch; a missing absolute path is refused the same way;
(29) on a factory build, with the framework root its own repository and with it none, each its own
    case, `deltactl plan --directive SD_01_Core --build b1`, where no such file exists, exits `2` with
    exactly `error: no directive file <root>/SD_01_Core: nothing planned (a relative --directive
    resolves against the framework root <root>)`, no `carry check` line, no script run, and the
    build on `main`, clean, with no `delta/*` branch.

`@produces: DeltaConsole/gitflow.helpers`
`@produces: DeltaConsole/gitflow.lifecycle`
`@produces: DeltaConsole/commands.core_workflow_git`
`@produces: DeltaConsole/commands.core_abort_finish`

### 4.6 Operator Gate Runs — `gate` (`delta_console/gate.py`)

The Integration Engineer authors one `scripts/verify_sd<NN><x>_<title>.py` per directive inside a
target build; `deltactl gate` runs them and records every run. It imports no factory Python and runs no
gate step itself.

- `GATE_SCRIPT_RE = re.compile(r"^verify_sd(?P<num>\d+)(?P<suffix>[a-z]?)_[a-z0-9_]+\.py$")`;
  `RUNS_DIR = Path(".ai") / "reports" / "gate_runs"`; `RUNS_INDEX = "RUNS.md"`; `RUN_LOCK = "RUNNING"`;
  `ARCHIVE_DIR = ".gate-archive"`.
- `@dataclass(frozen=True) GateScript(path, num, suffix)` with `sd_id` →
  `f"SD{num:02d}{suffix}"` (the stem's case: `SD03a`, as the IE persona defines `{SD_ID}`) and
  `report_name` → `f"GATE_{sd_id}_OPERATOR_PASS.md"` (the IE's report filename), read at
  `<build>/.ai/reports/<report_name>`, the build's own reports beside `gate_runs/`.
- `discover_gate_scripts(build_dir) -> list[GateScript]`: the files in `<build>/scripts/` matching
  `GATE_SCRIPT_RE`, sorted by `(num, suffix)`; `verify.py` and the template never match.
- `select_gate_scripts(scripts, directives)`: all when `directives` is empty or None; otherwise each
  argument, lower-cased with non-alphanumerics removed, must match `^(?:sd)?0*(\d+)([a-z]?)$` and
  name a discovered script (`sd03a`, `SD-03a`, `SD_03A`, `03a` and `3a` are one id). An unknown id
  is a `ValueError` naming the available `sd_id`s. It returns the scripts in the order the
  arguments name them, each once.
- `archive_subjects(build_dir, label, running=docker_container_names) -> Path | None`: moves every
  DIRECTORY in `<build>/data/` except `ARCHIVE_DIR` to `data/.gate-archive/<label>/`; files
  (`threads.db`, staged fixtures) stay. Before moving anything it reads the running container
  names, and a subject whose `<name>-delta-1` is running is a `RuntimeError` naming it, with nothing
  moved. An archive directory already at `data/.gate-archive/<label>/` is a `RuntimeError` naming
  it, also before anything moves: an archive is never merged into, and never a `FileExistsError`
  traceback. Returns None when there is nothing to move. `docker_container_names()` runs
  `docker ps --format {{.Names}}` (stdin `DEVNULL`, `timeout=30`): `[]` when docker is absent, a
  `RuntimeError` on a non-zero exit.
- `run_gate_script(script, build_dir, log_path, *, python=None, out=None,
  framework_root=None) -> int | None`:
  `Popen([python or sys.executable, <script path relative to build_dir>], cwd=build_dir,
  stdin=DEVNULL, stdout=PIPE, stderr=STDOUT)` with env `{**<_framework_env() without
  GATE_STRIPPED_VARS>, "PYTHONUNBUFFERED": "1", "HOST_PROJECT_ROOT": root, "DELTA_FRAMEWORK_ROOT":
  root}`, where `root = str(build_dir.resolve())` and `GATE_STRIPPED_VARS = ("PYENV_VERSION",
  "PYENV_DIR")`. The default interpreter is the console's own, an absolute path, never `python3`
  looked up on `PATH`. `cmd_gate_run` passes
  its `framework_root`, which only a satellite build's script uses (below): a factory script's
  `DELTA_FRAMEWORK_ROOT` is the build's root, whatever it is passed. The `HOST_PROJECT_ROOT`
  override is load-bearing for the same reason as `compose_up`'s (§4.2): a gate step's
  `docker compose` must mount the build, not the shell's ambient root. The `DELTA_FRAMEWORK_ROOT`
  override keeps a host-side Foreman that a gate step runs on the build: the operator's shell exports
  the console's framework root, and the Foreman's resolver honours that variable first. Its first
  line, to `out` and to the log, is `[deltactl gate] calling-session variables stripped: <names>`, the
  names joined with `", "` (or `none`), from `stripped_calling_session(environ=None) -> list[str]`: the sorted names in
  `os.environ` that `_framework_env` drops as the calling session (`SHELL_GUARD_VAR`, and each
  `is_claude_session_var` name). Names only, never values. Each output line is written to `out` (default stdout) and to `log_path` as it
  arrives. The child's output is read as bytes, each line decoded UTF-8 with `errors="replace"`
  (no `text=True`), so no byte a script writes aborts the run or costs it its `RUNS.md` row. Returns the exit code; on `KeyboardInterrupt` it waits up to 30 s for the child, and when that
  wait times out or is itself interrupted (a second Ctrl-C) it kills the child (`kill`, with no
  `terminate` and no second grace period) and reaps it; then it
  notes the interruption in the log, and returns None.
- `cmd_gate_run(framework_root, project, directives=None, *, python=None, archive=True,
  out=None, running=docker_container_names, clock=<a zero-argument callable returning the UTC
  now>, alive=None) -> int`: `FileNotFoundError` for a
  missing `data/<project>` or a build with no gate script. **One gate run of a build at a time:**
  after discovery and selection, before §4.8's layout check, any archive or any script, it takes
  the build's run lock `RUNS_DIR/RUN_LOCK` (`acquire_run_lock(build_dir, *, alive, out) -> Path`),
  created exclusively (`os.O_CREAT | os.O_EXCL`) holding `<os.getpid()>\n`. A lock whose pid is
  alive (`alive(pid)`, default `os.kill(pid, 0)`, a `PermissionError` counting as alive) refuses
  the run with `RuntimeError` naming `a gate run of this build is live (pid <pid>, <lock>)` (exit
  2): nothing is archived, run or recorded, and the lock is unchanged. A lock holding no pid, or a
  pid not alive, is stale: `[deltactl gate] stale lock <lock> (pid <n> not running): taken over`, or
  `[deltactl gate] stale lock <lock> (no pid held): taken over` when it holds none, then replaced. The run releases its lock in a `finally` (`release_run_lock(lock)`,
  removing it only while it holds this process's pid), so an interrupted or raising run leaves
  none, then removes each directory of `RUNS_DIR` it made for the lock while that directory is
  empty: a run §4.8's or §4.9's check refuses leaves no `gate_runs/`. For each selected script, in
  order: the
  stamp `%Y%m%dT%H%M%SZ` (UTC), or, when that script's log `<script stem>_<stamp>.log` or archive
  `<stamp>_<script stem>/` already exists (a second run within the same second), the first of
  `<stamp>-2`, `<stamp>-3`, … for which neither exists, so no log is overwritten and no archive
  merged; the attempt = rows already in `RUNS.md` for that script + 1;
  `archive_subjects(build, f"{stamp}_{script stem}")` unless `archive` is False; the log
  `RUNS_DIR/<script stem>_<stamp>.log`; the sha256 of the script's bytes, read before the run; the run; then ONE row appended to
  `RUNS.md` (created with its header on first use): `` | <started UTC> | `<script>` | <attempt> | exit <rc>
  or interrupted | <seconds>s | `<log>` | `<archive>` or — | `<sha256>` | operator or — | ``, the
  last cell the run's mode, `operator` when `DELTA_GATE_OPERATOR` (`OPERATOR_RUN_VAR`) is exactly
  `1` in the console's environment, the archive cell `—`
  when `archive` is False or nothing moved (`archive_subjects` returned None, no archive made), so it
  never names an archive that does not exist. An index whose column header
  lacks `script sha256` or `mode` (`_LATER_COLUMNS`, in that order) has that header line and its
  separator replaced; its rows are never rewritten. An interrupted run is recorded and no later script
  starts; a `KeyboardInterrupt` that leaves `run_gate_script` is that same interruption, so no
  number of Ctrl-Cs costs a run its row. Prints a summary (each script's attempt, outcome and duration; `<script file name>: not
  run` for the rest)
  and returns 0 when every script exited 0, 130 after an interruption, else 1. Before its first
  script, `cmd_gate_run` runs §4.8's layout check, then §4.9's carried check; each step, its lines
  and its refusal are its own section's, built after this section.
- `operator_run_ended(build_dir, stem) -> datetime | None`: when the newest `operator` run of
  `verify_<snake_case(stem)>.py` in `RUNS.md` ended (its start plus its duration, UTC), whatever its
  outcome, an interrupted one included; None with none. A row with no mode cell, or whose start or
  duration does not parse, is no such run and never raises.
- `cmd_gate_status(framework_root, project, *, out=None) -> int`: one line per discovered script:
  `<sd_id> <script file name>: runs: <n>, last: <started> attempt <attempt> <outcome>, report: <yes
  or MISSING>`, `<n>` the runs `RUNS.md` records for it, `<started>`, `<attempt>` and `<outcome>` its
  last row's cells as written, `last: never run` with no row, and the report being
  `.ai/reports/<report_name>`; a build with no gate script prints `no gate scripts (scripts/verify_sd*.py) in <build>` instead of nothing. Returns 0.
- **Preflight.** `cmd_gate_preflight(framework_root, project, *, out=None, environ=None,
  which=shutil.which, run=subprocess.run, tmp_root=Path("/tmp")) -> int` checks the host before a
  gate span and changes nothing on it. `FileNotFoundError` for a missing `data/<project>`. Each check
  is a `@dataclass(frozen=True) PreflightCheck(name, status, detail, remedy="")` whose `status` is
  `PASS`, `FAIL` (its remedy is the gate span's to apply) or `STOP` (the operator's). Every
  subprocess goes through `run` with `stdin=DEVNULL`, `capture_output=True`, `text=True` and a
  timeout: 60 s for `poetry env info -p`, 30 s for `docker ps -aq`, 60 s for `docker inspect`, 30 s
  for each `docker network create` and 60 s for the `docker network rm`. Each check is prescribed
  by its property and its output line, `[<status>] <name> <detail>`, its `name` the one this list
  gives it; the function that makes a check is the coder's to name, or to inline. The checks, in
  this order:
  - `.env` reads `<build>/.env` with `read_env_file` (`KEY=VALUE`
    lines; comments and blank lines skipped; surrounding quotes removed; `read_env_file(path) ->
    dict[str, str]`). A missing file, a key of
    `PREFLIGHT_ENV_KEYS = ("GOOGLE_API_KEY", "HOST_PROJECT_ROOT")` unset or empty, or
    `HOST_PROJECT_ROOT != str(build_dir.resolve())` is a STOP. It names keys and never a value.
  - `shell` FAILs when `environ` exports
    `HOST_PROJECT_ROOT` as anything but the build's root, an empty value included; `environ`
    defaults to `os.environ`.
  - `tools` STOPs naming each of `PREFLIGHT_TOOLS = ("claude", "poetry",
    "git", "docker")` that `which` does not find, in that order (a host-direct satellite build's
    list is shorter, below); a PASS's detail is the list probed, joined `, `.
  - `host venv` runs `poetry env info -p` through `run` with `cwd=build_dir`
    and `env=_framework_env()`. A non-zero exit, empty output, a path that is not a directory, or
    `FileNotFoundError`/`TimeoutExpired` is a FAIL with remedy `poetry install (from the build root)`.
  - When `which("docker")` is None, one `docker` STOP replaces the next four checks (`runtime`,
    `own subjects`, `foreign subjects`, `networks`) and no `docker` command runs; `stubs` still
    runs, in every case. Otherwise `docker_container_mounts(run)` lists every container in any state
    (`docker ps -aq`, then one call `["docker", "inspect", "--format", "{{.Name}}\t{{.State.Status}}\t{{range
    .Mounts}}{{if eq .Destination \"/app/modules\"}}{{.Source}}{{end}}{{end}}\t{{index .Config.Labels
    \"com.docker.compose.project\"}}", *ids]`, a Python argv: the format is one element, `\t` a real
    tab character, no shell quotes) as `ContainerMount(name, state,
    modules_source, project="")`, where `name` is `.Name` with its leading `/` removed (docker
    prints `/<name>`), `modules_source` is the source of the container's
    `/app/modules` mount and `project` its `com.docker.compose.project` label, each `""` when
    absent. `own_subject_containers(build_dir, containers)` returns those whose `modules_source`
    starts with `str(build_dir.resolve() / "data") + "/"`. Either call exiting non-zero raises
    `RuntimeError` from `docker_container_mounts`, which never catches it and never returns `[]`
    for a failure (§4.7's `reap` reuses it); the preflight turns that `RuntimeError`, or a timeout,
    into one `docker` STOP, which replaces the same four checks as a missing `docker` does.
  - `runtime`: `check_runtime_container(build_dir, project, containers)` FAILs unless
    `<project>-delta-1` exists, is `running`, and its `modules_source` is
    `str(build_dir.resolve() / "modules")`; the remedy is `docker compose up -d --build` from the
    build root.
  - `own subjects`, then `foreign subjects`, classify a
    container by its `modules_source`, never by its name. One of `own_subject_containers` is this
    build's gate subject: a FAIL naming each, with remedy `deltactl gate cleanup --build <build>`.
    One matching
    `/data/[^/]+/data/[^/]+/modules$` that is not this build's is another build's gate subject: a
    STOP. Framework containers (`<root>/modules`, `<root>/data/<build>/modules`) and containers
    without the mount are neither.
  - `networks`: `check_network_headroom(run, needed=GATE_NETWORK_HEADROOM, tag=None)`, with
    `GATE_NETWORK_HEADROOM = 8`, measures the daemon's address-pool headroom. It runs
    `docker network create --driver bridge <tag>-<i>` (`tag` defaults to
    `delta-preflight-<os.getpid()>`) until `needed` exist or one fails, and then
    runs `docker network rm` on every network it created, in a `finally`. A removal that exits
    non-zero or raises (its timeout included) is a STOP, checked first: detail `probe networks may
    remain: <names> (<the daemon's reason>)`, remedy `docker network rm <names>`, so the check never
    reads PASS over a network it left. A create that times out may still have made its network:
    the probe stops creating, removes the ones it made, and is a STOP naming the unfinished one,
    detail `probe network <name> may remain: its create did not finish (<the timeout>)`, remedy
    `docker network rm <name>`. A create that raises `OSError` ends the probe as a shortfall, the error in the detail; a
    removal that raises it is a removal refused, the STOP above.
    Fewer than `needed` is a
    STOP whose detail carries the count and the daemon's error, with remedy
    `the operator runs deltactl reap, then deltactl reap --yes` (§4.7).
  - `stubs` FAILs listing every `gate-stub*` entry in
    `tmp_root`, sorted, with remedy `deltactl gate cleanup --build <build>`.

  It prints `=== deltactl gate preflight: <project>`, then one `[<status>] <name> <detail>` line per
  check with an indented `remedy: <remedy>` line under each FAIL or STOP, then
  `=== preflight: <n> FAIL, <m> STOP …`. It returns 0 when every check passes, else 1.
- **Cleanup.** `cmd_gate_cleanup(framework_root, project, *, dry_run=False, out=None,
  run=subprocess.run, tmp_root=Path("/tmp")) -> int` removes what a gate span leaves on the host
  and keeps what the Adversarial Reviewer reads. `FileNotFoundError` for a missing
  `data/<project>`. `plan_cleanup(build_dir, containers, run, tmp_root) -> list[CleanupAction]`,
  with `@dataclass(frozen=True) CleanupAction(kind, target, argv=(), path=None)`, plans, in order:
  - `container`: each of `own_subject_containers`, any state, by `docker rm -f <name>`.
  - For each project in the union of `subject_projects(build_dir)` and the `project` labels of the
    own subject containers, sorted: `network`, each network the argv `["docker", "network", "ls",
    "--filter", f"label=com.docker.compose.project={p}", "--format", "{{.Name}}"]` lists (an argv,
    so no shell quotes reach `docker`), by `docker network rm`; then `image`, `<p>-delta`
    when the argv `["docker", "image", "ls", "-q", f"{p}-delta"]` prints any line (docker prints
    image IDs there, never names), by `docker image rm`. A network or image is planned only
    when every container that uses it, in any state (`docker ps -a --filter network=<n> --format
    {{.Names}}` / `docker ps -a --filter ancestor=<image> --format {{.Names}}`, each an argv), is
    one of the own subject containers. Every `docker` listing the plan runs goes through
    `_docker_lines(run, *args)`: `["docker", *args]` with `stdin=DEVNULL`, `capture_output=True`,
    `text=True` and `timeout=30`, returning its non-empty stdout lines; a non-zero exit raises
    `RuntimeError` naming the listing (§4.7's `reap` reuses it).
  - `stub`: each `gate-stub*` entry in `tmp_root`, sorted.
  - `staged input`: each of `staged_inputs(build_dir, run)`, the top-level files of `<build>/data/`
    other than `threads.db`, which it skips by name whatever its bytes, that are non-empty, not
    themselves listed by `git -C <build> ls-files -z`, and byte-identical to a file it lists, under
    any name. A non-zero `ls-files` exit raises `RuntimeError`.

  Cleanup lists with `docker_container_mounts(run)` and plans with `plan_cleanup` before it prints
  anything. A failed listing propagates: a `RuntimeError` from `docker_container_mounts` (before the plan or
  in the re-listing), from a `docker` listing the plan runs, or from `staged_inputs`'s `git
  ls-files` reaches `main` (exit 2), and a
  timeout propagates as raised. Cleanup never reads a failed listing as none, and writes no record
  for that run.

  `subject_projects(build_dir)` returns, sorted, the compose `name:` of every `docker-compose.yml`
  in a directory of `data/` (not the archive) and in a directory of each `data/.gate-archive/<run>/`:
  the value after `name:`, its quotes removed, ending at the first whitespace or `#`
  (`_COMPOSE_NAME_RE = re.compile(r"""^name:\s*["']?([^"'\s#]+)""", re.MULTILINE)`), so
  `name: p  # a note` is `p`.
  It prints `=== deltactl gate cleanup: <project>` (with ` (dry run)`), one `[remove] <kind> <target>`
  line per action (`[would remove]` in a dry run), or `nothing to remove`. A dry run then returns 0
  having run no removal. Otherwise `apply_cleanup(actions, run)` applies each in order (an argv
  with `stdin=DEVNULL`, `capture_output=True`, `text=True` and `timeout=60`, a stub
  directory by `shutil.rmtree`, a file by `unlink`) and returns the failures: a non-zero exit, a
  removal that times out (`timed out after 60 s`; the later actions still run) and an `OSError` from
  `rmtree` or `unlink` are each that action's failure, never a traceback after a partial cleanup;
  each is printed
  `[FAILED] <kind> <target>: <error>`. It then re-lists the containers and prints
  `[FAILED] subject containers remain: <names>` if any own subject container is left, and prints
  `git status: clean` or `git status: not clean` with `git -C <build> status --short`, a status
  that exits non-zero reading as not clean (the record's line `git status: not clean (git status
  failed: <stderr>)`), and so does one that times out (`git status timed out after 30 s`) or cannot
  start (`git status failed: <error>`): never a traceback, and the record is still written and
  committed (KC7-11's class), then the
  summary `=== cleanup: <n> removed, <m> failed`, with ` — not clean` appended unless it
  returns 0. It then records the run: `write_cleanup_record(build_dir, lines, rc, run, now)` appends to
  `<build>/.ai/reports/gate_runs/CLEANUP.md` (created with a `# Gate cleanups` header) a section
  `## <YYYY-MM-DD HH:MM:SS> UTC — exit <rc>` with one `- ` line each for the summary (first,
  without its `=== cleanup: `), every
  `` removed <kind> `<target>` ``, every `` FAILED <kind> `<target>`: <error> ``, `subject containers
  remaining: <names or none>` and the `git status` result. It then commits that file alone: `git
  add -- <record>` and `git commit -q -m "gate: cleanup record (exit <rc>)" -- <record>`. Every git
  call cleanup makes (`staged_inputs`' `ls-files -z`, `status --short`, `add`, `commit`) runs with
  `stdin=DEVNULL`, `capture_output=True`, `text=True` and `timeout=30`. The clock
  is injectable (`clock=`, a zero-argument callable, as `cmd_gate_run`'s). It returns 0 only when no removal failed, no own subject container
  remains, the tree was clean and the record committed; a failed commit prints `[FAILED] cleanup
  record <path> not committed: <git error>` and returns 1, where the `add` or the `commit` failed
  by a non-zero exit (git's reason), by a timeout (`git <add|commit> timed out after 30 s`) or by
  an `OSError` starting git (its message). A dry run writes no record.
- CLI: `gate run --build <name> [--directive ID ...] [--python PY] [--no-archive]` (`--python`
  defaults to None: `run_gate_script`'s default; a value holding a separator is made absolute
  against the cwd as it is parsed, never through its symlink, and a bare name is kept, §5.5),
  `gate status --build <name>`, `gate preflight --build <name>` and
  `gate cleanup --build <name> [--dry-run]`, each with `--framework-root`; `--build` is
  required on each (`add_build_flag(…, required=True)`: no session fallback, a missing flag exits
  2 through §4.1's `_require_build`);
  each `gate` leaf's handler resolves the root and calls its command.

**A satellite build's gates.** `gate.satellite_of(build_dir)` is
§4.2.1's `satellite_root`. `GateScript` gains `stem: str = ""`, and `sd_id` is the stem when it is set.
Discovery reads §4.2.1's `planned_stems(build_dir)` and takes `scripts/verify_<snake_case(stem)>.py` for each that exists, and no
`verify_sd…` script. `snake_case(stem) -> str` splits camel case, an underscore before each
capital that follows a lowercase letter or digit, then lowercases:
`re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", stem).lower()`, so `DeltaConsoleCore` →
`delta_console_core`, never `deltaconsolecore`. `select_gate_scripts`
also takes a stem or its snake case, case-insensitively; any other argument is a `ValueError`
naming the available stems. Such a script's env sets `DELTA_FRAMEWORK_ROOT` to the
`framework_root` `cmd_gate_run` passes, resolved (`str(framework_root.resolve())`: the script's
cwd is the build, so a relative root would name a path under it), not the build: the console's
§7.2 gates drive the current framework root. `gate status` reads each report at §4.2.1's `satellite_gate_report`, and the
no-scripts messages name `scripts/verify_<snake_case stem>.py`, never the factory's
`scripts/verify_sd*.py`: `gate status` prints `no gate scripts
(scripts/verify_<snake_case stem>.py) in <build>`, and `gate run`'s `FileNotFoundError` names
the same pattern. `gate preflight` runs five
checks, `.env`, `shell`, `tools`, `host venv` and `stubs`, and no docker or poetry command (no
runtime container, no gate subjects of its own). Its `.env`, `shell`, `tools` and `stubs` are
this section's own checks, `tools` probing every `PREFLIGHT_TOOLS` name, or `HOST_DIRECT_TOOLS`
alone on a host-direct one (below); its `host venv` is `check_build_venv`,
`.venv/bin/python` and `.venv/bin/pytest` in the build, each a file the user can execute
(`os.access(…, os.X_OK)`), else a FAIL with remedy `python3 -m venv
.venv && .venv/bin/pip install -e '.[dev]' (from the build root)`.

**A host-direct satellite build needs no Docker.** `host_direct_satellite(build_dir) -> bool` is
True for a satellite build with no `docker-compose.yml` (§4.2's `host_direct`): it runs in its own
`.venv/` and starts no container, so its host may have neither Docker nor Poetry. Its preflight's
`tools` probes `HOST_DIRECT_TOOLS = ("claude", "git")`. `uses_docker(build_dir) -> bool` is False for
such a build, unless a directory of `data/`, or of a `data/.gate-archive/<run>/`, holds a
`docker-compose.yml`: a gate that made a compose subject used Docker, and cleanup must look for it.
Where it is False:
- `gate run` archives without reading the running containers (`docker ps`), `running` never called;
- `gate cleanup` runs no `docker` command. It prints `no docker-compose.yml: a host-direct build, no
  docker command run` right after its heading, removes the stubs and staged inputs as any cleanup
  does, and its record reads `subject containers remaining: not listed (a host-direct build)`,
  never `none`.
A satellite build with a `docker-compose.yml`, and a factory build with or without one, change
nothing: a factory build is scaffolded with a compose file, so one without it is broken.

REQUIRED tests, each specified by the property it asserts (names are not prescribed):
1. Discovery orders `sd01, sd02, sd03a, sd03b, sd10` and ignores `verify.py`, `verify_template.py`
   and non-`.py` files.
2. Every spelling of one id selects the same script; an unknown id raises naming the available ids.
3. Archiving moves subject directories and leaves `data/` files; it never moves the archive; a
   running `<subject>-delta-1` refuses before anything moves; so does a label whose archive
   directory exists (`RuntimeError` naming it, the existing archive unchanged).
4. A real child script run through `run_gate_script` (with `sys.executable`): its output appears in
   both `out` and the log, identical; its cwd is the build; `HOST_PROJECT_ROOT` is the build's root
   under an ambient decoy; `VIRTUAL_ENV` is absent; `PYTHONUNBUFFERED` is `1`; stdin reads empty;
   `DELTA_FRAMEWORK_ROOT` is the build's root under an ambient decoy, and still is when the script
   runs through `cmd_gate_run`, which passes the framework root; the exit code is returned. A
   child that writes a byte that is not UTF-8 has that line in both, with U+FFFD in its place,
   and its exit code returned. A
   `Popen` spy sees `stdin is DEVNULL`, `stdout is PIPE`, `stderr is STDOUT`. With no `python`, the
   argv's interpreter is `sys.executable` (absolute), and a script run under an ambient
   `PYENV_VERSION` and `PYENV_DIR` sees neither. From an unrelated cwd, `gate run --python
   venv/bin/python` (a symlink to an interpreter) parses to `<cwd>/venv/bin/python`, the link's
   own path, not its target; `~/venv/bin/python` has `~` expanded; a bare `python3.12` is kept.
5. Two scripts where the first creates `data/dummy-target` and the second reports whether it exists:
   the second sees it absent (archived between runs); `RUNS.md` holds two rows with attempt 1 and
   `exit 0` / `exit 1`, each ending with its script's sha256 and mode; a later run of the first, edited between
   runs, is attempt 2 in its row with the edited bytes' sha256. Two runs of one script under a
   clock fixed at one second, each with a subject in `data/`, keep two logs and two archives, the
   second's stamp `<stamp>-2`, and each `RUNS.md` row names its own log; a stamp whose archive
   exists with no log is not reused either.
6. An interrupted run returns 130, is recorded `interrupted`, and the next script never starts. Each
   of these is a case of its own, with a fake child whose output read raises `KeyboardInterrupt`:
   its `wait(timeout=30)` raises a second `KeyboardInterrupt`; it raises `TimeoutExpired`. In both
   the child's calls are exactly `wait(30)`, `kill()`, `wait()`, the row reads `interrupted`, the
   summary prints `<next script>: not run`, and no lock is left. A `KeyboardInterrupt` raised out of
   `run_gate_script` itself is recorded and returned the same way.
7. All green returns 0; `--no-archive` leaves subjects in place and records `—`, and so does a
   run with archiving on whose `data/` holds no subject directory (no archive made).
8. `gate status`, its lines by equality: `SD01 verify_sd01_a.py: runs: 1, last:
   2026-01-02T03:04:05Z attempt 1 exit 0, report: yes`; the same form with `exit 1` and `report:
   MISSING` for an absent report; `SD03 verify_sd03_c.py: runs: 0, last: never run, report: MISSING`
   for a script `RUNS.md` has no row for. After two runs an hour apart the line reads `runs: 2`, the
   second's start and `attempt 2`, never the first's. It says so when the build has no gate script.
9. `main(["gate", "status", ...])` on a missing build exits 2 naming it.
10. An index written before the sha256 column, and one written before the mode column, each gains the
   column headers it lacks, keeps its rows byte-identical, and counts them for the next attempt.
11. Preflight, with a fake `run` answering by argv: a ready build (a `.env` with both keys, a running
   `<project>-delta-1` mounting its `modules/`, a venv directory, free networks, no stubs) prints
   nine PASS lines and returns 0, and no probe network remains.
12. `.env`: a missing file, a missing `HOST_PROJECT_ROOT`, an empty `GOOGLE_API_KEY` and another tree's
   root each STOP; quoted values pass, each pairing its own case: a double-quoted
   `GOOGLE_API_KEY` with a single-quoted `HOST_PROJECT_ROOT`, and a single-quoted
   `GOOGLE_API_KEY` with a double-quoted `HOST_PROJECT_ROOT`; a decoy key value appears in no
   check's detail or remedy, on any path, and neither does another tree's `HOST_PROJECT_ROOT`
   value: with `HOST_PROJECT_ROOT=/another-tree-root`, `/another-tree-root` is nowhere in the
   output.
13. `shell` passes with `HOST_PROJECT_ROOT` unset or equal to the build's root and FAILs when it names
   another tree or is exported empty.
14. A missing tool STOPs naming it; without `docker` the daemon checks become one STOP and no
   `docker` command runs; without `docker`, a stale `gate-stub*` still FAILs `stubs`.
15. `host venv` runs `poetry env info -p` in the build without `VIRTUAL_ENV` and with stdin `DEVNULL`;
   a path that does not exist, a non-zero exit, and a `run` that raises `FileNotFoundError` (no
   `poetry` on the host) each FAIL with the `poetry install` remedy, never an `error:` line. So
   does each of these, its own case: a `run` that raises `TimeoutExpired`; an exit of 0 with only a
   newline on stdout, never read as the directory `.`; and a non-zero exit whose stdout names a
   directory that exists.
16. `runtime` passes only for a running `<project>-delta-1` mounting the build's `modules/`; an absent
   container, an exited one and one mounting another tree each FAIL.
17. Subjects are classified by mount source: this build's subject is a FAIL naming it, with the
   `deltactl gate cleanup --build <build>` remedy, and is absent from the STOP; another build's subjects (running or exited, including a build whose
   name has this build's as a prefix) are a STOP; framework containers and mountless containers are
   in neither; a container mounting `<build>/data-old/x/modules` is not this build's subject (the
   prefix ends in `/`).
18. The network probe leaves no network it created: on success, when the daemon refuses partway (a
   STOP quoting the count and the error), and when a create times out mid-probe: a STOP naming the
   unfinished network, with the `docker network rm <name>` remedy, never a traceback. Without a `tag` it names
   each network `delta-preflight-<pid>-<i>`. When the daemon refuses the removal, and when the
   removal times out, the check is a STOP naming every network it created, with the
   `docker network rm <names>` remedy, never a PASS and never a traceback. A docker that cannot
   start (`run` raising `OSError("cannot fork")`), each a case: on the third create, a STOP whose
   detail holds `2/8` and `cannot fork`, with the shortfall's remedy, the two networks made removed;
   on each removal, a STOP whose detail holds `cannot fork`, with remedy `docker network rm t-0 t-1`
   for the tag `t` and `needed=2`. The probe's calls with that tag and count, by value: `docker network
   create --driver bridge t-0`, the same for `t-1`, and `docker network rm t-0 t-1`, their timeouts
   30, 30 and 60 seconds.
19. Stale `gate-stub*` entries FAIL naming each, in sorted order, with the
   `deltactl gate cleanup --build <build>` remedy.
20. A build with an own subject and a stale stub returns 1, prints both FAILs with their remedies and
   `2 FAIL, 0 STOP`, and leaves the stub in place; the only commands run are `docker ps`,
   `docker inspect`, `docker network create`/`rm` and `poetry env`.
21. `main(["gate", "preflight", ...])` dispatches with the framework root, and exits 2 naming a
   missing build.
22. Cleanup, with a fake daemon and a real git repository: `subject_projects` reads the compose name,
   quoted or not, of each subject in `data/` and in each archived run, and skips a directory with no
   compose file; an inline comment is not part of it (`name: p  # a note` reads `p`).
23. The plan holds exactly this build's subject container, then, per project in sorted order, its
   network and its image; it never holds the build's runtime container, network or image, nor
   another build's running subject, its network or its image.
24. A network or image that another build's container also uses is not planned; a project known only
   from an own container's label is.
25. Stub entries are planned, sorted; of the top-level `data/` files, one byte-identical to a tracked
   file under another name is planned; an edited copy, `threads.db`, an empty file and a file git
   tracks itself are not. The `threads.db` is byte-identical to a tracked `fixtures/threads.db`, so
   only its name keeps it out of the plan.
26. A dry run prints `[would remove]` lines, returns 0, runs no `rm`, `network rm` or `image rm`, and
   leaves every stub and staged input in place.
27. A run removes in plan order (container, then each project's network and image), returns 0 and
   reports `git status: clean`; the subjects, the archive, `threads.db`, the runtime and another
   build's resources remain. A run whose plan is empty, not a dry run, prints `nothing to remove`
   and returns 0.
28. A failed container removal prints its `[FAILED]` line and `subject containers remain`; a dirty
   tree alone returns 1 with no `[FAILED]` line; a failed image removal alone, on a clean tree,
   returns 1; an own subject container still listed after a `docker rm -f` that exited 0, on a clean
   tree, returns 1 with `[FAILED] subject containers remain: <name>`, `git status: clean` and a summary
   ending `, 0 failed — not clean`. `apply_cleanup` on, in order, a container whose `rm -f` exits 1 (`no such
   container`), a container that is removed, a stub file, a stub directory holding a
   subdirectory, and a stub path that does not exist returns exactly two failures, the first
   container's with docker's stderr and the missing stub's, in that order; the stub file and
   the whole stub directory are gone, and every removal argv ran with `timeout=60` and
   `stdin=DEVNULL`.
29. `main(["gate", "cleanup", "--dry-run", ...])` dispatches with `dry_run=True`, and exits 2 naming a
   missing build.
30. A gate run's log, and its output, begin with the stripped-names line: `none` with no calling
    session, else the sorted names; never a value; a `CLAUDE_` name outside the rule
    (`CLAUDE_CONFIG_DIR`) still reaches the script.
31. A cleanup commits `CLEANUP.md` alone, `gate: cleanup record (exit 0)`, leaves `git status`
    empty, records the summary (`- <n> removed, 0 failed`), each removal with its target in
    backticks (`` - removed container `<name>` ``) and the clean status, and a second cleanup appends a
    second section. A git spy over the run sees `ls-files -z`, `status --short`, `add` and `commit`,
    each with `stdin=DEVNULL` and `timeout=30`, by value.
32. A failed cleanup records `exit 1`, the `FAILED` line, the remaining container and the dirty
    status, and commits only the record: the dirty file stays untracked. A `status --short` that
    exits non-zero on a clean tree prints `git status: not clean`, records `git status: not clean
    (git status failed: <stderr>)` and returns 1; a `status --short` that times out or raises
    `OSError` prints `git status: not clean` and records it with `(git status timed out after 30 s)` or
    `(git status failed: <error>)` after it (the reason is the record's, never the terminal's), commits the record `exit 1` and returns 1, one case each; an `add`
    of the record that exits non-zero prints
    `[FAILED] cleanup record` and returns 1.
33. A dry run writes no record; a commit that fails prints the `[FAILED] cleanup record` line and
    returns 1, and so does an `add` or a `commit` that times out (naming the step and `30 s`) or
    raises `OSError`, each in its own case. A container removal that times out is recorded
    `FAILED … timed out after 60 s`, the later removals still run, and the record is committed
    with exit 1.
34. A `run` whose `docker ps -aq` exits non-zero makes `docker_container_mounts` raise
    `RuntimeError`, and the preflight prints exactly one `docker` STOP and no `runtime` or
    `networks` line.
35. Every subprocess a preflight runs, the headroom check's `docker network create` and `rm`
    included, carries `stdin=DEVNULL`, `capture_output=True`, `text=True` and a timeout; the
    `docker inspect` format is one argv element holding real tab characters and no quote mark
    around it. Each inspect line is split on `\t` only: a compose container with no
    `/app/modules` mount (`/c\trunning\t\tproj`) parses with name `c` (the leading `/` removed),
    an empty source and project `proj`.
36. A cleanup whose `docker ps -aq` exits non-zero raises `RuntimeError`, runs no removal and
    writes no record. The fixture holds something to remove: a subject project in `data/` and a
    stale `gate-stub*` under the tmp root, both left in place. A second case answers the first
    listing and fails the re-list after the removals: `RuntimeError`, and no record. A third case
    answers both container listings and fails one listing the plan runs, each failing alone in
    its own case (`docker ps -a --filter network=<net>`, `docker ps -a --filter ancestor=<image>`,
    the project's `docker network ls --filter`): `RuntimeError`, no removal, and no record. Each
    `docker ps -a --filter` the plan runs ends `--format {{.Names}}`, and the network listing of a
    project `p` is, by value, `["docker", "network", "ls", "--filter",
    "label=com.docker.compose.project=p", "--format", "{{.Name}}"]`: `.Name`, NEVER `.Names`, a field
    `docker network ls` does not have; every listing the plan runs
    has `timeout=30`, and every removal `apply_cleanup` runs has `timeout=60`, by value.
37. `staged_inputs` whose `git ls-files -z` exits non-zero (128, `fatal: index file corrupt`)
    raises `RuntimeError` naming `ls-files`, and a cleanup that meets it removes nothing and writes
    no record. The fixture holds what a cleanup would remove: a top-level `data/` file
    byte-identical to a tracked one (so `ls-files` runs), a subject project in `data/` and a stale
    `gate-stub*`, all left in place.
38. On a satellite build, gate discovery takes only the planned stems' `verify_<snake_case
    stem>.py`, each id is its stem, selection takes the stem in any case or its snake case, an
    unknown stem is a `ValueError` naming the available ones, and a build with no script names
    `scripts/verify_<snake_case stem>.py`, never `verify_sd*.py`, both in `gate status`'s line, by
    value `no gate scripts (scripts/verify_<snake_case stem>.py) in <build>`, and in `gate run`'s
    refusal. The fixture's stems are camel case, by value: a plan for
    `DeltaConsoleCore` discovers `scripts/verify_delta_console_core.py` (and `snake_case` maps
    `DeltaConsoleCycle` to `delta_console_cycle`).
39. A satellite gate script runs with `DELTA_FRAMEWORK_ROOT` exactly the framework root, and still
    does when `cmd_gate_run` is given that root as a relative path from another cwd (the script sees
    it resolved); `gate status` reports its report missing until
    `<satellite>/.ai/reports/GATE_<stem>_<build>.md` exists.
40. A satellite build's preflight fails its host venv without `.venv/bin/python` and `pytest`, with
    the quoted `'.[dev]'` remedy, and while they are present but not executable; passes with them
    executable, and runs no docker or poetry command. With `docker` and `poetry` absent its `tools`
    check still passes, by value `[PASS] tools claude, git`, and STOPs naming `git` when that is
    absent; once the build holds a `docker-compose.yml`, it STOPs `not on PATH: poetry, docker`, and
    the checks are still these five, by name and in order: `.env`, `shell`, `tools`, `host venv`,
    `stubs`.
41. The run lock, each a case of its own: (a) a lock holding a live pid makes `cmd_gate_run` raise
    `RuntimeError` naming the pid, with no script run, no directory under `data/` archived, no
    `RUNS.md` and the lock unchanged; (b) through `main`, exit 2 naming it; (c) a lock holding a dead
    pid, no digits, or nothing is taken over (`alive` consulted only for a pid), the run proceeds and
    records its row, and no lock is left; (d) while a script runs the lock holds the run's pid, and
    it is gone after; (e) a run that raises removes its lock, and with it the `RUNS_DIR` directory
    it made for the lock, now empty: with a subject `subj-a-delta-1` still running, the run raises
    naming it, runs no script, and leaves no `gate_runs/`; (f) the lock comes before the layout
    and carried checks: that case is written where each check exists, §4.8 REQUIRED 15 (M8) and
    §4.9 REQUIRED 17 (M9), never here, since this milestone's `cmd_gate_run` has neither keyword.
42. A failing script does not stop the run: of two scripts, the first exiting 1, the second still
    runs, `RUNS.md` gets both rows and the run returns 1; the first interrupted, the second does not
    start, the summary prints `<script>: not run` for it, `<script>` the script's file name
    (`verify_sd02_b.py: not run`), as in `RUNS.md` and the interrupted line, never its stem, and the
    run returns 130.
43. The child's argv is `[python, <script path relative to build_dir>]` with `cwd=build_dir`: a
    script at `<build>/scripts/verify_sd01_x.py` runs as `scripts/verify_sd01_x.py`, never as its
    absolute path.
44. With `CLAUDECODE` and `CLAUDE_PID` in the environment, the first line, to `out` and to the log,
    is exactly `[deltactl gate] calling-session variables stripped: CLAUDECODE, CLAUDE_PID`, and
    still exactly that with `CLAUDE_CODE_OAUTH_TOKEN` set, whose value the script receives.
45. The printed commands and headings, each by value, for build `b1`, each lettered item a case of
    its own:
    (a) `cmd_gate_run` prints the heading `=== deltactl gate run: b1`;
    (b) `cmd_gate_status`'s first line is `=== deltactl gate status: b1`;
    (c) `cmd_gate_preflight`'s first line is `=== deltactl gate preflight: b1`;
    (d) `cmd_gate_cleanup --dry-run`'s first line is `=== deltactl gate cleanup: b1 (dry run)`;
    (e) a running subject `subj2-delta-1` refuses the archive with exactly
        `subject container subj2-delta-1 is running: nothing archived (stop it, or run deltactl gate cleanup)`;
    (f) an interrupted script writes this line, a newline before it and after it, to `out`:
        `[deltactl gate] interrupted: <script name> did not finish`;
    (g) the foreign-subjects remedy reads
        `the operator cleans them up from their own build (deltactl gate cleanup --build <that build>)`;
    (h) the networks check's remedy, when too few probe networks are created, is
        `the operator runs deltactl reap, then deltactl reap --yes`.
46. A host-direct satellite build, each lettered item a case of its own: (a) with a `run` that
    refuses every argv but `git`'s, a stale `gate-stub*` and a staged input, a dry run's second line
    is the host-direct line by value, and a cleanup returns 0 having removed both, its record
    holding `- subject containers remaining: not listed (a host-direct build)`; (b) with a
    `docker-compose.yml` in `data/subj/`, and in `data/.gate-archive/run1/subj/`, each alone,
    cleanup lists the containers: a failing `docker ps -aq` raises `RuntimeError` with the stub left
    in place; (c) `cmd_gate_run` whose `running` raises archives `data/gate-x` and returns 0, and,
    once `data/subj/` holds a compose file, propagates the error with `data/subj/` in place.
47. A run's row ends `| operator |` with `DELTA_GATE_OPERATOR=1`, and `| — |` with it `0`, empty or
    unset, each its own case.
48. `operator_run_ended` for `SD_01_WebUi`: None with no index, and None with an index holding only a
    later `—` run, a row with no mode cell, another script's `operator` run
    (`verify_sd_01_web.py`), and `operator` rows whose duration is `soon`, `inf` or `nan` or whose start does not
    parse; with an `interrupted` `operator` run of 90.5 s and an older one listed after it, beside later
    `operator` rows whose duration is `inf`, `soon`, `nans` or `1e300s` or whose start does not parse,
    the newest readable one's start plus 90.5 s; None with one `operator` row alone whose duration no
    date can hold (`1e300s`), never an `OverflowError`.

`@produces: DeltaConsole/gate.discovery`
`@produces: DeltaConsole/gate.subject_archive`
`@produces: DeltaConsole/gate.run_record`
`@produces: DeltaConsole/gate.preflight`
`@produces: DeltaConsole/gate.cleanup`
`@produces: DeltaConsole/commands.core_gate`

### 4.7 Framework Stack Reaping — `reap` (`delta_console/reap.py`)

Every factory tree that ran `docker compose up` leaves a framework stack on the daemon: its
`<project>-delta-1` container, its compose network and its `<project>-delta` image. `deltactl reap`
lists them and, with `--yes`, removes those of finished trees. It never deletes a tree on disk.

- `@dataclass(frozen=True) Stack(project, root, containers, running, networks, image)`.
- `framework_stacks(run=subprocess.run) -> list[Stack]`, sorted by project, `[]` for a daemon with
  no container (never an error: nothing to reap is no failure): the containers of
  `gate.docker_container_mounts(run)` grouped by `project`, skipping a container with no project,
  with a `modules_source` not ending in `/modules`, or matching the gate-subject pattern
  `/data/[^/]+/data/[^/]+/modules$`. A stack's `root: str` is the `modules_source`, without
  `/modules`, of its first container in `docker_container_mounts`' order (the daemon's listing,
  never re-sorted); `containers` are the sorted names; `running` is True when any is `running`;
  `networks` are the sorted names the argv `["docker", "network", "ls", "--filter",
  f"label=com.docker.compose.project={p}", "--format", "{{.Name}}"]` lists (an argv, so no shell
  quotes reach `docker`); `image` is `<p>-delta` when the argv `["docker", "image", "ls", "-q",
  f"{p}-delta"]` prints any line, else None: docker prints image IDs there, never names, so the name
  is the argument, never looked for in the output.
  Every `docker` listing `reap` runs, these two and the closing network count included, goes
  through §4.6's `_docker_lines` (`stdin=DEVNULL`, `timeout=30`), and one exiting non-zero raises
  `RuntimeError` naming it.
- `keep_reason(stack, framework_root) -> str | None`, the first of these that holds, in this order
  (a running stack at the current root reads the root's reason, never the running one):
  `"the current framework root"` when
  `Path(root).resolve() == framework_root.resolve()`; `"a build of the current framework root"` when
  `framework_root.resolve() / "data"` is among `Path(root).resolve().parents`; `"a container is
  running"` when `running`; otherwise None (reapable). Containment is by path, never by string
  prefix, and both sides are resolved: the daemon reports a mount source as compose was given it,
  which may run through a symlink (`/tmp` → `/private/tmp`).
- `reap_stack(stack, run) -> list[str]`: `docker rm -f` each container, then `docker network rm`
  each network, then `docker image rm <image>` (never `-f`), each with `stdin=DEVNULL` and a
  timeout of 60 s; returns one `<argv after docker>: <stderr>` line per failed removal, and
  `<argv after docker>: timed out after 60s` for one whose `TimeoutExpired` it catches, and goes on
  to the next removal.
- `cmd_reap(framework_root, *, yes=False, out=None, run=subprocess.run) -> int` prints
  `=== deltactl reap (framework root <root>)`, then per stack `[reap]` or `[keep (<reason>)]`
  `<project>  <root>  containers <n>, networks <n>, image <image or —>`. Without `yes` it prints
  `=== <n> stack(s) to reap; pass --yes to remove them` and returns 0 having removed nothing. With
  `yes` it reaps every reapable stack, prints `[FAILED] <project>: <error>` per failure, then
  `=== reaped <n> stack(s), <m> removal(s) failed; <k> networks on the daemon`, `<n>` every
  reapable stack it attempted, one whose removals partly failed included, `<k>` the
  non-empty lines of `docker network ls -q` (a failed count raises, never `0`), and returns 1 when
  a removal failed, else 0.
- CLI: `reap [--yes]` with `--framework-root`; `_cmd_reap` resolves the root and dispatches.

REQUIRED tests, each specified by the property it asserts (names are not prescribed), with a fake
daemon:
1. Stacks group by project with their root, containers, networks and image; a gate subject, a
   container without a `/app/modules` mount and one without a compose project are in no stack; an
   absent image is None, the fake daemon answering `image ls -q <name>` as docker does, with an
   image's ID and never its name; a stack whose containers mount different trees takes its root from the
   container the daemon lists first, whose name does not sort first. A daemon with no container
   gives `[]`.
2. The current root's stack, a build of it, and a stack with a running container are kept with
   their reasons; a sibling tree whose path has the current root's as a string prefix is reapable.
   A stopped stack whose root is the current root, or a build of it, spelled through a symlink is
   kept with the same reason. The reasons come in their order: a running stack at the current root reads `the current
   framework root`, and a running build of it `a build of the current framework root`. A stopped
   tree under the current root but not under its `data/` (`<root>/elsewhere/b1`) is no build of
   it, and is reapable.
3. Without `--yes` every stack is listed with its verdict and no removal command runs.
4. With `--yes` each reapable stack loses its container, then its network, then its image (no
   `-f`), and the kept stacks, gate subjects and other containers remain.
5. A failed removal prints its `[FAILED]` line and returns 1, and the stacks before and after the
   failing one are still reaped; the closing line counts the partly failed stack among those
   reaped. A removal that times out is the same: a `[FAILED]` line naming
   the timeout, never a traceback, and that stack's later removals still run.
6. `reap` is a top-level subcommand; `main(["reap", ...])` dispatches with the framework root and
   `yes` False, and True under `--yes`.
7. A `run` whose `docker ps -aq` exits non-zero makes `reap` raise `RuntimeError` before it lists
   any stack: a daemon that does not answer is an error, never `0 stack(s)`. So does a stack's
   `network ls` listing, and its `image ls -q` listing, exiting non-zero with `daemon down`, each
   its own case: `framework_stacks` raises naming `daemon down`, never a stack with no network or
   no image.
8. Every `docker` call a `--yes` reap makes, each listing included, carries `stdin=DEVNULL` and a
   timeout, by value: 30 s for `docker ps -aq` and each `network ls`/`image ls` listing, 60 s for
   `docker inspect` and each removal; a closing `docker network ls -q` that exits non-zero raises
   `RuntimeError`, and no `networks on the daemon` line is printed.

`@produces: DeltaConsole/reap.stacks`
`@produces: DeltaConsole/commands.core_reap`

### 4.8 The Directive Layout — owned files, consumed names, and the layout check (`delta_console/layout.py`)

Every directive's contract declares, in §8, the files its milestones author (`### 8.1 Owned
files`) and the names it imports from other directives' modules (`### 8.2 Consumes`). This section
reads those declarations and checks a build against them: each file has one owner, and a module
reaches another directive's module only through a name its consumer declares. It imports no later
directive's module, and it changes nothing: it reads files and runs `git`.

**The declarations, by value.**
- **A section's block.** `fenced_block(contract_text: str, section: str) -> list[str] | None`
  finds the first heading line outside a fence matching `^(#{2,4})\s+(\d+(?:\.\d+)*)` whose second
  group EQUALS `section`, and returns the lines of the first fenced block between that heading and
  the next heading of the same or a higher level (as many `#` or fewer), or the end: the lines
  strictly between the opening line (matching `` ^\s*```[\w-]*\s*$ ``) and the next line matching
  `` ^\s*```\s*$ ``, each with the opening line's indentation removed (a line indented less loses
  only its leading whitespace), since §8.2's block sits indented under its numbered item. No such
  heading → `None`. A heading with no fenced block before the next heading of its level raises
  `ValueError(f"§{section} has no fenced block")`.
- **Owned files.** `owned_paths(contract_text) -> list[str] | None` reads `fenced_block(…,
  "8.1")`. Each line's path is its text before the first `#` that follows whitespace
  (`re.split(r"\s#", line, maxsplit=1)[0]`), stripped; a line left empty is skipped. A path ending
  `/` owns every file under it. `None` when the contract has no §8.1: that directive takes no part.
- **Consumed names.** `consumed_names(contract_text) -> list[tuple[str, str | None]] | None` reads
  `fenced_block(…, "8.2")`. Each line is the import as the consuming code writes it, then `  #
  <producer stem> <tag>` with the bare tag (`# DeltaConsoleCore DeltaConsole/framework.run_script`),
  or `  # <producer stem> untagged — <producer section>`; a §8.2 line NEVER holds the word
  `@produces:`, which the anchors grader reads as a use. Each non-blank line's text before its
  first `  #` (two spaces, then `#`) is parsed with `ast.parse`; the comment is not read. It must be one `ast.ImportFrom` with `level == 0`, giving one
  `(module, name)` per imported name (`*` included), or one `ast.Import`, giving `(module, None)`
  per module. Anything else raises `ValueError(f"§8.2 line {n} is not one absolute import:
  {line!r}")`, `n` counted from 1 within the block. An empty block is `[]`.
- **The layout.** `@dataclass(frozen=True) class Layout`: `owners: dict[str, str]` (path → stem, a
  directory path ending `/`), and `consumes: dict[str, frozenset[tuple[str, str | None]]]` (stem →
  its §8.2 entries). `owner_of(path) -> str | None` returns the stem owning `path` exactly, else the
  stem whose directory path is a prefix of it, else `None`. `roots -> set[str]` is the first
  component, with a trailing `/`, of every owned path holding a `/` (`delta_console/`, `tests/`).
- `read_layout(contracts: dict[str, str]) -> Layout` takes stem → contract text and reads each in
  sorted stem order. A path that two stems own, or a path under a directory another stem owns, raises
  `ValueError(f"{path} is owned by both {first} and {second}")`, `first` the stem read first and
  `path` the contested file, never the directory: in either order of the two stems, a file
  `a/b.py` under another stem's `a/` is named as `a/b.py`. A
  contract with no §8.1 owns nothing, and its §8.2, when it has one, is still read.

**The checks.** Both take the build's tracked files, `tracked_files(tree) -> list[str]`: `git ls-files
-z` with `cwd=tree`, `stdin=DEVNULL`, `capture_output=True`, `timeout=30`, split on `\0`, empties
dropped; a non-zero exit raises `RuntimeError(f"git ls-files failed in {tree}: {stderr}")`.
`layout_files(tree) -> list[str]` is the same call with `--cached --others --exclude-standard`,
sorted and distinct: the tracked files and the untracked ones git does not ignore. The gate's
check reads `tracked_files`; the suite's own layout test (REQUIRED 11) reads `layout_files`, so a
module a milestone adds is checked in Phase 1, before the engine commits it.
- **Coverage.** `coverage_violations(layout, tracked) -> list[str]`: each tracked file under one of
  `layout.roots` that `owner_of` gives `None` is `f"{path}: no directive's §8.1 owns it"`, sorted by
  path. A tracked file outside every root (`README.md`, `scripts/…`) is not checked, and a declared
  path the build does not hold is not a violation.
- **The boundary.** `boundary_violations(tree, layout, tracked) -> list[str]` parses each tracked
  `.py` file that a stem owns. A file that does not parse is `f"{path}: does not parse: {exc}"`.
  A listed file the tree does not hold (tracked, then deleted) is skipped: no violation, no
  traceback.
  Every `ast.Import` and `ast.ImportFrom` node in the tree is checked, a function-local import
  included:
  - **The module named.** A relative `ImportFrom` (`level > 0`) is made absolute from the importer's
    path: its package is the importer's directory as a dotted name, less `level - 1` trailing
    components, then `.` and the node's module when it has one.
  - **The file reached.** A dotted module `m` reaches the first tracked file among
    `m.replace(".", "/") + ".py"` and `m.replace(".", "/") + "/__init__.py"`, read from the tree's
    root only (`tests.gitrepo` reaches `tests/gitrepo.py`). For `from m import n`, when `m`'s
    submodule `n` is a tracked file, the import is of module `n` (`from delta_console import
    anchors` imports module `anchors`, owned by its owner, never by `delta_console/__init__.py`'s);
    else the file is `m`'s own. A module that reaches no tracked file from the root (the standard
    library, `rich`) is not checked, unless the same path read from the importer's own directory is
    a tracked owned file: then the import is a violation, `f"{path}:{lineno}: {m} resolves only
    beside the importer; import it as {dotted}"`, `dotted` that file's path without `.py`, `/` as
    `.` (`from gitrepo import init_repo` in `tests/test_b.py` → `import it as tests.gitrepo`).
  - **The rule.** When the file reached has an owner other than the importer's, the entry `(m, n)`
    for each `from m import n`, or `(m, None)` for `import m`, must be in the importer's
    `consumes`, `m` as made absolute above. Otherwise the import is a violation:
    `f"{path}:{lineno}: from {m} import {n} reaches {owner}; {stem}'s §8.2 does not list it"`, or
    `f"{path}:{lineno}: import {m} reaches {owner}; {stem}'s §8.2 does not list it"`. Imports among
    one stem's own files are free. A module import is listed in exactly the form the code writes
    it: `from delta_console import anchors` as `("delta_console", "anchors")`, `import
    delta_console.anchors` as `("delta_console.anchors", None)`; `import delta_console.anchors as
    a` imports module `anchors` too, judged as `("delta_console.anchors", None)`, its alias
    ignored. A listed module import covers every
    attribute the consumer reads from that module: the AST check cannot see attributes, so the §8.2
    line is the declaration.

  Violations are sorted by path, then line.

**Which directives.** `plan_source_commit(build_dir) -> str | None` runs `git log
--format=%x1e%s%x1f%(trailers:key=Source-Commit,valueonly) HEAD` in the build (`stdin=DEVNULL`,
captured text, `timeout=30`; a non-zero exit raises `RuntimeError` naming git's stderr), splits the
output on `\x1e`, and returns the first record's trailer value, stripped, whose subject starts
`plan: ` and whose value is not empty: the `Source-Commit` that §4.5's `plan` writes. `None` when
no commit carries one. `layout_source(build_dir, framework_root) -> tuple[Path, str | None]`
returns §4.2.1's `satellite_root(build_dir)` when it is not `None`, else `framework_root`, with
`plan_source_commit(build_dir)`. `read_contracts(repo, commit) -> dict[str, str]` maps each stem to
its contract: with a commit, every path `git ls-tree --name-only <commit> .ai/_directives/` lists
that ends `.contract.md` (directly in that directory, never `_archived/`), read by `git show
<commit>:<path>` (each git call `cwd=repo`, `stdin=DEVNULL`, captured text, `timeout=30`, a non-zero
exit a `RuntimeError` naming git's stderr); with `None`, every `<repo>/.ai/_directives/*.contract.md`
in the working tree. The stem is the file name less `.contract.md`. A build is checked against the
directives it was planned from, so an amendment made after its plan is not read.

`check_layout(build_dir: Path, framework_root: Path) -> LayoutResult` reads
`read_contracts(*layout_source(build_dir, framework_root))`, then the layout, then the tracked files,
and returns `@dataclass LayoutResult(source: str, directives: list[str], owned: int, violations:
list[str])`: `source` is `f"{repo} at {commit[:12]}"`, or `f"{repo} (working tree)"` with no
commit; `directives` the sorted stems with a §8.1; `owned` the number of owned paths; `violations`
the coverage violations, then the boundary violations. A `ValueError` or `RuntimeError` from a
reader propagates.

**At the gate.** `cmd_gate_run` (§4.6) gains `layout=check_layout` (keyword, injectable) and calls
it once, after its build and script checks and before the first stamp, archive or script:
- with no directive declaring §8.1, it prints `[deltactl gate] layout: no directive in <source>
  declares §8.1 owned files; nothing checked`, and the run goes on;
- with no violation, it prints `[deltactl gate] layout: <n> directive(s), <m> owned path(s) from
  <source>: clean`, and the run goes on;
- otherwise it prints `[deltactl gate] layout: <violation>` for each, then `[deltactl gate] FAILED layout
  check: <k> violation(s); no gate script run`, and returns 1: no script runs, nothing is archived
  and no `RUNS.md` row is written.

Each line goes to `out`. There is no flag that skips the check. §4.9's carried check runs right
after this step.

**Negations:** do NOT edit any other part of `cmd_gate_run` or `run_gate_script` (§4.6), do NOT
read the directives from the build's own tree (a satellite build holds none), and do NOT treat a
module that reaches no tracked file as a violation.

**REQUIRED tests, by property:**
1. `owned_paths` over a contract whose §8.1 block holds `delta_console/a.py  # §4.1 a`, a blank
   line, `tests/a#b.py` and `tests/` returns `["delta_console/a.py", "tests/a#b.py", "tests/"]`; a
   contract with no §8.1 heading returns `None`; a §8.1 heading with no fenced block raises the
   message naming `§8.1`.
2. Only the first block under the heading whose id is `8.1` is read: a fenced block under `## 8.`
   before it, and one under `### 8.2` after it, are not. A deeper heading does not end the
   section: under `### 8.1 Owned`, a `#### detail` heading and then a fenced block holding `kept`
   give `fenced_block(text, "8.1") == ["kept"]`.
3. `consumed_names` turns `from delta_console.framework import run_script, preflight  #
   DeltaConsoleCore DeltaConsole/framework.run_script` into two entries, `import
   delta_console.cli` into `("delta_console.cli", None)`, and an empty block into `[]`; a line
   `x = 1`, and a line `from .a import f`, each raise the message with its line number.
4. `read_layout` raises naming the path and both stems for one path in two contracts, and for a
   file under a directory another contract owns; a contract with no §8.1 owns nothing and its §8.2
   is still read. With `X` owning `delta_console/x.py` and `Y` owning `delta_console/`, and again
   with the two swapped, the message is exactly `delta_console/x.py is owned by both X and Y`.
5. Coverage, on a git repository the test makes: a tracked `delta_console/x.py` no contract owns is
   reported; the same file untracked is not; a tracked `README.md` is not; a file under an owned
   directory path is owned. The violations are sorted by path, never in the order given: over
   `["delta_console/z.py", "delta_console/b.py", "tests/t.py"]`, with `tests/t.py` and a missing
   `delta_console/gone.py` owned, they are exactly `delta_console/b.py: no directive's §8.1 owns
   it` then `delta_console/z.py: …`; an owned path that is absent is no violation.
6. The boundary, on files A and B own: B's `from delta_console.a import f` is reported when B's
   §8.2 lacks it and clean when it lists it; `import delta_console.a` needs `import
   delta_console.a`; the same import inside a function body is checked; B's import of its own
   module is free; B's `from .a import f` in `delta_console/b.py` is checked as `delta_console.a`.
   An aliased module import is judged without its alias: B's `import delta_console.a as mod`,
   then `mod.f()` and `mod.anything`, is clean when B's §8.2 lists `import delta_console.a`.
   A `from ..a import f` in Core's `delta_console/sub/deep.py` strips one more component and is
   checked as `delta_console.a`: exactly `delta_console/sub/deep.py:1: from delta_console.a
   import f reaches A; Core's §8.2 does not list it`.
7. B's `from delta_console import a`, with `delta_console/a.py` A's and `delta_console/__init__.py`
   Core's, is checked against A as `("delta_console", "a")`, and is clean when B's §8.2 lists `from
   delta_console import a`; `tests/test_b.py`'s `from tests.gitrepo import init_repo` reaches
   `tests/gitrepo.py`; its `from gitrepo import init_repo` is the violation saying `import it as
   tests.gitrepo`; `import json` is not checked. A file beside the importer that no contract owns
   is no violation: `tests/test_b.py`'s `import helper`, with `tests/helper.py` tracked and
   unowned, gives `[]`.
8. A tracked owned `.py` file that does not parse is one violation naming it, never a traceback.
9. On a satellite build whose newest `plan: ` commit carries `Source-Commit: <s>`, `check_layout`
   reads the contracts at `<s>`: a contract the satellite's working tree changed after `<s>` is not
   read, and the result's `source` names `<s>`'s first twelve characters; with no such commit it
   reads the working tree and says so. `plan_source_commit` on a directory outside any repository
   raises `RuntimeError` naming git's stderr (`not a git repository`). A reader's error reaches
   `check_layout`'s caller: `read_contracts(<repo>, <forty zeros>)` raises `RuntimeError`, so does
   `check_layout` on a satellite build whose plan commit records that `Source-Commit`, and
   `check_layout` over contracts `X` owning `delta_console/x.py` and `Y` owning `delta_console/`
   raises the `ValueError` naming `is owned by both X and Y`, never an empty layout.
10. Through `cmd_gate_run` with an injected `layout`: one violation prints the violation line and
    `[deltactl gate] FAILED layout check: 1 violation(s); no gate script run`, returns 1, runs no
    script, moves no subject and writes no `RUNS.md`; a clean result prints its `clean` line before
    the first script's output; a result with no directive prints the `nothing checked` line and the
    scripts run.
11. The suite holds its own tree to the layout, so the coder's run catches a violation before the
    gate: a test reads the contracts the tree answers to (a satellite build's through `layout_source`,
    the plan's `Source-Commit`; the repository the directives live in, its working tree), and asserts
    that `boundary_violations` over the tree's `layout_files` and `coverage_violations` over its
    `layout_files` under `delta_console/` are both empty, never over its tracked files alone. It skips a tree that is no git work tree, and one
    whose contracts declare no §8.1 owned files; coverage of `tests/` stays the gate's (a satellite's
    own test file is no directive's).
12. A §8.2 block written as the contracts write it, `1. **Names.**` with the fence and its lines
    indented three spaces, gives `fenced_block` the lines without those three spaces, and
    `consumed_names` the same entries as the same block unindented; a line inside an opening fence
    indented three spaces but itself indented two loses its two.
13. `layout_files` on a git repository the test makes lists a tracked file and an untracked one,
    never a file `.gitignore` ignores nor one under an ignored directory, while `tracked_files`
    lists no untracked file; outside a repository it raises `git ls-files failed in`.
14. A tracked owned `delta_console/b.py` importing an unlisted module, deleted from the tree,
    gives `boundary_violations` no violation and raises nothing.
15. The run lock comes before the layout check (§4.6 REQUIRED 41(f)): with a lock holding a live pid
    and an injected `layout` reporting a violation, `cmd_gate_run` raises `RuntimeError` naming the
    pid, `layout` is never called, no `layout` line is printed, and the lock is unchanged.
16. Through `cmd_gate_run` with an injected `layout` naming no directive but holding a violation
    (`LayoutResult(source="S", directives=[], owned=0, violations=["x: stray"])`): no directive
    outranks the violations, so it prints `[deltactl gate] layout: no directive in S declares §8.1
    owned files; nothing checked`, prints no violation line, runs the scripts and returns `0`.
17. No flag skips the check: `cmd_gate_run`'s `layout` parameter defaults to `check_layout`
    itself, and `deltactl gate run --help` names `--build` and holds neither `layout` nor `skip`,
    case ignored.

`@produces: DeltaConsole/layout.declarations`
`@produces: DeltaConsole/layout.check`

### 4.9 Scoped Builds — the seed, the scope check, and the carried paths (`delta_console/seed.py`, `delta_console/scope.py`)

A **scoped build** rebuilds some directives and carries the rest. `init --scope` seeds it with the
files every other directive owns, from the checkout's `HEAD`, byte for byte, in one commit; `plan`
refuses a scope that misses a directive whose plan input changed; the gate, the template's guard and
`promote satellite` refuse a build whose carried files changed. This section builds on §4.8's
readers and does not redefine them. It reads files and runs `git`; it writes only the build.

**The seed (`delta_console/seed.py`), by value.**
- **Constants.** `SEED_SUBJECT_PREFIX = "seed: "`, `SEED_SOURCE_TRAILER = "Seed-Source"`,
  `SEED_SCOPE_TRAILER = "Seed-Scope"`, `CARRIED_LISTING = ".ai/carried"`.
- `parse_scope(value: str) -> list[str]` splits on `,`, strips each part, drops empty parts and
  keeps the first of a repeated stem, in the order written. No stem left raises
  `ValueError("--scope names no directive")`.
- `@dataclass(frozen=True) class SeedPlan`: `source: Path`, `head: str` (40 hex), `scope: list[str]`,
  `carried: list[tuple[str, str, str]]` (`(path, mode, blob)`, sorted by path).
- `plan_seed(source: Path, scope: list[str]) -> SeedPlan` reads `head = git rev-parse HEAD` in
  `source`, then `contracts = read_contracts(source, head)` and `layout = read_layout(contracts)`
  (§4.8). Refusals, each a `ValueError`, checked in this order:
  - a stem with no contract: `--scope names <stem>, which has no contract in <source>/.ai/_directives
    at <head[:12]> (contracts: <sorted stems, comma-separated, or none>)`;
  - a stem whose contract has no §8.1: `--scope names <stem>, whose contract at <head[:12]> declares
    no §8.1 owned files: a scoped build carries only declared files`;
  - a declared path of a carried directive that `HEAD` lacks: `<source> at <head[:12]> lacks <n>
    file(s) a carried directive's §8.1 lists: <paths, comma-separated>; seed from a tree that holds
    them`.

  The carried files are every entry of `git ls-tree -r HEAD` in `source` (mode, type `blob`, blob
  id, path) whose `layout.owner_of(path)` is a stem with a §8.1 that is not in `scope`. A declared
  file path is lacking when no entry has it; a declared directory path (ending `/`) when no entry
  is under it. Each git call runs with `cwd=source`, `stdin=DEVNULL`, captured output and
  `timeout=30`; a non-zero exit raises `RuntimeError(f"git <args> failed in {source}: {stderr}")`.
- `apply_seed(build_dir: Path, plan: SeedPlan) -> str` writes each carried file into `build_dir`
  from the source's object, `git cat-file blob <blob>` in `source` (the bytes, never the source's
  working tree), creating its parent directories and replacing any file the template wrote there,
  with the executable bit set exactly when the mode is `100755`. It then writes `CARRIED_LISTING`,
  one line `f"{blob}  {path}\n"` per carried file in path order (two spaces between), and makes one
  commit in `build_dir`: `git add -- .ai/carried <paths>`, then `git commit -m <subject> -m
  <trailers>`, the subject `f"seed: carry {n} file(s) for {','.join(plan.scope)}"` and the
  trailers `f"Seed-Source: {plan.head}\nSeed-Scope: {','.join(plan.scope)}"`. A non-zero `add` or
  `commit` raises `RuntimeError(f"git <add|commit> failed in {build_dir}: {reason}")`, the reason
  as §4.5's `_reason`. Returns the commit's `git rev-parse HEAD`.
- `carried_paths(build_dir: Path) -> list[tuple[str, str]]` reads `<build_dir>/.ai/carried` as
  `(blob, path)` pairs: each non-blank line split at its first two-space run, both parts
  stripped. `[]` when the file is absent.
- `carried_changes(build_dir: Path) -> list[str]` is the template guard's comparison: each listed
  path that is not a file in `build_dir` gives `f"{path} (missing)"`; the rest go to ONE `git
  hash-object --stdin-paths` (`cwd=build_dir`, the paths on stdin one per line, captured text,
  `timeout=60`; a non-zero exit raises `RuntimeError(f"git hash-object failed: {stderr}")`), and a
  path whose id differs from its blob gives the path. The result is sorted. `[]` with no listing.
- `check_carried(build_dir: Path) -> tuple[int, list[str]]` returns `(len(carried_paths(build_dir)),
  carried_changes(build_dir))`.
- `seed_record(build_dir: Path) -> SeedRecord | None` runs `git log
  --format=%x1e%H%x1f%s%x1f%(trailers:key=Seed-Source,valueonly)%x1f%(trailers:key=Seed-Scope,valueonly)
  HEAD` in the build and returns, for the newest record whose subject starts `seed: ` and whose
  `Seed-Source` is not empty, `@dataclass(frozen=True) class SeedRecord(commit: str, source: str,
  scope: list[str])`, the scope parsed by `parse_scope`. `None` when no commit is one.

**`init --scope` (§4.3).** `init <name> --source <root> --scope <Stem>[,<Stem>…]`: `cmd_init` gains
`scope: str | None = None`, and the `init` leaf declares `--scope` and passes `scope=args.scope` to
it. With a scope:
- no `--source` raises `ValueError("--scope needs --source: a scoped build is seeded from a
  checkout")`;
- `plan_seed(Path(source).resolve(), parse_scope(scope))` runs BEFORE `preflight` and the script, so
  every refusal above leaves no build;
- after the script, the `.env` seed and §4.5's scaffold commit, and BEFORE the install, `apply_seed`
  runs on `<root>/data/<name>` and `init` prints `seeded <n> carried file(s) for <scope> from
  <source> at <head[:12]>: <commit[:12]>`. A build with no `.git` raises `RuntimeError(f"{build} is
  not a git repository: a scoped build needs its seed commit")`.

Without a scope, `init` is unchanged.

**The scope check (`delta_console/scope.py`), at `plan`.** It applies only to a build that
`seed_record` finds.
- **The base.** `plan_base(source: Path, seed_source: str) -> str | None` runs `git log
  --format=%x1e%(trailers:key=Plan-Source,valueonly) <seed_source>` in `source` and returns the
  first non-empty value, stripped: the `Plan-Source` of the newest commit reachable from the seed's
  source that carries one (DeltaConsoleRelease §4.2 writes it on a promotion). `None` when none
  does.
- **The routing rule, replayed.** `routed_text(contract_text: str, golden_text: str) -> str`
  replays the planning engine's slicer (§9.2):
  - the golden's code is masked first, as the engine masks it (SD-03a §4.3.4.1): `mask_code(text:
    str) -> str`, defined in `scope.py`, returns `text` with code replaced by spaces, every length,
    offset and newline kept. A line matching `^\s*`{3,}` toggles a fence (an unclosed fence runs
    to the end), and it and every line inside are blanked; elsewhere each inline span matching
    `(`+)([^`]*)\1` (backticks paired within one line) is blanked. The global line, the bullets
    and their markers are read from the masked text, so a map quoted in code routes nothing; the
    `*Carry:*` lines are read as written;
  - the global sections are the ids on the first line, anywhere in the golden, matching
    `^\*\*Global sections:\*\*\s*(.+)$` (titles stand above it);
  - a golden bullet opens on a line matching `^(\d+)\.\s` and runs to the next one; every
    `\(Covers Contract\s+([^)]+)\)` on ANY line of a bullet adds its ids (the factory's rule;
    DeltaConsoleCycle's `anchors.parse_coverage_map` reads the opening line only);
  - every line of a bullet matching `^[ \t]*\*Carry:\*[ \t]*(.+?)[ \t]*$` (§9.2; leading
    whitespace allowed, since every golden indents its `*Carry:*` lines) adds, for each
    `;`-separated reference in the captured payload, stripped, the section id at its head
    (`^§(\d+(?:\.\d+)*)`): the engine copies a routed item into the milestone whether or not a
    slice lists its section;
  - a payload splits on `+` and `,`; a part holds any number of ids (each
    `§?\d+(?:\.\d+)*`), whatever words stand around them; a part holding `-`, `–` or `—` with an
    id on each side of the first such dash is a range `a–b`, `a` the last id before the dash and
    `b` the first after it, and the part's other ids are kept beside it; an end `b`
    of one component after a start `a` of more takes `a`'s head (`§4.2–5` and `§4.2–§6` end at
    4.5 and 4.6), as the planning engine's `_expand_section_range` reads it; the range is then
    expanded to every id from `a` to `b` when both share all but their last component (`§4.2–§4.5`
    is 4.2, 4.3, 4.4, 4.5), else the two ends as written; any other part gives each id it holds, so `§4.1 and §4.2` gives
    both and `section §4.2` gives 4.2; a leading `§` is dropped;
  - a section's span runs from its heading (a line outside a fence matching
    `^(#{2,4})\s+(\d+(?:\.\d+)*)`, inline code masked) to the next heading of the same or a higher
    level, or the end; each listed id brings its span, and each ancestor id not itself listed
    brings its heading's text up to the next heading;
  - the spans of every bullet, merged where they overlap and in contract order, are joined by
    `\n\n`.

  The result is the golden, a line `\x1e`, then the joined spans. An id that names no heading is
  skipped: the planner's own run rejects it.
- `section_span(contract_text, section) -> str | None` returns one section's span as above, or
  `None`.
- `consumed_tags(contract_text) -> list[tuple[str, str | None]]` reads §8.2's block
  (`fenced_block(…, "8.2")`, §4.8) and returns, per non-blank line, `(producer stem, tag)` from the
  comment after its first `  #`: the first word is the stem, the second the tag, `None` when it is
  `untagged`. A line with no comment raises `ValueError(f"§8.2 line {n} names no producer:
  {line!r}")`. A contract with no §8.2 gives `[]`; a §8.2 with no
  fenced block raises `fenced_block`'s `ValueError` (`§8.2 has no fenced block`), never `[]`, which
  would read as consuming nothing.
- `tag_section(contract_text, tag) -> str | None` is the id of the nearest heading above the first
  line holding the tag's declaration, the backtick span `` "`@" "produces: " + tag + "`" `` (written
  here as two adjacent literals), or `None`. A line holding the tag in backticks alone is not its
  declaration.
- `@dataclass ScopeResult`: `seed: SeedRecord`, `plan_source: str | None`, `changed: list[str]`,
  `consumers: list[str]`, `minimal: list[str]`, `gates_rerun: list[str]`.
- `scope_check(build_dir: Path, planned: list[str]) -> ScopeResult | None`:
  1. `seed = seed_record(build_dir)`; `None` → `None`, and `plan` goes on unchecked.
  2. `source = satellite_root(build_dir)` (§4.2.1); `None` raises `RuntimeError(f"{build_dir} has a
     seed commit but no .ai/source_root: its checkout is unknown")`.
  3. `base = plan_base(source, seed.source)`. The texts now are the source's working tree
     (`read_contracts(source, None)`, and each `<stem>.golden.md` beside it, `""` when absent),
     what the planner reads; the texts at the base are read the same way at `base`, by `git show`.
  4. `changed`: every stem with a contract now whose `routed_text` differs from its text at the
     base, or that has no contract at the base. With `base` None, every stem with a contract now.
  5. `consumers`: every stem not in `changed` with a `consumed_tags` entry whose producer is in
     `changed` and whose tag is `None`, or names no section in the producer's contract at either
     end, or whose `section_span` differs between the base and now.
  6. `minimal = sorted(set(changed) | set(consumers))`.
  7. `gates_rerun`: every stem with a contract now whose `section_span(…, "7.2")` differs from the
     base's, `None` at one end and text at the other included. Always a list of stems, sorted.
  8. Refusals, each a `ValueError` (exit 2 through the boundary), in this order:
     - `set(planned) != set(seed.scope)`: `the build was seeded for <seed scope> (Seed-Scope) but
       plan names <planned>: plan exactly the seeded directives`, the seed scope and the planned
       stems each joined with `", "` (`A, B, D`), a sentence to read, never a remedy;
     - `set(minimal) - set(seed.scope)` not empty: `the seeded scope <seed scope> is smaller than
       the minimal scope <minimal>: changed since <base[:12], or "the first promotion" with no
       base>: <changed or none>; consumers of a changed item: <consumers or none>; seed a new build
       with --scope <sorted union of seed scope and minimal>`. In this refusal alone, the seed
       scope, the minimal scope and the union are each joined with `","` and no space, the form
       §4.3's `--scope` parses, so the remedy pastes into `deltactl init` as one argument; `changed`
       and `consumers` are joined with `", "`.
- `write_scope(build_dir, result) -> Path` writes `<build_dir>/.ai/SCOPE.json`:
  `json.dumps({"seed_source": …, "plan_source": … or None, "seed_scope": […], "changed": […],
  "consumers": […], "minimal": […], "gates_rerun": […]}, indent=2) + "\n"`, keys in that order,
  every list sorted. DeltaConsoleCycle §4.1 reads `gates_rerun`.

**In `plan` (§4.5).** `cmd_plan` gains `scope=scope_check` (keyword, injectable). After (1a) and
BEFORE (2) it calls `scope(project_dir, [Path(d).stem for d in directives])`; a refusal leaves the
build on `main` with no delta branch and no planner run. With a result, it prints `[deltactl plan]
scope: seeded for <seed scope> at <seed source[:12]>; base <base[:12] or none>; changed: <list or
none>; consumers: <list or none>; minimal: <list or none>`, then, when `gates_rerun` is not empty,
`[deltactl plan] gates to run again (§7.2 changed): <list>`. Right after (2) cuts the branch,
`write_scope` writes `SCOPE.json`, which the first `plan:` commit's `git add -A` takes.

**At the gate (§4.6).** `cmd_gate_run` gains `carried=check_carried` (keyword, injectable) and calls
it once, right after §4.8's layout step and before the first stamp, archive or script:
- with no listing (`0` paths), it prints `[deltactl gate] carried: not a seeded build; nothing
  checked`, and the run goes on;
- with no change, it prints `[deltactl gate] carried: <n> carried path(s) unchanged since the seed`,
  and the run goes on;
- otherwise it prints `[deltactl gate] carried: <change>` for each, then `[deltactl gate] FAILED carried
  check: <k> path(s) changed; no gate script run`, and returns 1: no script runs, nothing is
  archived and no `RUNS.md` row is written.

**The template's guard.** The build template's root `conftest.py` (§4.3) makes the same comparison at
every pytest session start and stops the suite with exit 4, naming each changed or missing path. It
is a repository asset: no milestone authors or tests it.

**Negations:** do NOT read a carried file from the source's working tree, do NOT write anything
into the source, do NOT check a build with no seed commit, do NOT re-implement §4.8's readers, and
do NOT edit any other part of `cmd_init`, `cmd_plan` or `cmd_gate_run`.

**REQUIRED tests, by property:**
1. `parse_scope("Release, Cycle,,Release")` is `["Release", "Cycle"]`; `parse_scope(" , ")`
   raises `--scope names no directive`.
2. `plan_seed` on a checkout the test makes, with contracts A (owning `delta_console/a.py` and
   `tests/`) and B (owning `delta_console/b.py`), scope `B`, carries `delta_console/a.py` and every
   file under `tests/` at `HEAD`, each with its blob id and mode, and not `delta_console/b.py`; an
   uncommitted edit to `delta_console/a.py` changes nothing in the plan.
3. Each refusal of `plan_seed`, each its own case, by its message: an unknown stem, listing the
   contracts; a stem whose contract has no §8.1; a carried directive's declared file missing at
   `HEAD`. They come in that order: on a checkout where A also owns a missing
   `delta_console/gone.py` and C has no §8.1, scope `B, Zed, C` is refused naming `has no
   contract`, scope `B, C` naming `declares no §8.1`, and scope `B` naming `lacks 1 file(s)`.
   A refusal writes nothing: the checkout's parent directory lists the same entries after it, and
   the checkout's status is clean.
4. `apply_seed` writes each carried file's bytes from the object (an uncommitted edit in the
   checkout is not copied), keeps a `100755` file executable, writes `.ai/carried` with one
   `<blob>  <path>` line per file in path order, and makes one commit whose subject is `seed: carry
   2 file(s) for B` and whose trailers read `Seed-Source: <head>` and `Seed-Scope: B`; `seed_record`
   then returns that commit, source and scope, and returns `None` on a build with no seed commit.
   A build seeded again, for `A`, after a later commit gives the newer seed commit and its scope
   `["A"]`, never the first.
5. `carried_changes` on a seeded build is `[]`; after one carried file is edited and another
   removed it is `["<edited>", "<removed> (missing)"]`; a build with no `.ai/carried` gives `[]`;
   `check_carried` gives the listed count with them. On the seeded build, with its two carried
   files present, `carried_changes` runs exactly one `["git", "hash-object", "--stdin-paths"]`,
   never one per path.
6. `init --scope B` with no `--source` raises its message before `preflight`, through `main(["init",
   "<name>", "--scope", "B"])` (exit 2, the message on stderr); with an unknown stem
   no script runs and no build is made; with a valid scope the seed commit follows the scaffold
   commit and comes before the install, and the printed line names the count, the scope and the
   two short shas.
7. `routed_text` changes when a section a bullet covers changes, when the golden changes, and when a
   `(Covers Contract §4.3)` marker on a bullet's SECOND line names a changed section; it does not
   change when a section no bullet and no global covers (`§9`) changes; `§4.2–§4.4` covers §4.3;
   `§4.2–§6`, `§4.2–3` and `§4.2-§3` each cover §4.3 and not §6 (no §3 exists); `§4.2–§7.1` covers neither §4.3
   nor anything but its two ends. A list splits on `+` and `,`: `(Covers Contract §4.1 + §4.4, §5)` covers
   §4.1, §4.4 and §5, each an edit that changes it, and not §4.2. A part written in prose covers
   every id it holds and no other, each a case of its own, over a contract with 4.1–4.6, 5, 6, 7.1
   and 9: `§4.1 and §4.2` covers 4.1 and 4.2; `section §4.2` covers 4.2; `sections 4.4 and 5, plus
   §9` covers 4.4, 5 and 9; `§6 and §4.2–§4.4 with §9` covers 6, 4.2, 4.3, 4.4 and 9. And
   `consumed_tags` of a contract whose §8.2 is prose alone raises `ValueError` holding `§8.2 has no
   fenced block`.
8. `scope_check` on a seeded satellite build whose checkout carries a promotion commit with
   `Plan-Source: <p>` before its seed source: with A's covered section edited since `<p>`, `changed`
   is `["A"]`; B, consuming from A a name whose tag sits in that section, is a consumer; C,
   consuming a name whose tag sits in an unchanged section of A, is not; D, consuming from A an
   `untagged` name, is; `minimal` is their sorted union. A's tags are written as A's contract
   writes them, each a declaration line built as `` "`@" "produces: " + tag + "`" ``, with the bare
   `` `<tag>` `` also standing alone in an earlier, unchanged section, which `tag_section` passes
   over. A consumed tag whose declaration is gone at either version names no section, and its
   consumer counts: with A's §4.2 edited and the declaration of `DeltaConsole/a.y` removed from
   A's §4.3, the consumers are `["B", "C", "D"]`.
9. With only A's §7.2 edited since `<p>`, `changed` and `minimal` are `[]` and `gates_rerun` is
   `["A"]`; with no `Plan-Source` reachable, every stem with a contract is changed.
10. Each refusal of `scope_check` by its message: planned stems that differ from `Seed-Scope`; a
    seeded scope smaller than the minimal one, naming the minimal scope and the union to seed. A
    build with no seed commit returns `None`. On the checkout of 8, a build seeded for `A` alone
    is refused with exactly `the seeded scope A is smaller than the minimal scope A,B,D: changed
    since <p[:12]>: A; consumers of a changed item: B, D; seed a new build with --scope A,B,D`, by
    value: the union is one `,`-joined argument, never `A, B, D`.
11. Through `cmd_plan` with an injected `scope`: a refusal leaves the build on `main`, clean, with no
    `delta/*` branch and no planner run; a result prints the scope line, and the gates line only
    when `gates_rerun` is not empty, and the first `plan:` commit holds `.ai/SCOPE.json` with the
    seven keys in order, every list sorted.
12. Through `cmd_gate_run` with an injected `carried`: one change prints `[deltactl gate] carried:
    <path>` and `[deltactl gate] FAILED carried check: 1 path(s) changed; no gate script run`, returns
    1, runs no script, moves no subject and writes no `RUNS.md`; `(2, [])` prints the `unchanged`
    line and the scripts run; `(0, [])` prints the `nothing checked` line and the scripts run.
13. `routed_text` changes when a section changes that no marker and no global covers but a bullet's
    `*Carry:*` line names, the line indented three spaces as the goldens write it (`   *Carry:* §7.1
    [Group] 1–2; §6 3`), for an edit to either section; `scope_check` then counts its stem changed;
    an edit to a section that is neither covered nor named changes neither.
14. `plan_seed` reads each directive's contract at the source's `HEAD`, never its working tree: on
    the checkout of 2, with A's contract edited in the working tree to own `delta_console/a.py`
    alone and an uncommitted contract C, the plan for scope `B` equals the plan before the edits
    (`tests/` still carried), and scope `C` is refused as a stem with no contract, `(contracts: A,
    B)`, by value.
15. `scope_check` refuses planned stems that name MORE than `Seed-Scope`, not only fewer: a build
    seeded for `A,B,D`, its minimal scope `A,B,D`, passes planned `["A", "B", "D"]` and refuses
    `["A", "B", "C", "D"]` with `the build was seeded for A, B, D (Seed-Scope) but plan names A, B,
    C, D: plan exactly the seeded directives`, by value.
16. Each check hook defaults to its real check, NEVER `None`: `cmd_gate_run`'s `layout` keyword
    defaults to `check_layout` and its `carried` to `check_carried`, and `cmd_plan`'s `scope` to
    `scope_check`, each the function itself, so a call that passes none of them runs every check.
17. The run lock comes before both checks (§4.6 REQUIRED 41(f)): with a lock holding a live pid, an
    injected `layout` reporting a violation and an injected `carried` reporting a change,
    `cmd_gate_run` raises `RuntimeError` naming the pid, neither is called, nothing of either is
    printed, and the lock is unchanged.
18. `scope_check` with only `<stem>.golden.md` edited in the checkout's working tree, its contract
    unchanged since `<p>`, lists that stem in `changed`: the golden now is read from the working
    tree, never at `<p>`.
19. In `plan`, §4.3's refusal (1a) comes before the scope check: with a `scope` that would refuse
    and a batch holding an uncommitted directive, `cmd_plan` raises (1a)'s
    `RuntimeError` (its porcelain line `?? <path>`, ending `commit it before planning`), `scope` is never
    called, and the build stays on `main` with no delta branch and no planner run.
20. `gates_rerun` counts a `§7.2` present at one end only, by value: with no `Plan-Source`
    reachable, a checkout whose contracts A–D each hold a §7.2 gives `gates_rerun == ["A", "B",
    "C", "D"]`; with `<p>` reachable and only A's §7.2 heading removed since `<p>`, it gives
    `["A"]`.
21. A `*Carry:*` line outside every golden bullet routes nothing: with `*Carry:* §4.3` above
    bullet 1, which covers §4.1, `routed_text` is unchanged when §4.3 changes; the same line
    inside bullet 1 makes it change.
22. `plan_base(<checkout>, <seed source>)` is the newest `Plan-Source` reachable from the seed
    source, never from HEAD: on the checkout of 8, it is `<p>` from the promotion commit; after a
    newer commit carrying `Plan-Source: <forty f>`, it is `<forty f>` from HEAD and still `<p>`
    from the earlier seed source; from `<p>` itself, and on a checkout with no promotion commit,
    it is `None`.
23. `scope_check` writes nothing into the source checkout: on the checkout of 8, with a build
    seeded for `A` and A's §7.2 then edited and committed, `git status --porcelain` in the
    checkout reads the same before and after the check (no `.ai/SCOPE.json` there).
24. A coverage map quoted in code routes nothing: with bullet 1 covering §4.2 and holding on its
    continuation line `` `   2. indented (Covers Contract §4.4)` ``, and a fenced block after the
    bullets holding `3. **M3 - Fenced (Covers Contract §4.5).**` and `**Global sections:** §4.3`,
    `routed_text` is unchanged when §4.3, §4.4 or §4.5 changes, and changes when §4.2 does.
25. A contract the source holds now and not at `<p>` is changed: on the checkout of 8, with a fifth
    contract E written after `<p>` and a build seeded for `E`, `scope_check` gives `changed` and
    `minimal` `["E"]` and `consumers` `[]`.
26. `routed_text`'s spans are joined by a blank line, by value: over `## 4 A\nfour\n### 4.1 B\none\n###
    4.2 C\ntwo\n### 4.3 D\nthree\n`, a golden covering `§4.1 + §4.3` gives the golden, `\x1e`, then `## 4
    A\nfour\n\n\n### 4.1 B\none\n\n\n### 4.3 D\nthree\n`.

`@produces: DeltaConsole/seed.seed`
`@produces: DeltaConsole/seed.carried`
`@produces: DeltaConsole/scope.check`

## 5. Core Requirements (Detail)

### 5.1 Canonical CLI signature
`parse_arguments(argv: list[str] | None = None)` and `main(argv: list[str] | None = None) -> int`;
`main` is sync (`sys.exit(main())` at module scope guarded by `if __name__ == "__main__"`); async
command bodies call `asyncio.run` internally. The console script is `deltactl = "delta_console.cli:main"`.

### 5.2 Single error boundary
Only `main` maps exceptions to exit codes (§4.1). Command handlers raise typed exceptions
(`FrameworkUnavailable`, `ValueError`, `FileNotFoundError`, `RuntimeError`); a child's
`subprocess.CalledProcessError` or `subprocess.TimeoutExpired` may pass through them. They never call
`sys.exit` or print `error:` themselves. This keeps exit-code policy in one place. The framework
root resolver's own `error:` line and `SystemExit(2)` (§4.1) are the one exception.

### 5.3 All Core commands are `$0`
Every Core command — `init`, `plan`, `run`, `follow`, `abort`, `finish`, `gate`, `reap` — is non-billable: it never
prompts for a spend confirmation and never passes through a billable/`--yes` gate (`reap --yes`
confirms a removal, not a spend, and never prompts). Core owns no
billable path at all, and neither does any other directive of the console.

### 5.4 Factory env isolation
Every shell into the factory strips `VIRTUAL_ENV` and `POETRY_ACTIVE` (§4.2) so the factory's own
`poetry` environment resolves — never the console's. The console imports zero factory Python.

### 5.5 Path arguments are resolved once, on entry
A path argument that a command guards and then writes to, removes, or hands to `git` or `docker`
(a `--dest`, a `--to`, a `--worktree-root`, a `--runs-root`) is resolved to an absolute path once,
where its handler first receives it, before any check, and every later use takes that resolved
path: the guard, the removal, the write and the child's argv or cwd all name one directory,
whatever the cwd of the child. The framework root is such a path: `resolve_framework_root`
resolves it (§4.1), so every default derived from it, the `.env` seed's `HOST_PROJECT_ROOT`
(§4.3), the report paths a session prompt names (DeltaConsoleCycle §4.2) and a factory script's path and cwd
(§4.2) are absolute. A child's interpreter is such a path too: `gate run --python` holding a
separator is made absolute against the cwd as it is parsed (`os.path.abspath`, `~` expanded),
since the gate script runs with the build as its cwd, where a relative argv[0] names the build's
file; it is never resolved through a symlink (a venv's interpreter finds its venv through its
link), and a bare name stays a `PATH` lookup. Each directive's section states its own arguments.
A path the console forwards to a factory script (`plan --directive`, §4.3; `run
--phase1-model-map`, §4.3, read by the Foreman with the root as its cwd) is passed as given;
`plan --directive` is passed as §4.5's `locate_directive` returns it, a relative one unchanged on a
factory build and absolute on a satellite build.

## 6. Anti-Patterns (binary proscriptions)

- Do NOT import any factory Python (`app.*` / `delta.*` / `modules/...`); reach the factory only by
  shelling its scripts.
- Do NOT add `pydantic` or `anthropic` to runtime deps — dataclasses + stdlib + `rich` only.
- Do NOT let a command handler set an exit code or print `error:`; only `main` does (§5.2).
- Do NOT make `follow` write, emit, or bill anything, and do NOT attribute CLI events by a
  `milestone_index` field (they have none) — attribute by timestamp window only (§4.4).
- Do NOT let `plan` synthesize when the target repo is not on a clean `main` — the
  `ensure_on_main_clean` guard is mandatory (§4.5), so a build never starts atop an aborted branch.
- Do NOT make `abort` destructive: it PINS uncommitted work as a `WIP: aborted` commit on the delta
  branch then checks out `main`; it MUST NOT delete a branch, discard changes, or `git stash`
  (§4.5). Do NOT let `abort` act on `main` or any branch that is not a delta branch: it refuses
  before any write, so it never commits onto `main`. Do NOT let `abort` check out `main` after a
  failed WIP `add` or `commit`. Do NOT let `finish` merge a branch that is not a delta branch
  (§4.5).
- Do NOT let `gate` delete a gate subject or overwrite a run's log or `RUNS.md` row: subjects are moved
  to `data/.gate-archive/`, logs are per run, and `RUNS.md` rows are append-only (§4.6).
- Do NOT let `gate preflight` change the host: it removes no container, network or file, and it
  leaves no network of its headroom probe behind. It names a remedy and never applies one (§4.6).
- Do NOT let `gate preflight` print a `.env` value; it names keys only (§4.6).
- Do NOT classify a gate-subject container by its name or its compose labels; classify it by its
  `/app/modules` mount source (§4.6).
- Do NOT let `gate cleanup` remove a gate subject, `data/.gate-archive/`, `data/threads.db` or the
  build's runtime container, or remove a container, network or image that another build's container
  uses (§4.6).
- Do NOT let `gate cleanup` delete a `data/` file that is empty, that git tracks, or whose bytes no
  tracked file has; and do NOT force an image removal (`docker image rm -f`) (§4.6).
- Do NOT let `reap` remove anything without `--yes`, touch the current framework root's stack, a
  stack of one of its builds, or a stack with a running container, delete a tree on disk, or force
  an image removal (§4.7).
- Do NOT import a later directive's module from a Core module: `plan` and `run` reach `next` only
  through `workflows.NEXT_REPORT` (§4.3), and the build's records are Core's own (§4.2.1).
- Do NOT put a handler, a subparser or a dispatch table in `cli.py`, or name a command module
  there: every command registers through §4.1's registry from its directive's command module.
- Do NOT let a milestone of a scoped build change a carried file: the template's guard, the gate
  and `promote satellite` each refuse it (§4.9).
- Do NOT write a file under `delta_console/` or `tests/` that no directive's §8.1 lists: §4.8's
  coverage check fails the gate on it.
- Do NOT let a gitflow command act on a directory that is not its own repository (§4.5), or a
  guarded path argument resolve against two different directories (§5.5).

## 7. Acceptance Criteria

### 7.1 Automated Verification

- `pytest` passes with 0 failures, no timeouts; the suite collects a **non-zero** number of tests.
- **The suite reads no ambient framework root.** An autouse fixture in `tests/conftest.py` removes
  `$DELTA_FRAMEWORK_ROOT` before every test; a test that needs a root sets it or passes one. Its
  REQUIRED test is [Suite isolation] 1. (§4.2.1 adds a second fixture.)
- **The suite reads no host git config.** A third autouse fixture in `tests/conftest.py` sets
  `GIT_CONFIG_GLOBAL` to `os.devnull` and `GIT_CONFIG_NOSYSTEM=1`: the build runs on the host,
  where a global `commit.gpgsign` or `core.hooksPath` would reach every real-git test. It sets no
  identity variable (`GIT_AUTHOR_*`, `GIT_COMMITTER_*`), which would override the identity a
  command under test passes with `-c user.name=…`; a repository's identity is its own (§4.5's
  `tests/gitrepo.py`). Its REQUIRED test is [Suite isolation] 2.
- **Suite isolation (§7.1, M1):** both are REQUIRED, and each runs the suite's own fixtures in a
  child `pytest`, so the decoy is in the shell that runs the suite, not set by the test itself.
  1. A test observes `$DELTA_FRAMEWORK_ROOT` absent while the shell running the suite sets it to a
     decoy, and the suite passes with the variable unset and with it set.
  2. In a fresh repository a test's commit succeeds and `git config --get` finds neither
     `commit.gpgsign` nor `core.hooksPath`, while the shell running the suite points
     `GIT_CONFIG_GLOBAL` at a decoy holding `commit.gpgsign = true` and a `core.hooksPath` that
     does not exist, and `GIT_CONFIG_SYSTEM` at one holding `decoy.system = seen`, which `git config
     --get decoy.system` does not find; and that shell setting no `GIT_CONFIG_NOSYSTEM` and no identity
     variable, a commit passing `-c user.name=t -c user.email=t@example.com` reads `t
     <t@example.com>` as author and as committer.
- **The test helper `tests/gitrepo.py`** (authored with §4.5's tests, M5) makes real repositories
  under `tmp_path` for any directive's tests: `git(cwd: Path, *args: str, check: bool = True) ->
  subprocess.CompletedProcess` (`["git", *args]`, `cwd`, captured text, `timeout=10`; with `check`, a
  non-zero exit raises `AssertionError` naming the command, the directory and git's output),
  `init_repo(path: Path, *, branch: str = "main", commit: bool = True) -> Path` (creates `path`,
  `git init -b <branch>`, and with `commit` one committed `README.md` reading `base\n`),
  `commit_file(path: Path, name: str, text: str, message: str | None = None) -> str` (writes the file,
  its parents created, adds everything, commits with `message` or `edit <name>`, returns the new
  `HEAD`), `head(path: Path) -> str` (`git rev-parse HEAD`, stripped), `status(path: Path) -> str`
  (`git status --porcelain`'s output), `branch_of(path: Path) -> str` (`git rev-parse --abbrev-ref
  HEAD`, stripped), `log(path: Path) -> str` (`git log --all --format=%H %s`'s output) and
  `snapshot(path: Path) -> tuple` (`(branch_of, status, log)`: what a refused command must leave
  unchanged). Every test imports it in
  one form, by value: `from tests.gitrepo import …`, never `from gitrepo import …` or `import
  gitrepo`; another directive's tests list the names in their §8.2.

  `@produces: DeltaConsole/tests.gitrepo`
- **CLI (§4.1):**
  1. `main(["--help"])`/subcommand parsing works via `parse_arguments`.
  2. An unset `$DELTA_FRAMEWORK_ROOT` with no `--framework-root` exits 2 with a clean message.
  3. An empty `--framework-root` resolves to `$DELTA_FRAMEWORK_ROOT`.
  4. A raised `FrameworkUnavailable` in a handler yields exit 3 (assert via a monkeypatched
     handler).
  5. A raised `subprocess.TimeoutExpired` yields exit 2 and one `error:` line naming the command
     and its timeout (REQUIRED).
  6. The command's name, by value (REQUIRED): `build_parser()[0].prog == "deltactl"`, and the
     repository's `pyproject.toml`, read with `tomllib`, has `[project] name = "deltactl"` and
     `[project.scripts]` equal to `{"deltactl": "delta_console.cli:main"}`, with no `delta` key;
     and `build_parser()[0].description` is `deltactl: the operator console for Directive Loop.`,
     which `main(["--help"])` prints; with every command discovered, the `--framework-root`
     option of the top-level parser and of every leaf has the help `the Directive Loop root
     (default: $DELTA_FRAMEWORK_ROOT)`, by value.
  7. A bare `deltactl` is argparse's usage error (`subparsers(dest="command", required=True)`):
     `main([])` exits `2` at parsing, and its stderr says `command` is required.
- **Session (§4.1):**
  1. `load_session()` on a missing file returns all-None and does not raise; so does a file of
     valid JSON that is not an object (`[]`, `null`, a number, a string).
  2. `update_session(thread="x")` round-trips through `.delta/session.json`.
  3. `run` over a session file of valid JSON that is not an object exits 2 naming the missing
     project (§4.5).
  4. `load_session()` over a stored partial object `{"thread": "t", "extra": 1}` returns
     `{"project": None, "thread": "t", "directive": None, "extra": 1}`, by value.
- **Framework (§4.2):**
  1. `_framework_env()` drops `VIRTUAL_ENV`/`POETRY_ACTIVE`, `DELTA_SHELL_GUARD` and each Claude
     Code session variable (`CLAUDECODE`, `CLAUDE_PID`, `CLAUDE_EFFORT`, `CLAUDE_CODE_*` names),
     and keeps `CLAUDE_API_KEY`, `CLAUDE_CONFIG_DIR` and `CLAUDE_CODE_OAUTH_TOKEN`.
  2. **With an ambient `DELTA_FRAMEWORK_ROOT=<decoy>`, the child of `preflight` and of
     `run_script` each carries `DELTA_FRAMEWORK_ROOT` = the resolved root passed to it**
     (REQUIRED, one case per call).
  3. A preflight child that exits non-zero with a stderr byte that is not UTF-8 raises
     `FrameworkUnavailable` with the remedy and U+FFFD in the tail (REQUIRED).
  4. `resolve_script` raises `FrameworkUnavailable` for a missing script.
  5. `run_script` streams lines (test with a fake `poetry` or a stub subprocess) and returns the
     child exit code.
  6. When `on_line` raises on a real child's first line (`sys.executable`, never a stub),
     `_stream` raises and the child process no longer exists.
  7. **A real child's 200 000-character line, then `after\n`, then an unterminated `last`,
     reaches `on_line` as exactly those three lines and the run returns 0** (REQUIRED).
  8. `compose_up` runs `docker compose up -d --build` with `cwd=target_dir`, streams output,
     returns the child exit code, and raises `FrameworkUnavailable` on `FileNotFoundError`.
  9. **With an ambient `HOST_PROJECT_ROOT=<decoy>` set in the environment, the compose child's
     `env["HOST_PROJECT_ROOT"]` equals `str(target_dir.resolve())`, NOT the decoy** (the
     env-first precedence guard — assert on a stubbed `create_subprocess_exec`).
  10. **`script_build_flag` reads the option rows** (REQUIRED, one case each): a help declaring
     only `--project` gives `--project`; one declaring `--build` gives `--build`, and so does one
     declaring both; a help whose `--build` appears only in prose, a wrapped help line or the
     usage, beside a `--project` row, gives `--project`; a `-b, --build` row gives `--build`; a
     `--build-dir` row beside a `--project` row gives `--project`.
  11. `script_build_flag` with neither row raises `FrameworkUnavailable` naming the script and
     `neither --build nor --project`.
  12. **`preflight_flag` runs `--help` once** and returns the flag its stdout declares, for an
     old and for a new help (REQUIRED). Each arm of `_probe` reaches `preflight_flag`, each its own
     case: with no `poetry` on `PATH`, `preflight_flag` raises `FrameworkUnavailable` naming
     `poetry not found on PATH`; with a child exiting 1, stderr `boom` and a stdout that declares
     `--build`, it raises `FrameworkUnavailable` naming `boom` and `poetry install`, never returning
     the flag; with a run that times out, it raises exactly ``framework environment unresponsive —
     try `poetry install` ``.
  13. A real child (`sys.executable`) writing the bytes `e\xff\n` to its stderr reaches
     `on_line` through `_stream` as exactly one line, `e\ufffd`: stderr is merged into the stream,
     and a byte that is not UTF-8 is U+FFFD, never dropped (REQUIRED).
  14. **The two messages by value:** `resolve_script(root, "foreman")` on a root without the
     script raises `FrameworkUnavailable` whose text is exactly `framework script not found:
     <root>/modules/orchestrator/scripts/foreman.py`; `preflight` whose run raises
     `subprocess.TimeoutExpired` raises one whose text is exactly ``framework environment
     unresponsive — try `poetry install` ``. Neither says `factory`.
  15. **The user's Claude login reaches every child (REQUIRED):** with `DELTA_SHELL_GUARD`,
     `CLAUDECODE`, `CLAUDE_PID`, `CLAUDE_EFFORT`, three other `CLAUDE_CODE_*` names,
     `CLAUDE_API_KEY`, `CLAUDE_CONFIG_DIR` and `CLAUDE_CODE_OAUTH_TOKEN` exported, `agent_env()`,
     `_framework_env()` and `_factory_env(root)`, each its own case, hold none of the first seven
     and the last three with their values. The exception is the exact name:
     `is_claude_session_var("CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR")` is True.
  16. **`_stream` splits on `\n` alone (REQUIRED):** a real child writing the bytes
     `10%\r90%\r\nend\r` reaches `on_line` as exactly two lines, `10%\r90%\r` and `end\r`: every
     `\r` is kept, and none ends a line.
- **The installers (§4.2), REQUIRED cases, one test each:**
  1. (H1) `host_install` spawns `poetry install --no-interaction` with `cwd=target_dir`,
     `stdin=DEVNULL` and an environment holding neither `VIRTUAL_ENV`, `POETRY_ACTIVE` nor a
     Claude Code session variable.
  2. (H2) `host_install` returns the child's exit code, a non-zero one included.
  3. (H3) Without poetry it raises `FrameworkUnavailable`.
  4. (H4) `venv_install` runs the venv step then the editable install, each with
     `cwd=target_dir` and an environment without the console's `VIRTUAL_ENV`.
  5. (H5) It stops at the first failure and returns that code.
  6. (H6) `host_direct` is False once a compose file exists.
- **Workflows (§4.3):**
  1. `init` passes `--no-runtime` to the factory script (assert the arg list; stub `run_script`)
     and, on exit 0, `seed_target_env` writes `<root>/data/<name>/.env` with
     `HOST_PROJECT_ROOT=<root>/data/<name>` while preserving copied secrets and dropping any
     inherited framework `HOST_PROJECT_ROOT` value; a non-zero factory exit short-circuits before
     the seed.
  2. `seed_target_env` appends `HOST_PROJECT_ROOT` when the framework `.env` lacks it, on its own
     line whether or not that file ends in a newline (each case by value), and writes a minimal
     `.env` when the framework `.env` is absent; a root whose path holds `\1`, `\\` or `\g` is
     written into the rewritten line byte for byte.
  3. `plan` captures a `Thread: <uuid>` line into the session (stub `run_script`). Only a line
     that begins with `Thread: ` counts: the lines `  Thread: x` and `the Thread: y` leave the
     session's thread unset.
  4. `run` calls `preflight` BEFORE `compose_up(<root>/data/<name>, …)` (that argument asserted)
     and `compose_up` BEFORE foreman (assert ordering via one spy) and, when `compose_up` returns non-zero, returns that
     code WITHOUT invoking foreman; `run` with no thread and empty session raises `ValueError`; a
     session naming this build lends its thread, and `--thread` beats it.
  5. **Phase-1 routing passthrough:** with `phase1_model` set, the foreman argv contains
     `--phase1-model <value>`; with `phase1_model_map` set, it contains
     `--phase1-model-map <path>`; with BOTH set, both flag/value pairs are present; with NEITHER
     set (the default), the foreman argv contains **neither** flag (the silent-false-success
     guard — an unrouted build must not look routed). Assert on the argv captured by a
     `run_script` stub, and assert the `_cmd_run` dispatcher forwards `args.phase1_model` /
     `args.phase1_model_map` into `cmd_run` (§4.3's REQUIRED 1).
  6. **Host install and next steps:** `init` awaits `host_install` on the target after the `.env`
     seed (the target `.env` exists when it is called), not when the factory exits non-zero; a
     non-zero install is returned with `[FAILED] poetry install exited <rc>` and without
     `Next: deltactl plan`.
  7. **Source and template:** `init` forwards `--source` (absolute) and `--template` only when
     given, and neither by default, except that a `--source` with no `--template` forwards the
     source's one template (`--template <it>`); a relative `--source` is made absolute against the
     cwd, not the framework root. Each `source_template` refusal is a case of its own, raised with
     neither `preflight` nor the script called: no template under the source's `scaffold/`, two,
     a named template the source does not hold, and a named template that is a plain file
     (`<source>/scaffold/file`, beside the directory `a`), refused with a message holding
     `<source>/scaffold/file does not exist` and `(templates in <source>/scaffold: a)`. A `--template t` with no `--source` is a case
     of its own: the argv gains `["--template", "t"]`, unchecked, and `source_template` is never
     called.
  8. **A host-direct target** (no `docker-compose.yml`): `init` awaits `venv_install` and not
     `host_install`, and a failed one prints `[FAILED] venv install exited <rc>` with its remedy
     and without `Next: deltactl plan`; `run` starts the foreman and never calls `compose_up`.
  9. **The session default (§4.5):** with an empty session and neither a project nor a thread,
     `run`'s error names the project (`no project`); an empty project and an empty thread each
     resolve from a session naming the build.
  10. **The build flag (§4.2):** `plan` passes `["--directive", d, <flag>, name]` and `run`
     passes `["--thread", t, <flag>, name, …]` with the flag `preflight_flag` returned, for
     `--build` and for `--project`, from one probe each (REQUIRED).
  11. **One directive at least (§4.3):** a `--directive` given no value,
     `parse_arguments(["plan", "--directive", "--build", "b1"])`, exits `2` at parsing, naming
     `--directive`; so does `parse_arguments(["plan", "--build", "b1"])`, with no `--directive`
     at all.
  12. **The no-thread message, by value:** `deltactl run --build <b>` with an empty session and no
     `--thread` exits `2` and writes exactly this line to stderr:
     `error: no thread recorded for <b> — plan it first or pass --thread`
  13. **The framework root is no source:** `--source` naming the framework root, and a symlink
     to it, is each refused with `<root, resolved> is the framework root: a framework build takes
     no --source; omit it`, with neither `preflight` nor the script called.
  14. **Another build's thread is never used:** `cmd_run("b1", None, root)` over a session
     `{"project": "other", "thread": "someone-elses"}`, and over one with the thread and no
     project, each raises `ValueError` whose text is exactly `no thread recorded for b1 — plan it
     first or pass --thread`, with no boundary called (REQUIRED).
- **Follow (§4.4):** on synthetic lifecycle + CLI-events lines, every CLI-events fixture keyed
  `type` and `tool_name`, as the factory's hook writes them, and every lifecycle one `event_type`,
  flat (no `payload` key):
  1. `build_feed` attributes each `tool_use` to the milestone whose `[start, end]` window contains
     its `timestamp` and drops events before the first `MILESTONE_START` (unless `from_start`);
     with no `MILESTONE_START` at all it drops none: two `tool_use` events and no lifecycle give
     a feed of both.
  2. A `MILESTONE_END` pair for one index (`phase1_failed` then `complete`) yields two
     `build_rollup` rows, whose statuses read `phase1_failed` and `complete`, with a START before
     each END and with one START before both ENDs; in the second form a `tool_use` before the
     first END counts in the first row only and one after it in the retry's row only, and the
     retry's first prompt is Phase 1.
  3. An END carrying `duration_seconds` gives that window exactly that `duration_s` (`300` gives
     `300.0`); a closed window whose END has no `duration_seconds` has `duration_s=None`, not its
     `end - start`.
  4. A `tool_result` with `is_error=True` increments that window's `errors` AND emits a feed
     event, while a **successful `tool_result` emits NO feed event** (only its `tool_use` ticks).
  5. The k-th `user_prompt_submit` of a window infers phase `min(k, 3)`, and a retried index's
     second window counts from 1 again (its first prompt is Phase 1); a prompt before the first
     window or between two has `phase=None`. Prompts recorded out of order count by timestamp: in
     one window, a prompt at `10:30` recorded before one at `10:20` gives `10:20` Phase 1 and
     `10:30` Phase 2.
  6. A lifecycle `MILESTONE_START` and a `tool_use` with no `timestamp`, under `from_start=True`,
     are in neither the feed nor the rollup.
  7. `_read_jsonl` skips a malformed trailing line.
  8. `follow(..., once=True)` renders and returns `0` with no subprocess and no loop (inject
     `sleep`/`console`).
  9. A live tail run by `asyncio.run` that receives a real SIGINT while polling
     (`signal.raise_signal(signal.SIGINT)` from the injected `sleep`, never a raised exception
     standing in for it; the test sets SIGINT to `signal.default_int_handler` first and restores it
     after, since a suite started as a shell's background job has it ignored, `asyncio.run` then
     installs no handler, and the tail never ends) returns `0` after rendering the rollup, and so does one whose `sleep`
     raises `KeyboardInterrupt`, each its own test.
  10. `follow <build> --once --thread <t>` with no `<t>.jsonl` under the build's `.claude/` (another
     thread's file present) exits 2 through `main`, naming `<t>.jsonl`, and renders nothing: no
     rollup is printed. `resolve_event_sources(build_dir, "<t>")` raises `FileNotFoundError` for it.
     With no thread, it raises `FileNotFoundError` for a project with no `.claude/`, and for one
     whose `.claude/` holds only `claude_code_events.jsonl`, never returning a path to no file.
  11. A lifecycle record whose `milestone_index` sits only inside a nested `payload`
     (`{"event_type": "MILESTONE_START", "timestamp": …, "payload": {"milestone_index": 1}}`) opens
     no window: `milestone_windows` reads the flat key alone and returns `[]`.
  12. `resolve_event_sources(build_dir, "abc")`, with `.claude/abc.jsonl` and
     `.claude/claude_code_events.jsonl` present, returns `(<build>/.claude/claude_code_events.jsonl,
     <build>/.claude/abc.jsonl)`: an explicit thread's log is `.claude/<thread>.jsonl`, by value.
  13. `render_feed` of a feed whose one tool event is named `[bold]x[/bold]` prints
     `[bold]x[/bold]` as written: the label is escaped, never parsed as markup.
  14. A polling tail renders each event once, though a later record moves it to another window:
     with START 1 at `10:00:10`, END 1 `phase1_failed` at `10:00:20`, and `tool_use` events
     `ToolAlpha` at `10:00:15` and `ToolBravo` at `10:00:30`, a second END 1 `complete` at
     `10:00:40` appended between polls attributes `ToolBravo` to the retry's window, and each name
     is still printed exactly once.
  15. With the local zone `TZ=Asia/Kolkata` (UTC+05:30), `render_feed` prints a START 1 at
     `10:00:00Z` on a line whose first two words are `15:30:00` and `M1`, and a `tool_use` at
     `10:01:07Z` on one opening `15:31:07` and `M1`; neither `10:00:00` nor `10:01:07` appears.
     The clock is local, and a host in UTC cannot pass by luck.
- **Gitflow (§4.5):** on a synthetic target git repo, the cases G1–G18, each its own test:
  1. G1 `delta_branch_name("p", now=<fixed>)` is deterministic (`delta/<ts>-p`); with no `now`,
    its stamp is the current UTC time, within a minute of `datetime.now(timezone.utc)`;
  2. G2 `ensure_on_main_clean` raises on a non-`main` branch, on a dirty tree and when `git status`
    fails, each its own case, and passes on clean `main`;
  3. G3 `abort_to_main` on a dirty delta branch creates a `WIP: aborted <branch>` commit AND leaves
    `HEAD` on `main` with the branch and its WIP commit still present; on a clean delta branch it
    makes no commit: `HEAD` on `main`, the branch at its commit, and no `WIP` subject in the log;
  4. G4 `plan` on a dirty target, and on a target on another branch, raises before any branch is
    cut: still on its branch, no `delta/*` branch, the `plan` script never run;
  5. G5 `plan` with two directives cuts one branch and makes one `plan: <stem>` commit per
    directive (stub the `plan` script), each directive passed as located (§4.5);
  6. G6 a `plan` whose preflight raises leaves the target on `main` with no delta branch;
  7. G7 a `plan` script exiting non-zero on the first of two directives returns its code with no
    `plan:` commit and no second run;
  8. G8 a failing `plan:` commit raises naming git's stderr;
  9. G9 `merge_to_main` with a tree that blocks `checkout main` (an uncommitted file the checkout
    would overwrite) raises naming the checkout and leaves `HEAD` on the branch;
  10. G10 `merge_to_main` on a real conflict raises naming the `CONFLICT` and that the merge was
    aborted, leaving `main` at its commit, clean, with no `MERGE_HEAD`, and the branch unchanged;
  11. G11 `scaffold_commit` with a held `HEAD.lock` (the rename fails), and with a held `index.lock`
    (the `add` fails), raises naming that step and leaves no commit; with a `pre-commit` hook
    printing `scaffold-refused` on stderr and exiting 1, it raises `git commit failed in <p>:
    scaffold-refused`, git's reason included, with no commit; a successful one leaves the repo
    clean on `main`;
  12. G12 `abort_to_main` stops on a failed WIP `add` or `commit` with `HEAD` on the branch;
  13. G13 `deltactl finish` off a delta branch exits 2 with `main` unchanged;
  14. G14 `run` resolves `--build` from the session when omitted (raises if neither); a given
    `--build b1` with `--thread <t>` wins over a session naming the project `other` and its
    thread: the foreman's argv is `["--thread", <t>, "--build", "b1"]`.
  15. G15 `ensure_on_main_clean`'s two messages, by value, for a target at path `<p>` (the path as
    given, never its name) whose directory is `b1`, each its own case: on branch `feature`,
    ``<p> is on feature, not main: finish it or run `deltactl abort --build b1` to return to main``;
    on a dirty `main`,
    ``<p> has uncommitted changes on main (or git status failed): commit or clean them first; a delta branch's work returns with `deltactl abort --build b1` ``.
  16. G16 a failed `plan` step names the step and the build, by value, each its own case: with git's
    `add` failing on `fatal: refused`, `git add -A failed in <p>: fatal: refused`; with `commit`
    failing the same way, `git commit failed in <p>: fatal: refused`.
  17. G17 a failed merge names the branch, by value: a conflicting `delta/x` raises a message
    starting `git merge delta/x failed: ` and ending `; the merge was aborted, and main is
    unchanged`; an unknown branch `no-such` raises one starting `git merge no-such failed: `,
    with no abort; and with git's merge stopped mid-way (`CONFLICT in x` on stdout, `MERGE_HEAD`
    present) and `git merge --abort` failing with `cannot abort` on stderr, the message is exactly
    `git merge failed: CONFLICT in x; git merge --abort failed too, so main is mid-merge: cannot
    abort`.
  18. G18 the build's own thread (REQUIRED), each its own case: (a) a `plan` of `b1` whose planner
    prints `Thread: t-first` then `Thread: t-b1` makes a commit whose whole message is
    `plan: d\n\nPlan-Thread: t-b1`, tree clean; after a further `plan:` hand-edit, and from a
    directory other than the plan's, `run --build b1` passes the foreman `t-b1` with no session
    file, with one naming `other` and its thread, and with one naming `b1` and a stale thread,
    while `--thread t-given` still wins; (b) a plan of two directives leaves the second's thread;
    (c) a `data/b1` with no `.git`, inside a root repository whose newest commit carries
    `Plan-Thread`, gives `None`; (d) a repository with no such trailer gives `None`.
- **Build records (§4.2.1):** the four REQUIRED properties listed in §4.2.1.
- **Gate (§4.6):** the forty-eight REQUIRED properties listed in §4.6.
- **Reap (§4.7):** the eight REQUIRED properties listed in §4.7.

### 7.2 Functional Gate (operator)

A step marked **Operator step** spends model usage or removes the Operator's resources, and states
why and its expected usage; the Operator approves every such step of the span once, as one block
run by `DELTA_GATE_OPERATOR=1 deltactl gate run --build <build> --directive <stem>`. Every other
step runs at `$0` in the span, against scratch under the build's `data/gate-*/` where it would
otherwise write into the framework root. The span removes its scratch after, and `data/` itself
when the span created it.

- `deltactl --help` lists `init plan run follow abort finish gate reap next harvest session eval
  promote`, and no `wave`.
- `deltactl harvest`, `deltactl next` and `deltactl session` are DeltaConsoleCycle §7.2's.
- `deltactl reap` lists every framework stack on the daemon as `[reap]` or `[keep (<reason>)]`, with the
  current framework root's stack kept, and removes nothing: the daemon's containers, networks and
  images, each counted before and after, are unchanged. The expected stacks are derived
  independently of the subject (`docker ps -aq`, then each container's compose project and
  `/app/modules` source), and the listed rows cover them. `deltactl reap --yes` then removes the
  `[reap]` stacks, and the next `deltactl gate preflight` shows the networks check passing; where the
  pools were not exhausted before, the report says the check already passed. **Operator step:** `deltactl reap --yes` removes the Operator's Docker stacks;
  the Operator runs it by hand, never the span.
- `deltactl gate run --build <build>` on a build with authored gate scripts streams each script, writes
  `.ai/reports/gate_runs/<script>_<stamp>.log` and one `RUNS.md` row per run, and archives the
  previous subjects to `data/.gate-archive/`; `deltactl gate status --build <build>` lists the runs and
  any missing gate report. On a satellite build, at $0 and read-only, the subject's own `deltactl gate
  status --build <this build>` names each planned stem's `scripts/verify_<snake_case stem>.py`
  (`verify_delta_console_core.py` for `DeltaConsoleCore`), with its runs and its report.
- a second SIGINT to `deltactl gate run`, while it waits for a gate script that ignores the first,
  ends the run at once with exit 130: the script is gone, its `RUNS.md` row reads `interrupted`, the
  next script is `not run`, and no lock is left.
- `deltactl gate run --build <build>`, on a satellite build planned from directives that declare
  §8.1, prints `[deltactl gate] layout: <n> directive(s), <m> owned path(s) from <satellite> at <12
  hex>: clean` before its first script; the build's own `tests/test_layout.py` is what shows a
  violation refused.
- `deltactl gate run --build <build>` on a build with no `.ai/carried` prints `[deltactl gate] carried:
  not a seeded build; nothing checked` before its first script; the build's own
  `tests/test_seed.py` and `tests/test_gate.py` are what show a changed carried path refused.
- `deltactl gate preflight --build <build>` on a real build prints one line per check and exits 0 only
  when all pass; afterwards `docker network ls` shows no `delta-preflight-*` network and the same
  network count as before the run.
- On a build whose gate span has finished, with a network labelled for one of its subject projects
  and a `/tmp/gate-stub` directory planted, `deltactl gate cleanup --build <build> --dry-run` lists
  both and removes neither; `deltactl gate cleanup --build <build>` removes both, exits 0 with
  `git status: clean`, and leaves `data/<subject>/`, `data/.gate-archive/` and `data/threads.db`
  in place.
- `deltactl init <name>`, against a scratch framework root (a `git clone --local` of the current root
  under the build's `data/gate-*/`, never a `git worktree add`, which writes into the root's
  `.git`), scaffolds the target and seeds its `.env` (`HOST_PROJECT_ROOT` + secrets) WITHOUT
  starting Docker, and installs the target's host environment: afterwards `git status` in the
  target is clean, the environment's `.pth` lists both module `src` directories, and
  `deltactl gate preflight --build <name>` reports `[PASS] host venv`. The scratch root and every
  environment its install made are removed after; the framework root's `git status` and `.git`
  are unchanged.
- A scoped build (§4.9), at `$0`, against a scratch framework root made as the `init` step's and a
  scratch checkout: a `git clone --local` of the satellite under the build's `data/gate-*/`, with
  the build's `delta_console/` and `tests/` committed over it, as a promotion would leave them.
  `deltactl init <name> --source <checkout> --scope DeltaConsoleCycle` prints `seeded <n> carried
  file(s) for DeltaConsoleCycle from <checkout> at <12 hex>: <12 hex>`; the target's newest commit
  is `seed: carry <n> file(s) for DeltaConsoleCycle`, carrying `Seed-Source` and `Seed-Scope`, and
  its `.ai/carried` lists every file the other three directives' §8.1 own and none of Cycle's. With
  one carried file edited, the target's `.venv/bin/pytest` exits 4 naming it. With the edit
  reverted, `deltactl plan --directive <checkout>/.ai/_directives/DeltaConsoleCore.md --build
  <name>` is refused naming `Seed-Scope`, and the same with `DeltaConsoleCycle.md` is refused
  naming the minimal scope, its `--scope` remedy one `,`-joined argument with no space; each
  leaves the target on `main` with no delta branch, and no planner runs. The scratch is removed after, with every environment its install made.
- With `$DELTA_FRAMEWORK_ROOT` pointed at a factory repo, `deltactl init <name>` / `deltactl plan …` /
  `deltactl run …` drive the factory scripts end to end (the console is a faithful thin wrapper):
  `deltactl run` brings the container up on demand (`docker compose up -d
  --build`) before the build — so `init`/`plan` need no Docker daemon: no container of the target
  exists after `init`, nor after `plan`, until `run` starts one. Run `deltactl run` with
  `HOST_PROJECT_ROOT` exported to a decoy, and while the stack it started is up, read the running
  container's mounts (`docker inspect <project>-delta-1 --format '{{range .Mounts}}{{.Source}}
  {{"\n"}}{{end}}'`): every mount of the project tree has its source under `.../data/<name>/`, and
  the template's Docker-socket mount is named as the one expected non-tree source. Compose reads
  the process environment before the target's `.env`, and `compose_up` supplies the target's own
  root on the child environment for exactly this reason; only the running container shows what it
  passed, never `docker compose config`, which resolves the shell's value or the `.env`.
  A `deltactl run` whose foreman exits 0 ends with `deltactl next`'s report (DeltaConsoleCycle's, through
  `NEXT_REPORT`), naming the Integration Engineer. One build serves this step and the plan-branch step below. The
  step writes a `--phase1-model-map` file and passes it to `deltactl run`. The map names the milestone
  the build plans (or `default`), never
  only a milestone the build does not reach, and the step asserts that the Foreman's
  `MILESTONE_START` for it records `phase1_model` equal to the map's value: a map naming an
  unplanned milestone proves no route. Its Poetry environments go under the span's scratch
  (`POETRY_VIRTUALENVS_PATH`), as the `init` step's do; the gate report lists what the step leaves
  (the target under `data/`, its image, its stack) and who removes each. **Operator step:** one
  planner call per directive on the factory's Gemini model (one directive is enough), and two
  Claude sessions per planned milestone.
- `deltactl follow <build> --once` renders the merged milestone feed + rollup for a finished build at
  `$0`: the feed holds the tool events of the build's `claude_code_events.jsonl` as well as the
  lifecycle banners, its tool ticks counted per tool name against that file; `deltactl follow
  <project>` live-tails an in-progress build's `.claude/`.
- On a target repo from clean `main`, `deltactl plan --directive D1 [D2 …] --build P` creates a
  `delta/<ts>-P` branch with a `plan: <stem>` commit per directive. **Operator step:** the plan of
  the end-to-end build above, one planner call per directive.
- At $0, on a target repo whose `delta/<ts>-P` branch was made by hand from clean `main` and holds a
  commit: `deltactl abort --build P` pins any WIP and returns to `main` (branch retained); `deltactl
  finish --build P` from the branch merges it to `main`; then, on `main`, `deltactl abort --build P`
  and `deltactl finish --build P` each exit 2 naming `delta branch only`, with nothing committed or
  merged.

## 8. Structure

The repository also holds files no milestone authors: `pyproject.toml` (deps: rich; dev: pytest,
pytest-asyncio, pytest-timeout; `name = "deltactl"`; `[project.scripts]` deltactl alone), `pytest.ini` (`pythonpath = .`;
`testpaths = tests`; `asyncio_mode = auto`; `--timeout=20`) and `scaffold/console/`, the console's
build template (§4.3: a repository asset, read by `init.py`, never written or tested by a
milestone). A milestone writes only the files its directive's §8.1 lists, and every directive's
§8.1 together covers `delta_console/` and `tests/`: a file no list names fails §4.8's coverage
check at the gate. Each directive's commands live in its own `delta_console/commands/<name>.py`
(§4.1), and its command-line tests in its own `tests/test_commands_<name>.py`, one per command
module. A scoped build
(§4.9) carries every §8.1 path of the directives outside its scope from its seed commit.

### 8.1 Owned files

```text
delta_console/__init__.py          # the package; the build template writes it
delta_console/cli.py               # §4.1  main, the error boundary, parse_arguments, framework-root and project resolution, the help epilog, the registry
delta_console/commands/__init__.py # §4.1  the command package, empty
delta_console/commands/core.py     # §4.1, §4.3–§4.7  Core's commands: register() and the _cmd_* handlers
delta_console/session.py           # §4.1  load/save/update session
delta_console/framework.py         # §4.2  SCRIPTS / _framework_env / _factory_env / resolve_script / preflight / run_script
delta_console/build_records.py     # §4.2.1  the build's records: trailers, gate results, planned stems, satellite root
delta_console/workflows.py         # §4.3  init / plan / run
delta_console/follow.py            # §4.4  the live build feed
delta_console/gitflow.py           # §4.5  the target repository's branch lifecycle
delta_console/gate.py              # §4.6  gate runs, records, archive, preflight, cleanup
delta_console/reap.py              # §4.7  framework stack reaping
delta_console/layout.py            # §4.8  owned files, consumed names, the layout check
delta_console/seed.py              # §4.9  the seed, .ai/carried, the carried comparison
delta_console/scope.py             # §4.9  the routing rule replayed, the scope check, SCOPE.json
tests/conftest.py                  # §7.1  autouse fixtures: no ambient $DELTA_FRAMEWORK_ROOT; no host git config; §4.2.1's console_root
tests/gitrepo.py                   # git helpers for tests; another directive's tests import them through its §8.2
tests/test_cli.py                  # §4.1  main, the error boundary, parsing, the help block, the registry
tests/test_commands_core.py        # §4.1  Core's commands parsed and dispatched; the project path's (2) and the subcommand flag's (1) over them
tests/test_session.py              # §4.1
tests/test_framework.py            # §4.2
tests/test_build_records.py        # §4.2.1
tests/test_workflows.py            # §4.3
tests/test_follow.py               # §4.4
tests/test_gitflow.py              # §4.5
tests/test_gate.py                 # §4.6
tests/test_reap.py                 # §4.7
tests/test_layout.py               # §4.8
tests/test_seed.py                 # §4.9  the seed, init --scope, the carried comparison, the gate's carried step
tests/test_scope.py                # §4.9  routed text, the scope check, plan's scope step
```

### 8.2 Consumes

1. **Names.** Core is the first directive: it imports no other directive's name.

   ```text
   ```

**Artifacts.** None from another directive. What Core reads from a framework root and from a
build's factory-written files is §9's.

## 9. The Factory Interface

Every item the console reads from, runs in, or sets for a framework root. This section declares and
prescribes nothing: each item is prescribed in the section named beside it, which a change to the
item amends together with this table. `R` is the framework root (§4.1); `B` is a build,
`R/data/<build>`. Mapped to no milestone.

### 9.1 Scripts and commands

| item | the console's use | prescribed |
|---|---|---|
| `R/modules/orchestrator/scripts/init.py` | `poetry run python <script> --name <name> --no-runtime`, plus `--source <absolute root>` and `--template <t>` only when given (with `--source`, the source's one `scaffold/` template when none is given), cwd `R` | Core §4.2, §4.3 |
| `R/modules/orchestrator/scripts/plan.py` | `… --directive <front door> <flag> <name>`, cwd `R`, `<flag>` the one its `--help` declares (`--build`, else `--project`; §4.2); reads the stdout line `Thread: <uuid>` | Core §4.3, §4.5 |
| `R/modules/orchestrator/scripts/check_carry.py` | `… --directive <front door>`, cwd `R`, once per directive with a golden sidecar, before `plan` cuts its branch; output streamed, never parsed; a non-zero exit stops the plan | Core §4.5 |
| `R/modules/orchestrator/scripts/foreman.py` | `… --thread <uuid> <flag> <name>`, `<flag>` as `plan.py`'s, plus each of `--phase1-model`, `--phase1-model-map`, `--model`, `--effort`, `--phase1-effort` only when given | Core §4.3 |
| each script's `--help` | the preflight probe before every run; for `plan.py` and `foreman.py`, its option rows (two-space-indented argparse rows, `_OPTION_ROW`) name the build flag | Core §4.2 |
| `B/scripts/verify_sd<n><x>_<title>.py` | a gate script, run as `<the console's interpreter> scripts/<file>`, cwd `B` | Core §4.6 |
| `poetry install --no-interaction`, `poetry env info -p` | in `B` (`init`'s host install, gate preflight) | Core §4.3, §4.6 |
| `docker compose up -d --build`; containers labelled `com.docker.compose.project`; image `<project>-delta` | in `B` (`run`), and the stacks `gate cleanup` and `reap` find; none for a host-direct satellite build (§4.6) | Core §4.2, §4.6, §4.7 |

### 9.2 Paths under the framework root

| item | the console's use | prescribed |
|---|---|---|
| `R/blueprints/personas/` `FRAMEWORK_ARCHITECT.md`, `ADVERSARIAL_REVIEWER.md`, `INTEGRATION_ENGINEER.md`, `CLAUDE_CODING_AGENT.md` | appended as each built-in role's system prompt, the only personas read from `R`. A satellite's architect and a checkout's own role read the checkout's `PROJECT_<ROLE>.md` (Cycle §4.2), never one in `R`, so no such file is an interface item | Cycle §4.2 |
| `R/.ai/_directives/<stem>.md`, `<stem>.contract.md`, `<stem>.golden.md` | plan input; the anchors and golden-carry graders; the Mode-2 givens (one anchors record per golden); the gap detector's prose, for `R` and for a build holding no directives; a factory build's layout check, every `*.contract.md` at the plan's `Source-Commit` (a contract with no §8.1 takes no part) | Core §4.3, §4.8; Cycle §4.1, §4.5, §4.6; Promote §4.1 |
| the planning engine's routing rule (SD-03a `_compute_scope_map` and `_slice_to_excerpts`), read with the golden's code masked first (`_mask_code`: fenced blocks and inline spans paired within one line, SD-03a §4.3.4.1): a milestone's contract slice is the sections on the golden's `**Global sections:**` line plus those of each `(Covers Contract …)` marker in its bullet; a listed section brings its subsections whole and each ancestor's text up to its first subheading | `anchors.parse_coverage_map` replays it, routing each contract section to the milestones whose slice lists the section, an ancestor or a descendant; it reads a marker on the bullet's opening `**M<n>` line only. §4.9's `routed_text` replays it as the slicer does, a marker on any line of a bullet, for the scope check, and adds each section a `*Carry:*` reference names (next row). The property relied on: the routed set, the sections every slice lists plus every section a `*Carry:*` reference names, holds all of the contract that reaches a milestone, the first through its synthesis prompt and the second through its carried section, so a change to a section outside it alters no plan | Cycle §4.5; Core §4.9 |
| a golden bullet's `*Carry:*` line, `^[ \t]*\*Carry:\*[ \t]*(.+?)[ \t]*$` (the planning engine's `_CARRY_LINE_RE`, SD-03a §4.3.4.7): it routes contract blocks by number into the milestone's carried section; its payload is `;`-separated references, each `§<section> [<group label>] <items>` | the golden grader takes a Tests clause holding one as routed: never unscored, and never pointer-only beside a carried section; §4.9's `routed_text` takes the section at the head of each reference | Cycle §4.6; Core §4.9 |
| `R/.ai/reports/AR_MODE1_PREREVIEW_<build>.md`, `AR_MODE2_BUILDREVIEW_<build>.md`, and their rounds `…_<build>_<round>.md` | a factory build's plan-review and build-review stages; a new review is named `…_r<n>.md` (a satellite build's are in its satellite) | Cycle §4.1, §4.2 |
| `R/.ai/reports/PLAN_WARNINGS_<build>.md` | a factory build's plan-review stage: the architect's warnings disposition, which hands the plan to the reviewer once it is committed (a satellite build's is in its satellite) | Cycle §4.1 |
| `R/.ai/reports/PRECONDITIONS_<build>.md` | a Mode-2 given, once it is committed | Cycle §4.1, §4.2 |
| `R/.ai/reports/anchors/<build>/<stem>.json` | a factory build's Mode-2 given, written by `eval anchors --build`, once it is committed (a satellite build's is in its satellite) | Cycle §4.1, §4.5 |
| `R/.ai/reports/DECLARATIONS_<build>.md`, `R/.ai/DECLARATION_BACKLOG.md` | written by `harvest` for a factory build (a satellite build's are in its satellite) | Cycle §4.3 |
| `R/.env` | the secrets `init` seeds into `B/.env` | Core §4.3 |
| `R/data/` | every build | Core §4.1; Cycle §4.1 |
| `R/hard-assets.toml`: `[[rule]]` with `paths`, `promote` (`carry` `archive` `drop` `exclude`), `source` (`build` `parent`), `publish`, `docs`, `reason`; once `R` is promoted in place, a `[satellite]` table and the satellite profile (Release §4.1) | the hard-asset carry; `promote framework`'s plan and commit, and the table's `name`, which it writes as the root's `pyproject.toml` and compose name, and its `license`, which it writes into the root `pyproject.toml`'s `[project]` table (Release §4.5); `promote publish`, which refuses any remote but the table's `release_remote` (Release §4.4); `promote assets`, which judges a manifest with the table by the profile (Promote §4.3); `deltactl next`'s `published` stage, which reads the table's `published_branch` (Cycle §4.1); guarded by the console's strict readers, not the factory's suite | Promote §4.3, §4.4; Release §4.1, §4.5; Cycle §4.1 |
| `R/pyproject.toml`: `[project].version`, at the commit released | `promote release --tag <tag>` refuses a tag that is not the version less one leading `v`; no file, or no `[project].version`, is not checked; guarded by the console's own reader, not the factory's suite | Release §4.3 |
| `R/promotion-gaps.toml`: `[allow]` | the gap detector's suppressions, for `R` and for a build holding no directives; guarded by the console's strict reader, not the factory's suite | Promote §4.1 |
| `R/modules/*/src/**/*.py`, `R/modules/*/scripts/*.py` | the gap detector's source | Promote §4.1 |
| `R/.ai/milestones/MILESTONE_<n>.md` | `eval anchors` with neither `--build` nor `--milestones-dir`: the root's own milestones, when it holds them | Cycle §4.5 |
| `R/modules/*/tests/**/test_*.py` | the parent side of `promote tests` | Promote §4.6 |
| the carve's parent layout: `modules/{core,orchestrator}`, `docker-compose.yml`, `pyproject.toml`, `poetry.lock`, `.gitignore`, `.env` (`HOST_PROJECT_ROOT`), the `delta` service | `promote build`; `promote framework` in `R` itself, never touching `R/.env` | Promote §4.2, §4.4; Release §4.5 |
| the cited trees `.ai`, `docs`, `blueprints`, `scaffold`, `scripts`, `modules` | `promote refs` | Promote §4.5 |

### 9.3 A build's artifacts

| item | the console's use | prescribed |
|---|---|---|
| `B/.ai/milestones/MILESTONE_<n>.md`, `MILESTONE_PLAN_<stem>.md` | the plan stage; the graders; `promote satellite` and `promote records` copy each `*.md` directly under `B/.ai/milestones/`, as committed, to the satellite's `.ai/reports/builds/<build>/` | Core §4.2.1; Cycle §4.1, §4.5, §4.6; Release §4.2 |
| a milestone's carried section: the line `## Carried from the directive`, which the planning engine appends after synthesis with the directive's own text below it (SD-03a §4.3.4.7); the synthesized part is the text before the first `\n## Carried from the directive\n`, the engine's own split | both graders score the synthesized part as the planner's carry and the carried section apart | Cycle §4.5, §4.6 |
| `B/.ai/foreman_state.json`: `last_processed_milestone`, `operator_review` (`milestone`, `summary`) | the build stage | Cycle §4.1 |
| `B/.claude/<thread uuid>.jsonl`: `event_type` `MILESTONE_START` / `MILESTONE_END`, with `timestamp`, `milestone_index`, `status`, `duration_seconds` | `follow`; a build has started | Core §4.4; Cycle §4.1 |
| `B/.claude/claude_code_events.jsonl`: `user_prompt_submit`, `tool_use`, `tool_result` | `follow` | Core §4.4 |
| `B`'s tracked files (`git ls-files`) minus run state, with their bytes, executable bits and links; `B`'s HEAD; `git status --porcelain --untracked-files=no` in `B` | `promote satellite` carries a satellite build's build-owned paths | Promote §4.2.2; Release §4.2 |
| `B/.ai/reports/GATE_<sd_id>_OPERATOR_PASS.md`: `**Overall Result:** <WORD>` | the gates stage; `FAIL` with no `**Accepted by the Operator:**` line is a span stopped for a fix (§9.5); `promote framework`'s `Gates:` line, every such report in `B/.ai/reports/` | Core §4.2.1, §4.6; Cycle §4.1; Release §4.5 |
| `B/.ai/reports/gate_runs/` (`RUNS.md`, `CLEANUP.md`, the run lock `RUNNING`), `B/data/.gate-archive/` | written by `gate`; `next` reads `RUNS.md`'s `operator` runs through `operator_run_ended` | Core §4.6; Cycle §4.1 |
| `B/.env`: `GOOGLE_API_KEY`, `HOST_PROJECT_ROOT`; `B/docker-compose.yml`: `name:` | gate preflight | Core §4.6 |
| `B/docker-compose.yml` absent | a host-direct build: `init` installs a venv, `run` starts no container | Core §4.2, §4.3 |
| `B/.ai/RETROSPECTIVE.md`: `## Milestone <n> - <title>`, `### Assumptions & Spec Gaps`, `### Future Improvements`, `### Operator Review Requested` | `harvest`; run state the carve leaves out; `promote satellite` and `promote records` copy it, as committed, to the satellite's `.ai/reports/builds/<build>/` | Cycle §4.3; Promote §4.2; Release §4.2 |
| `B/modules/*/tests/**/test_*.py` | the build side of `promote tests` | Promote §4.6 |
| `B/.ai/source_root`: the satellite root, absolute, then `\n`, written by `init.py --source` | a satellite build, whose records live in that root | Core §4.2.1 |
| `B/blueprints/personas/CLAUDE_CODING_AGENT.md` | `session coding --build` appends it, the persona the Foreman appends to the build's coding invocations; a build without it is refused | Cycle §4.2 |
| `B/blueprints/personas/CONSOLE_ARCHITECT.md`, with no `B/.ai/source_root` and no `B/docker-compose.yml` | a console build made before the record: this checkout is its satellite | Core §4.2.1 |

### 9.4 Environment

| item | the console's use | prescribed |
|---|---|---|
| `DELTA_FRAMEWORK_ROOT` | read for `R`; set to `R` for the factory's scripts (`init`, `plan`, `foreman`, and their preflight); set to `B` for a factory gate run, to `R` for a satellite one | Core §4.1, §4.2, §4.6 |
| `HOST_PROJECT_ROOT` | set to `B` for the compose child and a gate run, to the new parent for `promote build`'s compose children, and to `R` for `promote framework`'s; written to `B/.env`; an exported value naming another tree fails preflight | Core §4.2, §4.3, §4.6; Promote §4.2.4 |
| `PYTHONUNBUFFERED=1` | set for a gate run | Core §4.6 |
| `PYENV_VERSION`, `PYENV_DIR` | removed for a gate run | Core §4.6 |
| `DELTA_SHELL_GUARD` | removed for every child; set to `off` for a parent-role session | Core §4.2; Cycle §4.2 |
| `CLAUDECODE`, `CLAUDE_PID`, `CLAUDE_EFFORT`, `CLAUDE_CODE_*` | removed for every child; `CLAUDE_API_KEY`, `CLAUDE_CONFIG_DIR` and the login `CLAUDE_CODE_OAUTH_TOKEN` kept | Core §4.2 |
| `VIRTUAL_ENV`, `POETRY_ACTIVE` | removed for a factory script | Core §4.2 |

### 9.5 Commits

| item | the console's use | prescribed |
|---|---|---|
| trailer `Close-Packet: <build>` on a commit in `R` | a factory build's close-packet stage (a satellite build's is on a commit in its satellite) | Core §4.2.1; Cycle §4.1 |
| trailer `Superseded-By: <new build>`, with `Close-Packet: <build>`, on a commit in `R` | a factory build's cycle has ended (a satellite build's, in its satellite) | Core §4.2.1; Cycle §4.1 |
| trailer `Promoted-Build: <build>` on `promote build`'s carry commit in the new parent, the only commit `promote build` marks | written by `promote build` (`<build>` the source build's directory name); `promote release` finds a framework repository's promotion point by it, as a satellite's, and `deltactl next` a promoted build (`promote framework`'s, in `R`) and whether `R` promotes in place (any such commit on `R`'s first-parent `main`, Cycle §4.1 `promotes_in_place`). The console writes and reads it, on a commit the console makes; no factory item | Promote §4.4; Release §4.3; Cycle §4.1 |
| trailer `Promotion-Commit: <sha>` on a release commit, in `R` or a satellite | written by `promote release`; `deltactl next` finds a promoted build's release by it. The console writes and reads it, on a commit the console makes; no factory item | Release §4.3; Cycle §4.1 |
| trailer `Release-Source: <sha>` on a release commit, and `Docs-Source: <sha>` on a docs release commit, in `R` or a satellite | written by `promote release` (`--docs` writes `Docs-Source` alone); `promote release` reads either on the release tip, and on a published branch's remote-tracking ref, and a branch-only `promote publish` requires `Docs-Source` on every commit the remote lacks. The console writes and reads them, on a commit the console makes; no factory item | Release §4.3, §4.4 |
| trailer `Plan-Source: <sha>` on a promotion commit (`promote satellite`'s, or `promote framework`'s in `R`), and on a release commit | written when every `plan: <stem>` commit of the build records the same `Source-Commit`, moved to each hand-edit's `Source-Commit` that descends from it (Release §4.2); `promote release` publishes the `publish = "plan"` paths at it, refusing one that is not an ancestor of the promotion; `plan`'s scope check takes the newest one reachable from a seed's `Seed-Source` as its base. The console writes and reads it, on a commit the console makes; no factory item | Release §4.2, §4.3, §4.5; Core §4.9 |
| `B` subject `plan: <stem>` (synthesis) and any other `plan: ` subject (a hand-edit) | the plan-review stage; the plan source | Core §4.5; Cycle §4.1; Release §4.2 |
| `B` trailer `Source-Commit: <sha>` on a `plan: <stem>` commit, and on a hand-edit `plan:` commit (written by the architect; the console reads it); `git status --porcelain --untracked-files=all --ignored -- <directive files>` and `git rev-parse HEAD` in the source (a satellite, or `R` for a factory build when `R/.git` exists) | written by `plan` for every build whose directive is in its source: the commit the plan read; `promote satellite`'s `Planned from`. A factory build's value is `R`'s HEAD. On a synthesis commit the console writes and reads it, no factory item; on a factory build's hand-edit the Framework Architect writes it (`FRAMEWORK_ARCHITECT.md`), a factory item | Core §4.5; Release §4.2 |
| `B` trailer `Plan-Thread: <thread>` on a `plan: <stem>` commit | written by `plan`: the last `Thread: <uuid>` line its planner printed; `run` with no `--thread` takes the newest one on `B`'s `HEAD`. The console writes and reads it; no factory item | Core §4.5 |
| `R`'s own record of the three files above (`PLAN_WARNINGS_`, `PRECONDITIONS_`, the anchors records), as `git status` reads them; for a satellite build its satellite's, and its `REVIEW_BRIEF_<build>.md` | the plan-review and givens stages, and the reviewer's session: a record counts once its writer has committed it. With no `.git`, one that exists counts | Cycle §4.1, §4.2 |
| a commit on `B`'s `HEAD` that changes a path outside `B/.ai/`, after the last commit of a `FAIL` gate report in `B/.ai/reports/` (a satellite build's report is in its satellite) | the gates stage: the architect's fix, after which the gate span resumes. The integration role commits the report when it records the `FAIL`; the fix is a commit of its own | Cycle §4.1 |
| `B` subject `chore: initial project scaffold` | `init` leaves the build committed | Core §4.5 |
| `B` subject `seed: carry <n> file(s) for <Stem,…>` with trailers `Seed-Source: <40-hex>` and `Seed-Scope: <Stem>,…` | written by `init --scope`, the one commit that carries the out-of-scope directives' files; `plan`'s scope check finds the build's seed by it. The console writes and reads it; no factory item | Core §4.9 |
