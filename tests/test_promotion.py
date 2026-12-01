"""The promotion-gap detector (DeltaConsolePromote §4.1, §7.1)."""

import ast
import subprocess
import textwrap
from pathlib import Path

import pytest

from delta_console import promotion
from delta_console.promotion import (
    ConstantGap,
    GapUnit,
    PromotionGapReport,
    _score,
    build_report,
    extract_comparison_literals,
    extract_constants,
    extract_symbols,
    iter_source_files,
    load_directive_prose,
    load_suppressions,
    resolve_prose_root,
    resolve_tree_root,
)

_BOUNDARIES = ("claude", "docker", "poetry")


@pytest.fixture(autouse=True)
def _no_boundary(monkeypatch):
    """No test here may start `claude`, `docker` or `poetry`: such a call fails at once."""
    real = subprocess.Popen.__init__

    def guarded(self, args, *rest, **kwargs):
        argv0 = args[0] if isinstance(args, (list, tuple)) else str(args).split()[0]
        if Path(str(argv0)).name in _BOUNDARIES:
            raise AssertionError(f"test reached the {argv0} boundary")
        return real(self, args, *rest, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", guarded)


def write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))
    return root


def by_name(gaps):
    return {gap.name: gap for gap in gaps}


# --------------------------------------------------------------------------------------------
# §7.1 [Verdict] 1
# --------------------------------------------------------------------------------------------


def test_verdict_and_missing():
    def gap(*covered):
        units = [GapUnit(f"unit-{i}", c) for i, c in enumerate(covered)]
        return ConstantGap("_X", "a.py", 1, "collection", units)

    assert gap(True, True).verdict == "COVERED"
    assert gap(True, True).missing == []
    assert gap(False, False).verdict == "GAP"
    assert gap(False, False).missing == ["unit-0", "unit-1"]
    assert gap(True, False).verdict == "PARTIAL"
    assert gap(True, False).missing == ["unit-1"]
    assert gap(False, True).verdict == "PARTIAL"
    assert gap(False, True).missing == ["unit-0"]


def test_report_defaults_are_not_shared():
    first, second = PromotionGapReport(Path("a")), PromotionGapReport(Path("b"))
    first.constants.append(ConstantGap("_X", "a.py", 1, "string"))
    assert second.constants == [] and second.symbols == []
    assert ConstantGap("_A", "a.py", 1, "string").units is not ConstantGap("_B", "a.py", 1, "string").units


# --------------------------------------------------------------------------------------------
# §7.1 [Tier 1 extraction] 1–2
# --------------------------------------------------------------------------------------------


_TIER1_SOURCE = '''\
import re

_BANNER = """
first banner line

  second banner line
"""
_PATTERN = re.compile(r"^build-\\d+$", re.M)
_NAMES = ["alpha", "beta", "gamma"]
_FROZEN: tuple = ("delta", "epsilon")
_KINDS = {"zeta-kind"}
_BARE = compile("bare compile source", "f", "exec")
lower_name = "ignored lower name"
PUBLIC_NAME = "ignored public name"
_NUMBER = 4242
_FLAG = True
_MAPPING = {"key one": "value one"}
_SHORT = "abc"
'''


def test_tier1_extracts_strings_regexes_and_collections():
    found = by_name(extract_constants(_TIER1_SOURCE, "m.py"))
    assert sorted(found) == ["_BANNER", "_FROZEN", "_KINDS", "_NAMES", "_PATTERN"]
    banner = found["_BANNER"]
    assert (banner.kind, banner.lineno, banner.source_file) == ("string", 3, "m.py")
    assert [u.text for u in banner.units] == ["first banner line", "second banner line"]
    assert found["_PATTERN"].kind == "regex"
    assert [u.text for u in found["_PATTERN"].units] == [r"^build-\d+$"]
    assert found["_NAMES"].kind == "collection"
    assert [u.text for u in found["_NAMES"].units] == ["alpha", "beta", "gamma"]
    assert [u.text for u in found["_FROZEN"].units] == ["delta", "epsilon"]
    assert [u.text for u in found["_KINDS"].units] == ["zeta-kind"]
    assert all(u.covered is False for gap in found.values() for u in gap.units)


def test_tier1_returns_nothing_on_a_syntax_error():
    assert extract_constants('_VALUE = "a fine literal"\ndef broken(:\n', "m.py") == []


def test_tier1_ignores_function_level_constants():
    source = 'def f():\n    _INNER = "inner literal value"\n'
    assert extract_constants(source, "m.py") == []


