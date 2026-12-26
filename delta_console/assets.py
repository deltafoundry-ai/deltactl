"""The hard-asset manifest: `hard-assets.toml` loader, path matcher and default-deny classifier.

Pure standard library, and `rich`-free: rendering belongs to `commands/promote.py`.

First match wins, so rule ORDER is policy and a later rule never overrides an earlier one.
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

_TOP_LEVEL_KEYS = frozenset({"rule", "satellite"})
_STALE_UNMATCHED = "no tracked path matches the rule"
_STALE_SHADOWED = "every tracked path the rule matches is first matched by an earlier rule"


@dataclass
class AssetRule:
    index: int  # 1-based, the rule's place in the manifest
    paths: list[str]
    promote: str
    reason: str
    source: str = "build"
    publish: bool | str | None = None
    docs: bool = False


@dataclass
class AssetFinding:
    kind: str  # "unclassified", "stale" or "reproduced"
    subject: str
    detail: str


@dataclass
class AssetReport:
    tree_root: Path
    rules: list = field(default_factory=list)
    matches: dict = field(default_factory=dict)  # rule.index -> the paths it was first match for
    findings: list = field(default_factory=list)
    tracked: int = 0

    @property
    def has_findings(self) -> bool:
        return len(self.findings) > 0


# ---------------------------------------------------------------------------------------------
# The path matcher
# ---------------------------------------------------------------------------------------------


def _match_segments(pattern: list[str], path: list[str]) -> bool:
    if not pattern:
        return not path
    head, rest = pattern[0], pattern[1:]
    if head == "**":
        # A whole `**` segment spans zero or more path segments.
        return any(_match_segments(rest, path[skip:]) for skip in range(len(path) + 1))
    if not path:
        return False
    # Any other segment, `b**` included, is a plain glob that never crosses `/`.
    return fnmatch.fnmatchcase(path[0], head) and _match_segments(rest, path[1:])


def match_path(pattern: str, path: str) -> bool:
    return _match_segments(pattern.split("/"), path.split("/"))


# ---------------------------------------------------------------------------------------------
# The manifest
# ---------------------------------------------------------------------------------------------


def parse_rules(raw_rules: list[dict]) -> list[AssetRule]:
    rules: list[AssetRule] = []
    for index, raw in enumerate(raw_rules, start=1):
        label = f"rule {index}"
        if not isinstance(raw, dict):
            raise ValueError(f"{label}: a rule must be a table")
        unknown = sorted(str(k) for k in raw if k not in _RULE_KEYS)
        if unknown:
            raise ValueError(f"{label}: unknown key(s) {', '.join(unknown)}")

        paths = raw.get("paths")
        if not isinstance(paths, list) or not paths:
            raise ValueError(f"{label}: `paths` must be a non-empty list of patterns")
        for pattern in paths:
            if not isinstance(pattern, str) or not pattern.strip():
                raise ValueError(f"{label}: every pattern in `paths` must be a non-blank string")

        promote = raw.get("promote")
        if promote not in _PROMOTE_ACTIONS:
            raise ValueError(
                f"{label}: `promote` is required and must be one of {', '.join(_PROMOTE_ACTIONS)}"
            )

        source = raw.get("source", "build")
        if source not in _SOURCES:
            raise ValueError(f"{label}: `source` must be one of {', '.join(_SOURCES)}")

        publish = raw.get("publish")
        if "publish" in raw and not (isinstance(publish, bool) or publish == PUBLISH_PLAN):
            raise ValueError(f'{label}: `publish` must be true, false or "plan"')

        docs = raw.get("docs", False)
        if not isinstance(docs, bool):
            raise ValueError(f"{label}: `docs` must be true or false")
        if docs and (source != "parent" or publish is not True):
            raise ValueError(f'{label}: `docs = true` needs source = "parent" and publish = true')

        reason = raw.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"{label}: `reason` is required and must not be blank")

        rules.append(
            AssetRule(
                index=index,
                paths=list(paths),
                promote=promote,
                reason=reason.strip(),
                source=source,
                publish=publish,
                docs=docs,
            )
        )
    return rules


def _read_manifest(tree_root: Path | str) -> tuple[dict, list[AssetRule]]:
    manifest = Path(tree_root) / MANIFEST_FILENAME
    if not manifest.is_file():
        raise FileNotFoundError(f"no {MANIFEST_FILENAME} under {tree_root}")
    try:
        data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{manifest} is not valid TOML: {exc}") from exc
    unknown = sorted(k for k in data if k not in _TOP_LEVEL_KEYS)
    if unknown:
        raise ValueError(f"{manifest}: unknown top-level key(s) {', '.join(unknown)}")
    raw_rules = data.get("rule", [])
    if not isinstance(raw_rules, list) or not all(isinstance(r, dict) for r in raw_rules):
        raise ValueError(f"{manifest}: `rule` must be a list of tables")
    return data, parse_rules(raw_rules)


def load_manifest(tree_root: Path | str) -> list[AssetRule]:
    return _read_manifest(tree_root)[1]


def has_satellite_table(tree_root: Path | str) -> bool:
    data, _ = _read_manifest(tree_root)
    return isinstance(data.get("satellite"), dict)


# ---------------------------------------------------------------------------------------------
# The repository
# ---------------------------------------------------------------------------------------------


def tracked_paths(tree_root: Path | str) -> list[str]:
    root = Path(tree_root)
    if not (root / ".git").exists():
        raise FileNotFoundError(f"{root} is not a git repository root (no .git)")
    try:
        done = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=root,
            capture_output=True,
            timeout=_GIT_TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"git ls-files timed out after {_GIT_TIMEOUT}s in {root}") from exc
    except OSError as exc:
        raise RuntimeError(f"git ls-files could not be launched in {root}: {exc}") from exc
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git ls-files failed in {root} (exit {done.returncode}): {detail}")
    listing = done.stdout.decode("utf-8", errors="replace")
    return sorted(p for p in listing.split("\0") if p)


# ---------------------------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------------------------


def _rule_matches(rule: AssetRule, path: str) -> bool:
    return any(match_path(pattern, path) for pattern in rule.paths)


def classify(paths: list[str], rules: list[AssetRule]) -> dict[str, AssetRule | None]:
    ordered = sorted(rules, key=lambda r: r.index)
    result: dict[str, AssetRule | None] = {}
    for path in paths:
        result[path] = next((r for r in ordered if _rule_matches(r, path)), None)
    return result


def _reproduced_detail(rule: AssetRule, satellite: bool) -> str | None:
    if rule.promote == "exclude":
        return f"rule {rule.index} excludes a path inside the reproduced half"
    if rule.source == "parent":
        if satellite and rule.promote == "carry":
            return None
        return f"rule {rule.index} makes the parent win inside the reproduced half"
    return None


def check_assets(framework_root: Path | str) -> AssetReport:
    root = Path(framework_root)
    rules = load_manifest(root)
    paths = tracked_paths(root)
    satellite = has_satellite_table(root)
    classified = classify(paths, rules)

    report = AssetReport(tree_root=root, rules=rules, tracked=len(paths))
    report.matches = {rule.index: [] for rule in rules}
    for path in paths:
        rule = classified[path]
        if rule is not None:
            report.matches[rule.index].append(path)

    for path in paths:
        if classified[path] is None:
            report.findings.append(AssetFinding("unclassified", path, "no rule matched"))

    for path in paths:
        rule = classified[path]
        if rule is None or not path.startswith(_REPRODUCED_PREFIXES):
            continue
        detail = _reproduced_detail(rule, satellite)
        if detail is not None:
            report.findings.append(AssetFinding("reproduced", path, detail))

    for rule in rules:
        if report.matches[rule.index] or rule.promote in ("drop", "exclude"):
            continue
        shadowed = any(_rule_matches(rule, path) for path in paths)
        if satellite and not shadowed:
            continue
        report.findings.append(
            AssetFinding(
                "stale",
                f"rule {rule.index}",
                _STALE_SHADOWED if shadowed else _STALE_UNMATCHED,
            )
        )
    return report


# ---------------------------------------------------------------------------------------------
# The carry plan
# ---------------------------------------------------------------------------------------------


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


def _same_content(left: Path, right: Path) -> bool:
    """Two regular files by bytes; a link only to a link with the same target text. An absent
    copy (or any entry that is neither a file nor a link) is identical to nothing."""
    left_link, right_link = left.is_symlink(), right.is_symlink()
    if left_link or right_link:
        return left_link and right_link and os.readlink(left) == os.readlink(right)
    if not (left.is_file() and right.is_file()):
        return False
    if left.stat().st_size != right.stat().st_size:
        return False
    return left.read_bytes() == right.read_bytes()


def plan_carry(
    parent_root: Path | str,
    rules: list[AssetRule],
    parent_paths: list[str],
    other_root: Path | str,
    other_paths: list[str],
    *,
    other_file: Callable[[str], Path] | None = None,
) -> CarryPlan:
    """Partition the parent's tracked paths by the manifest and by content against `other`."""
    parent_root = Path(parent_root)
    other_root = Path(other_root)
    parent_set = set(parent_paths)
    other_set = set(other_paths)
    classified = classify(sorted(parent_set | other_set), rules)
    plan = CarryPlan()

    for path in sorted(parent_set):
        if classified[path] is None:
            raise ValueError(f"{path}: no hard-asset rule matches this parent path (unclassified)")

    excluded = []
    for path in sorted(parent_set | other_set):
        rule = classified[path]
        if rule is None or rule.promote != "exclude":
            continue
        if path.startswith(_REPRODUCED_PREFIXES):
            raise ValueError(
                f"rule {rule.index} excludes {path}, a path inside the reproduced half "
                f"({', '.join(_REPRODUCED_PREFIXES)})"
            )
        excluded.append(path)
    plan.exclude = excluded
    excluded_set = set(excluded)

    for path in sorted(parent_set):
        if path in excluded_set:
            continue
        rule = classified[path]
        if path not in other_set:
            getattr(plan, rule.promote).append(path)
            continue
        theirs = other_file(path) if other_file is not None else other_root / path
        if _same_content(parent_root / path, theirs):
            plan.shared_same += 1
        elif rule.source == "parent":
            plan.parent_wins.append(path)
        else:
            plan.build_kept.append(path)

    for path in sorted(other_set - parent_set):
        rule = classified[path]
        if rule is not None and rule.promote == "carry" and rule.source == "parent":
            plan.remove.append(path)

    by_lower: dict[str, list[str]] = {}
    for path in other_set:
        by_lower.setdefault(path.lower(), []).append(path)
    plan.case_collisions = sorted(
        (p, o) for p in parent_set for o in by_lower.get(p.lower(), ()) if o != p
    )
    return plan
