# Plan: DeltaConsoleRelease

**Source:** DeltaConsoleRelease Contract `.contract.md` — source of truth for all prescriptions
(signatures, constants, dataclass fields, argv, algorithms, `@produces` surfaces). This overlay
carries milestone structure only; **when overlay and Contract disagree on any prescriptive detail,
follow the Contract.**

**Starting Number:** 1

**Global sections:** §1 + §2 + §3 + §5.1 + §5.2 + §5.3 + §5.4 + §6 + §7.1 + §8

(§5.1 canonical CLI signature, §5.2 single error boundary, §5.3 $0/no-billable-path and §5.4
literal rendering are cross-cutting CLI discipline every milestone respects, so they are global.
§7.2 is the operator functional gate, intentionally mapped to no milestone.)

**Milestones:**

1. **M1 - Satellite Manifest + promote satellite (Covers Contract §4.1 + §4.2).** Author
   `delta_console/satellite.py` (`rich`-free; git and file work only): the §4.1 constants,
   `SatelliteManifest`, `parse_satellite_manifest`, `load_satellite_manifest`, `manifest_at`,
   `build_owned`, `CarryFile`, `SatellitePromotion` (`triage()`, `summary()`, `message()`),
   `plan_promotion` and `apply_promotion`, through the seam M4 reuses (`build_dir_of`,
   `plan_carry_into`, `write_carry`, `promotion_message`), reusing Promote's `parse_rules`, `classify`,
   `tracked_paths`, `is_build_run_state` and `PROMOTED_BUILD_TRAILER`, never redefining them, each
   name as §8.2 lists it. Create `delta_console/commands/release.py`: its `register(registry)`
   adds `promote satellite --build <b> [--repo] [--dry-run] [-y]` and `promote records --build <b> [--repo] [--dry-run]` (§4.2: the build's records, committed alone) to the group
   `registry.group("promote")` returns, NEVER assuming DeltaConsolePromote's module made the group
   first, and NEVER from `cli.py`; the registry gives the leaf `--framework-root`, which its
   handler resolves. `--repo` defaults through ONE resolver the three commands share,
   `_satellite_repo(repo: Path | None) -> Path` (`git rev-parse --show-toplevel`), which each
   handler calls, NEVER falling back to the current directory itself.
   **Negations, all load-bearing:**
   - NO suite, install, container or venv, and NEVER a push;
   - the satellite profile is build-owned `drop`/`build` or repository-owned `carry`/`parent`,
     NOTHING else, and every rule states `publish`;
   - `-y` means no prompt at all, on a terminal or off; without it a terminal is asked
     `Promote <build> into <repo>? [y/N]`, and no terminal is refused;
   - every refusal of `plan_promotion` comes before any write, in §4.2's order: a build NAME
     directly under `data/`, its `.ai/source_root` resolving to the repository, the repository on
     its working branch and clean but for untracked files under repository-owned paths
     (`status --porcelain -z`; a tracked change, an untracked file under a build-owned path or
     under no rule each refuses; the allowed ones are printed `left untracked <path>` and NEVER
     staged), a `Close-Packet: <build>` commit on that branch not also `Superseded-By`, the
     build's tracked files committed, every path of both trees classified (the build's run state
     excluded first, never classified or carried), every plan commit's `Source-Commit` (synthesis
     and hand-edit) a commit behind the repository's HEAD; then refusal 9, Core's layout check
     (`read_contracts`, `read_layout`, `tracked_files`, `coverage_violations`, `boundary_violations`) over the build against the
     directives at its plan source, read from git objects, NEVER the working tree's when there is
     a plan source, and refusal 10, Core's `carried_changes` over `.ai/carried` (none in an
     unseeded build); both run in the dry run, and NEITHER runs in `plan_carry_into`;
   - a repository-owned path is NEVER written, even one only the build holds;
   - each touched path is staged as a `:(literal)` pathspec, NEVER a glob; with no touched path,
     NO `git add` at all (an empty pathspec list stages the whole tree);
   - a build name that is empty, `.` or `..`, or holds `/`, is refused;
   - same means same bytes AND executable bit; a link only equals a link with the same target
     text;
   - `plan_promotion` reads every carried byte; from `apply_promotion` on, nothing reads the build
     and no `delta_console` module is imported (promoting the console replaces it under the
     running process); the commit is `--allow-empty` and ends `Promoted-Build: <build>`, after
   `Plan-Source: <sha>` ONLY when the synthesis commits all read one commit (none recorded, two
   differing, or no plan commit: no `Plan-Source`, and the command says why), moved to each
   hand-edit's `Source-Commit` in turn while each descends from the one before (else none, saying
   why); the synthesis commits (`plan: <stem>`) and the hand-edits are read from the BUILD's log,
   NEVER the repository's, and a hand-edit is ANY other `plan: ` subject holding a space after
   `plan: `, its first word NEVER required to be a planned stem (`plan: Release, <build> plan
   review rows R1-R10`); every rule's `publish` is `true`, `false` or `"plan"`.

   *Settled:* a missing build may be refused by argparse or by Core: both exit 2, and Core's
   build-flag helper is not on this directive's import list. Either is accepted without a
   declaration.

   Tests (one test per case, every fixture by value, named by the builder): the properties
   carried below; of property 36, only the `promote satellite` case, since M2 and M3 build the
   other two commands.
   *Carry:* §7.1 [The manifest] 1–10, 39–40, 42, 45–47, 49–58, 62–66, 77, 80–81; §7.1 [Directives] 33, 35–36; §7.1 [Literal] 37
   *Carry:* §8.2 1
   `@produces: DeltaConsole/satellite.manifest` `@produces: DeltaConsole/satellite.promotion` `@produces: DeltaConsole/commands.release_satellite`

