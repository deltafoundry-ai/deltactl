# Strategic Directive: DeltaConsolePromote — Contract

## 1. Project Goal

**DeltaConsolePromote** — the promotion commands of the Directive Loop console: the promotion-gap
detector `promote gaps` ($0) and `promote check` ($0), the executor `promote build` ($0), and
the reports `promote assets`, `promote refs` and `promote tests` ($0). Second directive in the
**Core → Promote → Release → Cycle** chain; its commands live in its own command
module, `delta_console/commands/promote.py`, registered through DeltaConsoleCore's command registry
(DeltaConsoleCore §4.1). A satellite's promotion, release and publication (`promote satellite`,
`promote release`, `promote publish`) are DeltaConsoleRelease's, added to the same `promote`
group.

Promotion carries a successful build's *code* forward into the parent framework but carries
nothing back into the directives: every correct inference a coding agent made in a spec's
silences becomes parent ground truth without ever passing through the specification. The
accumulated difference is the **promotion gap** — content the parent source contains that the
directives never prescribe — and because the RC bar is "a fresh parent reproduces itself with
zero manual fixes", every item in that gap is by construction a place where it cannot: the thing
to be reproduced was never written down. This directive mechanizes the `RELEASE_READINESS` §5
step-1 gap inventory that had previously been done by judgment.

The detector is anchored on **parent source** compared against the **directive prose** — the one
comparison nothing else in the pipeline makes (`check_produces_tags` / `eval_synthesis` are both
contract-anchored and by construction cannot see content that is not in the contract at all; you
cannot detect a missing row by auditing a table for dropped rows). It is $0, deterministic, no
model, no network: a vendored-free detector. Runtime
deps: **`rich`** + the Python standard library only (uses stdlib `ast` + `tomllib`). No pydantic,
no `anthropic`, no factory-Python imports.

**The executor, `promote build` (§4.2), writes only the new parent it creates.** It never
mutates the parent it promotes from. Deciding whether a reported gap is load-bearing is the
INTELLIGENCE half and stays with the operator: the tool reports, it does not adjudicate.

**Cross-directive contract.** DeltaConsolePromote is built **after** Core, on the same
repo. Its `promote` group is registered by `delta_console/commands/promote.py`, which Core's
registry discovers (DeltaConsoleCore §4.1); it reuses Core's `main`, error boundary and
`resolve_framework_root`. It adds no new error-boundary or root-resolution logic, and no line of
DeltaConsoleCore's `cli.py`.

## 2. Target Scope

The **Promote** subcommand group only, registered through DeltaConsoleCore's command registry:

- **Promote**: `promote gaps` ($0, read-only report), `promote check` ($0, gaps + gate — exits
  non-zero on unreviewed findings), `promote build` ($0, carves a build into a new parent — §4.2),
  `promote assets` ($0, checks the parent's hard-asset manifest — §4.3), `promote refs` ($0,
  report-only dangling citations — §4.5), `promote tests` ($0, report-only same-named tests whose
  bodies differ — §4.6). DeltaConsoleRelease adds `promote satellite`, `promote release` and
  `promote publish` to the same group.

The `promote` group's leaves and their `_cmd_promote_*` handlers live in
`delta_console/commands/promote.py`, whose `register(registry)` adds them (§5.1). Runtime
dependencies: **`rich`** + stdlib only.

## 3. Implementation Strategy

Four `rich`-free modules — `delta_console/promotion.py` (the detector),
`delta_console/promote_build.py` over the profile-free `delta_console/steps.py` (the executor),
`delta_console/assets.py` (the hard-asset manifest and carry plan) and
`delta_console/references.py` (the dangling-citation report), with `delta_console/same_name_tests.py`
(the same-named test report) beside them — with all rendering in the command module
`delta_console/commands/promote.py`, which renders what the pure modules return. The factory
the console scans is located at runtime via `$DELTA_FRAMEWORK_ROOT`.

## 4. Bounding Box Constraints

The `promote` group's leaves are registered by `delta_console/commands/promote.py` (§5.1) into the
registry, CLI shell, error boundary and `resolve_framework_root` that DeltaConsoleCore builds, and
rely on Core's single error boundary for exit-code mapping. Each section below that adds a command
adds its leaf, handler and renderer to that module.

### 4.1 Promotion-Gap Detector (`delta_console/promotion.py`)

Deterministic, LLM-free detection of parent-source content the directives never prescribe. **No
billing.** Matches on **VALUES, not names** — extracting parent module-level constants and checking
their *names* against directive prose is a noisy lead generator (empirically 45 false positives of
72 because the contract routinely prescribes a literal without naming the constant that holds it);
checking their *values* is the detector.

**Module constants:** `_MIN_UNIT_LEN = 4` (a coverage unit shorter than this is too generic to be
a distinctive literal — reporting it as a GAP is noise; precision over recall); `_CONST_NAME_RE =
re.compile(r"^_[A-Z][A-Z0-9_]*$")` (the module-level constant naming convention keying WHICH
assignments to extract); `_SUPPRESSION_FILENAME = "promotion-gaps.toml"`; `_COMPARISON_OPS =
(ast.In, ast.NotIn, ast.Eq, ast.NotEq)` (the Tier-1b operator set — a string operand of one of
these is being matched against input the framework does not control); `_MODULE_SCOPE = "<module>"`
(the Tier-1b scope key for a comparison outside any function).

**Dataclasses (exact fields):**
- `GapUnit(text: str, covered: bool = False)` — one coverage unit of a constant.
- `ConstantGap(name: str, source_file: str, lineno: int, kind: str, units: list =
  field(default_factory=list), suppressed: bool = False, suppress_reason: str | None = None)` with
  properties `verdict -> str` (`"COVERED"` iff all units covered, `"GAP"` iff none, else
  `"PARTIAL"`) and `missing -> list[str]` (texts of uncovered units). `kind` ∈
  `{"string","collection","regex","comparison"}`.
- `SymbolLead(name: str, source_file: str, lineno: int, kind: str)` — Tier 2; `kind` ∈
  `{"function","class","method","private function","private class"}`.
- `PromotionGapReport(tree_root: Path, constants: list = field(default_factory=list), symbols:
  list = field(default_factory=list), prose_root: Path | None = None)` with `gaps -> list[ConstantGap]` (unsuppressed constants
  whose verdict is `GAP`/`PARTIAL` — the gating set) and `has_findings -> bool`.

Use `field(default_factory=…)` for every mutable default (never an `__init__` override).

**Tree resolution:**
- `resolve_tree_root(framework_root, build) -> Path` — the tree to scan: the framework root
  itself (the parent), unchecked, when `build is None`, else `framework_root/data/<build>`
  (`FileNotFoundError` naming the build if absent). The source always comes from this tree.
- `resolve_prose_root(framework_root, tree_root) -> Path` — where the directives and the allowlist
  come from: `tree_root` when it holds `.ai/_directives/`, else the framework root. A cde build
  holds no directives (its planner read the parent's), so its code is scored against the parent's
  prose and the parent's `promotion-gaps.toml`; a tree that carries its own directives is scored
  against them.
- `iter_source_files(tree_root) -> list[Path]` — parent source = `modules/*/src/**/*.py` +
  `modules/*/scripts/*.py` when `tree_root` holds a `modules/` directory. A tree with no
  `modules/` is a **flat layout** (a satellite, such as this console): every `**/*.py` under each
  top-level package, a direct child directory of `tree_root` that holds an `__init__.py` and whose
  name does not start with `.`. A tree with `modules/` never scans its top-level packages. Either
  way, any `__pycache__` or `tests` path segment **of the path relative to `tree_root`** is
  excluded; **never tests**. A root that itself sits under a directory named `tests` is still
  scanned: read on the absolute path, every file would be dropped and `promote check` would pass
  on an empty report. `FileNotFoundError` (`no modules/ directory and no top-level package under
  <tree_root>`) when the tree has neither. Sorted. REQUIRED tests: §7.1 [Flat layout] 1–4.

**Directive prose union:** `load_directive_prose(tree_root) -> str` reads every
`<tree_root>/.ai/_directives/*.md` (contract + golden + architect + overlay): that directory's own
files, never a nested directory's (`glob`, not `rglob`), so a retired directive kept under
`archive/` prescribes nothing. It reads them in sorted filename order, joins them with a newline,
and
**whitespace-normalizes** (`_normalize(text) = re.sub(r"\s+", " ", text).strip()`) so a literal
indented in code still matches the same literal wrapped in prose. Deliberately forgiving to
suppress *false* GAPs — the expensive error for a precision-first detector. `FileNotFoundError` if
the dir is missing or holds no `.md`.

**Suppression allowlist:** `load_suppressions(tree_root) -> dict[str, str]` reads
`<tree_root>/promotion-gaps.toml` (stdlib `tomllib`), an `[allow]` table of constant-name →
one-line reason. Missing file → `{}`. A **blank or non-string reason is rejected** (`ValueError`) — deliberate
non-prescription is a standing decision that must be recorded, not a silent skip; a non-table
`[allow]` is a `ValueError`. **Strict:** any top-level key other than `allow` is a `ValueError`
naming it, so a renamed or misplaced table never reads as an empty allowlist. This reader is the
file's guard: the factory's suite runs in its container, which does not see the root's files.
REQUIRED test, by property: `[allowed]`, a bare top-level key and an extra table beside `[allow]`
each raise.

**Tier 1 — constant literal-value sweep (precise; the gating tier):** `extract_constants(source,
source_file) -> list[ConstantGap]` AST-parses the source (`SyntaxError` → `[]`, tolerant) and, for
each module-level assignment (`Assign` or `AnnAssign`) whose target Name matches `_CONST_NAME_RE`,
extracts coverage units by value kind:
- a `re.compile("<pattern>", ...)` call, its function the attribute `re.compile` → the pattern
  string as ONE unit, `kind="regex"`. A bare `compile(...)` (the builtin, or `from re import
  compile`) is no regex: it yields no unit;
- a string `Constant` → each non-blank **stripped line** as a unit (so a multi-line constant can be
  `PARTIAL` — some lines prescribed, others not), `kind="string"`;
- a `List`/`Tuple`/`Set` of string constants → each element as a unit, `kind="collection"`.
A unit is its stripped text, and it is measured against `_MIN_UNIT_LEN` after stripping (`"500 "`
is a three-character unit); a shorter unit is dropped, and a constant left with zero units is
skipped. Numbers,
booleans, dicts, and non-`_UPPER` names are ignored.

**Tier 1b — comparison-literal sweep (gating; same precision bar as Tier 1):**
`extract_comparison_literals(source, source_file) -> list[ConstantGap]` AST-parses the source
(`SyntaxError` → `[]`) and walks the **whole tree, descending into function bodies** — unlike
Tier 1, which reads module level only. For every `Compare` node with at least one op in
`_COMPARISON_OPS`, each string operand (left or comparator, of a chain every one, whichever op
stands beside it) becomes a unit when its stripped text
reaches `_MIN_UNIT_LEN`: a string `Constant`, and each string element of a literal
`List`/`Tuple`/`Set` operand (`reason not in ("MAX_TOKENS", "LENGTH")` yields both). Units are **deduplicated per enclosing scope** and emitted as ONE `ConstantGap` per
scope with `kind="comparison"`, `name` = the nearest enclosing function's name (innermost wins for
nested functions) or `_MODULE_SCOPE`. A `def` node is the scope of everything inside it, its
decorators, defaults and annotations included; a class body and a `lambda` are no scope, so their
comparisons belong to the enclosing function or `_MODULE_SCOPE`. A gap's `lineno` is the first
contributing `Compare` in source order, the smallest line among them: never `ast.walk`'s
breadth-first order, which meets a shallow compare before an earlier nested one, and never the
first one a child-order walk visits, since the AST lists a `def`'s body before its decorators. A scope is the function NODE, not its name: two same-named
functions in one file (`A.run`, `B.run`) are two gaps, each at its own line. Scoring, suppression
(keyed on the scope name, so one allowlist entry suppresses both) and gating are identical to
Tier 1.

**Why this tier exists (`@incident: cde-41-7 Z-1`).** A string literal compared against external
output — a CLI's message, a provider's error text — is an **empirical claim about a system the
framework does not control**, not an internal choice, and it is precisely the content a promotion
deletes without trace: a fresh parent is reconstructed FROM the directives, so a literal no
directive contains cannot survive one. Tier 1 cannot see it whenever nobody hoisted it to a
module-level constant. Empirical: de-38 learned the Claude CLI's real session-limit string,
compared it inline inside a private function, never wrote it into a directive; the de-38 → de-39
promotion deleted the whole feature with **no retirement record**, and fifteen weeks later a build
stalled on a rate limit the (separately authored, fully contracted) recovery layer could not
classify. **Negation:** do NOT restrict this tier to module level, and do NOT relax
`_MIN_UNIT_LEN` for it — the tier is justified by measuring ZERO added gating findings on the
parent while catching the de-38 literal; a lower floor trades that precision away.

**Tier 2 — symbol lead generator (never a gate):** `extract_symbols(source, source_file) ->
list[SymbolLead]` collects module-level `def`/`async def` and `class` — **public AND private** —
plus public methods of those classes, each named by its bare name (`run`, never `Class.run`). Private module-level symbols get `kind="private function"` /
`"private class"`; **dunders (`__name__`-shaped, both leading and trailing `__`) are excluded** as
language protocol rather than framework content. Private *methods* stay excluded. Higher noise;
reported separately, never in the gating set. **Negation:** do NOT exclude `_`-prefixed
module-level symbols — underscore is a Python visibility convention, not evidence the framework
does not depend on the symbol. In this codebase the load-bearing orchestration functions are
private by convention (`_run_milestone`, `_invoke_with_recovery`, `_build_claude_env`), and
excluding them made the tier report **zero leads against a parent holding 57 private module-level
functions, 22 of them named in no directive** (`@incident: cde-41-7 Z-1`).

**Scoring + assembly:** `_score(units, normalized_prose)` sets `unit.covered =
_normalize(unit.text) in normalized_prose` for each. `build_report(framework_root, *, build=None) ->
PromotionGapReport` resolves the tree and its prose root, loads prose + suppressions from the
prose root, sets `prose_root` on the report, then per source file: scores each
constant extracted by **Tier 1 and Tier 1b together** (marking `suppressed`/`suppress_reason` when
its name is in the allowlist) and
appends Tier-2 leads **only when the symbol name is absent from the prose**: a substring test on the
normalized prose, as `_score`'s, so `foo` is covered by `foobar`. Each gap's and lead's `source_file`
is the file's path relative to the tree root (`str(path.relative_to(tree_root))`). Constants and symbols
sorted by `(source_file, lineno)`.

**Command — `promote gaps`:** `promote gaps [--build <name>] [--tier2] [--framework-root]` →
`build_report(root, build=...)` → render a `rich` table (**Constant / Scope**, File:Line, Kind,
Verdict [color: GAP red / PARTIAL yellow / COVERED green], Missing literal(s)) of the GAP/PARTIAL
constants, a suppressed one included with its verdict reading `GAP (suppressed)` or `PARTIAL
(suppressed)`; a summary line (`<n> gating finding(s), <m> suppressed`, `<m>` counting the
suppressed GAP/PARTIAL constants only: an allowlist entry whose constant now reads COVERED
suppresses nothing); and — only under `--tier2` — a
second table headed **`Tier 2 — symbol leads`** labelled as a lead generator, its columns Symbol,
File:Line and Kind. **Always exit 0** — a read-only report never
gates.

**Command — `promote check`:** `promote check [--build <name>] [--tier2] [--framework-root]` → the
same `build_report` and the same render as `promote gaps` (the GAP/PARTIAL table, so a failing
check lists its findings, and the summary line), then **exit 2 iff `report.has_findings`** (any
unsuppressed GAP/PARTIAL), else 0 — the gate. After the render it prints one verdict line, `check
FAILED — <n> unreviewed promotion gap(s). …` or `check PASSED — no unreviewed promotion gaps.`; it
does not raise (a gate failure is an expected exit code, not an `error:`).

`@produces: DeltaConsole/promotion.detector`
`@produces: DeltaConsole/promotion.tier1_constants`
`@produces: DeltaConsole/promotion.tier1b_comparisons`
`@produces: DeltaConsole/promotion.tier2_symbols`
`@produces: DeltaConsole/promotion.suppression`
`@produces: DeltaConsole/commands.promote_gaps`
`@produces: DeltaConsole/commands.promote_check`

