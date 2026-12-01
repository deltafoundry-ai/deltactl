"""The dangling-citation report (DeltaConsolePromote §4.5; §7.1 [References] 1–7).

`scan_text` is pure and tested on literal text. `find_dangling` and `promote refs` run the real
`git` on temporary repositories (property 6 needs a real index); `claude`, `docker` and `poetry`
never run: an autouse fixture makes any of them raise.
"""

import ast
import subprocess
from pathlib import Path

import pytest

from delta_console import references
from delta_console.cli import main
from delta_console.references import Reference, ReferenceReport, find_dangling, scan_text
from tests.gitrepo import git, init_repo

_BOUNDARIES = ("claude", "docker", "poetry")


@pytest.fixture(autouse=True)
def _no_boundaries(monkeypatch):
    """A wide console, no inherited root, and a stray `claude`/`docker`/`poetry` fails at once."""
    monkeypatch.setenv("COLUMNS", "1000")
    monkeypatch.delenv("DELTA_FRAMEWORK_ROOT", raising=False)
    real = subprocess.Popen.__init__

    def guarded(self, args, *rest, **kwargs):
        argv0 = args[0] if isinstance(args, (list, tuple)) else str(args).split()[0]
        if Path(str(argv0)).name in _BOUNDARIES:
            raise AssertionError(f"test reached the {argv0} boundary")
        return real(self, args, *rest, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", guarded)


def _scan(text: str, tracked=(), source: str = "docs/guide.md") -> list[tuple[str, int, str]]:
    paths = set(tracked)
    basenames = {p.rsplit("/", 1)[-1] for p in paths}
    return [(r.kind, r.lineno, r.target) for r in scan_text(source, text, paths, basenames)]


def _repo(root: Path, files: dict[str, bytes | str], untracked: dict[str, str] | None = None) -> Path:
    init_repo(root, commit=False)
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            path.write_bytes(body)
        else:
            path.write_text(body)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "tree")
    for rel, body in (untracked or {}).items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    return root


# --------------------------------------------------------------------------------------------
# §7.1 [References] 1: cited paths
# --------------------------------------------------------------------------------------------


def test_1_a_tracked_path_is_silent_and_a_missing_one_is_a_path():
    tracked = {"docs/present.md"}
    text = "See docs/present.md and docs/absent.md here.\n"
    assert _scan(text, tracked) == [("path", 1, "docs/absent.md")]


def test_1_the_tail_of_a_tracked_path_is_silent():
    tracked = {"modules/orchestrator/scripts/foreman.py"}
    assert _scan("Run scripts/foreman.py now.\n", tracked) == []
    assert _scan("Run scripts/planner.py now.\n", tracked) == [("path", 1, "scripts/planner.py")]


def test_1_a_tail_must_end_at_a_path_separator():
    # `xscripts/foreman.py` ends with the text but not with `/scripts/foreman.py`.
    tracked = {"xscripts/foreman.py"}
    assert _scan("Run scripts/foreman.py now.\n", tracked) == [("path", 1, "scripts/foreman.py")]


def test_1_a_sentence_ending_period_is_not_part_of_the_path():
    assert _scan("It lives in docs/present.md.\n", {"docs/present.md"}) == []
    assert _scan("It lives in docs/absent.md.\n", set()) == [("path", 1, "docs/absent.md")]


# --------------------------------------------------------------------------------------------
# §7.1 [References] 2: placeholders, run state and the gate's run records
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Write .ai/milestones/MILESTONE_N.md first.\n",
        "Each MILESTONE_N.md is a spec.\n",
        "See docs/SD-XX.md for the decision.\n",
        "See docs/.../guide.md for more.\n",
        "See docs/SDxx.md for the decision.\n",
        "Each MILESTONE_<N>.md is a spec.\n",
        "See docs/plan_<N>.md for the plan.\n",
    ],
    ids=["milestone-n-path", "milestone-n-name", "sd-xx", "ellipsis", "sdxx", "angle-n", "angle-n-path"],
)
def test_2_placeholders_are_never_reported(text):
    assert _scan(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "The log is .ai/RETROSPECTIVE.md always.\n",
        "Plans live in .ai/synthesis/plan.md for now.\n",
        "Read MILESTONE_12.md before starting.\n",
    ],
    ids=["retrospective", "synthesis", "milestone-12"],
)
def test_2_run_state_is_never_reported(text):
    assert _scan(text) == []


def test_2_the_name_runs_md_is_never_reported():
    assert _scan("The gate appends to RUNS.md each run.\n") == []


def test_2_the_name_cleanup_md_is_never_reported():
    assert _scan("The gate writes CLEANUP.md on failure.\n") == []


def test_2_a_path_under_the_gate_runs_dir_is_never_reported():
    assert _scan("See .ai/reports/gate_runs/run-7/summary.md for it.\n") == []


def test_2_a_missing_report_outside_the_gate_runs_dir_is_reported():
    # The control for the case above: the exclusion is the directory, not `.ai/reports/`.
    assert _scan("See .ai/reports/audit/summary.md for it.\n") == [
        ("path", 1, ".ai/reports/audit/summary.md")
    ]