2. **M2 - promote release + the Claims List (Covers Contract §4.3).** In `satellite.py`, add
   `Claim` (`render()`), `claim_tokens`, `Release` (`message()`, `claims_summary()`),
   `plan_release` and `apply_release`, reusing M1's claim constants, NEVER redefining them. Add
   `promote release (--tag <t> | --docs) [--repo] [--commit] [--dry-run]` to M1's `register` in
   `commands/release.py`, `--repo` through M1's
   `_satellite_repo`; `--commit` defaults to `refs/heads/<branch>`'s tip, NEVER `HEAD`; it
   carries the registry's `--framework-root` and NEVER resolves it.
   **Negations, all load-bearing:**
   - NEVER a push, and NEVER the working tree, the index or the working branch;
   - `plan_release`: `P` is the first `Promoted-Build` commit of `git log --first-parent C` (a
     satellite's promotion or a framework's carry commit, found by the trailer, NEVER the
     subject); a
     path changed since `P` is build-owned under P's manifest OR C's (a manifest edit never
     reclassifies code into release); refuse a released `C` (`Release-Source`), a `C` whose
     history lacks the tip's `Release-Source` (a release only moves forward), and filtered
     entries equal to the tip's (`nothing to release`); with NO local release branch, refuse when
     any `refs/remotes/<r>/<published_branch>` is at a commit carrying `Release-Source` (local
     refs only, never the remote; a tracking ref with no such trailer, a working-record backup,
     NEVER refuses);
   - a `publish = "plan"` path is published from `P`'s `Plan-Source` `S` (from `P` itself, with
     the `plan_note` line, when it has none), NEVER from `C`, its paths classified by `C`'s
     manifest, NEVER `S`'s: an amended directive goes out as
     planned and a directive written after the plan not at all; a `publish = true` path is
     `is True`, never truthy; `S` not an ancestor of `P` is REFUSED; the release commit carries
     `Plan-Source: <S>` when `P` does; claims files are read from the commit they are published
     from;
   - `apply_release` uses a temporary `GIT_INDEX_FILE` and `git commit-tree` (parent: the tip,
     none for the first), `update-ref` with the tip it read as the old value (40 zeros on a first
     release, NEVER omitted), then `tag -a`; a failed tag moves the ref back (`update-ref <ref>
     <old> <new>`, `update-ref -d <ref> <new>` on a first release) and raises `tag <tag> failed;
     <ref> moved back to <old, 12>: …` (`<ref> removed: …`), NEVER leaving the branch moved
     untagged;
   - the claims list (`[satellite] claims`, default `README.md`, each file read from the commit it
     is published from, `C` or the plan entries' commit, NEVER the working tree) is printed in the dry run and the live run before any write, and NEVER refuses a tagged release: tokens
     are backtick-span words and link targets only (no `#fragment`, `./` or trailing `/`; a URL
     is no token, NEVER its scheme stripped); a
     directory holding a published file is NEVER listed; a tag is listed unless its commit is in
     the release tip's history; the home is the real `Path.home()`, matched anywhere in a line,
     NEVER `~/`; an explicit `claims` file unpublished at `C` refuses, a missing default
     `README.md` is one line;
   - `--docs` (`plan_docs_release`, `apply_docs_release`, `DocsRelease`, `DocsChange`): the tip's
     tree with ONLY `C`'s docs paths (a `docs = true` rule of `C`'s manifest, NEVER
     `hard-assets.toml`), a docs path `C` lacks deleted; NO tag, and ONLY `Docs-Source: <C>`,
     NEVER `Release-Source` or `Promotion-Commit`; a tip carrying `Docs-Source` is a release tip
     for both commands, and its source must be in `C`'s history; NEVER on an empty release branch;
     a claim REFUSES it.

   Tests (one test per case, every fixture by value, named by the builder; each lettered item of
   13, 16, 18, 27, 32 and 70–72 its own case): the properties carried below; of property 36, only the
   `promote release` case, since M3 builds `promote publish`.
   *Carry:* §7.1 [`promote release`] 11–18, 59–60, 70–74, 79; §7.1 [Directives] 26–29, 31–36; §7.1 [Literal] 38
   *Carry:* §8.2 1
   `@produces: DeltaConsole/satellite.release` `@produces: DeltaConsole/commands.release_release`