### 4.2 Promotion Executor (`delta_console/steps.py`, `delta_console/promote_build.py`)

`promote build` turns a completed target build into the next parent framework, in two halves:
- **The carve** takes the REPRODUCED half: the build's tracked files, minus its run state. No path
  is ever derived from the source's location.
- **The carry** (§4.4) takes the hard assets from the parent named by `--framework-root`. It reads
  only that parent's tracked, committed files, and only through its manifest (§4.3).

The command writes only the destination it creates, and never mutates the parent.

#### 4.2.1 Step runner (`steps.py`, pure, profile-free)

- Status constants: `PASS = "PASS"`, `FAIL = "FAIL"`, `SKIP = "SKIP"`, `PLANNED = "PLANNED"`.
- `Step(name: str, run: Callable[[], str | None], readonly: bool = False)`. Property `phase`: the
  part of `name` before the first `:`.
- `StepResult(name: str, status: str, detail: str = "")`.
- `RunResult(steps: list = field(default_factory=list), dry_run: bool = False)`, with:
  - `success`: no step is FAIL;
  - `errors`: `"<name>: <detail>"` for each FAIL;
  - `status_of(name) -> str | None`.
- `selectors(steps) -> list[str]`: each distinct phase in first-seen order, then every step name.
- `run_steps(steps, *, dry_run=False, stop_after=None, resume_from=None, on_step=None) -> RunResult`:
  - Selectors resolve against the step name or the phase. `resume_from` resolves to the FIRST
    matching step; `stop_after` resolves to the LAST.
  - An unknown selector raises `ValueError`, listing the valid selectors.
  - A window that ends before it starts raises `ValueError`.
  - Steps outside the window are `SKIP`, with detail `before --resume-from <s>` or
    `after --stop-after <s>`.
  - After a `FAIL`, every remaining step is `SKIP` with an empty detail, never dropped.
  - Under `dry_run`, a step that is not `readonly` is `PLANNED` and does not run. A `readonly` step
    runs for real.
  - A step's return value (or `""`) is its `PASS` detail. Its exception message is its `FAIL`
    detail.
  - `on_step` receives every result, in order.

`@produces: DeltaConsole/steps.runner`

#### 4.2.2 Profile constants and run state (`promote_build.py`)

- `MODULES = ("core", "orchestrator")`
- `_PROMOTED_PACKAGES = ("core", "orchestrator")`
- `_PACKAGE_DIRS = ("core", "orchestrator", "cli")`
- `_RENAME_DIRS = ("modules", "scripts")`
- `_RENAME_FILES = ("CLAUDE.md", "README.md")`
- `_RENAME_SUFFIXES = (".py", ".md")`
- `_REQUIRED_IN_SOURCE = ("docker-compose.yml", "pyproject.toml")`
- `_COMPOSE_FILE_NAMES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")`:
  the files `wire:docker_rebuild` reads its `<compose name>` from, in that order
- `_BUILD_RUN_STATE_FILES = (".ai/foreman_state.json", ".ai/RETROSPECTIVE.md")`
- `_BUILD_RUN_STATE_DIRS = (".ai/milestones/", ".ai/synthesis/")`
- `_BUILD_RUN_LOG_RE = re.compile(r"\.claude/[^/]+\.jsonl")`
- `_POETRY_TIMEOUT = 900`, `_DOCKER_TIMEOUT = 1800`, `_CONTAINER_UP_TIMEOUT = 120`
- `PROMOTED_BUILD_TRAILER = "Promoted-Build"`: the carry commit's trailer (§4.4), which
  DeltaConsoleRelease imports, never redefines

`is_build_run_state(rel: str) -> bool` is true when `rel` is in `_BUILD_RUN_STATE_FILES`, starts
with an entry of `_BUILD_RUN_STATE_DIRS`, or `_BUILD_RUN_LOG_RE.fullmatch(rel)`. That last case covers the run logs: the
foreman's `.claude/<thread_id>.jsonl` and the hook's `claude_code_events.jsonl`. `.claude/settings.json`
and `.claude/log_event.py` are scaffold text and travel, as does a `.jsonl` outside `.claude/`. **Negation:** `.ai/reports/` is NOT run state, so the carve keeps it. Whether a build's
`GATE_*_OPERATOR_PASS.md` reaches the new parent is the parent manifest's decision (an `exclude`
rule, §4.3), never the carve's.

`@produces: DeltaConsole/promote_build.run_state`
`@produces: DeltaConsole/promote_build.profile`

#### 4.2.3 Namespace rename and its independent verifier

A build scaffolded as `delta.*` vacates to `app.*`. An `app.*`-native build (no `src/delta` in any
module, `src/app` in each; `is_app_native(root: Path) -> bool` tests it) is neither moved nor
rewritten. `apply_namespace_rename(text: str) -> str` applies `_RENAME_RULES` to one text, in this
order, and `carve:rename_namespace` calls it on each target's text:

1. `re.compile(r"\bdelta\.(" + "|".join(_PROMOTED_PACKAGES) + r")\b")` → `r"app.\1"`
2. `re.compile(r"(/\s*)([\"'])delta\2")` → `r"\1\2app\2"`
3. `re.compile(r"\bsrc/delta\b")` → `"src/app"`
4. `re.compile(r"\bdelta/(" + "|".join(_PACKAGE_DIRS) + r")\b")` → `r"app/\1"`
5. `re.compile(r"(\.(?:startswith|endswith)\()([\"'])delta(\.?)\2")` → `r"\1\2app\3\2"`

`iter_rename_targets(root)` yields the files under each top-level `_RENAME_DIRS` entry whose suffix
is in `_RENAME_SUFFIXES` (sorted), then each `_RENAME_FILES` entry present at the root. It yields
regular files only, never a symlink: a write through a link can leave the destination.
`is_rename_target(rel) -> bool` is the same set for one tracked path: a root-level path is a
target when it is a `_RENAME_FILES` entry; any other when its first segment is a `_RENAME_DIRS`
entry and its suffix a `_RENAME_SUFFIXES` one. DeltaConsoleRelease §4.5 renames a build's files
through it.

**Negations:**
- Never a blanket `delta` → `app` rewrite. The Docker service `delta`, the `delta.db` filename
  and a scaffold assertion such as `include = "delta"` all keep the token.
- Never rewrite `scaffold/`, `blueprints/` or `.ai/`. The templates author `delta`-era targets, and
  `.ai/` is the historical record of what the build said.

`verify_namespace(root, paths=None) -> list[str]` parses `.py` files only, with `ast`: without `paths`, every `*.py` under `_RENAME_DIRS` that is a regular file and not a symlink, an entry that is itself a symlink never walked; given `paths` (relative to `root`), only the listed paths that are `.py` files under `_RENAME_DIRS`, regular and not symlinks, never walking a tree: an in-place promotion's tree holds ignored environments under `modules/` (DeltaConsoleRelease §4.5). A file of any other suffix (a `.md`, a module `pyproject.toml`, a `poetry.lock`) is never parsed, listed or not. It
reports each of the following as `<file>:<line>: <reason>` (an unparseable file as `<file>:
unparseable (<error>)`), the file relative to `root`:
- an `import delta` / `import delta.*` or `from delta[.*] import`;
- a `delta` read (a `Name` in load context) that no enclosing scope binds. A definition, a parameter, an assignment or `except` target, or an `as delta` alias makes `delta` that scope's own name, never the package; a plain `import delta…` binds nothing here, since it is a finding of its own. The enclosing scopes follow Python's rule: a class body's names are visible in that body, its methods' decorators and defaults included, but never inside a function or lambda nested in it, so a method reading `delta` where only its class binds it reads the package and is reported;
- an unparseable file;
- a string constant containing `delta/` or `/delta`;
- the constant `"delta"` as an operand of a `/` join, or as a positional argument of a method call.

Any other `"delta"` constant is the service name, and is left alone. A method call is a call whose
function is an attribute (`mod.startswith("delta")`). **Negations:**
- a `"delta"` argument of a plain function call is the service name and is never reported:
  `run_in_container("delta", "pytest")` and `_docker("compose", "ps", "-q", "delta")` are clean;
- the verifier must not share a mechanism with the rewrite. It is an AST walk, never the rename
  regexes re-run.

`@produces: DeltaConsole/promote_build.namespace_rename`
`@produces: DeltaConsole/promote_build.namespace_verify`

#### 4.2.4 The step list (`build_steps(source, dest, parent=None) -> list[Step]`)

- **Without a `parent`:** 11 `carve:`, 6 `wire:` and 1 `seal:` steps, in the table's order.
- **With a `parent`:** the same steps plus `carve:check_carry` and the `carry:` phase (§4.4).
- **Read-only:** exactly three steps, `carve:validate_source`, `carve:check_destination` and
  §4.4's `carve:check_carry`. Every other step, each `carry:` step included, is not read-only, so a
  dry run plans it.

