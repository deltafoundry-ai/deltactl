# Strategic Directive: DeltaConsoleRelease — Contract

## 1. Project Goal

**DeltaConsoleRelease** — a satellite's promotion, release and publication: `promote satellite`,
`promote release` and `promote publish` ($0); and a framework repository's in-place promotion,
`promote framework` ($0), which promotes a factory build the way a satellite is promoted. Third directive in the **Core →
Promote → Release → Cycle** chain; its command module adds four leaves to the `promote` group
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
the same repo. Its own command module, `delta_console/commands/release.py`, adds its four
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

The four commands extend the CLI shell, the error boundary, `resolve_framework_root` and the
command registry that DeltaConsoleCore builds, and the `promote` group, which DeltaConsolePromote's
module and this directive's each ask the registry for.

### 4.1 The Satellite Manifest (`delta_console/satellite.py`)

**Constants:** `SATELLITE_TABLE = "satellite"`; `_SATELLITE_KEYS = frozenset({"threshold",
"branch", "release", "claims", "published_branch", "name"})`; `_DEFAULT_BRANCH = "main"`; `_DEFAULT_RELEASE = "release"`;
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
  list. Absent, it is `None`, and the list reads `_DEFAULT_CLAIMS`. `published_branch` (optional,
  a non-blank string) is the remote branch `promote publish` writes the release branch to; it
  defaults to the value of `release`. `name` (optional, a non-blank string) is the distribution's
  name, which `promote framework` (§4.5) writes in place of the root's directory name.