# --------------------------------------------------------------------------------------------
# §7.1 [References] 3: bare names
# --------------------------------------------------------------------------------------------


def test_3_a_bare_name_resolves_by_basename_anywhere_in_the_tree():
    tracked = {"blueprints/personas/CLAUDE_CODING_AGENT.md"}
    assert _scan("Append CLAUDE_CODING_AGENT.md to the prompt.\n", tracked) == []
    assert _scan("Append FRAMEWORK_ARCHITECT.md to the prompt.\n", tracked) == [
        ("name", 1, "FRAMEWORK_ARCHITECT.md")
    ]


def test_3_a_dotted_bare_name_resolves_by_basename():
    tracked = {".ai/_directives/DeltaThing.contract.md", ".ai/_directives/CORE.contract.md"}
    assert _scan("The CORE.contract.md prescribes it.\n", tracked) == []
    assert _scan("The PROMOTE.contract.md prescribes it.\n", tracked) == [
        ("name", 1, "PROMOTE.contract.md")
    ]


def test_3_a_missing_path_is_reported_once_as_a_path_never_also_as_a_name():
    assert _scan("See docs/MISSING_GUIDE.md now.\n") == [("path", 1, "docs/MISSING_GUIDE.md")]


# --------------------------------------------------------------------------------------------
# §7.1 [References] 4: links
# --------------------------------------------------------------------------------------------


def test_4_a_link_resolves_against_the_citing_files_directory():
    tracked = {"docs/other.md", "README.md"}
    assert _scan("[o](other.md) and [r](../README.md)\n", tracked, "docs/guide.md") == []
    # The same text from the root resolves elsewhere: `other.md` is not tracked there.
    assert _scan("[o](other.md)\n", tracked, "README.md") == [("link", 1, "other.md")]


def test_4_a_link_to_a_directory_is_held():
    tracked = {"docs/sub/a.md"}
    assert _scan("[the sub tree](sub)\n", tracked, "docs/guide.md") == []
    assert _scan("[the sub tree](sub/)\n", tracked, "docs/guide.md") == []
    assert _scan("[gone](gone/)\n", tracked, "docs/guide.md") == [("link", 1, "docs/gone")]


def test_4_a_dangling_link_is_its_resolved_path_and_two_spellings_are_one_target():
    text = "[a](missing.md)\n[b](./sub/../missing.md)\n"
    found = _scan(text, {"docs/guide.md"}, "docs/guide.md")
    assert found == [("link", 1, "docs/missing.md"), ("link", 2, "docs/missing.md")]
    report = ReferenceReport(
        Path("t"), [Reference("docs/guide.md", n, k, t) for k, n, t in found]
    )
    assert report.summary().startswith("2 dangling citation(s) to 1 target(s) in 1 file(s)")


def test_4_a_link_escaping_the_tree_is_reported_relative():
    assert _scan("[up](../../outside.md)\n", set(), "docs/guide.md") == [
        ("link", 1, "../outside.md")
    ]


@pytest.mark.parametrize(
    "link",
    ["#section", "https://example.com/x.md", "http://example.com", "mailto:someone@example.com"],
    ids=["anchor", "https", "http", "mailto"],
)
def test_4_anchors_url_schemes_and_mailto_are_skipped(link):
    assert _scan(f"[x]({link})\n", set(), "docs/guide.md") == []


def test_4_an_anchor_is_stripped_from_a_file_link():
    tracked = {"docs/other.md"}
    assert _scan("[o](other.md#part)\n", tracked, "docs/guide.md") == []
    assert _scan("[o](gone.md#part)\n", tracked, "docs/guide.md") == [
        ("link", 1, "docs/gone.md")
    ]


def test_4_dot_dot_from_a_subdirectory_is_the_tree_root_and_is_held():
    assert _scan("[root](..)\n", set(), "docs/guide.md") == []


def test_4_dot_from_the_root_is_the_tree_root_and_is_held():
    assert _scan("[root](.)\n", set(), "README.md") == []


# --------------------------------------------------------------------------------------------
# §7.1 [References] 5: memory links and line numbers
# --------------------------------------------------------------------------------------------


def test_5_memory_links_are_always_reported_with_1_based_lines_in_file_order():
    text = "[[first-rule]] opens it\nplain\nsee docs/absent.md and [[second-rule]]\n"
    assert _scan(text) == [
        ("memory", 1, "first-rule"),
        ("path", 3, "docs/absent.md"),
        ("memory", 3, "second-rule"),
    ]


def test_5_file_order_holds_when_the_first_kind_found_comes_last():
    # Paths are matched before memory links; file order must still put the memory link first.
    text = "[[early]] then docs/absent.md\n"
    assert _scan(text) == [("memory", 1, "early"), ("path", 1, "docs/absent.md")]


def test_5_a_double_bracket_opening_a_code_span_is_not_a_memory_link():
    assert _scan("TOML `[[rule]]` tables hold the rules.\n") == []