def test_a_unit_is_measured_after_stripping_in_every_tier():
    source = textwrap.dedent(
        '''\
        _PADDED = "500 "
        _ELEMENTS = ["  ab  ", "kept element"]
        _ONLY_SHORT = ["  ab  ", " cd "]

        def compare(x):
            return x == "  42  " or x == "kept operand"
        '''
    )
    constants = by_name(extract_constants(source, "m.py"))
    assert sorted(constants) == ["_ELEMENTS"]
    assert [u.text for u in constants["_ELEMENTS"].units] == ["kept element"]
    [scope] = extract_comparison_literals(source, "m.py")
    assert [u.text for u in scope.units] == ["kept operand"]
    only_short = 'def f(x):\n    return x == "  42  "\n'
    assert extract_comparison_literals(only_short, "m.py") == []


# --------------------------------------------------------------------------------------------
# §7.1 [Tier 1b extraction] 1–4
# --------------------------------------------------------------------------------------------


def test_tier1b_reads_function_bodies_and_groups_by_innermost_function():
    source = textwrap.dedent(
        """\
        STATE = None
        if STATE == "module literal":
            pass

        def outer(x):
            if x in "outer literal":
                return 1

            def inner(y):
                return y != "inner literal" and y == "inner literal"

            return x not in "outer literal" or x == "abc"

        class Holder:
            KIND = "kind" if STATE == "class body literal" else None
            check = lambda self, v: v == "lambda literal"

        async def waiter(z):
            return z == "async literal"

        def ignored(x):
            return x < "less-than literal" or x is "identity literal"
        """
    )
    found = extract_comparison_literals(source, "pkg/m.py")
    assert [(g.name, g.lineno) for g in found] == [
        ("<module>", 2),
        ("outer", 6),
        ("inner", 10),
        ("waiter", 19),
    ]
    scopes = by_name(found)
    assert all(g.kind == "comparison" and g.source_file == "pkg/m.py" for g in found)
    assert [u.text for u in scopes["<module>"].units] == [
        "module literal",
        "class body literal",
        "lambda literal",
    ]
    assert [u.text for u in scopes["outer"].units] == ["outer literal"]
    assert [u.text for u in scopes["inner"].units] == ["inner literal"]
    assert [u.text for u in scopes["waiter"].units] == ["async literal"]
    assert extract_comparison_literals('def f(x):\n    return x == "valid"\nif (:\n', "m.py") == []


def test_tier1b_takes_each_string_element_of_a_literal_collection_operand():
    source = textwrap.dedent(
        """\
        def stop(reason):
            if reason not in ("MAX_TOKENS", "LENGTH", 4096, None):
                return True
            return reason in ["REFUSAL", 12345] or reason == {"SAFETY"}
        """
    )
    [scope] = extract_comparison_literals(source, "m.py")
    assert [u.text for u in scope.units] == ["MAX_TOKENS", "LENGTH", "REFUSAL", "SAFETY"]
    numbers_only = 'def f(x):\n    return x in (4096, 12345, None)\n'
    assert extract_comparison_literals(numbers_only, "m.py") == []


_SAME_NAMED = """\
class A:
    def run(self, x):
        return x == "alpha run literal"


class B:
    def run(self, x):
        return x == "beta run literal"
"""


def test_tier1b_two_same_named_functions_are_two_gaps_one_allowlist_entry_suppresses_both(tmp_path):
    found = extract_comparison_literals(_SAME_NAMED, "m.py")
    assert [(g.name, g.lineno, [u.text for u in g.units]) for g in found] == [
        ("run", 3, ["alpha run literal"]),
        ("run", 8, ["beta run literal"]),
    ]
    root = write(
        tmp_path / "fw",
        {
            "pkg/__init__.py": "",
            "pkg/m.py": _SAME_NAMED,
            ".ai/_directives/d.md": "# nothing relevant\n",
            "promotion-gaps.toml": '[allow]\nrun = "reviewed"\n',
        },
    )
    report = build_report(root)
    runs = [g for g in report.constants if g.name == "run"]
    assert [g.lineno for g in runs] == [3, 8]
    assert all(g.suppressed and g.suppress_reason == "reviewed" for g in runs)
    assert all(g.verdict == "GAP" for g in runs)
    assert report.gaps == []
    assert report.has_findings is False


def test_tier1b_line_is_the_first_comparison_in_source_order_not_the_shallowest():
    source = textwrap.dedent(
        """\
        def walk(x):
            if x:
                if x == "nested first literal":
                    pass
            return x == "shallow later literal"
        """
    )
    [scope] = extract_comparison_literals(source, "m.py")
    assert scope.lineno == 3
    assert [u.text for u in scope.units] == ["nested first literal", "shallow later literal"]