- **The satellite profile.** A rule is build-owned (`promote = "drop"`, `source = "build"`: the
  build's copy wins, and a path only the repository holds is deleted) or repository-owned
  (`promote = "carry"`, `source = "parent"`: the repository's copy stays, and the build's copy
  never enters, even where only the build holds the path). `archive`, `exclude` and every other
  pairing are refused. Every rule states `publish`: `true`, `false` or `"plan"`
  (DeltaConsolePromote §4.3's `PUBLISH_PLAN`), which §4.3 publishes from the build's plan
  commit.
- `SatelliteManifest(rules, threshold, branch="main", release="release", claims=None,
  published_branch="", name="")`; an empty `published_branch` becomes `release` on construction.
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
raises (`ValueError`, or `FileNotFoundError` for a missing build or manifest) before any write:
1. `build` is a name directly under `<framework root>/data/`, never a path: one that is empty,
   `.` or `..`, or holds `/`, is refused.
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
- `untracked`: refusal 4's allowed untracked files.

`plan_promotion` reads the bytes, executable bit or link target of every added and replaced file
into the plan (`CarryFile(path, data, mode)`, `mode` `0o100644`, `0o100755` or `0o120000`).

**The seam §4.5 reuses.** Refusal 1 is `build_dir_of(framework_root, build) -> Path`. Refusals 4–7
and the plan are `plan_carry_into(build, repo, build_dir, manifest, build_paths, read) ->
SatellitePromotion`: `build_paths` are the build's paths as the repository would hold them, and
`read(path) -> CarryFile` gives each one's content as it would be written. `plan_promotion` passes
the build's tracked paths minus run state, each read as it is. `plan_carry_into` fills every field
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
calls with its own fields, `summary()` and `plan_source`; it writes `Plan-Source: <source>` when
`source` is not `None`.

**The command:** it prints the build, repository and branch, the threshold (`the Operator's
call`), the build's HEAD and the close packet, the plan source (`plan source <sha> (Plan-Source)`,
or `no Plan-Source: <why>; a release publishes the publish = "plan" paths as the promotion holds
them`), then `Triage: <n> file(s) the carry deletes or
replaces under build-owned paths` with the triage lines; when `untracked` is not empty, `<n>
untracked file(s) under repository-owned paths, never staged:` and a line `left untracked <path>`
for each; then `carry: <summary>`. `--dry-run` stops there, `dry run — nothing written`, exit 0. A live run asks `Promote <build> into <repo>?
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
- Do NOT let the carry write a repository-owned path, or a build's run state.
- Do NOT import a `delta_console` module, or read the build, after the first write of a promotion.

`@produces: DeltaConsole/satellite.promotion`
`@produces: DeltaConsole/commands.release_satellite`

### 4.3 Command: `promote release`, and the claims list

**`promote release --tag <tag> [--repo <path>] [--commit <sha>] [--dry-run] [--framework-root]`.**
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
  remote`, is at a commit carrying `Release-Source` (`<release> has been published: <ref> is at
  <sha>, a release commit, …; a fix is the next version: restore <release> from it (git branch
  <release> <ref>) and release again`). Local refs only: no remote is read. A remote-tracking ref
  of a working branch carries no `Release-Source`, so a backup of the working record never
  blocks a first release;
- `C` already released: a commit of the release branch whose `Release-Source` is `C`;
- **a release behind the last:** the release tip's `Release-Source` is not an ancestor of `C`
  (`a release only moves forward`); a tip with no `Release-Source` is refused as not made by this
  command;
- a path of `C`'s tree no rule of `C`'s manifest classifies;
- **a plan source not behind the promotion:** `P` carries `Plan-Source: <S>`, and `S` is not a
  commit of the repository, or not an ancestor of `P` (`the promotion <P, 12> records Plan-Source:
  <S>, which is not an ancestor of it: its directives cannot be published`);
- **nothing to publish:** no published path (below), or the filtered entries equal the release
  tip's (`git ls-tree -r --full-tree`), `nothing to release`;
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
within a line, of the tokens.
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
  / `>`, without trailing `.,;:`. A `~/` path, and a placeholder such as `/Users/<you>/`, is never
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
- Do NOT refuse a release for a listed claim: the list is printed, and the satellite's release
  check decides each line. Do NOT read a claims file from the working tree.
- Do NOT publish a `publish = "plan"` path from `C`, and do NOT read the build to find `S`: only
  the promotion's `Plan-Source`.

`@produces: DeltaConsole/satellite.release`
`@produces: DeltaConsole/commands.release_release`

### 4.4 Command: `promote publish`

**`promote publish --tag <tag> --remote <name> [--repo <path>] [--dry-run]
[--framework-root]`.** `--remote` is required: a satellite's other remote may back up its private
working record. `--repo` as for `promote satellite` (§4.2); `--framework-root` is the registry's and never resolved, as for
`release` (§4.3). `plan_publish(repo, tag, remote) -> Publish` takes `release` and
`published_branch` from the working tree's manifest, `load_satellite_manifest(repo)`, as `promote
release` does, never from a commit's (`manifest_at`): a satellite whose manifest is unpublished has
none on its release branch. It reads the remote with `git ls-remote
<remote> refs/heads/<published> refs/tags/<tag>` only, and raises `ValueError` before any push
for:
- a `published_branch` that fails `git check-ref-format refs/heads/<published>`;
- a repository with no remote (`has no remote: the Operator adds the release remote …; the
  console never does`), or no remote `<remote>` (naming the remotes it has);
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
remote_tag)`, the last two `None` when absent. `tag_object` is `git rev-parse refs/tags/<tag>`,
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
ref's old and new value.

**The command** prints the tag, repository and remote, the release tip and the remote's published
branch (`now <sha or absent>`), and the tag's object and the remote's (`absent` when it has none).
When `published` is true it prints `already published: <remote> holds both refs; nothing pushed`
and exits 0. Otherwise it prints `push: <argv>`. `--dry-run` then stops, `dry run — nothing
pushed`, exit 0. A live run prints `<ref>: <old or (none)> → <new>` for each ref, read back from
the remote, and ends `published <tag> to <remote>`.

**Negations:**
- Do NOT peel `tag_object`, or compare the remote's tag by its commit: another annotated tag
  object on the same commit is a tag at another object.
- Do NOT push from `promote publish` any ref but the two refspecs: never the working branch,
  another tag, `--tags`, `--all`, `--mirror` or followed tags, and never `--force` or a `+`
  refspec. Do NOT add, rename or remove a remote. Do NOT run `promote publish` from another
  command.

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
     name;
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
- `seal:commit`: stages, with `git add -A` and `:(literal)` pathspecs, each path a build-owned rule
  of the root's working-tree manifest classifies among HEAD's tracked paths, the carved build's
  paths and `LOCKFILES`, when it exists or HEAD tracks it; then commits with `--allow-empty` and
  `promotion_message`, carrying `Plan-Source` as §4.2's does and ending `Promoted-Build: <build>`. Its `Carried:` counts the staged entries
  (`A` added; `M` and `T` replaced; `D` deleted), read with `git diff --cached --name-status
  --no-renames -z`, so a moved file is one added and one deleted entry, never an `R`; `unchanged`
  is the build-owned files present after, minus the added and replaced. Nothing else is staged: an untracked file under a
  repository-owned path stays untracked. Before committing, it reads the index: a staged path
  outside the paths it staged (one staged by hand before `--resume-from seal:commit`) raises
  `ValueError` naming each such path, sorted, and nothing is committed.

`promote_framework(framework_root, build, plan, *, dry_run=False, stop_after=None,
resume_from=None, on_step=None) -> RunResult`. It runs the plan it is given, and plans only when
given none and not resuming: the command plans once, before its prompt, and passes that plan, so
the steps write the set the Operator confirmed. Nothing is committed before `seal:commit`, so a
failed step leaves the carve uncommitted in the root, and `--resume-from <step>` re-enters with no
plan: the refusals are not re-read. With no plan, `seal:commit` reads the message's facts (the
build's HEAD, its planned-from commits and `Plan-Source`, the gates, the close packet and the
threshold) from the build and the root, without refusing, so a resumed commit's message equals a
planned one's.

