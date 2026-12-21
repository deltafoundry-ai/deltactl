"""The hard-asset manifest: `hard-assets.toml` rules, path matching and default-deny classification.

Pure and `rich`-free. First match wins, so rule order is policy.
"""

import filecmp
import fnmatch
import os
import subprocess
import tomllib
from dataclasses import dataclass, field
from collections.abc import Callable
from pathlib import Path

MANIFEST_FILENAME = "hard-assets.toml"
_PROMOTE_ACTIONS = ("carry", "archive", "drop", "exclude")
_SOURCES = ("build", "parent")
_RULE_KEYS = frozenset({"paths", "promote", "source", "publish", "docs", "reason"})
PUBLISH_PLAN = "plan"
_REPRODUCED_PREFIXES = ("modules/",)
_GIT_TIMEOUT = 60


@dataclass
class AssetRule:
    index: int
    paths: list[str]
    promote: str
    reason: str
    source: str = "build"
    publish: bool | str | None = None
    docs: bool = False


@dataclass
class AssetFinding:
    kind: str  # "unclassified" | "stale" | "reproduced"
    subject: str
    detail: str


@dataclass
class AssetReport:
    tree_root: Path
    rules: list = field(default_factory=list)
    matches: dict = field(default_factory=dict)
    findings: list = field(default_factory=list)
    tracked: int = 0

    @property
    def has_findings(self) -> bool:
        return bool(self.findings)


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
    """Segment by segment; only a whole `**` segment spans segments, no wildcard crosses `/`."""
    return _match_segments(pattern.split("/"), path.split("/"))


def parse_rules(raw_rules: list) -> list[AssetRule]:
    rules: list[AssetRule] = []
    for index, raw in enumerate(raw_rules, start=1):
        label = f"rule {index}"
        if not isinstance(raw, dict):
            raise ValueError(f"{label}: must be a table")
        unknown = sorted(set(raw) - _RULE_KEYS)
        if unknown:
            raise ValueError(f"{label}: unknown key(s) {', '.join(map(repr, unknown))}")
        paths = raw.get("paths")
        if (
            not isinstance(paths, list)
            or not paths
            or not all(isinstance(p, str) and p.strip() for p in paths)
        ):
            raise ValueError(f"{label}: `paths` must be a non-empty list of non-blank strings")
        promote = raw.get("promote")
        if promote not in _PROMOTE_ACTIONS:
            raise ValueError(
                f"{label}: `promote` must be one of {', '.join(_PROMOTE_ACTIONS)}, got {promote!r}"
            )
        source = raw.get("source", "build")
        if source not in _SOURCES:
            raise ValueError(
                f"{label}: `source` must be one of {', '.join(_SOURCES)}, got {source!r}"
            )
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


def _load_table(tree_root: Path) -> dict:
    path = Path(tree_root) / MANIFEST_FILENAME
    if not path.is_file():
        raise FileNotFoundError(f"no {MANIFEST_FILENAME} in {tree_root}")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path} is not valid TOML: {exc}") from exc
    unknown = sorted(set(data) - {"rule", "satellite"})
    if unknown:
        raise ValueError(f"{path}: unknown top-level key(s) {', '.join(map(repr, unknown))}")
    raw_rules = data.get("rule", [])
    if not isinstance(raw_rules, list) or not all(isinstance(r, dict) for r in raw_rules):
        raise ValueError(f"{path}: `rule` must be an array of tables ([[rule]])")
    return data


def load_manifest(tree_root: Path) -> list[AssetRule]:
    data = _load_table(tree_root)
    return parse_rules(data.get("rule", []))


def has_satellite_table(tree_root: Path) -> bool:
    return isinstance(_load_table(tree_root).get("satellite"), dict)


def classify(paths: list[str], rules: list[AssetRule]) -> dict[str, AssetRule | None]:
    result: dict[str, AssetRule | None] = {}
    for path in paths:
        winner = None
        for rule in rules:
            if any(match_path(pattern, path) for pattern in rule.paths):
                winner = rule
                break
        result[path] = winner
    return result


def tracked_paths(tree_root: Path) -> list[str]:
    root = Path(tree_root)
    if not (root / ".git").exists():
        raise FileNotFoundError(f"{root} is not a git repository root (no .git)")
    try:
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_GIT_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"git ls-files timed out in {root}") from exc
    except OSError as exc:
        raise RuntimeError(f"could not run git in {root}: {exc}") from exc
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git ls-files failed in {root}: {stderr}")
    names = result.stdout.decode("utf-8", errors="surrogateescape").split("\0")
    return sorted(name for name in names if name)