3. **M3 - promote publish (Covers Contract §4.4).** In `satellite.py`, add `Publish`
   (`refspecs()`, `argv()`, `published`), `plan_publish` and `apply_publish`, whose `ls-remote`
   and push take M1's `_PUSH_TIMEOUT`.
   Add `promote publish [--tag <t>] --remote <r> [--repo] [--dry-run]` to M1's `register` in
   `commands/release.py`; `--remote` is
   REQUIRED, `--repo` goes through M1's `_satellite_repo`, and it carries the registry's `--framework-root` and NEVER
   resolves it.
   **Negations, all load-bearing:**
   - it pushes ONLY `git push --atomic --no-follow-tags <remote>
     refs/heads/<release>:refs/heads/<published> refs/tags/<tag>:refs/tags/<tag>`
     (`published_branch` defaults to `release`), NEVER forced, NEVER `--tags`;
   - `tag_object` is `rev-parse refs/tags/<tag>`, NEVER peeled; the tag's commit is read ONLY for
     "on the release branch" and "at the tip";
   - it reads the remote with `ls-remote` before any push and refuses a tag off the release
     branch, a remote tag at another object, a non-fast-forward (or a remote tip it lacks), and a
     remote holding one ref at the push's value but not the other (a tag behind the tip, pushed
     alone, is allowed); both refs already there is `already published`, exit 0;
   - it refuses a remote whose push URLs are not exactly its fetch URL, BEFORE reading it;
   - after the push it reads both refs back and prints old → new; a read-back that FAILS raises saying
     the push succeeded, NEVER the bare `ls-remote` error; it NEVER adds a remote, and no
     other command runs it;
   - with NO `--tag` it pushes the release branch ALONE, fast-forward only, and REFUSES when any
     commit the remote lacks is not a docs release (`Docs-Source`), naming its tag.

   Tests (one test per case, every fixture by value, named by the builder; each refusal its own
   case): the properties carried below; of property 36, only the `promote publish` case.
   *Carry:* §7.1 [`promote publish`] 19, 67–68, 75, 82, 84–85; §7.1 [Directives] 36
   *Carry:* §8.2 1
   `@produces: DeltaConsole/satellite.publish` `@produces: DeltaConsole/commands.release_publish`