def test_tier1b_line_is_a_decorator_comparison_above_the_body():
    source = textwrap.dedent(
        """\
        import pytest

        MODE = None


        @pytest.mark.skipif(MODE == "decorator value", reason="skipped")
        def test_thing(arg=MODE != "default value"):
            assert MODE != "body value"
        """
    )
    [scope] = extract_comparison_literals(source, "m.py")
    assert (scope.name, scope.lineno) == ("test_thing", 6)
    assert [u.text for u in scope.units] == ["decorator value", "default value", "body value"]


# --------------------------------------------------------------------------------------------
# §7.1 [Tier 1b through] 1
# --------------------------------------------------------------------------------------------


def test_build_report_scores_comparison_scopes_and_the_flip(tmp_path):
    root = write(
        tmp_path / "fw",
        {
            "pkg/__init__.py": "",
            "pkg/stop.py": 'def classify(reason):\n    return reason == "content_filter_hit"\n',
            ".ai/_directives/d.md": "# Directive\n\nThe classifier is described here.\n",
        },
    )
    report = build_report(root)
    [gap] = report.gaps
    assert (gap.kind, gap.name, gap.missing) == ("comparison", "classify", ["content_filter_hit"])
    assert (gap.source_file, gap.verdict) == ("pkg/stop.py", "GAP")

    with (root / ".ai/_directives/d.md").open("a") as handle:
        handle.write("A stop reason of `content_filter_hit` ends the turn.\n")
    flipped = build_report(root)
    [scope] = [g for g in flipped.constants if g.name == "classify"]
    assert scope.verdict == "COVERED"
    assert flipped.gaps == []


# --------------------------------------------------------------------------------------------
# §7.1 [Tier 2] 1
# --------------------------------------------------------------------------------------------


def test_tier2_symbols():
    source = textwrap.dedent(
        """\
        def public_fn():
            def nested_fn():
                pass

        async def public_async():
            pass

        def _private_fn():
            pass

        def __dunder_fn__():
            pass

        class Widget:
            def __init__(self):
                pass

            def render(self):
                pass

            async def fetch(self):
                pass

            def _helper(self):
                pass

        class _Hidden:
            def show(self):
                pass
        """
    )
    found = [(s.name, s.lineno, s.kind, s.source_file) for s in extract_symbols(source, "w.py")]
    assert found == [
        ("public_fn", 1, "function", "w.py"),
        ("public_async", 5, "function", "w.py"),
        ("_private_fn", 8, "private function", "w.py"),
        ("Widget", 14, "class", "w.py"),
        ("render", 18, "method", "w.py"),
        ("fetch", 21, "method", "w.py"),
        ("_Hidden", 27, "private class", "w.py"),
        ("show", 28, "method", "w.py"),
    ]


# --------------------------------------------------------------------------------------------
# §7.1 [Prose] 1–3
# --------------------------------------------------------------------------------------------


def test_load_directive_prose_unions_and_raises_when_missing_or_empty(tmp_path):
    root = write(
        tmp_path / "fw",
        {
            ".ai/_directives/b.md": "second   file\ntext\n",
            ".ai/_directives/a.md": "first file\n\n",
            ".ai/_directives/notes.txt": "not a directive",
        },
    )
    assert load_directive_prose(root) == "first file second file text"
    with pytest.raises(FileNotFoundError):
        load_directive_prose(tmp_path / "no-such-tree")
    (tmp_path / "empty" / ".ai" / "_directives").mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        load_directive_prose(tmp_path / "empty")


def test_a_literal_only_an_archived_directive_states_gates(tmp_path):
    root = write(
        tmp_path / "fw",
        {
            "pkg/__init__.py": "",
            "pkg/m.py": '_LIVE = "stated live literal"\n_ARCHIVED = "archived only literal"\n',
            ".ai/_directives/live.md": "We state the stated live literal.\n",
            ".ai/_directives/archive/old.md": "Once: archived only literal.\n",
        },
    )
    assert "archived only literal" not in load_directive_prose(root)
    report = build_report(root)
    assert by_name(report.constants)["_LIVE"].verdict == "COVERED"
    assert [g.name for g in report.gaps] == ["_ARCHIVED"]


def test_load_suppressions(tmp_path):
    assert load_suppressions(tmp_path) == {}
    (tmp_path / "promotion-gaps.toml").write_text(
        '[allow]\n_ONE = "reviewed once"\nrun = "reviewed twice"\n'
    )
    assert load_suppressions(tmp_path) == {"_ONE": "reviewed once", "run": "reviewed twice"}
    for body in (
        '[allow]\n_ONE = "   "\n',
        "[allow]\n_ONE = 3\n",
        'allow = "not a table"\n',
    ):
        (tmp_path / "promotion-gaps.toml").write_text(body)
        with pytest.raises(ValueError):
            load_suppressions(tmp_path)


