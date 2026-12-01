"""The hard-asset manifest: classify every tracked file, default-deny (DeltaConsolePromote §4.3).

`hard-assets.toml` at a tree's root holds an ordered array of `[[rule]]` tables. Each tracked
file is classified by the FIRST rule with a pattern matching it, so rule order is policy and a
later rule never overrides an earlier one. A tracked file no rule covers is `unclassified`; a
rule that lets the parent win, or excludes a path, inside the reproduced half (`modules/`) is a
`reproduced` finding; a rule no tracked path reaches first is `stale`. Untracked files are never
classified.

This module is `rich`-free: `commands/promote.py` renders its report.
"""

from __future__ import annotations

import fnmatch
import os
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

MANIFEST_FILENAME = "hard-assets.toml"
_PROMOTE_ACTIONS = ("carry", "archive", "drop", "exclude")
_SOURCES = ("build", "parent")
_RULE_KEYS = frozenset({"paths", "promote", "source", "publish", "reason"})
PUBLISH_PLAN = "plan"
_REPRODUCED_PREFIXES = ("modules/",)
_GIT_TIMEOUT = 60

_TOP_LEVEL_KEYS = ("rule", "satellite")
_UNCLASSIFIED_DETAIL = "unclassified: no rule in the manifest matches this tracked path"
_PARENT_WINS_DETAIL = "rule {n} makes the parent win inside the reproduced half"
_EXCLUDES_DETAIL = "rule {n} excludes a path inside the reproduced half"
_UNREACHED_DETAIL = "no tracked path matches the rule"
_SHADOWED_DETAIL = "every tracked path the rule matches is first matched by an earlier rule"


@dataclass
class AssetRule:
    """One `[[rule]]` table; `index` is its 1-based position in the manifest."""

    index: int
    paths: list[str]
    promote: str
    reason: str
    source: str = "build"
    publish: bool | str | None = None


@dataclass
class AssetFinding:
    """A manifest violation: `kind` is `unclassified`, `stale` or `reproduced`."""

    kind: str
    subject: str
    detail: str


@dataclass
class AssetReport:
    """The classification of a tree's tracked files against its manifest."""

    tree_root: Path
    rules: list = field(default_factory=list)
    matches: dict = field(default_factory=dict)
    findings: list = field(default_factory=list)
    tracked: int = 0

    @property
    def has_findings(self) -> bool:
        return len(self.findings) > 0


# --------------------------------------------------------------------------------------------
# Matching
# --------------------------------------------------------------------------------------------


def _match_segments(pattern: list[str], path: list[str]) -> bool:
    if not pattern:
        return not path
    head, rest = pattern[0], pattern[1:]
    if head == "**":
        return any(_match_segments(rest, path[skip:]) for skip in range(len(path) + 1))
    if not path:
        return False
    return fnmatch.fnmatchcase(path[0], head) and _match_segments(rest, path[1:])


def match_path(pattern: str, path: str) -> bool:
    """Segment by segment: a whole `**` spans zero or more segments; nothing else crosses `/`."""
    return _match_segments(pattern.split("/"), path.split("/"))


# --------------------------------------------------------------------------------------------
# The manifest
# --------------------------------------------------------------------------------------------


def _valid_paths(paths: object) -> bool:
    return (
        isinstance(paths, list)
        and len(paths) > 0
        and all(isinstance(item, str) and item.strip() for item in paths)
    )