| step | behaviour |
|---|---|
| `carve:validate_source` | The source is a directory with `.git`; if `.git` is missing, a `FileNotFoundError` explains that the carve copies TRACKED files. Every `_REQUIRED_IN_SOURCE` file is present, and each `MODULES` entry, by name, has `modules/<m>/src/delta` or `modules/<m>/src/app`: the check iterates `MODULES`, never the directories `modules/` happens to hold, so a source with no `modules/` at all, or one module missing, is refused (`FileNotFoundError` naming each missing `modules/<m>/src/delta (or src/app)`). |
| `carve:check_destination` | `FileExistsError` if the destination path is taken, a broken symlink included (`os.path.lexists`, never `exists()`, which follows the link); `FileNotFoundError` if its parent doesn't exist. |
| `carve:copy_tree` | Creates the destination with `mkdir(parents=True)`, never `exist_ok`: a resume that skips `carve:check_destination` still refuses an existing destination before it writes. A failure after the `mkdir` removes the destination this step created, and only it, then re-raises, so `--resume-from carve:copy_tree` starts clean; a destination that existed before the step is never removed. Copies every `git ls-files -z` path except run state (§4.2.2), with mode bits masked by `0o777`, plus `.env` when present (it is git-ignored). A tracked path absent from the source's working tree (deleted, not yet committed) is skipped, never an error. A tracked symlink is written as a symlink with the same target text (`os.readlink`), never the bytes it points at, whether it points at a file, a directory or nothing. With a parent, §4.4 decides what it withholds and what it takes from the parent. Detail: `<n> tracked files[ + .env]; <k> build run-state file(s) skipped`, `<n>` the tracked paths written to the destination: never a run-state path, a withheld one, or one absent from the working tree. |
| `carve:move_packages` | Moves `modules/<m>/src/delta` to `app`, or does nothing for a native build. `FileExistsError` if both exist. |
| `carve:rename_namespace` | Applies §4.2.3 to `iter_rename_targets`, or does nothing for a native build. |
| `carve:rewrite_pyproject` | In the root and module `pyproject.toml`: `{include = "delta"` → `{include = "app"`; a `name` key whose whole value, quoted, is the source name → the destination name, by `re.sub(r"^(\s*name\s*=\s*)([\"'])" + re.escape(source_name) + r"\2[ \t]*$", …, flags=re.M)` with a callable replacement, never a replacement of the source name throughout the text, since a source named `src`, `app` or `core` would rewrite `from = "src"` or `modules/core/src`; and `{{PROJECT_NAME}}` → the destination name. REQUIRED tests: §7.1 executor properties 4 (k) and 20. |
| `carve:rewrite_env` | `HOST_PROJECT_ROOT=<dest>` only, written literally (a `\` in the destination is itself, never a regex group reference) over the line `.env` already has; the key is not added when `.env` lacks it, and every other line (a `LANGCHAIN_PROJECT` one among them) travels unchanged. It passes with `HOST_PROJECT_ROOT repointed to <dest>`; with no `.env`, with `no .env — nothing repointed`. A `.env` with no `HOST_PROJECT_ROOT` line passes with `no HOST_PROJECT_ROOT line in .env — nothing repointed`, writes nothing, and never claims `HOST_PROJECT_ROOT repointed`. A `.env` that is a symlink, dangling or not, is skipped the same way, `.env is a symlink — skipped, nothing written through it`, and nothing is written through it: no write leaves the destination. |
| `carve:rewrite_compose` | `name: "<dest name>"`, written literally as in `carve:rewrite_env` over an existing `name:` line, and none is added; every occurrence of the source path → the destination path. If the text holds no `:/app/data` (the substring, so the factory's own `${HOST_PROJECT_ROOT}/data:/app/data` counts as a mount), inserts `- <dest>/data:/app/data` before the docker-socket line at the same indent; testing for `<dest>/data:/app/data` instead would write a second mount into every factory parent. REQUIRED tests: §7.1 executor property 4 (j) and (n). With no socket line, the detail carries a `WARNING` and the step still passes. `FileNotFoundError` with no compose file. A `docker-compose.yml` that is a symlink is skipped, its detail naming the symlink, and nothing is written through it. REQUIRED test: §7.1 executor property 18. |
| `carve:rewrite_gitignore` | Removes every line that is exactly `poetry.lock`, since a parent commits its locks. With no `.gitignore` it passes and writes none. |
| `carve:verify_namespace` | `RuntimeError` on any §4.2.3 finding, showing the first eight. |
| `carve:git_init` | `git init -b main`, `git add -A`, commit `feat: promote <source name> to <dest name>`: a fresh history. |
| `wire:host_poetry_install` | `poetry install --no-interaction` in the destination, run with `_host_env()`: the caller's environment minus `VIRTUAL_ENV` and `POETRY_ACTIVE`, with every `PATH` entry naming the activated venv's `bin/` removed, compared by `os.path.normpath` (`<venv>/bin/` and `<venv>/./bin` are that entry; `<venv>/binaries` is not). An activated venv otherwise makes Poetry use that venv and its Python instead of creating the destination's own environment. REQUIRED test: §7.1 executor property 9. |
| `wire:docker_rebuild` | `docker compose down`, then `up -d --build` (each `timeout=_DOCKER_TIMEOUT`), then polls `["docker", "ps", "--filter", "label=com.docker.compose.project=<compose name>", "--filter", "label=com.docker.compose.service=delta", "--format", "{{.Status}}"]` every 2 s until its stripped stdout starts with `Up`, for up to `_CONTAINER_UP_TIMEOUT`; `<compose name>` is the `name:` value of the first of `_COMPOSE_FILE_NAMES` in the destination that is a file and holds a non-empty one, else the destination's directory name: a file with no `name:`, or an empty one, is passed over and the search goes on to the next name. A quoted value is what lies between its quotes; an unquoted one is cut at ` #` and stripped. The container is named by its two compose labels, each an exact match, never by `name=`, which docker matches as a substring: `name=de-99-delta` also shows a leftover `xde-99-delta-1`, and the poll would pass on another stack's container. Without `--format` the output starts with the table header and never reads `Up`. A probe that exits non-zero is not `Up`, whatever it prints, and the poll goes on. The poll is the helper `poll_container_up(root: Path, timeout: int = _CONTAINER_UP_TIMEOUT) -> bool`, `True` on `Up` and `False` when a probe times out or the bound runs out; the step raises `RuntimeError` when it is `False`, and §4.4's restart calls the same helper. Each probe runs with `stdin` closed, `_compose_env(dest)` and a subprocess timeout of what is left of `_CONTAINER_UP_TIMEOUT`; a probe that times out ends the poll as not `Up`. REQUIRED tests: §7.1 executor properties 11 and 19. |
| `wire:container_poetry_core`, `wire:container_poetry_orchestrator` | `run` gets the argv list `["docker", "compose", "exec", "-T", "delta", "bash", "-c", "cd /app/modules/<m> && poetry install --no-interaction"]`, never a shell string; `run` closes its `stdin`. Every Poetry step, host or container, and every container exec (the imports, §4.4's directive count) runs with `timeout=_POETRY_TIMEOUT`. |
| `wire:verify_host_import` | `poetry run python3 -c "import app.core; import app.orchestrator; print('OK')"`, run with `_host_env()` (§7.1 executor property 9). |
| `wire:verify_container_import` | The same import, `run` getting the argv list `["docker", "compose", "exec", "-T", "delta", "python3", "-c", "import app.core; import app.orchestrator; print('OK')"]`, never a shell string |
| `seal:commit_lockfiles` | Stages only those of `poetry.lock` and `modules/<m>/poetry.lock` (each `MODULES` entry) that exist, with `git add -- <present>`: never `-f`, and never a pathspec for an absent lockfile, which makes `git add` fail. Commits `chore: add poetry.lock files from promotion` when anything is staged. Details: `no lockfiles present — nothing to commit`, `lockfiles already committed — no change`, or `committed <n>: <staged paths>`, the paths in `git diff --cached --name-only` order joined with `", "`. REQUIRED test: §7.1 executor property 12. |

**The rewrites as text.** `carve:rewrite_pyproject`, `carve:rewrite_compose` and
`carve:rewrite_gitignore` each read the file, apply a pure function and write the result:
`rewrite_pyproject_text(text, source_name, dest_name) -> str` for each of `PYPROJECT_PATHS =
("pyproject.toml", "modules/core/pyproject.toml", "modules/orchestrator/pyproject.toml")` (one per
`MODULES` entry) that exists; `rewrite_compose_text(text, source, dest, name: str | None = None) ->
tuple[str, list[str]]`, the text and the step's notes, its `name:` line naming `name` when given,
else `Path(dest).name`; `rewrite_gitignore_text(text) -> str`. DeltaConsoleRelease §4.5
writes a build's files through the same three functions, passing the manifest's `name`; the
steps' details are unchanged. The carve passes no `name` and never reads one: its destination
is a new tree beside the parent, and the parent's distribution name would give two stacks one
compose project name.

**The steps' helpers, reused by DeltaConsoleRelease §4.5.** Each of these is a module-level
function of `promote_build.py` that its step calls, never a body inlined into the step, and
DeltaConsoleRelease imports each by this name:
- `apply_namespace_rename(text: str) -> str` (§4.2.3), per file for `carve:rename_namespace`;
- `validate_source(source: Path) -> str`, the body of `carve:validate_source`, its detail returned;
- `is_app_native(root: Path) -> bool` (§4.2.3);
- the wire: `host_poetry_install(dest: Path) -> str`, `docker_rebuild(dest: Path) -> str`,
  `container_poetry_install(dest: Path, module: str) -> str` (one call per `MODULES` entry, for
  `wire:container_poetry_<m>`), `verify_host_import(dest: Path) -> str` and
  `verify_container_import(dest: Path) -> str`, each the body of its `wire:` step, its detail
  returned.

**Public because another directive uses them.** Every name of this directive that another
directive imports or replaces is public, with no leading underscore, and tagged here or in its own
section (DeltaConsoleRelease §8.2 lists each): `MODULES` and `PYPROJECT_PATHS` (§4.2.2), the
helpers above, `MANIFEST_FILENAME` (§4.3), and the shared runner `run` and the poll
`poll_container_up(dest)`, which DeltaConsoleRelease's tests replace. Every other module-level
helper stays private.

**Every `docker compose` call runs in the destination (`cwd=dest`), with `_compose_env(dest)`:** the
caller's environment with `HOST_PROJECT_ROOT` set to the destination, resolved. Compose finds its
file from the cwd, so a call made elsewhere would act on another tree's stack. This covers
`wire:docker_rebuild`'s `down` and `up`, the `wire:container_poetry_*` and `wire:verify_container_import` execs, and §4.4's
`carry:restart_container` restart and exec. Compose reads `${HOST_PROJECT_ROOT}` from the process
before the destination's `.env`, so with the caller's value the new parent's container would mount
another tree at `/app`, and its installs and imports would pass against the old parent. Core's
`compose_up` pins the variable for the same reason. REQUIRED test: §7.1 executor property 10.

**No executor subprocess runs without a timeout.** `docker compose down`, `up -d --build` and
§4.4's `restart delta` take `_DOCKER_TIMEOUT`; every Poetry step and every container exec
`_POETRY_TIMEOUT`; the poll's probe what is left of `_CONTAINER_UP_TIMEOUT`; every other
subprocess, each `git` call the carve, the seal and the carry make through `_git`,
`timeout=120` (`tracked_paths`' `git ls-files -z`, which the gate and the plan call, keeps §4.3's
`_GIT_TIMEOUT`). The shared runner is `run(cmd: list[str] | str, *, timeout: int, cwd: Path |
None = None, env: dict[str, str] | None = None, shell: bool = False) -> str`, returning the
stripped stdout. It takes its timeout from each caller, with no default, so a new call cannot fall back
to a value nobody chose. Every executor subprocess runs with `stdin` closed
(`subprocess.DEVNULL`), set inside `run` and never a parameter a caller passes, so a child that
would prompt fails instead of waiting on the operator. REQUIRED tests: §7.1 executor properties 14 and 17.

**A failed subprocess fails its step.** On a non-zero exit `run` raises ``RuntimeError(f"`{cmd}`
exited {returncode}: {tail}")``, `{cmd}` the argv joined with single spaces (a shell string as
given) and `{tail}` the last 400 characters of the stripped stderr, or of the stripped stdout when
stderr is blank. It never returns a failed result for its caller to check. REQUIRED test: §7.1
executor property 15.

`promote(source, dest, *, dry_run=False, stop_after=None, resume_from=None, on_step=None,
parent=None) -> RunResult` resolves the source and the parent, expands `~` in the destination,
and makes a relative destination absolute once, on entry, against the working directory,
lexically (`Path(os.path.abspath(dest))`: `.` and `..` collapsed, no link followed, never
`.resolve()`); an absolute one is used as given. Either way a destination that is a broken symlink
reaches `carve:check_destination` as the link. Every step
takes that one path. It then runs `build_steps(source, dest, parent)` through `run_steps`. REQUIRED test: §7.1
executor property 13.

`@produces: DeltaConsole/promote_build.carve`
`@produces: DeltaConsole/promote_build.wire`
`@produces: DeltaConsole/promote_build.seal`
`@produces: DeltaConsole/promote_build.subprocess`

#### 4.2.5 Command: `promote build`

`promote build --from <build> --to <dest> [--dry-run] [--stop-after <s>] [--resume-from <s>]
[--framework-root]`.
- **`--from`:** a value containing the path separator, starting with `~`, or absolute is a path,
  with `~` expanded (`Path(raw).expanduser()`). Any other value is a build name under
  `<framework root>/data/`.
- **`--to`:** the destination, with `~` expanded; `promote` resolves a relative one (§4.2.4).
- **Parent:** §4.4. The framework root is resolved on every run, a path `--from` included, since
  it is the parent; with none, the root error exits 2.
- **Rendering:** each step prints as it completes, with status colours PASS green, FAIL red,
  SKIP dim and PLANNED cyan.
- **Exit codes:**
  - Failure returns 2, with a hint to re-enter with `--resume-from <step>`; a dry run with a
    `FAIL` step included.
  - `promote`'s `ValueError` (an unknown selector, an empty window) is not caught by the handler: it
    reaches `main`'s error boundary (`error: …` on stderr, exit 2), with no hint.
  - A dry run with no `FAIL` returns 0 and writes nothing.
  - Success returns 0.

`@produces: DeltaConsole/commands.promote_build`

### 4.3 Hard-Asset Manifest (`delta_console/assets.py`)

The parent's classification of every tracked file. **Default-deny:** a tracked path no rule
matches is a finding. The manifest is `hard-assets.toml` at the framework root: an ordered
`[[rule]]` array, where the FIRST rule whose pattern matches a path classifies it. Pure apart from
one `git ls-files` call, and `rich`-free.

**Constants:**
- `MANIFEST_FILENAME = "hard-assets.toml"`
- `_PROMOTE_ACTIONS = ("carry", "archive", "drop", "exclude")`
- `_SOURCES = ("build", "parent")`
- `_RULE_KEYS = frozenset({"paths", "promote", "source", "publish", "docs", "reason"})`
- `PUBLISH_PLAN = "plan"`
- `_REPRODUCED_PREFIXES = ("modules/",)`
- `_GIT_TIMEOUT = 60`

**A rule's keys:**

| key | required | meaning |
|---|---|---|
| `paths` | yes | a non-empty list of non-blank patterns |
| `promote` | yes | what promotion does when the path exists only in the parent: `carry` (copied forward), `archive` (left in the retiring generation), `drop` (debris). `exclude` applies whichever tree holds the path: the new parent keeps neither copy, so the carry also removes the build's (§4.4) |
| `source` | no (default `"build"`) | which side wins when both trees hold the path |
| `publish` | no (default undecided) | `true`, `false` or `"plan"` (`PUBLISH_PLAN`); consumed by the public projection, which publishes a `"plan"` path as the build's plan commit holds it (DeltaConsoleRelease §4.3) |
| `docs` | no (default `false`) | `true` or `false`; `true` only on a rule with `source = "parent"` and `publish = true`: its paths are docs paths, which a docs release publishes without a build (DeltaConsoleRelease §4.3) |
| `reason` | yes | a non-blank statement of why the path earns its outcome. An unreviewed tree's reason says so (`"carried pending review"`); it never offers an unchecked justification. |

**Dataclasses:**
- `AssetRule(index: int, paths: list[str], promote: str, reason: str, source: str = "build",
  publish: bool | str | None = None, docs: bool = False)`; `index` is 1-based, in file order.
- `AssetFinding(kind: str, subject: str, detail: str)`, where `kind` ∈
  `{"unclassified", "stale", "reproduced"}`.
- `AssetReport(tree_root: Path, rules: list = field(default_factory=list), matches: dict =
  field(default_factory=dict), findings: list = field(default_factory=list), tracked: int = 0)`,
  with `has_findings -> bool`. `matches` maps a rule index to the paths it is first match for, with
  a key for every rule: a rule that matches nothing holds `[]`, so the rules table's Matched count
  reads `matches[rule.index]` for each rule.

**Functions:**
- `match_path(pattern, path) -> bool` matches segment by segment on `/`. A whole `**` segment
  matches zero or more segments; every other segment uses `fnmatch.fnmatchcase`, so `*`, `?` and
  `[...]` never cross a `/`. So `docs/**` matches `docs/a.md` and `docs/x/y.md` but not
  `docsx/a.md`, and `*.md` matches only a root-level file.
- `load_manifest(tree_root) -> list[AssetRule]`:
  - `FileNotFoundError` if `hard-assets.toml` is absent; `ValueError` if it is not valid TOML
    (`tomllib`'s error is one). A manifest with no `[[rule]]` loads as no rules.
  - `ValueError`, naming `rule <index>`, for: an unknown key, a missing or empty `paths` (or one
    that isn't a list of non-blank strings), a missing or unknown `promote`, an unknown `source`, a
    `publish` that is neither a boolean nor `"plan"` (`` `publish` must be true, false or "plan" ``),
    a `docs` that is not a boolean (`` `docs` must be true or false ``), `docs = true` on a rule
    whose `source` is not `"parent"` or whose `publish` is not `true` (`` `docs = true` needs
    source = "parent" and publish = true ``), and a missing or blank `reason`.
  - `ValueError` for a top-level key other than `rule` and `satellite`, or a `rule` that is not an
    array of tables. A `[satellite]` table is read by DeltaConsoleRelease §4.1, never here: a
    framework repository promoted in place holds one, and its rules are still checked here.
  - A reason is stored stripped.
  - The rule checks are `parse_rules(raw_rules) -> list[AssetRule]`, which `load_manifest` calls
    on the `rule` value and a satellite's manifest shares (DeltaConsoleRelease §4.1).
- `has_satellite_table(tree_root) -> bool`: true when the manifest, read with `load_manifest`'s
  checks, holds a `satellite` key whose value is a table. Such a manifest is judged by the
  **satellite profile** below.
- `classify(paths, rules) -> dict[str, AssetRule | None]`: the first rule with a matching pattern,
  or `None`.
- `tracked_paths(tree_root) -> list[str]`: `git ls-files -z` in the tree, sorted.
  `FileNotFoundError` if the tree itself has no `.git` (a directory, or a worktree's file), so a
  subdirectory of a larger repository is refused; `RuntimeError` if git fails: a non-zero exit, a
  timeout (`_GIT_TIMEOUT`) or a git that cannot be launched (an `OSError`), never a
  `TimeoutExpired` or a `FileNotFoundError` of its own. Untracked files are
  never classified.
- `check_assets(framework_root) -> AssetReport` loads, lists and classifies, then reports in this
  order:
  - `unclassified` for each tracked path no rule matches;
  - `reproduced` for each path under `_REPRODUCED_PREFIXES` whose first match has
    `source = "parent"` or `promote = "exclude"`, with the detail `rule <n> makes the parent win
    inside the reproduced half` or `rule <n> excludes a path inside the reproduced half`; a rule
    that is both gives one finding, with the exclude detail. A `carry` rule with the default source is NOT a finding there: it brings a
    parent-only file the build never writes into the next parent, and a build that writes the same
    path keeps its own copy;
  - then `stale` for each rule that is first match for no tracked path, whether unmatched or wholly
    shadowed by earlier rules — except a `promote = "drop"` or `promote = "exclude"` rule, which
    exists for paths a build produces and so may match nothing in a parent. A stale finding's
    `subject` is `rule <n>`, its index: it has no path. An `unclassified` or `reproduced` finding's
    subject is its path.
- **The satellite profile.** When `has_satellite_table`, `check_assets` changes two findings and
  nothing else (DeltaConsoleRelease §4.1 owns the profile's shapes: a build-owned rule is
  `drop`/`build`, a repository-owned one `carry`/`parent`):
  - a path under `_REPRODUCED_PREFIXES` whose first match is a `carry` rule with `source =
    "parent"` is NOT `reproduced`: it is the profile's only form for a repository-owned file inside
    the build's half, such as a parent-only test no build writes. Every other `reproduced` case
    stands, `promote = "exclude"` and a `source = "parent"` rule of any other action included;
  - `stale` is only a rule that is first match for no tracked path while some tracked path matches
    one of its patterns (wholly shadowed), with the detail `every tracked path the rule matches is
    first matched by an earlier rule`. A rule no tracked path matches is not stale: a
    repository-owned rule may exist for a path only a build holds, such as a build's run log. A
    `drop` or `exclude` rule is never stale under this profile either, wholly shadowed or not.

**Negations:**
- Do NOT classify by directory prefix alone or with a `*` that crosses `/`. Pattern semantics are
  the matcher above.
- Do NOT let a later rule override an earlier one. First match wins, so order is policy.
- Do NOT accept `source = "parent"` or `promote = "exclude"` inside the reproduced half: the
  build's code is the build's. The satellite profile's `carry`/`parent` rule is the one exception.

**Command — `promote assets [--framework-root]`** renders two tables:
- the rules: #, Paths, Promote, Source, Publish (`yes` / `no` / `—`), Matched (count), Reason;
- the findings, when there are any: Finding, Subject, Detail.

§4.4 adds `--from <build>`, the carry preview.

Then it prints `<n> tracked path(s), <m> rule(s), <k> finding(s).`. It returns **2** with
`assets FAILED` when there is any finding, and 0 with `assets PASSED` otherwise. A malformed or
missing manifest raises, and Core's error boundary reports it.

`@produces: DeltaConsole/assets.manifest`
`@produces: DeltaConsole/assets.matcher`
`@produces: DeltaConsole/assets.default_deny`
`@produces: DeltaConsole/commands.promote_assets`

### 4.4 Hard-Asset Carry (`assets.py` plan, `promote_build.py` steps)

The final `carry` phase of `promote build`: it copies the parent's hard assets into the new
parent, as the parent's manifest says, in one commit that names the parent commit it copied.

**The steps.** `promote build` always passes the resolved framework root as `parent`, so the
command always carries. With a `parent`, `build_steps` returns 12 `carve:`, 6 `wire:`, 1 `seal:`
and 3 `carry:` steps, in this order: the §4.2.4 steps keep their names and their order, and
`carve:check_carry` is inserted third, after `carve:check_destination`, and read-only; the list ends with `carry:copy_assets`, `carry:restart_container`, then §4.5's
`carry:check_references`. No `carry:` step is read-only.

**The plan (`assets.py`).** `CarryPlan(carry, archive, drop, exclude, parent_wins, build_kept: list =
field(default_factory=list) each, shared_same: int = 0, remove: list[str], case_collisions:
list[tuple[str, str]])`, with `summary() -> str` rendering `carry <n>, archive <n>, drop <n>,
exclude <n>, remove <n>; shared: <n> parent wins, <n> build kept, <n> identical; <n> case
collision(s)`.

`plan_carry(parent_root, rules, parent_paths, other_root, other_paths, *, other_file=None) ->
CarryPlan` classifies each parent path (§4.3) and places it:
- **Under a `promote = "exclude"` rule, in either tree or both:** `exclude`, sorted. Neither copy
  reaches the new parent. A path under `_REPRODUCED_PREFIXES` raises `ValueError` naming the rule
  and the path, including a build-only one that `check_assets` cannot see.
- **Not in `other_paths`:** the list named by the rule's `promote`.
- **In both:**
  - identical content counts as `shared_same`, the other copy read at `other_file(path)`, or at
    `other_root / path` when `other_file` is `None`. Two regular files are identical by bytes.
    A symlink travels as a link, so it is identical only to a link with the same target text
    (`os.readlink`), never by the bytes it reaches: a link and a file are never identical, and
    neither are two links whose different targets hold the same bytes. An absent copy (a tracked
    file deleted from either working tree and not committed) is identical to nothing and is never
    an error: the path goes by its rule's `source`, below, and a build copy so absent is skipped by
    `carve:copy_tree` (executor property 5);
  - otherwise the path goes to `parent_wins` when the rule's `source` is `"parent"`, and to
    `build_kept` otherwise.
- **Unclassified:** an unclassified parent path raises `ValueError`.
- **Only in `other_paths`, under a `promote = "carry"`, `source = "parent"` rule:** `remove`. The
  parent is authoritative for a parent-source tree, deletions included: a file the parent retired
  after the build was scaffolded must not come back with the build. A build-only path under any
  other rule is untouched.
- **A parent path and an other path that differ only by letter case:** the pair
  `(parent path, other path)` in `case_collisions`. On a case-insensitive filesystem they are one
  file, so the carry would silently overwrite one with the other.

The OTHER tree is the new parent at carry time, and the build itself for a preview.

**The carved path set (`promote_build.py`).** `carved_paths(source) -> list[str]` predicts what the
carve will produce, so the plan exists before the new parent does: the source's tracked files
minus run state (§4.2.2), with `modules/<m>/src/delta/` mapped to `src/app/` for a `delta.*`
build. Sorted. `carved_file(source) -> Callable[[str], Path]` is its inverse for reading bytes: a
carved path's file in `source`, so a `delta.*` build's `modules/<m>/src/app/<rest>` is read at
`modules/<m>/src/delta/<rest>`. Every plan against the build (`carve:copy_tree`'s,
`carve:check_carry`'s and the `promote assets --from` preview) passes `other_file=carved_file(source)`.

**`carve:copy_tree` with a parent** runs the gate again, plans the carry against the build
(`carved_paths`) and never copies a build copy the carry would replace: a carved path in the plan's `exclude`
or `remove` is not copied, and one in its `parent_wins` is copied from the parent. Its §4.2.4 detail
continues `; <m> left out by <parent dir name>'s manifest; <p> taken from <parent dir name>`: `<m>`
counts the build's carved paths so withheld (a parent-only path in `exclude` was never in the copy,
and is not counted), and `<p>` the paths copied from the parent.

**The gate.** It runs in `carve:check_carry` and again at the start of `carry:copy_assets`:
- `check_assets(parent)` must have no findings, else `RuntimeError`.
- `git status --porcelain --untracked-files=no` in the parent must be empty, else `RuntimeError`
  naming uncommitted changes and the changed paths. The commit names the parent's HEAD, so it must carry exactly that.

`carve:check_carry` then previews `plan_carry` against the source and `carved_paths(source)`. Any
`case_collisions` raise `RuntimeError` naming the pairs (rename one side, then re-run). Its detail
is `<n> rule(s); preview against <build>: <summary>`, where `<build>` is the source's directory
name (`source.name`), never its path. It runs third so a bad manifest or a dirty
parent fails before the wire phase. It is report-only about one case: when a `parent_wins` path was
changed by a build commit after the build's first commit (a path a later commit first added
included), the detail ends `; the parent's copy
replaces <n> file(s) the build edited after scaffolding: <paths>`. The changed paths are read with
`git log -z --format= --name-only <root commit>..HEAD` in the build, split on NUL, (`<root commit>` from `git
rev-list --max-parents=0 HEAD`), each taken as its carved name as `carved_paths` maps it, and
`<paths>` lists the matching `parent_wins` paths sorted and joined with `", "`.

**The carry (`carry:copy_assets`).**
1. Plan against the destination's own tracked files; any `case_collisions` raise `RuntimeError`.
   `git rm -q -- <paths>` for the `remove` paths plus the `exclude` paths the destination holds,
   when there are any. Each path is passed as a literal pathspec, `:(literal)<path>`: a bare
   `docs/[ab].md` is a glob that also matches the shared `docs/a.md`, which `git rm` would delete
   and the carry commit.
2. Copy each `carry` and `parent_wins` path from the parent, keeping mode bits masked by `0o777`.
   A symlink is carried as a link with its target text, as in `carve:copy_tree`. A destination
   path is unlinked before it is written, so no write goes through a link the build left there.
3. `git add -u`, then `git add -f -- <carry paths>`, each a `:(literal)` pathspec as in step 1,
   when there are any. The `-f` is because the parent tracks them, whatever the carried
   `.gitignore` says; a glob pathspec under `-f` would also force-add an ignored local file its
   characters match.
4. Read the staged `A`, `M`, `T` and `D` entries from `git diff --cached --name-status --no-renames -z`, each entry a status and a path, NUL-separated. Without `-z` git C-quotes a non-ASCII or quote-needing path, which then matches no rule and names no file. With rename detection on, a removed file and a similar carried one would be paired as one `R` entry and drop out of both counts. A `T` (typechange: the destination held a link where the parent's file now stands) is an overwrite, counted and listed with the `M` entries; read as neither, a carry whose only change it is would return `nothing to carry` and leave it staged. If there are none **and** HEAD already carries `Promoted-Build: <build>` (`git log -1 --format=%(trailers:key=Promoted-Build,valueonly)`), return `nothing to carry — <summary>` and commit nothing.
5. Otherwise commit, with `--allow-empty` so that a carry with nothing staged still marks the
   promotion, with the subject `chore: carry the hard assets forward from <parent dir
   name>@<parent short sha>`. The body:
   - a first line, `Manifest hard-assets.toml: <A> carried, <n> archived, <n> dropped, <X> excluded,
     <D> removed; <M> parent wins, <n> build kept.`. `<n> archived`, `<n> dropped` and `<n> build
     kept` are `len(plan.archive)`, `len(plan.drop)` and `len(plan.build_kept)` of step 1's plan,
     the counts the preview prints: an archived or dropped path is a parent-only path under its
     rule. A path both trees hold under an `archive` or `drop` rule is shared (identical, a parent
     win or build kept), the new parent holds it, and it is never counted archived or dropped: the
     count is never the manifest's `archive` or `drop` rules matched over the parent's tracked
     paths. REQUIRED test: §7.1 carry property 3 (j). The staged `D` entries are split by rule:
     those whose first match is an `exclude` rule are excluded, the rest removed. `<X>` is the number
     of distinct paths in the union of the excluded `D` entries and the parent's own `exclude`
     paths (the parent's tracked paths whose first matching rule is `exclude`): a path that is both
     counts once. Splitting by rule, not by
     the fresh plan, is what keeps a resumed carry's lists whole;
   - each non-empty list of paths the new parent holds, as a bulleted section headed
     `Parent wins (overwrote the build's copy):` (from the staged `M` and `T` entries) or
     `Build kept (differs from the parent; the build's copy stays):`. An archived, dropped,
     excluded or removed path is counted on the first line and never named.

   The message is laid out as the subject, a blank line and the first line, then each non-empty
   section after a blank line: its heading on one line, then one `- <path>` line per path, the
   first directly under the heading with no blank line between (`Parent wins (overwrote the
   build's copy):` then `- docs/shared.md`); last,
   after a blank line, the trailer `Promoted-Build: <build>`, `<build>` the source build's
   directory name. It marks the promotion point `promote release` finds (DeltaConsoleRelease
   §4.3), as a satellite's promotion commit does; no other commit `promote build` makes carries
   it. The
   step's detail is `committed from <parent dir name>@<parent short sha>: <A> carried, <M> parent
   wins`.

**The carry re-runs safely.** A resume after a failure anywhere in the step stages what the first
attempt copied. That is why staging reads the tree (`add -u`) and the parent-wins list reads the
index, never the fresh plan, which sees an already-copied overwrite as identical. A second carry
after a successful one finds nothing to do.

**The restart (`carry:restart_container`).** Both its `docker compose` calls, the restart and
the exec, run with `_compose_env(dest)` (§4.2.4). `docker compose restart delta`
(`timeout=_DOCKER_TIMEOUT`) in the new parent, then
`poll_container_up(dest)`, the `wire:docker_rebuild` poll, reused (`RuntimeError` if it is
`False`). A mounted directory
the carry recreates stays stale in a running container, so:
- when the new parent holds `.ai/_directives/`, the count from the exec whose argv list `run` gets,
  `["docker", "compose", "exec", "-T", "delta", "sh", "-c", "ls -A /app/.ai/_directives | wc -l"]`
  (never a shell string), must EQUAL the number of entries on the host,
  hidden entries included, as `ls -A` counts them (every entry `iterdir()` yields).
  A lower or a higher count raises `RuntimeError` naming both counts. An output that is not an
  integer once stripped, an empty one included, raises `RuntimeError` naming the output (its
  `repr`), never a bare `ValueError` from `int()` and never a count of 0. Detail: `container
  restarted; it sees all <n> entries of .ai/_directives`;
- when it does not, no count is taken. Detail: `container restarted`.

**The carry preview (`promote assets --from <build>`).** `--from` resolves as `promote build
--from` does. With no findings, the plan is computed before anything prints; then, after the two
tables and before the summary line, the command
prints a heading naming the source, `Carry preview — into a parent carved from <source>`, then
the plan against the build: its summary, then each non-empty group (carry, archive, drop,
exclude, remove, parent wins, build kept, case collisions) with its count and up to 20 paths,
followed by `… +<n> more`. A preview that raises (a missing build, `plan_carry`'s `ValueError`)
is not caught by the handler: it reaches `main`'s error boundary (`error: …` on stderr, exit 2),
never a message on stdout. REQUIRED test, by property: a preview whose plan raises exits 2 with
the error on stderr and nothing on stdout.

REQUIRED tests: §7.1 carry properties 9 (exclude), 12–14 (remove, case collision,
`--no-renames`) and 16 (literal pathspecs).

**Negations:**
- Do NOT read an untracked parent file, or the parent's working-tree edits. A dirty parent is
  refused.
- Do NOT gate only at the top of the carve. `--resume-from carry` skips that step, so the carry
  step gates itself.
- Do NOT plan the parent-wins section of the message from the plan. After a resume it would be
  empty.
- Do NOT commit, in any commit of the new parent, a build copy the carry would delete or replace,
  and do NOT name in a commit message a path the new parent does not hold. The carve withholds or
  replaces them, and the carry's message counts them.

`@produces: DeltaConsole/assets.carry_plan`
`@produces: DeltaConsole/promote_build.carved_paths`
`@produces: DeltaConsole/promote_build.carry_gate`
`@produces: DeltaConsole/promote_build.carry`

### 4.5 Dangling-Citation Report (`delta_console/references.py`)

**Report-only.** It lists Markdown citations to files the tree does not hold, so that a carry,
archive or replication decision shows what it left dangling. It never gates, and both the step
and the command always succeed. It is `rich`-free; file reads and `tracked_paths` are its only I/O.

**Constants:**
- `_SCANNED_SUFFIX = ".md"`
- `_CITED_TREES = (".ai", "docs", "blueprints", "scaffold", "scripts", "modules")`
- `_PATH_RE = re.compile(r"(?<![\w/.<>{}*$~-])((?:" + "|".join(re.escape(t) for t in
  _CITED_TREES) + r")/" r"[\w./-]*\.(?:md|py|toml|json|ya?ml|txt))(?![\w/<>{}*$-])")`
- `_NAME_RE = re.compile(r"(?<![\w/.<>{}*$~-])([A-Z][A-Z0-9]*(?:_[A-Za-z0-9-]+)*(?:\.[a-z]+)?\.md)(?![\w/<>{}*$-])")`
- `` _WIKILINK_RE = re.compile(r"(?<!`)\[\[([^\]\n]+)\]\]") ``: a `[[…]]` that opens a code span is
  code (a TOML array-of-tables header such as `` `[[rule]]` ``), never a memory link
- `_LINK_RE = re.compile(r"\]\(([^)\s]+)\)")`
- `_PLACEHOLDER_RE = re.compile(r"\.\.\.|(?<![A-Za-z])(?:N|NN|NNN|XX|xx|SDxx)(?![A-Za-z])")`
- `_RUN_STATE_NAME_RE = re.compile(r"MILESTONE_\d+(?:\.prompt)?\.md|RETROSPECTIVE\.md|INDEX\.md|SYSTEM\.md|RUNS\.md|CLEANUP\.md")`
- `_GATE_RUNS_DIR = ".ai/reports/gate_runs/"`: `deltactl gate`'s run records (DeltaConsoleCore §4.6,
  `RUNS.md`, `CLEANUP.md`, the run logs), which it writes into a build
- `_URL_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")`

**Dataclasses:**
- `Reference(source_file: str, lineno: int, kind: str, target: str)`, where `kind` ∈
  `{"path", "name", "link", "memory"}`.
- `ReferenceReport(tree_root: Path, references: list = field(default_factory=list), scanned: int
  = 0)`, with `of_kind(*kinds)` and `summary() -> str`. The summary renders `<n> dangling
  citation(s) to <t> target(s) in <f> file(s); <m> memory link(s) in <g> file(s)`; "dangling" is
  `path`, `name` and `link`. `<t>` counts distinct `(kind, target)` pairs, `<f>` the distinct
  files citing a dangling target and `<g>` the distinct files with a memory link.

**`scan_text(source_file, text, tracked, basenames) -> list[Reference]`**, in file order (by
offset), each with a 1-based `lineno`:
- **`path`:** a `_PATH_RE` match that is neither tracked nor the tail of a tracked path. A path
  ending `/<target>` resolves it, because `scripts/foreman.py` is module-relative shorthand.
- **`name`:** a `_NAME_RE` match that is no tracked file's basename. The look-behind excludes `/`,
  so a missing path is reported once, as `path`, never again as `name`.
- **`link`:** a `_LINK_RE` target, minus any `#anchor`, resolved with `posixpath` against the
  citing file's directory. It is reported when it is neither a tracked file nor a tracked
  directory prefix, with the resolved path as its `target`: two spellings of one missing file are
  one target, and one spelling cited from two directories is two. A link that escapes the tree
  is reported, its target the resolved `../…` path. An empty target or one with a URL scheme is skipped.
  A link that resolves to the tree root itself (`posixpath.normpath` gives `.`: `..` from a
  subdirectory, `.` or `./` from the root) is held: the root is the tree, and no tracked path is
  `.` or starts with `./`.
- **`memory`:** every `[[wikilink]]`. Memory is per-machine and never resolves in a tree.

**Never reported:**
- a `path` or `name` matching `_PLACEHOLDER_RE`;
- a `path` for which `is_build_run_state` is true (§4.2.2), or one under `_GATE_RUNS_DIR`;
- a `name` that `_RUN_STATE_NAME_RE` fully matches;
- a `[[…]]` that opens a code span, as `_WIKILINK_RE` reads it.

These are templates, or a target's run state, which a parent never holds.

**`find_dangling(tree_root) -> ReferenceReport`** scans every tracked `.md` file present on disk
against the tree's TRACKED files. A file on disk but untracked is not held, and citing it dangles.
The files are scanned in `tracked_paths` order (sorted), so the command's `Cited from` sites follow
it; each is read as UTF-8 with `errors="replace"`, so an undecodable byte never raises; `scanned`
counts the files read, never a tracked file absent from disk.

**The step `carry:check_references`** (last with a parent, §4.4) runs `find_dangling` on the new
parent. Like every step's `run` (§4.2.1), it returns its detail string, `<summary> — details:
deltactl promote refs --framework-root <dest>`, never a `StepResult`, and it never fails: when
`find_dangling` raises `OSError` or `RuntimeError` (the new parent is no git repository, or git
times out), the detail is `references not checked: <error> — details: deltactl promote refs
--framework-root <dest>` and the step still passes. `references` imports
`is_build_run_state` from `promote_build` at module level, so `promote_build` imports
`find_dangling` inside the step's function, never at module level.

**Command — `promote refs [--framework-root]`:**
- a table of dangling citations grouped by `(kind, target)`: Kind, Target, Citations, and Cited
  from, giving the first 3 `file:line` sites in scan order, then `+<n> more`; sorted by citation
  count, descending, then by `(kind, target)`;
- a table of files with memory links, with counts, sorted by count, descending, then by file;
- each table only when it has a row; then the summary line, always;
- **exit 0 on every scan**, whatever it finds. A tree that is not a git repository is not a scan:
  `tracked_paths`' `FileNotFoundError` goes through `main`'s error boundary (exit 2).

`@produces: DeltaConsole/references.scan`
`@produces: DeltaConsole/references.exclusions`
`@produces: DeltaConsole/commands.promote_refs`

### 4.6 Same-Named Test Report (`delta_console/same_name_tests.py`)

**Report-only.** `promote build` takes `modules/` from the build, so a build that writes a weaker
test under one of the parent's own test names replaces the parent's guard, and a walk by name
does not notice: the name is still there. This lists every such pair for the architect to read
at the promotion's preconditions. It decides nothing, writes nothing and always exits 0. It reads
test files as text through `ast.parse`, never by importing them.

**Constants:** `TEST_GLOB = "modules/*/tests/**/test_*.py"` (relative to each tree's root);
`_TEST_PREFIX = "test"`.

**Dataclasses:**
- `SameNameTest(path: str, name: str, parent_line: int, build_line: int)`, frozen: `path` is the
  tree-relative POSIX path both trees share; `name` is `test_x` for a module-level function and
  `Class::test_x` for a method of a module-level class.
- `SameNameReport(parent_root: Path, build_root: Path, differing: list = field(default_factory=list),
  compared: int = 0, shared_files: int = 0, unparsed: list = field(default_factory=list))`, with
  `summary() -> str`: `<n> same-named test(s) with a different body, of <c> compared in <f> shared
  test file(s)`, plus `; <u> file(s) not parsed` when any. `<f>` (`shared_files`) counts every
  test file both trees hold, an unparsed one included; `<c>` counts the names compared in the
  files that parsed.

**Functions:**
- `tree_test_files(root) -> dict[str, Path]`: the tree-relative POSIX path of every `TEST_GLOB`
  file under `root`.
- `normalized(fn) -> str`: `ast.dump(..., include_attributes=False)` of a copy of the function
  with every docstring inside it removed: the decorators, arguments and body, with no comment,
  formatting or line number. A docstring is the first statement of a `def`, `async def` or
  `class` body when that statement is a string constant; any other string statement is code and
  stays. A body the removal empties normalizes as `pass`, so a docstring-only test and a `pass`
  test are equal.
- `named_tests(source) -> dict[str, tuple[int, str]]`: qualified name to `(lineno, normalized)`
  for each module-level `def`/`async def` whose name starts with `_TEST_PREFIX`, and each method
  of a module-level class whose own name starts with it. The class name is not filtered: a pytest
  class is `Test*`. A name defined twice keeps its last definition. `lineno` is the node's own,
  its `def` line: a decorator above it does not move it, so a decorated test's Parent line and
  Build line name its `def`.
- `find_same_name_tests(parent_root, build_root) -> SameNameReport`: for each test file both trees
  hold, in path order, compares each name both define and lists it when the two `normalized`
  values differ, in the parent's line order. Each file is read as UTF-8 with `errors="replace"`, so
  an undecodable byte is parsed as its replacement, never a failure. A file either tree cannot
  read or parse goes to `unparsed`, never raises: a `SyntaxError`, a `ValueError`, a
  `RecursionError` or `MemoryError` (a nesting too deep for the parser), or an `OSError` reading
  it. A missing `build_root` is `FileNotFoundError` naming it.

**Command — `promote tests --build <name> [--framework-root]`:** parent = the framework root, build =
`<root>/data/<name>`; a heading naming both roots, `Same-named tests — <parent root> against
<build root>`, then a table (File, Test, Parent line, Build line) only when it has a row, a
`not parsed: <path>` line per unparsed file, then the summary line, always; **always exit 0**. A missing build goes through `main`'s error boundary (exit 2).

`@produces: DeltaConsole/same_name_tests.report`
`@produces: DeltaConsole/same_name_tests.normalization`
`@produces: DeltaConsole/commands.promote_tests`

## 5. Core Requirements (Detail)

### 5.1 Canonical CLI signature
`parse_arguments(argv: list[str] | None = None)` and `main(argv: list[str] | None = None) -> int`
(DeltaConsoleCore §4.1) are Core's; `main` is sync. **The command module.**
`delta_console/commands/promote.py` defines `register(registry) -> None`, which takes the group
with `group = registry.group("promote", help="promotion: the gap report and gate, the executor,
and the hard-asset, reference and same-named test reports ($0)")` (one string; DeltaConsoleRelease
asks for the group with no help) and adds each of this directive's leaves with
`group.command(<name>, help=…, handler=_cmd_promote_<name>)`. It never builds a parser of its own,
never names another directive's module, and assumes no registration order: DeltaConsoleRelease
adds its leaves to the same group, created by whichever module asks first. The registry gives every
leaf `--framework-root` (SUPPRESS) and dispatches it to its handler (DeltaConsoleCore §4.1); every
handler resolves the root with Core's `resolve_framework_root(args.framework_root)`. DeltaConsoleCore §4.1's subcommand-flag case (1) runs over this directive's six
`promote` subcommands (`gaps`, `check`, `build`, `assets`, `refs`, `tests`), and its test belongs
to §4.6's milestone, the last to add one, where all six exist. DeltaConsoleRelease tests its own
three.

### 5.2 Single error boundary
Only `main` maps exceptions to exit codes (DeltaConsoleCore §4.1). The `promote` handlers raise
typed exceptions (`FileNotFoundError`, `ValueError`) for genuine errors and **return** an int exit
code for the expected gate outcome (`check` returns 2 on findings). They never call `sys.exit` or
print `error:` themselves.

### 5.3 Promote owns no billable path
Every `promote` command here is `$0` — like `follow` and `eval anchors` — and never
prompts.

### 5.4 Data renders as literal text
Every value a `promote` command renders from data reaches `rich` as literal text, never as markup:
a path, glob, root, name, literal, reason, detail, target, citing file or summary. In a table cell
it is a `rich.text.Text`; inside a markup string it passes through `rich.markup.escape`. Only the
console's own words carry style (the headings, the verdict colours). A heading printed on its own
line (`promote gaps`' and `promote check`'s) prints with `soft_wrap=True`: however long its roots,
it is one line of the output, never wrapped at the terminal's width. So `docs/[abc]*.md` renders
as `docs/[abc]*.md`, never `docs/*.md`, and the refs memory table's header reads `File with memory
[[links]]`. REQUIRED test: §7.1's literal-rendering bullet.

## 6. Anti-Patterns (binary proscriptions)

- Do NOT import any factory Python (`app.*` / `delta.*` / `modules/...`); the detector reads
  parent source as **text** via `ast.parse` + file reads, never by importing it.
- Do NOT add `pydantic` or `anthropic` to runtime deps — dataclasses + stdlib (`ast`, `tomllib`) +
  `rich` only.
- Do NOT match promotion gaps on constant **names** — that is the 45-of-72 false-positive lead
  generator; the detector keys on **values** (§4.1). Name-level output is Tier 2 only, never gating.
- Do NOT let `promote gaps` gate (it always exits 0); do NOT let `promote check` raise on a gap —
  it **returns** exit 2 (§5.2).
- Do NOT put a suppression in `promotion-gaps.toml` without a non-empty one-line reason — a blank
  reason is a `ValueError`, not a silent skip (§4.1).
- Do NOT let `promote build` write outside the destination it creates, or read from the parent
  except through §4.4: its tracked, committed files, as its manifest classifies them. The carve
  never derives a path from the source's location (§4.2).
- Do NOT render `rich` inside `promotion.py` — the module is pure; rendering lives in
  `delta_console/commands/promote.py`.
- Do NOT add a `promote` parser, handler or renderer to DeltaConsoleCore's `cli.py`, and do NOT
  import another directive's module except for the names §8.2 lists.
- Do NOT pass a data value to `rich` as markup: a cell, a path or a step detail holding `[` is
  literal text (§5.4).
- Do NOT let `promote tests` decide, gate or write: it lists, and the architect decides per test
  whether the parent's body comes back (§4.6). Never list a same-named test whose normalized body
  is identical: a moved, reformatted or re-documented test is not a finding.

## 7. Acceptance Criteria

### 7.1 Automated Verification

- `pytest` passes with 0 failures, no timeouts; the suite collects a **non-zero** number of tests.
- **No test runs a real `docker` or `poetry` command.** Git runs for real, on temporary
  repositories: the carve, the carry and `tracked_paths` (references property 6) need a real index,
  so a test never fakes `git` to keep this rule. A test whose step window reaches
  `carry:restart_container` or a `wire:` step fakes it, whichever steps it selects: the carry
  tests fake the restart for every test, not per test, by replacing the step's function, so its
  `docker ps` poll is faked too, never only its `docker compose` call. Carry property 10 alone runs
  the real step, with `subprocess.run` faked for `docker compose` and `docker ps`. References
  property 7's carry case and carry property 6's dry run of `carry:check_references` are carry
  tests, under that fake.
- **Literal rendering (§5.4): REQUIRED test, by PROPERTY:** for each command, a data value holding
  a glob class (`docs/[abc]*.md`) and a style tag (`[bold]x[/bold]`) renders exactly as given:
  1. `promote gaps` and `promote check`: the table's cells and the scanned root.
  2. `promote assets`: the rules' Paths and Reason, a finding's subject and detail.
  3. `promote assets --from`'s carry preview: each listed path, and the source in the heading,
     given as a `--from` whose name holds `[b]`.
  4. `promote refs`: the dangling table's Target and Cited-from cells, each asserted with a value
     only that cell prints, never one the memory table prints too, the memory table's file cell
     (`mem/[bold]only[/bold].md`), and the memory table's header;
     and the summary line, from a report whose `summary()` is `[bold]summary[/bold] line`, printed
     as that whole line.
  5. `promote tests`: the file, the test name, the roots and the `not parsed:` notice.
  6. `promote build`: a step's detail and the destination.
  7. `promote gaps`' heading, with `COLUMNS=40` and a scanned root of 500 characters, is one whole
     line of the output: `Promotion gaps — scanned <root>`, by value.
- **Verdict (§4.1):**
  1. `ConstantGap.verdict` is `COVERED` when all units covered, `GAP` when none, `PARTIAL` when
     some; `missing` lists exactly the uncovered unit texts.
- **Tier 1 extraction (§4.1):**
  1. `extract_constants` pulls a string constant (units = its non-blank stripped lines), a
     `re.compile(...)` pattern (`kind="regex"`, one unit), and a list/tuple/set of strings
     (`kind="collection"`); ignores non-`_UPPER` names, numeric/boolean values, a bare
     `compile("…")` call, and units below `_MIN_UNIT_LEN`; returns `[]` on `SyntaxError`. An
     upper-case name with no leading underscore (`PUBLIC_NAME = 'public value'`) and a `_LOCAL`
     assigned inside a function body yield nothing.
  2. REQUIRED, by property: a unit is measured after stripping, so `"500 "`, a collection element
     `"  ab  "` and a Tier-1b operand (`x == "  42  "`) are each dropped, in every tier. A kept
     unit's text is the stripped text: the element `"  abcd  "` is `abcd`, the operand
     `"  4242  "` is `4242`.
- **Tier 1b extraction (§4.1):**
  1. `extract_comparison_literals` pulls string operands of `in`/`not in`/`==`/`!=` from **inside
     function bodies** as well as module level, groups them by nearest enclosing function
     (innermost for nested), deduplicates within a scope, honours `_MIN_UNIT_LEN`, and returns
     `[]` on `SyntaxError`. A literal Tier 1 cannot see because it was never hoisted to a constant
     is caught here. An `async def` is a scope as a `def` is: `async def waiter(z): return z ==
     "async literal"` gives one gap named `waiter`. Each of the four operators alone yields its
     operand (`x != 'one operand'`).
  2. REQUIRED, by property: each string element of a literal list/tuple/set operand is a unit
     (`not in ("MAX_TOKENS", "LENGTH")` yields both, and so does the list `in ["list_one",
     "list_two"]`), and a non-string element yields none. A
     chain with one matching op yields every string operand: `'low end' < x == 'top end'` gives
     `low end` and `top end`.
  3. REQUIRED, by property: two same-named functions in one file (`A.run`, `B.run`) are two gaps,
     each at its own line, and one allowlist entry for the name (`[allow]` `run = "reviewed"`)
     suppresses both, neither gating.
  4. REQUIRED, by property: a gap's line is its first contributing comparison in source order,
     even when a shallower comparison comes later, and a comparison in a `def`'s decorator
     (`@pytest.mark.skipif(MODE == "decorator value", …)`), above one in its body, is that line.
- **Tier 1b through `build_report` (§4.1), REQUIRED by property:**
  1. On a synthetic tree, a string compared inside a function body and absent from the prose is a
     `kind="comparison"` member of `report.gaps`, named for that function, with the string as its
     `missing`; writing the string into the prose flips that scope `GAP → COVERED` and leaves
     `report.gaps` empty. Extraction alone does not show that `build_report` scores this tier.
- **Tier 2 (§4.1):**
  1. `extract_symbols` returns module-level functions/classes **including `_`-private ones**
     (`kind="private function"`/`"private class"`) plus public methods; excludes dunders and
     private methods. A method's lead is its bare name: class `Shown`'s `run` gives `run`, never
     `Shown.run`. A statement that is neither (`x = 1`) ends nothing: a `class` after it is
     still a lead. A `def` inside a function is no lead.
- **Prose + suppression (§4.1):**
  1. `load_directive_prose` unions multiple `.md` files and raises when the dir is missing or
     empty. `a.md` ending `here` with no newline and `b.md` starting `beta` read `here beta`.
  2. REQUIRED, by property: a literal only a nested `.ai/_directives/archive/` file states is
     absent from the prose and its constant gates.
  3. `load_suppressions` returns `{}` when the file is absent, parses a valid `[allow]` table, and
     raises on a blank or non-string reason or a non-table `[allow]`.
  4. REQUIRED, each its own case: `load_suppressions` raises `ValueError` naming the key on an
     `[allowed]` table alone (`allowed`), on a bare top-level `_A = "ok"` (`_A`), and on an
     `[extra]` table beside a valid `[allow]` (`extra`).
- **Detector + the self-validation flip (§4.1) — the signature AC:**
  1. On a synthetic tree, a constant whose value the prose contains reads `COVERED` while one
     whose value is absent reads `GAP` and is the sole member of `report.gaps`; **writing the
     missing literal into the prose flips that constant's verdict `GAP → COVERED`**
     (falsifiability — the check that distinguishes a detector from a vacuous assertion).
  2. A suppressed gap is marked `suppressed`/`suppress_reason` and is **removed from
     `report.gaps`** (no longer gates). `has_findings` is the bool `True` before, `False` after.
  3. A Tier-2 lead appears iff the symbol name is absent from the prose, by substring: prose
     holding `` `named_function()` `` and `unnamed_functions` leaves no lead for `named_function`
     or `unnamed_function`.
  4. REQUIRED, by property: `_score` compares normalized text, so a unit holding runs of spaces
     (`"multi    word   literal"`) is covered by prose that states it single-spaced (`multi word
     literal`).
  5. REQUIRED, by property: over `delta_console/promotion.py`'s AST, no `import` or absolute
     `from` import has `rich` as its root module (§6: rendering lives in the command module).
  6. REQUIRED, by property: `report.constants` sorts both tiers together by `(source_file,
     lineno)`: a function's comparison at line 2 comes before a constant at line 3 of its file.
- **Commands (§4.1):**
  1. `_cmd_promote_gaps` returns 0 and calls `build_report(build=<arg>)`; `_cmd_promote_check`
     returns **2** when the report has findings and **0** when clean; a failing check prints the
     gating constant's row and the summary line before `check FAILED`; `main(["promote", "gaps"])`
     and `main(["promote", "check"])` reach those handlers. `promote check --build b1` scores
     `data/b1`: it exits 2 on that build's gap while the root alone passes. A `--build` that names
     no build exits 2, its error naming it.
  2. `promote gaps`/`check` parse `--build` (default `None`) and `--tier2` (default `False`). The
     table's heading names the scanned tree and, when it differs, `directives and
     promotion-gaps.toml from <prose root>`. Each table's header row is, by equality,
     `Constant / Scope`, `File:Line`, `Kind`, `Verdict`, `Missing literal(s)`, and under `--tier2`
     `Symbol`, `File:Line`, `Kind`, each lead's row holding the three.
  3. REQUIRED, by property: with one suppressed GAP and an allowlist entry for a COVERED constant,
     `promote gaps` prints the GAP's row reading `GAP (suppressed)`, no row for the COVERED
     constant, and `0 gating finding(s), 1 suppressed.` A suppressed PARTIAL constant's verdict
     reads `PARTIAL (suppressed)`.
  4. REQUIRED, by property: `delta_console/commands/promote.py`'s `register(registry)`, given a
     registry with no `promote` group, creates it with §5.1's help, by value `promotion: the gap
     report and gate, the executor, and the hard-asset, reference and same-named test reports
     ($0)`, and adds `gaps` and `check`, the group's line in `deltactl --help` reading that help;
     given a registry whose `promote` group another module created with no help, it adds the same
     leaves to that group, leaves no second group, and the group's help becomes that help, shown on
     `deltactl --help`'s `promote` line (DeltaConsoleCore §4.1: a help-less group adopts the first
     help it is given) (read through `registry.names()` and `registry.group(<name>).names()`, DeltaConsoleCore §4.1). It builds no parser of its own: each leaf
     comes from `group.command`.
- **The build's prose root (§4.1), REQUIRED tests by property:**
  1. A build holding no `.ai/_directives/` is scored against the framework root's directives and
     allowlist (a constant the root's prose names is covered, one the root's allowlist names is
     suppressed, the rest gate), and `promote gaps --build` exits 0 naming the gap and the prose
     root.
  2. A build holding its own directives is scored against them and not the root's. One whose
     `.ai/_directives/` is empty still holds its own: `resolve_prose_root` returns the build, and
     `build_report` raises `FileNotFoundError`, never scoring it against the root's.
- **Flat layout (§4.1, `iter_source_files`), REQUIRED tests by property:**
  1. A root under a `tests` directory yields its source file and still drops its own `tests/`
     file.
  2. A flat tree under a `tests` directory yields each top-level package's modules and drops its
     `__pycache__` and `tests` segments, a hidden directory holding an `__init__.py`, a directory
     with none, a nested package (`scaffold/console/pkg/`, under a directory with no
     `__init__.py`) and a loose top-level `.py`.
  3. A tree with both `modules/` and a top-level package yields the `modules/` source alone.
  4. A tree with neither raises, its message `no modules/ directory and no top-level package under
     <tree_root>` by equality.
- **Executor (§4.2): REQUIRED tests, each specified by the PROPERTY it asserts, NOT by a test name**
  (the names are the builder's):
  1. **Runner:** fail-fast, so the steps after a FAIL are SKIP and still reported. Under dry run a
     `readonly` step really runs and every other step is PLANNED. `resume_from` takes the FIRST match
     and `stop_after` the LAST, by step name or by phase. An unknown selector and an empty window
     each raise `ValueError`, a window empty by one step (`resume_from` the step just after
     `stop_after`) included. `on_step` receives the SKIPs after a FAIL too: what it saw equals
     `result.steps`. Through `main`, `promote build … --stop-after nope` exits 2 with
     stderr starting `error: ` and holding `nope`, and no `error:` on stdout.
  2. **The signature control:** on a tree holding the attribute-position form
     (`len(delta.core.__all__)`), the rename followed by `verify_namespace` is clean, while the same
     tree rewritten by the three-prefix substitution (`from delta.`, `import delta.`, `"delta.`)
     is flagged by `verify_namespace`. A verifier that cannot fail on a known-bad input proves
     nothing.
  3. **Referents.** Each lettered item is a case of its own:
     (a) every rename form in §4.2.3 is rewritten, a join with more than one space
         (`root /  "delta"`) and `delta/` before each `_PACKAGE_DIRS` entry included, and the service `delta`, `delta.db`, `include = "delta"`,
         `delta/other` (no `_PACKAGE_DIRS` entry) and `mysrc/delta` survive;
     (b) the verifier reports `mod.startswith("delta")` and does not report the plain call
         `run_in_container("delta", "pytest")`, nor any other string in a join or a method call
         (`root / "app"`, `mod.startswith("x")`);
     (c) prose that mentions `delta` passes the verifier;
     (d) a module that defines a `delta` fixture and takes `delta` parameters passes it too, and
         so does each binding form alone, each its own case: a `def`, an `async def`, a `class`, an
         assignment in a function, an `except … as delta` and an `import … as delta`;
     (e) a `delta` bound in one function does not cover an unbound `delta.core` in another,
         which is flagged;
     (f) a class body that binds `delta` covers its own reads and a method's default, but not a
         read inside a method or a lambda of that class, which is flagged;
     (g) an enclosing function's binding still covers a method.
  4. **Carve, on a synthetic `delta.*` build with untracked residue and a nested `data/` target.**
     Each lettered item is a case of its own:
     (a) only tracked files travel, plus `.env`, its `HOST_PROJECT_ROOT` repointed (the step's
         detail, by equality: `HOST_PROJECT_ROOT repointed to <dest>`) and its
         `LANGCHAIN_PROJECT` line unchanged;
     (b) the packages move to `app`; resumed at `carve:move_packages` with a module holding both
         `src/delta` and `src/app`, that step is `FAIL`, its detail naming the `src/app` path, and
         both directories are as they were;
     (c) `modules/` and `scripts/` are rewritten;
     (d) the scaffold, `blueprints/` and `.ai/` keep `delta.*`;
     (e) pyproject, compose (with the `/app/data` mount injected before the socket line) and
         `.gitignore` are rewritten as in §4.2.4, a module `pyproject.toml` holding `include =
         "delta"` under each `MODULES` entry included; a build with no `.gitignore` carves and
         gains none;
     (f) a destination whose name holds a `\` is written as itself in `.env` and in the compose
         `name:`;
     (g) the genesis commit is the only commit, on `main`;
     (h) a tracked symlink, relative or absolute, to a file, a directory or a file outside the
         source, is a symlink in the destination with the same target text and is tracked as
         one;
     (i) a `.py` link under `scripts/` to a file outside the source holding `import delta.core`
         leaves that file unchanged and the carve passes;
     (j) a compose file that already mounts `/app/data` in the factory's own spelling,
         `${HOST_PROJECT_ROOT}/data:/app/data`, gains no second mount: the file holds
         `:/app/data` exactly once. The check is for the substring `:/app/data` (§4.2.4's
         `carve:rewrite_compose`), never for `<dest>/data:/app/data`, which no factory compose
         file spells;
     (k) for a source named `src`, `app` and `core`, each its own case, a root `pyproject.toml`
         whose `name` is the source name and whose packages read `from = "modules/core/src"` and
         `from = "src"`, and a module `pyproject.toml` with `from = "src"`: the root's `name` is
         the destination name, every `from` value is unchanged, and the module file is
         unchanged, each file compared whole;
     (l) a `.env` that is a symlink, dangling and not, each its own case: the carve passes,
         `carve:rewrite_env`'s detail is `.env is a symlink — skipped, nothing written through
         it` by equality, the destination's `.env` is still a symlink, and the file it names is
         unchanged (absent, when dangling);
     (m) a `.env` holding only `LANGCHAIN_PROJECT=keep`: the carve passes,
         `carve:rewrite_env`'s detail is `no HOST_PROJECT_ROOT line in .env — nothing
         repointed` by equality, and the destination's `.env` is `LANGCHAIN_PROJECT=keep`
         unchanged; with no `.env`, the detail is `no .env — nothing repointed` by equality and
         the destination has none;
     (n) a compose file whose `name:` line is not the source's name (`name: other-stack`, the
         source `b-1`): the destination's first line is exactly `name: "<dest name>"` and the
         old name is gone. `carve:rewrite_compose` writes over any existing `name:` line; the
         narrowing to a value equal to the source name is `carve:rewrite_pyproject`'s rule for
         its `name` key, never this step's.
  5. **Run state:** the cursor, the retrospective, `milestones/`, `synthesis/` and the `.claude/*.jsonl`
     run logs don't travel. A gate report under `.ai/reports/`, the `.claude/` hook files and a
     `.jsonl` elsewhere do. A tracked file deleted from the source's working tree, uncommitted, is
     skipped: the carve passes, the destination lacks it, and `carve:copy_tree`'s `<n>` is one
     less than with it present, asserted by equality.
  6. **Isolation and refusal.** Each lettered item is a case of its own, and each fails for its
     own reason, never at an earlier precondition:
     (a) a file planted in the source's parent directory never reaches the destination;
     (b) an existing destination is refused before anything is written;
     (c) a destination that is a broken symlink is refused by `carve:check_destination`, in a dry
         run too, run through `promote` with an absolute destination (`<tmp>/de-99`, a link to a
         missing path), and again with the relative `de-99` from `<tmp>`: each time the check
         FAILs, the link is still a link, and its target does not exist;
     (d) `--resume-from carve:copy_tree` into an existing directory holding a file fails at
         `carve:copy_tree` and leaves that directory as it was, with no parent;
     (e) the same with a parent whose manifest is valid. The error names the existing
         destination: a case whose parent has no `hard-assets.toml` fails before the `mkdir` and
         guards nothing;
     (f) a copy that fails after writing a file leaves no destination, and `--resume-from
         carve:copy_tree` then carves;
     (g) a source that is not a git repo is refused;
     (h) a dry run writes nothing yet still reports a bad source as FAIL;
     (i) a source missing one module's package is refused naming `modules/<m>/src/delta (or
         src/app)` for that module and no present one, and a source with no `modules/` naming it for
         every `MODULES` entry.
  7. **Native:** an `app.*`-native build carves without a move or a rename, and keeps the service
     literal.
  8. **Shape:** without a parent, the step names equal §4.2.4's table, in its order:
     `carve:validate_source`, `carve:check_destination`, `carve:copy_tree`, `carve:move_packages`,
     `carve:rename_namespace`, `carve:rewrite_pyproject`, `carve:rewrite_env`,
     `carve:rewrite_compose`, `carve:rewrite_gitignore`, `carve:verify_namespace`,
     `carve:git_init`, `wire:host_poetry_install`, `wire:docker_rebuild`,
     `wire:container_poetry_core`, `wire:container_poetry_orchestrator`,
     `wire:verify_host_import`, `wire:verify_container_import`, `seal:commit_lockfiles` (11, 6 and
     1, with no carry step). With a parent, the names equal that list with `carve:check_carry`
     third, then `carry:copy_assets`, `carry:restart_container` and `carry:check_references`
     appended (12 `carve:`, 6 `wire:`, 1 `seal:` and 3 `carry:` steps). Counts and an in-order
     containment are not this property: a swap of two steps in one phase must fail it. Each list
     is written in the test as a literal, never derived from another (the with-parent list never
     from the without-parent one).
  9. **Host environment, per step** (`wire:host_poetry_install` and `wire:verify_host_import`).
     The fixture sets `VIRTUAL_ENV`, `POETRY_ACTIVE` and the venv's `bin/` first on `PATH` in the
     caller's environment (monkeypatched) before the step runs. Each lettered item is a case of
     its own:
     (a) the step's subprocess receives an environment, never `None`;
     (b) it holds neither `VIRTUAL_ENV` nor `POETRY_ACTIVE`, nor the venv's `bin/` on `PATH`;
     (c) every other variable is kept;
     (d) `_host_env` drops the venv's `bin/` however `PATH` spells it (`<venv>/bin/`,
         `<venv>/./bin`) and keeps `<venv>/binaries`; with no `VIRTUAL_ENV`, a `PATH` of
         `/a:/b/` is returned as it is, never normalized.
  10. **Compose environment, per step** (`wire:docker_rebuild`, both `wire:container_poetry_*`,
      `wire:verify_container_import`, and §4.4's `carry:restart_container`). The fixture sets
      `HOST_PROJECT_ROOT` to another directory (a decoy) in the caller's environment. Each
      lettered item is a case of its own:
      (a) every `docker compose` subprocess the step makes receives an environment, never `None`;
      (b) its `HOST_PROJECT_ROOT` is the destination, resolved, never the decoy;
      (c) a destination reached through a symlinked directory is handed over as its real path,
          never the path as given: a fixture whose destination is already resolved (pytest's
          `tmp_path`) cannot show "resolved";
      (d) `carry:restart_container` with `.ai/_directives/` present in the destination, so its
          exec runs: the restart and the exec each receive an environment, never `None`, whose
          `HOST_PROJECT_ROOT` is the destination, resolved. A destination without
          `.ai/_directives/` runs no exec and cannot show the exec's;
      (e) the argv each `wire:` step's `docker compose` calls give `run`, by equality, each a
          list: `wire:docker_rebuild`'s `["docker", "compose", "down"]`, then
          `["docker", "compose", "up", "-d", "--build"]`; `wire:container_poetry_core`'s
          `["docker", "compose", "exec", "-T", "delta", "bash", "-c", "cd /app/modules/core && poetry install --no-interaction"]`;
          `wire:verify_container_import`'s
          `["docker", "compose", "exec", "-T", "delta", "python3", "-c", "import app.core; import app.orchestrator; print('OK')"]`;
      (f) `carry:restart_container` with `.ai/_directives/` present: its exec's argv is
          `["docker", "compose", "exec", "-T", "delta", "sh", "-c", "ls -A /app/.ai/_directives | wc -l"]`,
          by equality;
      (g) every `docker compose` call of (a) and (d), the restart and its exec included, runs with
          the destination as its `cwd`, never the caller's directory.
  11. **The container poll.** Each lettered item is a case of its own:
      (a) a `docker ps` probe that never returns ends the poll at its subprocess timeout, with no
          second probe;
      (b) each probe's subprocess timeout is what is left of the poll's own, never the poll's
          whole bound: with a faked clock, a probe started after earlier non-`Up` probes gets a
          timeout under `_CONTAINER_UP_TIMEOUT`, equal to what is left;
      (c) the probe's `stdin` is closed and its `HOST_PROJECT_ROOT` is the destination;
      (d) with a compose `name: "de-99"` (quoted), the probe's argv is `["docker", "ps",
          "--filter", "label=com.docker.compose.project=de-99", "--filter",
          "label=com.docker.compose.service=delta", "--format", "{{.Status}}"]`: the name
          unquoted;
      (e) a probe that exits non-zero is followed by another, so a later `Up` passes the poll;
      (f) a probe that exits non-zero while printing `Up` is not `Up`: the poll goes on to a
          second probe, and with every probe so, it ends not `Up`;
      (g) against a fake daemon that applies `name=` as a substring and `label=` exactly, with
          only a leftover stack's `delta` (`xde-99-delta-1`, project `xde-99`) and the
          destination's own `db` service up, the poll ends not `Up`.
  12. **The seal.** Each lettered item is a case of its own, its detail asserted by equality:
      (a) in a destination with one commit and no lockfile, `seal:commit_lockfiles` commits
          nothing (`no lockfiles present — nothing to commit`);
      (b) with only `modules/core/poetry.lock` present, it commits that one file alone
          (`committed 1: modules/core/poetry.lock`, subject `chore: add poetry.lock files from
          promotion`);
      (c) a rerun is `lockfiles already committed — no change`;
      (d) with both `poetry.lock` and `modules/core/poetry.lock` present, the detail is
          `committed 2: modules/core/poetry.lock, poetry.lock`;
      (e) with a `.gitignore` that still ignores a present lockfile (`*.lock`), the seal raises
          naming `git add` and commits nothing: the add is never forced.
  13. **The destination.** Each lettered item is a case of its own:
      (a) `promote` with `~/<x>` hands the steps `$HOME/<x>` (`HOME` monkeypatched);
      (b) a relative destination from another working directory (`../out/./<x>`) is handed over
          absolute against the cwd, `.` and `..` collapsed;
      (c) `promote build --from ~/<b> --to ~/<x>` passes both expanded; with `--from` or `--to` missing,
          each its own case, the parser exits 2;
      (d) `promote` with a relative source (`b`) and a parent of `.`, from another working
          directory, hands the steps both resolved against that directory;
      (e) an absolute destination holding `..` after a symlinked directory
          (`<p>/x/link/../de-99`, `x/link` a link to another directory) is handed over as given,
          never collapsed to `<p>/x/de-99`;
      (f) `promote build --from rel/b` and `--from ../b`, from another working directory, pass
          the relative path as given, never `<framework root>/data/rel/b` (§4.2.5: a value holding
          the separator is a path), with a decoy `<framework root>/data/rel/b` present;
      (g) `promote` with a relative source `data/latest`, a link to the directory `b-7` beside it,
          and a relative parent `plink`, a link to the directory `fw`, from their working
          directory, hands the steps the real paths, `<cwd>/data/b-7` and `<cwd>/fw` resolved:
          the source's name is `b-7`, never `latest`. A lexical absolute path keeps the link and
          cannot show "resolved";
      (h) `promote` with an absolute source and an absolute parent hands the steps their real paths
          too, `<p>/b-7` and `<p>/fw`: once given as `<p>/fw/../b-7` and `<p>/b-7/../fw`, and once
          as links to them.
  14. **Timeouts, per step.** Each value is asserted by equality, never as "a timeout is set":
      (a) with the subprocess faked, `wire:host_poetry_install`, `wire:verify_host_import`, both
          `wire:container_poetry_*` and `wire:verify_container_import` each run their one
          subprocess with `_POETRY_TIMEOUT`;
      (b) `wire:docker_rebuild` runs `down` and `up -d --build` with `_DOCKER_TIMEOUT`;
      (c) `carry:restart_container` runs the restart with `_DOCKER_TIMEOUT` and its exec with
          `_POETRY_TIMEOUT`;
      (d) over a real carve and a seal that commits a lockfile, every subprocess is `git` and
          every one has `timeout=120`;
      (e) over a real carry (`carry:copy_assets`, after a carve given the parent), every
          subprocess is `git`, and every one has `timeout=120` except `tracked_paths`' `["git",
          "ls-files", "-z"]` (the gate's `check_assets` and the destination's listing), which
          has §4.3's `_GIT_TIMEOUT`;
      (f) every one of these subprocesses, faked or real, runs with `stdin`
          `subprocess.DEVNULL`.
  15. **A failed subprocess.** A step whose subprocess exits non-zero (faked: exit 3, stderr
      `  boom\n`) is `FAIL` with the error `` `<cmd>` exited 3: boom ``, by equality
      (`wire:host_poetry_install`: `` `poetry install --no-interaction` exited 3: boom ``); with
      a blank stderr, the tail is the last 400 characters of the stripped stdout.
  16. **The rewrites as text, and the sweep by path.** Each lettered item is a case of its own:
      (a) `rewrite_pyproject_text` renames a whole-value `name` and `{include = "delta"`, and
      leaves every other `delta` alone (`name = "delta-core"` stays); `iter_rename_targets` yields
      the files under each `_RENAME_DIRS` entry sorted, whatever order the directory lists them in;
      `rewrite_compose_text` names the destination and injects `<dest>/data:/app/data` before the
      socket line, at that line's own indent (eight spaces, given eight), noting it;
      `rewrite_gitignore_text` drops a `poetry.lock` line and keeps the rest; `is_rename_target`
      holds for `modules/x/a.py`, `scripts/b.md` and `README.md`, and not for `docs/a.py`,
      `modules/x/a.txt` or `x/README.md`;
      (b) given `paths`, `verify_namespace` reports a listed file's `import delta.core`, and
      neither an unlisted file under `modules/` holding one, nor a listed file outside
      `_RENAME_DIRS`, nor a listed path that does not exist, nor a listed
      `modules/core/pyproject.toml` holding `packages = [{include = "app", from = "src"}]`, which
      `ast` cannot parse (not `.py`, so never parsed: no `unparseable` finding); without `paths` it
      reports both `.py` files under `_RENAME_DIRS`, and nothing for that `pyproject.toml`; with
      `modules` a symlink to a directory holding such a file, it reports nothing;
      (c) with 12 findings in one file (`p0 = delta.thing` … `p11 = delta.thing` in
      `scripts/bad.py`), `carve:verify_namespace`'s detail holds `12 namespace finding(s)` and
      names exactly the first eight, never the ninth.
  17. **The shared runner.** Each lettered item is a case of its own: (a) `run([...], timeout=5)`
      over a child printing `  out  ` returns `"out"`, the stripped stdout, never a process
      object; (b) `run([...])` with no timeout, and `run([...], 5)` with it positional, each raise
      `TypeError`; (c) `run("<cmd> | cat", timeout=5, shell=True)` runs the string through the
      shell, and its failure names the string whole; (d) `run("echo x > <p>/planted", timeout=5)`,
      a string without `shell=True`, raises `FileNotFoundError` and writes no file: a string never
      reaches a shell by being a string.
  18. **`carve:rewrite_compose` without a regular compose file.** Each lettered item is a case of
      its own: (a) a destination with no `docker-compose.yml` raises `FileNotFoundError` naming
      the file; (b) a `docker-compose.yml` that is a symlink is skipped, its detail naming the
      symlink, and the link's target is unchanged.
  19. **The compose name `poll_container_up` probes.** Each lettered item is a case of its own,
      asserted on the probe's `label=com.docker.compose.project=<name>` filter: (a) a
      `docker-compose.yml` with no `name:` beside a `compose.yaml` holding `name: de-99` gives
      `de-99`; (b) a `docker-compose.yml` holding `name:` and nothing else, beside a `compose.yml`
      holding `name: 'de-98'`, gives `de-98`; (c) `name: de-97  # the stack` gives `de-97`; (d)
      `name: "de 96 # kept"` gives `de 96 # kept`; (e) no file holding a name gives the
      destination's directory name; (f) with every `_COMPOSE_FILE_NAMES` entry present, each
      holding its own name, the first in that order is probed, and so on as each is absent.
  20. **A whole-value `name` followed by blanks.** `rewrite_pyproject_text` renames it and drops
      the blanks, and leaves a longer value and another key alone: given
      `'name = "b-1-extra"\nother = "b-1"\n[x]\n  name = "b-1"  \n'`, `"b-1"` and `"de-99"`, it
      returns `'name = "b-1-extra"\nother = "b-1"\n[x]\n  name = "de-99"\n'`.
  21. **The carve keeps permission bits alone.** A tracked script whose mode in the source's
      working tree is `0o4755` lands at `0o755`: executable, without the setuid bit.
  22. **The carve never reads `[satellite] name`.** From a source tracking a `hard-assets.toml` whose
      `[satellite]` states `name = "branded-x"`, the destination's `pyproject.toml` reads `name =
      "<the destination's directory name>"`, and neither it nor `docker-compose.yml` holds
      `branded-x`.
- **Manifest (§4.3): REQUIRED tests, by PROPERTY, not by name:**
  1. **Matcher:** `**` spans zero or more segments; `*` never crosses `/`; a sibling prefix
     (`docsx/`) does not match `docs/**`; an exact path matches only itself (`docs` does not
     match `docs/a.md`, nor `docs/a.md` match `docs`).
  2. **Order:** first match wins. A specific rule before a broad one takes its paths, so reversing
     the order changes the classification.
  3. **Malformed:** each structural error raises `ValueError` naming `rule 1`: an unknown key, bad
     `paths`, a missing or unknown `promote`, an unknown `source`, a `publish` that is neither a boolean nor `"plan"`, a
     missing or blank `reason`. So do an unknown top-level key, a `rule` that is no array of
     tables (`rule = [1, 2]`, `rule = 3`), and a missing file (`FileNotFoundError`).
  4. **Default-deny:** on a fixture parent with untracked decoys (a `data/` target and a scratch
     file), a fully classified tree has zero
     findings. A newly tracked file no rule covers is the single `unclassified` finding, and the
     untracked decoys are never findings.
  5. **Stale:** a rule matching nothing and a rule wholly shadowed by an earlier one are each
     `stale`, its subject `rule <n>`, and `matches` holds `[]` for each; a `drop` or `exclude` rule
     matching nothing is not stale.
  6. **Reproduced:** `source = "parent"` on a rule matching `modules/` is a `reproduced` finding
     per path. The same source outside `modules/` is not. So is `promote = "exclude"` on a rule
     matching `modules/`. In a tree with a finding of each kind, whatever the rules' order, the
     findings come `unclassified`, then `reproduced`, then `stale`.
  7. **Command:** exit 0 and `assets PASSED` when clean; exit 2 and `assets FAILED`, naming the
     path, on a finding; a malformed manifest is an `error:` with a non-zero exit. A rule's Matched
     cell counts the paths it is first match for: `2` for a rule with one pattern and two such
     paths, `0` for one with two patterns and none. By equality: the rules table's header row (`#`,
     `Paths`, `Promote`, `Source`, `Publish`, `Matched`, `Reason`), the findings table's
     (`Finding`, `Subject`, `Detail`), the Publish cells `yes`, `no` and `—`, and the last two
     lines of a clean run, `3 tracked path(s), 1 rule(s), 0 finding(s).` and `assets PASSED`; a
     failing run's last line is `assets FAILED`.
  8. **Git fails:** `tracked_paths` raises `RuntimeError` naming the tree when `git ls-files`
     exits non-zero, times out, or cannot be launched (no git on `PATH`), each a case; a tree with
     no `.git` is still `FileNotFoundError`, and so is a subdirectory of a repository. A worktree,
     whose `.git` is a file, is a root: its tracked paths are listed.
  9. **A `[satellite]` table:** a manifest holding one, whatever it holds, loads its rules; a
     manifest holding any other unknown top-level table is still refused. `publish = "plan"`
     loads as `"plan"`, and `publish = "Plan"` is refused naming `rule 1`. A top-level
     `satellite = 3` is no table: `has_satellite_table` is False.
  10. **The satellite profile:** with a `[satellite]` table, a `carry`/`parent` rule first matching
     a `modules/` path, before a `drop` rule for `modules/**`, gives no finding, and the same
     manifest without the table gives that path's `reproduced` finding; an `archive` rule with
     `source = "parent"` on `modules/` is still `reproduced` with the parent-wins detail; a
     `carry`/`parent` rule no tracked path matches is not stale, and a rule wholly shadowed by an
     earlier one is the single `stale` finding, its detail `every tracked path the rule matches is
     first matched by an earlier rule`, also when an unmatched rule stands before it; a `drop` rule
     and an `exclude` rule, each wholly shadowed by an earlier rule, give no finding.
  11. **A segment holding `**` and more is a plain star:** only a whole `**` segment spans
     directories, so `match_path("a/b**/c", "a/bx/c")` is `True`
     and `match_path("a/b**/c", "a/bx/y/c")` is `False`, as is
     `match_path("a/**b/c", "a/x/y/b/c")`.
  12. **`docs`:** `docs = true` on a `carry`/`parent`/`publish = true` rule loads as `True`, and a
     rule without it as `False`; `docs = true` with `source = "build"`, with `publish = false`,
     with `publish = "plan"` and with no `publish` is each refused naming `rule 1` and
     `` `docs = true` needs source = "parent" and publish = true ``; `docs = "yes"` is refused
     naming ``rule 1: `docs` must be true or false``. `_RULE_KEYS` holds `docs`.
- **Carry (§4.4): REQUIRED tests, by PROPERTY, not by name.** The fixture parent holds the build in
  its git-ignored `data/` and has an untracked decoy file that is not ignored either: `git status
  --porcelain` in the parent lists it `??`. A decoy in `.git/info/exclude` or the `.gitignore` is
  ignored, not untracked, and cannot show that the gate reads tracked changes only. A lettered
  item is a case of its own.
  1. **Plan:** each parent path lands in carry, archive or drop by its rule; a shared path lands in
     identical, parent wins or build kept by content and `source`; an unclassified path raises.
     With twelve paths under an `exclude` rule, some in each tree, ahead of a parent-only `b/f`
     under a `carry` rule, `exclude` holds the twelve sorted and `carry` is `["b/f"]`.
     A parent link and a build file holding the bytes it reaches are not identical (under a
     parent-source rule, a parent win, and the carry places the link); two links to different
     targets holding the same bytes are not identical; two links with the same target text are.
     `summary()`, with every count distinct (carry 1, archive 2, drop 3, exclude 4, remove 5,
     parent wins 6, build kept 7, 8 identical, 9 case collisions), is exactly `carry 1, archive 2,
     drop 3, exclude 4, remove 5; shared: 6 parent wins, 7 build kept, 8 identical; 9 case
     collision(s)`.
  2. **Carved paths:**
     (a) run state is excluded, and `src/delta/` maps to `src/app/` (a native build maps to
         itself);
     (b) a `delta.*` build holding a module file identical to the parent's previews it as
         identical, never as build kept, in the plan against the build;
     (c) the same in `carve:check_carry`'s detail, which names the build by its directory name
         (`preview against <source.name>: `);
     (d) the same in `promote assets --from`, whose output holds, each once and in this order, the
         tables, `Carry preview — into a parent carved from `, the plan, the summary line
         (`… tracked path(s), …`) and `assets PASSED`.
  3. **Applied:**
     (a) carried files equal the parent's bytes;
     (b) archived, dropped and untracked files are absent;
     (c) parent-wins files equal the parent's copy and build-kept files the build's;
     (d) the commit subject names `<parent>@<sha>`; the first body line counts the carried,
         archived and dropped paths, and the body lists the parent-wins and build-kept paths and
         names no archived or dropped path; the whole message equals the §4.4 layout line for
         line, asserted by equality over the whole message (each section heading directly
         followed by its first `- <path>` line, a blank line only before each heading and before
         the trailer), and the step's detail is `committed from <parent>@<sha>: <A> carried, <M> parent
         wins`;
     (e) with the carve given the parent, the carry counts `0 parent wins`, and the build's copy
         of a parent-wins file is no object of the new parent;
     (f) the tree is clean afterwards;
     (g) a parent's tracked symlink is carried as a link;
     (h) where the destination holds the build's link at a parent-wins path, pointing outside it,
         the link is replaced by the parent's file and its target is unchanged;
     (i) after a completed carry, a destination commit that turns a parent-wins file into a link
         makes the next carry commit the parent's file back: the detail ends `0 carried, 1 parent
         wins`, the body lists the path under `Parent wins`, and the tree is clean;
     (j) with a path both trees hold under an `archive` rule and one under a `drop` rule, beside
         parent-only paths under each, the first body line's archived and dropped counts equal
         the preview's (`len(plan.archive)`, `len(plan.drop)`): the shared paths are not counted.
  4. **Re-runnable:** a second carry is `nothing to carry` with HEAD unchanged. A carry that fails
     at staging, after the copy, still commits the overwrites when resumed.
  5. **Force:** a carried file the carried `.gitignore` names is still tracked.
  6. **Gate:**
     (a) an unclassified parent file fails `carve:check_carry` with the destination never
         created;
     (b) a dirty parent fails it, its detail naming the changed path (`docs/guide.md`), while the
         untracked decoy alone does not;
     (c) a dry run runs it for real, with the exact preview summary, and plans the carry: every
         `carry:` step, `carry:check_references` included, is PLANNED;
     (d) a resume from `carry` re-gates, so a parent edited after the carve is refused;
     (e) the fixture's decoy is listed `??` by `git status --porcelain` in the parent;
     (f) a manifest whose one finding `plan_carry` itself accepts fails `carve:check_carry`, its
         detail ending `has 1 hard-asset finding(s): <kind> <subject>`, with the destination never
         created, in a dry run and in a run stopped after `carve`, each of these its own case: a
         `carry` rule ahead of the catch-all that matches nothing (`stale rule 1`), and a
         `carry`/`source = "parent"` rule for `modules/**` with a parent-only
         `modules/core/parent_only.py` (`reproduced modules/core/parent_only.py`). An
         unclassified path cannot show the gate: `plan_carry` raises on it anyway.
  7. **Commands:** `promote build` passes the framework root as `parent`. `promote assets --from`
     prints the carry preview with its group counts. Over a parent whose manifest has a finding,
     `promote assets --from <build>` prints the two tables, the summary and `assets FAILED`, no
     `Carry preview` heading, computes no plan, and exits 2.
  8. **A parent-only file in the reproduced half:** with a `carry` rule for one test file ahead of
     `modules/**`, the check has no finding, the plan carries the file, and the carried bytes are the
     parent's while the build's code stays the build's. Once the build holds the same path, the
     plan keeps the build's copy: it is neither carried nor a parent win.
  9. **Exclude**, with an `exclude` rule ahead of a broader carry rule:
     (a) a build-only file and a file both trees hold are each in `exclude` and absent after the
         carry;
     (b) a decoy build-only file under the broader carry rule survives;
     (c) the carve's detail ends `; 2 left out by <parent>'s manifest; 2 taken from <parent>`, and
         still does when the parent also holds an excluded path the build does not;
     (d) neither excluded path is in any commit of the new parent or named in any commit message;
     (e) the carry's first body line reads `1 excluded, 0 removed` (the parent's own copy);
     (f) a second carry is `nothing to carry`;
     (g) a carry resumed into a destination that still holds a path both trees hold, after the
         parent's manifest excluded it, removes it and reads `1 excluded, 0 removed`;
     (h) an `exclude` rule that reaches a build-only file under `modules/` makes `plan_carry`
         raise.
  10. **Restart**, with `docker` faked, the step running `docker compose restart delta` in the new
      parent:
      (a) it passes when the container counts as many `/app/.ai/_directives` entries as the host,
          a hidden host entry counting as one;
      (b) a lower count raises naming both counts;
      (c) a higher count raises naming both counts;
      (d) a container that never reaches `Up` raises;
      (e) a new parent without `.ai/_directives/` passes with the detail `container restarted`
          and runs no `exec`;
      (f) an exec output that is not an integer, and an empty one, each its own case, raises
          `RuntimeError` naming the output's `repr`.
  11. **Build edits**, in a dry run's `carve:check_carry` detail:
      (a) no build edit is named while the build's parent-wins files are unchanged since its
          first commit;
      (b) after a build commit edits one of them and a build-kept file, it ends naming that one
          parent-wins path;
      (c) with two parent-wins files edited, it names both, sorted and joined with `", "`;
      (d) the build-kept file (b)'s commit edited is never named.
  12. **Remove:**
      (a) a build-only file under a parent-source rule is in `remove`, absent after the carry, in
          no commit of the new parent and named in no commit message;
      (b) a build-only file under a build-source rule survives.
  13. **Case collision:** a case-only difference between a parent path and a build path is a
      `case_collisions` pair, and fails `carve:check_carry` before the wire phase, naming both
      paths.
  14. **No renames:** when the carry removes a file and carries a similar one, the commit body's
      first line counts each (one carried, one removed), never one rename.
  15. **Quoted paths**, with a non-ASCII parent-wins path the build edited after its first commit
      (`docs/café.md`) and a non-ASCII build file under an `exclude` rule:
      (a) the dry run's build-edit detail names the path as it is;
      (b) the commit body's `Parent wins` section lists it as it is;
      (c) the excluded file is counted excluded, not removed.
  16. **Literal pathspecs.** Each lettered item is a case of its own, and neither bites without
      its `docs/a.md`:
      (a) with a shared `docs/a.md` both trees hold identically and a build-only `docs/[ab].md`
          under a parent-source rule, carved without the parent, the carry removes
          `docs/[ab].md` alone: `docs/a.md` is still tracked with its bytes, and the body reads
          `1 removed`. The carve is without the parent so that the destination holds
          `docs/[ab].md` and the carry's own `git rm` removes it: a carve given the parent
          withholds it, and no `git rm` runs;
      (b) with a parent-only `docs/[ab].md` carried and an ignored, untracked local `docs/a.md` in
          the destination, `docs/[ab].md` is tracked afterwards and `docs/a.md` is in no commit
          of the new parent.
  17. **The promotion point:** after carve and carry, git parses `Promoted-Build: <build>` from
      the carry commit's trailers, and it is the only commit of the first-parent history that
      carries one (the genesis commit does not). With that trailer amended away, a resumed carry
      with nothing staged commits once, empty, its parent the amended commit and its tree the
      same, carrying the trailer; a further carry is `nothing to carry` with HEAD unchanged.
  18. **An absent copy.** Each lettered item is a case of its own:
      (a) `plan_carry` with `k/f` (a build-source rule) and `p/f` (a parent-source rule) in both
          path lists but neither file in the other tree: `shared_same` is 0, `build_kept` is
          `["k/f"]` and `parent_wins` is `["p/f"]`, and nothing raises;
      (b) the fixture build with one tracked, build-kept file deleted from its working tree and not
          committed, carved WITH the fixture parent: the carve passes, `carve:check_carry` is
          `PASS`, and the destination lacks the file. Executor property 5 states the same case
          without a parent; this one reaches §4.4's preview;
      (c) the same with a parent-wins file deleted: the carve passes, and the destination holds
          the parent's copy.
- **References (§4.5): REQUIRED tests, by PROPERTY, not by name:**
  1. A cited path the tree holds, or the tail of one, is silent. A missing one is a `path`. A
     sentence-ending period is not part of the path. A silent citation never hides a dangling one
     after it in the same file, each its own case: a held path, name and link, a placeholder, a
     run-state path and name, a URL, an anchor and the tree root.
  2. Placeholders (`MILESTONE_N`, `SD-XX`, `...`, `SDxx`, `<N>`) and run state
     (`.ai/RETROSPECTIVE.md`, `.ai/synthesis/`, `MILESTONE_12.md`, and the bare names
     `RETROSPECTIVE.md`, `INDEX.md` and `SYSTEM.md`, each a case) are never reported, nor are the
     gate's run records: the names `RUNS.md` and `CLEANUP.md` and a path under
     `.ai/reports/gate_runs/`, each a case.
  3. A bare name resolves by basename anywhere in the tree, a dotted one included: with
     `CORE.contract.md` tracked, `PROMOTE.contract.md` is a `name` finding and `CORE.contract.md`
     none. A missing path is reported once, as
     `path`, never also as `name`.
  4. Links resolve against the citing file's directory, including a directory target, and a
     dangling link's target is its resolved path (two spellings of one missing file are one
     target). Anchors, URL schemes and `mailto:` are skipped. A link resolving to the tree root
     (`..` from a subdirectory, `.` from the root) is held.
  5. Memory wikilinks are always reported, and line numbers are 1-based in file order. A `[[…]]`
     opening a code span (`` `[[rule]]` tables ``) is not a memory link.
  6. The tree scan reads tracked `.md` only (a `.py` citation is never scanned). A file on disk but
     untracked dangles when cited. The summary string is exact. A tracked `.md` holding an
     undecodable byte is scanned and its citation reported.
  7. `promote refs` exits 0 and names the target and `file:line`. Targets cited equally often sort
     by `(kind, target)`: a `link` to `docs/mm.md` before a `path` to `docs/aa.md`, and that before
     one to `docs/zz.md`. The memory table's rows are, by equality, each file and its count (`z.md`,
     `2`; `a.md`, `1`; `b.md`, `1`). In a carry where a carried doc
     cites an archived report, `carry:check_references` passes with the detail, by equality, `1 dangling
     citation(s) to 1 target(s) in 1 file(s); 0 memory link(s) in 0 file(s) — details: deltactl
     promote refs --framework-root <dest>`.
     Over a new parent that is a directory with no `.git`, the step's `run` returns, by
     equality, `references not checked: <error> — details: deltactl promote refs --framework-root
     <dest>`, never raising. `deltactl promote refs` over a
     `--framework-root` that is a directory with no `.git` exits `2` through `main`'s error
     boundary, its stderr starting `error: `, never a scan that exits 0.
- **Same-named tests (§4.6): REQUIRED tests, by PROPERTY, not by name:**
  1. A weaker body under a parent test's name, in the same test file, is listed with the file,
     its name, the parent's line and the build's line. A decorated test's line is its `def` line.
  2. A moved but unchanged test is not listed; a docstring, comment or formatting difference is
     not listed, and a docstring-only body equals `pass`, an `async def`'s too. A string statement after a body's first
     statement is code: a test that differs only by one is listed.
  3. A method of a module-level `Test*` class is listed as `Class::test_x`: the method's own name
     is filtered, never the class's.
  4. A changed decorator or argument list is listed.
  5. Only names and files both trees hold are compared; a file outside `TEST_GLOB` is not read.
  6. A file that does not parse is reported, not raised. A file holding an undecodable byte is
     compared, never unparsed. A missing build raises naming it, and the command maps it to exit 2. Each a
     case of its own, each `unparsed`: a source nested too deep for the parser (a
     `RecursionError`), and one whose parse runs out of memory (a `MemoryError`), and a file that
     cannot be read (an `OSError`).
  7. `promote tests` exits 0 with the rows and the summary, and writes nothing. With no differing
     test and one unparsed file, it prints no table, `not parsed: <path>` and the summary `0
     same-named test(s) with a different body, of 0 compared in 1 shared test file(s); 1 file(s)
     not parsed`, one whole line with `COLUMNS=40`. The table's header row is `File`, `Test`,
     `Parent line`, `Build line`, by equality.

### 7.2 Functional Gate (operator)

A step marked **Operator step** spends model usage or removes the Operator's resources, and states
why and its expected usage; the Operator approves every such step of the span once, as one block
run by `DELTA_GATE_OPERATOR=1 deltactl gate run --build <build> --directive <stem>`. Every other
step runs at `$0` in the span, against scratch under the build's `data/gate-*/` where it would
otherwise write into the framework root.

- `deltactl promote --help` lists `gaps`, `check`, `refs`, `assets`, `tests` and `build`.
- `deltactl promote assets` against the framework root prints the rules table with match counts and
  exits 0 only when every tracked path is classified and no rule is stale.
- `deltactl promote refs --framework-root <tree>` exits 0 and lists every dangling citation by target,
  with memory links by file.
- `deltactl promote assets --from <build>` prints the carry preview. A live `promote build` ends with
  the `chore: carry the hard assets forward from <parent>@<sha>` commit, carrying `Promoted-Build:
  <build>`, and its archived and
  dropped counts match the preview's (the commit counts them, never lists them, §4.4). The match
  is shown on a source whose preview archives or drops at least one path, when the current root
  has such a build; where every build previews `0/0`, the step plants one: a scratch source under
  the build's `data/gate-*/` that lacks a path the root tracks under an `archive` or `drop` rule
  (the preview counts a parent-only path, so a source that also holds the path previews it as
  shared, never archived or dropped), so the match is shown above zero. A count equal only at zero is reported as such and is not the match. The
  arm never depends on the order of the span's directives (another gate's end-to-end target
  existing or not).
- `deltactl promote build --from <build> --to <new parent> --dry-run` shows the three `readonly` carve
  steps as PASS and every other step as PLANNED, and writes nothing. A live promotion, at `$0` with
  `--to` a scratch directory under the build's `data/gate-*/`, makes the genesis commit first and
  the carry's last, with the lockfile commit between them when one is made (§4.2.4's
  `seal:commit_lockfiles` commits only when a lockfile is staged; a source that tracks its
  lockfiles carries them in the genesis commit and makes none), and both `import app.core; import app.orchestrator`
  checks pass, on the host and in the container, run with an exported `HOST_PROJECT_ROOT` naming
  another tree, so the container half shows §4.2.4's pin. The scratch parent is removed after, with the
  Poetry environment, containers, networks and image it made: `deltactl reap` lists none of them.
- `deltactl promote gaps` (no `--build`) scans `$DELTA_FRAMEWORK_ROOT` (the parent) and renders the
  gap table + a gating-count summary at `$0`; `deltactl promote gaps --build <name>` scans
  `data/<name>`'s code instead, against the framework root's directives when the build holds
  none.
- `deltactl promote tests --build <name>` lists, at `$0` and read-only, every same-named test whose
  body differs between the parent and the build, and exits 0.
- `deltactl promote check` exits non-zero while unreviewed gaps stand and `0` once every gap is either
  written into a directive or suppressed with a reason in `promotion-gaps.toml`.
- **Self-validation (de-41's `.ai/reports/PROPOSAL_PROMOTION_TOOL_AND_GAP_DETECTOR.md` §9):**
  pointed at a parent revision *before* a known write-back packet, `promote gaps` reports the
  packet's literals as `GAP`; pointed *after* it, they read `COVERED`. The packet is de-41's
  `7e9a304` over its parent `86e8a34` (read by `git archive`, never a worktree of the root):
  `_LOG_FORMAT` and `_LOG_DATEFMT` flip. A detector that cannot reproduce a hand-closed finding is
  not ready.

## 8. Structure

This directive's modules are `rich`-free except its command module, which renders. Two policy files
are each repository's own and no milestone authors them: `hard-assets.toml`, REQUIRED in a parent
for `promote assets` and for the carry (§4.3, §4.4), and `promotion-gaps.toml`, the OPTIONAL
operator-authored suppression allowlist (§4.1; absent → no suppressions).

### 8.1 Owned files

```text
delta_console/promotion.py           # §4.1  build_report + Tier 1/1b/2 extraction + suppression (pure, rich-free)
delta_console/steps.py               # §4.2.1 the phased, resumable step runner (profile-free)
delta_console/promote_build.py       # §4.2.2–§4.2.4 profile constants, rename + verifier, build_steps, promote; §4.4 carved_paths + carved_file + the carry gate and step
delta_console/assets.py              # §4.3  hard-assets.toml loader, matcher, default-deny check; §4.4 CarryPlan + plan_carry
delta_console/references.py          # §4.5  dangling-citation scan (report-only)
delta_console/same_name_tests.py     # §4.6  same-named tests with differing bodies (report-only)
delta_console/commands/promote.py    # §5.1  register(registry): the promote group's six leaves, their _cmd_promote_* handlers and renderers (§4.1–§4.6)
tests/test_promotion.py              # §7.1  detector unit tests incl. the self-validation flip
tests/test_steps.py                  # §7.1  executor property 1
tests/test_promote_build.py          # §7.1  executor properties 2–22 (6 but (e), 8's without-parent half, 10 but (d) and the restart's (g), 14's wire and seal cases)
tests/test_assets.py                 # §7.1  manifest properties 1–12
tests/test_carry.py                  # §7.1  carry properties 1–18, executor property 6 (e) (its parent's manifest), 8's with-parent half, 10 (d), (f) and the restart's (g), 14 (c) and 14 (e), references property 7's carry case
tests/test_references.py             # §7.1  references properties 1–6, and 7's `promote refs` case
tests/test_same_name_tests.py        # §7.1  same-named test properties 1–7
tests/test_commands_promote.py       # §7.1  the Commands group, the literal-rendering group, and every case that drives a promote command through main or its handler
```

### 8.2 Consumes

1. **Names.**

   ```text
   from delta_console.cli import resolve_framework_root  # DeltaConsoleCore DeltaConsole/cli.framework_root
   from delta_console.cli import main, parse_arguments  # DeltaConsoleCore DeltaConsole/cli.main
   from delta_console.cli import CommandRegistry, build_parser  # DeltaConsoleCore DeltaConsole/cli.registry
   from tests.gitrepo import git, init_repo  # DeltaConsoleCore DeltaConsole/tests.gitrepo
   ```

   The first line is the command module's; the other three are its tests'. `register(registry)` receives
   the registry as its argument; the command module may import `CommandRegistry` to annotate it, and
   for nothing else.

**Artifacts.**

| artifact | producer | producer-side guard |
|---|---|---|
| `<framework root>/.ai/_directives/*.md`, the prose `promote gaps`/`check` score against | the factory (DeltaConsoleCore §9.2) | the factory's guard of its declared items |
| `<framework root>/modules/*/src/**/*.py`, `modules/*/scripts/*.py`, `modules/*/tests/**/test_*.py` | the factory (DeltaConsoleCore §9.2) | the factory's guard of its declared items |
| `<framework root>/hard-assets.toml` `[[rule]]` keys `paths`, `promote`, `source`, `publish`, `docs`, `reason` | each repository's architect (DeltaConsoleCore §9.2) | the factory's guard of its manifest |
| a build's tracked files under `<framework root>/data/<build>/` | the factory's planner and coder (DeltaConsoleCore §9.3) | §4.2's carve reads tracked files only, through §4.3's `tracked_paths` |
