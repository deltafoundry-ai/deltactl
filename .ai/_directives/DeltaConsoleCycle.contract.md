# Strategic Directive: DeltaConsoleCycle — Contract

## 1. Project Goal

Build **DeltaConsoleCycle**, the operator's process surface in the `deltactl` operator CLI: **`next`**
(a build's cycle, each stage read from the artifact it leaves, and whose step comes next),
**`session`** (a framework role's interactive Claude session, started for the step that is that
role's), **`harvest`** (a build's retrospective declarations, written as a report and a
backlog) and **`eval anchors`** (whether a plan's milestones carried their directive's
prescriptions and golden values, and the record a build review requires). This is the **fourth and
last of four directives** (Core → Promote → Release → Cycle). No directive consumes it: it reads
what the others write.

## 2. Target Scope

Three top-level subcommands and the `eval` group's one command, which this directive's two command
modules register through DeltaConsoleCore §4.1's registry (§4.4, §4.7):

- **`next [--build <build>]`** ($0, read-only): the cycle of one build.
- **`session <role> [--project <path>] [--plan <b> | --build <b>] [--ad-hoc] [--model <m>]`**: the
  role's persona as an appended system prompt, in the role's directory, with the step `next` names
  as its prompt.
- **`harvest [--build <b>] [--retrospective <path>] [--out <path>] [--backlog <path>]
  [--no-backlog]`** ($0): the declarations of a build's `.ai/RETROSPECTIVE.md`.
- **`eval anchors --directive <stem> [--build <b>] [--milestones-dir <dir>] [--directives-dir
  <dir>] [--threshold <f>] [--all] [--golden]`** ($0): the prescription carry (§4.5) or, under
  `--golden`, the golden value carry (§4.6) of a directive's milestones.

Each takes `--framework-root`. Runtime dependencies: **`rich`** + the Python standard library only.

## 3. Implementation Strategy

**Cross-directive contract.** DeltaConsoleCycle is built **after** Core, Promote and Release, on
the same repo. Its three top-level subcommands, their subparsers and their `_cmd_<name>` handlers
live in its own command module, `delta_console/commands/cycle.py` (§4.4), and `eval anchors` in its
second, `delta_console/commands/eval.py` (§4.7), each of which DeltaConsoleCore §4.1's registry
finds by its convention; this directive never edits Core's `cli.py`. Its handlers run under Core's `main` and error boundary, and each calls Core's
`resolve_framework_root` (DeltaConsoleCore §4.1, §5.2). It reuses, never redefines, the names
§8.2 lists:
- from DeltaConsoleCore §4.1, `load_session` (`session.py`), `resolve_framework_root`,
  `add_build_flag` and `did_you_mean_build` (§4.4);
- from DeltaConsoleCore §4.2, `SHELL_GUARD_VAR`;
- from DeltaConsoleCore §4.2.1 (`build_records.py`), `CLOSE_PACKET_TRAILER`,
  `SUPERSEDED_BY_TRAILER`, `gate_result`, `accepted_fail`, `planned_stems`, `satellite_root`,
  `satellite_gate_report` and `console_root`;
- from DeltaConsoleCore §4.6 (`gate.py`), `operator_run_ended`;
- from DeltaConsoleCore §4.3, the hook `workflows.NEXT_REPORT`, which §4.4's `register` sets.

It reads every other directive's artifacts by value (gate reports, review reports, anchors
records, the Foreman's state and lifecycle log, commit trailers), and no directive imports from
it. The dependency spine: the prescription carry and its record (§4.5) with the `eval` module
(§4.7), then the golden value carry (§4.6), then `next` (§4.1), which reads the record through
§4.5's `record_path`, then `session` (§4.2), which starts a role only on the step `next` names,
then `harvest` (§4.3). Core's discipline applies to every command here: one
error boundary (DeltaConsoleCore §5.2) and path arguments resolved once, on entry
(DeltaConsoleCore §5.5).

## 4. Bounding Box Constraints

### 4.1 Build Cycle — `next` (`delta_console/cycle.py`; sets DeltaConsoleCore §4.3's `NEXT_REPORT`)

A build passes between the Operator and three roles: the Framework Architect, the Adversarial
Reviewer and the Integration Engineer. Every stage leaves an artifact on disk, so `deltactl next`
reads the stage from those artifacts and keeps no state of its own. It prints each stage with its
evidence, then the first step not yet taken: whose it is, what it is, and its command.

- Owners: `OPERATOR = "Operator"`, `ARCHITECT = "Framework Architect"`,
  `REVIEWER = "Adversarial Reviewer"`, `INTEGRATION = "Integration Engineer"`.
  The trailers (`CLOSE_PACKET_TRAILER`, `SUPERSEDED_BY_TRAILER`) and the build-record readers
  (`gate_result`, `accepted_fail`, `planned_stems`, `satellite_root`, `satellite_gate_report`,
  `console_root`) are DeltaConsoleCore §4.2.1's (`build_records.py`): imported, never redefined.
- `@dataclass(frozen=True) Stage(name, status, evidence)` with `status` one of `"done"`, `"todo"`,
  `"skipped"`; `NextStep(owner, action, command, stage="", handback=None)` (`command: str | None`; `handback: str |
  None`, what the architect records once the Operator's step is done, below; `stage` is the
  name of the stage that named the step, `"closed"` for the step after the last);
  `Cycle(build, stages: tuple[Stage, ...], next: NextStep, started: bool = False)`, `started` being
  the build-started reading of stage 4.
- Every Framework Architect step before the closed one (its stage a cycle stage, never `closed`,
  `promoted`, `released` or `published`) has the command `deltactl session architect --build
  <build>`. From the closed step on, a step's command is the one its stage states: the closed
  step's below, and REQUIRED 21's promoted and released steps (`deltactl promote release …`).
- Helpers:
  - `gate_report_id(stem)`: `SD{n}` for a stem matching `^SD_(\d+[a-z]?)_` (`SD_03a_Planning_Engine`
    → `SD03a`); any other stem is its own id.
  - `pending_operator_steps(report)`: a satellite gate report's steps left to the Operator, each
    as its row's first cell: every Markdown table row (`|`-delimited; an escaped `\|` is no
    delimiter, and is read as `|` in the cell, a hand-run command's included) whose last cell is `OPERATOR`, or `DECLINED` with an empty, `-` or `—` cell before it.
    A `DECLINED` row with a reason in that cell is dispositioned.
  - `hand_run_commands(report)`: of each row `pending_operator_steps` reads, in report order, one
    of whose cells before its result holds `HAND_RUN_MARK = "(the Operator, by hand)"` (a step the
    Operator runs outside any gate script), its command: the first such cell's `;`-separated part
    holding the mark, its backticks and the mark removed and its whitespace collapsed, so
    `` `deltactl reap --yes (the Operator, by hand); deltactl reap` `` gives `deltactl reap --yes`. A pending
    row without the mark is a scripted one.
  - `promoted_by(repo, build, run) -> str | None`: the full sha of the newest commit on `repo`'s
    `HEAD` whose `Promoted-Build` values (`PROMOTED_BUILD_TRAILER`, DeltaConsolePromote §4.2.2)
    include `build` exactly (`git log --format=%H%x09%(trailers:key=Promoted-Build,valueonly,
    separator=%x2C)`, one argument), else None.
  - `promotes_in_place(framework_root, run) -> bool`: true when a commit on the root's
    first-parent `main` carries a `Promoted-Build` trailer (`git log --first-parent main
    --format=%(trailers:key=Promoted-Build,valueonly)`, any non-blank line): the framework is one
    repository, whose builds `promote framework` promotes in place (DeltaConsoleRelease §4.5). A
    root with no such commit, a pre-cutoff tree such as de-50, is false, and so is a root whose
    `git log` fails.
  - `released_by(repo, promotion, run) -> str | None`: the full sha of the newest commit on any ref
    (`git log --all`, the same format) whose `Promotion-Commit` values (`PROMOTION_COMMIT_TRAILER`,
    DeltaConsoleRelease §4.1) include `promotion` exactly, else None.
  - `published_ref(repo, release, run) -> tuple[str, str] | None`: the first ref, with its full
    sha, of `git for-each-ref --contains <release> --format=%(refname)%09%(objectname)
    refs/remotes` (one argument for the format) that is `refs/remotes/<remote>/<published_branch>`
    for a remote `git remote` lists: a remote's published branch at the release or a descendant
    of it. `<published_branch>` is `load_satellite_manifest(repo).published_branch`
    (DeltaConsoleRelease §4.1), the working tree's manifest, which `promote publish` reads; a
    manifest that is absent or that the reader refuses (`OSError`, `ValueError`) gives None,
    NEVER a crash and NEVER a default branch. Local refs only: no `git fetch`, `ls-remote` or any
    network call.
  - `review_reports(reports_dir, prefix, build)`: the files matching
    `^<prefix>_<build>(?:_\w+)?\.md$` (both escaped), sorted; so a later round counts and a longer
    build name (`cde-42-10` for `cde-42-1`) does not.
  - `plan_edit_times(project_dir, stems, run)`: the committer times (`%ct`) of the target's `plan: `
    commits whose subject is not `plan: <stem>` for a planned stem: the plan's hand-edits.
  - `close_packet_committed(framework_root, build, run)`: True when a framework-root commit's
    `Close-Packet` trailer value equals `build` exactly (`git log
    --format=%(trailers:key=Close-Packet,valueonly,separator=%x0A)`).
  - `superseded_by(framework_root, build, run) -> str | None`: the first `Superseded-By` value of
    the newest framework-root commit whose `Close-Packet` values include `build` exactly and that
    carries a `Superseded-By`, else None (a later closing commit without one never unsupersedes it)
    (`SUPERSEDED_BY_TRAILER`). One `git log` reads both trailers per commit, a tab
    between them and a comma between values: `--format=%(trailers:key=Close-Packet,valueonly,
    separator=%x2C)%x09%(trailers:key=Superseded-By,valueonly,separator=%x2C)` (one argument, no
    space; a literal `,` inside `%(trailers:…)` ends the option and leaves an empty separator, and
    an ASCII record separator is a line break to `splitlines`).
  - `preconditions_path(framework_root, build) -> Path` = `<root>/.ai/reports/PRECONDITIONS_<build>.md`;
    `missing_review_givens(framework_root, build) -> list[str]`: one line per absent given of a
    factory build's Mode-2 review, the preconditions path with `(the Framework Architect's
    precondition record)`, and, for every `<stem>.golden.md` in `<root>/.ai/_directives/` whose
    anchors record `anchors.record_path(framework_root, build, stem)` =
    `<root>/.ai/reports/anchors/<build>/<stem>.json` (§4.5 writes it) is absent,
    `anchors for <stem> (deltactl eval anchors --directive <stem> --build <build>)`. `anchors` is
    §4.5's module, built in an earlier milestone of this directive: `cycle.py` imports
    `record_path` from it, and defines no second one.
  - `uncommitted_records(repo, paths, run) -> list[Path]`: of `paths`, in order, each that exists and
    that `repo` does not hold as it is: untracked, ignored, staged or changed since its commit. One
    call reads them all, `git -C <repo> --no-optional-locks --literal-pathspecs status --porcelain -z
    --no-renames --untracked-files=all --ignored -- <each path relative to repo>`
    (`--no-optional-locks`, since a plain `status` rewrites the index, and `next` writes nothing).
    `[]` when `repo` has no `.git`: a record in no repository counts as it exists. When git fails or
    times out, every existing one: nothing shows it committed.
  - `uncommitted_givens(framework_root, build, satellite, stems, run) -> list[Path]`: the
    `uncommitted_records` of the paths `missing_review_givens` reads, in the framework root, or with a
    `satellite` (else None) of those `missing_satellite_givens` reads for `stems`, in the satellite.
    One function per kind of build lists the paths, for both readers.
  - Every git call runs `git -C <repo>` with `stdin=DEVNULL`, captured text and
    `timeout=_GIT_TIMEOUT_SECONDS` (`_GIT_TIMEOUT_SECONDS = 10`), and reads as no lines when the
    repo has no `.git` or git exits non-zero.
- `build_cycle(framework_root, build, run=subprocess.run) -> Cycle`, with `project =
  <root>/data/<build>`, `reports = <root>/.ai/reports`, `milestones = <project>/.ai/milestones`.
  The stages, in order, and the step each names while not done:
  1. **scaffold**: `<project>/.git` exists. Step: Operator, `deltactl init <build>`.
  2. **plan**: a `MILESTONE_<n>.md` exists; the planned stems are the `MILESTONE_PLAN_<stem>.md`
     names. Step: Operator, `deltactl plan --directive <directive> ... --build <build>`.
  3. **plan review**: an `AR_MODE1_PREREVIEW` report exists. That report alone makes the stage
     `done`, whatever the hand-edit times: the disposition of its findings (below) is the next
     step, not the stage's status, so a superseded build keeps the stage `done`, never `skipped`.
     Not done and the build started: status
     `skipped`, no step. Not done, not started, and the warnings dispositioned, which is one
     expression, `(a hand-edit exists or the architect's record <reports>/PLAN_WARNINGS_<build>.md
     exists) and (the build is not a satellite build or its brief exists)` (the satellite clause
     below), and neither the record nor a satellite build's brief is one of `uncommitted_records`:
     Adversarial Reviewer,
     the plan review (Mode 1), `of the edited plan` only when a hand-edit exists, `deltactl session
     reviewer --plan <build>`; the evidence names the record when it exists. **A record counts once it
     is committed.** Dispositioned, with the record or the brief uncommitted (a hand-edit beside it
     excuses neither): the build's architect, `commit <the uncommitted paths, the brief first, joined
     ", ">, then the plan review`, and the evidence ends `; not committed: <their names>`. Not
     dispositioned: Framework
     Architect, disposition `deltactl plan`'s detector warnings (a `plan:` hand-edit commit, or a false
     positive recorded in `<reports>/PLAN_WARNINGS_<build>.md`, the action naming that path), then
     the plan review.
     When the review exists, the build has not started, and no hand-edit is newer than the newest
     review report's mtime, the next step is the Framework Architect's, its action by value
     `` disposition the Mode-1 review's findings (<the reports>); the run is then the Operator's
     (`deltactl run --build <build>`) ``: it names the run for the case where none needs an edit, and
     never as the architect's own. `<the reports>` is their names joined `, `, or their paths on a
     satellite build.
  4. **build**: the Foreman started when `<project>/.ai/foreman_state.json` exists or
     `<project>/.claude/` holds a `<thread uuid>.jsonl` directly, not in a subdirectory (Claude
     Code's `claude_code_events.jsonl`
     is not evidence: any session in the tree writes it). Done when the state's
     `last_processed_milestone` ≥ the highest milestone number and it holds no `operator_review`
     (an object with `milestone` and `summary`).
     An `operator_review` → Framework Architect, command `deltactl session architect --build <build>`
     (as every Framework Architect step before the closed one); its action is, by
     value, `` disposition the operator-review pause at milestone <n>: <summary> — resuming is then
     the Operator's (`deltactl run --build <build>`) ``. Started
     but short → Operator, `deltactl run --build
     <build>` (a failed milestone or usage-limit pause, or still running). Not started → Operator,
     `deltactl run --build <build>`.
  5. **gates**: for each planned stem, `<project>/.ai/reports/GATE_<gate_report_id>_OPERATOR_PASS.md`
     reads `PASS`, or reads `FAIL` with a reason `accepted_fail` returns, its entry then `<id> FAIL
     (accepted)`; only a `FAIL` is accepted, and a missing or unreadable report never is. The
     evidence lists each id with its result or `missing`, the entries joined
     ` · ` (`SD01 FAIL (accepted) · SD02 missing`; a satellite's `<stem> PASS (<n> Operator step(s) pending)`
     and `<stem> FAIL (accepted)` entries likewise). With no planned stem the
     stage is not done, evidence `no directives`: zero gates never certify a build. Step: Integration
     Engineer, `the §7.2 gate span (preflight, every directive's gate, cleanup)`,
     `deltactl session integration --build <build>`.
     **A span stopped on a FAIL.** With a gated report reading `FAIL` and not accepted, whatever the
     other reports read, the step tells two states apart, by whether a commit after the report changes
     the build's code: any path outside the build's `.ai/` (`git log … -- . ":(exclude).ai"`).
     - No such commit, for at least one failed report: the build's architect, command `deltactl session
       architect --build <build>`, its action by value `` fix the defect recorded in <reports>, or
       accept the FAIL (the line `**Accepted by the Operator:** <reason>` in its report); a commit that
       changes the build's code then resumes the gate span ``, `<reports>` the full paths of those
       reports alone, joined `, `.
     - One after every failed report: the gate span's owner and command, its action by value `resume
       the §7.2 gate span after the fix: rebuild the build's container, re-run the gate of <stems> as
       its next attempt, then the gates not yet run, then cleanup`, `<stems>` the failed stems joined
       `, `; on a satellite build, which has no container, without `rebuild the build's container, `.
     "After the report" is by ancestry on a factory build whose report is committed as it stands: a
     code commit in `<the report's last commit>..HEAD`, never by time, since two commits can share a
     second. A satellite's report is in another repository, so the committer time (`%ct`) of its last
     commit is compared with that of the build's newest code commit. An uncommitted or rewritten
     report, in either, is dated by its modification time. A missing or unreadable report is no `FAIL`:
     the step is the gate span's.
     **The gates a scoped build reruns.** The gated stems are the planned stems, then each stem of
     `rerun_stems(project_dir)` not among them, in its order. `SCOPE_FILE = ".ai/SCOPE.json"` is
     the record DeltaConsoleCore's scope check writes at `plan`; its key `gates_rerun` lists the
     stems whose §7.2 changed since the seed's `Plan-Source`. `rerun_stems(project_dir) ->
     list[str]` returns `[]` when `<project_dir>/.ai/SCOPE.json` is absent, else its `gates_rerun`
     list; other keys are ignored. It raises `ValueError(f".ai/SCOPE.json ill-formed: {why}")`, with
     `why` by value: `unreadable` (an `OSError` or `UnicodeDecodeError`), `not JSON`, `not an
     object`, `no gates_rerun list` (the key absent, or its value not a list), or `a gates_rerun
     entry is not a stem` (an entry that is not a non-empty string). A rerun stem's report is read
     as a planned stem's, and its evidence entry carries ` (rerun: §7.2 changed)` after its result:
     `SD01 PASS · SD02 missing (rerun: §7.2 changed)`, or a satellite's `<stem> missing (rerun:
     §7.2 changed)`. That entry is the message `next` prints for a missing rerun gate. A stem both
     planned and rerun is gated once, unmarked. On the `ValueError` the stage is not done, its
     evidence the error's message, and its step is the stage's own; the other stages read as they
     would, and `next` exits 0. The planned stems alone decide `no directives`.
  6. **givens**: `missing_review_givens(root, build)` and `uncommitted_givens` (above) are both empty.
     The evidence is `<n> missing`, then `, <m> not committed` when any is. Step: Framework Architect,
     `write the givens the build review needs: <each missing line, joined "; ">`, then `; and commit
     <the uncommitted paths, joined ", ">` when any is; with none missing, `commit <those paths>, then
     the build review`.
  7. **build review**: an `AR_MODE2_BUILDREVIEW` report exists. Step: Adversarial Reviewer,
     `deltactl session reviewer --build <build>`. A review report, either stage's, counts as it
     exists, committed or not.
  8. **close packet**: `close_packet_committed`. Step: Framework Architect, the close packet, whose
     last framework commit carries `Close-Packet: <build>`.

  The next step is the first one named in that order. When no stage is `todo` (each `done`, a
  `skipped` plan review included): the closed step, stage `closed`, the Operator's. When
  `promotes_in_place(framework_root)`, its action is `the cycle is closed: promote the build into
  the framework repository <framework root> (its dry run, then without --dry-run), or plan the next
  build` and its command `deltactl promote framework --build <build> --dry-run`. Otherwise its action
  is `the cycle is closed: promote the build into a new framework root, or plan the next build` and
  its command `deltactl promote build --from data/<build> --to <new framework root>`. **A superseded build** (`superseded_by` returns `<new>`: the Operator re-planned it under
  another name, and the architect's closing commit carries `Close-Packet: <build>` and
  `Superseded-By: <new>`) gains a last stage `superseded`, done, evidence `Superseded-By: <new>`, and
  its next step is the Operator's, stage `superseded`: `none: the cycle ended, <build> was
  superseded by <new>`, command `deltactl next --build <new>`, whatever its other stages read. Its
  stages the cycle never reached read `skipped`, never `todo`: each `todo` stage becomes `skipped`,
  evidence unchanged.
  **A promoted build.** When no stage is `todo` and the build is not superseded, `promoted_by` in
  the repository its close packet is read from (the framework root, or the satellite) giving a sha
  adds a stage `promoted`, done, evidence `Promoted-Build: <build> (<sha[:12]>)`. The next step is
  then the architect's (the Framework Architect, or for a satellite build the Project Architect),
  stage `promoted`: `<build> is promoted (<sha[:12]>): the repository's own check on the promoted
  tree, then release it (its dry run first), or plan the next build`, command `deltactl promote
  release --tag <tag> --repo <repository> --dry-run`. **A released build:** `released_by(<repository>,
  <that sha>)` giving a release adds a further stage `released`, done, evidence `<release[:12]> <its
  tags>` (`git tag --points-at <release>`, joined `, `, or `untagged`), and the next step is the
  Operator's, stage `released`: `` <build> is released (<release[:12]>): publish it to the release
  remote (its dry run first), or plan the next build (a publish made from another clone shows here
  after `git fetch`) ``, command `deltactl promote publish --tag <tag>
  --remote <release remote> --repo <repository> --dry-run`, `<tag>` the release's one tag when it
  has exactly one. **A published build:** `published_ref(<repository>, <the release>)` giving a ref
  adds a further stage `published`, done, evidence `<ref> (<sha[:12]>)`
  (`refs/remotes/public/release (2b294e65702e)`), and the next step is the Operator's, stage
  `published`: `<build> is published (<ref>): the cycle is complete, plan the next build`, command
  None, NEVER `deltactl promote publish`. A released build with no such ref keeps the publish step.
  Each stage is added only when found, so a build never promoted reads as before;
  a factory build `promote build` carried into a new root stays closed, its promotion being in
  another repository.
- **A satellite build.** A build whose `satellite_root(project_dir)` (DeltaConsoleCore §4.2.1) is
  not None is a satellite build. Its records live in its satellite, so `build_cycle` reads them
  there and names other owners (`PROJECT_ARCHITECT = "Project Architect"`):
  - the review reports (`AR_MODE1_PREREVIEW`, `AR_MODE2_BUILDREVIEW`) from `<satellite>/.ai/reports/`;
    the plan review's command is `deltactl session reviewer --plan <build>` and the build review's
    `deltactl session reviewer --build <build>`, as a factory build's (§4.2 starts each on a satellite
    build), and each action names the report to write there and the brief;
  - **plan review**: the warnings record is `<satellite>/.ai/reports/PLAN_WARNINGS_<build>.md`,
    never the framework root's, and the warnings are dispositioned only when the brief
    `<satellite>/.ai/reports/REVIEW_BRIEF_<build>.md` also exists, whether a hand-edit or the
    record dispositioned them, since the reviewer reads it first; until then the Project Architect's warnings step also names the brief to write, and
    the reviewer's action names the brief;
  - every Framework Architect step is the Project Architect's, its command before the closed step,
    as a factory build's, `deltactl session architect --build <build>`;
  - **gates**: each gated stem's (the planned stems, then `rerun_stems`, above)
    `satellite_gate_report(satellite, stem, build)`
    (DeltaConsoleCore §4.2.1, `<satellite>/.ai/reports/GATE_<stem>_<build>.md`) reads `PASS`, or reads `FAIL` with a reason
    `accepted_fail` returns, its evidence then `<stem> FAIL (accepted)`; the step is the Project
    Architect's, its action by value `` the §7.2 gate span on the host (preflight, each directive's
    gate scripts through `deltactl gate run`, cleanup), one report per directive at
    <satellite>/.ai/reports/GATE_<directive>_<build>.md `` (the backticks around `deltactl gate run`
    are part of the literal). Only a `FAIL` is
    accepted: a missing or unreadable report never is. A `FAIL` not accepted takes stage 5's two states,
    both the Project Architect's. Every report reading `PASS` (or an accepted
    `FAIL`) is still not done while any lists a pending Operator step (`pending_operator_steps`):
    each such stem's evidence is `<stem> PASS (<n> Operator step(s) pending)`, and the step is the
    Operator's, its action `the gate span's <total> pending Operator step(s) (<stem> <n>, …):
    approve them as one block and run them, then the Project Architect records each in its report;
    or decline each with a reason in its report` (the total, the count per stem, and the three
    dispositions); its command
    `DELTA_GATE_OPERATOR=1 deltactl gate run --build <build> --directive <each such stem>`, the stems
    in planned order joined by one space (`--directive A B`); that
    step's total, counts and stems take the scripted pending rows alone (each stem's evidence
    still counts every pending row). When every pending row is hand-run (`hand_run_commands`), the
    step is the Operator's, its action `the gate span's <total> pending Operator step(s) run by hand
    (<stem> <n>, …): run each, then the Project Architect (`deltactl session architect --build
    <build>`) records each in its report; or decline each with a reason in its report` (the backticks
    part of the literal), its command those commands, stem by stem in planned order,
    joined `; `. A hand-run row never makes the command a `DELTA_GATE_OPERATOR=1` rerun, which runs
    the directive's whole gate script again;
    **the hand-back**: a stem's scripted pending rows are run once `operator_run_ended(project, stem)`
    (DeltaConsoleCore §4.6) is later than its report's modification time, whatever the run's outcome.
    The Operator's scripted step then counts and names only the stems not yet run. With no such stem
    left and at least one run, the step is the Project Architect's, `deltactl session architect --build
    <build>`, its action `record the Operator's results in <report> (step(s) <row>, <row>); <report>
    (step(s) …): ask the Operator for each, and keep the row of one not done OPERATOR, with why in its
    evidence`: each such report's path and its scripted pending rows' first cells. Recording changes
    the report, so a row kept `OPERATOR` is the Operator's again. The console sees no hand run, so a step of hand-run rows alone
    stays the Operator's and carries that same text over those rows as its `handback`. A factory
    report is written once every step has run, so no pending row hands its step back;
  - **givens**: `uncommitted_givens` (above) in the satellite, and
    `missing_satellite_givens(build, satellite, stems)`: the brief
    `<satellite>/.ai/reports/REVIEW_BRIEF_<build>.md` (`(the Project Architect's review brief)`), and
    an anchors record `anchors.record_path(satellite, build, stem)` (in the satellite, where `eval
    anchors --build` writes a satellite build's record) for each of `stems`, the directives the
    build planned (its `MILESTONE_PLAN_<stem>.md` overlays, the plan stage's), whose
    `<satellite>/.ai/_directives/<stem>.golden.md` exists, its line by value `anchors for <stem>
    (deltactl eval anchors --directive <stem> --build <build> --directives-dir
    <satellite>/.ai/_directives)`. A
    golden the build did not plan (a directive added after it) is not a given;
  - **close packet** and supersession: the trailers on a commit in the satellite, not the framework
    root;
  - **closed**: the Project Architect's, stage `closed`: `the cycle is closed: promote the build
    into the satellite <satellite> (its dry run, then without --dry-run), or plan the next build`, its
    command `deltactl promote satellite --build <build> --repo <satellite> --dry-run` (Release §4.2).
- `render(cycle) -> list[str]`: `=== deltactl next — <build>`, one `  [<status>] <stage>  <evidence>`
  line per stage, `Next — <owner>: <action>`, then `  <command>` when there is one.
- `build_names(framework_root) -> list[str]`: the sorted names of the directories under
  `<root>/data/` that hold a `.git`.
- `cmd_next(framework_root, build, out=None, run=subprocess.run, *, copy=False, command_only=False,
  err=None) -> int` prints `render` and
  returns 0. With `command_only` it prints the next step's command alone, one line, exactly as
  `render` shows it without the indent, a placeholder such as `<tag>` included. With `copy` it prints
  `render`, then calls `copy_to_clipboard(command)`, then prints `copied: <command>` to `err` (stderr).
  Neither runs the command. A next step with no command (a published build's) is a `RuntimeError`, so
  exit 2: `the next step on <build> has no command: <action>`, after `nothing copied: ` with `copy`,
  whose report is printed first. When `<root>/data/<build>` is not a directory it prints no cycle and raises
  `FileNotFoundError` (exit 2) naming `data/<build>`, `Builds here: <build_names, comma-separated,
  or none>.` and `deltactl init <build>`: a file in `data/` or a mistyped name would otherwise read as
  a build not yet scaffolded.
- `copy_to_clipboard(text, *, run=subprocess.run, which=shutil.which, platform=None) -> None` puts
  `text`, UTF-8, with no newline added, on the system clipboard through the platform's own tool, no
  new dependency: `["pbcopy"]` when `platform` (default `sys.platform`) is `darwin`, else `["wl-copy"]`,
  then `["xclip", "-selection", "clipboard"]`. The tools `which` finds are tried in order until one
  exits 0. Each runs with the text as its `input`, `stdout` and `stderr` both `DEVNULL` (NEVER a pipe:
  `xclip` and `wl-copy` leave a process that holds it open), `timeout=_CLIPBOARD_TIMEOUT_SECONDS` (`5`)
  and the environment plus `LC_ALL=en_US.UTF-8`, since `pbcopy` decodes by the locale. Otherwise it
  raises `RuntimeError`, never a silent return: `nothing copied: no clipboard tool on PATH (<the
  platform's tools, joined " or ">)`, or `nothing copied: ` and each failure joined `; `, `<tool> exited
  <n>`, `<tool> timed out after 5 s` or `<tool>: <the OSError>`.
- CLI: `next [--build <build>] [--copy | --command]` (`add_build_flag`, not required; the two flags in
  one argparse group, `--command` with `dest="command_only"`) with `--framework-root`; the build
  defaults to the session's project, and with neither `_cmd_next` raises `` ValueError("no build —
  pass --build or run `deltactl plan` first") ``.
- **Handing the build on (DeltaConsoleCore §4.3's hook).** `next_report(framework_root, build) ->
  list[str]` returns `render(build_cycle(framework_root, build))`. §4.4's `register` sets
  `workflows.NEXT_REPORT = next_report`, so `plan` ends with the
  report after its last directive, in place of a fixed next-step line, and `run` after a foreman
  exit 0 or 2, and not after 1. Core imports nothing from this module.

REQUIRED tests, each specified by the property it asserts (names are not prescribed), on a
synthetic framework root and build with real git, every record a case writes committed in the
repository that holds it unless the case says otherwise:
1. Walking one build through every stage, each artifact moves the next step to the owner and
   command above: init, plan (its command, by value, `deltactl plan --directive <directive> ...
   --build <build>`), the PA's warnings (the action naming `PLAN_WARNINGS_<build>.md`),
   the Mode-1 review after a hand-edit (its action holding `of the edited plan`, its command
   `deltactl session reviewer --plan <build>`), the PA's
   Mode-1 dispositions while no hand-edit is newer than the review (the action by value), `run`
   after one is, the PA on an operator-review pause (the action by value), `run` on a short build, the IE
   on a finished build (its action, by value, `the §7.2 gate span (preflight, every directive's
   gate, cleanup)`, and its command `deltactl session integration --build <build>`), the PA
   while a gate report reads `FAIL` (the evidence shows it), the PA naming the preconditions, by
   value `<root>/.ai/reports/PRECONDITIONS_<build>.md (the Framework Architect's precondition
   record)`, then each anchors command, by value `anchors for <stem> (deltactl eval anchors
   --directive <stem> --build <build>)`, the AR with `--build`, the PA's close
   packet, and the Operator's promotion once the trailer is committed, with every stage done, in a
   framework root with no `Promoted-Build` commit: the closed step's action, by value, `the cycle is closed: promote the build into a new framework
   root, or plan the next build`, and its command `deltactl promote build --from data/<build> --to
   <new framework root>`.
2. A plan review not run before the build started is `skipped` and is never the next step, and
   once every other stage is done the next step is the closed one. One
   that ran reads `done`, both while its findings await the Framework Architect's disposition (the
   next step) and on a superseded build.
3. Claude Code's `claude_code_events.jsonl` does not show a build started, nor does any other
    `*.jsonl` whose name is not a uuid; a `<uuid>.jsonl` does.
4. `review_reports` takes a later round and not a longer build name.
5. The close-packet trailer matches the build exactly: a trailer for `<build>0` and a commit
   message that only mentions the words do not close it.
6. `gate_report_id` maps `SD_03a_…` to `SD03a`, `SD_01_…` to `SD01`, and a non-SD stem to itself.
7. `next` writes nothing: every file's mtime and size under the framework root are unchanged.
8. `next` is a top-level subcommand; it takes `--build`, defaults to the session's project, and
   exits 2 naming the missing build and `--build` when there is neither.
9. `run` prints the report after exit 0 (next: the IE) and 2 (next: the PA, on a pause) and nothing
   after 1; `plan` ends with the report instead of `Next: deltactl run`. Each runs with Core's
   `workflows.NEXT_REPORT` set as Cycle sets it, to `next_report`.
10. In test 1, every step also carries the stage that named it, and every Framework Architect step's
    command before the closed one is `deltactl session architect --build <build>`.
11. `next` on a file in `data/` and on a name with no directory exits 2, prints no cycle, and names
    the builds that do exist.
12. A commit carrying `Close-Packet: <build>` and `Superseded-By: <new>` ends the build's cycle: the
    next step is the Operator's `deltactl next --build <new>`, its action by value `none: the cycle
    ended, <build> was superseded by <new>`, and the last stage is `superseded`; no
    stage reads `todo`, each the cycle never reached reading `skipped`; a `Superseded-By` on a
    commit closing another build does not apply. A commit carrying two `Close-Packet` values,
    another build's and `<build>`, closes `<build>` and supersedes it by its `Superseded-By`. A later commit closing `<build>`
    with no `Superseded-By` leaves it superseded.
13. A satellite build's cycle, each lettered item a case of its own:
    (a) walked through every stage, it names the Project Architect for the PA's and IE's steps, each
    with the command `deltactl session architect --build <build>` (its Mode-1 dispositions and pause
    actions by value, the first naming the report's path in the satellite; its gates action, by value, naming
    `deltactl gate run` within its backticks (`` through `deltactl gate run`, cleanup) ``) and
    `<satellite>/.ai/reports/GATE_<directive>_<build>.md`), and the reviewer for the reviews,
    `deltactl session reviewer --plan <build>` and `deltactl session reviewer --build <build>`; a satellite gate report and anchors record count, and the closed
    step's owner is the Project Architect, its action, by value, `the cycle is closed: promote the
    build into the satellite <satellite> (its dry run, then without --dry-run), or plan the next
    build`, and its command `deltactl promote satellite --build <build> --repo <satellite>
    --dry-run`;
    (b) and (c) its plan review stays the Project Architect's, naming the brief, while the warnings
    are dispositioned but the brief is absent: (b) dispositioned by a hand-edit, (c) by the record
    alone;
    (d) with the brief, the plan review is the reviewer's, its command `deltactl session reviewer
    --plan <build>`, whose action names the brief and the report to write, `<satellite>/.ai/reports/AR_MODE1_PREREVIEW_<build>.md`, never a
    framework-root path;
    (e) the build review's command is `deltactl session reviewer --build <build>`, and its action
    names the brief and `<satellite>/.ai/reports/AR_MODE2_BUILDREVIEW_<build>.md`;
    (f) to (i) a record at the framework root does not count for it, each planted with the
    satellite lacking its own and leaving its stage `todo`, and each the only given of its stage
    missing: every other record that stage reads is present in the satellite (for (h), the brief
    and every other planned directive's anchors record), so the decoy alone decides the stage, and
    the satellite's own record then makes it done: (f) `AR_MODE1_PREREVIEW_<build>.md`,
    (g) `AR_MODE2_BUILDREVIEW_<build>.md`, (h) the anchors records, (i) a commit carrying
    `Close-Packet: <build>`;
    (j) a build whose record names one satellite reads its records from that root, never another
    satellite's: two satellites, each with a brief and warnings record, only the recorded one's
    moving the plan review;
    (k) a build without the record is not a satellite build even holding a replicated
    `PROJECT_ARCHITECT.md`: `satellite_root` is None and the next step is the Framework Architect's;
    (l) a build with the record is a satellite build even with a compose file;
    (m) a build with no record, no compose file and the replicated `CONSOLE_ARCHITECT.md` is
    `console_root()`'s, and (n) with a compose file it is a factory build;
    (o) its givens are done with an anchors record for each planned directive's golden though the
    satellite holds a golden the build did not plan, and one planned record removed reads `1
    missing`, the given by value `anchors for <stem> (deltactl eval anchors --directive <stem>
    --build <build> --directives-dir <satellite>/.ai/_directives)`; with every record present and
    the brief absent, the one missing given is, by value,
    `<satellite>/.ai/reports/REVIEW_BRIEF_<build>.md (the Project Architect's review brief)`;
    (p) a record holding only whitespace (`"  \n"`) is no record: on a build with a compose file,
    `satellite_root` is None, never `Path("")`.
14. For an `SD_<nn><x>_…` stem, the report a discovered `verify_sd<nn><x>_…` script names (DeltaConsoleCore
    §4.6's `report_name`) is the one `gate_report_id` reads (`SD03a`, never `SD03A`).
15. The warnings record, under two preconditions that are part of the property (without them a
    wrong-root reading passes): (a) the build has NO hand-edit, so the record alone decides; (b) on
    a satellite build, its brief is PRESENT, so the record is what decides. With (a), the
    architect's warnings record `PLAN_WARNINGS_<build>.md` moves the plan review to the Adversarial
    Reviewer (its action not calling the plan edited, the stage's evidence naming the record); a
    record for a longer build name (`<build>0`) does not. With (a) and (b), on a satellite build
    the record in `<satellite>/.ai/reports/` moves it to the reviewer, and the same record at the
    framework root does not.
16. A build with milestones but no `MILESTONE_PLAN_<stem>.md`, built to its last milestone, has its
    gates stage not done with evidence `no directives`, and the next step is the gate span.
17. A satellite build's gate reports, each a case of its own:
    (a) with every report reading `PASS`, a report row whose result is `OPERATOR` keeps the gates
    stage not done, its evidence naming the stem's pending count, and the next step is the
    Operator's with the `DELTA_GATE_OPERATOR=1 deltactl gate run` command naming that stem, its action
    by value `the gate span's <total> pending Operator step(s) (<stem> <n>, …): approve them as one
    block and run them, then the Project Architect records each in its report; or decline each
    with a reason in its report`;
    (b) the row `DECLINED` with no reason keeps it not done, and (c) `DECLINED` with a reason lets
    it be done;
    (d) with another stem's report reading `FAIL`, the pending row does not make it the Operator's
    step: the next step is the Project Architect's fix (31);
    (e) a report reading `FAIL` with `**Accepted by the Operator:** <reason>` lets the stage be
    done, its evidence `<stem> FAIL (accepted)`;
    (f) with an empty, `-` or `—` reason it is still a `FAIL` (stage 5's step on one);
    (g) an accepted `FAIL` still waits on another report's pending Operator step;
    (h) the line on a report with no `**Overall Result:**` accepts nothing;
    (i) a report whose one pending row's command cell reads `` `deltactl reap --yes (the Operator, by
    hand); deltactl reap` `` keeps the stage not done, its evidence counting the row, and the next step
    is the Operator's with the command `deltactl reap --yes`, by value, and the hand-run action by
    value `the gate span's <total> pending Operator step(s) run by hand (<stem> <n>, …): run each,
    then the Project Architect (`deltactl session architect --build <build>`) records each in its
    report; or decline each with a reason in its report`; never a `DELTA_GATE_OPERATOR=1` command;
    (j) with a scripted and a hand-run row in one report and a hand-run row in another, the step is
    the `DELTA_GATE_OPERATOR=1` rerun naming the first stem alone, its total 1; once the scripted row
    is recorded, the step's command is both hand-run commands joined `; `, its action counting one
    per stem;
    (k) with two stems' reports, `A` then `B` in planned order, each holding a scripted pending row,
    the step's command is `DELTA_GATE_OPERATOR=1 deltactl gate run --build <build> --directive A B`, by
    value, the stems joined by one space;
    (l) with a scripted `OPERATOR` row, a `DECLINED` one with no reason and a hand-run row in one
    report, and an `operator` run of its script that ended after it changed, `exit 0`, `exit 1` and
    `interrupted` each its own case, the step is the Project Architect's, its evidence still counting
    all three, and its action the recording text, by value `record the Operator's results in <report>
    (step(s) <row>, <row>): ask the Operator for each, and keep the row of one not done OPERATOR,
    with why in its evidence`, `<report>` the report's path and each `<row>` a scripted pending row's
    first cell;
    (m) an `—` run ended after the report, or an `operator` run ended before it, each its own case, beside
    another stem's `operator` run, leaves the step the Operator's, naming the first stem;
    (n) of two stems with a scripted row each, the first run, the Operator's step names and counts
    the second alone, with `handback` None; both run, the architect's action is
    (l)'s text with both reports before its one `:`, joined `; `
    (`<report> (step(s) <row>); <report> (step(s) <row>): ask …`);
    (o) with only hand-run rows, in two reports, the step is the Operator's and its `handback` is
    (l)'s recording text by value, over both reports' hand-run rows, joined as in (n).
18. A scoped build's rerun gate, on a satellite build whose one planned stem's report reads `PASS`:
    with `.ai/SCOPE.json` reading `{"gates_rerun": ["<other>"]}`, the gates stage is not done, its
    evidence by value `<planned> PASS · <other> missing (rerun: §7.2 changed)`, and the next step
    is the Project Architect's gate span; `<satellite>/.ai/reports/GATE_<other>_<build>.md` reading
    `PASS` then makes the stage done, its entry `<other> PASS (rerun: §7.2 changed)`. With
    `{"gates_rerun": ["<planned>"]}` the planned stem is gated once, its entry unmarked.
19. With no `.ai/SCOPE.json`, and with one reading `{"gates_rerun": [], "changed": ["X"]}`, the
    gates stage's status and evidence equal those of the same build without the rerun rule.
20. Each ill-formed `.ai/SCOPE.json`, each a case of its own, with every planned report reading
    `PASS`: bytes that are not UTF-8 (`unreadable`), `{` (`not JSON`), `[]` (`not an object`), `{}`
    and `{"gates_rerun": "X"}` (`no gates_rerun list`), and `{"gates_rerun": [""]}` and
    `{"gates_rerun": [3]}` (`a gates_rerun entry is not a stem`). Each keeps the gates stage not
    done with the evidence `.ai/SCOPE.json ill-formed: <why>`, by value, and `next` exits 0.
21. A promoted and a released build, on git repositories the test makes, each a case of its own:
    (a) a closed satellite build whose satellite has a later commit carrying `Promoted-Build:
    <build>` gains the last stage `promoted`, done, its evidence by value `Promoted-Build: <build>
    (<sha[:12]>)`, and the next step is the
    Project Architect's release dry run, its action `<build> is promoted (<sha[:12]>): the
    repository's own check on the promoted tree, then release it (its dry run first), or plan the
    next build` and its command `deltactl promote release --tag <tag> --repo <repository> --dry-run`,
    each by value;
    (b) `Promoted-Build: <build>0` does not promote `<build>`: the next step stays the closed one;
    (c) a commit on another branch carrying `Promotion-Commit: <the promotion's sha>`, tagged
    `v1.0.0`, adds the stage `released` (`<sha[:12]> v1.0.0`) and makes the next step the
    Operator's publish dry run naming `--tag v1.0.0`, its action by value: `` <build> is released
    (<release[:12]>): publish it to the release remote (its dry run first), or plan the next build
    (a publish made from another clone shows here after `git fetch`) ``;
    (d) the release untagged reads `<sha[:12]> untagged` and its command names `--tag <tag>`;
    (e) a release naming another promotion does not count: the next step stays the promoted one;
    (f) a factory build whose framework root carries the promotion (`promote framework`) makes the
    next step the Framework Architect's release dry run with `--repo <framework root>`;
    (g) a closed factory build whose framework root's `main` holds an earlier commit carrying
    `Promoted-Build: <another build>` makes the next step the Operator's, stage `closed`, command
    `deltactl promote framework --build <build> --dry-run`, its action by value `the cycle is
    closed: promote the build into the framework repository <framework root> (its dry run, then
    without --dry-run), or plan the next build`;
    (h) the same trailer on a commit merged into `main` from another branch, off the first-parent
    line, keeps the closed step `deltactl promote build --from data/<build> --to <new framework
    root>`;
    (i) on (c)'s release, a satellite manifest reading `[satellite]` and a `threshold` alone and a
    remote `public` whose `refs/remotes/public/release` is the release add the stage `published`,
    done, evidence `refs/remotes/public/release (<sha[:12]>)`, and make the next step the
    Operator's, stage `published`, command None, its action by value `<build> is published (<ref>):
    the cycle is complete, plan the next build`; (c)'s action, without the
    ref, ends `` (a publish made from another clone shows here after `git fetch`) ``, by value;
    (j) that ref at a commit whose parent is the release reads `published`, its evidence naming
    that commit;
    (k) the ref at the promotion (not at or after the release), `refs/remotes/public/main` at the
    release, and `refs/remotes/<x>/release` for an `<x>` that is not a remote, all at once, keep
    the stage `released` and its publish step;
    (l) a manifest with `published_branch = "main"`: `refs/remotes/public/release` at the release
    keeps `released`, and `refs/remotes/public/main` there reads `published`;
    (m) with the ref at the release, no manifest, a manifest that is not TOML, and a `[satellite]`
    table with no `threshold`, each a case of its own, keep `released`;
    (n) the release tagged `v1.0.0` and `v1.0.1` reads `<sha[:12]> v1.0.0, v1.0.1`, and its command
    names `--tag <tag>`, neither of the two.
22. `render` names the Operator by value: on a build with no `.git`, its next-step line begins
    `Next — Operator: `, the literal, and the line after it is `  deltactl init <build>`.
23. A factory build's rerun gate: with its one planned stem `SD_01_<x>`'s
    `GATE_SD01_OPERATOR_PASS.md` reading `PASS` and `.ai/SCOPE.json` reading `{"gates_rerun":
    ["SD_02_<y>"]}`, the gates stage is not done, its evidence by value `SD01 PASS · SD02 missing
    (rerun: §7.2 changed)`, and the next step is the Integration Engineer's gate span;
    `GATE_SD02_OPERATOR_PASS.md` reading `PASS` then makes the stage done, its evidence `SD01 PASS ·
    SD02 PASS (rerun: §7.2 changed)`.
24. The planned stems alone decide `no directives`: a build with no `MILESTONE_PLAN_<stem>.md`,
    built to its last milestone, whose `.ai/SCOPE.json` reads `{"gates_rerun": ["<stem>"]}` and
    whose report for that stem reads `PASS`, has its gates stage not done with evidence `no
    directives`, and the next step is the gate span.
25. A factory build's accepted gate `FAIL`, each a case of its own: with its one planned stem
    `SD_01_<x>`'s `GATE_SD01_OPERATOR_PASS.md` reading `**Overall Result:** FAIL` and
    `**Accepted by the Operator:** <reason>`, the gates stage is done, its evidence by value `SD01
    FAIL (accepted)`; with the reason `-`, the stage is not done and the next step is the Framework
    Architect's fix (31); with the line on a report with no `**Overall Result:**`, it is not done and
    the next step is the Integration Engineer's gate span.
26. `build_names` lists only the directories under `<root>/data/` that hold a `.git`: with a build,
    a directory `nogit` holding none and a file `afile` beside it, it is `[<build>]`; for a root
    with no `data/`, it is `[]`.
27. With no `--build` and an empty session, `next` exits `2`, printing no cycle, and its stderr
    holds, by value, `` error: no build — pass --build or run `deltactl plan` first ``.
28. A `MILESTONE_1.md` at the build's root, with none under `.ai/milestones/`, is no plan: the plan
    stage is not done, and the next step is the Operator's plan.
29. `REVIEWER` is `Adversarial Reviewer`, by value; and with a `run` that records its keywords,
    `released_by` on a real repository passes `stdin=subprocess.DEVNULL` and `timeout=10` to every
    git call.
30. **A record counts once it is committed.** Each lettered item is a case of its own:
    (a) a factory build's `PLAN_WARNINGS_<build>.md`, written and not committed, makes the step the
    Framework Architect's, stage `plan review`, command `deltactl session architect --build <build>`,
    its action by value `commit <the record's path>, then the plan review`, the stage's evidence
    ending `; warnings record <name>; not committed: <name>`; staged alone, it still is; committed, the step is the
    reviewer's; edited after its commit, it is the architect's again;
    (b) with a hand-edit and no record the step is the reviewer's, and an uncommitted record beside
    the hand-edit makes it (a)'s;
    (c) a satellite build's brief and record, both uncommitted, are both named, the brief first, in
    the Project Architect's action, and with the record committed the brief alone is;
    (d) an uncommitted anchors record makes the givens `0 missing, 1 not committed` and the action
    `commit <its path>, then the build review`; that record deleted and the committed preconditions
    edited make it `1 missing, 1 not committed` and the action, by value, `write the givens the build
    review needs: anchors for <stem> (deltactl eval anchors --directive <stem> --build <build>); and
    commit <the preconditions path>`;
    (e) on a satellite build, an edited brief and anchors record are both named in the Project
    Architect's `commit …, then the build review`;
    (f) a record a `.gitignore` matches is not committed: the step is (a)'s;
    (g) in a framework root with no `.git`, a record that exists counts;
    (h) `uncommitted_records` over a committed record and an absent one is `[]`, and with a `run` that
    raises `TimeoutExpired` it is the record alone;
    (i) with a committed record's modification time changed, `next` leaves the root's `.git/index`, its
    bytes and its modification time, as they were;
    (j) an uncommitted `AR_MODE2_BUILDREVIEW_<build>.md` still makes its stage done.
31. **A span stopped on a FAIL,** on a build whose first gate's report reads `FAIL`, committed with a
    `scripts/` file, and whose second is missing. Each lettered item is a case of its own, each action
    by value:
    (a) with nothing after it, the step is the Framework Architect's, stage `gates`, command `deltactl
    session architect --build <build>`, its action the fix naming the report's path;
    (b) a later commit that changes only paths under `.ai/` leaves it (a)'s;
    (c) a later commit of `modules/a.py`, in the same second, makes it the Integration Engineer's, its
    action the resumption naming the first stem;
    (d) after that fix, the report rewritten as a second `FAIL` makes it (a)'s again, uncommitted and
    then committed;
    (e) a report rewritten and not committed, its modification time before the newest code commit's,
    gives (c)'s;
    (f) with the first report fixed and a second `FAIL` committed after the fix, the action names the
    second report alone, and after another code commit the resumption names both stems;
    (g) a satellite build's `FAIL`, committed in the satellite after the build's last code commit, is
    the Project Architect's fix, a later `.ai/` commit in the build leaves it, and a later code commit
    makes it the Project Architect's resumption, with no container named.
32. **The command, printed or copied.** Each lettered item is a case of its own:
    (a) `command_only` prints `<command>\n` and nothing else, and copies nothing;
    (b) `copy` prints `render`, copies the command exactly and prints `copied: <command>` to `err`;
    (c) on a published build, whose step has no command, each raises `RuntimeError` and copies
    nothing: `command_only` prints nothing, its message exactly `the next step on <build> has no
    command: <action>`; `copy` prints the report, its message `nothing copied: ` and that same text;
    (d) a `copy_to_clipboard` that raises leaves no `copied:` line;
    (e) `copy_to_clipboard("é x")` runs `pbcopy` on `darwin`, `wl-copy` elsewhere with both tools on
    PATH and `xclip -selection clipboard` with that one alone, its `input`, `stdout`, `stderr`,
    `timeout` and `env` by value;
    (f) a `wl-copy` that exits 1 is followed by `xclip`;
    (g) each refusal is a `RuntimeError` whose message is exactly: with no tool on PATH, `nothing
    copied: no clipboard tool on PATH (pbcopy)` on `darwin` and `nothing copied: no clipboard tool on
    PATH (wl-copy or xclip)` elsewhere; a `pbcopy` that exits 1, `nothing copied: pbcopy exited 1`; one
    that raises `OSError`, `nothing copied: pbcopy: <the OSError>`; and both tools failing elsewhere,
    `nothing copied: wl-copy exited 1; xclip timed out after 5 s`;
    (h) through `main`, `--command`'s stdout is the command and a newline, `--copy`'s stderr is
    `copied: <command>`, and the two together exit 2 as mutually exclusive.
    No test reaches a real clipboard tool.
33. A row `| a \| b | c | OPERATOR |` is the pending step `a | b`, and a hand-run cell `` `docker ps \|
    grep x (the Operator, by hand)` `` gives the command `docker ps | grep x`.

`@produces: DeltaConsole/cycle.next_step`
`@produces: DeltaConsole/commands.cycle_next`

### 4.2 Role Sessions — `session` (`delta_console/roles.py`)

**`deltactl session <role>` — every Claude role invoked the same way (framework amendment #249).** `SESSION_PERSONAS = {"architect": "FRAMEWORK_ARCHITECT.md", "reviewer": "ADVERSARIAL_REVIEWER.md", "integration": "INTEGRATION_ENGINEER.md", "coding": "CLAUDE_CODING_AGENT.md"}`, the four built-in roles (the architect of a satellite, below, routes `architect` to a satellite; every other name is an open role, below); `persona_path(framework_root, role) -> Path` is a role's persona file, `<root>/blueprints/personas/<file>` (the architect of a satellite, below, adds a satellite's branch); `session_argv` and `available_roles` read every persona path through it, never one built for themselves. `session_argv(framework_root, role, model=None) -> list[str]` returns `["claude", "--append-system-prompt", <the text of persona_path(framework_root, role)>]` (the documented flag; it works interactively) (+ `["--model", model]` when given). `SESSION_PERSONAS` is the set of built-in roles, and a framework root may ship any subset of their personas: `available_roles(framework_root) -> list[str]` returns, sorted, the roles whose `persona_path` file exists, and a role whose persona is missing raises `FileNotFoundError` naming the role, its persona file and `Roles available here: <those roles, comma-separated, or none>` (exit `2` through the error boundary); `session --build <name>` and `session_cwd(framework_root, role, build) -> Path` decide where it runs. `TARGET_ROLES = frozenset({"integration"})` work inside a build: the cwd is `<framework root>/data/<build>`, and running without `--build` is a `ValueError` naming `--build <build>`. `PARENT_ROLES = frozenset({"architect", "reviewer"})` work from the parent: the cwd is the framework root, and their `--build` names the build whose stage they start (below). `coding` runs in either place: in `data/<build>` with `--build`, at the framework root without. A build with no directory under `data/` is a `FileNotFoundError`. `--project` is a checkout's path, taken only by the architect of a satellite and an open role (below): every other built-in role given it is refused by `refuse_project(role, project) -> None`, defined in `roles.py`, with a `ValueError` naming `the <role!r> role takes no --project`; `_cmd_session` calls it right after `session_satellite`, which returns None for such a role. For every role, a `--project` that names no directory from the cwd while `<root>/data/<it>` is a directory is a `ValueError` ending with DeltaConsoleCore §4.1's `did_you_mean_build` (an open role's near-built-in hint, below, after it), raised in `session_satellite`: after an open role's `OPEN_ROLE_FORM` check and before every other refusal, `refuse_project`'s and the open-role ladder's steps 2–4 included. Every refusal happens before any session starts. The persona text is the framework root's canonical copy (below, revised for a satellite's architect, and for `coding --build`). `_cmd_session` echoes the role, the persona file (not the text), the cwd and `shell guard off` or `shell guard on` to stderr, then runs it in that cwd with `env=session_env(role)` (interactive; returns claude's exit code). `session_env(role) -> dict` is `os.environ` without `SHELL_GUARD_VAR` (`"DELTA_SHELL_GUARD"`, DeltaConsoleCore §4.2), plus `SHELL_GUARD_VAR: "off"` for a `PARENT_ROLES` role: a factory tree's shell guard is off for the parent roles only, whatever the operator's shell exports. `coding --build <build>` appends the persona the Foreman appends to each of that build's coding invocations: `persona_path(framework_root, "coding", build=<build>)` is `<framework root>/data/<build>/blueprints/personas/CLAUDE_CODING_AGENT.md` (a satellite build's copy is its satellite's, a factory build's a byte copy of the root's), and `session_argv(..., build=<build>)` reads it; a build without that file raises `FileNotFoundError`: `the build's coding persona <path> does not exist: the coding agent of <build> runs the persona its build holds`, no session started, and the echo's persona file is that path. Without `--build`, `coding` runs the root's. The root `CLAUDE.md` names no role, so a session started without `deltactl session` has none. REQUIRED tests, by property (12 to 31, below, continue the numbering):
(1) the argv, with and without `--model`.
(2) a missing persona raises.
(3) a role the tree does not ship exits `2` naming the role, its persona file and the roles the tree
    does ship, and starts no session.
(4) the run uses the framework root as cwd.
(5) a role name that is not built in parses, and given to `main` without `--project` it exits `2`
    naming the built-in roles and `--project`, and starts no session.
(6) retired.
(7) a target role runs in `data/<project>` with the framework root's persona text, even when the
    build holds its own copy of that persona.
(8) retired.
(9) a target role without `--build`; `reviewer`, `integration` and `coding` given `--project` (a
    build's name, refused naming `did you mean --build <build>?`, and a checkout, refused naming
    `takes no --project`); and a missing build are each refused with no session started.
(10) `coding` runs in either place.
(11) with `DELTA_SHELL_GUARD=off` exported, each parent role's session environment has it `off` and
    the `integration` and `coding` sessions have no `DELTA_SHELL_GUARD`, every other variable passes
    through, and the stderr echo names the guard's state.

**Where it lives.** The role constants and helpers (`SESSION_PERSONAS`, `TARGET_ROLES`,
`PARENT_ROLES`, `PROJECT_PERSONA`, `persona_path`, `available_roles`, `session_argv`,
`session_cwd`, `session_env`, `session_satellite`, `session_banner`, `session_stage_prompt`,
`step_prompt`, `plan_review_prompt`, `review_prompt`, `review_brief`,
`satellite_plan_review_prompt`, `satellite_review_prompt`, `_report_path`) are defined in
`delta_console/roles.py`; `_cmd_session`, defined in `delta_console/commands/cycle.py` (§4.4),
uses them. `preconditions_path`, `missing_review_givens` and `missing_satellite_givens` are §4.1's,
defined in `delta_console/cycle.py`, as `uncommitted_records` and `uncommitted_givens` are:
`roles.py` imports them from there and NEVER defines its own.
DeltaConsoleCore's `session.py` keeps its three `.delta/session.json` functions only.

**The architect of a satellite.** `PROJECT_PERSONA =
"PROJECT_ARCHITECT.md"`; `SESSION_PERSONAS` has no satellite role, and `deltactl session console`
with no `--project` is refused as an open role without one (below). `session_satellite(framework_root, role, *, build=None, project=None) ->
Path | None` is None for every built-in role but `architect` (an open role: below), `reviewer`, `integration` and `coding` given `--project` included: `refuse_project` refuses that `--project` (above); for the architect, `--build` and `--project` together
are a `ValueError` naming `not both`; `--build <build>` gives `satellite_root` of the existing
build (None for a factory build); `--project <path>` gives `Path(project).expanduser().resolve()`,
a satellite root, never a build name; DeltaConsoleCore §4.1's resolver touches only `--build`, so
the `--project` reaches `_cmd_session` as given, and it is never edited here. `persona_path(framework_root, role, satellite=None, build=None)` is
`<satellite>/blueprints/personas/<project_persona(role)>` when `satellite` is given, with
`project_persona(role) -> str` = `f"PROJECT_{role.upper()}.md"` (the architect's
`PROJECT_ARCHITECT.md`), else the framework root's (above);
`session_argv(framework_root, role, model=None, satellite=None, build=None)` reads it, and with a satellite
whose persona is absent raises `FileNotFoundError`: `the satellite's persona <path> does not
exist. Roles this checkout offers: <offered_roles(satellite), comma-separated, or none>.`, with
an open role's near-built-in hint (below) appended, no session started. `offered_roles(checkout)
-> list[str]` is, sorted, each `<checkout>/blueprints/personas/PROJECT_*.md` whose lower-cased
middle matches `OPEN_ROLE_FORM` and whose `project_persona` is the file's name; `session_cwd(framework_root, role, build, satellite=None)` returns the satellite when
given. The architect's session keeps the parent role's `SHELL_GUARD_VAR=off`. With neither flag,
`architect` is the Framework Architect at the framework root (above). After every refusal and before
the session starts (it computes `session_satellite`, `session_cwd`, `session_argv` and
`session_stage_prompt` first, so a refused session prints none), `_cmd_session` prints `session_banner(role, cwd, satellite, *, flagged) ->
list[str]` to stderr, one line each, above the role's echo (above). It is empty for any role but
`architect`. Routed to a satellite, it is `Project Architect (satellite) — <cwd>`; otherwise
`Framework Architect (framework) — <cwd>`, followed, when neither `--build` nor `--project` was
given (`flagged` false), by `For a satellite's Project Architect: --project <satellite
checkout>, or --build <satellite build>`. `<cwd>` writes the user's home as `~` (`~/<rest>`,
or `~` alone), and any other path as it is. `architect --build <build>`
starts only when the next step's owner is the build's architect, `PROJECT_ARCHITECT` on a
satellite build and `ARCHITECT` otherwise (§4.1's owners) (else the refusal on another owner's step, below,
which names the Project Architect on a satellite build), with
`step_prompt(cycle)`. `reviewer --plan` and `reviewer --build` start on a satellite build too
(below), each with a prompt whose paths reach the satellite; the session still runs at the
framework root with the framework root's reviewer persona, so one reviewer's memory spans factory
and satellite reviews. `--ad-hoc` stays for review work that is no build's step. Since a satellite build's gates are never the Integration Engineer's,
`integration --build` on one is refused naming `deltactl session architect --build <build>` with
the build's name.

**The reviewer of a satellite's build reaches the satellite.** The session runs at the framework
root, and its brief, directives and report are in the satellite, outside it.
`reviewed_satellite(framework_root, role, *, plan=None, build=None) -> Path | None` (`roles.py`) is
`satellite_root(<root>/data/<build>)` for the `reviewer` given `--plan` or `--build`, and None for
every other session: another role, a bare or `--ad-hoc` reviewer, a factory build. When it is
`<satellite>`, `_cmd_session` passes it as `session_argv(…, reviewed=<satellite>)`, whose argv
begins `["claude", "--add-dir", "<satellite>", "--allowedTools",
"Edit(/<satellite>/.ai/reports/**)", "--append-system-prompt", …]`:
- `--add-dir` lets the session read the satellite without a prompt; an edit there still asks. The one
  allow rule pre-approves writes in the satellite's `.ai/reports/`, where the report goes, and
  nowhere else: the directives, the oracle and the ledger still ask. `Edit(…)` covers every tool that
  writes a file, and a rule's absolute path takes one more leading `/` (`Edit(//Users/…)`).
- Both options come BEFORE `--append-system-prompt`, NEVER after it: each takes every argument up to
  the next option, so one placed last would take the stage prompt as its own value.
- The stderr echo gains, after the shell guard, `; added <satellite> (writes its .ai/reports/)`.

- **A checkout's own role (an open role).** A role name not in `SESSION_PERSONAS` is an open role
  (`is_open_role(role) -> bool`): the `role` argument is any string, never an argparse `choices`
  list, and the console names no open role. It starts the checkout's own persona, by mechanism,
  never by name. `session_satellite` gives an open role its checkout through
  `_open_role_checkout(role, *, build, project) -> Path`, refusing in this order, before any persona
  path is built, each a `ValueError` unless stated (the `--project`-names-a-build refusal, above,
  comes after step 1 and before step 2):
  1. a name `OPEN_ROLE_FORM = re.compile(r"[a-z][a-z0-9_]*")` does not `fullmatch`: `<role!r> is
     not a role name: a role is [a-z][a-z0-9_]* (lower case, a letter first).`;
  2. `--build`: `the role <role!r> is a checkout's own role: it takes --project <checkout>, never
     --build`;
  3. no `--project`: `<role!r> is not a built-in role (<the built-in roles, sorted,
     comma-separated>); a checkout's own role needs --project <checkout>.`;
  4. a `--project` that is not a directory, `FileNotFoundError`: `no checkout at <resolved path> for
     the role <role!r>.`

  Otherwise the checkout is `Path(project).expanduser().resolve()`, and `main` leaves an open role's
  `--project` as given (§4.4). Refusals 1, 3 and 4, and an open role's missing-persona error, end with ` Did
  you mean the built-in role '<role>'?` when `difflib.get_close_matches(role, <the built-in roles,
  sorted>, n=1, cutoff=0.8)` finds one (`_near_builtin`), and with nothing otherwise. An open role
  gets the least privilege: it is never in `PARENT_ROLES`, so its environment never has
  `DELTA_SHELL_GUARD=off` (`session_env` removes the variable, whatever the operator exports); it
  has no stage prompt (`--plan` is refused as for any role but the reviewer, `--ad-hoc` starts it
  as it would without the flag); and it prints no banner. A built-in name is reserved: it never
  resolves to a checkout's `PROJECT_<ROLE>.md`, so a checkout's `PROJECT_REVIEWER.md` or
  `PROJECT_CODING.md` is never read.

**A session started for a build's stage.** `--plan <build>` and
`--build <build>` are mutually exclusive (argparse). `--ad-hoc` is its own flag: given with
`--plan`, or with `--build` to the `reviewer` or the `architect` (whose `--build` starts the build's
stage), it is a `ValueError` starting `--ad-hoc starts no stage`; with `--build` to `integration`
or `coding` (whose `--build` is where they run) it starts the role with no stage prompt.
`_cmd_session` appends `session_stage_prompt(framework_root, role, *, plan=None, build=None,
ad_hoc=False) -> str | None`, defined in `roles.py`, as the last argv element when it is
not None; every refusal raises before any session starts (exit 2):
- `--plan <build>`: checked in this order: the `reviewer` role only (`ValueError` naming `the
  'reviewer' role`); the build must exist (`FileNotFoundError`); refused when its plan stage is
  not done (`no plan yet (deltactl plan --directive <directive> ... --build <build>)`) and when the build has started (`Cycle.started`, true for a running,
  paused or short build as for a finished one, never the build stage's status), naming `deltactl
  session reviewer --build <build>`, a satellite build as a factory build; then, on a satellite build only, refused while
  `review_brief(satellite, build)` (`<satellite>/.ai/reports/REVIEW_BRIEF_<build>.md`) is absent:
  `the Mode 1 review of <build> has no brief yet: <brief> (the Project Architect's review brief)`, and
  while it is one of §4.1's `uncommitted_records` in the satellite: `the Mode 1 review of <build> reads
  its brief as committed: commit <brief>`.
  A factory build's prompt is `plan_review_prompt(build, path)`: `Mode 1 plan review of <build> (data/<build>):
  its synthesized milestones, before the build. Write the report to <path>.` A satellite build's
  is `satellite_plan_review_prompt(framework_root, satellite, build, path)`, by value: `Mode 1 plan
  review of <build> (<root>/data/<build>), a build of the satellite <satellite>: its synthesized
  milestones, before the build. Read the brief <brief> first. The directives are in
  <satellite>/.ai/_directives. Write the report to <path>.`, `<path>` being
  `_report_path(satellite, "AR_MODE1_PREREVIEW", build)` (a factory build's,
  `_report_path(root, "AR_MODE1_PREREVIEW", build)`). Each review prompt's `path` is computed by
  `session_stage_prompt` and passed in, never computed by the builder.
- `--build <build>` to `reviewer` or `architect` (an open role never reaches here, §4.2's
  refusal 2; the stage function, given one, raises a `ValueError` naming `the 'reviewer' role`); `<root>/data/<build>` must exist (`FileNotFoundError` naming
  the build). The `reviewer` starts the Mode-2 build review, refused until its givens exist
  (§4.1's `missing_review_givens`: the preconditions and each golden's anchors record; on a
  satellite build `missing_satellite_givens(build, satellite, planned_stems(project))`: the brief
  and each planned directive's anchors record in the satellite), each committed where it lives
  (§4.1's `uncommitted_givens`); any absent or uncommitted given raises
  `RuntimeError` listing every line, an uncommitted one's `<path> (not committed)`. On a satellite build the prompt is
  `satellite_review_prompt(framework_root, satellite, build, path)`, by value: `Mode 2 build review of
  <build> (<root>/data/<build>), a build of the satellite <satellite>. Read the brief <brief>
  first. The directives are in <satellite>/.ai/_directives, the anchor records in
  <satellite>/.ai/reports/anchors/<build>, and the gate reports are
  <satellite>/.ai/reports/GATE_<directive>_<build>.md. Write the report to <path>.`, `<path>`
  being `_report_path(satellite, "AR_MODE2_BUILDREVIEW", build)`, and the session runs at the
  framework root.
  With every given present, `review_prompt(framework_root, build, path)` is the prompt, by value:
  `Mode 2 build review of <build> (data/<build>): the preconditions are <preconditions_path(root,
  build)>, the anchor records are in <root>/.ai/reports/anchors/<build>. Write the report to
  <path>.`, `<path>` being `_report_path(root, "AR_MODE2_BUILDREVIEW", build)`, and the session runs at the framework root. The `architect` role starts only when the cycle's next step is the Framework
  Architect's (a satellite build's, the Project Architect's), or carries a `handback` (§4.1), which
  its prompt then gives as the action, else a refusal on another owner's step (below). Its prompt is `step_prompt(cycle)`,
  the whole string by value: `Build <build> (data/<build>), stage '<stage>'. Your step:
  <action>.`, with the next step's stage and action.
- `integration --build <build>` without `--ad-hoc` starts only when the cycle's next step is
  the Integration Engineer's (the gates stage), else a refusal on another owner's step, followed
  by the line `For other integration work, pass --ad-hoc.` Its prompt is `step_prompt(cycle)`.
  With `--ad-hoc` it starts with no stage prompt; `coding --build <build>` always does.
  `_cmd_session` passes `build=args.build` and `ad_hoc=args.ad_hoc`.
- **A refusal on another owner's step** (`architect --build` on a factory or a satellite build,
  `integration --build`) is a `RuntimeError` whose message is the line `the next step on <build>
  is not the <role's owner>'s:` (`Framework Architect`, `Project Architect` or `Integration
  Engineer`), then the last two lines of `render(cycle)`, each indented two spaces: `Next —
  <owner>: <action>` and the command. It names the next step's owner, action and command,
  never the owner and command alone.
- Neither: a `reviewer` without `--ad-hoc` whose session project (`load_session()`) is a build
  under `<root>/data/` whose next step is the Adversarial Reviewer's is refused, naming that
  step's command and `--ad-hoc`. Otherwise the session starts with no stage prompt.
- `_report_path(root, prefix, build)`: `<root>/.ai/reports/<prefix>_<build>.md`, or,
  when it exists, the first free `<prefix>_<build>_r<n>.md` (n ≥ 2), `<root>` the framework root
  for a factory build and the satellite for a satellite build. Every review prompt names it, so a
  review never overwrites a report.

REQUIRED tests for a build's stage, the architect of a satellite and the banner, continuing the
list above, each specified by the property it asserts (names are not prescribed), on a synthetic
framework root and build with real git:
12. `reviewer --plan` is refused on a missing build, on a build with no plan, for another role,
    and once the build has started (naming `--build`), a finished build and one started but short
    (milestone 1 of 2 done) each a case of its own; it starts on a plan with a prompt naming
    `AR_MODE1_PREREVIEW_<build>.md`, and, when that report and an `_r2` exist, `_r3`.
13. `architect --build` is refused while the next step is another owner's (naming that owner, its
    action and its command) and starts on the PA's step with `step_prompt`'s prompt (property 21).
14. A bare `reviewer` is refused while its session build has a review due, naming the command and
    `--ad-hoc`; `--ad-hoc` starts it with no stage prompt, and so does a bare reviewer once no
    review is due.
15. `--plan` with `--build` exits at parse; `--ad-hoc` with `--plan`, and with `--build` to the
    `reviewer` and to the `architect`, exits `2` naming `--ad-hoc starts no stage`; `integration
    --build <build> --ad-hoc` and `coding --build <build> --ad-hoc` run in the build with argv
    exactly `--append-system-prompt <persona text>`. No refusal starts a session.
16. `integration --build <build>`, given to `main`, is refused before the gates stage (exit 2),
    naming the next step's owner, action and command and `--ad-hoc`, and starts no session (no
    `claude` run); `--ad-hoc` starts it with no stage prompt; on the gates step it starts with
    `step_prompt`'s prompt, stage `gates` and the §7.2 gate span (property 21).
17. On a satellite build, each a case of its own, no session started by a refusal:
    (a) `architect --build <build>` is refused on another owner's step, naming the Project
    Architect and the next step's owner, action and command, and starts on its own with the stage
    prompt, the satellite's `PROJECT_ARCHITECT.md` text appended and cwd the recorded root;
    (b) `integration --build` is refused naming `deltactl session architect --build <build>` with
    the build's own name;
    (c) `reviewer --build`, with the brief and the satellite's anchors record absent, is refused
    listing both lines, the brief's `<satellite>/.ai/reports/REVIEW_BRIEF_<build>.md (the Project
    Architect's review brief)` and the record's, by value, `anchors for <stem> (deltactl eval anchors
    --directive <stem> --build <build> --directives-dir <satellite>/.ai/_directives)`, and no line
    for a planned directive with no golden; with both present, `deltactl next` names it, and
    it starts at the framework root with the framework root's reviewer persona and
    `satellite_review_prompt`'s prompt last, by value, naming the `_r2` report when the satellite
    holds the first;
    (d) `reviewer --plan` on a planned build is refused while the brief is absent, naming its path;
    with the brief it starts at the framework root with the reviewer persona and
    `satellite_plan_review_prompt`'s prompt last, by value, naming the satellite's `_r2` report
    when the satellite holds the first, whatever the framework root holds;
    (e) `reviewer --plan` on a satellite build with no plan yet is refused naming `no plan`, and on
    one that has started, naming `deltactl session reviewer --build <build>`;
    (f) with a report whose only pending row is hand-run, `architect --build <build>` starts with
    the stage prompt, stage `gates`, its action §4.1's recording text, by value `record the
    Operator's results in <report> (step(s) <row>): ask the Operator for each, and keep the row of one
    not done OPERATOR, with why in its evidence`; with a scripted pending row beside it, not yet run,
    it is refused naming the Operator.
18. The architect between builds, each a case of its own, every refusal starting no session:
    (a) a bare `architect` runs the framework root's persona at the framework root;
    (b) `architect --project <satellite root>` as an absolute path and (c) as `~/<…>` under a
    `HOME` holding the root, each given to `main`, runs that root's `PROJECT_ARCHITECT.md` in it,
    Core's resolver leaving the `--project` as given;
    (d) `--project` naming a build's path under `data/` (a directory without the persona) is
    refused naming `PROJECT_ARCHITECT.md`, and `--project <build>` (a build's name, no directory
    from the cwd) is refused naming `did you mean --build <build>?`;
    (e) `--project` with `--build` is refused naming `not both`;
    (f) `console` is not a role: `deltactl session console`, given to `main` with no `--project`,
    exits `2` naming `'console' is not a built-in role` and the built-in roles, no session
    started.
19. `--build`, each a case of its own:
    (a) a `reviewer --build` review with no givens exits `2` naming `PRECONDITIONS_<build>.md` and
    each directive's `deltactl eval anchors` command, and starts no session;
    (b) with the preconditions present but a record absent it is still refused, no session started;
    (c) with both present it starts at the framework root with the persona and `review_prompt`'s
    prompt last, by value, naming `<root>/.ai/reports/PRECONDITIONS_<build>.md`;
    (d) `--build` on an open role, and (e) on a build with no
    directory, each exit `2` with no session started.
20. `architect` names its architect before it starts, with `HOME` set. Bare: `Framework Architect
    (framework) — ~/<root>` for a root under `HOME`, then the hint line. `--project <satellite
    root>`, and `--build` of a satellite build on its step: `Project Architect (satellite) —
    ~/<satellite>`, and no hint. `--build` of a factory build on the architect's step: the
    framework line with a root outside `HOME` written as it is, and no hint. Another role
    (`reviewer --ad-hoc`): no architect line and no hint. A refused `architect --build` (another
    owner's step) prints no architect line.
21. `step_prompt`'s prompt is the whole string, by value: on a build `b` it is exactly `Build b
    (data/b), stage '<stage>'. Your step: <action>.`, the next step's stage and action, as the
    session's last argv element, each a case of its own: (a) `architect --build` on a factory
    build's Framework Architect step; (b) `architect --build` on a satellite build's gates step;
    (c) `integration --build` on a factory build's gates step.
22. Each refusal of 16, 17 (a)–(e), 18 (d)–(f) and 19 (a)–(b) is given to `main`, and none
    starts a session: a `claude` stub that records its runs was never run.

REQUIRED tests for an open role, continuing the list, on a synthetic framework root and a
checkout holding `PROJECT_<ROLE>.md` files written by value, each refusal given to `main` with no
session started:
23. A role name outside `OPEN_ROLE_FORM` (one holding `..`, `/`, `-`, `.`, an upper-case letter or a
    leading digit), with `--project <checkout>`, exits `2` naming `is not a role name` and the form,
    and no persona path is built.
24. For each of `reviewer`, `integration` and `coding`, with a checkout holding a
    `PROJECT_<ROLE>.md` of that name: `session_satellite` with `project=<checkout>` is None,
    `<role> --project <checkout>` starts no session, and the role started in its own place runs
    the framework root's persona, never the checkout's.
25. Given a checkout, `persona_path` of an open role is the checkout's `PROJECT_<ROLE>.md` and of
    `architect` its `PROJECT_ARCHITECT.md`. With `DELTA_SHELL_GUARD=off` exported, `<open role>
    --project <checkout>`, as an absolute path and as `~/<…>`, runs in the checkout with argv
    exactly `--append-system-prompt <its text>`, its environment has no `DELTA_SHELL_GUARD`, every
    other variable passes through, and stderr names `shell guard on` and no architect; with
    `--build` it exits `2` naming `never --build`, with `--plan` `the 'reviewer' role`, and with
    `--ad-hoc` it starts with no stage prompt.
26. A missing open-role persona names its path and `Roles this checkout offers: <roles>.` (a
    `PROJECT_*.md` outside the form not among them; `none` for a checkout with no personas), with no
    hint when no built-in role is near. A name near a built-in role (`integation`) names `Did you
    mean the built-in role 'integration'?` in each of four cases: with no `--project`, with a
    `--project` naming a build (after `did you mean --build <build>?`), with a `--project` that is
    no directory, and with a checkout that does not offer it. A built-in role is never hinted at
    itself: `architect --project <a checkout with no personas>` exits `2`, its error ends exactly
    `Roles this checkout offers: none.`, and it holds no `Did you mean`.
27. The role constants, by value: `SESSION_PERSONAS` has exactly four keys, its `architect`
    `FRAMEWORK_ARCHITECT.md`, its `reviewer` `ADVERSARIAL_REVIEWER.md`, its `integration`
    `INTEGRATION_ENGINEER.md` and its `coding` `CLAUDE_CODING_AGENT.md`; `PROJECT_PERSONA` is
    `PROJECT_ARCHITECT.md`; `TARGET_ROLES` is `{"integration"}`; and `PARENT_ROLES` is
    `{"architect", "reviewer"}`.
28. `reviewer --plan <build>` on a factory build with no plan yet exits `2` with no session
    started, its stderr holding, by value,
    `no plan yet (deltactl plan --directive <directive> ... --build <build>)`.
29. The refusal order of `session_satellite` and `refuse_project`, each lettered item a case of
    its own, given to `main`, no session started: (a) a role name outside `OPEN_ROLE_FORM`
    (`Bad`) with a `--project` naming a build (no directory from the cwd, `<root>/data/<it>` a
    directory) exits `2` naming `is not a role name` and never `did you mean --build`; (b) an
    open role in the form with `--build <b>` and a `--project` naming a build exits `2` naming
    `did you mean --build <build>?` and never `never --build`; (c) `reviewer --project` naming
    a build exits `2` naming `did you mean --build <build>?` and never `takes no --project`.
30. **`coding --build` runs the build's persona,** each lettered item a case of its own, on a
    satellite build whose `blueprints/personas/CLAUDE_CODING_AGENT.md` is written by value and
    differs from the framework root's: (a) `coding --build <b>` runs in the build with argv exactly
    `--append-system-prompt <the build's text>`, and the stderr echo reads `session coding: persona
    <the build's file>;`; (b) with the build's file absent it exits `2` naming `the build's coding
    persona <that path> does not exist`, no session started; (c) bare `coding` runs the root's
    text, and the echo names the root's file.
31. The reviewer's reach, each a case of its own: (a) on a satellite build, `reviewer --build`, and
    `reviewer --plan` with `--model <m>`, each run the whole argv by value: `--add-dir <satellite>
    --allowedTools Edit(/<satellite>/.ai/reports/**)`, then `--append-system-prompt <text>`, then
    `--model <m>` when given, the stage prompt last; the cwd is the framework root, and the echo ends
    `; added <satellite> (writes its .ai/reports/)`; (b) beside that satellite, `reviewer --ad-hoc`,
    `architect --project <satellite>` and `coding` each start with `--append-system-prompt` first
    and no `added` in the echo; (c) a factory build's `reviewer --plan` adds nothing.
32. `reviewer --build` on a factory build with its givens names `<root>/.ai/reports/
    AR_MODE2_BUILDREVIEW_<build>.md` as the report to write, and, once that file exists,
    `AR_MODE2_BUILDREVIEW_<build>_r2.md` beside it.
33. An uncommitted given refuses the reviewer, each a case of its own, exit `2`, no session started:
    (a) `reviewer --build` on a factory build whose committed preconditions were then edited, its
    stderr by value `error: the Mode 2 review of <build> lacks its givens:`, then the one line
    `  <the preconditions path> (not committed)`; (b) the same on a satellite build for its anchors
    record; (c) `reviewer --plan` on a satellite build whose brief is uncommitted, naming, by value,
    `the Mode 1 review of <build> reads its brief as committed: commit <brief>`, and starting once it
    is committed.
34. A factory build whose gate report reads `FAIL`, committed (§4.1 31): `integration --build` is
    refused, its stderr holding `Framework Architect: fix the defect recorded in <report>`, and
    `architect --build` starts with a prompt beginning `Build <build> (data/<build>), stage 'gates'.
    Your step: fix the defect` and naming the report; after a commit that changes the build's code,
    `architect --build` is refused, its stderr holding `Integration Engineer: resume the §7.2 gate span
    after the fix`.

`@produces: DeltaConsole/commands.cycle_session_stage`

### 4.3 Retrospective Harvest — `harvest` (`delta_console/harvest.py`)

A coding agent declares each inference it made in a spec's silence in the build's
`.ai/RETROSPECTIVE.md`; each declaration proposes an amendment to the parent's directives. `deltactl
harvest` reads that file at $0 and writes the proposals into the framework root (a satellite
build's into its satellite): a report per build, and rows in a running backlog. It writes nothing
in the build.

- **Entries and sections.** `_MILESTONE_RE` (`^## Milestone (\d+) - (.+?)\s*$`) opens an entry;
  `_SECTION_RE` (`^### (.+?)\s*$`) opens a section, named without a trailing parenthetical
  (`_section_name`: `Assumptions & Spec Gaps (REQUIRED)` is `Assumptions & Spec Gaps`). Lines
  before the first entry are skipped. Any other `## ` heading (`## Notes`) closes the entry: the
  lines after it, sections and labels included, belong to no milestone and are skipped until the
  next `## Milestone` header.
- **Kinds.** `KIND_DECLARATION = "declaration"`: under `Assumptions & Spec Gaps`, bullets
  `- **<label>:** <value>` for the five labels `What I did`, `What the spec said`, `What I
  inferred`, `Why I inferred it` and `Suggested spec tightening`; the colon is inside the bold.
  `What I did` opens a new declaration, and so does another label when no declaration is open; an
  indented non-blank line continues the last label, joined to it by one space, and a non-blank
  line that is neither a label nor indented ends the label, so an indented line after it continues
  nothing (a blank line ends nothing); a label repeated
  inside one declaration (two `What I inferred` bullets before the next `What I did`) is joined to
  its earlier value by one space, neither value dropped.
  The label pattern is exactly
  `_LABEL_RE = re.compile(r"^-\s+\*\*(What I did|What the spec said|What I inferred|Why I inferred it|Suggested spec tightening):\*\*\s*(.*)$")`.
  `KIND_FUTURE = "future"`: under `Future Improvements`, each `- ` bullet that is not a label
  bullet, continued by indented lines, each joined by one space; the bullet pattern is exactly
  `_BULLET_RE = re.compile(r"^-\s+(?!\*\*(?:What I did|What the spec said|What I inferred|Why I inferred it|Suggested spec tightening):\*\*)(.*)$")`. A line `_LABEL_RE` matches is never a bullet:
  `_LABEL_RE` is checked first, because the bullet pattern alone admits a label line with more than
  one space after its dash (`-   **What I did:** x`). `KIND_REVIEW = "review"`: under `Operator Review
  Requested`, the section's non-blank lines joined by one space into one item. An item with no field and no text
  is dropped.
- `@dataclass Declaration(build, milestone, title, kind, fields=field(default_factory=dict),
  text="")` with `summary` (`What I did` for a declaration, `""` when another label opened it and it has
  none: `fields.get("What I did", "")`, never a `KeyError`; else the text), `proposal` (`Suggested
  spec tightening`, else empty), `parent_refs` (distinct, first-seen, over the fields and the text:
  a backticked `<path>.py` with an optional `:<line>` or `::<symbol>`, held without its backticks,
  or a section citation `SD-0<n>[ab] §<n.n>`, both `_PARENT_REF_RE`) and `key` (build, milestone, kind and the summary
  key `append_backlog` defines below, of the cell as written: never of the raw summary). The
  pattern, exactly:
  `` _PARENT_REF_RE = re.compile(r"`([A-Za-z0-9_./-]+\.py(?::\d+|::[A-Za-z_][A-Za-z0-9_.]*)?)`" r"|(SD-0\d[ab]?\s*§\s*[\d.]+[\d])") ``.
  A backticked command line (`` `python modules/x/init.py` ``) is not a parent ref: no space
  inside the path.
- `harvest_retrospective(text, build) -> list[Declaration]`.
- `render_report(items, build, source) -> str`: `# Declarations harvested — <build>`, a line
  ``Source: `<source>`. Declarations <n> · Future Improvements <n> · Operator Review Requested
  <n>.`` that also says rows naming a parent symbol are findings already written, then
  `| M | kind | what | proposal | parent refs |` with one row per item, by milestone, then kind in
  the order `declaration`, `future`, `review`.
  Cells are whitespace-collapsed, `|` escaped, and then cut with `…` at 160, 200 and 80 characters
  (`_cell`): a cut cell is the first `limit - 1` characters of the escaped text plus `…`, exactly
  `limit` long.
- `append_backlog(path, items) -> int`: when the file is absent, creates it with its header
  (`# Declaration backlog — …`; the six disposition labels, each by its literal form:
  `amended <commit or #N>`, `declined: interior — <why>`, `declined: stated — <where>`,
  `declined: moot — <commit>`, `deferred: leaf — <defect>`, `deferred: decision — <what>`, set
  by the architect of the directives a build was planned from, a header that names no role by its
  name: never `Framework Architect`, `Project Architect` or `Integration Engineer`;
  `| build | M | kind | what | proposal | parent refs | disposition |`). Appends one row per item
  with disposition `open`, in the report's order, unless the file already holds a row with the same
  build, milestone, kind and summary key, or an earlier item of the same harvest has that key,
  and returns the number added. The summary key is one function of the summary cell as written,
  `_summary_key(cell)`: `\|` unescaped to `|`, whitespace collapsed, then the first 80 characters.
  An item's is `_summary_key(_cell(summary, 160))`, never a prefix of the escaped cell or of the
  raw summary, so the key holds wherever the escape and the cut fall. A held row is read back
  split on its unescaped `|` only, so a cell's escaped `\|` stays inside the cell, and keyed by
  `_summary_key` of its summary cell. A second harvest adds no row, whatever the summary holds: a
  `|`, or 200 of them.
- CLI: `harvest [--build B] [--retrospective PATH] [--out PATH] [--backlog PATH] [--no-backlog]`
  with `--framework-root`. The source is `--retrospective` (its build `--build`, else the name of
  the directory above the resolved file's `.ai`: `Path(retrospective).resolve().parent.parent.name`,
  so a relative path names its build, never `""`), else `<root>/data/<build>/.ai/RETROSPECTIVE.md`. Neither
  flag raises `ValueError("harvest needs --build or --retrospective")`; `--build` is
  `add_build_flag(p_harvest)`, and the retired short `-p` is declared hidden
  (`dest="retired_project"`, `help=argparse.SUPPRESS`), so it is refused as `--project` is; a missing file raises
  `FileNotFoundError` (`no retrospective at <path>`). The records root is
  `build_records.satellite_root(<root>/data/<build>)` for a satellite build (DeltaConsoleCore §4.2.1;
  its records live in its satellite), else `<root>`. The report goes to `--out`, else
  `<records root>/.ai/reports/DECLARATIONS_<build>.md`; unless `--no-backlog`, the backlog to
  `--backlog`, else `<records root>/.ai/DECLARATION_BACKLOG.md`. It prints, literally, `harvested <n> item(s) from <source>: <d> declaration(s), <f>
  future-improvement(s), <r> operator-review request(s); <p> name a parent symbol` (`<source>` the
  retrospective's resolved path), the count of
  each kind and of items naming a parent symbol (a gate step may read it), then `report: <path>` and
  `backlog: <path> (+<n> new row(s))`, and exits 0.

REQUIRED tests, each specified by the property it asserts (names are not prescribed):
1. A declaration gathers all five labels, an indented continuation folded into its label, and `What
   I did` opens the next one; a label repeated inside one declaration holds both values, the
   earlier first, joined by one space. With `What I did`, a blank line, an indented line, a prose
   line `Some prose between bullets.`, a second indented line and a `What I inferred` bullet,
   `What I did` holds its value and the first indented line alone, and the second indented line is
   in no field.
2. Parent references come from backticked `.py` sites and `SD-0<n> §` citations; a declaration that
   names none has none; a backticked command line ending in a `.py` path is none, and a dotted
   `::C.m` symbol is kept whole.
3. Future-improvement bullets and the review paragraph are their own kinds, per milestone; under
   `Future Improvements`, the label line `-   **What I did:** not a bullet` (three spaces after its
   dash) is no item.
   A `## ` heading that is not a milestone header closes the entry: a `Future Improvements` bullet
   and a declaration under it are harvested for no milestone, and the next `## Milestone`
   reopens.
4. The report counts each kind and has one row per item.
5. The backlog is created with its header, which names each of the six labels and no role, holds
   `` `deltactl harvest` appends a row ``, by value, and
   every row `open`; harvesting the same build again
   adds no row, an item whose summary holds `|` included, and another build's rows are added; two
   items of one harvest with the same key add one row.
   Harvesting again adds no row for a summary of 200 `|`, whose escaped cut falls inside the
   first 80 unescaped characters, nor for one of `a | b | c ` repeated 30 times.
6. `harvest --build` writes the report and the backlog under the framework root and prints the
   counts in the status line's literal form; `--no-backlog` writes no backlog; with neither `--build` nor `--retrospective` it exits
   2 naming both; `--project <b>` and `-p <b>` each exit 2 naming `did you mean --build <b>?`
   and write nothing; `--retrospective .ai/RETROSPECTIVE.md`, run from inside the build, writes
   `DECLARATIONS_<that build>.md`.
7. On a satellite build, `harvest --build` writes the report and the backlog under the satellite
   and nothing under the framework root; an explicit `--out` still wins.
8. The key unescapes before it cuts: `_summary_key(_cell("|" * 200, 160))` is that cell with `\|`
   unescaped and then cut to 80 characters, 79 `|` and a `\`, never 40 `|`; a held row written by
   hand, not through `append_backlog`, with that summary cell keeps a rerun from adding the item.

`@produces: DeltaConsole/harvest.harvest_retrospective`
`@produces: DeltaConsole/harvest.append_backlog`
`@produces: DeltaConsole/commands.cycle_harvest`

### 4.4 The Command Module (`delta_console/commands/cycle.py`)

DeltaConsoleCore §4.1's registry imports every module of `delta_console.commands` and calls its
`register(registry)`. This directive's first is `delta_console/commands/cycle.py`, and it holds
every subparser and handler of `next`, `session` and `harvest` (the second, for `eval anchors`, is
§4.7's). Nothing of this directive is defined in Core's
`cli.py`, and nothing in `cli.py` names this module.

- `register(registry) -> None` adds the three top-level commands with `registry.command(name, *,
  help, handler)`: `next` (handler `_cmd_next`), `session` (`_cmd_session`) and `harvest`
  (`_cmd_harvest`). It declares each command's own arguments on the parser that `command` returns,
  and adds no `--framework-root` of its own, since the registry gives every leaf that flag. It
  creates no group. It then assigns `workflows.NEXT_REPORT = cycle.next_report` on Core's
  `workflows` module object (§4.1).
- `_cmd_next(args) -> int`, `_cmd_session(args) -> int` and `_cmd_harvest(args) -> int` are defined
  here. Each acts on a root through `resolve_framework_root(args.framework_root)` (DeltaConsoleCore
  §4.1) and hands the resolved `Path` on.
- **The flags.** `next` and `harvest` take their build through DeltaConsoleCore §4.1's
  `add_build_flag`, so Core's `main` refuses their retired `--project` and resolves `args.build`
  once, before dispatch. `session` declares its own `--build` (in the argparse group with `--plan`)
  and its own `--project`, a checkout path that Core's resolver never touches, so it reaches
  `_cmd_session` as written, `~` included; `session`'s `--build` is resolved as every `--build` is.
- **Built across three milestones.** M3 creates the module, with `register` adding `next` and
  setting the hook. M4 adds `session`, and M5 adds `harvest`. Each milestone adds its own command and
  leaves the lines of the others unchanged.

REQUIRED tests, by property (names are not prescribed):
1. `parse_arguments(["next"])`, which runs Core's discovery, gives `args._handler` this module's
   `_cmd_next`, and once parsed, `workflows.NEXT_REPORT is cycle.next_report`.
2. Given to `main` with `_cmd_session` replaced by a recorder, `session architect --project ~/sat`
   reaches it with `args.project` equal to `"~/sat"` as written, with no `data/` refusal;
   `session integration --build data/<b>`, from the framework root as cwd, reaches it as `<b>`
   (`args.build`); and `session integration --build ~/sat` exits `2` naming `directly under
   <root>/data` (DeltaConsoleCore §4.1's path refusal).
3. `register` on a fresh DeltaConsoleCore `CommandRegistry` adds exactly the top-level commands
   `next`, `session` and `harvest`, each with `--framework-root`, and no group (read through `registry.names()` and `registry.group(<name>).names()`, DeltaConsoleCore §4.1). `harvest` dispatches
   this module's `_cmd_harvest`. `delta_console.cli` has none of the attributes `_cmd_next`,
   `_cmd_session` and `_cmd_harvest`.

### 4.5 Prescription Carry — `eval anchors` (`delta_console/anchors.py`)

Grades whether each tagged prescription of a directive reached the milestone that should receive
it, before a build is run. The unit is the **value** the prescription requires the code to contain
(a signature, a message, a symbol), never its tag: a tag rides its whole section, so tag carry
cannot tell a kept prescription from a lost one. Free and deterministic over an existing milestones
directory, and never billable: it synthesizes nothing.

**Harvest (pure).** `anchors.py` defines its own `_MIN_UNIT_LEN = 4`, `_MIN_PROSE_UNIT_LEN = 12` and
`_normalize(text)` (`re.sub(r"\s+", " ", text).strip()`); it imports no `delta_console` module,
`promotion.py`'s units included. `harvest_anchors(line) -> list[str]` cuts the line at its first
annotation (`_ANNOTATION_CUT = re.compile(r"@(?:produces|incident)\b")`), then, per backticked span
(`` re.findall(r"`([^`]+)`", body) ``: a span holds at least one character, so the inner backticks of a
double-backtick span never pair as an empty span and the text between them is a span of its own) with any `f`/`r`/`b` string prefix
stripped (`_FSTRING_PREFIX = re.compile(r"\b([frbFRB]{1,2})(?=[\"'])")`: one or two prefix letters
directly before a quote, so an identifier's leading letters are never stripped and `build_report`
stays `build_report`), takes (a) the static fragments of each quoted string
(`_QUOTED = re.compile(r"\"([^\"]*)\"|'([^']*)'")`: a string may be empty, so an empty literal `""`
is a string of its own and never pairs its closing quote with the next string's opening one), split at its
`{...}` interpolations (`_INTERPOLATION = re.compile(r"\{[^{}]*\}")`) and kept when at least `_MIN_PROSE_UNIT_LEN` long once
normalized (an interpolation body is never a prose fragment), and (b) the code symbols of the
interpolation bodies and of the span with its quoted strings removed: each maximal run of
identifier characters and dots (`_IDENT_CANDIDATE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")`), its
outer dots stripped, kept when it is at least `_MIN_UNIT_LEN` long and is dotted, holds a `_`
anywhere (a leading one included: `_HERE`), or has a capital after its first character
(`_CODE_SYMBOL`, matched in full: `re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+"
r"|[A-Za-z0-9]*_[A-Za-z0-9_]*" r"|[A-Za-z][A-Za-z0-9]*[A-Z][A-Za-z0-9]*")`, three adjacent
literals). A name after a `.` that follows a call or a bracket is a run of
its own: `type(raw).__name__` yields `__name__`, and `Path(x).write_text(c)` yields `write_text`. So an ALL-CAPS identifier (`WORKDIR`) is a
unit, and a bare English word, capitalized (`Amendment`) or not, never is. Distinct, first-seen
order. `collect_prescriptions(contract_text) -> list[Prescription]` takes every line holding a tag
(`` _TAG_RE = re.compile(r"@" r"produces:\s*([A-Za-z][^\s`]*)") ``, one pattern written as two
adjacent literals: the tag is the name after the produces annotation and must start with a letter,
so a regex literal a contract quotes mints none; an `@incident:` annotation is never a tag), its
section (the last heading `^#+\s+(\d[\d.]*)`, its trailing dot dropped: `4.7`) and the line's anchors; a line with none of its own
takes those of the lines directly above it, up to a blank line, a heading or another tagged line
(`_preceding_block`), each line harvested on its own, so an annotation cuts only its own line. Each tag on a line is a
prescription of its own, holding that line's anchors.
`@produces: DeltaConsole/anchors.harvest_anchors` `@produces: DeltaConsole/anchors.collect_prescriptions`

**Routing.** `parse_coverage_map(golden_text) -> CoverageMap(globals, per_milestone, offset,
titles)` reads the golden with its code masked, as the planning engine reads it: `_mask_code(text)
-> str`, defined in `anchors.py` (never imported: the rule is DeltaConsoleCore §4.9's `mask_code`,
by value), replaces each fenced block (a line matching `^\s*`{3,}` toggles the fence, an unclosed
one runs to the end) and each inline span matching `(`+)([^`]*)\1`, its backticks paired within one
line (the pattern runs on each line alone, never over the whole text), with spaces, every length,
offset and newline kept. The globals, the plan entries and their coverage are read from the masked
text; a title is cut from its line as written. It reads the globals from the FIRST `**Global sections:**` line
(`_GLOBAL_SECTIONS = re.compile(r"\*\*Global sections:\*\*\s*(.+)")`, its first match: a later line
that mentions the label never replaces them) and each plan entry (`_PLAN_ENTRY`,
`^\s*\d+\.\s+\*\*M(\d+)\b(.*)$`) with its `Covers Contract` sections: every `§` reference
(`_SECTION_REF = re.compile(r"§\s*([\d.]+)")`) in the entry's coverage text up to its closing
parenthesis (`_COVERS = re.compile(r"Covers Contract\s+([^)]*)")`), whatever words stand between
them, so `(Covers Contract §4.5; revises §4.3's …)` covers §4.5 and §4.3. An entry is its own line:
its coverage is read from that line alone (a clause wrapped onto the next line loses the sections
there, so a golden keeps each `Covers Contract` clause on its entry line), and its title
(`titles[ordinal]`) is the line's text after `M<n>` up to `(Covers`, of which only its
`_title_tokens` are read. `_expand_ranges(covers_text: str) -> list[str]` returns the coverage
text's sections in order (`_expand_ranges("§2 + §4.1-4.4")` is `["2", "4.1", "4.2", "4.3",
"4.4"]`), expanding a range whose endpoints share a parent (`§4.7.1-4.7.3` gives all three) and keeps only the endpoints
of any other. A range is `_SECTION_RANGE = re.compile(r"§\s*(\d[\d.]*)\s*[-–—]\s*§?\s*(\d[\d.]*)")`:
its endpoints joined by a hyphen, an en dash or an em dash, the far one with or without its `§`. `ValueError` when the golden has no plan entry. `CoverageMap.route(section)` returns
every file for a section a global covers as `_covers` reads it (the global itself, an ancestor or a
descendant of it; the globals are kept as bare numbers, `7.1`, without the `§`), else each file covering the section, an ancestor or a descendant
of it (`_covers`). Covering is by whole components, never a string prefix: `_covers(held, wanted)`
is `held == wanted or held.startswith(wanted + ".") or wanted.startswith(held + ".")`, False when
either is empty, so `4.1` covers `4.1.2` and `4` but never `4.10`. `resolve_offset(cmap, milestones) -> int` infers golden ordinal minus file
number from content (`offset = ordinal - file`, so ordinal `o` routes to file `o - offset`, never
`o + offset`; `CoverageMap.offset` and `AnchorReport.offset` hold this value, and a section routed
to a file number `milestones` lacks routes nowhere): candidates `0` and every offset that lands the golden's first ordinal on a
file (`min(ordinals) - n` for each file `n`), so a directive planned after another (its ordinals
from 1, its files from a later number) aligns to its own files; each is scored by
the plan-entry titles with at least one of their `_title_tokens` (backticked spans of at least
`_MIN_UNIT_LEN`, then words of five or more characters) a substring of the file the offset picks,
case as written, then by how many of those tokens appear in it, summed over the titles, then by how many ordinals it routes, and a tie on all three goes to the greater offset (`max` over
`(titles, tokens, routable, offset)`). `ValueError`
(`cannot align golden ordinals …`) when the best routes no file, or its matched titles are fewer
than `max(1, routable // 2)` (half its routable titles, rounded down: nine align at four) while any
title has tokens.
`@produces: DeltaConsole/anchors.parse_coverage_map` `@produces: DeltaConsole/anchors.resolve_offset`

**Scoring.** `build_report(*, stem, contract_text, golden_text, milestones) -> AnchorReport`, with
`milestones` a `dict[int, str]` of file number to text. An anchor is distinctive when it sits on at
most `_MAX_SHARING = 1` tagged line of the directive, counted by line number, never by prescription
(two tags on one line are one line), and only distinctive anchors score; one is
found when its normalized text is a substring of a normalized routed milestone. An anchor is an
`Anchor(text: str, found: bool = False, distinctive: bool = True)`: `build_report` sets each one's
`distinctive` and `found`, which the properties below, the record's `missing` (the scoring anchors'
`text` not found) and the command's table read, so no other field holds them. `Prescription(tag,
section, lineno, anchors: list[Anchor], milestones, topic_present)`, its `milestones` the routed file numbers
present in `milestones` (none: `UNROUTED`), with `scoring_anchors`, `carry` (found over
distinctive; `None` with none distinctive) and `verdict`, the first of these that holds, in this
order: `PROSE` without anchors, then `SHARED` without a distinctive one, then `UNROUTED` without a
routed file (so a tag with no literal, or none of its own, in a section no milestone covers is
`PROSE` or `SHARED`, never a finding), then `CARRIED` when all are found, `PARTIAL` when
some are, or none are while `topic_present` (`_topic_matches`: the tag's leaf is everything after
its last `/`, split on `.`, `_` and `-`, a CamelCase word kept whole; every word of it of at least
`_MIN_UNIT_LEN` appears case-insensitively in one routed milestone, all in the same one, so a common
last segment never carries the match alone; a leaf with no such word matches nothing), else `DARK`. `AnchorReport(stem, prescriptions, milestone_count, offset,
weak_threshold=_WEAK_CARRY)` with `_WEAK_CARRY = 0.5`, `scored` (routed, with a
carry), `mean_carry`, `weak` (scored at or below the threshold, sorted by carry then line) and
`has_findings` (any weak or unrouted). `VERDICTS = ("CARRIED", "PARTIAL", "DARK", "SHARED",
"PROSE", "UNROUTED")`. `load_and_report(*, directives_dir, stem, milestones_dir)`, which takes no
threshold and takes each directory as a `str` or a `Path`, reads
`<stem>.contract.md`, `<stem>.golden.md` and every `MILESTONE_<n>.md`; `FileNotFoundError` for a
missing sidecar (`missing sidecar:`) or no milestone file.
`@produces: DeltaConsole/anchors.build_report` `@produces: DeltaConsole/anchors.load_and_report`

**The carried section.** The planning engine appends to each milestone, after synthesis, the line
`## Carried from the directive` and the directive's own text below it (DeltaConsoleCore §9.3).
`anchors.py` defines `CARRY_HEADING = "## Carried from the directive"` and
`split_carried(text) -> tuple[str, str | None]`, which returns
`text.partition(f"\n{CARRY_HEADING}\n")`'s head and tail: the synthesized part, the text before the
first line equal to the heading (the factory's own `text.split("\n## Carried from the directive\n",
1)[0]`), and the carried section after it, `None` when no line equals the heading (a line
`## Carried from the directive (draft)` is not it). `build_report` splits every milestone first and
reads the synthesized part alone for everything above: `resolve_offset`, `found`, `topic_present`,
`carry`, `verdict`, `weak` and `has_findings`. NEVER score the carried section into them: it is the
directive's text, copied, and would read every prescription carried. It is scored apart:
`Anchor.carried: bool = False`, set when the anchor is not `found` and its normalized text is a
substring of a routed milestone's normalized carried section; `Prescription.delivered` (found or
carried, over distinctive; `None` with none distinctive), the carry of what the coder receives;
`AnchorReport.carried_files: int = 0`, the milestone files holding the heading, which `build_report`
sets; and `AnchorReport.mean_delivered`, over `scored` as `mean_carry`. The findings and the exit
status stay the planner's own carry's.
`@produces: DeltaConsole/anchors.split_carried`

**The record.** `record_path(framework_root, build, stem)` is
`<framework_root>/.ai/reports/anchors/<build>/<stem>.json`, the Mode-2 review's given
(§4.1 reads it, imported from this module, which this section authors before §4.1's `cycle.py`;
there is one `record_path`). `write_record(report, path, build)` writes `build`, `directive`,
`recorded_at` (UTC, ISO seconds: `datetime.now(timezone.utc).isoformat(timespec="seconds")`, e.g.
`2026-10-21T13:14:35+00:00`), `milestone_count`, `counts` (one key per entry of `VERDICTS`, a zero included), `mean_carry` (`null` when
nothing is scored), `findings`, `weak` (each `tag`, `carry`, `milestones`, `missing`) and
`unrouted` (a list of tags), creating parents. When `carried_files` is not 0 the record also holds
`carried_files`, `delivered_carry` (`mean_delivered`) and, in each weak entry, `in_carried` (the
scoring anchors' `text` that are `carried`); with none, it holds exactly the keys above.
`@produces: DeltaConsole/anchors.record_path` `@produces: DeltaConsole/anchors.write_record`

**Command.** `eval anchors --directive STEM [--build B] [--milestones-dir DIR] [--directives-dir
DIR] [--threshold F] [--all] [--golden] [--framework-root]`, and no other flag. `--directives-dir` defaults to `<framework_root>/.ai/_directives`. The
milestones are `--milestones-dir`, else `data/<build>/.ai/milestones` under `--build`, that path
whether or not it exists (a missing one is `load_and_report`'s `FileNotFoundError` naming it, never
the root's milestones scored under the build's name), else the root's `.ai/milestones` when it
exists, else `ValueError` naming both flags (a promoted parent holds none). `--build` without `--milestones-dir` writes the record, findings or not, and prints
`recorded: <path>`: at `record_path(<root>, build, stem)`, where `<root>` is
`build_records.satellite_root(<framework_root>/data/<build>)` for a satellite build (DeltaConsoleCore §4.2.1)
and the framework root otherwise. `--threshold` defaults to `None`: each grader keeps its own threshold (this
section's `_WEAK_CARRY = 0.5`, §4.6's 0.7), and only a given value replaces it. Output: the verdict counts, the mean carry (`n/a` when nothing is scored, so
the line is always there), and a table of the weak and unrouted prescriptions (all under `--all`)
with their missing literals; exit 2 on findings, else 0. When `carried_files` is not 0, the line
`delivered carry: <pct> with the carried section of <n> milestone file(s)` (the percentage to one
decimal as the mean carry's, `n/a` when nothing is scored) follows the mean carry line, and in the
table's missing cell a carried anchor reads `<text>  (in the carried section)`, two spaces before
the parenthesis; with none, the output is unchanged, line for line. `--golden` selects §4.6's
grader.
`@produces: DeltaConsole/commands.eval_anchors`

**Retired.** The tag-carry detector this section once prescribed (`carry.py`, `eval carry`) is
gone: `eval carry` does not parse and `delta_console.carry` does not import. So is the billable
k-roll re-synthesis: `eval anchors` takes no `--replay`, `-k/--rolls`, `--keep` or `-y/--yes`, and
`delta_console.replay` does not import. The record of both is in `DeltaConsoleCycle.architect.md`.

REQUIRED tests, each specified by the PROPERTY it asserts:
(1) a quoted message splits at its
    interpolation, an annotation body is not harvested, words inside a message are not symbols, a
    bare English word is not an anchor (a capitalized one included), a leading-underscore name and an
    ALL-CAPS identifier are, a long interpolation body yields its symbols and never a prose fragment
    (`f"phase {p} took {type(raw).__name__} ok"` yields `__name__`), a name after a call's `.` is
    harvested (`Path(x).write_text(content)` yields `write_text`), an identifier whose leading letters
    are `f`, `r` or `b` keeps them (`build_report(stem)` `framework.run_script` `record_path` yields
    exactly those three names),
    a double-backtick span is harvested (`` `` _TAG_RE = re.compile(r"@" r"produces:x") `` `` yields
    `_TAG_RE` and `re.compile`), the static text between two interpolations is a fragment of its own,
    a message after an empty string literal is harvested (`x == "" or x == "API Overloaded now"`
    yields `API Overloaded now`), a quote pair in prose outside any span mints no literal (the line
    `it said "a long sentence of plain prose words" and the coder's note` yields nothing),
    and in the block above a standalone tag line an inline `@incident` cuts only its own line;
(2) a coverage range routes every section it spans (written `§4.1-4.3`, `§4.1–4.3`, `§4.1—4.3`
    or `§4.1-§4.3`), one that cannot expand invents none, and covering runs both ways; covering is
    by whole components: a milestone covering `4.1` and another covering `4.10` route `4.10` to the
    second alone, `4.11` nowhere and `4.1.2` to the first, and a global `5.2` routes no `5.20`; a coverage entry's sections are the `§`
    references in its text (`(Covers Contract §4.5; revises §4.3's …)` routes §4.5 to its milestone,
    and §4.3 to it as well as to §4.3's own), and a later line mentioning `**Global sections:**` leaves
    the first line's globals in place, and a global `§5.2` routes `5.2.1` and `5` to every file; an
    entry whose `Covers Contract` clause wraps onto the next line covers its first line's sections only,
    and its title holds neither `Covers` nor a `§`;
(3) the offset is inferred from content,
    a golden numbered from 1 whose files follow another directive's aligns to its own files, a tie on
    matched titles is broken by the title tokens matched (two candidate offsets match the same number
    of titles, and the one whose files carry more of the titles' tokens wins over an offset one file
    away whose files each share one title token; the winner is the LESSER of the two offsets, so the
    greater-offset fallback alone would pick the other: titles `` Alphabet `tokenone` `tokentwo` `` and
    `` Zulu `tokenthree` `` over files 1 `tokenone`, 2 `tokenone tokentwo tokenthree` and 3
    `tokenthree` give -1, never 0), the tokens criterion counts each title token PRESENT once, never
    its occurrences (title `Alphaword Betaword` over file 1 `Alphaword` five times and file 2
    `Alphaword Betaword` gives -1: two tokens appear in file 2, one in file 1, though file 1 holds
    five occurrences), a tie on all three keys goes to the greater offset, an unalignable corpus raises, nine
    routable titles align at four matched and not at three, and one routable title that matches
    nothing raises (the floor is never below one);
(4) removing a prescription's literals from
    its milestone makes it weak while a prescription in another section stays carried; `weak` is
    sorted by carry then line: three routed tags, one at carry 0.5 on the FIRST tagged line and two
    at 0.0 after it, list as the two at 0.0 in line order, then the one at 0.5, and with
    `weak_threshold = 0.4` as the two at 0.0 alone;
(5) an anchor on two tagged lines
    scores for neither, a prescription with no literal is prose, and topic presence turns dark into
    partial, while a tag whose only word in the milestone is its last dotted segment
    (`X/LongName.contract` against a milestone that says only `contract`) stays dark; two tags on ONE
    line, its anchor on no other tagged line, each score that anchor (found: both `CARRIED`), never
    `SHARED`; in a section no milestone covers, a tag with no literal is `PROSE` and two tagged lines
    holding the same only anchor are `SHARED`, never `UNROUTED`, and the report has no finding;
(6) a regex literal the contract quotes mints no tag, a tag line (the produces annotation,
    as `_TAG_RE` reads it) naming `X/y` is a prescription tagged `X/y`, and a line holding only an
    `@incident:` annotation is no prescription;
(7) `eval anchors --directive S` with `--replay`, with `-k 3`, with `--keep` and with `-y`, each
    a case of its own, exits 2 as an argparse error, and `import delta_console.replay` raises
    `ModuleNotFoundError`;
(8) `--build` records even with findings,
    and the record holds `build`, `directive`, `findings: true` and the weak tag, a satellite build's record is
    in its satellite and none in the framework root, the record's `recorded_at` is ISO seconds with `+00:00`, its
    `mean_carry` `null` when nothing is scored and its `unrouted` a list of tags, `scored` counts
    routed tags alone (a report holding one routed `CARRIED` tag and one `UNROUTED` tag has
    `mean_carry` 1.0, never 0.5; a report whose only tag with a
    literal is `UNROUTED` records `mean_carry` `null`, never 0.0),
    `load_and_report` given both directories as `str` grades as it does given `Path`s, an explicit
    `--milestones-dir` records nothing; a
    directive whose every tag is PROSE prints its mean carry `n/a`; `--build nope` beside a root holding `.ai/milestones` exits 2 naming
    `data/nope/.ai/milestones` and writes no record;
(9) `eval carry` does not parse;
(10) `anchors` imports no `delta_console` module: its imports, read from the module's source,
    name none (`promotion`, `replay` and `golden_carry` among the names checked, each by value);
(11) with no
    `--threshold`, a prescription carried at 0.5 (one of two literals) is weak under the contract
    grader's own `_WEAK_CARRY`, and with `--threshold 0.4` it is not: the default and the override
    are each observed;
(12) §5.2: `--directives-dir` and `--milestones-dir`, each given `rel/dir` from
    an unrelated cwd, parse to `<cwd>/rel/dir`;
(13) §5.3 for this grader: the table's tag, section
    and missing literal, each holding
    `[bold]x[/bold]`, `[a-b]` and an unmatched `[/app]`, print exactly as given, and nothing raises
    (§4.6 (14) is the golden grader's);
(14) §4.7 for `eval anchors`: a top-level `--framework-root`
    survives, one after the subcommand wins over it, and neither leaves `None`;
(15) the carried
    section, over (4)'s fixture with `alpha_name` above the heading and `beta_name` only below it: the
    weak prescription's `carry` is 0.5 and its `delivered` 1.0, its `beta_name` anchor not `found` and
    `carried`, it stays weak with findings, and `carried_files` is 1, `mean_carry` 0.75 and
    `mean_delivered` 1.0; a line `## Carried from the directive (draft)` splits nothing
    (`carried_files` 0, carry 1.0); the offset is read above the heading (one ordinal titled
    `Alphatoken`, file 1 holding the title only below the heading and file 2 above it, aligns at -1,
    never at the tie-broken 0); the command prints `delivered carry: 100.0% with the carried section of
    1 milestone file(s)` on the line after `mean carry: 75.0%` and `beta_name  (in the carried
    section)`, and the record holds `carried_files` 1, `delivered_carry` 1.0 and the weak entry's
    `in_carried` `["beta_name"]`;
(16) with no carried section the command prints no `delivered` line
    and no `carried section` marker, and the record's keys are exactly `build`, `directive`,
    `recorded_at`, `milestone_count`, `counts`, `mean_carry`, `findings`, `weak` and `unrouted`, its
    weak entry's exactly `tag`, `carry`, `milestones` and `missing`.
(17) `eval anchors --directive S --build B` with no `--directives-dir` reads
    `<framework_root>/.ai/_directives/S.contract.md` and `S.golden.md`: a framework root holding
    them there, and no `data/directives`, scores them and exits 0.
(18) `eval anchors --directive S --build B` with no `--milestones-dir` writes the record at
    `record_path(<root>, B, S)` and prints `recorded: <that path>`: for a satellite build `<root>` is
    the satellite its `.ai/source_root` names, for a factory build the framework root, a case each.
(19) a title's tokens are its backticked spans of at least `_MIN_UNIT_LEN` (4) characters, then its
    words (`[A-Za-z0-9_]+`, outside the spans) of five or more, each matched as a substring of the
    file, case as written; each lettered item is a case of its own, a one-entry golden over files 1
    and 2: (a) title `Wordy Four` over `Wordy` and `Wordy Four` gives 0, never -1; (b) title
    `` Wordy `abc` `` over `Wordy` and `Wordy abc` gives 0, and title `` Wordy `abcd` `` over
    `Wordy` and `Wordy abcd` gives -1; (c) title `Wordy` over `wordy` and `Wordy` gives -1, never 0.
(20) a coverage map quoted in code is no map: over the golden `**Global sections:** §8`, then `1.
    **M1 - Quoting `` `(Covers Contract §4.9)` `` first (Covers Contract §4.1).**`, then a fenced
    block holding `**Global sections:** §9` and `2. **M2 - Fenced (Covers Contract §4.8).**`,
    then `3. **M3 - Third (Covers Contract §4.3).**`: `globals == ["8"]`, `per_milestone ==
    {1: ["4.1"], 3: ["4.3"]}`, `titles[1]` is ``Quoting `(Covers Contract §4.9)` first`` with its
    backticks, and §4.8 and §4.9 route nowhere.
(21) an unclosed backtick hides no later entry: a plan entry M1 whose line holds one unpaired
    backtick, then an entry M2, then an entry M3 whose line holds a paired span, gives
    `per_milestone` the keys 1, 2 and 3; paired over the whole text, M1's backtick would close on
    M3's and mask M2.

### 4.6 Golden Value Carry — `eval anchors --golden` (`delta_console/golden_carry.py`)

Grades whether each milestone kept the values its OWN golden bullet names, before a build is run. Free
and deterministic over an existing milestones directory, and never billable.

**Detector (FREE, pure):** `bullet_bodies(golden_text) -> dict[int, str]` maps each plan entry's
ordinal (`anchors._PLAN_ENTRY`, the `M<n>` of its title) to its text, from the entry line to the next
entry or the first line whose column 0 is `#` or `**[` (a wrapped continuation such as
`    #142 — NOT a stub` is indented, and does not end the bullet). `harvest_values(body) -> list[str]` returns the
distinct backticked spans, pairing backticks within each line; a line with an odd number of
backticks is joined with the lines after it up to the first that makes the count even, within
`_MAX_WRAP = 3` lines (the starting line and the two after it), each line stripped and the lines
joined by one space, so a wrapped value is stored without its line break, and with no such line it stands alone (so a span wrapped across a line break
pairs with its own closer, and a stray backtick shifts the pairing of its own line only, never the
next line's spans) (`` (`+)(.+?)\1 ``), stripped, in first-seen order, skipping a span shorter
than `min_len` characters (`harvest_values(body, min_len=3)`; 2 for a Tests clause, below), one starting `§`, an `@produces`/`@incident` annotation (a span that starts with
one: `_ANNOTATION = re.compile(r"^@(?:produces|incident)\b")`, so `@produces: X/y` is skipped), and a test name (full
match of `(?:Test\w+::)?test_\w+|Test\w+`). `score(stem, golden_text, milestones) ->
GoldenCarryReport` aligns ordinals to files with `anchors.resolve_offset` over
`anchors.parse_coverage_map(golden_text)`, and counts a value carried only in ITS OWN milestone: when its
whitespace-collapsed text is a substring of that milestone's whitespace-collapsed text, or, for a signature
`name(a, b) -> T` (`^(?:self\.)?([A-Za-z_][\w.]*)\((.*)\)(?:\s*->\s*(.+))?$`), when one line of it holds
`name(`, every identifier among the arguments as a whole word (every `[A-Za-z_]\w*` run of the
argument text, so a number is none and `limit=5` needs only `limit`: a default value's included, `limit=None` needs `None`, a name after a `.` too,
`os.PathLike` needs `PathLike`, and a quoted default's, `mode="rb"` needs `rb`; never only each
parameter's first name), and the return type (a typed
form carries the shorthand). A value reaching another milestone does not count. `MilestoneCarry(ordinal: int, file: int | None,
title, values, missing)`, its `file` the milestone FILE number (`ordinal - offset`, §4.5), never a
file name, and `None` when unrouted, which the command prints as `file <n>`, with `carry` (`None` without values or without a file); `GoldenCarryReport(stem, offset, milestones,
weak_threshold=0.7)` with `scored`, `carry` (pooled over every scored value), `weak` (carry below the
threshold) and `unrouted` (values but no file).

**The Tests clause, against the test list.** A bullet's values reaching its milestone's spec do not
reach its test list. `tests_clause(body) -> str | None` is the bullet text from the first match of
`_TESTS_CLAUSE = re.compile(r"\b(?:REQUIRED tests|Tests)(?:\s+\(|\s+are\b|:)")` that starts outside
every code span (`_CODE_SPAN` over the whole body) to the bullet's end (`Tests (` with any whitespace
before the `(`, a line break included, the prose `Tests are`, or `REQUIRED tests:`), None with no
such match. A match inside a code span quotes the opener and opens nothing: `` `Tests (` `` in a
golden's prose is not a clause. A match is inside a span when an odd number of backticks precede it
in its chunk, the lines `harvest_values` pairs backticks within (a span wrapped in from the line
before counts), never by pairing backticks over the whole bullet or from its own line's start. `milestone_test_list(text) -> str` is the milestone text from its first line matching
`_TEST_LIST_START` (a `###` or `####` heading, never one starting `Milestone `, that names `test`,
`tests`, `testing`, `acceptance criteria` or `verification` as a word, case-insensitively; a line starting `**Tests`; a line
starting `**Acceptance Criteria`) to the milestone's END, Verification included (a planner also
lists the tests there), and `""` when no line opens one. `score` gives each `MilestoneCarry`
`test_values` (`harvest_values(clause, _MIN_TEST_VALUE_LEN)` with `_MIN_TEST_VALUE_LEN = 2`, so a
case value such as `M2` or `""` counts; `[]` without a clause) and `tests_missing` (those not
carried, by the same carried test, in the milestone's test list alone; a milestone with no test
list carries none), and `tests_carry` (None without test values or without a file).
`GoldenCarryReport.tests_dropped` lists the milestones with a `tests_carry` and ANY `tests_missing`,
at any ratio: the threshold never applies to a test value. The command prints, under each bullet
with test values, `      tests: <pct> of <count>  ok|DROPPED` (`DROPPED` when any value is
missing), and under a dropped bullet each `        not in the test list: <value>`, with or without
`--all`. A tests-dropped bullet is a finding like a weak one: exit 2, and the findings line reads
`golden carry FINDINGS — <w> weak, <t> tests dropped, <u> unrouted, <p> pointer-only, <s> unscored.`

**The test list's parts.** `split_test_list(test_list) -> ListParts(spec, acceptance,
verification)`: an Acceptance Criteria block runs from a line matching `_AC_OPEN =
re.compile(r"^(?:#{3,4} |\*\*)Acceptance Criteria\b", re.IGNORECASE)` and a Verification block from
one matching `_VERIFICATION_OPEN = re.compile(r"^(?:#{3,4} |\*\*)Verification\b", re.IGNORECASE)`,
each to the next line matching `_SECTION_OPEN = re.compile(r"^(?:#{2,4} |\*\*[A-Za-z])")`; every
other line is the test specification. `spec` is `""` when none of its lines matches
`_TEST_LIST_START` (the list is only acceptance criteria and verification, and those are then the
test list). `score` gives each `MilestoneCarry` three more readings of its Tests clause:
- `tests_ac_only: list[str]`: the test values carried in the test list but in neither its `spec`
  nor its `verification`, when `spec` is not empty. A **note, never a finding**: many plans list
  their tests under Acceptance Criteria beside a narrower test spec. The tests line reads
  `AC-ONLY` in place of `ok` when no value is missing. Each such value is printed under the tests
  line as `        only in the acceptance criteria: <value>` whatever is missing, beside
  `DROPPED` as beside `AC-ONLY`, and after the bullets the command prints
  `note — <a> bullet(s) with Tests-clause values only in the acceptance criteria.` whenever `<a>`
  is not 0, findings or none; the exit status is the findings' alone.
- `tests_pointer: str | None`: when the bullet has a Tests clause, `spec` is not empty and holds
  none of the clause's test values (vacuously, with none), the first `spec` line, stripped,
  matching `_CONTRACT_POINTER = re.compile(r"\bContract\s+§[\d.]+\S*\s+(?:items?|required\s+(?:tests|properties))\b|\brequired\s+(?:tests|properties)\s+(?:from|of|in)\s+(?:the\s+)?Contract\s+§", re.IGNORECASE)`
  (`Contract §7.1 items (7)`, `Contract §4.5's REQUIRED tests`, `the required properties from
  Contract §7.1`); else None. A finding, printed `      tests: POINTER — the test spec points at
  the contract: <line>`.
- `tests_unscored: bool`: the bullet has a Tests clause holding no test value and no test name
  (`clause_test_names(clause) -> list[str]`, its code spans that fully match the test-name
  pattern: a clause naming tests by name is the planner's own check's to count). A finding, printed
  `      tests: UNSCORED — the Tests clause names no value and no test`: a golden written as
  `REQUIRED tests (2)–(4).` would otherwise read clean.

`GoldenCarryReport.tests_ac_only`, `.tests_pointer` and `.tests_unscored` list those milestones. A
bullet is printed when it has values, test values, an unscored clause or a pointer (its carry `—`
of 0 when it has no values); a bullet with none of the four is not printed, never as `— of 0  ok`. `load_and_score(*, directives_dir, stem,
milestones_dir)` reads `<stem>.golden.md` and every `MILESTONE_<n>.md`, raising `FileNotFoundError`
for either absent, a directory holding no `MILESTONE_<n>.md` included.

**The carried section.** `score` splits each milestone with `anchors.split_carried` (§4.5; reused,
NEVER copied) and reads the synthesized part alone for everything above: `resolve_offset`,
`missing`, the test list and its parts, `carry`, `tests_carry` and the findings. NEVER read the
carried section into them: it holds the golden bullet itself, so every value would read carried.
`MilestoneCarry` gains `has_carried: bool = False` (its file holds the heading), `in_carried:
list[str]` (the `missing` values `_present` in the carried section) and `tests_in_carried:
list[str]` (the `tests_missing` values present there), each `[]` without one, and `delivered`
(values less `missing` plus `in_carried`, over values; `None` only where `carry` is, so a bullet
whose file has no carried section has `delivered` equal to `carry`). `GoldenCarryReport`
gains `delivered` (pooled as `carry`) and `carried_files: int` (the number of its own milestones
with `has_carried`, a count, never a list: a file no bullet of this golden routes to is not
counted). When
`carried_files` is not 0 the command prints `<stem>: delivered carry <pct> with the carried section
of <n> milestone file(s)` after the pooled line (each line's `<pct>` reads `n/a` when no bullet is
scored), and a missing value the carried section holds reads
`        missing: <value>  (in the carried section)` or `        not in the test list: <value>  (in
the carried section)`, two spaces before the parenthesis; with none the output is unchanged, byte
for byte. The findings and the exit status stay the synthesized part's. **A `*Carry:*` line**
(`_CARRY_LINE_RE = re.compile(r"^[ \t]*\*Carry:\*[ \t]*(.+?)[ \t]*$")`, the factory's golden form,
DeltaConsoleCore §9.2) in a Tests clause routes the clause's contract blocks to the carried
section: such a clause is never `tests_unscored`, and in a milestone holding a carried section it is
never `tests_pointer` (a pointer to a block the coder receives verbatim is no finding). Without a
carried section the pointer stands.

**Command:** `--golden` on `eval anchors` selects this grader in place of §4.5's,
never both graders in one run (its output and exit are this grader's alone), and writes no record
(the `--build` record is the contract grader's). It reads the milestones §4.5's command resolves
(`--milestones-dir`, else `data/<build>/.ai/milestones` under `--build`, else the root's
`.ai/milestones`, else `ValueError` naming both flags), and no other directory. It prints the pooled carry, one line per bullet with
values (`M<ordinal> → file <n>: <pct> of <count>  ok|WEAK|UNROUTED`, an unrouted bullet's file
and percentage each `—`) and, for a weak bullet or under
`--all`, each missing value. Exit 2 on any weak, tests-dropped, unrouted, pointer-only or unscored bullet, else 0.

REQUIRED tests, each specified by the PROPERTY it asserts:
(1) a bullet ends at a `#` heading,
    and an indented `#<digits>` continuation line does not end it;
(2) test names, `§` references, annotations and short spans are not values;
(3) a value present only in
    another milestone is missing from its own, the offset is inferred, and its `missing` names exactly
    the missing values, a scored milestone that is not weak included (one carried at 0.75 lists its
    missing value);
(4) whitespace differences do not drop a value;
(5) the CLI prints a weak bullet
    and its missing values and exits 2;
(6) it exits 0 when every bullet carries;
(7) a span wrapped across
    lines is harvested whole, its value the lines joined by one space (`messages = build(x)` by
    equality), and the prose after it is not;
(8) a typed signature carries its shorthand, and
    one missing an argument does not; a shorthand with a default value (`limit=None`) carries only
    where the line holds the default too; `open_at(p: os.PathLike, mode="rb") -> IO` does not carry
    where the line holds `os.Path` or `mode='r'`, and `open_at(p: os.PathLike)` does where the line
    is `open_at(p) takes a PathLike, from the os module`; `fetch(url, limit=5)` carries on `fetch(url,
    limit) takes two` and not on `fetch(url) takes one`;
(9) the wrap window, each lettered item a case of its own: (9a) a line holding one stray backtick,
    then a line holding the spans `kept_value` and `other_value`, harvests exactly those two (a stray
    backtick no line within `_MAX_WRAP` closes shifts the pairing of no later line, the very next
    line's included); (9b) a span closed on the line two after its opener is harvested whole; (9c) one
    closed three after is not;
(10) with no `--threshold`, a bullet whose carry is 0.6 is WEAK (the flag's absence never lowers
    0.7), and with `--threshold 0.5` it is `ok` and the command exits 0: the default and the override
    are each observed.
(11) `eval anchors --golden --directive S --build B`, with findings and without, writes no file under
    the root's `.ai/reports/anchors/` (a satellite build's: under its satellite's either), and prints
    no `recorded:` line.
(12) the Tests clause, each lettered item a case of its own: (12a) a Tests-clause value the
    milestone's spec restates but its test list lacks is in `tests_missing` while `missing` is empty, a
    heading `### Milestone 1: Alpha Tests Reader` opening no test list, and a value in the Verification
    block after the list counts; (12b) a milestone with no test list has `tests_carry` 0.0, is in
    `tests_dropped` and not `weak`, and its `tests_missing` holds `<value>`; (12c) each of
    `**Acceptance Criteria:**`, `### Acceptance Criteria:`, `### Specification: Automated Test
    Suite` and `### Testing` opens the test list; (12d) a bullet with no Tests clause has `tests_carry` None; (12e) the
    CLI, on a bullet whose every value reached its milestone and whose Tests clause reached one of three
    in the test list, prints `100% of <n>  ok`, `tests: 33% of 3  DROPPED` and `not in the test list:
    <value>`, and exits 2 with `0 weak, 1 tests dropped, 0 unrouted`; (12f) a Tests clause of five
    values whose test list drops one, `M2`, has `tests_carry` 0.8, is in `tests_dropped`, and the CLI
    prints `tests: 80% of 5  DROPPED` and `not in the test list: M2` without `--all` and exits 2;
    (12g) a two-character span is a Tests-clause value and not a bullet value, and a one-character
    span is neither; (12h) each of a `Tests` whose `(` follows a line break and a prose `Tests are`
    opens the clause; (12i) a `### Specification: Unit and Property Verification` heading opens the
    test list; (12j) `REQUIRED tests:` opens the clause at the colon: a bullet ending `REQUIRED tests:
    (2)` and the span `feed_value` has test values `["feed_value"]`; (12k) a bullet line quoting the
    span `` `Tests (one test per case)` ``, followed by a line opening a real Tests clause that holds the
    span `feed_value`, has test values exactly `["feed_value"]` and none missing; and a span opened on
    the line before (`project_dir =` wrapped onto `root / name`) and closed before a real `Tests (` on
    the next line leaves that opener outside every span, its test values `["feed_value"]`.
(13) `golden_carry` imports `anchors` and no other `delta_console` module: its imports, read from
    the module's source, name no other (`promotion` and `replay` among the names checked, each by
    value).
(14) §5.3 for this grader: `--golden`'s missing values, each holding `[bold]x[/bold]`, `[a-b]` and
    an unmatched `[/app]`, print exactly as given, and nothing raises.
(15) the acceptance-criteria note, each lettered item a case of its own: (15a) a milestone with a
    `### Specification: Reader Unit Tests` that names none of the clause's three values and a
    `**Acceptance Criteria:**` block holding all three has `tests_ac_only` equal to all three,
    `tests_missing` `[]` and `tests_carry` 1.0, is in `tests_ac_only` and not in `tests_dropped`, and
    the CLI prints `tests: 100% of 3  AC-ONLY`, `only in the acceptance criteria: <value>` and `note —
    1 bullet(s) with Tests-clause values only in the acceptance criteria.` and exits 0; (15b) a value
    also in the test spec, and one also in the Verification block, are not AC-only; (15c) an
    Acceptance Criteria block ends at the next bold label: over a milestone of a `### Specification:
    Reader Unit Tests` naming none of the clause's three values, then an `**Acceptance Criteria:**`
    block naming none, then a `**Tests (one test per case):**` block holding all three,
    `tests_ac_only` is `[]`, `tests_missing` `[]` and `tests_carry` 1.0 (the `spec` is not empty
    whichever block holds the values); (15d) a list of only `### Acceptance Criteria:` and `###
    Verification:` has no AC-only value and `tests_carry` 1.0; (15e) a missing value beside an AC-only
    one: with the clause's `case_one`, `case_two`, `case_three`, a spec naming `case_two`, an
    Acceptance Criteria block holding `case_one` and `case_three` nowhere, `tests_missing` is
    `["case_three"]` and `tests_ac_only` is `["case_one"]` (the AC-only values are read over the
    carried values whatever is missing, never only when none is), and the command prints
    `        only in the acceptance criteria: case_one` under the `DROPPED` tests line; (15f) one
    AC-only value with none missing: with a spec naming `case_two` and `case_three` and an Acceptance
    Criteria block holding `case_one`, `tests_missing` is `[]`, `tests_ac_only` is `["case_one"]`, and
    the milestone is in the report's `tests_ac_only` and not in `tests_dropped`.
(16) the contract pointer: (16a) a test spec whose line is `- Implement tests satisfying Contract
    §7.1 items (7), (8), (9), (10).`, and one whose line is `- Implement the required properties from
    Contract §7.1.`, each holding none of the clause's values, set `tests_pointer` to that line, and the
    CLI prints `tests: POINTER — the test spec points at the contract: <line>` and exits 2 with `0
    weak, 0 tests dropped, 0 unrouted, 1 pointer-only, 0 unscored.`; (16b) the same pointer in a test
    spec holding one of the clause's values is None.
(17) the unscored clause: a bullet whose clause is `REQUIRED tests (2)–(4).` is `tests_unscored`;
    one whose clause names only `test_reads_alpha` is not, nor is a bullet with no clause; the CLI
    prints `M1 → file 1: — of 0  ok` with `tests: UNSCORED — the Tests clause names no value
    and no test` under it, and exits 2 with `0 weak, 0 tests dropped, 0 unrouted, 0 pointer-only, 1
    unscored.`
(18) a run of backticks closes only at an equal run: the line ```pins `` `+x` `` and `[[rule]]`
    here``` (a two-backtick span around `` `+x` ``, then a one-backtick span) harvests exactly the two
    values `` `+x` `` and `[[rule]]`, the first holding its backticks.
(19) the carried section: with the bullet's values `kept_value`, `lost_value` and the Tests clause's
    `case_one`, `case_two`, a milestone holding `kept_value` and a test list naming `case_one` above the
    heading, and `lost_value` and a test list naming `case_two` below it, has `missing` and
    `in_carried` both `["lost_value", "case_two"]`, `carry` 0.5 and `delivered` 1.0 (the report's too),
    `tests_missing` and `tests_in_carried` both `["case_two"]`, `has_carried` and `carried_files` 1, and
    is weak and tests-dropped; the CLI prints `S: delivered carry 100% with the carried section of 1
    milestone file(s)`, `        missing: lost_value  (in the carried section)` and `        not in the
    test list: case_two  (in the carried section)`, and exits 2 with `1 weak, 1 tests dropped`; a test
    list opened only below the heading is no test list (`tests_carry` 0.0, both values in
    `tests_in_carried`); a line `## Carried from the directive (draft)` splits nothing; the offset is
    read above the heading (§4.5 (15)'s `Alphatoken` fixture routes the bullet to file 2); a scored bullet whose file has no carried
    section has `delivered` equal to its `carry` (0.5), an unscored one `None`, and the report's is
    `None`; with the bullet's file 1 and two more files holding a carried section that no bullet
    routes to, `carried_files` is 1.
(20) with no carried section the CLI's whole output EQUALS, for a bullet of `alpha_value`,
    `beta_value` and the clause value `case_one` over a milestone holding only `alpha_value`:
    `S: golden carry 33% pooled over 3 value(s) in 1 bullet(s)`, `M1 → file 1: 33% of 3  WEAK`,
    `        missing: beta_value`, `        missing: case_one`, `      tests: 0% of 1  DROPPED`,
    `        not in the test list: case_one`, `golden carry FINDINGS — 1 weak, 1 tests dropped, 0
    unrouted, 0 pointer-only, 0 unscored.`, one line each.
(21) a Tests clause naming no value but holding the line `*Carry:* §4.1 (1)–(3)` is not
    `tests_unscored`, while one holding `(1)–(3)` as prose is; a clause with the value `case_one` and a
    `*Carry:*` line, over a spec whose only test line is `- Implement the required properties from
    Contract §7.1.`, has `tests_pointer` None in a milestone holding a carried section and that line in
    one without; the same clause without the `*Carry:*` line keeps the pointer beside a carried section.
(22) the printed bullets, each a case of its own: (22a) beside a bullet of `alpha_value` carried,
    a second bullet of plain prose (no value, no Tests clause, no pointer) is not printed: the
    whole output is the pooled line and `M1 → file 1: 100% of 1  ok`, by value, and the exit is 0;
    (22b) a second bullet whose only value is the two-character Tests-clause value `ab`, absent from
    its milestone, prints `M2 → file 2: — of 0  ok`, its `tests: 0% of 1  DROPPED` line and
    `not in the test list: ab`, and the exit is 2.
(23) `eval anchors --golden --directive S --build B` with no `--directives-dir` reads
    `<framework_root>/.ai/_directives/S.golden.md`: a framework root holding the golden there, and
    no `data/directives`, scores it and exits 0.

### 4.7 The `eval` Command Module (`delta_console/commands/eval.py`)

DeltaConsoleCore §4.1's registry imports every module of `delta_console.commands` and calls its
`register(registry)`. This directive's second command module is `delta_console/commands/eval.py`:
the `eval` group, its one command `anchors` (§4.5, §4.6), the handler `_cmd_eval_anchors` and
`_abs_path` (§5.2). Nothing of it is defined in Core's `cli.py`, and nothing in `cli.py` names it.

- `register(registry) -> None` calls `registry.group("eval", help="carry checks of a plan's
  milestones ($0)")` once and adds `anchors` with `group.command("anchors", help=…,
  handler=_cmd_eval_anchors)`, then adds §4.5's arguments to the parser `command` returns. It adds
  no `--framework-root` of its own, since the registry gives every leaf that flag, and no exit-code
  or root-resolution logic: Core's single error boundary maps every exception (DeltaConsoleCore
  §5.2).
- `_cmd_eval_anchors(args) -> int` resolves the root as `resolve_framework_root(args.framework_root)`
  (DeltaConsoleCore §4.1) and hands the resolved `Path` on.
- **Built across two milestones.** M1 creates the module, registering `anchors` with every flag,
  `--golden` included, and M2 wires `--golden` to §4.6's grader. `commands/cycle.py` (§4.4) is
  untouched by both.

REQUIRED tests, by property (names are not prescribed):
1. `register` on a fresh DeltaConsoleCore `CommandRegistry` gives the `eval` group exactly the
   command `anchors`: `set(registry.group("eval").names())` EQUALS `{"anchors"}` (`==`, never a
   subset check `<=`), and `parse_arguments(["eval", "anchors", "--directive", "S"])` hands its
   namespace this module's `_cmd_eval_anchors` as `_handler`.
2. `deltactl --help` lists `eval` with the help `carry checks of a plan's milestones ($0)`, by value,
   and `deltactl eval --help` names `anchors` and none of `size`, `verify`, `isolate`, `diverge`,
   `review`, `compare`, `route` and `carry`.
3. `delta_console.cli` has no attribute `_cmd_eval_anchors`.

## 5. Core Requirements (Detail)

### 5.1 `next`, `harvest` and `eval anchors` are `$0`
`next`, `harvest` and `eval anchors` are non-billable: none prompts for a spend confirmation or
passes through a billable/`--yes` gate, and `eval anchors` starts no model call. `session` starts the Operator's own interactive `claude` session; it never
prompts for a confirmation either.

### 5.2 Path flags are resolved on entry
`eval anchors`'s path flags, `--directives-dir` and `--milestones-dir` (the list is exhaustive),
are parsed with `type=_abs_path`, `Path(value).expanduser().resolve()`, defined once in
`commands/eval.py` (§4.7), so each is absolute before its handler runs (DeltaConsoleCore §5.5).
Their defaults derive from the resolved framework root (DeltaConsoleCore §4.1). REQUIRED: for each
flag, a relative value parsed from an unrelated cwd is that cwd's absolute path (§4.5 (12)), and a
`~/x` value is the home's.

### 5.3 Data is rendered literally
`eval anchors` prints its data literally under either grader: a prescription's tag, section and
missing literals, a golden value, a directive name and a path each reach `rich` as a
`rich.text.Text`, never as markup, on a console that reads no markup: every console of
`commands/eval.py` is `Console(markup=False, highlight=False)`, so a value is literal even where a
renderer forgets to wrap it. Only the console's own words carry style, each a `Text` with a style
(`Text.assemble` for a styled heading beside data), never a markup string. A value holding `[` is
common: a regex a contract quotes, a parametrized node `test_x[a-b]`, an error naming `[/app]`,
which as markup would raise `MarkupError`. REQUIRED, by property: §4.5 (13) and §4.6 (14).

## 6. Anti-Patterns (binary proscriptions)

- Do NOT let `next` write anything, or keep a stage of its own: every stage is read from an artifact
  on disk (§4.1).
- Do NOT start a session for a stage that is not that role's to take, and do NOT name an existing
  report as the one a review writes (§4.2).
- Do NOT let `harvest` write into the build, or append a backlog row the file already holds (§4.3).
- Do NOT redefine a DeltaConsoleCore build-record reader or trailer (§3), and do NOT let a Core
  module import this directive's modules: Core's `plan` and `run` reach `next` only through
  `workflows.NEXT_REPORT` (§4.1).
- Do NOT edit DeltaConsoleCore's `cli.py`, including its `_resolve_project_arg`. Every subparser
  and handler of this directive lives in `delta_console/commands/cycle.py` (§4.4) or
  `delta_console/commands/eval.py` (§4.7).
- Do NOT give `eval anchors` a billable path: no `--replay`, no re-synthesis, no `plan.py` call and
  no `replay.py` (§4.5).
- Do NOT score a milestone's carried section into the planner's own carry or its findings (§4.5,
  §4.6), and do NOT bring back `eval carry` or `carry.py` (§4.5).
- Do NOT write an anchors record under `--golden` or with `--milestones-dir` (§4.5, §4.6).
- Do NOT hand `rich` a data value as markup: every console of `commands/eval.py` is
  `markup=False` and every data value a `Text` (§5.3).

## 7. Acceptance Criteria

### 7.1 Automated Verification

- `pytest` passes with 0 failures, no timeouts.
- **Next (§4.1):** the thirty-three REQUIRED properties listed in §4.1.
- **Session (§4.2):** the REQUIRED properties listed in §4.2, (1)–(11) and 12–34; each role helper's
  defining module is `delta_console.roles` (a callable's `__module__`), none is defined in
  `cli.py`, `session.py` or `delta_console.commands.cycle`, and `_cmd_session` is defined in
  `delta_console.commands.cycle`.
- **Harvest (§4.3):** the eight REQUIRED properties listed in §4.3.
- **The command module (§4.4):** the three REQUIRED properties listed in §4.4.
- **Prescription carry (§4.5), golden value carry (§4.6):** each section's REQUIRED properties.
- **The carried section (§4.5, §4.6):** on a milestone holding `## Carried from the directive`,
  each grader scores the text above it as the planner's carry and the text below it apart (§4.5
  (15), §4.6 (19), (21)); on one without, its output is as before (§4.5 (16), §4.6 (20)).
- **The `eval` command module (§4.7):** the three REQUIRED properties listed in §4.7, and §5.2's.
- **The subcommand flags (DeltaConsoleCore §4.1):** `next`, `harvest` and `session` each take
  Core §4.1's subcommand-flag case (1), and `next`, `harvest` and `session integration` its
  cwd-relative `data/<b>` `--build` case, each handler replaced; `next` and `harvest` (with its `-p`)
  its retired-`--project` case (5).

### 7.2 Functional Gate (operator)

DeltaConsoleCore §7.2's rule for **Operator steps** and scratch applies. None of these steps is an
Operator step.

- `deltactl eval --help` lists `anchors` and no other command.
- `deltactl eval anchors --directive SD_03b_Execution_Engine --build <build>` scores the build's
  milestones at $0, writes `.ai/reports/anchors/<build>/SD_03b_Execution_Engine.json`, and exits 2 on
  a weak or unrouted prescription. Its counts are the subject's; the satellite parity below is
  what checks them against this repository's.
- On a satellite build, at $0 and writing no record: for each planned console directive, the
  subject's `deltactl eval anchors --directive <stem> --directives-dir <console checkout>/.ai/_directives
  --milestones-dir <build>/.ai/milestones` prints the same verdict counts, mean carry and exit code
  as the console checkout's own `deltactl` (the one running the span) on the same arguments. A
  difference is a FAIL row naming the directive and both outputs.
- On a satellite build, at $0 and writing no record, the same parity for the golden grader: for
  each planned console directive, the subject's `deltactl eval anchors --directive <stem> --golden
  --directives-dir <console checkout>/.ai/_directives --milestones-dir <build>/.ai/milestones`
  prints the same pooled carry, the same `M<ordinal> → file <n>: …` line for each bullet, the same
  `golden carry FINDINGS — …` line and the same exit code as the console checkout's own `deltactl` on
  the same arguments. A difference is a FAIL row naming the directive and both outputs.

- `deltactl harvest --build <build>` on a finished build writes
  `.ai/reports/DECLARATIONS_<build>.md` with one row per retrospective item and appends them to
  `.ai/DECLARATION_BACKLOG.md`; a second run adds no backlog row (the backlog's rows counted before
  and after it) and leaves `git status` in the build unchanged. The expected item count is taken
  from the retrospective itself (its item lines), never from the count the subject prints, and the
  step parses no output wording §4.3 does not pin: harvest's status line is the builder's.
- `deltactl next --build <build>` on a real build prints each stage with its evidence and the next
  step's owner and command, agreeing with the build's state on disk (its gate reports, the Foreman's
  state and the review reports). It leaves `git status` unchanged in the build and in the framework
  root. With a stub `claude` first on `PATH` that prints its last argument:
  `deltactl session architect --build <build>` starts only when `next` names the Framework Architect,
  with the stage and action as its prompt, and `deltactl session integration --build <build>` only
  when it names the Integration Engineer; `deltactl session reviewer --plan <build>` on a build that
  has started is refused naming `--build`. On a satellite build (a build in the framework
  root's `data/` whose `.ai/source_root` names its satellite), `next` reads its records from that
  root and names the Project Architect for the PA's and IE's steps, and `deltactl session architect
  --build <build>` starts only when `next` names the Project Architect, with the satellite's
  persona, in the satellite. The arm is exercised both ways: a record (a warnings record or a
  review) planted in the satellite's `.ai/reports/` moves `next`, and the same record planted in
  `<build>/.ai/reports/` and at the framework root does not, each committed in the repository that
  holds it, since `next` counts no uncommitted one. A satellite fixture the script builds
  holds the record, as `init --source` writes it; a fixture without it is a factory build,
  whatever personas it holds. Each started session's environment is
  asserted too (the stub `claude` also prints `DELTA_SHELL_GUARD`): `off` for a parent role, the
  architect of a satellite included, absent for `integration`.
- `deltactl next --build <build>` on a scratch satellite build under the build's `data/gate-*/`,
  whose one planned stem's gate report reads `PASS` and whose `.ai/SCOPE.json` lists another stem
  in `gates_rerun`, keeps the gates stage open, its evidence naming `<other> missing (rerun: §7.2
  changed)`; a report for that stem reading `PASS` closes it. The scratch is removed after.

## 8. Structure

Five modules and the two command modules, with a test file for each. The factory interface items this
directive reads are declared in DeltaConsoleCore §9.

### 8.1 Owned files

```text
delta_console/cycle.py           # §4.1  build cycle — each stage from its artifact, whose turn it is, rerun_stems
delta_console/roles.py           # §4.2  a role's session — personas, cwd, environment, the stage it starts for
delta_console/harvest.py         # §4.3  retrospective declarations -> a report and the backlog in the records root
delta_console/commands/cycle.py  # §4.4  register (next, session, harvest; NEXT_REPORT), _cmd_next, _cmd_session, _cmd_harvest
delta_console/anchors.py         # §4.5  prescription carry and the anchors record
delta_console/golden_carry.py    # §4.6  golden value carry (`eval anchors --golden`)
delta_console/commands/eval.py   # §4.7  register (the eval group: anchors), _cmd_eval_anchors, _abs_path
tests/test_cycle.py              # §4.1  next
tests/test_roles.py              # §4.2  session's roles, personas, environments and stages
tests/test_harvest.py            # §4.3  harvest
tests/test_commands_cycle.py     # §4.4  the command module; §7.1's subcommand-flag, --build and retired --project cases
tests/test_anchors.py            # §4.5  prescription carry and the anchors record
tests/test_golden_carry.py       # §4.6  golden value carry
tests/test_commands_eval.py      # §4.7  the eval module's registration and handler through main; §5.2, §5.3
```

Every test of this directive is in one of these seven test files.

### 8.2 Consumes

1. **Names.**

   ```text
   from delta_console.cli import resolve_framework_root  # DeltaConsoleCore DeltaConsole/cli.framework_root
   from delta_console.cli import add_build_flag, did_you_mean_build  # DeltaConsoleCore DeltaConsole/cli.build_flag
   from delta_console.cli import main, parse_arguments  # DeltaConsoleCore DeltaConsole/cli.main
   from delta_console.cli import CommandRegistry, build_parser  # DeltaConsoleCore DeltaConsole/cli.registry
   from delta_console.session import load_session  # DeltaConsoleCore DeltaConsole/session.state
   from delta_console import cli  # DeltaConsoleCore DeltaConsole/cli.main
   from delta_console import session  # DeltaConsoleCore DeltaConsole/session.state
   from delta_console.gate import GateScript  # DeltaConsoleCore DeltaConsole/gate.discovery
   from delta_console.gate import operator_run_ended  # DeltaConsoleCore DeltaConsole/gate.run_record
   from delta_console.framework import SHELL_GUARD_VAR  # DeltaConsoleCore DeltaConsole/framework.env_isolation
   from delta_console.build_records import CLOSE_PACKET_TRAILER, SUPERSEDED_BY_TRAILER, accepted_fail, console_root, gate_result, planned_stems, satellite_gate_report, satellite_root  # DeltaConsoleCore DeltaConsole/build_records.readers
   from delta_console import workflows  # DeltaConsoleCore DeltaConsole/workflows.next_report
   from delta_console.promote_build import PROMOTED_BUILD_TRAILER  # DeltaConsolePromote DeltaConsole/promote_build.run_state
   from delta_console.satellite import PROMOTION_COMMIT_TRAILER, load_satellite_manifest  # DeltaConsoleRelease DeltaConsole/satellite.manifest
   from tests.gitrepo import commit_file, git, init_repo  # DeltaConsoleCore DeltaConsole/tests.gitrepo
   ```

**Artifacts.**

| artifact, by value | producer | producer-side guard |
|---|---|---|
| `B/.ai/reports/gate_runs/RUNS.md`, read through `operator_run_ended` | `gate run` (DeltaConsoleCore §4.6) | DeltaConsoleCore §4.6 47, 48 |
| `B/.ai/SCOPE.json`: an object whose `gates_rerun` is a list of stems | DeltaConsoleCore's scope check at `plan` | Core's REQUIRED test of the record's keys |
| `<records root>/.ai/reports/anchors/<build>/<stem>.json` | this directive's §4.5 (`write_record`, at `record_path`) | §4.5's record tests |
| commit trailers `Close-Packet: <build>`, `Superseded-By: <new>` | the close packet (DeltaConsoleCore §9.5) | DeltaConsoleCore §4.2.1's trailer constants and their tests |
| commit trailers `Promoted-Build: <build>` (a promotion commit) and `Promotion-Commit: <sha>` (a release commit) | `promote satellite`, `promote framework` (DeltaConsoleRelease §4.2, §4.5) and `promote release` (§4.3) | DeltaConsolePromote §7.1 carry properties; DeltaConsoleRelease §7.1 |
| the repository's `hard-assets.toml` `[satellite]` table's `published_branch`, and git's remote-tracking refs `refs/remotes/<remote>/<published_branch>` | the satellite or framework repository (DeltaConsoleRelease §4.1; DeltaConsoleCore §9's `hard-assets.toml` row); `git fetch` and `promote publish` | DeltaConsoleRelease §4.1's strict reader and its REQUIRED tests |
| gate reports (`GATE_<id>_OPERATOR_PASS.md`, `<satellite>/.ai/reports/GATE_<stem>_<build>.md`: `**Overall Result:**`, `OPERATOR` and `DECLINED` rows, a hand-run row's `(the Operator, by hand)`, `**Accepted by the Operator:**`) | the gate runner's report (DeltaConsoleCore §9.3; the Project Architect's persona) | DeltaConsoleCore §4.2.1's readers and their REQUIRED tests |
| `MILESTONE_<n>.md`, `MILESTONE_PLAN_<stem>.md`, `.ai/foreman_state.json`, `.claude/<uuid>.jsonl`, `.ai/RETROSPECTIVE.md`, the review and warnings reports, `PRECONDITIONS_<build>.md`, `REVIEW_BRIEF_<build>.md` | the factory or a role, which commits its record as the last act of its step (DeltaConsoleCore §9.2, §9.3, §9.5) | the factory's guard of each declared item (DeltaConsoleCore §9) |
