# Strategic Directive: DeltaConsoleRelease — Contract

## 1. Project Goal

**DeltaConsoleRelease** — a satellite's promotion, release and publication: `promote satellite`,
`promote release` and `promote publish` ($0); and a framework repository's in-place promotion,
`promote framework` ($0), which promotes a factory build the way a satellite is promoted. Third directive in the **Core →
Promote → Release → Cycle** chain; its command module adds five leaves to the `promote` group
through DeltaConsoleCore's command registry.

A satellite (the console, todo-cli, deltatui) is promoted from its closed build the way the
framework is: the build's code replaces the repository's. A satellite keeps one path, so a
promotion is one commit on the satellite's working branch, not a new repository. A published
history is a second branch: one commit per release, each from a promoted tree filtered to its
`publish = true` paths, with the previous release commit its only parent. The three are separate
commands. **`promote satellite` and `promote release` do git and file work only:** no suite, no
install, no container and no venv. The satellite checks its own promoted tree between them, as
its persona says. **Neither of them ever pushes.** **`promote publish` is the one push:** the
Operator runs it, and it sends exactly the release branch and one tag to a named remote. No other
command runs it.

**Cross-directive contract.** DeltaConsoleRelease is built **after** Core/Promote, on
the same repo. Its own command module, `delta_console/commands/release.py`, adds its five
subcommands to the `promote` group: its `register(registry)` asks for the group with
`registry.group("promote")`, which returns DeltaConsolePromote's group or creates it, so Release
never depends on Promote's module registering first (DeltaConsoleCore §4.1). Its handlers live in
that module and reuse Core's `main`, error boundary and `resolve_framework_root`. Every name it
takes from another directive (Promote's manifest checks, run-state test, carve, wire and step
runner; Core's build-record readers, layout check and carried-path comparison) is listed by
value, with its producer, in §8.2, and it redefines none of them. It adds no new error-boundary
or root-resolution logic.

## 2. Target Scope

Four subcommands of the `promote` group, registered by `delta_console/commands/release.py`
(§5.1):
`promote satellite` (a satellite's promotion commit, §4.2), `promote release` (its release
branch, §4.3), `promote publish` (the Operator's push of a release, §4.4) and `promote framework`
(a framework repository's promotion commit, in place, §4.5), all $0. Runtime
dependencies: **`rich`** + stdlib only.

## 3. Implementation Strategy

Two `rich`-free modules, `delta_console/satellite.py` (§4.1–§4.4), pure apart from `git`
subprocesses and file reads and writes, and `delta_console/inplace.py` (§4.5), which adds
DeltaConsolePromote's wire, with rendering in `delta_console/commands/release.py`, mirroring
Promote's module ↔ command-module split. Each
command plans first, refusing before any write, and then applies the plan.

## 4. Bounding Box Constraints

The five commands extend the CLI shell, the error boundary, `resolve_framework_root` and the
command registry that DeltaConsoleCore builds, and the `promote` group, which DeltaConsolePromote's
module and this directive's each ask the registry for.

### 4.1 The Satellite Manifest (`delta_console/satellite.py`)

**Constants:** `SATELLITE_TABLE = "satellite"`; `_SATELLITE_KEYS = frozenset({"threshold",
"branch", "release", "claims", "published_branch", "name", "license", "release_remote"})`; `_DEFAULT_BRANCH = "main"`; `_DEFAULT_RELEASE = "release"`;
`_DEFAULT_CLAIMS = ("README.md",)`; the claim kinds `CLAIM_PATH = "unpublished path"`, `CLAIM_TAG
= "tag not on the release branch"` and `CLAIM_HOME = "home path"`; the trailers
`PROMOTED_BUILD_TRAILER` (DeltaConsolePromote §4.2.2's, imported), `PROMOTION_COMMIT_TRAILER =
"Promotion-Commit"`,
`RELEASE_SOURCE_TRAILER = "Release-Source"`, `SOURCE_COMMIT_TRAILER = "Source-Commit"`
(DeltaConsoleCore §4.5 writes it) and `PLAN_SOURCE_TRAILER = "Plan-Source"`; `_GIT_TIMEOUT = 60`; `_PUSH_TIMEOUT = 300`, for
`ls-remote` and `push`, which reach a remote.

**The manifest** is `hard-assets.toml` at the satellite's root: DeltaConsolePromote §4.3's `[[rule]]`
array, parsed by Promote §4.3's rule checks (`parse_rules`, which `load_manifest` also calls), first match wins, plus a
top-level `[satellite]` table.
- `[satellite]` keys: `threshold` (required: `<path>#<heading>`, where the release threshold is
  recorded; printed, never judged), `branch` (the working branch, default `main`) and `release`
  (the release branch, default `release`). Each is a non-blank string, and `branch` and `release`
  differ. `claims` (optional) is a non-empty list of non-blank paths relative to the repository
  (no leading `/`, no `..` segment): the published files `promote release` reads for its claims
  list. Absent, it is `_DEFAULT_CLAIMS`, `("README.md",)`: a manifest with no `claims` has
  `manifest.claims == ("README.md",)`, never `None`, and a stated list is kept as a tuple. `published_branch` (optional,
  a non-blank string) is the remote branch `promote publish` writes the release branch to; it
  defaults to the value of `release`. `name` (optional, a non-blank string) is the distribution's
  name, which `promote framework` (§4.5) writes in place of the root's directory name. `license`
  (optional, a non-blank string, an SPDX expression such as `"Apache-2.0"`) is the licence
  `promote framework` writes into the root `pyproject.toml`; absent, `manifest.license == ""`.
  `release_remote` (optional, a non-blank string) is the one remote `promote publish` (§4.4) may
  push to; absent, `manifest.release_remote == ""` and any remote the repository holds is taken.
- **The satellite profile.** A rule is build-owned (`promote = "drop"`, `source = "build"`: the
  build's copy wins, and a path only the repository holds is deleted) or repository-owned
  (`promote = "carry"`, `source = "parent"`: the repository's copy stays, and the build's copy
  never enters, even where only the build holds the path). `archive`, `exclude` and every other
  pairing are refused. Every rule states `publish`: `true`, `false` or `"plan"`
  (DeltaConsolePromote §4.3's `PUBLISH_PLAN`), which §4.3 publishes from the build's plan
  commit.
- `SatelliteManifest(rules, threshold, branch="main", release="release", claims=None,
  published_branch="", name="")`; on construction an empty `published_branch` becomes `release`,
  and `claims=None` becomes `_DEFAULT_CLAIMS`.
  `parse_satellite_manifest(text)` raises `ValueError` for invalid TOML, a top-level key other
  than `rule` and `satellite`, no `[satellite]` table (`not a satellite's manifest`), an unknown
  `[satellite]` key, a blank value, no `threshold`, `branch` equal to `release`, a `claims` that is
  not a non-empty list of non-blank strings or names an absolute or `..` path, a rule without
  `publish` (`rule <n>: a satellite rule must state publish`), and a rule outside the profile,
  each naming `rule <n>`. `load_satellite_manifest(repo)` reads the working tree's file
  (`FileNotFoundError` when absent); `manifest_at(repo, commit)` reads it as a commit holds it
  (`git show <commit>:hard-assets.toml`). `build_owned(rule)` is `rule is not None and
  rule.promote == "drop"`.
- A framework repository promoted in place (§4.5) holds the same manifest, `[satellite]` table
  included. Promote §4.3's `load_manifest` reads its rules and leaves the table to this section.

`@produces: DeltaConsole/satellite.manifest`

### 4.2 Command: `promote satellite`

**`promote satellite --build <build> [--repo <path>] [--dry-run] [-y] [--framework-root]`.**
`--repo` is resolved as it is parsed, and defaults to the current directory's git top level
(`git rev-parse --show-toplevel`), through one resolver the three commands share,
`_satellite_repo(repo: Path | None) -> Path` in `delta_console/commands/release.py`, which each
handler calls; a handler NEVER falls back
to the current directory itself.
`plan_promotion(framework_root, build, repo) -> SatellitePromotion` checks, in this order, and
raises (`ValueError`, or `FileNotFoundError` for a missing manifest) before any write:
1. `build` is a name directly under `<framework root>/data/`, never a path: one that is empty,
   `.` or `..`, or holds `/`, is refused, and so is a name with no directory there (`no build
   <build> under <framework root>/data/`), each a `ValueError`.
2. The build's satellite (`satellite_root`, DeltaConsoleCore §4.2.1) exists and resolves to the
   repository: `not a satellite build` when it records no `.ai/source_root`, `was built from
   <other>` otherwise.
3. The repository's manifest loads under the profile.
4. The repository is on its working branch (`is on <x>, not its working branch <branch>`) and
   clean but for untracked files under repository-owned paths. `git status --porcelain -z
   --untracked-files=all` is read entry by entry, never as quoted lines. A tracked path modified,
   staged, deleted or renamed is refused (`is not clean: <entries>`, each as `XY <path>`). An
   untracked file no rule classifies is refused (`is not clean: untracked, and no rule of
   hard-assets.toml classifies: <paths>`), and so is one under a build-owned path (`is not clean:
   untracked under build-owned paths: <paths>`). An untracked file under a repository-owned path
   is allowed: the plan holds it in `untracked`, sorted, and the carry never writes or stages it.
5. A working-branch commit carries `Close-Packet: <build>`; the newest such commit is the close
   packet. One that also carries `Superseded-By` is refused, naming the build that superseded it.
6. The build's tracked files are committed (`git status --porcelain --untracked-files=no`).
7. Every path of both trees is classified: the repository's tracked paths, and the build's
   tracked paths minus run state (`is_build_run_state`, Promote §4.2.2, which never carries and is never
   classified). Each unclassified path is named, with `(repository)` or `(build)`.
8. Every `Source-Commit` the build's plan commits record, synthesis and hand-edit alike, names a
   commit of the repository that is an ancestor of its HEAD (`the plan commit <stem or commit,
   12> records Source-Commit: <sha>, which is not an ancestor of <repo>'s HEAD`).
9. **The layout check** (DeltaConsoleCore's `delta_console/layout.py`) passes on the build. The
   directives are the repository's `.ai/_directives/*.contract.md` at the build's plan source
   (`read_plan_source`, below), or at the repository's HEAD when there is none, read from git
   objects by `read_contracts(repo, commit)`, never from the working tree, and passed to
   `read_layout(contracts)`. With `tracked = tracked_files(build_dir)`,
   `coverage_violations(layout, tracked)` and `boundary_violations(build_dir, layout, tracked)`
   give the findings, each one line. Any finding refuses: `the layout check fails for <build>
   against the directives at <sha, 12> (<n> finding(s)): <findings>`, the first eight findings
   joined by `; `, then `; … <m> more` when there are more. A layout with no owned path, from
   directives that hold no §8.1, finds nothing.
10. **The carried paths are unchanged.** In a seeded build (one holding `.ai/carried`,
    DeltaConsoleCore's seed), each line `<git blob id>  <path>` names a file whose `git
    hash-object` in the build equals the blob id. Core's `carried_changes(build_dir)` gives each
    path that differs, and `<path> (missing)` for one the build lacks; any refuses: `carried
    path(s) changed in <build> since its seed: <paths>`, joined by `, `. A build with no
    `.ai/carried` has no carried paths and passes.

Refusals 9 and 10 are `plan_promotion`'s alone: `plan_carry_into` and §4.5 never run them. A dry
run runs both, so it refuses as the live run would.

Then, for each build-owned path: one the build holds and the repository does not is **added**;
one both hold is **unchanged** when the two are the same, else **replaced**; one only the
repository holds is **deleted**. Two files are the same when their bytes and their executable bit
agree, and a link is the same only as a link with the same target text. A repository-owned path
is never written. The plan also holds:
- the build's HEAD;
- the close-packet commit;
- `planned_from`: each `plan: <stem>` synthesis commit of the build (a subject with no space
  after `plan: `), oldest first, with its `Source-Commit` value or `None`;
- `plan_source` and `plan_source_why`: `read_plan_source(repo, build_dir)`'s result (below);
- `gates`: each `<repo>/.ai/reports/GATE_<stem>_<build>.md`, sorted, with its `gate_result`, a
  `FAIL` with an `accepted_fail` reason read `FAIL (accepted by the Operator: <reason>)`
  (DeltaConsoleCore §4.2.1);
- `untracked`: refusal 4's allowed untracked files, less every record the plan writes (below);
- `records`: the build's records (below), set by `plan_promotion` after refusal 10, never by
  `plan_carry_into`, so §4.5's promotion has none (`None`).

**The build's records.** A satellite keeps the milestones its build was made from and the coding
agent's retrospective, which its reports cite, under `RECORDS_DIR = ".ai/reports/builds"`.
`plan_records(build, repo, build_dir, manifest) -> BuildRecords(build, repo, directory, added,
unchanged)` reads, from `git ls-tree -r -z HEAD -- .ai/milestones .ai/RETROSPECTIVE.md` in the
build (the committed files, never the working tree), every blob `.ai/milestones/<name>.md` directly
under `.ai/milestones/` and `.ai/RETROSPECTIVE.md` (a link, a nested file or another suffix is no
record), each with its bytes (`git cat-file blob`), as `<RECORDS_DIR>/<build>/<name>`, sorted, each
written `0o100644`. It refuses, before any write:
- **a published destination:** a destination no rule of the manifest classifies, or whose first
  matching rule is not `promote = "carry"`, `source = "parent"`, `publish = false`: `the records
  of <build> would not stay private: the first rule of hard-assets.toml for <paths> is not promote
  = "carry", source = "parent", publish = false`. A destination under no rule is refused here, at
  plan time, never committed for `promote release` to refuse later;
- **a destination with other bytes:** a path the repository's working tree holds that is not a
  regular file with the same bytes: `<repo> already holds other bytes at <paths>: a build's
  records are never rewritten`.

In each, `<paths>` is every destination the refusal holds, sorted, joined with `, `, never the
first alone; the first refusal is checked over every record before the second.

A destination holding the same bytes and tracked is `unchanged`; every other record is `added`.
`BuildRecords.summary()` is `none` when the build has no record, else `<a> file(s) under
<directory>`, followed by `, <u> already there` when any is unchanged. `write_carry` writes each
added record after the carry, so `apply_promotion` stages and commits them with it.

`plan_promotion` reads the bytes, executable bit or link target of every added and replaced file
into the plan (`CarryFile(path, data, mode)`, `mode` `0o100644`, `0o100755` or `0o120000`).

**The seam §4.5 reuses.** Refusal 1 is `build_dir_of(framework_root, build) -> Path`. Refusals 4–7
and the plan are `plan_carry_into(build, repo, build_dir, manifest, build_paths, read) ->
SatellitePromotion`: `build_paths` are the build's paths as the repository would hold them, and
`read(path) -> CarryFile` gives each one's content as it would be written. `plan_promotion` passes
the build's tracked paths minus run state, each read as it is. The plan holds the
repository it writes into (`repo`), which `write_carry(plan)` and `apply_promotion(plan)` read. `plan_carry_into` fills every field
of the plan but `plan_source` and `plan_source_why`, which it leaves `None` and `""`; each caller
sets them, and applies refusal 8, with `read_plan_source(repo, build_dir)` after it.

`SatellitePromotion` gives:
- `triage()`: every deleted and replaced path, one line each (`delete  <path>`, `replace <path>`),
  sorted by path, with no parsing of any language;
- `summary()`: `<a> added, <r> replaced, <d> deleted, <u> unchanged`;
- `message()`: the commit message:

```
promote: <build>'s build-owned paths

Build: <build>, HEAD <sha>.
Planned from: <stem> <sha or "not recorded">, ….   ("not recorded" alone when there is none)
Gates: <report> <result>; ….                       ("none recorded" when there is none)
Close packet: <sha>.
Threshold: <threshold>.
Carried: <summary>.
Records: <records summary>.                        (only when the plan holds records)

Plan-Source: <sha>                                 (only when read_plan_source gives one)
Promoted-Build: <build>
```

**The plan source.** A hand-edit is any other `plan: ` commit of the build: a subject holding a
space after `plan: `, whose first word need not be a planned stem (`plan: Release, <build> plan
review rows R1-R10` is one; Core §9). It may record `Source-Commit: <sha>`, written by the architect: the directive commit whose amendments it
brings into the plan. `plan_source(planned_from, hand_edits=(), is_ancestor=None) -> tuple[str |
None, str]` starts from the synthesis commits: `(None, <why>)` when there is none (`the build has
no plan: commit`), one records no `Source-Commit` (`<stems> records no Source-Commit`), or two
differ (`the plan commits read different commits (<stem> <sha, 12>, …)`). Otherwise their one
commit is the source, and each of `hand_edits` (`(<commit, 12>, <Source-Commit>)`, oldest first)
moves it to its own commit when `is_ancestor(source, sha)`; one that does not gives `(None, the
hand-edit <commit> records Source-Commit: <sha, 12>, which does not descend from <source, 12>)`.
A hand-edit without the trailer is not listed and changes nothing. `read_plan_source(repo,
build_dir)` reads both lists from the build's log, applies refusal 8, and calls `plan_source`
with `git merge-base --is-ancestor` in the repository. The promotion commit carries
`Plan-Source: <sha>`, so a release never reads the build, which may be deleted.

`apply_promotion(plan) -> str` writes from the plan alone, through `write_carry(plan) ->
list[str]`: it deletes each deleted file (and each directory that leaves empty), writes each added
and replaced file with its mode or link, and returns the paths it touched. It then stages
exactly those paths, each a `:(literal)` pathspec, never a glob (`git add -A
--pathspec-from-file=- --pathspec-file-nul`); with no touched path it runs no `git add` at all,
since `git add -A` given an empty pathspec list stages the whole tree, untracked files included.
It commits with
`git commit --allow-empty -F -`, so a build identical to the repository still records its
generation. It returns the commit's SHA. The message is `promotion_message(build, build_head,
planned_from, gates, close_packet, threshold, summary, source)`, which `SatellitePromotion.message()`
calls with its own fields, `summary()` and `plan_source`, and the keyword `records`, its
records' `summary()` (`None` when the plan holds none); it writes `Plan-Source: <source>` when
`source` is not `None`, and the `Records:` line when `records` is not `None`.

**The command:** it prints the build, repository and branch, the threshold (the line
`Threshold: <threshold> (the Operator's call)`), the build's HEAD and the close packet, the plan source (`plan source <sha> (Plan-Source)`,
or `no Plan-Source: <why>; a release publishes the publish = "plan" paths as the promotion holds
them`), then `Triage: <n> file(s) the carry deletes or
replaces under build-owned paths` with the triage lines; when `untracked` is not empty, `<n>
untracked file(s) under repository-owned paths, never staged:` and a line `left untracked <path>`
for each; then `carry: <summary>`, and, when the plan holds records, `Records: <records summary>`
and a line `  record <path>` for each added record. `--dry-run` stops there, `dry run — nothing written`, exit 0. A live run asks `Promote <build> into <repo>?
[y/N]` unless `-y`; without `-y` in a non-interactive environment it raises (`Refusing to promote
in a non-interactive environment without -y/--yes`), and a declined prompt raises `Aborted by
user`. It ends with the commit's SHA and the line `Next: the satellite's own check on the promoted
tree (its persona names it), then deltactl promote release --tag <tag> --repo <repo>`.

**Promoting the console itself.** The handler imports every module it uses, and `plan_promotion`
reads the manifest, both file lists and every carried file's bytes, before the first write. From
`apply_promotion` on, only file writes, `git` subprocesses and printing run, and no
`delta_console` module is imported, so replacing `delta_console/` under the running process loads
nothing of the build's.

**Negations:**
- Do NOT promote a build that fails the layout check or whose carried paths changed (refusals 9
  and 10), in the dry run or the live run; do NOT read the layout from the working tree's
  directives when the build has a plan source.
- Do NOT let the carry write a repository-owned path, or a build's run state, but for the build's
  records, written only under `.ai/reports/builds/<build>/` and only where the first rule is
  repository-owned and unpublished.

**`promote records --build <build> [--repo <path>] [--dry-run] [--framework-root]`.** The same
records, committed alone, for a closed build that is never promoted and as the backfill for one
promoted before its records were kept. `plan_records_commit(framework_root, build, repo) ->
RecordsCommit(records, branch, close_packet)` refuses, in this order: refusals 1, 2 and 3 above;
a repository not on its working branch (`is on <x>, not its working branch <branch>`); refusal 5;
then `plan_records`'s; then no record to add (`nothing to add: <repo> already holds the records
of <build> under <directory>`, or `nothing to add: <build> has no committed milestones or
retrospective`). `apply_records(plan) -> str` writes the added records, stages each as a
`:(literal)` pathspec, and commits those paths alone (`git commit -F - -- <pathspecs>`, so any
other staged change stays staged and out of the commit) with the message `Add the milestones and
retrospective of <build>`; it returns the commit's SHA. The command prints `Build:`,
`Repository:`, `Working branch:` and `Close packet:` lines, then the records as `promote
satellite` prints them; `--dry-run` stops there, `dry run — nothing written`, exit 0; a live run
ends `Committed: <sha>`.
- Do NOT import a `delta_console` module, or read the build, after the first write of a promotion.

`@produces: DeltaConsole/satellite.promotion`
`@produces: DeltaConsole/commands.release_satellite`

### 4.3 Command: `promote release`, and the claims list

**`promote release (--tag <tag> | --docs) [--repo <path>] [--commit <sha>] [--dry-run]
[--framework-root]`.** Exactly one of `--tag` and `--docs` (an argparse mutually exclusive group,
required: neither, or both, exits 2); `--docs` is the docs release (below).
`--repo` as for `promote satellite` (§4.2); `--commit` defaults to the working branch's tip,
`refs/heads/<branch>`, NEVER `HEAD` (a detached HEAD behind the tip still releases the tip). The leaf carries the
registry's `--framework-root` and never resolves it: `release` reads only the satellite. The branch names come
from the working tree's manifest. `plan_release(repo, tag, commit=None) -> Release` raises
`ValueError` before any write for:
- a tag that starts with `-` or fails `git check-ref-format refs/tags/<tag>`, or that exists;
- the release branch checked out (`has <release> checked out`);
- a commit `C` that does not resolve, or is not on the working branch;
- no promotion behind `C`: `P`, the first commit of `git log --first-parent C` carrying
  `Promoted-Build` (`C` itself included), so a merged side branch's trailer never stands in. `P`
  is a satellite's promotion commit (§4.2) or a framework's carry commit (DeltaConsolePromote
  §4.4), read by its trailers alone, never by its subject;
- **a build-owned change since `P`:** a path of `git diff --name-only --no-renames P C` that is
  build-owned under `P`'s manifest **or** `C`'s (`manifest_at`), each named (`build-owned path(s)
  changed since the promotion <P> (<build>): <paths>`). A rename is checked on both its paths, and
  a manifest edit cannot reclassify a path into release;
- **a root release after a publish:** no local release branch, while a remote-tracking ref of
  the published branch, `refs/remotes/<remote>/<published_branch>` for any remote of `git
  remote`, is at a commit carrying `Release-Source` or `Docs-Source` (`<release> has been published: <ref> is at
  <sha>, a release commit, …; a fix is the next version: restore <release> from it (git branch
  <release> <ref>) and release again`). Local refs only: no remote is read. A remote-tracking ref
  of a working branch carries no `Release-Source`, so a backup of the working record never
  blocks a first release;
- `C` already released: a commit of the release branch whose `Release-Source` is `C`;
- **a release behind the last:** the release tip's `Release-Source`, or on a docs release's tip
  its `Docs-Source`, is not an ancestor of `C` (`a release only moves forward`); a tip carrying
  neither is refused as not made by this command (`carries no Release-Source or Docs-Source: it
  was not made by promote release`). A docs release's `Docs-Source` never makes `C` released:
  after a docs release of `C`, a tagged release of `C` is made, its parent the docs commit;
- a path of `C`'s tree no rule of `C`'s manifest classifies;
- **a plan source not behind the promotion:** `P` carries `Plan-Source: <S>`, and `S` is not a
  commit of the repository, or not an ancestor of `P` (`the promotion <P, 12> records Plan-Source:
  <S>, which is not an ancestor of it: its directives cannot be published`);
- **nothing to publish:** no published path (below), or the filtered entries equal the release
  tip's (`git ls-tree -r --full-tree`), `nothing to release`;
- **a tag the released version contradicts:** `C`'s `pyproject.toml` (`git show
  <C>:pyproject.toml`, `tomllib`, never the working tree) states a string `[project].version`
  that is not the tag less one leading `v` (`the tag <tag> releases version <tag less v>, but
  pyproject.toml at <C, 12> says [project].version = '<version>': bump one of them`). With no
  `pyproject.toml` at `C`, or no `[project].version` in it, nothing is checked; a file that is not
  valid TOML is refused, naming it. A docs release has no tag and is never checked;
- **a claims file not published:** `C`'s manifest states `claims`, and a file it names is not a
  published path of `C` (`claims file(s) not published at <C, 12>: <files>`).

`Release(repo, tag, branch, release, commit, promotion, build, entries, tip, claims=[],
claims_unread=[], plan_source=None, plan_entries=0, plan_note="")`. `entries` are `C`'s `git
ls-tree -r -z --full-tree` entries whose path a `publish = true` rule (exactly `True`) of `C`'s
manifest classifies, then the **plan entries**: the entries of `S` (or of `P` when `P` carries no
`Plan-Source`) whose path a `publish = "plan"` rule of `C`'s manifest classifies; a path of that
tree no rule classifies is not published. So a directive amended after the plan is released as the
plan read it, and one written after the plan is not released, until a build planned from it is
promoted. `plan_source` is `S`, `plan_entries` how many entries the plan rule took, and
`plan_note`, when there are plan entries and no `S`, is `the promotion <P, 12> records no
Plan-Source: the publish = "plan" paths are published as it holds them`.

**The claims list.** `plan_release` reads, never from the working tree, each file of `C`'s
manifest's `claims` (or `_DEFAULT_CLAIMS`) that is a published path, from the commit it is
published from (`C`, or the plan entries' commit), and lists every
reference in it to something the published tree does not hold. A default `README.md` that is not
published at `C` adds `README.md: not in the published tree of <C, 12>; no claims read` to
`claims_unread`, never a refusal. `Claim(file, line, token, kind)`, frozen, with `render()` =
`<file>:<line>: <token> (<kind>)`; one per token and kind, in the order of the file's lines and,
within a line, of where each token starts. A `CLAIM_HOME` claim takes its place by where its
reported token starts, never after the line's other claims; a token that is both a path claim and
a tag claim lists the path claim first.
- **Tokens** (`claim_tokens(line)`): each whitespace-separated word of a backtick span, and each
  Markdown link target, inline (`](<target> …)`) or a reference definition (`[x]: <target>`), each
  normalized: a URL (holding `://`, or starting `mailto:`) is no token, whole; otherwise a
  `#fragment` is dropped and every leading `./` and every trailing `/` stripped; empty is no token, and a repeated token in a line counts once. Plain
  prose, a heading and a fenced block's lines offer no token except through a span or a link.
- **`CLAIM_PATH`:** the token equals a path tracked at `C` (`git ls-tree -r --name-only
  --full-tree C`), or a directory prefix of one, that the published tree lacks: a file whose
  first matching rule is `publish = false`, or a directory holding no published file. A directory
  holding a published file is never listed, whatever else it holds.
- **`CLAIM_TAG`:** the token equals the name of a repository tag whose commit (peeled) is not in
  the release tip's history; with no tip, every tag. `<tag>` cannot be one: plan refusal 1 refuses
  an existing tag. A tag named in plain prose is the satellite's release check's to find.
- **`CLAIM_HOME`:** anywhere in a line, not only in a token, the running user's real home
  (`Path.home()`) followed by a character that cannot continue a path name (not a word
  character, `.` or `-`); the reported token runs to whitespace, a backtick, `)`, a quote or `<`
  / `>`, without trailing `.,;:`, and one repeated in a line is one claim, as a token is. A `~/` path, and a placeholder such as `/Users/<you>/`, is never
  one.
- `Release.claims_summary()` is `no references outside the published tree` with no claim, else
  `<n> reference(s) outside the published tree`.

Its `message()`:

```
release: <tag>

The promotion of <build>, released from <C, 12 characters>.

Promotion-Commit: <P>
Release-Source: <C>
Plan-Source: <S>                                    (only when P carries one)
```

`apply_release(plan) -> str` builds the tree in a temporary index (`GIT_INDEX_FILE`, `read-tree
--empty`, `update-index -z --index-info`, `write-tree`), makes the commit with `git commit-tree`,
whose only parent is the release tip (none for the first release), moves `refs/heads/<release>`
with `git update-ref refs/heads/<release> <new> <old>`, `<old>` the tip it read, or 40 zeros on a
first release, so a release ref made or moved since the plan fails the update and no ref is
written; then makes the annotated tag `git tag -a <tag> -m <tag>` on it. When the tag fails, it
moves the release ref back, `git update-ref refs/heads/<release> <old> <new>` (on a first
release `git update-ref -d refs/heads/<release> <new>`), and raises `tag <tag> failed;
refs/heads/<release> moved back to <old, 12>: <the tag's error>` (on a first release `tag <tag>
failed; refs/heads/<release> removed: <the tag's error>`), so a failed tag never leaves the
release branch moved without its tag, and a rerun releases again. The working tree, the index and
the working branch are never touched. The command prints the commit, the promotion, the published count and the release tip;
then `<n> of them from Plan-Source <S>, the commit the build was planned from`, or the
`plan_note`, when there is one;
then `Claims:` with each `claims_unread` line, each claim's `render()` and `claims_summary()`, in
the dry run and the live run alike, before anything is written; `--dry-run` stops before `apply_release`, `dry run — nothing written`; a live run ends `released
<tag> as <sha> on <release>; nothing pushed`.

**Negations:**
- Do NOT release a commit with a build-owned change since its promotion, judged under either
  manifest; do NOT move the release branch backwards, release a commit twice, or release an
  unchanged published tree.
- Do NOT touch the working tree, the index or the working branch from `promote release`. Do NOT
  move the release branch without its old value: 40 zeros on a first release. Do NOT leave the
  release branch moved when its tag fails: move it back first.
- Do NOT refuse a tagged release for a listed claim: the list is printed, and the satellite's
  release check decides each line (a docs release, which has no release check, refuses one). Do NOT read a claims file from the working tree.
- Do NOT publish a `publish = "plan"` path from `C`, and do NOT read the build to find `S`: only
  the promotion's `Plan-Source`.

**The docs release (`--docs`).** It publishes the docs paths of a working-branch commit `C`, and
nothing else, on top of the release tip, with no tag. A **docs path** is a path whose first
matching rule of `C`'s manifest sets `docs = true` (DeltaConsolePromote §4.3: only a `source =
"parent"`, `publish = true` rule may), except `hard-assets.toml`, which is never one.
`DOCS_SOURCE_TRAILER = "Docs-Source"`. `plan_docs_release(repo, commit=None) -> DocsRelease` reads
the branch names from the working tree's manifest and `C` as `plan_release` does, and raises
`ValueError` before any write, in this order, for:
- the release branch checked out; a `C` that does not resolve, or is not on the working branch;
- no release branch (`has no release branch <release>: a docs release goes on top of a release
  (promote release --tag <tag> first)`);
- a release behind the last, as above: the tip carries neither trailer, or its source is not an
  ancestor of `C`;
- no rule of `C`'s manifest setting `docs = true` (`no rule of hard-assets.toml at <C, 12> sets
  docs = true: nothing is a docs path`);
- **nothing to release:** no docs path differs, by mode and blob, between the tip's tree and `C`'s
  (`nothing to release: no docs path differs between <release>'s tip <tip, 12> and <C, 12>`);
- a `claims` file of `C`'s manifest not in the new tree (`claims file(s) not in the docs release
  of <C, 12>: <files>`);
- **a claim:** the claims list (above), read from the new tree, its published set the new tree's
  paths, its tracked set `C`'s, and its tags those not in the tip's history, is not empty (`the
  docs release of <C, 12> would publish <n> reference(s) outside the published tree: <each
  render(), joined by "; ">`). A docs release has no release check after it, so a claim refuses.

`DocsChange(path, kind, added=None, removed=None)`, frozen, `kind` one of `added`, `changed`,
`deleted` (`DOCS_ADDED`, `DOCS_CHANGED`, `DOCS_DELETED`), `added` and `removed` the line counts of
`git diff --numstat -z --no-renames <tip> <C> -- :(literal)<path>…`, None for a binary file;
`render()` is `<kind> <path> (+<added> -<removed>)`, or `<kind> <path> (binary)`.
`DocsRelease(repo, branch, release, commit, tip, entries, changes, held=[], claims_unread=[])`:
- `entries` are the tip's entries whose path is not a docs path, then `C`'s entries whose path is
  one, sorted by path: a docs path `C` lacks is deleted, and every other path is the tip's, byte
  for byte, so no build-owned path is ever taken from `C`;
- `changes` is one `DocsChange` per docs path that differs, by path;
- `held` is the sorted paths, not docs paths, where a tagged release of `C` would differ from the
  tip: a path whose rule is `publish = true` and whose entry at `C` differs from the tip's, or a
  tip path with no such rule. A `publish = "plan"` path is never held: the next build's plan
  decides it. `held` is for information and never refuses.

`message()`:

```
release: the docs of <C, 12 characters>

The docs paths of <C, 12> on <tip, 12>; no tag.

Docs-Source: <C>
```

It carries no `Release-Source` and no `Promotion-Commit`, so `deltactl next`'s `released_by`
(DeltaConsoleCycle §4.1) still names the build's release, and a later tagged release of `C` is not
refused as released. `apply_docs_release(plan) -> str` writes the commit as `apply_release` does
(a temporary index, `commit-tree` with the tip as its parent, `update-ref` from the tip it read),
and makes no tag. The command prints the repository, `Tag: none: a docs release`, the branches,
the commit and the tip; `Docs paths changed: <n>` and each `render()`; `Held for the next release:
<n>` and each path, or `none`; then `Claims:` with each `claims_unread` line and `no references
outside the published tree`. `--dry-run` stops there, `dry run — nothing written`; a live run ends
`released the docs of <C, 12> as <sha> on <release>; no tag; nothing pushed`.

**Negations (the docs release):**
- Do NOT take a path that is not a docs path from `C`, and do NOT treat `hard-assets.toml` as one.
- Do NOT tag a docs release, and do NOT write `Release-Source` or `Promotion-Commit` on it.
- Do NOT make a docs release the first commit of a release branch.

`@produces: DeltaConsole/satellite.release`
`@produces: DeltaConsole/commands.release_release`

### 4.4 Command: `promote publish`

**`promote publish [--tag <tag>] --remote <name> [--repo <path>] [--dry-run]
[--framework-root]`.** With no `--tag` it is the **branch-only publish** (below). `--remote` is required: a satellite's other remote may back up its private
working record. `--repo` as for `promote satellite` (§4.2); `--framework-root` is the registry's and never resolved, as for
`release` (§4.3). `plan_publish(repo, tag, remote) -> Publish` takes `release` and
`published_branch` from the working tree's manifest, `load_satellite_manifest(repo)`, as `promote
release` does, never from a commit's (`manifest_at`): a satellite whose manifest is unpublished has
none on its release branch. It reads the remote with `git ls-remote
<remote> refs/heads/<published> refs/tags/<tag>` only, and raises `ValueError` before any push
for:
- a `published_branch` that fails `git check-ref-format refs/heads/<published>`;
- a manifest stating `release_remote` and a `<remote>` that is not it, before any remote is read:
  `--remote <remote> is not this repository's release remote <release_remote> ([satellite]
  release_remote in hard-assets.toml)`;
- a repository with no remote (`has no remote: the Operator adds the release remote …; the
  console never does`), or no remote `<remote>` (naming the remotes it has);
- **a remote pushed to another address,** before any remote is read: `git remote get-url --push
  --all <remote>` is not exactly the one line `git remote get-url <remote>` gives (a push URL, a
  second URL or a `pushInsteadOf`), `<remote> is read at <url> but pushed to <push urls, joined by
  ", ">: the checks would not be of the repository published to; give it one URL (git remote -v
  shows them)`. Never compared as repositories: two spellings of one address are refused too;
- no release branch, or no tag `<tag>`;
- **a tag off the release branch:** the tag's commit (peeled) is not the release tip or in its
  history (`is not on <release>`);
- **the remote's tag at another object:** the remote holds `refs/tags/<tag>` at an object other
  than `tag_object` (`already has the tag <tag> at …: a published tag is never moved`);
- **not a fast-forward:** the remote's published branch is at a commit this repository does not
  hold (`which <repo> does not hold: … fetch <remote> and look first`), or one that is not an
  ancestor of the release tip (`is not an ancestor of <release>`);
- **a remote changed some other way:** it holds the tag at the local object while its published
  branch is not at the release tip (`publish the newest release's tag`); or it holds the branch
  at the tip, lacks the tag, and the tag is at the tip (`changed outside promote publish`). A tag
  behind the tip, absent from a remote whose branch is at the tip, is pushed: an older release's
  tag published later.

`Publish(repo, tag, remote, release, published_branch, tip, tag_object, remote_branch,
remote_tag, remote_url="")`, `remote_branch` and `remote_tag` `None` when absent; `plan_publish`
sets `remote_url` to `git remote get-url <remote>`. `tag_object` is `git rev-parse refs/tags/<tag>`,
never peeled: for the annotated tag `promote release` makes, the tag object, which is what
`ls-remote` reports for `refs/tags/<tag>`. The tag's commit (`refs/tags/<tag>^{commit}`) is
read only for the two checks against the release tip, "on the release branch" and "the tag is at
the tip"; every comparison with the remote's tag, `published` and the read-back use `tag_object`.
`refspecs()` is `refs/heads/<release>:refs/heads/<published>` and `refs/tags/<tag>:refs/tags/<tag>`; `argv()` is
`["git", "push", "--atomic", "--no-follow-tags", <remote>, *refspecs()]`, with no force; and
`published` is true when the remote holds both refs at the values the push would write.
`apply_publish(plan) -> list[(ref, old, new)]` runs `argv()` in the repository with stdin
closed, its output streamed to the Operator and `_PUSH_TIMEOUT`. A non-zero exit raises
`RuntimeError` (`nothing published (the push is atomic)`). It then reads both refs back with
`ls-remote`, raises `RuntimeError` when either differs from what was pushed, and returns each
ref's old and new value. A read-back that fails (a non-zero exit, a timeout, an `OSError`) is a
`RuntimeError` that says the push was made: `the push to <remote> succeeded, but reading it back
failed: <error>; check it with `` `git ls-remote <remote> <each ref pushed>` `` (a second promote
publish pushes nothing once the remote holds them)`.

**The command** prints the tag, repository and remote (`Remote: <remote> (<remote_url>)`), the release tip and the remote's published
branch (`now <sha or absent>`), and the tag's object and the remote's (`absent` when it has none).
When `published` is true it prints `already published: <remote> holds both refs; nothing pushed`
and exits 0. Otherwise it prints `push: <argv>`. `--dry-run` then stops, `dry run — nothing
pushed`, exit 0. A live run prints `<ref>: <old or (none)> → <new>` for each ref, read back from
the remote, and ends `published <tag> to <remote>`.

**Negations:**
- Do NOT peel `tag_object`, or compare the remote's tag by its commit: another annotated tag
  object on the same commit is a tag at another object.
- Do NOT push from a branch-only publish a release branch whose unpublished commits include a
  release that is not a docs release.
- Do NOT push from `promote publish` any ref but its refspecs: never the working branch,
  another tag, `--tags`, `--all`, `--mirror` or followed tags, and never `--force` or a `+`
  refspec. Do NOT add, rename or remove a remote. Do NOT run `promote publish` from another
  command.

**The branch-only publish (no `--tag`).** It pushes the release branch alone, fast-forward only,
over docs releases only. `plan_publish(repo, None, remote)` makes the refusals above that read no
tag (the branch name, the remote, the release branch, and a non-fast-forward or a remote tip this
repository lacks), reading the remote with `git ls-remote <remote> refs/heads/<published>` alone.
Then, when the remote's branch is not at the tip, every commit of `git log <remote
branch>..<tip>` (all of the tip's history when the remote has no branch) must carry
`Docs-Source`, a trailer of its message's last paragraph with a non-blank value: the same words in
an earlier paragraph do not count. The newest that does not is refused, naming its tag (`git tag --points-at`, the
first, else `<tag>`): `<sha, 12> on <release> is a release, not a docs release, and <remote> lacks
it: publish it with its tag (promote publish --tag <tag> --remote <remote>)`. So a branch-only
publish never publishes a tagged release's code without its tag, and never makes the first
publish. `Publish.tag`, `tag_object` and `remote_tag` are None; `refspecs()` is the branch's alone;
`argv()` is `["git", "push", "--atomic", "--no-follow-tags", <remote>,
"refs/heads/<release>:refs/heads/<published>"]`; `published` is the remote's branch at the tip;
`apply_publish` reads the branch back and returns its one `(ref, old, new)`. The command prints
`Tag: none: the release branch alone` and no tag lines; `already published: <remote> holds the
release branch; nothing pushed`; a live run ends `published <published_branch> to <remote>; no
tag`.

`@produces: DeltaConsole/satellite.publish`
`@produces: DeltaConsole/commands.release_publish`

### 4.5 Command: `promote framework` (`delta_console/inplace.py`)

A framework repository promoted and released like a satellite (from `phoenix-factory` on) holds
its builds in its own `data/`, so the repository is the framework root itself. `promote framework`
promotes a closed factory build into it in place: one commit on the working branch replaces the
build-owned paths, and the repository-owned paths stay, as §4.2 does for a satellite. What §4.2
does not do, DeltaConsolePromote §4.2's carve, wire and seal do, and this command reuses them:
the module-level functions of Promote's `delta_console/promote_build.py` named below, imported,
never copied.

**Constants:** `LOCKFILES = ("poetry.lock", "modules/core/poetry.lock",
"modules/orchestrator/poetry.lock")`, one per Promote `MODULES` entry after the root's.

**`promote framework --build <build> [--dry-run] [-y] [--stop-after <s>] [--resume-from <s>]
[--framework-root]`.** The repository is the resolved framework root. `plan_framework_promotion(
framework_root, build) -> SatellitePromotion` raises before any write, in this order:
1. §4.2's refusal 1 (`build_dir_of`).
2. A satellite build, one that records `.ai/source_root` (`is a satellite build …: promote it with
   promote satellite`).
3. A root that is not its own git repository (`<root>/.git` absent).
4. Promote §4.2.4's `validate_source` on the build: its `docker-compose.yml`, `pyproject.toml` and
   module packages.
5. The root's manifest under §4.1 (`load_satellite_manifest`), so a manifest with no
   `[satellite]` table is refused.
6. §4.2's refusals 4–7 and its plan, through `plan_carry_into`, with the build's paths as Promote's
   `carved_paths` names them (run state left out, `modules/<m>/src/delta/` at `src/app/`) and each
   read as the carve would write it into the root: through Promote's `carved_file`, then, for a
   regular file,
   - for a `delta.*` build (not `is_app_native(build_dir)`), a path `is_rename_target` holds for
     through `apply_namespace_rename(text)`;
   - a path of `PYPROJECT_PATHS` through `rewrite_pyproject_text(text, <build>, <root name>)`,
     where `<root name>` is the manifest's `name` when it states one, else the root's directory
     name; then, for the root `pyproject.toml` alone and only when the manifest states `license`,
     through `write_license(text, <license>)`: in the `[project]` table (from its first line
     matching `_PROJECT_HEADER_RE = re.compile(r"^\[project\][ \t]*$", re.M)` to the next line
     matching `_TABLE_HEADER_RE = re.compile(r"^\[", re.M)`), the first line matching
     `_LICENSE_LINE_RE = re.compile(r"^license[ \t]*=.*$", re.M)` is replaced by
     `license = "<license>"` (a JSON-quoted string), else that line is inserted directly after the
     `[project]` line; nothing else changes, and another table's `license` is never touched. A
     root `pyproject.toml` with no `[project]` table refuses the plan (`[satellite] license is
     set, but the build's pyproject.toml has no [project] table to write it in`). The modules'
     `pyproject.toml` files never take it, and with no `license` the file is as the rewrite left it;
   - `docker-compose.yml` through `rewrite_compose_text(text, <build dir>, <root>, <root name>)`, whose result
     is `(text, notes)`: the text is written;
   - `.gitignore` through `rewrite_gitignore_text`;
   a link as it is. So a file the rewrites leave equal to the root's is `unchanged`. The root's
   `.env` is the root's own, ignored and already pointing at the root: it is never read or
   written. A `.env` the build tracks is never planned (never added, replaced or deleted) and
   never staged.
7. §4.2's refusal 8 and the plan source: the plan's `plan_source` and `plan_source_why` are
   `read_plan_source(<root>, build_dir)`'s (§4.2), imported from `delta_console/satellite.py`.

**The steps** (`framework_steps(repo, build, plan) -> list[Step]`, Promote §4.2.1's runner):
- `carve:write`: `write_carry(plan)` (§4.2); with no plan it raises (`carve:write needs the plan:
  …`).
- `carve:verify_namespace`: Promote's `verify_namespace(root, paths)`, the paths `git ls-files -z
  --cached --others --exclude-standard` lists that are files, so an ignored environment under
  `modules/` is never swept; any finding raises, naming the first eight.
- the wire, as Promote §4.2.4 runs it, with the root as its destination: `wire:host_poetry_install`,
  `wire:docker_rebuild`, `wire:container_poetry_<m>` per module, `wire:verify_host_import`,
  `wire:verify_container_import`, each calling Promote's `host_poetry_install(dest)`,
  `docker_rebuild(dest)`, `container_poetry_install(dest, module)`, `verify_host_import(dest)`
  and `verify_container_import(dest)` with the root as `dest`.
- `seal:commit`: stages, with `git add -A -f` and `:(literal)` pathspecs, each path a build-owned rule
  of the root's working-tree manifest classifies among HEAD's tracked paths, the carved build's
  paths and `LOCKFILES`, when the index lists it or it exists on disk. A deletion a refused seal
  already staged is in neither, so it is not named to `git add` (whose pathspec would match
  nothing) and stays staged. A path the carved build holds is staged even where the root's
  `.gitignore` ignores it (hence `-f`), since the plan the Operator confirmed lists it; a
  lockfile the root ignores and does not track, and the carved build does not hold, is left. It
  then commits with `--allow-empty` and
  `promotion_message`, carrying `Plan-Source` as §4.2's does and ending `Promoted-Build: <build>`. Its `Carried:` counts the staged entries
  (`A` added; `M` and `T` replaced; `D` deleted), read with `git diff --cached --name-status
  --no-renames -z`, so a moved file is one added and one deleted entry, never an `R`; `unchanged`
  is the build-owned files present after, minus the added and replaced. Nothing else is staged: an untracked file under a
  repository-owned path stays untracked. Before committing, it reads the index (`git diff --cached
  --name-only --no-renames -z`, so a hand-run `git mv` lists the path it removed as well as the one
  it added): a staged path outside those build-owned paths, a staged deletion of one of them never being
  outside (so one staged by hand before `--resume-from
  seal:commit`), raises `ValueError` naming each such path, sorted, and nothing is committed.

`promote_framework(framework_root, build, plan, *, dry_run=False, stop_after=None,
resume_from=None, on_step=None) -> RunResult`. It runs the plan it is given, and plans only when
given none and not resuming: the command plans once, before its prompt, and passes that plan, so
the steps write the set the Operator confirmed. Nothing is committed before `seal:commit`, so a
failed step leaves the carve uncommitted in the root, and `--resume-from <step>` re-enters with no
plan: the refusals are not re-read. With no plan, `seal:commit` reads the message's facts (the
build's HEAD, its planned-from commits and `Plan-Source`, the gates, the close packet and the
threshold) from the build and the root, without refusing, so a resumed commit's message equals a
planned one's: refusal 8 (`read_plan_source`) included, so a hand-edit whose `Source-Commit` the
root does not hold is read by `plan_source` alone. The readers are `satellite.py`'s own, its
private ones included, never copies.

**The gates.** A framework build's gate reports are the Integration Engineer's, in the build:
`plan_framework_promotion` and a resumed seal set `gates` to every `GATE_<id>_OPERATOR_PASS.md` in
`<build>/.ai/reports/` (DeltaConsoleCore §9.3), sorted by name, each with `gate_result` and an
accepted FAIL as §4.2's are, so the message's `Gates:` line names the reports `deltactl next`
reads. The satellite convention, `<repo>/.ai/reports/GATE_<stem>_<build>.md`, is never read for
a framework build.

**The command:** without `--resume-from` it plans, then prints the build, root and branch, the
threshold, the build's HEAD and the close packet, the plan source line, the triage list, the untracked files left and
`carry: <summary>`, as §4.2's command does; with it, one line saying the plan and the refusals are
not re-read. A live run asks `Promote <build> into <root>? [y/N]` unless `-y`, a resumed live run
as well as a planned one, refusing as §4.2's does: without `-y` in a non-interactive environment it raises `ValueError("Refusing to promote in
a non-interactive environment without -y")`, and a declined prompt raises `ValueError("Aborted by
user")`, each reaching `main` (§5.2), never a return of 2 from the handler. Each step prints its
status and detail.
A failure ends `promote FAILED`, that nothing is committed until `seal:commit`, and the
`--resume-from <step>` hint, exit 2; a dry run ends `dry run — nothing written`; a live run that
commits prints `promoted <build> into <root> (trailer Promoted-Build: <build>)` and `Next: the
framework's own check on the promoted tree, then deltactl promote release --tag <tag> --repo <root>`.

**Negations:**
- Do NOT write a repository-owned path, the build's run state or the root's `.env`; do NOT stage a
  path no build-owned rule classifies.
- Do NOT commit before `seal:commit`, and make one commit only.
- Do NOT sweep the namespace by walking `modules/`: only the tree's own files.
- Do NOT copy a reused Promote function into `inplace.py`: import it from `promote_build.py`.
- Do NOT promote a satellite build here, or a factory build with `promote satellite`.

`@produces: DeltaConsole/inplace.promotion`
`@produces: DeltaConsole/commands.release_framework`

## 5. Core Requirements (Detail)

### 5.1 Canonical CLI signature
`parse_arguments(argv: list[str] | None = None)` and `main(argv: list[str] | None = None) -> int`
(DeltaConsoleCore §4.1); `main` is sync. The five subcommands are leaves of the `promote` group,
added by `delta_console/commands/release.py`'s `register(registry)`: it calls
`registry.group("promote")` with no help of its own (the group's help is DeltaConsolePromote's),
then `CommandGroup.command(<name>, help=…, handler=…)` for `satellite`, `records`, `release`,
`publish` and `framework` (whose help is exactly `promote a closed framework build in place into
the framework root and commit it once`), and adds each leaf's own arguments to the parser it returns. The registry gives every
leaf `--framework-root` and its handler; the module declares neither, names no other group or
top-level command, and imports nothing of DeltaConsolePromote's command module. `promote satellite`, `promote records` and `promote framework` resolve the root with
`resolve_framework_root(args.framework_root)` (DeltaConsoleCore §4.1), since a build is under
`<framework root>/data/`. `promote release` and `promote publish` carry it and never resolve it:
they read only their satellite. DeltaConsoleCore §4.1's subcommand-flag case (1) runs over this directive's
five subcommands (`satellite`, `records`, `release`, `publish`, `framework`), and its test belongs to §4.5's
milestone, the last to add one.

### 5.2 Single error boundary
Only `main` maps exceptions to exit codes (DeltaConsoleCore §4.1). The handlers raise typed
exceptions (`FileNotFoundError`, `ValueError`, and `apply_publish`'s `RuntimeError`) for genuine
errors and return 0 otherwise. They never call `sys.exit` or print `error:` themselves.

### 5.3 No billable path
Every command here is `$0` and never prompts, except `promote satellite` and `promote
framework`, which each ask `[y/N]` before they write (§4.2, §4.5).

### 5.4 Data renders as literal text
As DeltaConsolePromote §5.4 prescribes for every `promote` command: a value rendered from data (a
build, repository, branch, threshold, path, tag, commit or remote) reaches `rich` as literal text,
never as markup. REQUIRED test: §7.1's literal-rendering bullet.

## 6. Anti-Patterns (binary proscriptions)

- Do NOT import any factory Python (`app.*` / `delta.*` / `modules/...`).
- Do NOT add `pydantic` or `anthropic` to runtime deps.
- Do NOT run a suite, an install, a container or a venv from `promote satellite`, `promote
  release` or `promote publish`; `promote framework` runs DeltaConsolePromote's wire and nothing
  else of the kind. Do NOT push from `promote satellite`, `promote release` or `promote framework`.
- Do NOT import a `delta_console` module or read the build after a promotion's first write
  (§4.2).
- Do NOT release a commit with a build-owned change since its promotion, under either manifest
  (§4.3).
- Do NOT render `rich` inside `satellite.py` or `inplace.py`; rendering lives in
  `delta_console/commands/release.py`.
- Do NOT register a Release subcommand from `delta_console/cli.py`, and do NOT assume the
  `promote` group exists before `register` asks for it.

## 7. Acceptance Criteria

### 7.1 Automated Verification

- `pytest` passes with 0 failures, no timeouts; the suite collects a **non-zero** number of tests.
- **Git runs for real, on temporary repositories.** A remote is a local bare repository the test
  creates and adds. No test reaches a real remote, and none runs a suite, `docker` or `poetry`:
  `promote framework`'s tests replace Promote's `promote_build.run` for every command but `git`,
  and `promote_build.poll_container_up`, for every test.
- **Literal rendering (§5.4): REQUIRED tests, by PROPERTY:** a data value holding a glob class
  (`docs/[abc]*.md`) and a style tag (`[bold]x[/bold]`) renders exactly as given, each command its
  own case:
  37. in `promote satellite`: the build, repository, branch, threshold and each triage path;
  38. in `promote release`: the tag, the commit, the branch, the promotion and its build, and the
      release branch.
- **The manifest and `promote satellite` (§4.1, §4.2): REQUIRED tests,** by PROPERTY, not by
  name, on real git repositories (a satellite, and a closed build of it under a framework root's
  `data/`), never pushing and running no suite or container:
  1. The manifest defaults `branch` to `main`, `release` to `release` and `claims` to
     `("README.md",)`, and keeps named ones. Parsed, a manifest stating `release = "stable"` and
     no `published_branch` gives `published_branch == "stable"`, never `release`.
     Each refusal is a case of its own: no `[satellite]` table, no `threshold`, an unknown
     `[satellite]` key, `branch` equal to `release`, a `claims` that is a string, a `claims` that
     is an empty list, a `claims` naming an absolute path, a blank `published_branch`, a rule without `publish`, `archive`,
     `exclude`, `drop` with `source = "parent"`, and `carry` with the default source.
  2. The dry run lists `delete  <path>` and `replace <path>` for build-owned paths only, never a
     repository-owned, added or unchanged path. It prints the summary and the threshold, exits 0,
     and leaves the repository's HEAD and status unchanged. With untracked files under a
     repository-owned path, one of them named with a space, it lists each as `left untracked
     <path>`.
  3. A promotion leaves the build's bytes in a replaced path, adds an added path and removes a
     deleted one. A repository-owned path keeps the repository's copy though the build holds its
     own (`README.md`, `tests/test_parent_only.py`), a repository-owned path only the build holds
     (`scripts/…`) is absent, and so is run state. The repository is clean after, and the commit's
     parent is the close packet. Untracked files under a repository-owned path are absent from the
     commit's tree, and are untracked after it with their bytes unchanged. A build-owned path
     that reads as a glob (`pkg/[ab]x.py`) is carried, and an untracked repository-owned
     `pkg/ax.py` beside it stays untracked and out of the commit.
  4. The message is §4.2's template, line for line, with a blank line after the title and a blank
     line before the trailers:

     ```
     promote: <build>'s build-owned paths

     Build: <build>, HEAD <sha>.
     Planned from: <stem> <sha or "not recorded">, ….   ("not recorded" alone when there is none)
     Gates: <report> <result>; ….                       ("none recorded" when there is none)
     Close packet: <sha>.
     Threshold: <threshold>.
     Carried: <summary>.
     Records: <records summary>.                        (only when the plan holds records)

     Plan-Source: <sha>                                 (only when read_plan_source gives one)
     Promoted-Build: <build>
     ```

     `plan_promotion` always gives the plan its records, so the `Records:` line is in every
     `promote satellite` message: a build that commits no milestone and no retrospective reads
     `Records: none.`, in the same place. It names the build and its HEAD, `Planned from: <stem>
     <Source-Commit>`, `Gates:` with each report's result, the close packet and the threshold, carries `Plan-Source:
     <Source-Commit>`, and ends `Promoted-Build: <build>`. git reads both back as trailers:
     `git log -1 --format=%(trailers:key=Promoted-Build,valueonly)` gives `<build>`, and the same
     read of `Plan-Source` gives `<Source-Commit>`, since the template's blank line puts them in a
     paragraph of their own. A `plan: <stem>` commit with no trailer reads `not recorded`, and an
     accepted FAIL reads `FAIL (accepted by the Operator: <reason>)`.
  5. An executable bit and a link travel as such; a file that differs only by its executable bit
     is replaced.
  6. A tracked run log under `.claude/`, which no rule classifies, is neither refused nor carried.
  7. A build identical to the repository still makes a commit carrying the trailer, and an
     untracked file under a repository-owned path stays untracked and out of that commit: with no
     touched path, nothing is staged.
  8. Each refusal of `plan_promotion` is a case of its own and leaves HEAD and status unchanged: a
     path given for a name, no source record, another source, no close packet, a superseded
     build, another branch, a modified tracked file, a staged new file under a repository-owned
     path, an untracked file under a build-owned path, an untracked file no rule classifies, a
     dirty build, and an unclassified path in the build and one in the repository. Refusal 4's lists
     are each joined with `, `, two paths in each: ` M README.md,  M hard-assets.toml`,
     `delta_console/loose_a.py, delta_console/loose_b.py` and `stray-a.txt, stray-b.txt`.
  9. A live run without `-y` in a non-interactive environment exits 2 and writes nothing.
  10. `apply_promotion` succeeds with the build deleted after planning. With every `delta_console`
      module removed from `sys.modules` and its import refused from `apply_promotion` on, the
      command exits 0 and makes the commit.
  39. Refusal 9, on a satellite whose directives at the build's plan source hold
      `Alpha.contract.md`, owning `delta_console/a.py` and `tests/test_a.py`, and
      `Beta.contract.md`, owning `delta_console/b.py`, each lettered item its own case:
      (a) a build that also tracks `delta_console/c.py`, which no §8.1 owns, is refused by the dry
          run (exit 2) and by `plan_promotion`, naming `delta_console/c.py`, with HEAD and status
          unchanged;
      (b) a build whose `delta_console/b.py` holds `from delta_console.a import f`, which Beta's
          §8.2 does not list, is refused naming `delta_console/b.py`, `delta_console.a` and `f`;
      (c) the same import, listed in Beta's §8.2 at the plan source, promotes;
      (d) a §8.2 entry committed to the repository after the plan source does not admit (b)'s
          import: the layout is read at the plan source, never the working tree;
      (e) directives with no §8.1 check nothing, and the build promotes;
      (f) a build that also tracks `delta_console/x0.py` to `delta_console/x9.py`, which no §8.1
          owns, is refused with exactly `the layout check fails for <build> against the
          directives at <sha, 12> (10 finding(s)): ` and the findings for `x0.py` to `x7.py`,
          each `<path>: no directive's §8.1 owns it`, joined by `; `, then `; … 2 more`, asserted
          by equality: `x8.py` and `x9.py` are not named.
      (g) a build with no plan commit, so no plan source, tracking (a)'s `delta_console/c.py`, is
          refused naming `against the directives at <HEAD, 12>`, the repository's HEAD: with no
          plan source the layout is read at HEAD, never skipped.
  40. Refusal 10, on a build holding `.ai/carried` with two lines, each lettered item its own case:
      (a) one listed file edited after the seed is refused by the dry run (exit 2) and by
          `plan_promotion` with `carried path(s) changed in <build> since its seed: <path>`, HEAD
          and status unchanged;
      (b) one listed file deleted from the build is refused naming `<path> (missing)`;
      (c) both unchanged, the build promotes;
      (d) a build with no `.ai/carried` promotes.
  42. The plan source is read from the build's log alone: with the build's one synthesis commit
      `plan: Alpha` recording `S`, and the repository's own log holding a hand-edit `plan: edit
      the Alpha rows` recording `B`, a descendant of `S`, `read_plan_source` gives `(S, "")`,
      the plan's `plan_source` is `S` and its message carries `Plan-Source: <S>`, never `B`.
  45. `triage()` orders its lines by path alone, never by the whole line: with `a` and `m` replaced
      and `b` and `k` deleted, it gives `replace a`, `delete  b`, `delete  k`, `replace m`, in that
      order.
  46. `gates` is sorted by report name, never in plan order: with plan commits `plan: Beta` then
      `plan: Alpha` and both reports reading PASS, it is `[("GATE_Alpha_<b>.md", "PASS"),
      ("GATE_Beta_<b>.md", "PASS")]`, and the message reads `Gates: GATE_Alpha_<b>.md PASS;
      GATE_Beta_<b>.md PASS.`
  47. `[satellite]` `name`: `name = "directive-loop"` parses to `manifest.name == "directive-loop"`;
      a manifest without it gives `""`; `name = " "` raises `ValueError` naming `name`.
  49. `promote satellite`'s dry run prints the line `Threshold: <threshold> (the Operator's call)`,
      by value: with the threshold `v1`, the whole line `Threshold: v1 (the Operator's call)`.
  50. Refusal 4 names each tracked entry as `XY <path>`, git's two status columns as git prints
      them, each lettered item a case of its own, by value:
      (a) a work-tree edit of `README.md` reads `is not clean:  M README.md`;
      (b) the same edit staged reads `is not clean: M  README.md`, two spaces after `M`;
      (c) a staged new file reads `is not clean: A  scripts/new.sh`.
  51. Refusal 5 counts only a `Close-Packet: <build>` commit: with the one close packet naming
      `other`, `plan_promotion` for `<build>` is refused with `no Close-Packet: <build> commit`.
  52. The refusals come in their order, each lettered item a case of its own: (a) on another
      branch and with no close packet, the refusal is refusal 4's (`is on feature, not its
      working branch main`) and names no `Close-Packet`; (b) with `branch = "trunk"` in the
      manifest and the repository on `main`, the refusal is `is on main, not its working branch
      trunk`; (c) with no close packet and a build path no rule classifies, the refusal is
      refusal 5's and names no classification.
  53. A gate report reading `**Overall Result:** FAIL` with no `**Accepted by the Operator:**`
      line reads plain `FAIL` in `gates`, and the message's line is, by value,
      `Gates: GATE_Alpha_<b>.md FAIL.`
  54. Refusal 10 joins several changed carried paths with `, `: with both carried paths edited,
      the whole message is
      `carried path(s) changed in <b> since its seed: pkg/c1.py, pkg/c2.py`.
  55. A deleted build-owned path's directories that the deletion leaves empty are removed: with
      `pkg/sub/deep/only.py` the only file under `pkg/sub` and absent from the build, the
      promotion leaves no `pkg/sub` and keeps `pkg`.
  56. A file and a link equal only by mode and content alike, each lettered item a case of its
      own: (a) a file executable in the repository and not in the build, same bytes, is
      replaced, and the promoted index mode is `100644`; (b) a file holding `t` where the build
      holds a link to `t` is replaced and lands as a link, and a link to `t` where the build
      holds a file `t` is replaced and lands as a file.
  57. `manifest_at(repo, <commit>)` on a commit holding no `hard-assets.toml` raises
      `FileNotFoundError` whose message holds `no hard-assets.toml at`.
  58. `promote satellite` takes the long flag `--yes` as well as `-y`: `--yes` parses to
      `args.yes is True`. With `-y` on a terminal nothing is asked: with an `input` that raises,
      the promotion exits 0.
  62. `plan_promotion` for a build name with no directory under `<root>/data/` raises
      `ValueError` whose message is `no build <b> under <root>/data/`, before the repository is
      read: refusal 1, never a `FileNotFoundError`.
  63. `apply_promotion` stages the touched paths in exactly one call, by argv `["git", "add",
      "-A", "--pathspec-from-file=-", "--pathspec-file-nul"]`, the `:(literal)` pathspecs joined
      by NUL on its stdin, then commits with `["git", "commit", "--allow-empty", "-F", "-"]`: with
      the build adding `pkg/[ab]x.py`, the git calls it runs hold that one `add`, then the
      `commit`.
  64. Refusal 5 reads the newest `Close-Packet: <build>` commit on the branch: with an older one
      carrying `Superseded-By: <other>` and a newer one carrying none, `plan_promotion` promotes,
      and its `close_packet` is the newer commit.
  65. Refusal 6 counts tracked changes only (`git status --porcelain --untracked-files=no`): an
      untracked `scratch.txt` in the build does not refuse the promotion.
  66. `load_satellite_manifest(repo)` reads the working tree's `hard-assets.toml`, never HEAD's:
      with the file deleted from the working tree and still held at HEAD, it raises
      `FileNotFoundError`, and so does `plan_promotion`.
  77. `[satellite]` `license`: `license = "Apache-2.0"` parses to `manifest.license ==
      "Apache-2.0"`; a manifest without it gives `""`; `license = " "` raises `ValueError` naming
      `[satellite] license must be a non-blank string`.
  80. **The build's records,** on a build that also commits `.ai/milestones/MILESTONE_1.md`,
      `.ai/milestones/MILESTONE_PLAN_Alpha.md`, `.ai/milestones/sub/deep.md` and
      `.ai/milestones/notes.txt`, each lettered item its own case: (a) the plan's added records are
      exactly `.ai/reports/builds/<build>/MILESTONE_1.md`, `…/MILESTONE_PLAN_Alpha.md` and
      `…/RETROSPECTIVE.md`; after the promotion they are the only `.ai/` paths of HEAD's tree,
      each byte for byte the build's, and the message holds `Records: 3 file(s) under
      .ai/reports/builds/<build>.`; (b) with a first rule `.ai/reports/builds/**` published, the
      plan is refused, `would not stay private`, naming `…/MILESTONE_1.md, …/MILESTONE_PLAN_Alpha.md,
      …/RETROSPECTIVE.md`, the repository unchanged; (c) with the repository holding
      `…/MILESTONE_1.md` as `other\n`, it is refused, `already holds other bytes at`, naming that
      path alone, and with `…/RETROSPECTIVE.md` also `other\n`, naming `…/MILESTONE_1.md,
      …/RETROSPECTIVE.md`; (d) with `…/MILESTONE_1.md` committed
      with the build's bytes and an untracked `…/RETROSPECTIVE.md` with the build's, the first is
      `unchanged`, the other two are added, the untracked one is not in `untracked`, and the
      message holds `Records: 2 file(s) under .ai/reports/builds/<build>, 1 already there.`; (e)
      the command's dry run prints `Records: 1 file(s) under .ai/reports/builds/<build>` and
      `  record .ai/reports/builds/<build>/RETROSPECTIVE.md`; (f) with a manifest that has no rule
      over `.ai/reports/builds/**`, `plan_promotion` and `plan_records` are each refused, `would not
      stay private`, naming all three records, the repository unchanged; (g) a milestone committed
      with mode `100755` is a record like any other, written `100644`, and one committed as a
      symlink (`120000`) is none.
  81. **`promote records`,** each lettered item its own case: (a) with another file staged, it
      commits exactly the three records on the working branch's tip, the message `Add the
      milestones and retrospective of <build>`, and the other file is still staged; (b) a rerun is
      refused naming `nothing to add`, a build with no close packet `no Close-Packet: <build>
      commit`, and another branch `is on <branch>, not its working branch main`; (c) the command's
      dry run prints `Build:`, `Close packet:`, the records and `dry run — nothing written`, the
      repository unchanged; a live run ends `Committed: <HEAD>`; a rerun exits `2` naming `nothing
      to add`.
- **`promote release` and the claims list (§4.3): REQUIRED tests, by PROPERTY, not by name,** on
  a satellite promoted as above:
  11. The first release is a root commit whose tree is exactly the published paths, carrying
      `Promotion-Commit: <P>` and `Release-Source: <P>`; the release branch is on it and an
      annotated tag names it; HEAD, status and index are unchanged. A commit laid out as
      `promote build`'s carry commit (subject, counts line, a bulleted section, then
      `Promoted-Build: <build>`) is found as `P`, naming its build. `P` is found by its trailer,
      never by its subject: a commit `promote: b2's build-owned paths` with no trailer, after `P`,
      leaves `P` the promotion, and alone it is refused with `no promotion behind`.
  12. A repository-owned change after `P` is released under a second tag: its parent is the first
      release, its tree holds the change, and it carries `Promotion-Commit: <P>` and
      `Release-Source: <C>`.
  13. Each refused, naming the build-owned path and not a repository-owned path changed beside it,
      each lettered item its own case: (a) a build-owned change after `P`; (b) the same change
      with a manifest committed after `P` that reclassifies its path as repository-owned; (c) a
      path repository-owned at `P` (`docs/x.md`) edited after the promotion, with a manifest
      committed after `P` that makes it build-owned (`docs/**`), so only `C`'s manifest owns it.
  14. Releasing `P` after a release from a later commit is refused, and so is a release whose only
      change since the last is an unpublished path.
  15. Each other refusal of `plan_release` is a case of its own and leaves every ref unchanged: no
      promotion, a commit off the working branch, an already released commit, an existing tag, a
      promotion trailer only on a merged side branch, and the release branch checked out.
  16. Each lettered item its own case: (a) a release dry run writes no ref; (b) a release runs with
      no framework root set; (c) a first release whose plan read no release branch, with a
      `refs/heads/<release>` made after `plan_release` and before `apply_release`: the apply
      fails, that ref is unchanged and no tag is made; (d) a later release whose
      `refs/heads/<release>` is moved to another commit after `plan_release` and before
      `apply_release`: the apply fails, that ref is unchanged and no tag is made; (e) with no
      `--commit`, from a detached HEAD at `P` with a repository-owned commit after it on the
      working branch: the release's `Release-Source` is the working branch's tip, never `P`; (f) a
      first release whose tag `<tag>` is made after `plan_release` and before `apply_release`: the
      apply fails with `tag <tag> failed; refs/heads/<release> removed: `, `refs/heads/<release>`
      does not exist, the other tag is untouched, and with that tag deleted a rerun releases; (g)
      the same on a later release: the apply fails with `tag <tag> failed; refs/heads/<release>
      moved back to <tip, 12>: `, the release ref is at the tip `plan_release` read, and with that
      tag deleted a rerun releases as the tip's child.
  17. The claims list, on a released `README.md`: an unpublished file in a backtick span, an
      unpublished directory written `./<dir>/`, a link target with `./` and a `#fragment`, and a
      reference definition are each listed as `unpublished path`; a published file, and a
      directory holding a published file beside an unpublished one, are not, while that
      unpublished file is; a path in plain prose is not. A tag on the working branch only,
      lightweight or annotated, is listed as `tag not on the release branch` (`README.md:1: <tag>
      (tag not on the release branch)`), and the tag of an earlier release is not. A path under
      a `HOME` set by the test is listed as `home path` from anywhere in a line, without its
      trailing comma, while a sibling sharing the home's prefix (`<home>x`, `<home>_x`), a `~/` path and a `/Users/<you>/`
      placeholder are not. A line holding `<home>/first`, then the backtick span `older`, then
      `<home>/last`, with the tag `older` unreleased, lists `<home>/first (home path)`, `older (tag
      not on the release branch)` and `<home>/last (home path)`, in that order. The kinds are §4.1's constants, each by value: `CLAIM_PATH = "unpublished
      path"`, `CLAIM_TAG = "tag not on the release branch"` and `CLAIM_HOME = "home path"`; they
      and `_DEFAULT_CLAIMS = ("README.md",)` are defined once, in `satellite.py`, and the release
      reuses them, never redefining one. A clean `README.md` prints `no references outside the published tree`; a listed claim
      is printed before `released`, with its count, and the release is made. A `claims` file not
      published at `C` is refused with every ref unchanged; a default `README.md` absent from `C`
      gives the one `claims_unread` line and no claim.
  18. Each lettered item its own case: (a) after a release is pushed with a plain `git push` to a
      local bare repository added as a remote (the release branch to the published branch, and
      the tag, so that `refs/remotes/<r>/<published_branch>` is at the release commit), and its
      local tag and release branch are deleted, a release is refused in the dry run (exit 2) and
      by `plan_release`, naming the remote-tracking ref and `git branch <release> <ref>`, every
      ref unchanged; (b) with the release branch restored from that ref, the fix is released as
      the pushed release's child; (c) with `published_branch = "main"`, the ref checked is
      `refs/remotes/<r>/main`; (d) a backup remote holding the working `main`, with
      `published_branch = "main"`, does not block the first release.
  59. A promotion whose `Plan-Source` names no commit (`abab…ab`, forty hex digits) is refused
      by `plan_release`, every ref unchanged, with the whole message
      `the promotion <P[:12]> records Plan-Source: <value>, which is not an ancestor of it: its directives cannot be published`.
  60. A published path holding a space and a non-ASCII character (`pages/a bé.md`, under a
      published rule) is released under that exact name, read with `core.quotepath=off`, its
      bytes as committed.
  70. **The docs release,** on a satellite whose manifest's first rule is `paths = ["README.md",
      "assets/**"]`, `carry`, `parent`, `publish = true`, `docs = true`, released once as `v1`
      with `assets/old.png` (binary bytes) and `assets/keep.svg`; then, on the working branch, a
      build-owned `pkg/keep.py` edited, `LICENSE` (published, not docs) changed, an unpublished
      `docs/x.md` changed, `README.md` given one more line, `assets/new.svg` added and
      `assets/old.png` deleted, in one commit `C`. Each lettered item its own case: (a) the docs
      release's tree is `v1`'s with `assets/old.png` gone and `assets/new.svg` added, `README.md`
      as `C` holds it, and `LICENSE` and `pkg/keep.py` as `v1` holds them; (b) its parent is `v1`,
      it carries `Docs-Source: <C>` and neither `Release-Source` nor `Promotion-Commit`, no tag is
      made, and HEAD, status and the index are unchanged; (c) its `changes` render `changed
      README.md (+1 -0)`, `added assets/new.svg (+1 -0)`, `deleted assets/old.png (binary)`, in
      that order, and `held` is `["LICENSE", "pkg/keep.py"]`; (d) with `LICENSE` under a `publish =
      "plan"` rule instead, the tip still holding it, `held` is `["pkg/keep.py"]`.
  71. Each refusal of `plan_docs_release` its own case, every ref unchanged: (a) no release branch;
      (b) a release branch at the promotion, a commit carrying neither trailer; (c) a `C` behind a
      later tagged release's `Release-Source`; (d) a manifest with no `docs` rule; (e) a commit
      changing only `LICENSE`, `nothing to release: no docs path differs between release's tip
      <v1, 12> and <C, 12>`; (f) a `README.md` naming `` `docs/x.md` `` (tracked, unpublished),
      refused naming `README.md:2: docs/x.md (unpublished path)`; (g) the release branch checked
      out in a worktree; (h) a `C` on a side branch.
  72. After a docs release of `C`, with `B` between `v1` and `C` changing only `LICENSE`, each its
      own case: (a) a tagged release of `C` itself is made, its parent the docs commit, carrying
      `Release-Source: <C>` and `C`'s `LICENSE`; (b) a tagged release of `B` is refused, `a
      release only moves forward`; (c) a second docs release goes on top of the docs commit; (d)
      with the docs commit pushed to a
      bare remote as the published branch and fetched, and the local release branch and tag
      deleted, `plan_release` is refused naming `refs/remotes/origin/release`.
  73. A `docs = true` rule matching `hard-assets.toml` does not make it a docs path: with it and
      `README.md` changed, the only change is `README.md`, `held` is `["hard-assets.toml"]`, and
      the docs release holds `v1`'s `hard-assets.toml`.
  74. The command, each its own case: `promote release` with neither `--tag` nor `--docs` exits 2
      naming both; with both, exits 2; `--docs --dry-run` prints `Tag: none: a docs release`, the
      commit, the tip, `Docs paths changed: <n>` with each `render()` indented two spaces, `Held
      for the next release: <n>` with each path, `no references outside the published tree` and
      `dry run — nothing written`, every ref unchanged; a live run ends `released the docs of <C,
      12> as <sha> on release; no tag; nothing pushed`.
  79. **The tag against the version,** on a satellite whose published `pyproject.toml` is at `C`,
      each its own case: `[project].version = "0.2.0"` with `--tag v0.3.0` is refused, `the tag
      v0.3.0 releases version 0.3.0` and `[project].version = '0.2.0': bump one of them`, every ref
      unchanged; `"0.3.0"` is planned under the tag `0.3.0` and released under `v0.3.0`; no
      `pyproject.toml`, and one whose version is only `[tool.poetry]`'s, is not checked (`v9.9.9`
      is planned).
- **`promote publish` (§4.4): REQUIRED tests, by PROPERTY, not by name,** on a released satellite:
  19. `promote publish`, with a local bare repository as the remote. After a release, the remote
      holds exactly `refs/heads/<release>` at the tip and `refs/tags/<tag>` at the tag's object:
      a tag on the working branch, and an annotated tag on the release branch with
      `push.followTags` set, do not arrive. Each ref's old and new value is printed. A
      `published_branch = "main"` puts the release tip at the remote's `main`, never the working
      branch. The dry run prints both refspecs and pushes nothing. A second publish of the same
      tag prints `already published` and changes nothing. An older release's tag is pushed alone
      to a remote whose branch is already at the tip. A remote whose update hook rejects tags
      receives neither ref. Each refusal of `plan_publish` is its own case and leaves the
      remote's refs unchanged: no remote, an unknown remote, a tag off the release branch, the
      remote's tag at another object (at another commit, and, its own case, another annotated tag
      object on the same commit), a non-fast-forward, a remote tip this repository lacks, the
      tag published without the branch, the tag published with the remote's branch behind the
      release tip (`publish the newest release's tag`), and the branch published without the
      tag. A satellite
      whose manifest is `publish = false`, so that the release tip holds no `hard-assets.toml`,
      publishes as any other: the branch names come from the working tree's manifest.
  67. `satellite.py` renders nothing and pushes only through `Publish.argv`: its source holds no
      `import rich` and no `from rich`, the string `"push"` exactly once, and `'push'` never.
  68. `apply_publish` runs exactly one `push`, `plan.argv()` by value, with `stdin` closed
      (`subprocess.DEVNULL`) and `timeout=300` (`_PUSH_TIMEOUT`), never the 60 s git timeout;
      each `ls-remote` read-back takes the same 300 s; the argv holds no `--force`, `--tags`,
      `--all`, `--mirror` or `--follow-tags`.
  75. **The branch-only publish,** with `v1` published with its tag and a docs release on top,
      each lettered item its own case: (a) `plan_publish(repo, None, "origin").argv()` is `["git",
      "push", "--atomic", "--no-follow-tags", "origin",
      "refs/heads/release:refs/heads/release"]`; the push leaves the remote holding exactly the
      branch at the docs commit and `refs/tags/v1` unchanged; it returns the one `(ref, v1's
      commit, docs commit)`; and a second plan is `published`; (b) with no published branch on the
      remote, it is refused naming `promote publish --tag v1 --remote origin`; (c) with a tagged
      `v2` released and unpublished under a later docs release, it is refused naming `promote
      publish --tag v2 --remote origin`; (d) with the remote's branch force-moved to the working
      `main`, it is refused, `is not an ancestor of release`, the remote unchanged; (e) the
      command's dry run prints `Tag: none: the
      release branch alone`, no tag lines, the one-refspec `push:` line and `dry run — nothing
      pushed`; a live run prints `refs/heads/release: <old> → <new>` and `published release to
      origin; no tag`, and a rerun `already published: origin holds the release branch; nothing
      pushed`.
  82. **The release remote,** each lettered item its own case: (a) `release_remote = "public"`
      parses to `manifest.release_remote == "public"`, a manifest without it gives `""`, and `" "`
      raises naming `[satellite] release_remote must be a non-blank string`; (b) with it set and
      remotes `origin` and `public`, `plan_publish(repo, "v1", "origin")` is refused, `--remote
      origin is not this repository's release remote public`, neither repository's refs moved,
      and `plan_publish(repo, "v1", "public")` gives `remote_url` the remote's URL; the dry run
      prints `Remote: origin (<url>)`.
  84. **A read-back that fails says the push was made.** With `ls-remote` failing after the push,
      by an exit of 128 (stderr `host unreachable`), a `TimeoutExpired` and an `OSError`, each its
      own case, `apply_publish` raises `RuntimeError` with §4.4's message by value, naming the
      error and `` `git ls-remote origin refs/heads/release refs/tags/v1` ``, and a new plan is
      `published`.
  85. **A remote pushed to another address is refused,** with `v1` and with no tag, each of these
      its own case: a push URL set to a second bare repository, that repository added as a second
      URL, and a `url.<other>.pushInsteadOf`; the message is §4.4's by value and the remote is never
      read. A push URL equal to the fetch URL is planned.
- **`promote framework` (§4.5): REQUIRED tests, by PROPERTY, not by name,** on a framework
  repository: a git repository with a satellite manifest, ignoring `data/` and `.env`, holding a
  `.env` of its own, and a closed factory build in its `data/`:
  20. With an untracked file under a repository-owned path, the promotion replaces and adds
      `modules/` files and deletes a repository-only one; keeps the repository's copy of each
      repository-owned path the build also holds (`README.md`, a directive, `.gitignore`); leaves
      the build's run state out and the `.env` unchanged; writes `pyproject.toml` and
      `docker-compose.yml` as rewritten for the root; runs the wire in the root; and makes one
      commit, its parent the close packet, ending `Promoted-Build: <build>`, holding the lockfiles
      the wire wrote (the root's and a module's). The untracked file is still untracked and nothing
      else is left; the namespace verification passes on the commit's files; the message names the
      close packet, the gates and the `Carried:` counts. A build that also tracks a `.env` (`git
      add -f .env`): the plan neither adds, replaces nor deletes `.env`, the promotion succeeds,
      the root's `.env` holds its own bytes after, and `.env` is not tracked. A build that moves a
      file (the root's `moved_from.py` gone, the build's `moved_to.py` holding the same bytes): the
      `Carried:` counts equal the plan's, the move one added and one deleted. A build-owned file the
      build tracks and the root's `.gitignore` ignores: the plan lists it as added, and the commit
      holds it with the carved bytes. A lockfile the root ignores and does not track, and the build
      does not hold, written by the wire: not among the commit's files.
  21. A `delta.*` build's `modules/<m>/src/delta/` lands at `src/app/` with its imports renamed, and
      so does a `scripts/` file's; no `src/delta` path is tracked after.
  22. A surviving `delta` import in an `app.*`-native build fails `carve:verify_namespace`, naming
      it; nothing is committed, and no wire step runs.
  23. A failed wire step commits nothing; `--resume-from wire` with no plan then makes the one
      commit, its parent the close packet, and its message names the close packet, the gates and
      `Plan-Source` and ends `Promoted-Build: <build>`, as a planned one's does. A window that reaches `carve:write` with no plan fails,
      naming the plan. After `--stop-after` the last wire step, with `docs/foreign.txt` written and
      `git add`ed by hand, `--resume-from seal:commit` fails with an error naming
      `docs/foreign.txt`, and HEAD is still the close packet. With `docs/zz.txt` and then
      `docs/aa.txt` staged by hand, the error names both, sorted: `docs/aa.txt` before
      `docs/zz.txt`. Each of these is a case of its own, after `--stop-after` the last wire step:
      (a) a refused seal, resumed: with a build that deletes a path HEAD tracks and
          `docs/foreign.txt` staged by hand, `--resume-from seal:commit` fails with that deletion
          staged; with the foreign file unstaged and removed, a second `--resume-from seal:commit`
          succeeds, its commit holds the deletion (`, 1 deleted, ` in its message) and not the
          foreign file, its parent is the close packet, and the status is clean;
      (b) a repository-owned path moved by hand to a build-owned one (`git mv
          .ai/_directives/Alpha.md modules/moved.md`): the seal fails naming
          `.ai/_directives/Alpha.md`, the path the move removed, and HEAD is unchanged;
      (c) a `plan: ` hand-edit committed in the build with a `Source-Commit` the root does not hold:
          `read_plan_source` raises `is not an ancestor of`, and `--resume-from seal:commit`
          succeeds, its message ending `Promoted-Build: <build>`.
  24. Each refusal of `plan_framework_promotion` is a case of its own and leaves HEAD and status
      unchanged, with no wire step run: a satellite build, a modified tracked file, another branch,
      no close packet, an unclassified build path, a build with no `docker-compose.yml`, and a
      hand-edit recording `Source-Commit: <sha>` for a commit the root does not hold (`the plan
      commit <commit, 12> records Source-Commit: <sha>, which is not an ancestor of <root>'s HEAD`).
  25. The command's dry run prints the triage (`replace <path>`, `delete  <path>`) and every step
      `PLANNED`, and writes nothing; a live run without `-y` in a non-interactive environment
      exits 2, writes nothing and prints `Refusing to promote in a non-interactive environment
      without -y` on stderr. So does a resumed one: after `-y --stop-after` the last wire step,
      `--resume-from seal:commit` without `-y`, off a terminal, exits 2 with the same stderr, and
      HEAD is still the close packet, with no `Promoted-Build` commit. With `-y` on a terminal
      (`isatty` true) nothing is asked: with an `input` that raises, the promotion exits 0. A dry
      run of a build with no plan source prints, as one line by equality, `no Plan-Source: <why>; a release publishes the publish = "plan" paths as the
      promotion holds them`, §4.2's.
  43. `seal:commit` stages only build-owned paths: with the build tracking `docs/notes.md`, which
      the root's manifest makes repository-owned, and the root holding its own untracked
      `docs/notes.md`, the plan lists it in `untracked`, the promotion succeeds, and
      `docs/notes.md` is not among the commit's files, is still untracked (the only entry `git status
      --porcelain --untracked-files=all` lists) and holds the root's bytes. Nor does it stage a
      `.env` the root tracks under a build-owned rule: edited after the last wire step, before
      `--resume-from seal:commit`, it is not among the commit's files, and HEAD's copy is unchanged.
  44. The plan the Operator confirmed is the plan that runs. Each lettered item is a case of its
      own:
      (a) through the command, live, with the prompt answered `y` after a commit in the build that
          adds `modules/core/src/delta/late.py` while the prompt is open: the promotion succeeds,
          and the root neither holds nor tracks `modules/core/src/app/late.py`;
      (b) `promote_framework(root, build, plan)` with a plan made beforehand, and
          `plan_framework_promotion` replaced by one that raises: the promotion succeeds.
  48. With the root's manifest stating `name = "directive-loop"`, the promoted root `pyproject.toml`
      reads `name = "directive-loop"`, and `docker-compose.yml`'s first line reads
      `name: "directive-loop"`, with the mount and paths still the root's. Without `name`, both
      read the root's directory name (20).
  61. A refusal of `plan_framework_promotion` reaches the Operator through `main`: with no close
      packet, `promote framework --build <b> -y` exits `2`, its stderr starts `error: ` and holds
      `no Close-Packet: <b> commit`, the root is unchanged and no wire step runs.
  69. §4.5's first refusals come in their order: a satellite build, in a root with no `.git`,
      whose build has no `docker-compose.yml`, is refused with `is a satellite build`; the same
      build with its `.ai/source_root` removed is refused with `not a git repository`, never the
      source check's; no wire step runs. The plan source is read last: with no close packet, an
      unclassified build path and a hand-edit recording a `Source-Commit` the root does not hold,
      the refusal is refusal 5's; with the packet, refusal 7's; with the path gone, refusal 8's.
  76. **The framework promotion's gates are the build's.** With `GATE_SD01_OPERATOR_PASS.md`
      (`PASS`) and `GATE_SD03a_OPERATOR_PASS.md` (`FAIL`, with `**Accepted by the Operator:** fixed
      at promotion`) in the build's `.ai/reports/`, beside a `GATE_SD02_NOTES.md` there and a
      satellite-style `GATE_Alpha_<build>.md` in the root's, `plan_framework_promotion`'s `gates`
      is exactly `[("GATE_SD01_OPERATOR_PASS.md", "PASS"), ("GATE_SD03a_OPERATOR_PASS.md", "FAIL
      (accepted by the Operator: fixed at promotion)")]`.
  78. **The licence,** with the build's root `pyproject.toml` `[project]\nname = "<build>"\nversion
      = "0.2.0"\n\n[tool.poetry]\npackages = []\n`, each lettered item its own case: (a) with
      `license = "Apache-2.0"` in the manifest, the promoted root file is exactly `[project]\nlicense
      = "Apache-2.0"\nname = "fw"\nversion = "0.2.0"\n\n[tool.poetry]\npackages = []\n`, and no
      module's `pyproject.toml` holds `license`; (b) with `license = "MIT"` after `version` in the
      build's file, that line reads `license = "Apache-2.0"` and nothing else changes; (c) with no
      key, the file is the build's with only its name rewritten; (d) with the key and the test
      world's `[tool.poetry]`-only file, `plan_framework_promotion` is refused naming `no [project]
      table`.

- **Directives from the plan commit (§4.2, §4.3, §4.5): REQUIRED tests,** by PROPERTY, not by
  name, on the satellite above, whose directive `.ai/_directives/Alpha.md` is in the commit its
  build's plan read; the plan rule (`publish = "plan"` on `.ai/_directives/**`, ahead of the rule
  that keeps `.ai/` unpublished) and an amended directive are committed after the promotion:
  26. `plan_source` gives the one commit when every plan commit read it, and `None` with its
      reason for two that differ, one with no `Source-Commit`, and none.
  27. A release of that commit, each lettered item asserted: (a) the plan rule is in `C`'s
      manifest only, committed after the promotion, never in `S`'s, and the directive is still
      published: plan entries are classified by `C`'s manifest; (b) the directive is published as
      the plan read it, not as `C` holds it; (c) a directive written after the plan is not
      published; (d) each published path is one entry; (e) the release commit carries
      `Plan-Source: <S>`; (f) the dry run prints `<n> of them from Plan-Source <S>`; (g) with the
      directive also amended between `S` and the promotion (`alpha v1` at `S`, `alpha v2` at `P`,
      `alpha v3` at `C`), it is published as `S` holds it (`alpha v1`), never as `P` holds it;
      (h) with `C`'s manifest naming the directive as its `claims` file, the claims are read as
      `S` holds it, never as `C` does: a directive citing `` `docs/x.md` `` at `S` and
      `` `private/secret.txt` `` at `C` lists exactly one claim, `<directive>:1: docs/x.md
      (unpublished path)`; (i) with a plan rule over three published paths, `plan_entries` is 3.
  28. A promotion whose `Plan-Source` is moved to a commit off the working branch is refused by
      `plan_release`, naming it, with every ref unchanged.
  29. A build with a second plan commit recording no `Source-Commit` is promoted with no
      `Plan-Source`; its release publishes the directive as the promotion holds it, prints the
      `plan_note` line, by value `the promotion <P, 12> records no Plan-Source: the publish = "plan"
      paths are published as it holds them`, and carries no `Plan-Source`.
  30. A framework repository's in-place promotion (§4.5) carries `Plan-Source` from its build's
      plan commit, and a release from it publishes a directive amended after the plan as planned.
  31. `plan_source` moves the source along hand-edits that form one line, and gives `None` with
      its reason for one that does not descend from the source before it.
  32. A synthesis commit at `A` and a hand-edit recording `B`, a descendant of `A`, each lettered
      item asserted: (a) the `promote satellite` dry run prints `plan source <B> (Plan-Source)`;
      (b) the promotion carries `Plan-Source: <B>`; (c) a directive amended after `B` is released
      as it stood at `B`; (d) (a) and (b) with the hand-edit's subject `plan: Release, <build> plan
      review rows R1-R10`, whose first word is no planned stem.
  33. A hand-edit with no trailer leaves `Plan-Source` at the synthesis commit's.
  34. A hand-edit whose `Source-Commit` is behind the repository's HEAD but does not descend from
      the synthesis commit's: no `Plan-Source`, and the dry run says why.
  35. A hand-edit whose `Source-Commit` names a commit off the working branch: `plan_promotion`
      refuses with refusal 8's message whole, `the plan commit <commit, 12> records Source-Commit:
      <sha>, which is not an ancestor of <repo>'s HEAD`, `<sha>` the full value, with HEAD and status
      unchanged; a `plan: Alpha` synthesis commit recording such a commit is refused the same way,
      naming `the plan commit Alpha`.
  36. Run from `<repo>/docs` with no `--repo`, each command reads the repository at its git top
      level, each its own case, no two sharing a test name in one file (the later would replace the
      earlier): `promote satellite --dry-run` (`Repository: <repo>`), `promote
      release --dry-run` (exit 0, `dry run — nothing written`), `promote publish --dry-run`
      (`Repository: <repo>`) and `promote records --dry-run` (`Repository: <repo>`).
- **The command module (§5.1): REQUIRED test, by PROPERTY,** on a `CommandRegistry` built as
  DeltaConsoleCore §4.1 builds it:
  41. Each lettered item its own case: (a) `delta_console.commands.release.register` on a registry
      holding no `promote` group creates it and adds exactly the leaves `satellite`, `records`,
      `release`, `publish` and `framework`, and no other group or top-level command (read through `registry.names()` and `registry.group(<name>).names()`, DeltaConsoleCore §4.1); (b) on a registry where
      the test created the `promote` group first, with a help of its own, it adds the same five
      and leaves that help as the test gave it; (c) each of the five
      parses `--framework-root`, from the registry, and dispatches to its own handler; (d) with
      every command module registered through DeltaConsoleCore's `discover_commands(registry)`, the
      `promote` group's leaves are exactly `assets`, `build`, `check`, `framework`, `gaps`,
      `publish`, `records`, `refs`, `release`, `satellite` and `tests`.
  83. The `promote` group's help, formatted with `COLUMNS=300`, holds `promote a closed framework
      build in place into the framework root and commit it once`, and never `factory`.

### 7.2 Functional Gate (operator)

A step marked **Operator step** spends model usage or removes the Operator's resources, and states
why and its expected usage; the Operator approves every such step of the span once, as one block
run by `DELTA_GATE_OPERATOR=1 deltactl gate run --build <build> --directive <stem>`. Every other
step runs at `$0` in the span, against scratch under the build's `data/gate-*/` where it would
otherwise write into the framework root. This directive has no Operator step.

- `deltactl promote --help` lists `satellite`, `records`, `release`, `publish` and `framework` beside Promote's
  six.
- `deltactl promote satellite` and `deltactl promote release`, at `$0`, on a scratch satellite (a git
  repository with a `[satellite]` manifest and no remote) and a scratch closed build of it
  under the build's `data/gate-*/`, used as the framework root: the dry run prints the
  threshold and the triage list and writes nothing; the live run makes one commit ending
  `Promoted-Build: <build>`; a release then makes the release branch's root commit with both
  trailers and its annotated tag; a second release after a repository-owned edit makes its
  child; a build-owned edit is refused naming the path. On the same scratch satellite, its
  directives declaring §8.1, the dry run of a scratch build holding a file no §8.1 lists is
  refused naming the file (refusal 9), and that of a scratch build whose `.ai/carried` lists a
  file it changed is refused naming the path (refusal 10).
- `deltactl promote publish --tag <tag> --remote <r>` to a scratch bare repository added as `<r>`:
  the dry run pushes nothing, the live run leaves exactly the release branch and the tag there, and
  a second run prints `already published`. Then, with a `docs = true` rule on the scratch
  manifest's `README.md` and a `README.md` edit committed, `deltactl promote release --docs` makes
  an untagged child of the release carrying `Docs-Source`, and `deltactl promote publish --remote
  <r>`, with no `--tag`, moves the remote's branch to it and pushes no tag. The scratch is removed after.
- `deltactl promote framework --build <b> --framework-root <scratch>`, at `$0`, on a scratch framework
  repository under the build's `data/gate-*/` (a git repository with a `[satellite]` manifest,
  ignoring `data/`, and a closed `app.*`-native build in its own `data/`): the dry run prints the
  triage and writes nothing; `--stop-after carve -y` writes the carve and passes the namespace
  verification with nothing committed; `--resume-from seal -y` then makes one commit ending
  `Promoted-Build: <build>`. With a build that deletes one build-owned file, and a repository-owned
  file staged by hand after `--stop-after carve -y`, `--resume-from seal -y` is refused naming that
  file; once it is unstaged and removed, `--resume-from seal -y` makes the one commit, holding the
  deletion alone. The wire is DeltaConsolePromote's, shown live by its gate. The
  scratch is removed after.

## 8. Structure

Release's milestones author exactly the files of §8.1, and no other directive's. A satellite's
`hard-assets.toml`, with its `[satellite]` table (§4.1), is that satellite's own policy: REQUIRED
by `promote satellite` and `promote release`, authored by no milestone.

### 8.1 Owned files

```text
delta_console/satellite.py          # §4.1–§4.4  the satellite manifest, promote satellite, promote release, promote publish (git and files only)
delta_console/inplace.py            # §4.5  promote framework: a factory build into its own framework repository, in place
delta_console/commands/release.py   # §4.2–§4.5, §5.1  register(registry): the five `promote` leaves; _satellite_repo; the handlers and their rendering
tests/test_satellite.py             # §7.1  properties 1–19, 26–29, 31–35, 39, 40, 42, 45, 46, 70–73, 75, 77, 79 and 80–82
tests/test_inplace.py               # §7.1  properties 20–25, 30, 43, 76 and 78
tests/test_commands_release.py      # §7.1  properties 36–38, 41, 74, 75 (e), 80 (e), 81 (c) and 83; DeltaConsoleCore §4.1's subcommand-flag case (1) over the five leaves
```

### 8.2 Consumes

1. **Names.**

   ```text
   from delta_console.cli import main, parse_arguments  # DeltaConsoleCore DeltaConsole/cli.main
   from delta_console.cli import resolve_framework_root  # DeltaConsoleCore DeltaConsole/cli.framework_root
   from delta_console.cli import CommandRegistry, build_parser, discover_commands  # DeltaConsoleCore DeltaConsole/cli.registry
   from delta_console.build_records import CLOSE_PACKET_TRAILER, SUPERSEDED_BY_TRAILER, accepted_fail, gate_result, satellite_root  # DeltaConsoleCore DeltaConsole/build_records.readers
   from delta_console.layout import read_layout  # DeltaConsoleCore DeltaConsole/layout.declarations
   from delta_console.layout import read_contracts, tracked_files, coverage_violations, boundary_violations  # DeltaConsoleCore DeltaConsole/layout.check
   from delta_console.seed import carried_changes  # DeltaConsoleCore DeltaConsole/seed.carried
   from delta_console.assets import MANIFEST_FILENAME, PUBLISH_PLAN, AssetRule, parse_rules  # DeltaConsolePromote DeltaConsole/assets.manifest
   from delta_console.assets import classify  # DeltaConsolePromote DeltaConsole/assets.matcher
   from delta_console.assets import tracked_paths  # DeltaConsolePromote DeltaConsole/assets.default_deny
   from delta_console.promote_build import PROMOTED_BUILD_TRAILER, is_build_run_state  # DeltaConsolePromote DeltaConsole/promote_build.run_state
   from delta_console.promote_build import is_app_native, is_rename_target, apply_namespace_rename  # DeltaConsolePromote DeltaConsole/promote_build.namespace_rename
   from delta_console.promote_build import verify_namespace  # DeltaConsolePromote DeltaConsole/promote_build.namespace_verify
   from delta_console.promote_build import PYPROJECT_PATHS, rewrite_pyproject_text, rewrite_compose_text, rewrite_gitignore_text, validate_source  # DeltaConsolePromote DeltaConsole/promote_build.carve
   from delta_console.promote_build import carved_paths, carved_file  # DeltaConsolePromote DeltaConsole/promote_build.carved_paths
   from delta_console.promote_build import MODULES  # DeltaConsolePromote DeltaConsole/promote_build.profile
   from delta_console.promote_build import host_poetry_install, docker_rebuild, container_poetry_install, verify_host_import, verify_container_import  # DeltaConsolePromote DeltaConsole/promote_build.wire
   from delta_console.steps import RunResult, Step, StepResult, run_steps  # DeltaConsolePromote DeltaConsole/steps.runner
   from delta_console.steps import FAIL, PASS  # DeltaConsolePromote DeltaConsole/steps.runner
   from delta_console import promote_build  # DeltaConsolePromote DeltaConsole/promote_build.wire
   from tests.gitrepo import git, head, init_repo, snapshot, status  # DeltaConsoleCore DeltaConsole/tests.gitrepo
   ```

   `from delta_console import promote_build` is `tests/test_inplace.py`'s, in that form: §7.1
   replaces the module's `run` and `poll_container_up`. Promote's names listed without an underscore are the public form
   DeltaConsolePromote gives each name another directive imports.

**Artifacts.**

| artifact | producer | producer-side guard |
|---|---|---|
| `B/.ai/source_root`: the satellite root, absolute, then `\n` | the factory's `init.py --source` (DeltaConsoleCore §9.3), read by Core §4.2.1's `satellite_root` | Core §4.2.1's REQUIRED readers tests |
| `B/.ai/carried`: one line `<git blob id>  <path>` per seeded file | DeltaConsoleCore's scoped `init` (its seed commit) | Core's seed tests |
| each `*.contract.md`'s `### 8.1 Owned files` and `### 8.2 Consumes` | every directive, parsed by DeltaConsoleCore's `read_layout` | Core's layout tests |
| `<repo>/hard-assets.toml`'s `[[rule]]` array | the satellite's own policy, parsed by DeltaConsolePromote §4.3's `parse_rules` | Promote §7.1 manifest properties 1–10 |
| `<repo>/.ai/reports/GATE_<stem>_<build>.md`: `**Overall Result:** <WORD>`, `**Accepted by the Operator:** <reason>` | the Project Architect's gate report, read by Core §4.2.1's `gate_result` and `accepted_fail` | Core §4.2.1's REQUIRED readers tests |
| the trailers `Close-Packet: <build>` and `Superseded-By: <build>` | the Project Architect's close-packet commit, read through Core §4.2.1's constants | Core §4.2.1's REQUIRED readers tests |
| the build's `plan: ` commits and their `Source-Commit:` trailer | the factory's planner (DeltaConsoleCore §9.5) and the architect's hand-edits; Core §4.5 writes `Source-Commit` | Core §4.5's tests |
| `Promoted-Build: <build>` on a framework's carry commit | DeltaConsolePromote §4.4 (`PROMOTED_BUILD_TRAILER`, §4.2.2) | Promote §7.1 carry properties |
