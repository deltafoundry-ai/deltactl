"""The dangling-citation scanner and `promote refs`, one test per carried case."""

from pathlib import Path

import pytest

from delta_console.cli import main
from delta_console.references import Reference, ReferenceReport, find_dangling, scan_text
from tests.gitrepo import git, init_repo

_TRACKED = {"docs/held.md", "docs/sub/c/d.txt", "tools/scripts/foreman.py", "HELD.md"}
_BASENAMES = {"held.md", "d.txt", "foreman.py", "HELD.md"}


@pytest.fixture(autouse=True)
def _plain_wide_terminal(monkeypatch):
    monkeypatch.setenv("COLUMNS", "250")
    for name in ("FORCE_COLOR", "TTY_COMPATIBLE"):
        monkeypatch.delenv(name, raising=False)


def scan(text: str, source_file: str = "a.md") -> list[tuple[int, str, str]]:
    found = scan_text(source_file, text, _TRACKED, _BASENAMES)
    assert all(reference.source_file == source_file for reference in found)
    return [(reference.lineno, reference.kind, reference.target) for reference in found]


def repo(root: Path, files: dict[str, str]) -> Path:
    """A repository whose index holds `files`."""
    init_repo(root, commit=False)
    for name, text in files.items():
        write(root, name, text)
    git(root, "add", "-A")
    return root


def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def rows(output: str) -> list[list[str]]:
    """The cells of each table line, header rows included."""
    return [
        [cell.strip() for cell in line[1:-1].split(line[0])]
        for line in output.splitlines()
        if line.startswith(("┃", "│"))
    ]


def run_refs(root: Path) -> int:
    return main(["promote", "refs", "--framework-root", str(root)])


# --- 1: held and missing paths -------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["see docs/held.md here", "run scripts/foreman.py here", "it is in docs/held.md."],
    ids=["held", "tail", "held_then_period"],
)
def test_references_1_a_held_path_or_its_tail_is_silent(text):
    assert scan(text) == []


def test_references_1_a_missing_path_ends_before_the_sentences_period():
    assert scan("see docs/gone.md.") == [(1, "path", "docs/gone.md")]


def test_references_1_a_tail_starts_at_a_segment():
    assert scan("run scripts/man.py, then docs/eld.md") == [
        (1, "path", "scripts/man.py"),
        (1, "path", "docs/eld.md"),
    ]


@pytest.mark.parametrize(
    "silent",
    [
        "docs/held.md",
        "HELD.md",
        "[h](docs/held.md)",
        "MILESTONE_N.md",
        ".ai/RETROSPECTIVE.md",
        "INDEX.md",
        "[u](https://example.invalid/page)",
        "[a](#section)",
        "[r](.)",
    ],
    ids=[
        "held_path",
        "held_name",
        "held_link",
        "placeholder",
        "run_state_path",
        "run_state_name",
        "url",
        "anchor",
        "tree_root",
    ],
)
def test_references_1_a_silent_citation_hides_nothing_after_it(silent):
    text = f"{silent}\nsee docs/gone.md, GONE.md and [g](gone-link.txt)\n"

    assert scan(text) == [
        (2, "path", "docs/gone.md"),
        (2, "name", "GONE.md"),
        (2, "link", "gone-link.txt"),
    ]


# --- 2: placeholders and run state ---------------------------------------------------------------


@pytest.mark.parametrize(
    "cited",
    [
        "MILESTONE_N.md",
        "docs/SD-XX.md",
        "docs/.../gone.md",
        "docs/SDxx_plan.md",
        "docs/<N>.md",
        "MILESTONE_<N>.md",
        "docs/step_NN.md",
        "docs/step_NNN.md",
        "docs/sd-xx.md",
        ".ai/RETROSPECTIVE.md",
        ".ai/synthesis/plan.md",
        ".ai/milestones/M.md",
        "MILESTONE_12.md",
        "MILESTONE_12.prompt.md",
        "RETROSPECTIVE.md",
        "INDEX.md",
        "SYSTEM.md",
        "RUNS.md",
        "CLEANUP.md",
        ".ai/reports/gate_runs/first.md",
    ],
)
def test_references_2_a_placeholder_or_run_state_is_never_reported(cited):
    assert scan(f"see {cited} here") == []


