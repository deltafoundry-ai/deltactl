# Strategic Directive: DeltaConsoleCycle

**DeltaConsoleCycle** — the operator's **process surface** in the `deltactl` operator CLI: `next` ($0,
read-only), `session`, `harvest` ($0) and `eval anchors` ($0). This is the FOURTH and last
directive in the Core → Promote → Release → Cycle chain. Its three top-level subcommands live in its
command module `delta_console/commands/cycle.py`, and `eval anchors` in its second,
`delta_console/commands/eval.py`, each found by Core's registry; it reuses Core's build-record
readers and sets Core's `NEXT_REPORT` hook. Built after the other three, on the same repo. No directive consumes it: it reads
what the others write, so a change to how a build's cycle is read reaches this directive alone.

A build passes between the Operator and the factory's roles, and every stage leaves an artifact on
disk. `eval anchors` measures, before a build runs, whether its plan's milestones carried the
directive's prescriptions and golden values, and writes the record a build review requires. `next` reads the stage from those artifacts and names the step that comes next, with its
owner and command. `session` starts a role's Claude session only on that role's step, with the step
as its prompt. `harvest` turns a build's retrospective declarations into a report and backlog rows,
in the repository whose directives the build was planned from.

The prescription lives in the sidecars, which the synthesis engine derives from this file's path:

- **`DeltaConsoleCycle.contract.md`** — the source of truth (signatures, constants, dataclass
  fields, argv, algorithms, `@produces` surfaces).
- **`DeltaConsoleCycle.golden.md`** — the milestone structure (five milestones: the prescription
  carry `eval anchors`, the golden value carry `eval anchors --golden`, then the build cycle
  `next`, the role sessions `session` and the retrospective harvest `harvest`).
- **`DeltaConsoleCycle.architect.md`** — history and rationale; no code reads it.

The five milestones author `delta_console/anchors.py`, `delta_console/golden_carry.py`,
`delta_console/commands/eval.py`, `delta_console/cycle.py`, `delta_console/roles.py`,
`delta_console/harvest.py` and their handlers in `delta_console/commands/cycle.py` (contract §8.1
lists every file the directive owns, §8.2 every name it consumes):

- **M1:** `eval anchors --directive <stem> [--build <build>]` scores whether each tagged
  prescription's values reached the milestone the golden routes it to, and under `--build` writes
  the anchors record the build review requires. It never bills.
- **M2:** `eval anchors --golden` scores whether each milestone kept the values its own golden
  bullet names, and whether its Tests clause reached the milestone's test list.

- **M3:** `next [--build <build>]` prints a build's eight stages, each with its evidence, and the
  next step's owner, action and command, for a factory build and for a satellite build (whose
  records live in its satellite). `plan` and `run` end with its report, through Core's hook.
- **M4:** `session <role>` appends the role's persona, runs in the role's directory with its own
  environment, and starts for a build's stage (`--plan`, `--build`) only when the step is that
  role's; the architect of a satellite runs in the satellite with its `PROJECT_ARCHITECT.md`.
- **M5:** `harvest --build <build>` writes `DECLARATIONS_<build>.md` and appends new rows to
  `DECLARATION_BACKLOG.md` in the records root, never the build.