def _in_reproduced_half(path: str) -> bool:
    return path.startswith(_REPRODUCED_PREFIXES)


def check_assets(framework_root: Path) -> AssetReport:
    root = Path(framework_root)
    paths = tracked_paths(root)
    rules = load_manifest(root)
    satellite = has_satellite_table(root)
    winners = classify(paths, rules)
    report = AssetReport(tree_root=root, rules=rules, tracked=len(paths))
    report.matches = {rule.index: [] for rule in rules}
    for path in paths:
        winner = winners[path]
        if winner is not None:
            report.matches[winner.index].append(path)

    for path in paths:
        if winners[path] is None:
            report.findings.append(
                AssetFinding("unclassified", path, "no rule in hard-assets.toml classifies this path")
            )

    for path in paths:
        winner = winners[path]
        if winner is None or not _in_reproduced_half(path):
            continue
        if winner.promote == "exclude":
            detail = f"rule {winner.index} excludes a path inside the reproduced half"
        elif winner.source == "parent":
            if satellite and winner.promote == "carry":
                continue
            detail = f"rule {winner.index} makes the parent win inside the reproduced half"
        else:
            continue
        report.findings.append(AssetFinding("reproduced", path, detail))

    for rule in rules:
        if report.matches[rule.index] or rule.promote in ("drop", "exclude"):
            continue
        if satellite:
            shadowed = any(
                match_path(pattern, path) for path in paths for pattern in rule.paths
            )
            if not shadowed:
                continue
            detail = "every tracked path the rule matches is first matched by an earlier rule"
        else:
            detail = "no tracked path is first matched by this rule"
        report.findings.append(AssetFinding("stale", f"rule {rule.index}", detail))
    return report


# ---- the carry plan -----------------------------------------------------------------------------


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


def _same_copy(parent_copy: Path, other_copy: Path) -> bool:
    """Bytes for two regular files; a link only to a link with the same target text; absent: never."""
    parent_link = parent_copy.is_symlink()
    other_link = other_copy.is_symlink()
    if parent_link or other_link:
        return parent_link and other_link and os.readlink(parent_copy) == os.readlink(other_copy)
    if not (parent_copy.is_file() and other_copy.is_file()):
        return False
    return filecmp.cmp(parent_copy, other_copy, shallow=False)


def plan_carry(
    parent_root: Path,
    rules: list[AssetRule],
    parent_paths: list[str],
    other_root: Path,
    other_paths: list[str],
    *,
    other_file: Callable[[str], Path] | None = None,
) -> CarryPlan:
    parent_root = Path(parent_root)
    other_root = Path(other_root)
    parent_set = set(parent_paths)
    other_set = set(other_paths)
    everything = sorted(parent_set | other_set)
    winners = classify(everything, rules)
    plan = CarryPlan()
    for path in everything:
        rule = winners[path]
        in_parent = path in parent_set
        in_other = path in other_set
        if rule is not None and rule.promote == "exclude":
            if _in_reproduced_half(path):
                raise ValueError(
                    f"rule {rule.index} excludes {path}, a path inside the reproduced half"
                )
            plan.exclude.append(path)
            continue
        if not in_parent:
            if rule is not None and rule.promote == "carry" and rule.source == "parent":
                plan.remove.append(path)
            continue
        if rule is None:
            raise ValueError(f"{path} is unclassified: no rule in hard-assets.toml classifies it")
        if not in_other:
            getattr(plan, rule.promote).append(path)
            continue
        other_copy = other_file(path) if other_file is not None else other_root / path
        if _same_copy(parent_root / path, Path(other_copy)):
            plan.shared_same += 1
        elif rule.source == "parent":
            plan.parent_wins.append(path)
        else:
            plan.build_kept.append(path)
    by_lower: dict[str, list[str]] = {}
    for path in sorted(parent_set):
        by_lower.setdefault(path.lower(), []).append(path)
    for path in sorted(other_set):
        for parent_path in by_lower.get(path.lower(), []):
            if parent_path != path:
                plan.case_collisions.append((parent_path, path))
    plan.case_collisions.sort()
    return plan