def parse_rules(raw_rules: list[dict]) -> list[AssetRule]:
    """Validate each raw `[[rule]]` table; a structural error raises `ValueError` naming it."""
    rules: list[AssetRule] = []
    for index, raw in enumerate(raw_rules, start=1):
        where = f"{MANIFEST_FILENAME}: rule {index}"
        if not isinstance(raw, dict):
            raise ValueError(f"{where}: a rule must be a table")
        unknown = sorted(set(raw) - _RULE_KEYS)
        if unknown:
            raise ValueError(f"{where}: unknown key(s) {', '.join(unknown)}")
        paths = raw.get("paths")
        if not _valid_paths(paths):
            raise ValueError(f"{where}: `paths` must be a non-empty list of non-blank strings")
        promote = raw.get("promote")
        if promote is None:
            raise ValueError(f"{where}: `promote` is required")
        if promote not in _PROMOTE_ACTIONS:
            raise ValueError(
                f"{where}: unknown `promote` {promote!r} (one of {', '.join(_PROMOTE_ACTIONS)})"
            )
        source = raw.get("source", "build")
        if source not in _SOURCES:
            raise ValueError(
                f"{where}: unknown `source` {source!r} (one of {', '.join(_SOURCES)})"
            )
        publish = raw.get("publish")
        if publish is not None and not isinstance(publish, bool) and publish != PUBLISH_PLAN:
            raise ValueError(f'{where}: `publish` must be true, false or "plan"')
        reason = raw.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"{where}: a non-blank `reason` is required")
        rules.append(
            AssetRule(
                index=index,
                paths=list(paths),
                promote=promote,
                reason=reason.strip(),
                source=source,
                publish=publish,
            )
        )
    return rules


def _read_manifest(tree_root: Path | str) -> tuple[dict, list[AssetRule]]:
    path = Path(tree_root) / MANIFEST_FILENAME
    if not path.is_file():
        raise FileNotFoundError(f"no {MANIFEST_FILENAME} in {tree_root}")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path} is not valid TOML: {exc}") from exc
    unknown = sorted(set(data) - set(_TOP_LEVEL_KEYS))
    if unknown:
        raise ValueError(
            f"{path}: unknown top-level key(s) {', '.join(unknown)} "
            f"(only {', '.join(_TOP_LEVEL_KEYS)})"
        )
    raw_rules = data.get("rule", [])
    if not isinstance(raw_rules, list) or not all(isinstance(r, dict) for r in raw_rules):
        raise ValueError(f"{path}: `rule` must be an array of tables ([[rule]])")
    return data, parse_rules(raw_rules)


def load_manifest(tree_root: Path | str) -> list[AssetRule]:
    """The rules of `<tree_root>/hard-assets.toml`, in file order; a `[satellite]` table is unread."""
    return _read_manifest(tree_root)[1]


def has_satellite_table(tree_root: Path | str) -> bool:
    """Whether the (valid) manifest holds a top-level `[satellite]` table."""
    data, _ = _read_manifest(tree_root)
    return isinstance(data.get("satellite"), dict)


# --------------------------------------------------------------------------------------------
# Classification
# --------------------------------------------------------------------------------------------


def _rule_matches(rule: AssetRule, path: str) -> bool:
    return any(match_path(pattern, path) for pattern in rule.paths)


def classify(paths: list[str], rules: list[AssetRule]) -> dict[str, AssetRule | None]:
    """Each path's first matching rule, or `None`: first match wins."""
    return {path: next((r for r in rules if _rule_matches(r, path)), None) for path in paths}


def tracked_paths(tree_root: Path | str) -> list[str]:
    """Every file git tracks in `tree_root`, sorted; untracked files are never listed."""
    root = Path(tree_root)
    if not (root / ".git").exists():
        raise FileNotFoundError(f"{tree_root} is not a git repository (no .git)")
    try:
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_GIT_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"git ls-files timed out after {_GIT_TIMEOUT}s in {tree_root}"
        ) from exc
    except OSError as exc:
        raise RuntimeError(f"git ls-files could not run in {tree_root}: {exc}") from exc
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"git ls-files failed in {tree_root} (exit {result.returncode}): {stderr}"
        )
    listing = result.stdout.decode("utf-8", errors="surrogateescape")
    return sorted(item for item in listing.split("\0") if item)


def _reproduced(path: str) -> bool:
    return path.startswith(_REPRODUCED_PREFIXES)