4. **M4 - promote framework, in place (Covers Contract §4.5).** Author `delta_console/inplace.py`
   (`rich`-free): `LOCKFILES`, `plan_framework_promotion`, `framework_steps` and
   `promote_framework`, through M1's seam (`plan_carry_into`, `read_plan_source`, `promotion_message`, with M1's
   signatures: `plan_carry_into(build, repo, build_dir, manifest, build_paths, read)`) and Promote's
   carve and wire, imported from `promote_build.py` (`carved_paths`, `carved_file` (curried:
   `carved_file(build_dir)` returns the reader, called with each path), `is_app_native`, `is_rename_target`, `apply_namespace_rename`,
   `rewrite_pyproject_text`, `rewrite_compose_text` (its text, `[0]`), `rewrite_gitignore_text`,
   `verify_namespace(root, paths)`, `validate_source`, `host_poetry_install`, `docker_rebuild`,
   `container_poetry_install`, `verify_host_import`, `verify_container_import`: Promote's public
   names, as §8.2 lists them), NEVER a copy
   of them. Add `promote framework
   --build <b> [--dry-run] [-y] [--stop-after] [--resume-from]` to M1's `register` in
   `commands/release.py`; it resolves
   `--framework-root`, which IS the repository.
   **Negations, all load-bearing:**
   - refusals before any write, in §4.5's order; a satellite build (`.ai/source_root`) is REFUSED
     here, and the root's manifest must have a `[satellite]` table;
   - the build's bytes are the carve's: carved names, the rename for a `delta.*` build only, the
     three text rewrites for the root's name and path; the root's `.env` is NEVER read or written,
     and a `.env` the build tracks is NEVER planned or staged;
   - `carve:verify_namespace` sweeps ONLY the tree's own files (`ls-files --cached --others
     --exclude-standard`), NEVER a walk of `modules/`;
   - nothing is committed before `seal:commit`, which stages ONLY paths a build-owned rule
     classifies (HEAD's, the carved build's, `LOCKFILES`) and makes ONE `--allow-empty` commit
     through M1's `promotion_message` (`Plan-Source` included), ending `Promoted-Build: <build>`; an untracked repository-owned file stays untracked; a staged
     path outside those (one `git add`ed by hand before `--resume-from seal:commit`) raises
     `ValueError` naming it, NEVER committed. It names to `git add -A -f` ONLY paths in the index or
     on disk (NEVER one HEAD alone holds: a refused seal's staged deletion would match nothing), and
     a carved path the root ignores is staged, NEVER skipped in silence;
   - `--resume-from` runs with no plan and re-reads no refusal, refusal 8 included, but a live resumed run still asks
     unless `-y`, as a planned one does; a window reaching `carve:write` with no plan fails.

   *Settled:* a missing build may be refused by argparse or by Core: both exit 2, and Core's
   build-flag helper is not on this directive's import list. Either is accepted without a
   declaration.

   Tests (one test per case, every fixture by value, on a real git framework repository with its
   build in `data/`; Promote's `promote_build.run` replaced for every command but `git`, and
   `promote_build.poll_container_up`, for every test; named by the builder; each refusal of 24 its own case):
   the properties carried below; and §5.1's Core §4.1's subcommand-flag case (1) over this directive's five
   subcommands (`satellite`, `records`, `release`, `publish`, `framework`), all five existing here: a
   top-level `--framework-root` survives, one after the subcommand wins over it, and neither
   leaves `None`; and property 41, the command module's registration, all five leaves existing
   here.
   *Carry:* §7.1 [`promote framework`] 20–25, 43–44, 48, 61, 69, 76, 78; §7.1 [Directives] 30; §7.1 [The command module] 41, 83
   *Carry:* §8.2 1
   `@produces: DeltaConsole/inplace.promotion` `@produces: DeltaConsole/commands.release_framework`
