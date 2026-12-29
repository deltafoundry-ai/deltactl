# Plan: DeltaConsolePromote

**Source:** DeltaConsolePromote Contract `.contract.md` — source of truth for all prescriptions
(signatures, constants, dataclass fields, argv, algorithms, `@produces` surfaces). This overlay
carries milestone structure only; **when overlay and Contract disagree on any prescriptive detail,
follow the Contract.**

**Starting Number:** 1

**Global sections:** §1 + §2 + §3 + §5.1 + §5.2 + §5.3 + §5.4 + §6 + §7.1 + §8

(§5.1 canonical CLI signature, §5.2 single error boundary, §5.3 $0/no-billable-path and §5.4
literal rendering are cross-cutting CLI discipline every milestone respects, so they are global. §7.2 is the operator
functional gate, intentionally mapped to no milestone.)

**Milestones:**

1. **M1 - Promotion-Gap Detector + promote gaps/check (Covers Contract §4.1).** Author
   `delta_console/promotion.py` (pure, `rich`-free) and create `delta_console/commands/promote.py`:
   its `register(registry)` takes `registry.group("promote", help=…)` with §5.1's help and adds
   `gaps` and `check` with `group.command`, and their handlers and renderer live beside it. NEVER a
   line in DeltaConsoleCore's `cli.py`, NEVER a parser built by hand; each later milestone adds its
   leaf, handler and renderer to this same module. The detector answers "what does the
   parent code do that the directives never say?" by matching parent-source constant **VALUES**
   (not names — name-matching is the 45-of-72 false-positive lead generator) against the directive
   prose union. Constants (`_MIN_UNIT_LEN=4`, `_CONST_NAME_RE=re.compile(r"^_[A-Z][A-Z0-9_]*$")`,
   `_SUPPRESSION_FILENAME="promotion-gaps.toml"`); dataclasses `GapUnit(text, covered=False)`,
   `ConstantGap(name, source_file, lineno, kind, units=field(default_factory=list), suppressed=False,
   suppress_reason=None)` (`verdict` COVERED/GAP/PARTIAL, `missing`), `SymbolLead(name, source_file,
   lineno, kind)`, `PromotionGapReport(tree_root, constants=…, symbols=…, prose_root=None)` (`gaps`=unsuppressed
   GAP/PARTIAL, `has_findings`) — mutable defaults via `field(default_factory=…)`, never an
   `__init__` override. `resolve_tree_root` (default=framework root=the parent, else
   `data/<build>`), `resolve_prose_root` (the tree when it holds `.ai/_directives/`, else the framework
   root: a cde build is scored against the parent's prose and allowlist), `iter_source_files` (`modules/*/src/**/*.py` + `modules/*/scripts/*.py`; with no `modules/`, a
   FLAT layout: `**/*.py` of each top-level package, a direct child holding `__init__.py` whose
   name does not start with `.`, NEVER scanned beside a `modules/`; exclude
   `__pycache__`/`tests` segments of the path RELATIVE to the root, never the absolute path: a root
   under a `tests` directory still scans; FileNotFoundError when the tree has neither), `load_directive_prose` (union `.ai/_directives/*.md`, never a nested
   directory's, so an `archive/` directive prescribes nothing; whitespace-normalized to suppress
   FALSE gaps; FileNotFoundError if missing/empty),
   `load_suppressions` (`promotion-gaps.toml` `[allow]` table; missing→`{}`; blank reason,
   non-table or any other top-level key→ValueError). **Tier 1** `extract_constants` (AST; SyntaxError→[]; module-level
   `_UPPER` assign/annassign → units: `re.compile` pattern=one regex unit / string=non-blank
   stripped LINES / list|tuple|set of strings=elements; a unit is measured AFTER stripping, so
   `"500 "`, a collection element `"  ab  "` and a Tier-1b operand `x == "  42  "` are each dropped
   as sub-`_MIN_UNIT_LEN` units; skip
   numbers/booleans/dicts). **Tier 1b** `extract_comparison_literals` (AST walk of the WHOLE tree
   incl. function bodies; string operands of `in`/`not in`/`==`/`!=`, each string element of a
   literal list/tuple/set operand included (`not in ("MAX_TOKENS", "LENGTH")`); grouped+deduped per enclosing
   function NODE (two same-named functions are two gaps, each at its own line, one allowlist entry
   suppressing both; never merged by name), `lineno` = the first
   contributing compare in SOURCE order, the smallest line (never `ast.walk`'s breadth-first
   order, nor a child-order walk's first, which meets a `def`'s body before its decorators),
   `kind="comparison"`, `name` = innermost enclosing function or `"<module>"`; a `def` is the scope
   of its decorators, defaults and annotations too; gates
   exactly like Tier 1 — an empirical literal about an EXTERNAL system is what a promotion deletes
   without trace, `@incident: cde-41-7 Z-1`). **Tier 2** `extract_symbols` (module-level
   functions/classes INCLUDING `_`-private ones as `"private function"`/`"private class"`, dunders
   and private methods excluded; lead generator, never gates). `_score`(units, normalized_prose) sets
   `covered=_normalize(text) in prose`; `build_report(framework_root, *, build=None)` resolves tree
   + prose + suppressions, scores each constant from **Tier 1 and Tier 1b together** (mark
   suppressed when name in allowlist), appends a
   Tier-2 lead only when its name is absent from prose, sorts by `(source_file, lineno)`. Command
   `promote gaps [--build --tier2 --framework-root]` → rich GAP/PARTIAL table (Verdict colored) +
   `<n> gating finding(s), <m> suppressed` summary (`<m>` counts suppressed GAP/PARTIAL only, never
   a COVERED constant; a suppressed row stays in the table reading `GAP (suppressed)`) + Tier-2
   table under `--tier2`; **always exit 0**.
   Command `promote check [--build --tier2 --framework-root]` → same render (the table lists the
   findings; never the verdict line alone) then `check FAILED`/`check PASSED` and **return 2 iff
   `report.has_findings` else 0** (the gate; returns the code, never raises).

   Tests (one test per case, every fixture by value), each named by the builder: every item
   below, §7.1 [Flat layout] 1–4 included.
   *Carry:* §7.1 [Verdict] 1; §7.1 [Tier 1 extraction] 1–2; §7.1 [Tier 1b extraction] 1–4
   *Carry:* §7.1 [Tier 1b through] 1; §7.1 [Tier 2] 1; §7.1 [Prose] 1–4
   *Carry:* §7.1 [Detector] 1–6; §7.1 [Commands] 1–4; §7.1 [The build's prose root] 1–2
   *Carry:* §7.1 [Flat layout] 1–4; §7.1 [Literal rendering] 1, 7
   *Carry:* §8.2 1
   `@produces: DeltaConsole/promotion.detector` `@produces: DeltaConsole/promotion.tier1_constants` `@produces: DeltaConsole/promotion.tier1b_comparisons` `@produces: DeltaConsole/promotion.tier2_symbols` `@produces: DeltaConsole/promotion.suppression` `@produces: DeltaConsole/commands.promote_gaps` `@produces: DeltaConsole/commands.promote_check`

2. **M2 - Promotion Executor: promote build (Covers Contract §4.2).** Author `delta_console/steps.py`
   (profile-free runner: `Step(name, run, readonly=False)` with `phase` = the text before the first
   `:`, `StepResult`, `RunResult` with `success` and `errors`, `selectors`, `run_steps`; fail-fast
   with the tail recorded as SKIP; under dry run, `readonly` steps run and others are PLANNED;
   `resume_from` takes the FIRST match and `stop_after` the LAST) and `delta_console/promote_build.py`
   (the §4.2.2 constants, `is_build_run_state`, the five `_RENAME_RULES` in contract order,
   `iter_rename_targets`, `verify_namespace`, `build_steps(source, dest, parent=None)`, the poll
   helper `poll_container_up(root, timeout=_CONTAINER_UP_TIMEOUT) -> bool` (`wire:docker_rebuild`
   raises `RuntimeError` when it is `False`; M4's restart reuses it), and `promote`, which resolves
   the source and the parent), plus `promote build --from --to [--dry-run --stop-after --resume-from
   --framework-root]` in `commands/promote.py` (a bare `--from` is `data/<name>`; returns 2 on
   failure). The helpers DeltaConsoleRelease reuses are public, by these names: `MODULES`,
   `PYPROJECT_PATHS`, `validate_source`, `is_app_native`, the five wire bodies, `run` and
   `poll_container_up` (§4.2.4).
   **Negations, all load-bearing:**
   - at this milestone `build_steps` returns the same 18 steps (11 `carve:`, 6 `wire:`, 1 `seal:`)
     whatever `parent` is: no `carve:check_carry` or `carry:` step and no stub of one, and a parent
     is never refused (M4 adds the carry steps; a negation for this milestone, not a test);
   - never a blanket `delta` → `app` rewrite (the service `delta`, `delta.db` and
     `include = "delta"` survive);
   - never rewrite `scaffold/`, `blueprints/` or `.ai/`;
   - `carve:rewrite_env` and `carve:rewrite_compose` rewrite lines that exist and never add a
     missing `.env` key or `name:` line; `carve:rewrite_env` rewrites `HOST_PROJECT_ROOT` ONLY,
     NEVER `LANGCHAIN_PROJECT`, and SKIPS a symlinked `.env` with a note, NEVER writing through it;
     a `.env` with no `HOST_PROJECT_ROOT` line passes with `no HOST_PROJECT_ROOT line in .env —
     nothing repointed`, writing nothing, NEVER claiming `HOST_PROJECT_ROOT repointed to <dest>`;
   - `carve:rewrite_compose` injects the `/app/data` mount only when the text holds no
     `:/app/data` at all: a factory compose file spells it `${HOST_PROJECT_ROOT}/data:/app/data`,
     so testing for `<dest>/data:/app/data` writes a second mount into every parent (REQUIRED test,
     executor property 4 (j));
   - `carve:rewrite_pyproject` rewrites only a `name` key whose whole quoted value is the source
     name, NEVER the source name throughout: a source named `src`, `app` or `core` keeps
     `from = "src"` and `modules/core/src` (REQUIRED test, executor property 4 (k));
   - `carve:validate_source` checks each `MODULES` entry by name, never the directories
     `modules/` happens to hold (a source with no `modules/` is refused);
   - `verify_namespace` is an AST walk and never re-runs the rename regexes; a class body's binding
     never covers a read inside a method (Python's scoping);
   - `verify_namespace` reports a `"delta"` argument of a METHOD call only (`mod.startswith("delta")`
     is flagged); a plain function call's `"delta"` is the service name and is never reported
     (`run_in_container("delta", "pytest")` is clean);
   - the carve never derives a path from the source's location (the parent is read only through
     the carry's gate and plan, M4);
   - a tracked symlink travels as a symlink (`os.readlink`), never the bytes it points at, and the
     rename and the verifier never read or write through one;
   - `carve:copy_tree`'s `<n> tracked files` counts the paths it wrote, NEVER one absent from the
     working tree (skipped, uncommitted deletion), withheld, or run state;
   - the carve never writes into a destination that existed before it: `carve:check_destination`
     uses `os.path.lexists` (a broken symlink is taken), and `carve:copy_tree`'s `mkdir` has no
     `exist_ok`, so a resume past the check refuses too; a copy that fails after its `mkdir`
     removes the destination it created, and only that, so a resume starts clean;
   - `.ai/reports/` is not run state;
   - the `.claude/*.jsonl` run logs ARE run state (`_BUILD_RUN_LOG_RE`), and the `.claude/` hook files are not;
   - the two host Poetry steps never inherit an activated virtualenv: they run with `_host_env()`
     (no `VIRTUAL_ENV` or `POETRY_ACTIVE`, the venv's `bin/` off `PATH`, each entry compared by
     `os.path.normpath`, so `<venv>/bin/` goes too), REQUIRED-tested per step;
   - every `docker compose` call runs with `_compose_env(dest)`, `HOST_PROJECT_ROOT` set to the
     destination, NEVER the caller's value: Compose reads the process before `.env`, and a stale
     value mounts the old parent and passes its imports (REQUIRED-tested per step);
   - the container poll filters on the compose file's `name:` value UNQUOTED, by the two compose
     labels, each an exact match (`name: "de-99"` → `label=com.docker.compose.project=de-99` and
     `label=com.docker.compose.service=delta`), NEVER `name=de-99-delta`, which docker matches as a
     substring, so a leftover `xde-99-delta-1` would pass the poll;
   - the container poll's `docker ps … --format {{.Status}}` never runs without a subprocess
     timeout: each probe's is what is left of `_CONTAINER_UP_TIMEOUT` (never the whole bound,
     REQUIRED with a faked clock), and a probe that times out
     ends the poll as not `Up`; a non-zero probe is never `Up`, whatever it prints, and polls
     on, never raises;
   - the seal runs `git add --` over the lockfiles present only, never `-f` or an absent one;
   - `--from` and `--to` expand `~`, and `promote` makes a relative destination absolute once, on
     entry, LEXICALLY (`os.path.abspath`); NEITHER a relative nor an absolute destination is EVER
     `.resolve()`d, so a broken-symlink destination, relative or absolute, reaches
     `carve:check_destination` as the link;
   - no executor subprocess runs without its timeout: `_DOCKER_TIMEOUT` for compose `down`/`up`,
     `_POETRY_TIMEOUT` for every Poetry step and container exec, `timeout=120` for every `git` call;
     `run` has no default timeout, and every executor subprocess runs with `stdin` closed;
   - `run` raises on a non-zero exit (`` `<cmd>` exited <code>: <tail> ``), never returning a
     failed result for its caller to check.

   The rewrites of `carve:rewrite_pyproject`, `carve:rewrite_compose` and `carve:rewrite_gitignore`
   are pure text functions the steps call (`rewrite_pyproject_text`, `rewrite_compose_text`,
   `rewrite_gitignore_text`, with `PYPROJECT_PATHS`), and `is_rename_target(rel)` names one path of
   `iter_rename_targets`'s set: DeltaConsoleRelease reuses all four. `rewrite_compose_text` takes
   an optional `name`, which only DeltaConsoleRelease passes: the carve NEVER reads a manifest
   `name`, so its new tree keeps its directory's name. `verify_namespace(root,
   paths=None)` parses `.py` files ONLY, with or without `paths` (NEVER a `.md`, a `pyproject.toml`
   or a `poetry.lock`); given `paths` it sweeps the listed ones ONLY, NEVER a walk. The steps call
   module-level helpers that DeltaConsoleRelease M4 imports by these names, NEVER inlined into a
   step: `apply_namespace_rename(text) -> str`, `validate_source(source) -> str`,
   `is_app_native(root) -> bool` (`src/app` in every module, `src/delta` in none), and the wire's `host_poetry_install(dest)`,
   `docker_rebuild(dest)`, `container_poetry_install(dest, module)`, `verify_host_import(dest)`
   and `verify_container_import(dest)`, each returning its step's detail.

   *Settled:* the genesis commit uses the Operator's git identity and needs no fallback: with none
   configured git refuses it and the step fails naming that. Whether a build is native is read from
   the source, since the moved copy always looks native. Neither needs a declaration.

   Tests (one test per case, every fixture by value), each named by the builder: every executor
   item below, each LETTERED sub-item a case of its own with its fixture as the item gives it,
   never one test per property that states the claim. M4 builds executor 6 (e) (it needs a
   parent's manifest), 8's with-parent shape, 10 (d) and (f), and 14's restart case (c) and carry case (e);
   this milestone builds every other case, 8's without-parent half included. Property 2 is a
   control.
   *Carry:* §7.1 [Executor] 1–22
   *Carry:* §7.1 [Literal rendering] 6
   *Carry:* §8.2 1
   `@produces: DeltaConsole/steps.runner` `@produces: DeltaConsole/promote_build.run_state` `@produces: DeltaConsole/promote_build.profile` `@produces: DeltaConsole/promote_build.subprocess` `@produces: DeltaConsole/promote_build.namespace_rename` `@produces: DeltaConsole/promote_build.namespace_verify` `@produces: DeltaConsole/promote_build.carve` `@produces: DeltaConsole/promote_build.wire` `@produces: DeltaConsole/promote_build.seal` `@produces: DeltaConsole/commands.promote_build`

3. **M3 - Hard-Asset Manifest + promote assets (Covers Contract §4.3).** Author
   `delta_console/assets.py` (`rich`-free): the §4.3 constants (`MANIFEST_FILENAME =
   "hard-assets.toml"`, `_PROMOTE_ACTIONS = ("carry", "archive", "drop", "exclude")`, `_SOURCES = ("build",
   "parent")`, `_RULE_KEYS`, `_REPRODUCED_PREFIXES = ("modules/",)`), the `AssetRule`,
   `AssetFinding` and `AssetReport` dataclasses, `match_path`, `load_manifest` (its rule checks in
   `parse_rules(raw_rules)`, which DeltaConsoleRelease reuses), `classify`, `tracked_paths`,
   `has_satellite_table` and `check_assets`, plus `promote assets [--framework-root]` in `commands/promote.py` (a rules
   table and a findings table; returns 2 with `assets FAILED` on any finding).
   **Negations, all load-bearing:**
   - first match wins, so rule ORDER is policy and a later rule never overrides;
   - `tracked_paths` raises `RuntimeError` when git fails, times out or cannot be launched, NEVER a
     `TimeoutExpired`, or a `FileNotFoundError` that would read as "not a repository";
   - `*` never crosses `/`, and only a whole `**` segment spans segments;
   - `promote` and a non-blank `reason` are required on EVERY rule, and an unknown key is an error
     (a typo must not silently become a default);
   - a `source = "parent"` or `promote = "exclude"` rule on a `modules/` path is a `reproduced`
     finding, except a `carry`/`parent` rule under a `[satellite]` table (`has_satellite_table`);
   - a rule no tracked path reaches, including one wholly shadowed, is `stale`, except a `drop` or
     `exclude` rule; under a `[satellite]` table ONLY a wholly shadowed rule is `stale`; a stale
     finding's `subject` is `rule <n>` (it has no path), and `matches` holds a key for EVERY rule,
     `[]` for one that matched nothing;
   - untracked files are never classified.

   `load_manifest` accepts a `[satellite]` table and leaves it unread (DeltaConsoleRelease reads
   it); every other unknown top-level key still raises. `publish` is `true`, `false` or the string
   `"plan"` (`PUBLISH_PLAN`), NEVER any other string; `docs` is a boolean, `true` ONLY on a
   `source = "parent"`, `publish = true` rule.

   *Settled:* a finding's detail text is the builder's wherever the contract gives none by value: a
   finding is identified by its kind and subject. Any wording is accepted without a declaration.

   Tests (one test per case, every fixture by value), each named by the builder: every item
   below.
   *Carry:* §7.1 [Manifest] 1–12
   *Carry:* §7.1 [Literal rendering] 2
   *Carry:* §8.2 1
   `@produces: DeltaConsole/assets.manifest` `@produces: DeltaConsole/assets.matcher` `@produces: DeltaConsole/assets.default_deny` `@produces: DeltaConsole/commands.promote_assets`

4. **M4 - Hard-Asset Carry (Covers Contract §4.4).** In `assets.py`, add `CarryPlan` (with
   `summary()`) and `plan_carry`, whose `rules` come from M3's `load_manifest(parent)` (the tree
   root, never the manifest file's path), a path's rule the first with a pattern
   `match_path(pattern, path)` accepts, as M3's `classify` reads it. In `promote_build.py`, add `carved_paths`, its inverse `carved_file` and the carry gate,
   plus the steps `carve:check_carry` (read-only, third), `carry:copy_assets` and
   `carry:restart_container` (followed by M5's `carry:check_references`), present only when `build_steps` gets a `parent`. `promote(…, parent=None)` passes the parent through,
   `promote build` always passes the framework root, and `promote assets` gains `--from` (the
   carry preview).

   The commit subject is `chore: carry the hard assets forward from <parent dir name>@<parent short
   sha>`. The body's first line counts every group, its archived, dropped and build-kept counts
   `len(plan.archive)`, `len(plan.drop)` and `len(plan.build_kept)`, the preview's, NEVER the
   manifest's `archive`/`drop` rules counted over the parent's paths (a path both trees hold is
   shared, never dropped) (REQUIRED test, carry property 3 (j)); only the parent-wins and
   build-kept paths are listed, each non-empty section after a blank line: the heading line
   (`Parent wins (overwrote the build's copy):`, `Build kept (differs from the parent; the
   build's copy stays):`), then its `- <path>` lines, NEVER a blank line between the heading and
   its first path (REQUIRED test, carry property 3 (d), the whole message by equality). The message ends,
   after a blank line, with the trailer `Promoted-Build: <build>` (the source build's directory
   name; `PROMOTED_BUILD_TRAILER`, §4.2.2), on the carry commit ONLY. The commit is
   `--allow-empty`: with nothing staged, the carry returns `nothing to carry` ONLY when HEAD
   already carries that trailer, and otherwise commits it empty (REQUIRED test, carry property
   17). With a parent, `carve:copy_tree` withholds every carved path the plan against the build
   puts in `exclude` or `remove`, and copies each `parent_wins` path from the parent. A shared
   path is identical by bytes, and a link only to a link with the same target text, never by the
   bytes it reaches (REQUIRED test).
   `carve:check_carry` names, report-only, each parent-wins file a build commit edited after the
   build's first commit. `carry:restart_container` restarts the container and checks that
   it sees every `.ai/_directives` entry the host holds; its restart and exec run with
   `_compose_env(dest)`, never the caller's `HOST_PROJECT_ROOT`.

   **Negations, all load-bearing:**
   - M2's 18 steps keep their names and their order: `build_steps` inserts `carve:check_carry`
     third and appends the carry steps, and never re-lists, renames or reorders M2's steps;
   - a carry preview that raises is NOT caught by `promote assets`: it reaches `main`'s boundary
     (`error:` on stderr, exit 2), never a FAILED line on stdout (REQUIRED test);
   - the gate runs in BOTH steps, because `--resume-from carry` skips the first;
   - no `carry:check_references` stub: M5 appends it, so the with-parent shape is a prefix;
   - a plan against the build (the preview, the gate and the copy) never reads a `delta.*` build's
     bytes at the carved `src/app/` path: it passes `carved_paths(source)` and
     `other_file=carved_file(source)`, which reads them at `src/delta/`;
   - a dirty parent (uncommitted tracked changes) is refused;
   - only tracked parent files are read;
   - a carried symlink stays a link, and a destination path is unlinked before it is written, never
     written through;
   - staging is `git add -u` and then `git add -f -- <carried>`; every path the carry hands `git rm`
     or `git add -f` is a `:(literal)<path>` pathspec, never a bare path git reads as a glob
     (`docs/[ab].md` also matches `docs/a.md`) (REQUIRED test); `git rm` runs only when its
     remove/exclude list is non-empty (`git rm -q --` with no path exits 128), and `git add -f`
     only when `carry` is;
   - the parent-wins section comes from the staged `M` and `T` entries (a link the parent's file
     replaced is a parent win), never from the fresh plan (a
     resumed carry would print it empty);
   - a second carry is `nothing to carry`;
   - a parent-source tree mirrors the parent: build-only files under a `carry`/`source = "parent"`
     rule are `git rm`'d (`remove`), and build-only files under any other rule are untouched;
   - an `exclude` rule keeps neither copy: a build-only or shared path under it is in `exclude` and
     absent from the new parent; the staged deletions are split by rule, not by the fresh plan, and the
     excluded count is a union: a staged deletion that is also a parent `exclude` path counts once;
   - no commit of the new parent holds a build copy the carry would delete or replace (`exclude`,
     `remove` or `parent_wins`), and no
     commit message names a path the new parent does not hold; archived, dropped, excluded and
     removed paths are counted, never listed (REQUIRED test);
   - after the carry the container is restarted and must count exactly the host's `.ai/_directives`
     entries, a higher count failing like a lower one, since a mounted directory the carry recreates
     stays stale in a running container (REQUIRED test), and an unreadable or empty count a
     `RuntimeError` naming the output, NEVER a bare `ValueError` or 0 (REQUIRED test); an `exclude` rule
     reaching a `modules/` path makes `plan_carry` raise (REQUIRED test);
   - `carry:restart_container` polls with M2's `poll_container_up(dest)`, reused, never a second
     probe of its own (the argv, the unquoted name, closed stdin, what is left of the bound);
   - every `git` call the carry makes runs with `timeout=120` and closed stdin, as M2's do
     (`tracked_paths` keeps its own `_GIT_TIMEOUT`) (REQUIRED test, executor property 14 (e));
   - a case-only difference between a parent path and a build path fails `carve:check_carry`
     before the wire phase (REQUIRED test), never a silent overwrite;
   - an unmatched `drop` or `exclude` rule is not `stale` (§4.3);
   - `carve:check_carry`'s detail names the build by `source.name`, never its path, and the
     copy's `<m> left out` counts the build's carved paths withheld, never a parent-only path;
   - the commit body reads the index with `--no-renames -z`, so a removal and a similar carried file
     are each counted and a non-ASCII path is read as it is, never C-quoted; the build-edit log is
     read with `-z` too (REQUIRED tests);
   - no test runs a real `docker` or `poetry`: the carry tests fake `carry:restart_container` for
     every test (an autouse fixture), whatever step window a test selects, by replacing the step's
     function, never only its `docker compose` call; only the restart property runs the real step,
     with `subprocess.run` faked for `docker compose` and `docker ps`.

   *Settled:* the carved path set renames the packages of the modules the carve moves, and no other
   module's, because it predicts what the carve writes. This needs no declaration.

   Tests (one test per case, every fixture by value), each named by the builder: every carry item
   below, each LETTERED sub-item a case of its own; of the executor items below, only 6 (e), 8's
   with-parent shape up to `carry:restart_container` (its 21 names asserted as a prefix, since M5
   appends a step), 10 (d) and (f), and 14 (c) and (e), whose other cases M2 built; and §4.3's
   preview-error REQUIRED test (stderr, nothing on stdout, exit 2).
   *Carry:* §7.1 [Carry] 1–18
   *Carry:* §7.1 [Executor] 6, 8, 10, 14
   *Carry:* §7.1 [Literal rendering] 3
   *Carry:* §8.2 1
   `@produces: DeltaConsole/assets.carry_plan` `@produces: DeltaConsole/promote_build.carved_paths` `@produces: DeltaConsole/promote_build.carry_gate` `@produces: DeltaConsole/promote_build.carry`

5. **M5 - Dangling-Citation Report (Covers Contract §4.5).** Author `delta_console/references.py`
   (`rich`-free, report-only) with the §4.5 regex constants, `Reference`, `ReferenceReport`
   (`of_kind`, `summary`), `scan_text` and `find_dangling`. Add the step `carry:check_references`
   (last, after `carry:restart_container`; not read-only, so a dry run plans it; it never fails:
   `find_dangling` raising `OSError`/`RuntimeError` (no `.git`, a git timeout) gives `references not
   checked: <error> — details: …`, NEVER a failed step; its `run` returns the detail string,
   as every step's does, never a `StepResult`; `promote_build` imports `find_dangling` inside the step, never at module
   level) and the command `promote refs [--framework-root]`, in `commands/promote.py`
   (targets grouped by citation count, memory links by file; always exit 0).
   **Negations, all load-bearing:**
   - REPORT-ONLY: never a gate, never a non-zero exit;
   - check against TRACKED files, never the disk;
   - never report a placeholder or a target's run state, the gate's run records included (the names
     `RUNS.md` and `CLEANUP.md`, and any path under `.ai/reports/gate_runs/`);
   - a `[[…]]` opening a code span (`` `[[rule]]` ``) is TOML, NEVER a memory link;
   - a missing path is a `path` once, never also a `name`;
   - module-relative shorthand (`scripts/foreman.py`) resolves as the tail of a tracked path;
   - links resolve against the citing file's directory, and a dangling link is reported as its
     resolved path; a link resolving to the tree root (`.`) is held, never reported.

   Tests (one test per case, every fixture by value), each named by the builder: every references
   item below, and executor 8's full with-parent shape (its without-parent half is M2's). Property 7's carry case and the dry run's `PLANNED` `carry:check_references`
   are carry tests, with M4's carry tests (§8) and under their autouse restart fake: no test reaches
   a real `docker`. Git runs for real on temporary repositories (property 6 needs a real index),
   so never forbid every subprocess.
   *Carry:* §7.1 [References] 1–7
   *Carry:* §7.1 [Executor] 8
   *Carry:* §7.1 [Literal rendering] 4
   *Carry:* §8.2 1
   `@produces: DeltaConsole/references.scan` `@produces: DeltaConsole/references.exclusions` `@produces: DeltaConsole/commands.promote_refs`

6. **M6 - Same-Named Test Report (Covers Contract §4.6).** Author `delta_console/same_name_tests.py`
   (`rich`-free, report-only): `TEST_GLOB = "modules/*/tests/**/test_*.py"`, `SameNameTest`,
   `SameNameReport` (`summary`), `tree_test_files`, `normalized`, `named_tests` and
   `find_same_name_tests`, and the command `promote tests --build <name> [--framework-root]`, in
   `commands/promote.py`
   (table File / Test / Parent line / Build line, then the summary; always exit 0).
   **Negations, all load-bearing:**
   - REPORT-ONLY: never decides, never gates, never writes, never a non-zero exit except a missing
     build through `main`;
   - never list an identical body: compare `ast.dump(..., include_attributes=False)` with every
     docstring removed, so a moved, reformatted or re-documented test is silent, and a body
     the removal empties is `pass`;
   - the decorators and arguments are part of the body compared;
   - a method is `Class::test_x`, filtered on the method's own name, never the class's (a pytest
     class is `Test*`); a parse failure is listed, never raised, whatever it raises (a
     `SyntaxError`, `ValueError`, `RecursionError`, `MemoryError`, or an `OSError` reading the
     file), NEVER `SyntaxError` alone;
   - a test's line is its node's `lineno`, the `def` line, never a decorator's;
   - never import a test file.

   *Settled:* this command module does not take Core's build-flag helper, which its import list omits.
   A missing build may be refused by argparse or by Core: both exit 2. Either is accepted without a
   declaration.

   Tests (one test per case, every fixture by value), each named by the builder: every item
   below; and §5.1's Core §4.1's subcommand-flag case (1) over this directive's six `promote`
   subcommands (`gaps`, `check`, `build`, `assets`, `refs`, `tests`), all six existing here: a
   top-level `--framework-root` survives, one after the subcommand wins over it, and neither leaves
   `None`.
   *Carry:* §7.1 [Same-named tests] 1–7
   *Carry:* §7.1 [Literal rendering] 5
   *Carry:* §8.2 1
   `@produces: DeltaConsole/same_name_tests.report` `@produces: DeltaConsole/same_name_tests.normalization` `@produces: DeltaConsole/commands.promote_tests`