def test_load_suppressions_refuses_another_top_level_key(tmp_path):
    (tmp_path / "promotion-gaps.toml").write_text(
        '[allow]\n_ONE = "reviewed"\n\n[alow]\n_TWO = "typo table"\n'
    )
    with pytest.raises(ValueError) as exc:
        load_suppressions(tmp_path)
    assert "alow" in str(exc.value)


# --------------------------------------------------------------------------------------------
# §7.1 [Detector] 1–5
# --------------------------------------------------------------------------------------------


def _detector_tree(root: Path) -> Path:
    return write(
        root,
        {
            "modules/core/src/app/consts.py": (
                '_COVERED_VALUE = "covered literal value"\n'
                '_GAPPED_VALUE = "gapped literal value"\n'
            ),
            ".ai/_directives/core.md": "# Core\n\nThe console reads covered literal value.\n",
        },
    )


def test_detector_covered_gap_and_the_self_validation_flip(tmp_path):
    root = _detector_tree(tmp_path / "fw")
    report = build_report(root)
    constants = by_name(report.constants)
    assert constants["_COVERED_VALUE"].verdict == "COVERED"
    assert constants["_GAPPED_VALUE"].verdict == "GAP"
    assert [g.name for g in report.gaps] == ["_GAPPED_VALUE"]
    assert report.has_findings is True
    assert (report.tree_root, report.prose_root) == (root, root)
    assert constants["_GAPPED_VALUE"].source_file == "modules/core/src/app/consts.py"

    (root / ".ai/_directives/later.md").write_text("It also states gapped literal value.\n")
    flipped = build_report(root)
    assert by_name(flipped.constants)["_GAPPED_VALUE"].verdict == "COVERED"
    assert flipped.gaps == []
    assert flipped.has_findings is False


def test_a_suppressed_gap_leaves_report_gaps(tmp_path):
    root = _detector_tree(tmp_path / "fw")
    (root / "promotion-gaps.toml").write_text('[allow]\n_GAPPED_VALUE = "external, reviewed"\n')
    report = build_report(root)
    gapped = by_name(report.constants)["_GAPPED_VALUE"]
    assert gapped.suppressed is True
    assert gapped.suppress_reason == "external, reviewed"
    assert gapped.verdict == "GAP"
    assert report.gaps == []
    assert report.has_findings is False


def test_a_tier2_lead_appears_iff_its_name_is_absent_from_the_prose(tmp_path):
    root = write(
        tmp_path / "fw",
        {
            "pkg/__init__.py": "",
            "pkg/m.py": "def stated_symbol():\n    pass\n\n\ndef unstated_symbol():\n    pass\n",
            ".ai/_directives/d.md": "Call `stated_symbol()` first.\n",
        },
    )
    report = build_report(root)
    assert [(s.name, s.source_file, s.lineno) for s in report.symbols] == [
        ("unstated_symbol", "pkg/m.py", 5)
    ]
    (root / ".ai/_directives/d.md").write_text("Neither is stated here.\n")
    assert [s.name for s in build_report(root).symbols] == ["stated_symbol", "unstated_symbol"]


def test_score_compares_normalized_text():
    units = [GapUnit("multi    word   literal"), GapUnit("other  absent literal")]
    _score(units, promotion._normalize("The prose says multi word\nliteral here."))
    assert [u.covered for u in units] == [True, False]