# --- 3: bare names -------------------------------------------------------------------------------


def test_references_3_a_name_resolves_by_basename_dotted_ones_included():
    found = scan_text(
        "a.md",
        "PROMOTE.contract.md and CORE.contract.md",
        {"docs/deep/CORE.contract.md"},
        {"CORE.contract.md"},
    )

    assert found == [Reference("a.md", 1, "name", "PROMOTE.contract.md")]


def test_references_3_a_missing_path_is_reported_once_and_as_a_path():
    assert scan("see docs/GONE.md") == [(1, "path", "docs/GONE.md")]


# --- 4: links ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "target",
    ["../held.md", "c", "c/", "c/d.txt#part", "#part", "http://e.invalid/x", "https://e.invalid/x",
     "mailto:op@example.invalid", "../.."],
)  # fmt: skip
def test_references_4_a_link_held_or_skipped(target):
    assert scan(f"[x]({target})", "docs/sub/a.md") == []


@pytest.mark.parametrize(
    "source_file, target",
    [("docs/a.md", ".."), ("a.md", "."), ("a.md", "./")],
    ids=["parent_from_a_subdirectory", "dot_from_the_root", "dot_slash_from_the_root"],
)
def test_references_4_a_link_to_the_tree_root_is_held(source_file, target):
    assert scan(f"[x]({target})", source_file) == []


def test_references_4_two_spellings_of_a_missing_file_are_one_target():
    found = scan_text(
        "docs/sub/a.md", "[x](../gone.md)\n[y](./../gone.md#part)", _TRACKED, _BASENAMES
    )

    assert [(r.lineno, r.kind, r.target) for r in found] == [
        (1, "link", "docs/gone.md"),
        (2, "link", "docs/gone.md"),
    ]
    assert ReferenceReport(Path("r"), found).summary().startswith(
        "2 dangling citation(s) to 1 target(s) in 1 file(s); "
    )


@pytest.mark.parametrize(
    "source_file, target, resolved",
    [
        ("docs/sub/a.md", "held.md", "docs/sub/held.md"),
        ("docs/sub/a.md", "../../../out.md", "../out.md"),
        ("a.md", "docs/hel", "docs/hel"),
    ],
    ids=["against_the_citing_directory", "past_the_root", "no_directory_of_that_prefix"],
)
def test_references_4_a_dangling_link_is_its_resolved_path(source_file, target, resolved):
    assert scan(f"[x]({target})", source_file) == [(1, "link", resolved)]


# --- 5: memory links -----------------------------------------------------------------------------


def test_references_5_memory_links_are_reported_with_their_lines_in_file_order():
    text = (
        "[[first]]\n"
        "`[[rule]]` tables\n"
        "docs/gone.md [[HELD]]\n"
        "\n"
        "[[third]] GONE.md\n"
    )

    assert scan(text) == [
        (1, "memory", "first"),
        (3, "path", "docs/gone.md"),
        (3, "memory", "HELD"),
        (5, "memory", "third"),
        (5, "name", "GONE.md"),
    ]


# --- 6: the tree scan ----------------------------------------------------------------------------


def test_references_6_the_scan_reads_tracked_markdown_alone(tmp_path):
    root = repo(
        tmp_path,
        {
            "z.md": "see docs/from-z.md\n",
            "a.md": "see docs/untracked.md\n",
            "code.py": "# docs/from-code.md\n",
            "deleted.md": "see docs/from-deleted.md\n",
        },
    )
    (root / "deleted.md").unlink()
    write(root, "docs/untracked.md", "see docs/from-untracked.md\n")

    report = find_dangling(root)

    assert report.references == [
        Reference("a.md", 1, "path", "docs/untracked.md"),
        Reference("z.md", 1, "path", "docs/from-z.md"),
    ]
    assert (report.tree_root, report.scanned) == (root, 2)
    assert report.summary() == (
        "2 dangling citation(s) to 2 target(s) in 2 file(s); 0 memory link(s) in 0 file(s)"
    )


