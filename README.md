# deltactl

`deltactl` is the operator console for [Directive Loop](https://github.com/deltafoundry-ai/directive-loop),
a framework that writes milestone specs from directives, has AI agents build each milestone, and
feeds what each build finds back into the directives.

The framework does its work through scripts in its own checkout. `deltactl` runs those scripts for
you, and reads what a build leaves behind to tell you where the build stands, what step comes next
and who takes it. It covers a build from start to finish: create it, plan it, run the coding
agent, check it, and promote the result.

It runs directly on your machine, not in a container. It needs a Directive Loop checkout to
work on, and it uses none of the framework's Python code: it runs the scripts of whichever
checkout you point it at.

## Requirements

- **Python 3.11 or later**, for `deltactl` itself. Its only runtime dependency is
  [Rich](https://github.com/Textualize/rich).
- **A Directive Loop checkout, set up as step 1 of its
  [Quickstart](https://github.com/deltafoundry-ai/directive-loop/blob/HEAD/docs/quickstart.md)
  describes.** That means `poetry install` in
  the checkout, Docker with Docker Compose, and the framework's `.env`. `deltactl` runs the
  framework's scripts with `poetry run` inside that checkout, so they use the checkout's own Poetry
  environment, not the one `deltactl` is installed in.
- **On your `PATH`:** `poetry`, `git` and `docker`, plus the Claude Code command-line tool
  (`claude`), signed in. A project build with no `docker-compose.yml` runs without `docker`. `deltactl session` starts `claude` directly. `deltactl plan` and
  `deltactl run` reach the models through the framework, using the Google API key and the Claude
  Code sign-in the framework's README asks for.

## Install

```bash
git clone https://github.com/deltafoundry-ai/deltactl.git
cd deltactl
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/deltactl --help
```

This installs one command, `deltactl`, in the clone's `.venv`. Activate the venv, or call
`.venv/bin/deltactl` by its path. Because the install is editable, a `git pull` takes effect
without reinstalling.

[deltatui](https://github.com/deltafoundry-ai/deltatui) is a separate, read-only terminal viewer
for a build's progress. It has its own install and doesn't need `deltactl`.

## Point it at the framework

Most commands work on a Directive Loop checkout, the **framework root**. Name it with
`--framework-root`, or set it once in your shell:

```bash
export DELTA_FRAMEWORK_ROOT=~/directive-loop
```

`--framework-root` wins over the variable. With neither set, a command that needs a framework root
stops with exit code 2 rather than guess. The flag goes before the command or after its last
subcommand: `deltactl gate status --framework-root ~/directive-loop` works, and
`deltactl gate --framework-root ~/directive-loop status` doesn't.

Builds live under the framework root's `data/` directory. `deltactl` runs the framework's scripts
from the framework root, with that checkout's own Poetry environment. It removes `VIRTUAL_ENV` and
`POETRY_ACTIVE` first, so an activated venv, `deltactl`'s own included, never leaks into it.

`deltactl --help` ends with a `context:` block. Check it whenever you're unsure what a command will
act on:

```
context:
  console: /home/you/deltactl (git 1a2b3c4)
  framework root: /home/you/directive-loop (from $DELTA_FRAMEWORK_ROOT)
  target project: my-app (thread: <id>)  [session: .delta/session.json]
```

The target project is the last build `deltactl plan` recorded in `.delta/session.json`, **in your
current directory**, so it changes when you `cd`.

## A first build

Write a directive first. The framework's
[scripts walkthrough](https://github.com/deltafoundry-ai/directive-loop/blob/HEAD/docs/scripts.md)
says what one needs and gives a small example. Save it as `.ai/_directives/my-directive.md` in the
framework root and commit it there: `deltactl plan` records the commit a plan was made from, so it
refuses a directive that isn't committed. The path the walkthrough uses, `data/my-directive.md`, won't
do, since the framework's Git repository ignores `data/`.

```bash
deltactl init my-app
deltactl plan --build my-app --directive .ai/_directives/my-directive.md
deltactl run --build my-app --model <model> --effort <level>
deltactl next --build my-app
```

- **`init`** creates the build, a new Git repository at `data/my-app`. It gives the build its own
  `.env` and installs its environment, so the build is ready to plan.
- **`plan`** has the framework's planner turn each directive into milestone specs. It does the work
  on a `delta/…` branch in the build, with one commit per directive. It also saves the build's name
  to `.delta/session.json`, so `run` and `next` can leave out `--build`, and records the plan's
  thread on that commit, so `run --build my-app` works from any directory.
  A relative directive path resolves against the framework root, not your current directory. For a
  build made from your own repository, it resolves against that repository, and a bare name
  (`--directive SD_01_Web`) is found in its `.ai/_directives/`. A directive that doesn't exist, or
  isn't committed, is refused before anything is written. Pass several directives after one
  `--directive` to plan them in order.
- **`run`** starts the build's container, if it has one, then the framework's Foreman. The Foreman
  has the coding agent implement each milestone and then write its retrospective. Watch it from
  another terminal with `deltactl follow my-app`.
- **`next`** reads what the build has left behind and tells you where it stands: which stage is
  done, which step comes next, who takes it, and the command to run.

`plan` and `run` call models, and they bill; the commands table below marks which ones do. When
the build is done, `deltactl finish --build my-app` merges its branch into `main`, and
`deltactl abort --build my-app` sets it aside instead.

### Choosing the model and effort

The Foreman runs each milestone in two phases: Phase 1 implements it, and Phase 2 writes its
retrospective. `run` sets the model and the effort for both phases, and Phase 1 can be given its
own:

| | both phases | Phase 1 only |
|---|---|---|
| model | `--model` | `--phase1-model`, or `--phase1-model-map <file>` (a JSON file mapping milestone numbers to models) |
| effort | `--effort` | `--phase1-effort` |

Effort levels are `low`, `medium`, `high`, `xhigh` and `max`. A flag you leave out falls back to
the defaults in the framework's `workflow.yaml`. If that file sets no effort, the Claude CLI picks
one, and its default differs by model, so pass `--model` and `--effort` explicitly. The Foreman
logs the model and effort it used when it starts and at each milestone.

```bash
deltactl run --build my-app --model <model> --effort high --phase1-effort medium
```

This runs Phase 1 at `medium` effort and Phase 2 at `high`.

## Roles: `deltactl session`

Directive Loop gives each role its instructions as a persona file in `blueprints/personas/`.
`deltactl session <role>` starts an interactive Claude Code session with that role's persona added
to its system prompt, in the directory the role works in:

| role | what it does | where it starts |
|---|---|---|
| `architect` | The Framework Architect: maintains the directives, amends them, and closes a build | in the framework root |
| `reviewer` | The Adversarial Reviewer: reviews a build's plan (`--plan <build>`) or the finished build (`--build <build>`) | in the framework root; for a project's build it can also read the project and write its `.ai/reports/` without asking |
| `integration` | The Integration Engineer: runs a build's gates | in the build; `--build` is required |
| `coding` | The coding agent, with the persona the Foreman gives it | in the build with `--build <build>`; in the framework root without it |

```bash
deltactl session reviewer --plan my-app       # review my-app's plan
deltactl session reviewer --build my-app      # review the finished build
deltactl session integration --build my-app   # run my-app's gates
```

With a build named, an `architect` or `integration` session starts on that build's next step, the one
`deltactl next` shows, and is refused when the step is another role's. A `reviewer` session starts on
the review you name, and is refused while something that review needs is missing or not committed. A `coding` session
starts with no step. `--ad-hoc` starts `integration` without a step.
`--model` chooses the model.

A Claude Code session started in the framework root without `deltactl session` has no role. The
framework's `CLAUDE.md` gives shared facts only.

**Your own repository's roles.** A repository built through the framework from its own directives
(`deltactl init <build> --source <checkout>`; the commands call it a satellite) keeps its own
personas. `deltactl session architect --project <checkout>` starts the checkout's
`PROJECT_ARCHITECT.md` in that checkout. Any other role name, with `--project <checkout>`, starts
the checkout's `PROJECT_<ROLE>.md`. For a build made from a satellite, `deltactl session architect
--build <build>` starts the satellite's architect, not the framework's.

## Commands

**Cost** says which commands bill. `plan`, `run` and `session` start model calls and don't ask
first: running them is the decision. Every other command makes no model calls, except a gate step
the operator runs (`gate`, below).

**The build**

| Command | Cost | What it does |
|---|---|---|
| `deltactl init <name> [--template <t>] [--source <checkout> [--scope <Stem>[,<Stem>…]]]` | $0 | Create a build under `data/` and install its environment (the framework's `init.py`). `--source` builds a satellite from its checkout; `--scope` rebuilds only the named directives and carries every other directive's files from the checkout unchanged |
| `deltactl plan --directive <path or name>… --build <name>` | billable | The framework's planner writes milestone specs from the directives (`plan.py`), one commit per directive on the build's `delta/…` branch, and saves the thread |
| `deltactl run --build <name> [--model <m>] [--effort <e>] [--phase1-model <m>] [--phase1-effort <e>]` | billable | Run the Foreman over the build's milestones (`foreman.py`) |
| `deltactl next [--build <name>] [--copy \| --command]` | $0 | Read-only: each stage of the build, read from what it has written, and the next step with its owner and command. `--copy` also puts the command on the clipboard, and `--command` prints it alone; neither runs it |
| `deltactl follow <build>` | $0 | Follow a running build: a summary per milestone, from its event log |
| `deltactl harvest --build <name>` | $0 | Collect the declarations from the build's retrospective into a report, and add them to the declaration backlog of the repository the build was planned from |
| `deltactl session <role> [--project <checkout>] [--plan <build> \| --build <build>] [--ad-hoc] [--model <m>]` | billable | An interactive Claude Code session in a role (see Roles) |
| `deltactl gate <run\|status\|preflight\|cleanup> --build <name>` | $0 | `run` runs the build's gate scripts (`scripts/verify_*.py`) and records each run in `.ai/reports/gate_runs/RUNS.md`. Ctrl-C stops it, and a second Ctrl-C kills a script that ignores the first. `status` shows each script's last run, `preflight` checks that the host is ready, and `cleanup` removes what gate runs left on it. A step marked for the operator runs only with `DELTA_GATE_OPERATOR=1` set, and can bill. After such a run of your own repository's build, `deltactl next` names the architect's session that records your results |
| `deltactl reap [--yes]` | $0 | List leftover framework Docker stacks; `--yes` removes them. The framework root's own stack, any build's stack under `data/`, and any stack with a running container are kept |
| `deltactl abort --build <name>` | $0 | From the build's `delta/…` branch: commit any work in progress there and return the build to `main`, keeping the branch. Refused on any other branch |
| `deltactl finish --build <name>` | $0 | From the build's `delta/…` branch: merge it into `main`. Refused on any other branch |

**Eval: did the plan carry its directives?**

| Command | Cost | What it does |
|---|---|---|
| `deltactl eval anchors --directive <stem> [--build <name>]` | $0 | Whether each tagged requirement's values reached the milestone the golden routes it to. `--build` writes the record a build review needs |
| `deltactl eval anchors --directive <stem> --golden` | $0 | Whether each golden bullet's backticked values reached its milestone, and its tests against the milestone's test list |

**Promote: make a finished build the next version of its repository, and release it**

| Command | Cost | What it does |
|---|---|---|
| `deltactl promote gaps` | $0 | Find behaviour in the framework root's code, or a build's with `--build`, that no directive accounts for. A tree with no `modules/`, a satellite, is scanned by its top-level packages, against its own directives and `promotion-gaps.toml` |
| `deltactl promote check` | $0 | The same scan as a gate: fails on any gap not yet answered |
| `deltactl promote assets [--from <build>]` | $0 | A gate: classify every tracked file against `hard-assets.toml`; exits 2 on findings |
| `deltactl promote refs` | $0 | Report dangling citations and wikilinks in the tracked Markdown |
| `deltactl promote tests --build <build>` | $0 | Report-only: tests the build redefines under the same name with a different body |
| `deltactl promote build --from <build> --to <path>` | $0 | Turn a finished framework build into a new framework checkout at `<path>`, then carry over the current root's assets. Runs in steps: `--dry-run`, `--stop-after`, `--resume-from` |
| `deltactl promote framework --build <build>` | $0 | The same, in place: promote a finished framework build into the framework repository as one commit; `--dry-run`, `-y`, `--stop-after`, `--resume-from` |
| `deltactl promote satellite --build <build>` | $0 | Promote a finished satellite build into its repository as one commit, with the build's milestones and retrospective under `.ai/reports/builds/<build>/`, after listing the files it deletes or replaces; `--dry-run`, `-y` |
| `deltactl promote records --build <build>` | $0 | Commit a closed build's milestones and retrospective alone, under `.ai/reports/builds/<build>/`: for a build that is never promoted, or one promoted before promotion carried them; `--dry-run` |
| `deltactl promote release --tag <tag>` | $0 | Release a promoted tree's published paths on its release branch (`release` by default), with an annotated tag. It lists the README's references to unpublished paths, unreleased tags and the home directory. `--docs` in place of `--tag` releases only the paths the manifest marks `docs = true`, with no tag. It never pushes |
| `deltactl promote publish --remote <name> [--tag <tag>]` | $0 | Push exactly the release branch, and with `--tag` that tag, to a named remote, atomically and never forced. When the manifest sets `release_remote`, any other remote is refused. So is a remote that pushes to a different address from the one it fetches from. `--dry-run` reads the remote and pushes nothing |

## Layout

```
delta_console/
  cli.py              # main(argv), the command registry, errors, the framework root
  commands/           # each command group's parsers and handlers: core, cycle, eval, promote, release
  framework.py        # the one place the framework's scripts are run
  workflows.py        # init, plan, run
  session.py          # .delta/session.json
  gitflow.py          # the build's delta/… branch: scaffold commit, abort, finish
  follow.py           # follow
  cycle.py            # next, and the step check for session
  roles.py            # session: personas, working directory, environment
  harvest.py          # harvest
  gate.py             # gate
  reap.py             # reap
  scope.py, seed.py   # scoped builds: plan's scope check, and the files init --scope carries
  build_records.py    # readers of a build's records
  layout.py           # which directive owns each file, and imports that cross a boundary
  anchors.py          # eval anchors
  golden_carry.py     # eval anchors --golden
  promotion.py        # promote gaps, promote check
  assets.py           # promote assets
  references.py       # promote refs
  same_name_tests.py  # promote tests
  promote_build.py    # promote build: its steps
  steps.py            # the resumable step runner promote build and promote framework use
  inplace.py          # promote framework
  satellite.py        # promote satellite, records, release, publish
tests/                # mostly one test module per source module
.ai/_directives/      # the directives deltactl is built from: Core, Promote, Release and Cycle
```

Directive Loop builds `deltactl` from its own directives in `.ai/_directives/`: each one has an
overview `.md`, a `.contract.md` and a `.golden.md`.

## Development

```bash
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
```

Run the suite from the repository root. The tests never call the Claude CLI, a Git remote or the
framework's Poetry environment, so they cost nothing and need no framework root.

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