def test_promotion_module_imports_no_rich():
    tree = ast.parse(Path(promotion.__file__).read_text())
    roots = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.extend(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            roots.append((node.module or "").split(".")[0])
    assert roots, "the walk found no import at all"
    assert "rich" not in roots


def test_build_report_sorts_by_file_then_line(tmp_path):
    root = write(
        tmp_path / "fw",
        {
            "pkg/__init__.py": "",
            "pkg/z.py": '_Z_FIRST = "zfirst literal"\n',
            "pkg/a.py": (
                "def late(x):\n"
                '    return x == "late compare"\n'
                '_A_LATER = "alater literal"\n'
                "def unnamed_a():\n    pass\n"
            ),
            ".ai/_directives/d.md": "nothing\n",
        },
    )
    report = build_report(root)
    assert [(g.source_file, g.lineno, g.name) for g in report.constants] == [
        ("pkg/a.py", 2, "late"),
        ("pkg/a.py", 3, "_A_LATER"),
        ("pkg/z.py", 1, "_Z_FIRST"),
    ]
    assert [(s.source_file, s.name) for s in report.symbols] == [
        ("pkg/a.py", "late"),
        ("pkg/a.py", "unnamed_a"),
    ]


# --------------------------------------------------------------------------------------------
# §7.1 [The build's prose root] 2, and the tree's resolution
# --------------------------------------------------------------------------------------------


def test_resolve_tree_root(tmp_path):
    fw = tmp_path / "fw"
    (fw / "data" / "build-1").mkdir(parents=True)
    assert resolve_tree_root(fw, None) == fw
    assert resolve_tree_root(tmp_path / "unchecked", None) == tmp_path / "unchecked"
    assert resolve_tree_root(fw, "build-1") == fw / "data" / "build-1"
    with pytest.raises(FileNotFoundError):
        resolve_tree_root(fw, "build-absent")


def test_resolve_prose_root(tmp_path):
    fw = tmp_path / "fw"
    own = fw / "data" / "own"
    bare = fw / "data" / "bare"
    (own / ".ai" / "_directives").mkdir(parents=True)
    (bare / ".ai").mkdir(parents=True)
    assert resolve_prose_root(fw, own) == own
    assert resolve_prose_root(fw, bare) == fw


def test_a_build_with_its_own_directives_is_scored_against_them(tmp_path):
    fw = write(
        tmp_path / "fw",
        {
            ".ai/_directives/root.md": "Root states root only literal.\n",
            "promotion-gaps.toml": '[allow]\n_BUILD_STATED = "root allowlist"\n',
            "data/b1/pkg/__init__.py": "",
            "data/b1/pkg/m.py": (
                '_ROOT_STATED = "root only literal"\n_BUILD_STATED = "build only literal"\n'
            ),
            "data/b1/.ai/_directives/build.md": "The build states build only literal.\n",
        },
    )
    report = build_report(fw, build="b1")
    assert report.tree_root == fw / "data" / "b1"
    assert report.prose_root == fw / "data" / "b1"
    constants = by_name(report.constants)
    assert constants["_BUILD_STATED"].verdict == "COVERED"
    assert constants["_BUILD_STATED"].suppressed is False
    assert constants["_ROOT_STATED"].verdict == "GAP"
    assert [g.name for g in report.gaps] == ["_ROOT_STATED"]


# --------------------------------------------------------------------------------------------
# §7.1 [Flat layout] 1–4
# --------------------------------------------------------------------------------------------


def test_a_root_under_a_tests_directory_still_scans(tmp_path):
    root = write(
        tmp_path / "tests" / "tree",
        {
            "modules/core/src/app/kept.py": "",
            "modules/core/src/app/tests/test_dropped.py": "",
        },
    )
    assert iter_source_files(root) == [root / "modules/core/src/app/kept.py"]


def test_a_flat_tree_under_a_tests_directory(tmp_path):
    root = write(
        tmp_path / "tests" / "flat",
        {
            "pkg_a/__init__.py": "",
            "pkg_a/mod.py": "",
            "pkg_a/sub/deep.py": "",
            "pkg_a/__pycache__/cached.py": "",
            "pkg_a/tests/test_a.py": "",
            "pkg_b/__init__.py": "",
            ".hidden/__init__.py": "",
            ".hidden/h.py": "",
            "nopkg/m.py": "",
            "scaffold/console/pkg/__init__.py": "",
            "scaffold/console/pkg/mod.py": "",
            "loose.py": "",
        },
    )
    assert iter_source_files(root) == [
        root / "pkg_a/__init__.py",
        root / "pkg_a/mod.py",
        root / "pkg_a/sub/deep.py",
        root / "pkg_b/__init__.py",
    ]


def test_modules_wins_over_a_top_level_package(tmp_path):
    root = write(
        tmp_path / "both",
        {
            "modules/core/src/app/a.py": "",
            "modules/core/scripts/tool.py": "",
            "modules/core/scripts/nested/not_scanned.py": "",
            "modules/core/other/not_scanned.py": "",
            "pkg/__init__.py": "",
            "pkg/beside.py": "",
        },
    )
    assert iter_source_files(root) == [
        root / "modules/core/scripts/tool.py",
        root / "modules/core/src/app/a.py",
    ]


def test_a_tree_with_neither_layout_raises(tmp_path):
    root = write(tmp_path / "neither", {"loose.py": "", "nopkg/m.py": "", ".hidden/__init__.py": ""})
    with pytest.raises(FileNotFoundError) as exc:
        iter_source_files(root)
    assert str(exc.value) == f"no modules/ directory and no top-level package under {root}"
