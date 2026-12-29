# Plan: DeltaConsoleCycle

**Source:** DeltaConsoleCycle Contract `.contract.md` — source of truth for all prescriptions
(signatures, constants, dataclass fields, argv, algorithms, `@produces` surfaces). This overlay
carries milestone structure only; **when overlay and Contract disagree on any prescriptive detail,
follow the Contract.**

**Starting Number:** 1

**Global sections:** §1 + §2 + §3 + §5.1 + §6 + §7.1 + §8

(§3 names what this directive reuses from DeltaConsoleCore and the build's records, and §5.1, §6
and §7.1 are discipline every milestone respects, so they are global. §5.2 and §5.3 are the `eval`
module's discipline, routed to M1 and M2. §7.2 is
the operator functional gate, intentionally mapped to no milestone. DeltaConsoleCore's §5.2 and §5.5
apply to every command here, and DeltaConsoleCore §9 declares the factory items this directive
reads.)

**Milestones:**

1. **M1 - Prescription Carry `eval anchors` (Covers Contract §4.5 + §4.7 + §5.2 + §5.3).** Author
   `delta_console/anchors.py`, `record_path` included (M3's `cycle.py` imports it; NEVER a second
   definition), and Cycle's second command module `delta_console/commands/eval.py`, which this
   milestone CREATES (§4.7): its `register(registry)` calls `registry.group("eval", help="carry
   checks of a plan's milestones ($0)")` and adds `anchors`, every flag `--golden` included; M2
   wires `--golden`. Its tests are `tests/test_commands_eval.py`: the set EQUALITY of the group's
   command names (`== {"anchors"}`, NEVER `<=`), the group's help in `deltactl --help` by value, the
   handler reached through `parse_arguments`. NEVER add an `eval` subparser, handler or `_DISPATCH`
   entry to `delta_console/cli.py`, never declare `--framework-root` in the module, and NEVER touch
   `commands/cycle.py`. The unit is the VALUE a tagged prescription requires (signature, message,
   symbol), never the tag. `anchors.py` defines its own `_MIN_UNIT_LEN = 4` and `_normalize`, and
   imports NO `delta_console` module. `harvest_anchors`, `collect_prescriptions` (`_TAG_RE`: a letter-initial tag; a unit is dotted, holds a `_` anywhere
   (`_HERE`) or has a capital after its first letter (`WORKDIR`), never a capitalized English word;
   candidates are the maximal runs `[A-Za-z_][A-Za-z0-9_.]*`, so a name after a call's `.` is one
   (`type(raw).__name__` → `__name__`, `Path(x).write_text(c)` → `write_text`), NEVER a
   lookbehind refusing every candidate after a `.`; `_FSTRING_PREFIX`, `_INTERPOLATION` and
   `_QUOTED` by §4.5's values (a quoted string may be EMPTY, so an empty literal never pairs with
   the next string's quote), quoted strings taken per backticked span, NEVER over the whole line
   (a quote pair in prose mints no literal): a prefix is 1–2 of `f`/`r`/`b` directly before a quote, NEVER an identifier's leading
   letters (`build_report` stays whole); a backticked span holds one or more
   non-backtick characters, NEVER zero (so a double-backtick span is harvested); an interpolation body is never a prose fragment; the block above a standalone tag is harvested
   line by line, so an `@incident` cuts only its own line),
   `parse_coverage_map` (`_PLAN_ENTRY`, a `§A-B` range expanded by `_expand_ranges(covers_text: str) ->
   list[str]`, its dash a hyphen, en or em dash, the
   far `§` optional; an entry's sections are EVERY
   `§` reference in its coverage text up to `)`, so "§4.5; revises §4.3's …" covers both, NEVER the
   whole text as one section; the globals are the FIRST `**Global sections:**` line, NEVER
   replaced by a later mention; an entry is ONE line: its coverage from that line alone, its
   title the text after `M<n>` up to `(Covers`), `resolve_offset` (from content, the offset
   ordinal MINUS file: ordinal `o` routes to file `o - offset`, NEVER `o + offset`,
   any offset landing the first ordinal on a file; a tie on matched titles broken by the title
   tokens matched, its test a corpus where two offsets match the same number of titles and the
   right one, the LESSER offset, carries more tokens (so the greater-offset fallback alone fails it);
   the tokens criterion counts each title token PRESENT in the file once, NEVER `text.count` (a
   token repeated five times is one); `cannot align` raises), `build_report`
   (distinctive anchors only, `_MAX_SHARING = 1`, counted by LINE: two tags on one line are
   two prescriptions over ONE line's anchors, each still scored, NEVER `SHARED` for that alone; an anchor is
   `Anchor(text, found=False, distinctive=True)`, `Prescription.anchors` a `list[Anchor]` NEVER bare
   strings, `build_report` setting each one's `distinctive` and `found`; verdicts `VERDICTS`, decided PROSE, then SHARED,
   then UNROUTED, NEVER UNROUTED first: a literal-free tag in an uncovered section is PROSE, not a
   finding; `_WEAK_CARRY = 0.5`; `scored` is routed AND with a carry (`p.milestones and p.carry
   is not None`), NEVER an UNROUTED tag (one routed CARRIED + one UNROUTED: mean carry 1.0, NEVER
   0.5); `weak` sorted by carry then line; its signature `build_report(*, stem, contract_text, golden_text,
   milestones: dict[int, str]) -> AnchorReport`, pure, which `load_and_report` reads its three inputs
   for and calls; `CoverageMap(globals, per_milestone, offset, titles)`; topic
   presence reads the tag's whole leaf, everything after its last `/` split on `.`, `_`, `-`,
   NEVER only its last `.` segment; a leaf with no word of four letters or more is NEVER present),
   `load_and_report` (each directory a `str` or a `Path`), `record_path` and `write_record` (the Mode-2 given: `recorded_at` ISO seconds
   `+00:00`, `mean_carry` null when nothing is scored, `unrouted` a list of tags). Command `eval anchors` per §4.5 (the mean
   carry line always printed, `n/a` with nothing scored): `--build`
   records even with findings (`build`, `directive`, `findings`, the weak tag), a satellite build's in its satellite (Core's `build_records.satellite_root`); exit 2 on findings;
   `--milestones-dir` and `--directives-dir` typed `_abs_path` (§5.2), every console
   `Console(markup=False, highlight=False)` and every data value a `Text` (§5.3); under `--build`, `data/<build>/.ai/milestones`
   whether or not it exists, NEVER a fallback to the root's milestones; `--golden` parses here and
   M2 wires it. The command NEVER bills: NO `--replay`, `-k/--rolls`, `--keep` or `-y/--yes`, NO
   `replay.py`, NO `plan.py` call. Every milestone is split at its first line EQUAL to `## Carried from the directive`
   (`CARRY_HEADING`, `split_carried` → `(synthesized, carried | None)`, `text.partition(f"\n{CARRY_HEADING}\n")`):
   `resolve_offset`, `found`, `carry`, the verdicts and the findings read the part ABOVE it alone,
   NEVER the carried section; that is scored apart (`Anchor.carried`, `Prescription.delivered`,
   `AnchorReport.carried_files`, `mean_delivered`), printed (`delivered carry: <pct> with the carried
   section of <n> milestone file(s)`, a missing cell's `<text>  (in the carried section)`) and
   recorded (`carried_files`, `delivered_carry`, `in_carried`) ONLY when a milestone holds it: with
   none, output and record are as before. Do NOT bring back `eval carry` or
   `carry.py`: `eval carry` must not parse. Tests (one test per case, every fixture by value): §4.5's REQUIRED tests and §4.7's, each its
   own test, and §5.2's `~/x` case:
   *Carry:* §4.5 (1)–(21); §4.7 1–3
   *Carry:* §8.2 1

2. **M2 - Golden Value Carry `eval anchors --golden` (Covers Contract §4.6 + §5.3).** Author
   `delta_console/golden_carry.py` and wire the `--golden` flag M1 registered (its goldens read from
   M1's `--directives-dir`, else `<framework_root>/.ai/_directives`, NEVER a second default)
   (`eval anchors --directive STEM --golden`), per §4.6: `bullet_bodies`,
   `harvest_values`, `score`, `MilestoneCarry`, `GoldenCarryReport`, `load_and_score`,
   reusing `anchors._PLAN_ENTRY`, `parse_coverage_map` and `resolve_offset` (do NOT copy them);
   `golden_carry` imports `anchors` and NO other `delta_console` module. `MilestoneCarry.file` is the file NUMBER
   (`int | None`), NEVER a `MILESTONE_<n>.md` name; a span STARTING `@produces`/`@incident` is an
   annotation, not a value. A value counts only in its own bullet's milestone;
   test names are not values; a bullet ends only at a column-0 `#` or `**[` line, never at an indented
   `#<digits>` continuation; spans pair by `` (`+)(.+?)\1 ``, a run of backticks closing only
   at an equal run (a double-backtick span is ONE value holding its inner backticks, NEVER
   single-backtick pairing); a wrapped span is harvested whole and a stray backtick stays local (a
line joins the next ones only up to one that closes its count, within 3 lines, else stands ALONE,
NEVER joined anyway; the joined lines stripped and joined by one space, NEVER keeping the line
break); a typed signature carries its shorthand: one line holds `name(`, every identifier among
   the arguments as a whole word (a default value's included), and the return type.
   A given `--threshold` replaces 0.7 (`report.weak_threshold`). The
   Tests clause (`tests_clause`: from the word Tests or the words REQUIRED tests followed by an
   opening parenthesis, a line break allowed before it, by the word are, or by a colon, to the
   bullet's end; NEVER a match inside a code span, judged by the backticks before it in its
   harvest chunk, a span wrapped in from the line before included; its values from 2 characters) is scored
   again against `milestone_test_list` alone (from the first test, testing, acceptance-criteria or verification heading,
   `**Tests` or `**Acceptance Criteria` line to the milestone's END, Verification included; the
   `### Milestone` title NEVER opens it): `test_values`, `tests_missing`, `tests_carry`,
   `tests_dropped` (ANY missing test value, at any ratio, NEVER the threshold),
   the line `      tests: <pct> of <n>  ok|DROPPED`, each missing value named under it without `--all`,
   findings `<w> weak, <t> tests dropped, <u> unrouted, <p> pointer-only, <s> unscored`.
   `split_test_list` → `ListParts(spec, acceptance, verification)` (an Acceptance Criteria or
   Verification block ends at the next heading or column-0 bold label; `spec` is `""` unless one of
   its lines opens a test list). `tests_ac_only` (values only in the criteria beside a non-empty
   `spec`) is a NOTE, NEVER a finding: `AC-ONLY` in place of `ok`, `only in the acceptance
   criteria: <value>`, the `note — <a> bullet(s) with Tests-clause values only in the acceptance
   criteria.` line; exit unchanged. FINDINGS: `tests_pointer` (a `spec` line matching
   `_CONTRACT_POINTER`, the spec holding no clause value), printed `tests: POINTER — the test spec
   points at the contract: <line>`; `tests_unscored` (a clause with no value and no test name),
   printed `tests: UNSCORED — the Tests clause names no value and no test`, its bullet printed
   `— of 0` when it has no values. A bullet with no value, no test value, no unscored clause and no
   pointer is NOT printed, NEVER as `— of 0  ok`. `--golden` selects this grader IN PLACE OF M1's contract grader,
   NEVER both in one run (output and exit this grader's
   alone); it writes NO record, and reads the milestones M1's handler
   resolves (M1's resolver, reused, under the framework root) (`--milestones-dir` / `data/<build>/.ai/milestones` / the root's `.ai/milestones` /
   `ValueError`), NEVER another path. `score` reads each milestone's part above
   `## Carried from the directive` alone (`anchors.split_carried`, reused, NEVER copied; NEVER the
   carried section, which holds this very bullet): `has_carried`, `in_carried`, `tests_in_carried`,
   `delivered`, `carried_files`, the line `<stem>: delivered carry <pct> with the carried section of
   <n> milestone file(s)` and the marker `  (in the carried section)` appear ONLY when a milestone
   holds the section, the output byte for byte as before without one; a Tests clause holding a
   `*Carry:*` line (`_CARRY_LINE_RE`) is NEVER unscored, and NEVER pointer-only beside a carried
   section.
   *Settled:* the other fields of a bullet with no milestone file (empty or none) and how a
   percentage is rounded to a whole number are the builder's: the bullet is reported unrouted, and
   nothing parses the figure. Any form is accepted without a declaration.
   Tests (one test per case, every fixture by value): §4.6's REQUIRED tests, each its own
   test, each lettered item a case of its own:
   *Carry:* §4.6 (1)–(23)
   *Carry:* §8.2 1

3. **M3 - Build Cycle `next` (Covers Contract §4.1 + §4.4; sets Core's `NEXT_REPORT`).** Author
   `delta_console/cycle.py` and the top-level `next [--build]` subcommand (session project by
   default), in Cycle's command module `delta_console/commands/cycle.py`, which this milestone
   CREATES (§4.4): its `register(registry)` adds `next` with `registry.command(...)` and defines
   `_cmd_next`; NEVER edit Core's `cli.py`, and NEVER name the module there.
   The trailers and the build-record readers (`gate_result`, `accepted_fail`, `planned_stems`,
   `satellite_root`, `satellite_gate_report`, `console_root`) are Core's `build_records`: import
   them, NEVER redefine them; `missing_review_givens` imports M1's `anchors.record_path`, NEVER a
   second definition. `build_cycle(framework_root, build, run)` reads eight stages from the artifacts on disk,
   in order: scaffold (`data/<build>/.git`), plan (`MILESTONE_<n>.md`; stems from
   `MILESTONE_PLAN_<stem>.md`), plan review (`AR_MODE1_PREREVIEW_<build>[_<round>].md`), build
   (`.ai/foreman_state.json`, an `operator_review` entry (an object with keys `milestone` and `summary`), or a `.claude/<thread uuid>.jsonl`, never
   `claude_code_events.jsonl`), gates (`GATE_<SD_ID>_OPERATOR_PASS.md` reading `PASS` per stem, or `FAIL` with an `accepted_fail` reason, entry `<SD_ID> FAIL (accepted)`, NEVER a missing or unreadable report,
   `SD_03a_…` → `SD03a`; the evidence lists each `gate_report_id` with its result or `missing`, joined ` · ` (`SD01 PASS · SD02 missing`),
   NEVER the stem), givens (`missing_review_givens`), build review
   (`AR_MODE2_BUILDREVIEW_<build>[_<round>].md`), close packet (a framework commit whose
   `Close-Packet` trailer equals the build). The next step is the first stage not done, with its
   owner (Operator, Framework Architect, Adversarial Reviewer, Integration Engineer) and command, as
   Contract §4.1 lists, and the closed step once no stage is `todo` (a `skipped` plan review is no
   bar); the warnings are dispositioned when `(a hand-edit exists or the record
   PLAN_WARNINGS_<build>.md exists) and (not a satellite build or its REVIEW_BRIEF_<build>.md exists)`,
   one expression, and NEITHER is uncommitted (`uncommitted_records`, one `git --no-optional-locks status`: untracked, ignored, staged or edited; a record counts once COMMITTED, NEVER as it merely exists, else the architect's `commit <paths>, then the plan review`; the givens likewise, `uncommitted_givens`, evidence `<n> missing, <m> not committed`; a review report counts as it exists): the brief is needed whichever arm dispositioned them (a satellite build's record
   is in the satellite, NEVER the framework root's), then the
   reviewer's step; a plan review not run before the build is `skipped`, never next; one whose
   report exists reads `done` (NEVER `todo` while its findings await disposition: that is the next
   step, not the status). `next`
   writes nothing (`_cmd_next` calls `cmd_next(resolve_framework_root(args.framework_root), <build>)`), and refuses (exit 2, no cycle) a name with no `data/<name>/` directory, naming
   `build_names`. A framework commit carrying `Close-Packet: <build>` and `Superseded-By: <new>`
   ends the cycle (`superseded_by`): stage `superseded`, every stage still `todo` reads `skipped`,
   next the Operator's `deltactl next --build <new>`. A **satellite build** (Core's `satellite_root` not None) reads its reviews, `PLAN_WARNINGS_<build>.md`, `GATE_<stem>_<build>.md`,
   `REVIEW_BRIEF_<build>.md`, anchors records and trailers from the satellite (a framework-root
   review, record or trailer does not count for it); the PA's and IE's steps are the Project Architect's (`PROJECT_ARCHITECT = "Project Architect"`; `deltactl session
   architect --build <build>`, which `integration --build` names, the build's name in it), BOTH
   reviews `deltactl session reviewer --plan <build>` and `--build <build>`, as a factory build's, each action naming the brief and its
   report in the satellite (`AR_MODE1_PREREVIEW_<build>.md`, `AR_MODE2_BUILDREVIEW_<build>.md`), and the closed step (stage `closed`), the Project Architect's too, NEVER the Operator's, `deltactl promote satellite --build <build> --repo
   <satellite> --dry-run`, its action by value `the cycle is closed: promote the build into the satellite <satellite> (its dry run, then without --dry-run), or plan the next build` (a factory build's: Operator, `deltactl promote framework --build <build> --dry-run` when `promotes_in_place(framework_root)` (a `Promoted-Build` commit on the root's first-parent `main`), else `the cycle is closed: promote the build into a new framework root, or plan the next build`), NEVER "by hand"; its gates step's action by value `` the §7.2 gate span on the host (preflight, each directive's gate scripts through `deltactl gate run`, cleanup), one report per directive at <satellite>/.ai/reports/GATE_<directive>_<build>.md `` (the backticks around `deltactl gate run` are part of the literal); its givens are the
   anchors records of the directives the build PLANNED, never every golden the satellite now holds. A satellite gate report reading `FAIL` with a line `**Accepted by the Operator:** <reason>` (a reason, not empty, `-` or `—`; `accepted_fail`) counts as dispositioned, evidence `<stem> FAIL (accepted)`; NEVER a missing or unreadable report. Once every gate report reads `PASS` (or an accepted `FAIL`), its gates are not done while a report row
   reads `OPERATOR`, or `DECLINED` with no reason (`pending_operator_steps`): the step is the
   Operator's, its action naming the total, each stem's count (`<stem> <n>`, joined `, `; its evidence `<stem> PASS (<n> Operator step(s) pending)`, by value) and the three dispositions (approve
   them as one block, the Project Architect records each, or decline each with a reason),
   `DELTA_GATE_OPERATOR=1 deltactl gate run --build <build> --directive <stems>` (the stems joined by one space), counting and
   naming the SCRIPTED pending rows alone. A pending row with a cell holding `(the Operator, by
   hand)` (`hand_run_commands`) is run by hand: once only such rows are pending, the Operator's step
   names their own commands joined `; ` (`deltactl reap --yes`), NEVER a `DELTA_GATE_OPERATOR=1` rerun.
   The hand-back: a stem whose script's newest `operator` run (`operator_run_ended`, an interrupted or failed one included) ended AFTER its report's mtime is run; once no scripted stem is left unrun, the step is the
   Project Architect's, `record the Operator's results in <report> (step(s) <rows>)…`; a step of hand-run rows alone stays the Operator's, with that text as `NextStep.handback`, on which `session architect --build` starts.
   After the closed step, a commit in the close packet's repository carrying `Promoted-Build:
   <build>` (`promoted_by`) adds a stage `promoted`, the architect's `deltactl promote release --tag
   <tag> --repo <repository> --dry-run`; a commit on any ref whose `Promotion-Commit` is that sha
   (`released_by`) adds `released`, the Operator's `deltactl promote publish --tag <tag> --remote
   <release remote> --repo <repository> --dry-run`; a remote's published branch at the release or
   after it (`published_ref`, local refs only, the manifest's `published_branch`) adds
   `published`, the Operator's `the cycle is complete, plan the next build` with no command, NEVER
   `deltactl promote publish` again. Each stage appears only when found.
   `next_report(root, build)` returns `render(build_cycle(…))`, and §4.4's `register` sets
   Core's `workflows.NEXT_REPORT = next_report`: `plan` ends with the report
   in place of `Next: deltactl run`, and `run` after a foreman exit 0 or 2, not 1; NEVER edit Core's
   `workflows.py` to import `cycle`. Each step carries its stage, and
   every Framework Architect step's command before the closed step is `deltactl session architect --build <build>` (a factory
   build's plan review: `deltactl session reviewer --plan <build>`), the operator-review pause's
   included: `deltactl run --build <build>` is in its action, NEVER its command. That action and the Mode-1
   dispositions' (both by value in Contract §4.1) end at the disposition and say the run is then the Operator's, NEVER that the architect runs it.
   The gates step's action is `the §7.2 gate span (preflight, every directive's gate, cleanup)`.
   A gated report reading `FAIL`, not accepted, is NOT that step: with no commit after the report changing the build's code (a path outside its `.ai/`), the build's ARCHITECT, `fix the defect recorded in <reports>, or accept the FAIL …`; with one, the span's owner, `resume the §7.2 gate span after the fix: …`; both by value in Contract §4.1. A committed factory report is compared by ANCESTRY (`<sha>..HEAD`), NEVER by time.
   `next --copy` prints the report, then puts the command on the clipboard (`copy_to_clipboard`: `pbcopy`, or `wl-copy` then `xclip`; its output to `DEVNULL`, NEVER a pipe) and says `copied: <command>` on stderr; `next --command` prints the command alone; NEITHER runs it, a step with no command or a failed copy is a `RuntimeError` (exit 2), NEVER a silent success, and no test reaches a real clipboard tool.
   A scoped build's gated stems are the planned ones, then `rerun_stems(project_dir)`, the
   `gates_rerun` list of `.ai/SCOPE.json` (absent → `[]`). Each rerun entry is marked
   ` (rerun: §7.2 changed)`. An ill-formed file is `ValueError` `.ai/SCOPE.json ill-formed: <why>`:
   the gates stage reads not done with that evidence, and `next` still exits 0, NEVER a crash.
   Tests (one test per case, every fixture by value): the thirty-three properties of Contract §4.1 and
   §4.4's 1, by property (names are not prescribed), each lettered sub-item its own case.
   *Carry:* §4.1 1–33; §4.4 1
   *Carry:* §8.2 1
   `@produces: DeltaConsole/cycle.next_step` `@produces: DeltaConsole/commands.cycle_next`

4. **M4 - Role Sessions `session` (Covers Contract §4.2 + §4.4).** Author `delta_console/roles.py`
   and the top-level `session <role>` subcommand, added to `delta_console/commands/cycle.py` (§4.4:
   `registry.command("session", …)`, `_cmd_session`). `deltactl session <role>` per §4.2: `persona_path(root, role)` (`<root>/blueprints/personas/<file>`;
   a satellite's branch below) is the one place a persona path is built: `session_argv` and
   `available_roles` read it. The role constants and helpers live in `roles.py`, NEVER in `cli.py`,
   `commands/cycle.py` or Core's `session.py` (which holds only the three `.delta/session.json` functions); `roles.py`
   imports `SHELL_GUARD_VAR` from Core's `framework.py`, never a second constant, and
   `preconditions_path`, `missing_review_givens`, `missing_satellite_givens`, `uncommitted_givens` and `uncommitted_records` from M3's `cycle.py`,
   NEVER defining its own: the review's preconditions are `<root>/.ai/reports/PRECONDITIONS_<build>.md`.
   The architect of a satellite: NO `console` role (`deltactl session console` refused as an open role with no `--project`); `session_satellite(root, role, *, build, project)` (`session`'s `--project` is a checkout PATH, for the architect and an open role only, NEVER a build name: every other built-in role is refused it, and a `--project` naming no directory where `<root>/data/<it>` exists is refused with Core's `did_you_mean_build` hint; Core's resolver NEVER touches `--project`, so it reaches `_cmd_session` as given, `~` included, and this milestone NEVER edits Core's resolver; `--build` → the build's `satellite_root`; both → `ValueError` `not both`), and a `satellite=None` parameter on `persona_path` (`<satellite>/blueprints/personas/PROJECT_<ROLE>.md`, the architect's `PROJECT_ARCHITECT.md`), `session_argv` (missing persona → `FileNotFoundError` naming it and the roles the checkout offers) and `session_cwd` (the satellite); `architect --build` starts only when the next owner is `PROJECT_ARCHITECT` on a satellite build, `ARCHITECT` otherwise; bare `architect` stays the Framework Architect; before any session starts and after every refusal (`_cmd_session` computes `session_satellite`, `session_cwd`, `session_argv` and `session_stage_prompt` FIRST, so a refused session prints no banner), `architect` ALONE prints to stderr `Framework Architect (framework) — <cwd>` or, routed to a satellite, `Project Architect (satellite) — <cwd>` (the home written `~`), and with NEITHER flag a second line, `For a satellite's Project Architect: --project <satellite checkout>, or --build <satellite build>`.
   An open role (a name NOT in `SESSION_PERSONAS`; the `role` argument is NO argparse `choices` list, and the console NAMES no open role): `OPEN_ROLE_FORM` is checked BEFORE any path is built and before the `--project`-names-a-build refusal, which comes before every other; an open role NEVER gets `DELTA_SHELL_GUARD=off`, a stage prompt, a banner or `--build`; a built-in name NEVER resolves to a checkout's `PROJECT_<ROLE>.md`.
   The stages a session starts for:
   `--plan <build>` and `--build <build>` mutually exclusive (argparse), and `--ad-hoc` NEVER with `--plan`, nor with `--build` for the reviewer or the architect (each a `ValueError`, `--ad-hoc starts no stage`): `--plan <build>` (reviewer only; refused with no plan, then once the build has
   started, then, on a satellite build, while `review_brief` is absent; a satellite build's prompt is
   `satellite_plan_review_prompt`), `--build <build>` (reviewer: the Mode-2 review, refused until M3's `missing_review_givens`
   is empty, the preconditions and each `anchors.record_path` record, or on a satellite build
   `missing_satellite_givens`, and M3's `uncommitted_givens` too (`<path> (not committed)`; `--plan` refuses an uncommitted brief likewise), its prompt `satellite_review_prompt`; every reviewer session runs at
   the framework root, a satellite's too, its prompt's absolute paths reaching the satellite, and a satellite build's
   review ALONE adds, BEFORE `--append-system-prompt` and NEVER last, `--add-dir <satellite> --allowedTools Edit(/<satellite>/.ai/reports/**)` (`reviewed_satellite`); architect: only on the PA's step, with
   prompt `Build <build> (data/<build>), stage '<stage>'. Your step: <action>.`) and `--ad-hoc`; a
   bare reviewer is refused while its session build has a review due; `integration --build
   <build>` runs in the build and starts only on the gates step (the same `step_prompt`), and `--ad-hoc` starts it bare. A refusal on another owner's step (architect `--build`, factory or satellite, and `integration --build`) is `the next step on <build> is not the <Framework Architect|Project Architect|Integration Engineer>'s:` then `render(cycle)[-2:]` each indented two spaces (`Next — <owner>: <action>` and the command), integration's then `For other integration work, pass --ad-hoc.`: owner, ACTION and command, NEVER the owner and command alone. `integration` and `coding` take `--build <build>` as where they run (`session_cwd(root, role, build, satellite)`; `coding --build --ad-hoc` and `integration --build --ad-hoc` start bare). `_cmd_session` passes `build=args.build` and `ad_hoc` to `session_stage_prompt`, and appends a non-None prompt as the last argv element. Every review prompt names the
   report to write, `<prefix>_<build>.md` (`AR_MODE1_PREREVIEW` for a plan review, `AR_MODE2_BUILDREVIEW` for a build review, M3's prefixes) or the first free `_r<n>` (n ≥ 2), never an existing one,
   under the satellite for a satellite build.
   `coding --build <build>` appends the BUILD's `blueprints/personas/CLAUDE_CODING_AGENT.md` (the file the Foreman appends), refused when the build lacks it; bare `coding` the root's.
   Tests (one test per case, every fixture by value): §4.2's (1)–(11) and 12–34 and §4.4's 2, by
   property (names are not prescribed), each lettered sub-item its own case; each role helper
   defined in `delta_console.roles` (a callable's `__module__`) and none in `cli.py`, `session.py`
   or `delta_console.commands.cycle`, where `_cmd_session` is defined.
   *Carry:* §4.2 (1)–(11); §4.2 12–34; §4.2 [A checkout's own role (an open role).] 1–4; §4.4 2
   *Carry:* §8.2 1
   `@produces: DeltaConsole/commands.cycle_session_stage`

5. **M5 - Retrospective Harvest `harvest` (Covers Contract §4.3 + §4.4).** Author
   `delta_console/harvest.py` and the top-level `harvest` subcommand, added to
   `delta_console/commands/cycle.py` (§4.4: `registry.command("harvest", …)`, `_cmd_harvest`), per §4.3. `harvest_retrospective(text, build)` reads each
   `## Milestone N - Title` entry's three sections (any other `## ` heading closes the entry, and
   what follows it is no milestone's until the next `## Milestone`): `Assumptions & Spec Gaps` (five bold labels;
   `What I did` opens a declaration; an indented line continues a label, and a non-blank line that
   is neither a label nor indented ENDS it, so a later indented line joins NO label (a blank line
   ends nothing); a label repeated in one
   declaration is JOINED to its earlier value by one space, NEVER overwriting it), `Future Improvements` (one
   item per bullet; a line `_LABEL_RE` matches, `-   **What I did:** x` included, is NEVER a bullet: `_LABEL_RE` is checked first) and `Operator Review Requested` (one item). `Declaration` with `summary`
   (`fields.get("What I did", "")`: `""` for a declaration another label opened, NEVER a `KeyError`),
   `proposal`, `parent_refs` and `key`; `render_report`; `append_backlog` (the header when absent,
   naming each of the six disposition labels literally (`amended <commit or #N>`, `declined: interior — <why>`, `declined: stated — <where>`, `declined: moot — <commit>`, `deferred: leaf — <defect>`, `deferred: decision — <what>`) and NO role, rows `open`, never a row the file already holds or an earlier item of the same harvest added; a held row splits on unescaped `|` only, and an item and a held row are keyed by ONE function of the cell as written (`\|` unescaped, first 80 characters), NEVER the escaped cell's prefix, so a
   rerun over a summary holding `|`, or opening with 200 of them, adds none). Defaults
   `<root>/.ai/reports/DECLARATIONS_<build>.md` and `<root>/.ai/DECLARATION_BACKLOG.md`, where
   `<root>` is the satellite for a satellite build (Core's `build_records.satellite_root`), never the
   framework root; `--no-backlog`. A `--retrospective` path's build is the resolved file's
   (`.resolve().parent.parent.name`), so a relative `.ai/RETROSPECTIVE.md` names it. The status
   line is literally `harvested <n> item(s) from <source>: <d> declaration(s), <f>
   future-improvement(s), <r> operator-review request(s); <p> name a parent symbol` (a gate step
   may read it). Do NOT write into the build.
   *Settled:* which line ends a label's or a bullet's continuation, in a layout the coding persona's
   retrospective form never writes, is the builder's: only the harvested cell's text differs. Any
   reading that keeps the cases below is accepted without a declaration.
   Tests (one test per case, every fixture by value): the eight properties of Contract §4.3 and
   §4.4's 3, by property (names are not prescribed).
   *Carry:* §4.3 1–8; §4.4 3
   *Carry:* §8.2 1
   With Cycle's three commands present, Core §4.1's cases
   run over them: the cwd-relative `data/<b>` `--build`, each handler replaced, and the retired `--project` (Core §4.1 (5)), over `next`
   and `harvest` only (`session integration --project` is §4.2 (9)'s refusal, by its own handler, never
   Core §4.1 (5)'s); and the subcommand-flag case (1) over `session`, `next` and
   `harvest`.
   `@produces: DeltaConsole/harvest.harvest_retrospective` `@produces: DeltaConsole/harvest.append_backlog`
   `@produces: DeltaConsole/commands.cycle_harvest`