**The command:** without `--resume-from` it plans, then prints the build, root and branch, the
threshold, the build's HEAD and the close packet, the plan source line, the triage list, the untracked files left and
`carry: <summary>`, as §4.2's command does; with it, one line saying the plan and the refusals are
not re-read. A live run asks `Promote <build> into <root>? [y/N]` unless `-y`, refusing as §4.2's
does in a non-interactive environment and when declined. Each step prints its status and detail.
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
(DeltaConsoleCore §4.1); `main` is sync. The four subcommands are leaves of the `promote` group,
added by `delta_console/commands/release.py`'s `register(registry)`: it calls
`registry.group("promote")` with no help of its own (the group's help is DeltaConsolePromote's),
then `CommandGroup.command(<name>, help=…, handler=…)` for `satellite`, `release`, `publish` and
`framework`, and adds each leaf's own arguments to the parser it returns. The registry gives every
leaf `--framework-root` and its handler; the module declares neither, names no other group or
top-level command, and imports nothing of DeltaConsolePromote's command module. `promote satellite` and `promote framework` resolve the root with
`resolve_framework_root(args.framework_root)` (DeltaConsoleCore §4.1), since a build is under
`<framework root>/data/`. `promote release` and `promote publish` carry it and never resolve it:
they read only their satellite. DeltaConsoleCore §4.1's subcommand-flag case (1) runs over this directive's
four subcommands (`satellite`, `release`, `publish`, `framework`), and its test belongs to §4.5's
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
  1. The manifest defaults `branch` to `main` and `release` to `release`, and keeps named ones.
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

     Plan-Source: <sha>                                 (only when read_plan_source gives one)
     Promoted-Build: <build>
     ```

     It names the build and its HEAD, `Planned from: <stem> <Source-Commit>`, `Gates:`
     with each report's result, the close packet and the threshold, carries `Plan-Source:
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
     dirty build, and an unclassified path in the build and one in the repository.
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
- **`promote release` and the claims list (§4.3): REQUIRED tests, by PROPERTY, not by name,** on
  a satellite promoted as above:
  11. The first release is a root commit whose tree is exactly the published paths, carrying
      `Promotion-Commit: <P>` and `Release-Source: <P>`; the release branch is on it and an
      annotated tag names it; HEAD, status and index are unchanged. A commit laid out as
      `promote build`'s carry commit (subject, counts line, a bulleted section, then
      `Promoted-Build: <build>`) is found as `P`, naming its build.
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
      trailing comma, while a sibling sharing the home's prefix, a `~/` path and a `/Users/<you>/`
      placeholder are not. The kinds are §4.1's constants, each by value: `CLAIM_PATH = "unpublished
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
      tag published without the branch, and the branch published without the tag. A satellite
      whose manifest is `publish = false`, so that the release tip holds no `hard-assets.toml`,
      publishes as any other: the branch names come from the working tree's manifest.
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
      `Carried:` counts equal the plan's, the move one added and one deleted.
  21. A `delta.*` build's `modules/<m>/src/delta/` lands at `src/app/` with its imports renamed, and
      so does a `scripts/` file's; no `src/delta` path is tracked after.
  22. A surviving `delta` import in an `app.*`-native build fails `carve:verify_namespace`, naming
      it; nothing is committed, and no wire step runs.
  23. A failed wire step commits nothing; `--resume-from wire` with no plan then makes the one
      commit, its parent the close packet, and its message names the close packet, the gates and
      `Plan-Source` and ends `Promoted-Build: <build>`, as a planned one's does. A window that reaches `carve:write` with no plan fails,
      naming the plan. After `--stop-after` the last wire step, with `docs/foreign.txt` written and
      `git add`ed by hand, `--resume-from seal:commit` fails with an error naming
      `docs/foreign.txt`, and HEAD is still the close packet.
  24. Each refusal of `plan_framework_promotion` is a case of its own and leaves HEAD and status
      unchanged, with no wire step run: a satellite build, a modified tracked file, another branch,
      no close packet, an unclassified build path, a build with no `docker-compose.yml`, and a
      hand-edit recording `Source-Commit: <sha>` for a commit the root does not hold (`the plan
      commit <commit, 12> records Source-Commit: <sha>, which is not an ancestor of <root>'s HEAD`).
  25. The command's dry run prints the triage (`replace <path>`, `delete  <path>`) and every step
      `PLANNED`, and writes nothing; a live run without `-y` in a non-interactive environment
      exits 2 and writes nothing.
  43. `seal:commit` stages only build-owned paths: with the build tracking `docs/notes.md`, which
      the root's manifest makes repository-owned, and the root holding its own untracked
      `docs/notes.md`, the plan lists it in `untracked`, the promotion succeeds, and
      `docs/notes.md` is not among the commit's files, is still untracked (the only entry `git status
      --porcelain --untracked-files=all` lists) and holds the root's bytes.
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
      (unpublished path)`.
  28. A promotion whose `Plan-Source` is moved to a commit off the working branch is refused by
      `plan_release`, naming it, with every ref unchanged.
  29. A build with a second plan commit recording no `Source-Commit` is promoted with no
      `Plan-Source`; its release publishes the directive as the promotion holds it, prints the
      `plan_note` line, and carries no `Plan-Source`.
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
      level, each its own case: `promote satellite --dry-run` (`Repository: <repo>`), `promote
      release --dry-run` (exit 0, `dry run — nothing written`) and `promote publish --dry-run`
      (`Repository: <repo>`).