def check_assets(framework_root: Path | str) -> AssetReport:
    """Classify every tracked file of `framework_root` against its manifest, default-deny."""
    root = Path(framework_root)
    rules = load_manifest(root)
    satellite = has_satellite_table(root)
    tracked = tracked_paths(root)
    first = classify(tracked, rules)

    report = AssetReport(tree_root=root, rules=rules, tracked=len(tracked))
    report.matches = {rule.index: [] for rule in rules}
    for path, rule in first.items():
        if rule is not None:
            report.matches[rule.index].append(path)

    for path in tracked:
        if first[path] is None:
            report.findings.append(AssetFinding("unclassified", path, _UNCLASSIFIED_DETAIL))

    for path in tracked:
        rule = first[path]
        if rule is None or not _reproduced(path):
            continue
        if rule.promote == "exclude":
            detail = _EXCLUDES_DETAIL.format(n=rule.index)
        elif rule.source == "parent":
            if satellite and rule.promote == "carry":
                continue
            detail = _PARENT_WINS_DETAIL.format(n=rule.index)
        else:
            continue
        report.findings.append(AssetFinding("reproduced", path, detail))

    for rule in rules:
        if report.matches[rule.index] or rule.promote in ("drop", "exclude"):
            continue
        shadowed = any(_rule_matches(rule, path) for path in tracked)
        if shadowed:
            detail = _SHADOWED_DETAIL
        elif satellite:
            continue
        else:
            detail = _UNREACHED_DETAIL
        report.findings.append(AssetFinding("stale", f"rule {rule.index}", detail))

    return report


# --------------------------------------------------------------------------------------------
# The carry plan (§4.4)
# --------------------------------------------------------------------------------------------


@dataclass
class CarryPlan:
    """Where each path goes when the parent's hard assets are carried into a carved tree."""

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
            f"exclude {len(self.exclude)}, remove {len(self.remove)}; shared: "
            f"{len(self.parent_wins)} parent wins, {len(self.build_kept)} build kept, "
            f"{self.shared_same} identical; {len(self.case_collisions)} case collision(s)"
        )


def _same_copy(parent_copy: Path, other_copy: Path) -> bool:
    """Bytes for regular files; a link only to a link with the same target text; absent is never."""
    if not os.path.lexists(parent_copy) or not os.path.lexists(other_copy):
        return False
    parent_link, other_link = os.path.islink(parent_copy), os.path.islink(other_copy)
    if parent_link or other_link:
        return parent_link and other_link and os.readlink(parent_copy) == os.readlink(other_copy)
    if not parent_copy.is_file() or not other_copy.is_file():
        return False
    return parent_copy.read_bytes() == other_copy.read_bytes()


def _excluded(rule: AssetRule, path: str) -> str:
    if _reproduced(path):
        raise ValueError(
            f"rule {rule.index} of {MANIFEST_FILENAME} excludes {path}, inside the reproduced "
            f"half ({', '.join(_REPRODUCED_PREFIXES)})"
        )
    return path


def plan_carry(
    parent_root: Path | str,
    rules: list[AssetRule],
    parent_paths: list[str],
    other_root: Path | str,
    other_paths: list[str],
    *,
    other_file: Callable[[str], Path] | None = None,
) -> CarryPlan:
    """Plan the carry of `parent_root`'s classified paths into a tree holding `other_paths`."""
    parent_root, other_root = Path(parent_root), Path(other_root)
    locate = other_file if other_file is not None else (lambda rel: other_root / rel)
    parent_set, other_set = set(parent_paths), set(other_paths)
    first = classify(sorted(parent_set | other_set), rules)
    plan = CarryPlan()
    excluded: set[str] = set()

    for path in sorted(parent_set):
        rule = first[path]
        if rule is None:
            raise ValueError(
                f"unclassified parent path {path}: no rule in {MANIFEST_FILENAME} matches it"
            )
        if rule.promote == "exclude":
            excluded.add(_excluded(rule, path))
        elif path in other_set:
            if _same_copy(parent_root / path, Path(locate(path))):
                plan.shared_same += 1
            elif rule.source == "parent":
                plan.parent_wins.append(path)
            else:
                plan.build_kept.append(path)
        else:
            getattr(plan, rule.promote).append(path)

    for path in sorted(other_set - parent_set):
        rule = first[path]
        if rule is None:
            continue
        if rule.promote == "exclude":
            excluded.add(_excluded(rule, path))
        elif rule.promote == "carry" and rule.source == "parent":
            plan.remove.append(path)

    plan.exclude = sorted(excluded)
    by_fold: dict[str, list[str]] = {}
    for other in sorted(other_set):
        by_fold.setdefault(other.lower(), []).append(other)
    plan.case_collisions = [
        (path, other)
        for path in sorted(parent_set)
        for other in by_fold.get(path.lower(), [])
        if other != path
    ]
    return plan