# --------------------------------------------------------------------------------------------
# §7.1 [References] 6: the tree scan
# --------------------------------------------------------------------------------------------


def test_6_only_tracked_md_is_scanned(tmp_path):
    root = _repo(
        tmp_path / "t",
        {
            "docs/guide.md": "See docs/absent-one.md.\n",
            "scripts/tool.py": '"""See docs/absent-two.md."""\n',
        },
        untracked={"docs/untracked.md": "See docs/absent-three.md.\n"},
    )
    report = find_dangling(root)
    assert report.scanned == 1
    assert [(r.source_file, r.target) for r in report.references] == [
        ("docs/guide.md", "docs/absent-one.md")
    ]


def test_6_a_file_on_disk_but_untracked_dangles_when_cited(tmp_path):
    root = _repo(
        tmp_path / "t",
        {"docs/guide.md": "See docs/draft.md and [d](draft.md).\n"},
        untracked={"docs/draft.md": "a draft on disk\n"},
    )
    assert (root / "docs/draft.md").is_file()
    report = find_dangling(root)
    assert [(r.kind, r.target) for r in report.references] == [
        ("path", "docs/draft.md"),
        ("link", "docs/draft.md"),
    ]


def test_6_a_tracked_file_removed_from_disk_is_skipped_not_raised(tmp_path):
    root = _repo(
        tmp_path / "t",
        {"docs/a.md": "See docs/gone-a.md.\n", "docs/b.md": "See docs/gone-b.md.\n"},
    )
    (root / "docs/a.md").unlink()
    report = find_dangling(root)
    assert report.scanned == 1
    assert [r.source_file for r in report.references] == ["docs/b.md"]


def test_6_the_summary_string_is_exact(tmp_path):
    root = _repo(
        tmp_path / "t",
        {
            "docs/a.md": "See docs/gone.md and [[mem-one]].\nAgain docs/gone.md.\n",
            "docs/b.md": "See MISSING_NAME.md and [[mem-two]] and [[mem-three]].\n",
            "docs/c.md": "Nothing dangles here; [[mem-four]].\n",
        },
    )
    report = find_dangling(root)
    assert report.scanned == 3
    assert report.summary() == (
        "3 dangling citation(s) to 2 target(s) in 2 file(s); 4 memory link(s) in 3 file(s)"
    )


def test_6_a_tracked_md_with_an_undecodable_byte_is_scanned(tmp_path):
    root = _repo(tmp_path / "t", {"docs/bad.md": b"caf\xff\xfe see docs/absent.md\n"})
    report = find_dangling(root)
    assert report.scanned == 1
    assert [(r.source_file, r.lineno, r.kind, r.target) for r in report.references] == [
        ("docs/bad.md", 1, "path", "docs/absent.md")
    ]


def test_6_a_tree_without_git_raises_file_not_found(tmp_path):
    (tmp_path / "plain").mkdir()
    with pytest.raises(FileNotFoundError):
        find_dangling(tmp_path / "plain")


def test_of_kind_filters_by_kind():
    refs = [
        Reference("a.md", 1, "memory", "m"),
        Reference("a.md", 2, "path", "docs/x.md"),
        Reference("a.md", 3, "link", "y"),
    ]
    report = ReferenceReport(Path("t"), refs)
    assert report.of_kind("memory") == [refs[0]]
    assert report.of_kind("path", "link") == [refs[1], refs[2]]


def test_the_module_imports_no_rich():
    tree = ast.parse(Path(references.__file__).read_text())
    modules = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.append(node.module or "")
    assert modules, "the module imports something"
    assert not [m for m in modules if m == "rich" or m.startswith("rich.")]


# --------------------------------------------------------------------------------------------
# §7.1 [References] 7: `promote refs`
# --------------------------------------------------------------------------------------------


def test_7_promote_refs_exits_0_and_names_the_target_and_file_line(tmp_path, capsys):
    root = _repo(
        tmp_path / "t",
        {"docs/guide.md": "intro\n\nSee docs/archived-report.md for it, and [[a-memory]].\n"},
    )
    code = main(["promote", "refs", "--framework-root", str(root)])
    out = capsys.readouterr().out
    assert code == 0
    row = next(line for line in out.splitlines() if "docs/archived-report.md" in line)
    assert "docs/guide.md:3" in row
    assert "File with memory [[links]]" in out
    assert (
        "1 dangling citation(s) to 1 target(s) in 1 file(s); 1 memory link(s) in 1 file(s)"
        in out
    )


def test_7_promote_refs_exits_0_on_a_clean_tree(tmp_path, capsys):
    root = _repo(tmp_path / "t", {"docs/guide.md": "See docs/guide.md.\n"})
    assert main(["promote", "refs", "--framework-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "0 dangling citation(s) to 0 target(s) in 0 file(s); 0 memory link(s) in 0 file(s)" in out
    assert "File with memory" not in out


def test_7_promote_refs_over_a_non_git_root_reaches_mains_boundary(tmp_path, capsys):
    (tmp_path / "plain").mkdir()
    assert main(["promote", "refs", "--framework-root", str(tmp_path / "plain")]) == 2
