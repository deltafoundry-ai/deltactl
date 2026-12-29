"""The hard-asset manifest: what `hard-assets.toml` says of each tracked file, default-deny.

Rules are read in file order and the first match wins. `plan_carry` says what a promotion's
carry does with each path of the parent and of the tree it is carried into.
"""

import fnmatch
import os
import subprocess
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

MANIFEST_FILENAME = "hard-assets.toml"
_PROMOTE_ACTIONS = ("carry", "archive", "drop", "exclude")
_SOURCES = ("build", "parent")
_RULE_KEYS = frozenset({"paths", "promote", "source", "publish", "docs", "reason"})
PUBLISH_PLAN = "plan"
_REPRODUCED_PREFIXES = ("modules/",)
_GIT_TIMEOUT = 60
_TOP_LEVEL_KEYS = ("rule", "satellite")


@dataclass
class AssetRule:
    index: int  # 1-based, in file order
    paths: list[str]
    promote: str
    reason: str
    source: str = "build"
    publish: bool | str | None = None
    docs: bool = False


@dataclass
class AssetFinding:
    kind: str  # "unclassified", "stale" or "reproduced"
    subject: str  # a path, or `rule <n>` for a stale rule
    detail: str


@dataclass
class AssetReport:
    tree_root: Path
    rules: list = field(default_factory=list)
    matches: dict = field(default_factory=dict)  # rule index -> the paths it is first match for
    findings: list = field(default_factory=list)
    tracked: int = 0

    @property
    def has_findings(self) -> bool:
        return len(self.findings) > 0


# --- Matching ------------------------------------------------------------------------------------


def match_path(pattern: str, path: str) -> bool:
    """Whether `pattern` matches `path`, segment by segment: only a whole `**` spans segments."""
    segments = path.split("/")
    # reached[i]: the pattern read so far can consume exactly the first i segments.
    reached = [True] + [False] * len(segments)
    for part in pattern.split("/"):
        if part == "**":
            first = reached.index(True) if True in reached else len(reached)
            reached = [i >= first for i in range(len(reached))]
        else:
            reached = [False] + [
                reached[i] and fnmatch.fnmatchcase(segment, part)
                for i, segment in enumerate(segments)
            ]
    return reached[-1]


def _rule_matches(rule: AssetRule, path: str) -> bool:
    return any(match_path(pattern, path) for pattern in rule.paths)


def classify(paths: list[str], rules: list[AssetRule]) -> dict[str, AssetRule | None]:
    """Each path's first matching rule, or None."""
    return {path: next((r for r in rules if _rule_matches(r, path)), None) for path in paths}


# --- The manifest --------------------------------------------------------------------------------


def _non_blank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _parse_rule(index: int, raw: dict) -> AssetRule:
    def refuse(problem: str) -> ValueError:
        return ValueError(f"rule {index}: {problem}")

    unknown = sorted(set(raw) - _RULE_KEYS)
    if unknown:
        raise refuse(f"unknown key(s): {', '.join(unknown)}")
    paths = raw.get("paths")
    if not (isinstance(paths, list) and paths and all(_non_blank(path) for path in paths)):
        raise refuse("`paths` must be a non-empty list of non-blank strings")
    promote = raw.get("promote")
    if promote not in _PROMOTE_ACTIONS:
        raise refuse(f"`promote` is required, one of {', '.join(_PROMOTE_ACTIONS)}")
    source = raw.get("source", "build")
    if source not in _SOURCES:
        raise refuse(f"`source` must be one of {', '.join(_SOURCES)}")
    publish = raw.get("publish")
    if "publish" in raw and not (isinstance(publish, bool) or publish == PUBLISH_PLAN):
        raise refuse(f'`publish` must be true, false or "{PUBLISH_PLAN}"')
    docs = raw.get("docs", False)
    if not isinstance(docs, bool):
        raise refuse("`docs` must be true or false")
    if docs and not (source == "parent" and publish is True):
        raise refuse('`docs = true` needs source = "parent" and publish = true')
    reason = raw.get("reason")
    if not _non_blank(reason):
        raise refuse("`reason` is required and must not be blank")
    return AssetRule(index, list(paths), promote, reason.strip(), source, publish, docs)


def parse_rules(raw_rules: list[dict]) -> list[AssetRule]:
    """The rules of the manifest's `[[rule]]` tables; a ValueError names the first bad one."""
    return [_parse_rule(index, raw) for index, raw in enumerate(raw_rules, 1)]


def _read_manifest(tree_root: Path) -> tuple[list[AssetRule], dict]:
    """The checked rules and the whole parsed manifest."""
    path = Path(tree_root) / MANIFEST_FILENAME
    try:
        manifest = tomllib.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:  # bad TOML, or bytes that are not UTF-8
        raise ValueError(f"{path}: {exc}") from exc
    unknown = sorted(set(manifest) - set(_TOP_LEVEL_KEYS))
    if unknown:
        raise ValueError(f"{path}: unknown top-level key(s): {', '.join(unknown)}")
    raw_rules = manifest.get("rule", [])
    if not isinstance(raw_rules, list):
        raise ValueError(f"{path}: `rule` must be an array of tables ([[rule]])")
    for index, raw in enumerate(raw_rules, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"{path}: rule {index} is not a table; `rule` must be [[rule]]")
    return parse_rules(raw_rules), manifest


def load_manifest(tree_root: Path) -> list[AssetRule]:
    """The rules of `tree_root`'s manifest. A `[satellite]` table is accepted and not read."""
    return _read_manifest(tree_root)[0]


def has_satellite_table(tree_root: Path) -> bool:
    return isinstance(_read_manifest(tree_root)[1].get("satellite"), dict)


# --- The tree ------------------------------------------------------------------------------------


