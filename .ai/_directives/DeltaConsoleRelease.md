# Strategic Directive: DeltaConsoleRelease

**DeltaConsoleRelease** — a satellite's **promotion, release and publication** in the `deltactl`
operator CLI: `promote satellite`, `promote records`, `promote release` and `promote publish` ($0), and a framework
repository's in-place promotion, `promote framework` ($0). This is the THIRD
directive in the Core → Promote → Release → Cycle chain; its own command module,
`delta_console/commands/release.py`, adds its five subcommands to the `promote` group through
DeltaConsoleCore's command registry, and it reuses Promote's manifest rule checks and run-state
test, each name listed in its contract's §8.2. Built after Core/Promote, on the same
repo.

A satellite (the console, todo-cli, deltatui) keeps one path and one history. Its closed build's
code replaces the repository's in one promotion commit, and a release is a commit on a second
branch holding only the published paths. Only that branch and its tags are ever pushed, and only
by the Operator.

The prescription lives in the sidecars, which the synthesis engine derives from this file's path:

- **`DeltaConsoleRelease.contract.md`** — the source of truth (signatures, constants, dataclass
  fields, argv, algorithms, `@produces` surfaces).
- **`DeltaConsoleRelease.golden.md`** — the milestone structure (four milestones: the satellite
  manifest and `promote satellite`, then `promote release` and its claims list, then `promote
  publish`, then `promote framework`).
- **`DeltaConsoleRelease.architect.md`** — history and rationale; no code reads it.

The four milestones author `delta_console/satellite.py`, `delta_console/inplace.py` and their
handlers in `delta_console/commands/release.py`:

- **M1:** `promote satellite --build <b>` makes one commit on the satellite's working branch: the
  build-owned paths take the build's copy, the repository-owned paths keep the repository's,
  after a triage list of every file deleted or replaced, and the build's milestones and
  retrospective, kept unpublished under `.ai/reports/builds/<build>/`; `promote records` commits
  those records alone. Git and file work only: no suite, no container, never a push.
- **M2:** `promote release --tag <t>` makes the release branch's commit from a promoted tree's
  published paths, and lists every reference in its claims files to something the published
  tree does not hold. `promote release --docs` puts a commit's docs paths alone on the release
  tip, with no tag.
- **M3:** `promote publish --tag <t> --remote <r>`, the Operator's, pushes exactly the release
  branch and that tag, atomically and never forced; with no `--tag`, the release branch alone,
  over docs releases only.
- **M4:** `promote framework --build <b>` promotes a closed factory build into its own framework
  repository in place: the satellite's carry, with the bytes as `promote build`'s carve writes
  them, its namespace verification and its wire, then one commit carrying `Promoted-Build`.

Built via the factory (init → plan → foreman) as an `examples/` target, layered onto the
DeltaConsoleCore build on the same repo.
