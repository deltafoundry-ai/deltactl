# delta-console

`deltactl` — a clean, host-direct operator CLI for Directive Loop. It plans each build from
the directives, runs the agents, and checks and promotes the result.

This is the **ambitious out-of-domain target** of the factory's profile ladder:
a real application built **entirely from directives** by the factory — the same init → plan →
foreman path the `todo-cli` onboarding demo proved, at larger scale. The functionality was curated
from a reference implementation; nothing was hand-ported except this scaffolding.

## Quick start

Two settings, and they move independently — that is the whole thing worth remembering.

```console
$ source ~/projects/delta-console/.venv/bin/activate   # the instrument
$ export DELTA_FRAMEWORK_ROOT=~/projects/phoenix-factory   # the subject
$ deltactl --help
```

`deltactl --help` ends with a `context:` block — check it whenever you are unsure what a command
would act on:

```
context:
  console:        /Users/<you>/projects/delta-console (git <short sha>)
  framework root: /Users/<you>/projects/phoenix-factory  (from $DELTA_FRAMEWORK_ROOT)
  target project: <build> (<thread uuid>)  [session: .delta/session.json]
```

The target comes from `.delta/session.json` **in your current directory** (written by
`deltactl plan`), so it changes with `cd`.

**The checkout is generation-independent.** This repo lives at `~/projects/delta-console` —
a sibling of the generation roots (`de-41`, `de-42`, …), not inside any one of them. A
promotion to a new parent does not move it, and no generation root owns it. Its virtualenv
lives beside it, at `~/projects/delta-console/.venv` (git-ignored). One-time setup:

```console
$ cd ~/projects/delta-console
$ python3 -m venv .venv                              # Python 3.11
$ .venv/bin/pip install -e '.[dev]'
$ .venv/bin/pip install -e ~/projects/delta-tui      # optional companion viewer
```

(Quote the brackets — zsh globs `[dev]`. An unquoted `~` is expanded; a quoted one is not.)

You can also skip activation and call `~/projects/delta-console/.venv/bin/deltactl` directly.

**The virtualenv holds the console, not the factory.** `.venv` contains only the editable
`deltactl` / `delta-tui` installs plus `rich` / `textual` and the dev test tools (pytest); no factory Python is in it,
and none is importable from it. It **does not advance with the generation**: the editable
installs resolve to `~/projects/delta-console`, so edits take effect without a reinstall, and
after promoting to a new parent you keep sourcing the same venv. (Before 2026-09-28 the venv
lived at `de-42/.venv-operator`, which tied every later generation to a folder inside de-42.
It is retired along with de-42.)

**`DELTA_FRAMEWORK_ROOT` selects which parent generation you are driving.** Engine code,
`.ai/_directives/`, `blueprints/` (the LSE persona and `workflow.yaml`), `.env` and `data/`
are all read from there. The console shells `poetry run python $ROOT/modules/...` with
`cwd=$ROOT` and strips `VIRTUAL_ENV` / `POETRY_ACTIVE` first, so the factory runs in **its
own** poetry env — the root needs a `poetry install`, and the active operator venv cannot
leak into it.

So a generational promotion changes exactly one line: the export. Get it wrong and you get
the new parent's directives running on the old parent's engine, which looks like a normal
build and proves nothing.

Precedence is `--framework-root` > `$DELTA_FRAMEWORK_ROOT`; with neither set, a command that
reads a framework exits 2 rather than guessing (`promote release` and `promote publish` read
none). The flag is accepted before the command or after its last subcommand,
never between a group and its leaf (`deltactl gate status --framework-root X`, not `deltactl gate
--framework-root X status`).

A build, end to end:

```console
$ deltactl init cde-43-1
$ deltactl plan --build cde-43-1 \
    --directive .ai/_directives/SD_01_Foundation_and_Intelligence.md \
                .ai/_directives/SD_02_Bootstrap_Runtime.md \
                .ai/_directives/SD_03a_Planning_Engine.md \
                .ai/_directives/SD_03b_Execution_Engine.md
$ deltactl run --build cde-43-1 --model claude-opus-5-5 --effort high
```

Directive paths are passed through verbatim to a subprocess running in `$DELTA_FRAMEWORK_ROOT`,
so relative paths resolve against the framework root, not your shell's cwd. Your cwd affects
`.delta/session.json` (the last-project cache), any relative path you pass (`--out`,
`--retrospective`, `--milestones-dir`, …) and the default `--repo` of `promote
satellite|release|publish` (the git top level of the cwd).