- **The command module (§5.1): REQUIRED test, by PROPERTY,** on a `CommandRegistry` built as
  DeltaConsoleCore §4.1 builds it:
  41. Each lettered item its own case: (a) `delta_console.commands.release.register` on a registry
      holding no `promote` group creates it and adds exactly the leaves `satellite`, `release`,
      `publish` and `framework`, and no other group or top-level command (read through `registry.names()` and `registry.group(<name>).names()`, DeltaConsoleCore §4.1); (b) on a registry where
      the test created the `promote` group first, with a help of its own, it adds the same four
      and leaves that help as the test gave it; (c) each of the four
      parses `--framework-root`, from the registry, and dispatches to its own handler.

### 7.2 Functional Gate (operator)

A step marked **Operator step** spends model usage or removes the Operator's resources, and states
why and its expected usage; the Operator approves every such step of the span once, as one block
run by `DELTA_GATE_OPERATOR=1 deltactl gate run --build <build> --directive <stem>`. Every other
step runs at `$0` in the span, against scratch under the build's `data/gate-*/` where it would
otherwise write into the framework root. This directive has no Operator step.

- `deltactl promote --help` lists `satellite`, `release`, `publish` and `framework` beside Promote's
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
- `deltactl promote publish --remote <r>` to a scratch bare repository added as `<r>`: the dry run
  pushes nothing, the live run leaves exactly the release branch and the tag there, and a second
  run prints `already published`. The scratch is removed after.
- `deltactl promote framework --build <b> --framework-root <scratch>`, at `$0`, on a scratch framework
  repository under the build's `data/gate-*/` (a git repository with a `[satellite]` manifest,
  ignoring `data/`, and a closed `app.*`-native build in its own `data/`): the dry run prints the
  triage and writes nothing; `--stop-after carve -y` writes the carve and passes the namespace
  verification with nothing committed; `--resume-from seal -y` then makes one commit ending
  `Promoted-Build: <build>`. The wire is DeltaConsolePromote's, shown live by its gate. The
  scratch is removed after.

## 8. Structure

Release's milestones author exactly the files of §8.1, and no other directive's. A satellite's
`hard-assets.toml`, with its `[satellite]` table (§4.1), is that satellite's own policy: REQUIRED
by `promote satellite` and `promote release`, authored by no milestone.

### 8.1 Owned files

```text
delta_console/satellite.py          # §4.1–§4.4  the satellite manifest, promote satellite, promote release, promote publish (git and files only)
delta_console/inplace.py            # §4.5  promote framework: a factory build into its own framework repository, in place
delta_console/commands/release.py   # §4.2–§4.5, §5.1  register(registry): the four `promote` leaves; _satellite_repo; the handlers and their rendering
tests/test_satellite.py             # §7.1  properties 1–19, 26–29, 31–35, 39, 40, 42, 45 and 46
tests/test_inplace.py               # §7.1  properties 20–25, 30 and 43
tests/test_commands_release.py      # §7.1  properties 36–38 and 41; DeltaConsoleCore §4.1's subcommand-flag case (1) over the four leaves
```

### 8.2 Consumes

1. **Names.**

   ```text
   from delta_console.cli import main, parse_arguments  # DeltaConsoleCore DeltaConsole/cli.main
   from delta_console.cli import resolve_framework_root  # DeltaConsoleCore DeltaConsole/cli.framework_root
   from delta_console.cli import CommandRegistry, build_parser  # DeltaConsoleCore DeltaConsole/cli.registry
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
   from tests.gitrepo import git, head, snapshot, status  # DeltaConsoleCore DeltaConsole/tests.gitrepo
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