def test_references_6_an_undecodable_byte_is_scanned_past(tmp_path):
    root = repo(tmp_path, {})
    (root / "bad.md").write_bytes(b"\xff\xfe see docs/gone.md\n")
    git(root, "add", "-A")

    report = find_dangling(root)

    assert report.scanned == 1
    assert report.references == [Reference("bad.md", 1, "path", "docs/gone.md")]


def test_references_6_the_summary_is_exact():
    def reference(source_file, kind, target):
        return Reference(source_file, 1, kind, target)

    report = ReferenceReport(
        Path("r"),
        [
            reference("a.md", "path", "docs/x.md"),
            reference("b.md", "path", "docs/x.md"),
            reference("a.md", "link", "docs/x.md"),
            reference("a.md", "name", "X.md"),
            reference("a.md", "name", "X.md"),
            reference("b.md", "name", "X.md"),
            *(reference(name, "memory", "m") for name in ("a.md", "c.md", "d.md", "e.md", "e.md")),
        ],
    )

    assert report.summary() == (
        "6 dangling citation(s) to 3 target(s) in 2 file(s); 5 memory link(s) in 4 file(s)"
    )
    assert [r.target for r in report.of_kind("link", "name")] == ["docs/x.md", "X.md", "X.md", "X.md"]


# --- 7: `promote refs` ---------------------------------------------------------------------------


def test_references_7_refs_exits_0_and_orders_its_tables(tmp_path, capsys):
    root = repo(
        tmp_path,
        {
            "docs/x.md": "see docs/zz.md\nand docs/aa.md\n[m](mm.md)\n",
            "docs/y.md": "docs/zzz.md\ndocs/zzz.md\n",
            "z.md": "[[one]] [[two]]\n",
            "a.md": "[[one]]\n",
            "b.md": "[[one]]\n",
        },
    )

    assert run_refs(root) == 0

    output = capsys.readouterr().out
    assert rows(output) == [
        ["Kind", "Target", "Citations", "Cited from"],
        ["path", "docs/zzz.md", "2", "docs/y.md:1, docs/y.md:2"],
        ["link", "docs/mm.md", "1", "docs/x.md:3"],
        ["path", "docs/aa.md", "1", "docs/x.md:2"],
        ["path", "docs/zz.md", "1", "docs/x.md:1"],
        ["File with memory [[links]]", "Count"],
        ["z.md", "2"],
        ["a.md", "1"],
        ["b.md", "1"],
    ]
    assert output.splitlines()[-1] == (
        "5 dangling citation(s) to 4 target(s) in 2 file(s); 4 memory link(s) in 3 file(s)"
    )


def test_references_7_three_sites_are_named_and_the_rest_counted(tmp_path, capsys):
    root = repo(tmp_path, {"a.md": "docs/gone.md\n" * 5})

    assert run_refs(root) == 0

    assert rows(capsys.readouterr().out)[1] == [
        "path", "docs/gone.md", "5", "a.md:1, a.md:2, a.md:3, +2 more",
    ]  # fmt: skip


def test_references_7_a_clean_tree_prints_the_summary_alone(tmp_path, capsys):
    root = repo(tmp_path, {"a.md": "nothing cited\n"})

    assert run_refs(root) == 0

    assert capsys.readouterr().out.splitlines() == [
        "0 dangling citation(s) to 0 target(s) in 0 file(s); 0 memory link(s) in 0 file(s)"
    ]


def test_references_7_a_root_with_no_git_is_an_error_and_never_a_scan(tmp_path, capsys):
    write(tmp_path, "a.md", "see docs/gone.md\n")

    assert run_refs(tmp_path) == 2

    captured = capsys.readouterr()
    assert captured.err.startswith("error: ")
    assert captured.out == ""
