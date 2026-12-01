# Strategic Directive: DeltaConsolePromote

**DeltaConsolePromote** — the **promotion commands** of the `deltactl` operator CLI: the promotion-gap
detector `promote gaps` ($0) and `promote check` ($0), the executor `promote build` ($0), and the
reports `promote assets`, `promote refs` and `promote tests` ($0). This is the SECOND directive in
the Core → Promote → Release → Cycle chain; its command module
`delta_console/commands/promote.py` registers the `promote` group through DeltaConsoleCore's command
registry and reuses Core's `main` / error boundary / `resolve_framework_root`. Built after Core, on the same repo. A satellite's
`promote satellite`, `promote release` and `promote publish` are DeltaConsoleRelease's.

Promotion carries a successful build's *code* into the parent framework but nothing back into the
directives: every inference a coding agent made in a spec's silence becomes parent ground truth
without passing through the specification. The accumulated difference — parent source content the
directives never prescribe — is the **promotion gap**, and each item is a place a fresh parent
cannot reproduce itself (the RC bar), because the thing to reproduce was never written down. This
directive mechanizes the `RELEASE_READINESS` §5 step-1 gap inventory previously done by judgment.

The prescription lives in the sidecars, which the synthesis engine derives from this file's path:

- **`DeltaConsolePromote.contract.md`** — the source of truth (signatures, constants, dataclass
  fields, argv, algorithms, `@produces` surfaces).
- **`DeltaConsolePromote.golden.md`** — the milestone structure (six milestones: the detector, the
  executor, the hard-asset manifest, the carry, the dangling-citation report, then the same-named
  test report).
- **`DeltaConsolePromote.architect.md`** — history and rationale; no code reads it.

The six milestones author into `delta_console/`:

- **`promotion.py`** (M1) — the detector: `build_report` scans a tree's `modules/*/src` +
  `modules/*/scripts` source (a flat tree's top-level packages when it has no `modules/`), extracts module-level constant **values** (Tier 1, the gating tier —
  matching on *names* is a 45-of-72 false-positive lead generator) and public symbols (Tier 2, lead
  generator only), and scores each against the union of that tree's `.ai/_directives/*.md` prose.
  Verdicts COVERED / GAP / PARTIAL; a `promotion-gaps.toml` `[allow]` table suppresses adjudicated
  non-gaps with a required reason. Pure and `rich`-free (rendering lives in `commands/promote.py`). The `promote gaps` command renders the gaps read-only (always exit 0); `promote
  check` is the same plus the gate (returns exit 2 while unreviewed gaps stand).

- **`steps.py` + `promote_build.py`** (M2): the executor. `promote build` carves a completed build
  into a NEW parent: it copies the tracked files minus run state, renames `delta.*` to `app.*` with an
  independent AST verifier, rewrites the identity files, starts a fresh history, then installs,
  rebuilds the container and commits the locks. It is phased (`carve` / `wire` / `seal`) and resumable,
  and it never writes to or reads from the parent it promotes from.
- **`assets.py`** (M3): the hard-asset manifest. `promote assets` checks the parent's `hard-assets.toml`,
  an ordered first-match-wins rule list that classifies every tracked file the build does not
  reproduce (carry / archive / drop; build or parent wins; publish; a required reason). It is
  default-deny: an unclassified tracked path, a stale rule, or a parent-wins rule inside `modules/`
  fails the check with exit 2.
- **The carry** (M4): the final `carry` phase of `promote build` copies the parent's hard assets
  into the new parent as its manifest says, in one commit naming `<parent>@<sha>`. It is gated
  read-only at the top of the carve, and again when resumed. `promote assets --from <build>`
  previews it.
- **`references.py`** (M5): `promote refs` and the `carry:check_references` step report, without
  ever gating, the Markdown citations to files the tree does not hold. Memory `[[links]]` are
  reported separately.
- **`same_name_tests.py`** (M6): `promote tests --build <name>` lists, without ever gating, each
  parent test the build redefines under the same name in the same file with a different body,
  so a weaker build test cannot silently replace the parent's guard.

The detector is **value-anchored and self-validating**: writing a missing literal into a directive
flips its constant's verdict GAP → COVERED — the falsifiability that distinguishes a detector from
a vacuous assertion. It is $0, deterministic, no model, no network — a vendored-free detector,
using only stdlib (`ast`, `tomllib`) + `rich`, importing zero
factory Python (it reads parent source as text, never by importing it).

Built via the factory (init → plan → foreman) as an `examples/` target, layered onto the
DeltaConsoleCore build on the same repo.
