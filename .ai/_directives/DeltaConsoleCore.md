# Strategic Directive: DeltaConsoleCore

`deltactl` — the operator CLI shell + host-orchestration + git workflow foundation for the
Directive Loop console: **init → plan → run → follow → abort → finish**, the operator's `gate` and `reap`,
and the build's records every later directive reads. **DeltaConsoleCore** is the first of four
directives (Core → Promote → Release → Cycle); the `promote` commands, a satellite's release, and
the operator's `next`, `session`, `harvest` and `eval anchors` are separate directives
(DeltaConsolePromote, DeltaConsoleRelease, DeltaConsoleCycle) that register their commands into this
shell, each from its own command module. No Core module imports theirs. A clean-slate, directive-driven build — the functionality is
*curated* from a reference implementation, not ported.

The prescription lives in the sidecars, which the synthesis engine derives from this file's path:

- **`DeltaConsoleCore.contract.md`** — the source of truth (signatures, constants, dataclass fields,
  argv, algorithms, `@produces` surfaces).
- **`DeltaConsoleCore.golden.md`** — the milestone structure (nine thin milestones: CLI shell +
  session state → framework boundary and the build's records → workflow commands
  `init`/`plan`/`run` → live build feed `follow` → git branch lifecycle + multi-directive `plan`,
  adding `abort`/`finish` → operator gate runs `gate`, a satellite build's included → framework
  stack reaping `reap` → the directive layout and the gate's layout check → scoped builds: the
  seed, the scope check at `plan` and the carried paths).
- **`DeltaConsoleCore.architect.md`** — history and rationale; no code reads it.

The console is a **thin host orchestrator**: it imports zero factory Python, reaches the factory by
shelling its scripts through `poetry` (located at `$DELTA_FRAMEWORK_ROOT`), and drives the target
repo's `git` for the branch lifecycle. Runtime deps: `rich` + the standard library only.

Built via the factory (init → plan → foreman) as an `examples/` target, the same path the
`todo-cli` onboarding demo proved — the base of the Core → Promote → Release → Cycle
chain.