def tracked_paths(tree_root: Path) -> list[str]:
    """The files git tracks in the repository rooted at `tree_root`, sorted."""
    if not (Path(tree_root) / ".git").exists():  # a directory, or a worktree's file
        raise FileNotFoundError(f"not a git repository root (no .git): {tree_root}")
    try:
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=tree_root,
            capture_output=True,
            timeout=_GIT_TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise RuntimeError(f"git ls-files could not run in {tree_root}: {exc}") from exc
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(
            f"git ls-files exited {result.returncode} in {tree_root}: {message}"
        )
    # Bytes, so no file name is altered. An unmerged path is listed once per stage.
    names = result.stdout.decode("utf-8", "surrogateescape").split("\0")
    return sorted({name for name in names if name})


# --- The check -----------------------------------------------------------------------------------


def _reproduced(path: str, rule: AssetRule, satellite: bool) -> AssetFinding | None:
    if rule.promote == "exclude":
        detail = f"rule {rule.index} excludes a path inside the reproduced half"
    elif rule.source == "parent" and not (satellite and rule.promote == "carry"):
        detail = f"rule {rule.index} makes the parent win inside the reproduced half"
    else:
        return None
    return AssetFinding("reproduced", path, detail)


def _stale(
    rule: AssetRule, matched: list[str], paths: list[str], satellite: bool
) -> AssetFinding | None:
    if matched or rule.promote in ("drop", "exclude"):
        return None
    if not satellite:
        detail = "no tracked path is first matched by this rule"
    elif any(_rule_matches(rule, path) for path in paths):
        detail = "every tracked path the rule matches is first matched by an earlier rule"
    else:
        return None
    return AssetFinding("stale", f"rule {rule.index}", detail)


def check_assets(framework_root: Path) -> AssetReport:
    """Every tracked file against the manifest: unclassified, then reproduced, then stale."""
    rules = load_manifest(framework_root)
    paths = tracked_paths(framework_root)
    satellite = has_satellite_table(framework_root)

    classified = classify(paths, rules)
    matches: dict[int, list[str]] = {rule.index: [] for rule in rules}
    for path, rule in classified.items():
        if rule is not None:
            matches[rule.index].append(path)

    findings = [
        AssetFinding("unclassified", path, "no manifest rule matches")
        for path, rule in classified.items()
        if rule is None
    ]
    findings += [
        finding
        for path, rule in classified.items()
        if rule is not None and path.startswith(_REPRODUCED_PREFIXES)
        if (finding := _reproduced(path, rule, satellite))
    ]
    findings += [
        finding
        for rule in rules
        if (finding := _stale(rule, matches[rule.index], paths, satellite))
    ]
    return AssetReport(framework_root, rules, matches, findings, len(paths))


# --- The carry plan ------------------------------------------------------------------------------


@dataclass
class CarryPlan:
    carry: list[str] = field(default_factory=list)
    archive: list[str] = field(default_factory=list)
    drop: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    parent_wins: list[str] = field(default_factory=list)
    build_kept: list[str] = field(default_factory=list)
    shared_same: int = 0
    remove: list[str] = field(default_factory=list)
    case_collisions: list[tuple[str, str]] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"carry {len(self.carry)}, archive {len(self.archive)}, drop {len(self.drop)}, "
            f"exclude {len(self.exclude)}, remove {len(self.remove)}; "
            f"shared: {len(self.parent_wins)} parent wins, {len(self.build_kept)} build kept, "
            f"{self.shared_same} identical; {len(self.case_collisions)} case collision(s)"
        )


def _identical(mine: Path, theirs: Path) -> bool:
    """A link is identical only to a link with the same target text; an absent copy to nothing."""
    if mine.is_symlink() or theirs.is_symlink():
        return (
            mine.is_symlink()
            and theirs.is_symlink()
            and os.readlink(mine) == os.readlink(theirs)
        )
    return mine.is_file() and theirs.is_file() and mine.read_bytes() == theirs.read_bytes()


def plan_carry(
    parent_root: Path,
    rules: list[AssetRule],
    parent_paths: list[str],
    other_root: Path,
    other_paths: list[str],
    *,
    other_file: Callable[[str], Path] | None = None,
) -> CarryPlan:
    """What carrying the parent's files into the other tree does with each path of either.

    `other_file` says where the other tree's copy of a path is read, when not at
    `other_root / path`. A ValueError names an unclassified parent path, or an excluded path
    in the reproduced half.
    """
    ours, theirs = set(parent_paths), set(other_paths)
    plan = CarryPlan()

    for path, rule in classify(sorted(ours | theirs), rules).items():
        if rule is not None and rule.promote == "exclude":
            if path.startswith(_REPRODUCED_PREFIXES):
                raise ValueError(
                    f"rule {rule.index} excludes {path}, a path inside the reproduced half"
                )
            plan.exclude.append(path)
        elif path not in ours:
            # The parent is authoritative for its own files: one it retired does not return.
            if rule is not None and rule.promote == "carry" and rule.source == "parent":
                plan.remove.append(path)
        elif rule is None:
            raise ValueError(f"no manifest rule matches the parent's {path}")
        elif path not in theirs:
            getattr(plan, rule.promote).append(path)  # "carry", "archive" or "drop"
        else:
            copy = Path(other_root) / path if other_file is None else other_file(path)
            if _identical(Path(parent_root) / path, copy):
                plan.shared_same += 1
            elif rule.source == "parent":
                plan.parent_wins.append(path)
            else:
                plan.build_kept.append(path)

    folded: dict[str, list[str]] = {}
    for path in sorted(theirs):
        folded.setdefault(path.lower(), []).append(path)
    plan.case_collisions = [
        (mine, other)
        for mine in sorted(ours)
        for other in folded.get(mine.lower(), [])
        if other != mine
    ]
    return plan