The foreman runs each milestone in two phases — Phase 1 implements, Phase 2 writes the
retrospective — and two knobs are routed the same way:

| | run-wide (Phase 2 always; Phase 1 unless overridden) | Phase 1 only |
|---|---|---|
| model | `--model` (default `workflow.yaml` `defaults.claude_model`) | `--phase1-model`, `--phase1-model-map` |
| effort | `--effort` (default `defaults.claude_effort`; **unset passes no `--effort`**, the CLI's own default) | `--phase1-effort` |

Effort levels are the Claude CLI's: `low`, `medium`, `high`, `xhigh`, `max`. **Pass `--model`
and `--effort` explicitly** — the CLI's default effort is per-model and moved from `high`
(Opus 5) to `medium` (Opus 5.5), which is invisible unless you name it. Every run records what
it used: the foreman's startup line, each `MILESTONE N Phase 1 model=… effort=…` dispatch line,
and the `MILESTONE_START` event (`model`, `phase1_model`, `effort`, `phase1_effort`).

```console
$ deltactl run --build cde-42-6 --model claude-opus-5-5 --effort high                        # one level, both phases
$ deltactl run --build cde-42-6 --model claude-opus-5-5 --effort high --phase1-effort medium  # fast implement, deep retrospective
```

To see the effort a past run actually used, read it off the session transcripts:

```console
$ grep -ho '"effort":"[^"]*"' ~/.claude/projects/-Users-<you>-projects-de-42-data-cde-42-5/*.jsonl | sort | uniq -c
```

### Roles: `deltactl session`

The framework's root `CLAUDE.md` is a general project file that every Claude session reads, and it
assigns **no role**. Each role gets its persona explicitly, as an appended system prompt from
`blueprints/personas/`. The Foreman does this for the coding agent on every phase, and you do it for
yourself:

```console
$ deltactl session architect                   # Framework Architect — close packets, amendments
$ deltactl session reviewer --plan <build>     # Adversarial Reviewer — Mode 1 (--build <build>: Mode 2)
$ deltactl session integration --build <build>  # Integration Engineer — the §7.2 gates, in the build
```

The parent roles (`architect`, `reviewer`) start at the framework root;
`integration` starts inside a build and needs `--build`; `coding` starts inside the build with
`--build`, otherwise at the framework root. Any other role name is a
checkout's own role: `deltactl session <role> --project <checkout>` starts the checkout's
`blueprints/personas/PROJECT_<ROLE>.md` in it, with the shell guard on and no stage prompt. A session started on a
build's step (`architect` or `integration`) is refused when `deltactl next` names someone else for it; `--ad-hoc` starts `integration` without
that guard (with `--build`, `architect --ad-hoc` is refused: `--ad-hoc` starts no stage, and a bare
`architect` has no step to check).

A satellite (this console, or another repository built through the factory with `init.py
--source`) has its own architect, the **Project Architect**, persona `PROJECT_ARCHITECT.md` in the
satellite. `deltactl session architect --build <build>` starts the architect of the repository the
build came from: the Framework Architect for a factory build, and for a satellite build the Project
Architect in the root the build recorded in `.ai/source_root`, refused when the build's next step
is someone else's. `deltactl session architect --project <satellite root>` starts a satellite's
Project Architect between builds.

A plain `claude` in the framework root has no role and acts as a general assistant.

### Re-running one milestone at a chosen effort

The worked example: cde-42-5 (Opus 5.5 at its default, `medium`) shipped M13 splitting section
lists on `,` while every golden writes `+`. Did effort cause that? Re-run **the same M13 spec**
at `medium` and at `high` and compare. Each arm is a **sandbox target** — a clone of the build
at the commit before the milestone, with only that milestone pending and its own container — so
the real foreman runs both phases with its real prompts and writes a retrospective:

```console
$ cd $DELTA_FRAMEWORK_ROOT/data
$ git clone -q cde-42-5 cde-42-5-m13-high && cd cde-42-5-m13-high
$ git checkout -q -B sandbox $(git log --format=%h --grep '^feat: MILESTONE_12 ' -1)   # the commit BEFORE M13

$ rm .ai/milestones/MILESTONE_{14..25}.md                                              # only M13 pending
$ printf '{\n  "last_processed_milestone": 12\n}\n' > .ai/foreman_state.json

$ sed -i '' '1s/.*/name: "cde-42-5-m13-high"/' docker-compose.yml                       # its own container
$ sed "s#^HOST_PROJECT_ROOT=.*#HOST_PROJECT_ROOT=$PWD#" ../cde-42-5/.env > .env
$ git add -A && git commit -qm "sandbox: M13 at high effort"
$ docker compose up -d --build
$ docker compose exec -T delta pytest /app/modules --timeout=20 -q < /dev/null           # green before the run

$ deltactl run --build cde-42-5-m13-high --thread $(uuidgen | tr A-Z a-z) \
    --model claude-opus-5-5 --effort high
```

Repeat with `-medium` / `--effort medium` for the other arm (arms can run concurrently — each
has its own container). Then compare, per arm: whether the new code does the thing the original
got wrong (here: slice the shipped SD-03a golden without raising), tests added in the
`feat: MILESTONE_13` commit, the declarations and any operator-review request in
`.ai/RETROSPECTIVE.md`, and `duration_seconds` on the `MILESTONE_END` event in
`.claude/<thread>.jsonl`. One roll per arm is a weak signal — if the arms differ on the
behaviour that matters, roll each again before acting on it.

Clean up with `docker compose down` in the sandbox, then remove its directory.

## Commands

Three tables, from the four directives the console is built from
(`.ai/_directives/DeltaConsole{Core,Promote,Release,Cycle}`): Promote and Release share
`promote`, and Cycle's `next`, `harvest` and `session` sit in the Core table, its `eval anchors` in
a table of its own. The **Cost** column names what bills: `plan`, `run` and `session` start model
calls and do not prompt, since running them is the decision. Every other command is `$0`, except
that a gate's Operator rows can bill (`deltactl gate`, below).

**Core — the build loop.**

| Command | Cost | What it does |
|---|---|---|
| `deltactl init <name> [--template <t>] [--source <root> [--scope <Stem>[,<Stem>…]]]` | **$0** | Bootstrap a target (shells the factory `init.py`); `--source` builds a satellite from its checkout, and `--scope` rebuilds only the named directives, carrying every other directive's files byte for byte |
| `deltactl plan --directive <p>… --build <n>` | billable | LSE synthesis → milestones (shells `plan.py`); captures the thread |
| `deltactl run --build <n> [--model <m>] [--effort <e>] [--phase1-model <m>] [--phase1-effort <e>]` | billable | Foreman two-phase build (shells `foreman.py`) |
| `deltactl next [--build <n>]` | **$0** | Read-only: each stage of a build's cycle, read from its artifacts, and the next step with its owner and command |
| `deltactl harvest --build <n>` | **$0** | Retrospective declarations → a report and the declaration backlog of the repository the build was planned from (the framework's, or a satellite's) |
| `deltactl session <architect\|reviewer\|integration\|coding\|role> [--project <path>] [--plan <b>\|--build <b>] [--ad-hoc] [--model <m>]` | billable | Interactive Claude session in a framework role, or a checkout's own role (`--project <checkout>`) — the role's persona as an appended system prompt, with `next`'s step as its prompt |
| `deltactl gate <run\|status\|preflight\|cleanup> --build <n>` | **$0** | The §7.2 gate scripts (`scripts/verify_*.py`), each run recorded in `.ai/reports/gate_runs/RUNS.md`; Operator rows are run by the gate scripts themselves, only under `DELTA_GATE_OPERATOR=1`, which the console passes through; those rows can bill |
| `deltactl reap [--yes]` | **$0** | Report orphaned framework Docker stacks; `--yes` removes them. The framework root's own stack, a build's stack under its `data/`, and any stack with a running container are kept |
| `deltactl follow <build>` | **$0** | Tail a live build — per-milestone rollup off the event log |
| `deltactl abort --build <n>` | **$0** | From the build's delta branch: pin any WIP there, return the target to `main` (the branch is kept). A failed pin stops it on the branch. Refused on any other branch |
| `deltactl finish --build <n>` | **$0** | From the build's delta branch: merge it into `main`. Refused on any other branch |

**Eval — did the plan carry its directives?**

| Command | Cost | What it does |
|---|---|---|
| `deltactl eval anchors --directive <stem> [--build <n>]` | **$0** | Value-anchored prescription carry: whether each tagged prescription's values reached the milestone the golden routes it to. `--build` writes the anchors record a build review requires |
| `deltactl eval anchors --directive <stem> --golden` | **$0** | Golden value carry: the backticked values of each golden bullet that reached its own milestone, and its Tests clause against the milestone's test list |

**Promote — is this build fit to become the next parent?**

| Command | Cost | What it does |
|---|---|---|
| `deltactl promote gaps` | **$0** | Promotion-gap detector — parent behaviour with no directive trace; a tree with no `modules/` (`--framework-root <satellite>`) is scanned as its top-level packages, against its own directives and `promotion-gaps.toml` |
| `deltactl promote check` | **$0** | The same scan as a gate: fails on any unadjudicated gap |
| `deltactl promote assets [--from <build>]` | **$0** | A gate: classify every tracked parent file against `hard-assets.toml`; exit 2 on findings |
| `deltactl promote refs` | **$0** | Report dangling citations and memory wikilinks in the tracked Markdown |
| `deltactl promote tests --build <build>` | **$0** | Report-only: parent tests the build redefines under the same name with a different body |
| `deltactl promote build --from <build> --to <path>` | **$0** | Carve a completed build into the next parent, then carry the current root's assets — 22 steps, `--dry-run` / `--stop-after` / `--resume-from` |
| `deltactl promote satellite --build <build>` | **$0** | Promote a closed satellite build into its repository: one commit, after a triage list of the files it deletes or replaces; `--dry-run` / `-y` |
| `deltactl promote framework --build <build>` | **$0** | Promote a closed factory build into its own framework repository, in place: the satellite's carry with `promote build`'s carve, namespace check and wire, then one commit; `--dry-run` / `-y` / `--stop-after` / `--resume-from` |
| `deltactl promote release --tag <tag>` | **$0** | Release a promoted tree's published paths on the release branch, with an annotated tag; lists the README's references to unpublished paths, unreleased tags and the home directory; never pushes |
| `deltactl promote publish --tag <tag> --remote <name>` | **$0** | Push exactly the release branch and that tag to a named remote, atomically and never forced; `--dry-run` reads the remote and pushes nothing |

Every command that reads a framework takes `--framework-root`, before the command or after
its last subcommand, falling back to `$DELTA_FRAMEWORK_ROOT`.

The console imports **zero factory Python** — it reaches the factory by shelling its scripts
through `poetry`, located at `$DELTA_FRAMEWORK_ROOT`. Runtime deps: `rich` + the standard library.

## Layout

```
delta_console/
  cli.py            # shell: main(argv), the command registry, error boundary, framework-root resolution
  commands/         # each directive's parsers and handlers: core, cycle, eval, promote, release
  layout.py         # which directive owns each file; imports that cross a boundary
  session.py        # operator context (.delta/session.json)
  framework.py      # the single shell-into-the-factory seam
  workflows.py      # init / plan / run
  scope.py          # a scoped build's minimal scope and its check    (plan)
  seed.py           # a scoped build's carried files and .ai/carried  (init --scope, gate)
  gitflow.py        # target branch discipline (scaffold commit, abort, finish)
  follow.py         # live build tail — event-log rollup per milestone
  gate.py           # §7.2 gate runs and their records                (gate)
  reap.py           # orphaned framework stacks                      (reap)
  cycle.py          # a build's cycle stage and next step            (next, session's guard)
  roles.py          # role sessions: personas, routing, environment   (session)
  harvest.py        # retrospective declarations → report, backlog   (harvest)
  anchors.py        # value-anchored prescription carry, its record  (eval anchors)
  golden_carry.py   # golden value carry                             (eval anchors --golden)
  build_records.py  # pure readers of a target build's records

  promotion.py      # promotion-gap detector                         (promote gaps / check)
  assets.py         # tracked files against hard-assets.toml         (promote assets)
  references.py     # dangling citations and wikilinks               (promote refs)
  promote_build.py  # the epoch-framework carve payload              (promote build)
  steps.py          # phased resumable step runner, grader-agnostic  (promote build)
  same_name_tests.py # same-named tests with differing bodies        (promote tests)
  satellite.py      # a satellite's promotion, release and publish   (promote satellite / release / publish)
  inplace.py        # a framework repository's in-place promotion    (promote framework)
tests/            # mostly one module per source module; test_parent_only.py is this repository's
.ai/_directives/DeltaConsole{Core,Promote,Release,Cycle}.{md,contract.md,golden.md}
.ai/AGILE_LEAF_LEDGER.md   # changes made outside a rebuild, each with its amendment, until a rebuild discharges it
```

## Development

```console
$ .venv/bin/python -m pytest tests/
```

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
