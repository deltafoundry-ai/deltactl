"""The scope check (§4.9): the slicer replayed, `scope_check`, `SCOPE.json`, and the `plan` and
`gate run` hooks. Every repository here is one the test makes under `tmp_path`; no test reaches the
real `claude`, a git remote or a factory's Poetry environment.
"""

import asyncio
import inspect
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from delta_console import gate, workflows
from delta_console.layout import LayoutResult
from delta_console.scope import (
    ScopeResult,
    consumed_tags,
    mask_code,
    plan_base,
    routed_text,
    scope_check,
    section_span,
    tag_section,
    write_scope,
)
from delta_console.seed import SeedRecord, check_carried
from delta_console.scope import scope_check as real_scope_check
from tests.gitrepo import branch_of, commit_file, git, head, init_repo, status


@pytest.fixture(autouse=True)
def _cwd(monkeypatch, tmp_path_factory):
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))


# --- the slicer: a contract of numbered sections, and goldens over it ---------------------------

SECTIONS = ["4", "4.1", "4.2", "4.3", "4.4", "4.5", "4.6", "5", "6", "7", "7.1", "9"]


def doc(edited=None):
    parts = []
    for sid in SECTIONS:
        level = "##" if "." not in sid else "###"
        mark = " EDITED" if sid == edited else ""
        parts.append(f"{level} {sid} Title\n\nbody of {sid}{mark}\n")
    return "\n".join(parts)


def moves(golden, edited):
    """True when editing section `edited` changes what the golden routes."""
    return routed_text(doc(), golden) != routed_text(doc(edited), golden)


def bullet(covers, second=""):
    return f"1. **M1 - Thing (Covers Contract {covers}).**\n{second}"


# --- mask_code, section_span ----------------------------------------------------------------


def test_mask_code_keeps_lengths_and_newlines_and_blanks_code():
    text = "keep `x` me\n```py\nsecret\n```\nafter ``ab`` end\n```\nunclosed\n"
    masked = mask_code(text)
    assert len(masked) == len(text)
    assert [len(line) for line in masked.split("\n")] == [len(line) for line in text.split("\n")]
    lines = masked.split("\n")
    assert lines[0] == "keep     me"
    assert lines[1].strip() == lines[2].strip() == lines[3].strip() == ""
    assert lines[4] == "after        end"
    assert lines[5].strip() == lines[6].strip() == ""  # an unclosed fence runs to the end


def test_section_span_runs_to_the_next_heading_of_equal_or_higher_level():
    text = doc()
    span = section_span(text, "4")
    assert span.startswith("## 4 Title") and "### 4.6 Title" in span and "## 5 Title" not in span
    sub = section_span(text, "4.2")
    assert sub.startswith("### 4.2 Title") and "4.3" not in sub
    assert section_span(text, "3") is None
    assert section_span(text, "7.1").endswith("body of 7.1\n\n")


def test_section_span_ignores_headings_inside_code():
    text = "## 4 Real\n\n```\n## 5 Fake\n```\n\nstill four\n\n## 6 Next\n"
    assert "still four" in section_span(text, "4")
    assert section_span(text, "5") is None


# --- 7: routed_text --------------------------------------------------------------------------


def test_carried_7_routed_text_follows_markers_on_any_line_and_the_golden():
    golden = "**Global sections:** §5\n\n" + bullet("§4.2", "   second line (Covers Contract §4.3)\n")
    assert moves(golden, "4.2") and moves(golden, "4.3") and moves(golden, "5")
    assert not moves(golden, "9") and not moves(golden, "4.4")
    assert routed_text(doc(), golden + "more\n") != routed_text(doc(), golden)


@pytest.mark.parametrize("spec", ["§4.2–§4.4", "§4.2-§4.4", "§4.2—§4.4"])
def test_carried_7_a_range_covers_its_middle(spec):
    golden = bullet(spec)
    assert moves(golden, "4.3") and moves(golden, "4.2") and moves(golden, "4.4")
    assert not moves(golden, "4.5")


@pytest.mark.parametrize("spec, last", [("§4.2–§6", "4.6"), ("§4.2–3", "4.3"), ("§4.2-§3", "4.3")])
def test_carried_7_a_single_component_end_adopts_the_start_s_parent(spec, last):
    golden = bullet(spec)
    assert moves(golden, "4.3") and moves(golden, last)
    assert not moves(golden, "6")  # never the top-level section six


def test_carried_7_a_range_across_parents_covers_only_its_two_ends():
    golden = bullet("§4.2–§7.1")
    assert moves(golden, "4.2") and moves(golden, "7.1")
    assert not moves(golden, "4.3") and not moves(golden, "5") and not moves(golden, "6")


def test_carried_7_a_list_splits_on_plus_and_comma():
    golden = bullet("§4.1 + §4.4, §5")
    assert moves(golden, "4.1") and moves(golden, "4.4") and moves(golden, "5")
    assert not moves(golden, "4.2")


@pytest.mark.parametrize("spec, covered", [
    ("§4.1 and §4.2", {"4.1", "4.2"}),
    ("section §4.2", {"4.2"}),
    ("sections 4.4 and 5, plus §9", {"4.4", "5", "9"}),
    ("§6 and §4.2–§4.4 with §9", {"6", "4.2", "4.3", "4.4", "9"}),
])
def test_carried_7_a_part_written_in_prose_covers_every_id_it_holds(spec, covered):
    golden = bullet(spec)
    leaves = {"4.1", "4.2", "4.3", "4.4", "4.5", "4.6", "5", "6", "7.1", "9"}
    assert {section for section in leaves if moves(golden, section)} == covered


def test_routed_text_includes_the_ancestor_intro_and_skips_unknown_sections():
    golden = bullet("§4.3 + §8.9")
    base = routed_text(doc(), golden)
    intro = doc().replace("body of 4\n", "body of 4 INTRO EDITED\n")
    assert routed_text(intro, golden) != base
    other = doc().replace("body of 4.4\n", "body of 4.4 EDITED\n")
    assert routed_text(other, golden) == base
    assert section_span(doc(), "4.3") in base


def test_routed_text_merges_overlapping_spans_once():
    both = routed_text(doc(), bullet("§4 + §4.3"))
    assert both.count("body of 4.3") == 1


# --- 13, 21, 24: Carry lines and code ---------------------------------------------------------


def test_carried_13_an_indented_carry_line_routes_the_named_sections():
    golden = bullet("§4.1", "   *Carry:* §7.1 [Group] 1–2; §6 3\n")
    assert moves(golden, "7.1") and moves(golden, "6")
    assert not moves(golden, "5") and not moves(golden, "9")
    flush = bullet("§4.1", "*Carry:* §6\n")
    assert moves(flush, "6")


def test_carried_21_a_carry_line_outside_every_bullet_routes_nothing():
    above = "*Carry:* §4.3\n\n" + bullet("§4.1")
    assert not moves(above, "4.3")
    inside = bullet("§4.1", "   *Carry:* §4.3\n")
    assert moves(inside, "4.3")


def test_carried_24_a_coverage_map_quoted_in_code_routes_nothing():
    golden = (
        bullet("§4.2", "   `   2. indented (Covers Contract §4.4)`\n")
        + "\n```text\n3. **M3 - Fenced (Covers Contract §4.5).**\n**Global sections:** §4.3\n```\n"
    )
    for section in ("4.3", "4.4", "4.5"):
        assert not moves(golden, section), section
    assert moves(golden, "4.2")


# --- consumed_tags, tag_section ---------------------------------------------------------------


def with_consumed(lines):
    body = "\n".join(lines)
    return f"# X\n\n## 8. Layout\n\n### 8.2 Consumed\n\n```text\n{body}\n```\n"


def test_consumed_tags_reads_producer_and_tag_from_the_comment():
    text = with_consumed(
        [
            "from delta_console.a import x  # A DeltaConsole/a.x",
            "",
            "from delta_console.a import z  # A untagged",
            "from delta_console.c import w  # C DeltaConsole/c.w and trailing words",
        ]
    )
    assert consumed_tags(text) == [
        ("A", "DeltaConsole/a.x"),
        ("A", None),
        ("C", "DeltaConsole/c.w"),
    ]


def test_consumed_tags_is_empty_without_a_section_8_2():
    assert consumed_tags("# X\n\n## 4. Items\n") == []


def test_consumed_tags_refuses_a_section_8_2_with_no_fenced_block():
    with pytest.raises(ValueError, match="§8.2 has no fenced block"):
        consumed_tags("# X\n\n### 8.2 Consumes\n\nprose alone\n")


def test_consumed_tags_refuses_a_line_with_no_producer():
    text = with_consumed(["from a import x  # A t", "", "from z import w"])
    with pytest.raises(ValueError) as err:
        consumed_tags(text)
    assert str(err.value) == "§8.2 line 3 names no producer: 'from z import w'"


def test_tag_section_finds_the_declaration_never_the_bare_tag():
    decl = "`@" "produces: T.one`"
    text = f"## 4. A\n\n### 4.1 Early\n\n`T.one` stands alone.\n\n### 4.2 Late\n\n{decl}\n"
    assert tag_section(text, "T.one") == "4.2"
    assert tag_section(text, "T.two") is None
    assert tag_section("## 4. A\n\n`T.one`\n", "T.one") is None


# --- the world: a checkout with a promotion, and a seeded build --------------------------------


def write(repo: Path, name: str, text: str) -> None:
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def contract_a(*, body42="Body of 4.2.", declare_y=True, gate="Gate text.", gate_heading=True,
               appendix="Appendix text."):
    x = "`@" "produces: DeltaConsole/a.x`"
    y = "`@" "produces: DeltaConsole/a.y`" if declare_y else "(declaration removed)"
    heading = "### 7.2 Gate\n\n" if gate_heading else ""
    return (
        "# A\n\n## 4. Items\n\nIntro of four.\n\n"
        "### 4.1 Standing\n\n`DeltaConsole/a.x` and `DeltaConsole/a.y` stand here alone.\n\n"
        f"### 4.2 Produced X\n\n{x}\n\n{body42}\n\n"
        f"### 4.3 Produced Y\n\n{y}\n\nBody of 4.3.\n\n"
        f"## 7. Verification\n\n{heading}{gate}\n\n## 9. Appendix\n\n{appendix}\n"
    )


def contract_other(stem, consumed=None, gate="Gate text."):
    block = ""
    if consumed is not None:
        block = f"\n## 8. Layout\n\n### 8.2 Consumed\n\n```text\n{consumed}\n```\n"
    return (
        f"# {stem}\n\n## 4. Items\n\n### 4.1 Own\n\nBody of {stem}.\n\n"
        f"## 7. Verification\n\n### 7.2 Gate\n\n{gate}\n{block}"
    )


GOLDEN_A = "**Global sections:** §4.1\n\n1. **M1 - First (Covers Contract §4.2).**\n   Detail.\n"
GOLDEN_OWN = "**Global sections:** §4.1\n\n1. **M1 - Own (Covers Contract §4.1).**\n"
CONSUMES = {
    "B": "from delta_console.a import x  # A DeltaConsole/a.x",
    "C": "from delta_console.a import y  # A DeltaConsole/a.y",
    "D": "from delta_console.a import z  # A untagged",
}


def write_directives(repo, golden_a=GOLDEN_A):
    write(repo, ".ai/_directives/A.contract.md", contract_a())
    write(repo, ".ai/_directives/A.golden.md", golden_a)
    for stem in "BCD":
        write(repo, f".ai/_directives/{stem}.contract.md", contract_other(stem, CONSUMES[stem]))
        write(repo, f".ai/_directives/{stem}.golden.md", GOLDEN_OWN)


def promote(repo, plan_source):
    git(repo, "commit", "--allow-empty", "-m", "promote", "-m", f"Plan-Source: {plan_source}")
    return head(repo)


def make_world(tmp_path, *, promoted=True, golden_a=GOLDEN_A):
    repo = init_repo(tmp_path / "checkout")
    write_directives(repo, golden_a)
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "directives")
    p = head(repo)
    seed_source = promote(repo, p) if promoted else p
    return SimpleNamespace(repo=repo, p=p, seed_source=seed_source)


def seeded_build(tmp_path, world, scope, *, source_root=True, seed_source=None):
    build = init_repo(tmp_path / "build")
    if source_root:
        write(build, ".ai/source_root", str(world.repo))
    git(build, "add", "-A")
    stems = ",".join(scope)
    git(
        build,
        "commit",
        "--allow-empty",
        "-m",
        f"seed: carry 0 file(s) for {stems}",
        "-m",
        f"Seed-Source: {seed_source or world.seed_source}\nSeed-Scope: {stems}",
    )
    return build


def edit_a(world, **kwargs):
    write(world.repo, ".ai/_directives/A.contract.md", contract_a(**kwargs))


# --- 8, 9, 10, 15, 18, 20, 23, 25: scope_check ---------------------------------------------------


def test_carried_8_changed_consumers_and_minimal_from_the_promotion(tmp_path):
    world = make_world(tmp_path)
    edit_a(world, body42="Edited body of 4.2.")
    build = seeded_build(tmp_path, world, ["A", "B", "D"])
    result = scope_check(build, ["A", "B", "D"])
    assert result.changed == ["A"]
    assert result.consumers == ["B", "D"]  # not C: its tag sits in an unchanged section
    assert result.minimal == ["A", "B", "D"]
    assert result.plan_source == world.p
    assert result.gates_rerun == []
    assert result.seed == SeedRecord(commit=head(build), source=world.seed_source, scope=["A", "B", "D"])


def test_carried_8_a_tag_whose_declaration_is_gone_names_no_section_and_its_consumer_counts(tmp_path):
    world = make_world(tmp_path)
    edit_a(world, body42="Edited body of 4.2.", declare_y=False)
    build = seeded_build(tmp_path, world, ["A", "B", "C", "D"])
    result = scope_check(build, ["A", "B", "C", "D"])
    assert result.changed == ["A"] and result.consumers == ["B", "C", "D"]


def test_carried_9_only_a_gate_section_edited_reruns_the_gate_and_changes_nothing(tmp_path):
    world = make_world(tmp_path)
    edit_a(world, gate="Edited gate text.")
    build = seeded_build(tmp_path, world, ["A"])
    result = scope_check(build, ["A"])
    assert result.changed == [] and result.minimal == [] and result.gates_rerun == ["A"]


def test_carried_9_with_no_plan_source_every_stem_with_a_contract_is_changed(tmp_path):
    world = make_world(tmp_path, promoted=False)
    build = seeded_build(tmp_path, world, ["A", "B", "C", "D"])
    result = scope_check(build, ["A", "B", "C", "D"])
    assert result.plan_source is None
    assert result.changed == ["A", "B", "C", "D"]
    assert result.consumers == [] and result.minimal == ["A", "B", "C", "D"]


def test_carried_10_a_build_with_no_seed_commit_is_not_checked(tmp_path):
    assert scope_check(init_repo(tmp_path / "plain"), ["A"]) is None


def test_carried_10_a_seed_commit_with_no_source_root_is_refused(tmp_path):
    world = make_world(tmp_path)
    build = seeded_build(tmp_path, world, ["A"], source_root=False)
    with pytest.raises(RuntimeError) as err:
        scope_check(build, ["A"])
    assert str(err.value) == (
        f"{build} has a seed commit but no .ai/source_root: its checkout is unknown"
    )


def test_carried_10_planned_stems_that_differ_from_the_seed_scope_are_refused(tmp_path):
    world = make_world(tmp_path)
    build = seeded_build(tmp_path, world, ["A"])
    with pytest.raises(ValueError) as err:
        scope_check(build, ["B"])
    assert str(err.value) == (
        "the build was seeded for A (Seed-Scope) but plan names B: "
        "plan exactly the seeded directives"
    )


def test_carried_10_a_seeded_scope_smaller_than_the_minimal_one_is_refused(tmp_path):
    world = make_world(tmp_path)
    edit_a(world, body42="Edited body of 4.2.")
    build = seeded_build(tmp_path, world, ["A"])
    with pytest.raises(ValueError) as err:
        scope_check(build, ["A"])
    assert str(err.value) == (
        f"the seeded scope A is smaller than the minimal scope A,B,D: changed since "
        f"{world.p[:12]}: A; consumers of a changed item: B, D; seed a new build with "
        f"--scope A,B,D"
    )


def test_carried_10_with_no_plan_source_the_refusal_names_the_first_promotion(tmp_path):
    world = make_world(tmp_path, promoted=False)
    build = seeded_build(tmp_path, world, ["A"])
    with pytest.raises(ValueError, match="changed since the first promotion: A, B, C, D; consumers of a changed item: none; seed a new build with --scope A,B,C,D"):
        scope_check(build, ["A"])


def test_carried_15_planned_stems_that_exceed_the_seed_scope_are_refused(tmp_path):
    world = make_world(tmp_path)
    edit_a(world, body42="Edited body of 4.2.")
    build = seeded_build(tmp_path, world, ["A", "B", "D"])
    assert scope_check(build, ["A", "B", "D"]).minimal == ["A", "B", "D"]
    assert scope_check(build, ["D", "A", "B"]) is not None
    with pytest.raises(ValueError) as err:
        scope_check(build, ["A", "B", "C", "D"])
    assert str(err.value) == (
        "the build was seeded for A, B, D (Seed-Scope) but plan names A, B, C, D: "
        "plan exactly the seeded directives"
    )


def test_carried_18_an_edited_golden_in_the_working_tree_changes_its_stem(tmp_path):
    world = make_world(tmp_path)
    build = seeded_build(tmp_path, world, ["A", "D"])
    assert scope_check(build, ["A", "D"]).changed == []
    write(world.repo, ".ai/_directives/A.golden.md", GOLDEN_A + "A new bullet line.\n")
    result = scope_check(build, ["A", "D"])
    assert result.changed == ["A"] and result.consumers == ["D"]  # D consumes an untagged name
    assert status(world.repo) != ""  # uncommitted: read from the working tree


def test_carried_13_scope_check_counts_a_carry_named_section_as_changing_its_stem(tmp_path):
    golden = "**Global sections:** §4.1\n\n1. **M1 - X (Covers Contract §4.1).**\n   *Carry:* §9 1\n"
    world = make_world(tmp_path, golden_a=golden)
    build = seeded_build(tmp_path, world, ["A", "D"])
    assert scope_check(build, ["A", "D"]).changed == []
    edit_a(world, appendix="Edited appendix.")
    assert scope_check(build, ["A", "D"]).changed == ["A"]
    write(world.repo, ".ai/_directives/A.contract.md", contract_a().replace("Body of 4.3.", "Other."))
    assert scope_check(build, ["A", "D"]).changed == []  # neither covered nor named


def test_carried_20_a_section_7_2_at_one_end_only_counts(tmp_path):
    bare = make_world(tmp_path / "bare", promoted=False)
    build = seeded_build(tmp_path / "bare", bare, ["A", "B", "C", "D"])
    assert scope_check(build, ["A", "B", "C", "D"]).gates_rerun == ["A", "B", "C", "D"]

    world = make_world(tmp_path / "since")
    edit_a(world, gate_heading=False)
    build = seeded_build(tmp_path / "since", world, ["A"])
    assert scope_check(build, ["A"]).gates_rerun == ["A"]


def test_carried_23_scope_check_writes_nothing_into_the_checkout(tmp_path):
    world = make_world(tmp_path)
    build = seeded_build(tmp_path, world, ["A"])
    edit_a(world, gate="Edited gate text.")
    git(world.repo, "add", "-A")
    git(world.repo, "commit", "-m", "edit A's gate")
    before = status(world.repo)
    scope_check(build, ["A"])
    assert status(world.repo) == before == ""
    assert not (world.repo / ".ai" / "SCOPE.json").exists()


def test_carried_25_a_contract_new_since_the_promotion_is_changed(tmp_path):
    world = make_world(tmp_path)
    write(world.repo, ".ai/_directives/E.contract.md", contract_other("E"))
    write(world.repo, ".ai/_directives/E.golden.md", GOLDEN_OWN)
    build = seeded_build(tmp_path, world, ["E"])
    result = scope_check(build, ["E"])
    assert result.changed == ["E"] and result.minimal == ["E"] and result.consumers == []


# --- 22: plan_base ----------------------------------------------------------------------------


def test_carried_22_plan_base_is_the_newest_plan_source_reachable_from_the_seed_source(tmp_path):
    world = make_world(tmp_path)
    repo = world.repo
    assert plan_base(repo, world.seed_source) == world.p
    newer = promote(repo, "f" * 40)
    assert plan_base(repo, newer) == "f" * 40
    assert plan_base(repo, world.seed_source) == world.p
    assert plan_base(repo, world.p) is None


def test_carried_22_a_checkout_with_no_promotion_has_no_base(tmp_path):
    repo = init_repo(tmp_path / "plain")
    assert plan_base(repo, head(repo)) is None


# --- write_scope ------------------------------------------------------------------------------


def test_write_scope_writes_the_seven_keys_in_order_every_list_sorted(tmp_path):
    result = ScopeResult(
        seed=SeedRecord(commit="c" * 40, source="s" * 40, scope=["B", "A"]),
        plan_source=None,
        changed=["B", "A"],
        consumers=["D", "C"],
        minimal=["D", "B", "A", "C"],
        gates_rerun=["B", "A"],
    )
    path = write_scope(tmp_path, result)
    assert path == tmp_path / ".ai" / "SCOPE.json"
    text = path.read_text()
    assert text.endswith("}\n")
    data = json.loads(text)
    assert list(data) == [
        "seed_source", "plan_source", "seed_scope", "changed", "consumers", "minimal", "gates_rerun",
    ]
    assert data == {
        "seed_source": "s" * 40,
        "plan_source": None,
        "seed_scope": ["A", "B"],
        "changed": ["A", "B"],
        "consumers": ["C", "D"],
        "minimal": ["A", "B", "C", "D"],
        "gates_rerun": ["A", "B"],
    }
    assert text == json.dumps(data, indent=2) + "\n"


# --- 11, 16, 19: cmd_plan ---------------------------------------------------------------------


def plan_setup(tmp_path, monkeypatch, *, commit_directive=True):
    root = init_repo(tmp_path / "root", commit=False)
    (root / ".gitignore").write_text("data/\n")
    git(root, "add", ".gitignore")
    git(root, "commit", "-m", "root base")
    if commit_directive:
        commit_file(root, ".ai/_directives/d.md", "d\n")
    else:
        write(root, ".ai/_directives/d.md", "d\n")
    target = init_repo(root / "data" / "b1")
    planner_runs = []

    def preflight_flag(root_, key):
        return "--build"

    async def run_script(root_, key, args, on_line):
        if key == "plan":
            planner_runs.append(args)
            (Path(root_) / "data" / "b1" / "planned.txt").write_text("planned\n")
        return 0

    monkeypatch.setattr(workflows, "preflight_flag", preflight_flag)
    monkeypatch.setattr(workflows, "run_script", run_script)
    return root, target, planner_runs


def run_plan(root, **kwargs):
    return asyncio.run(workflows.cmd_plan([".ai/_directives/d.md"], "b1", root, **kwargs))


def delta_branches(path):
    return git(path, "branch", "--list", "delta/*", "--format=%(refname:short)").stdout.split()


def scope_result(**kwargs):
    fields = dict(
        seed=SeedRecord(commit="c" * 40, source="a" * 40, scope=["A", "B"]),
        plan_source="p" * 40,
        changed=["A"],
        consumers=["B"],
        minimal=["A", "B"],
        gates_rerun=[],
    )
    fields.update(kwargs)
    return ScopeResult(**fields)


def test_carried_11_a_refusal_leaves_the_build_on_main_with_no_branch_and_no_planner(
    tmp_path, monkeypatch
):
    root, target, planner_runs = plan_setup(tmp_path, monkeypatch)

    def refusing(build_dir, planned):
        raise ValueError("the seeded scope A is smaller")

    with pytest.raises(ValueError, match="smaller"):
        run_plan(root, scope=refusing)
    assert branch_of(target) == "main" and status(target) == ""
    assert delta_branches(target) == []
    assert planner_runs == []


def test_carried_11_a_result_prints_its_line_and_the_first_plan_commit_holds_scope_json(
    tmp_path, monkeypatch, capsys
):
    root, target, planner_runs = plan_setup(tmp_path, monkeypatch)
    seen = []

    def scope(build_dir, planned):
        seen.append((build_dir, planned))
        return scope_result(changed=["B", "A"], consumers=["D", "C"], minimal=["D", "C", "B", "A"])

    assert run_plan(root, scope=scope) == 0
    assert seen == [(root / "data" / "b1", ["d"])]
    out = capsys.readouterr().out.splitlines()
    assert (
        "[deltactl plan] scope: seeded for A, B at aaaaaaaaaaaa; base pppppppppppp; "
        "changed: B, A; consumers: D, C; minimal: D, C, B, A"
    ) in out
    assert not any("gates to run again" in line for line in out)
    assert len(planner_runs) == 1
    assert branch_of(target) == delta_branches(target)[0]
    assert git(target, "log", "-1", "--format=%s").stdout.strip() == "plan: d"
    shown = git(target, "show", "HEAD:.ai/SCOPE.json").stdout
    data = json.loads(shown)
    assert list(data) == [
        "seed_source", "plan_source", "seed_scope", "changed", "consumers", "minimal", "gates_rerun",
    ]
    assert data["changed"] == ["A", "B"] and data["minimal"] == ["A", "B", "C", "D"]
    assert status(target) == ""


def test_carried_11_the_gates_line_prints_only_when_gates_are_to_rerun(tmp_path, monkeypatch, capsys):
    root, target, _ = plan_setup(tmp_path, monkeypatch)
    result = scope_result(plan_source=None, changed=[], consumers=[], minimal=[], gates_rerun=["A", "C"])
    assert run_plan(root, scope=lambda b, p: result) == 0
    out = capsys.readouterr().out.splitlines()
    assert (
        "[deltactl plan] scope: seeded for A, B at aaaaaaaaaaaa; base none; "
        "changed: none; consumers: none; minimal: none"
    ) in out
    assert "[deltactl plan] gates to run again (§7.2 changed): A, C" in out


def test_carried_11_no_result_prints_nothing_and_writes_no_scope_json(tmp_path, monkeypatch, capsys):
    root, target, _ = plan_setup(tmp_path, monkeypatch)
    assert run_plan(root, scope=lambda b, p: None) == 0
    assert "scope:" not in capsys.readouterr().out
    assert git(target, "ls-tree", "-r", "--name-only", "HEAD").stdout.find("SCOPE.json") == -1


def test_carried_19_the_uncommitted_directive_check_comes_before_the_scope_check(
    tmp_path, monkeypatch
):
    root, target, planner_runs = plan_setup(tmp_path, monkeypatch, commit_directive=False)
    called = []

    def scope(build_dir, planned):
        called.append(planned)
        raise ValueError("would refuse")

    with pytest.raises(RuntimeError, match=r"\?\? .*d\.md.*commit it before planning"):
        run_plan(root, scope=scope)
    assert called == []
    assert branch_of(target) == "main" and delta_branches(target) == []
    assert planner_runs == []


def test_carried_16_cmd_plan_defaults_to_the_real_scope_check():
    assert inspect.signature(workflows.cmd_plan).parameters["scope"].default is real_scope_check


def test_carried_16_a_plan_that_passes_no_scope_runs_the_real_check(tmp_path, monkeypatch):
    root, target, planner_runs = plan_setup(tmp_path, monkeypatch)
    # A seed commit with no .ai/source_root: only the real check refuses it.
    git(
        target, "commit", "--allow-empty", "-m", "seed: carry 0 file(s) for A",
        "-m", f"Seed-Source: {'a' * 40}\nSeed-Scope: A",
    )
    with pytest.raises(RuntimeError, match="has a seed commit but no .ai/source_root"):
        run_plan(root)
    assert planner_runs == [] and delta_branches(target) == []


# --- 12, 16, 17: cmd_gate_run -----------------------------------------------------------------


def gate_build(tmp_path):
    root = tmp_path / "root"
    build = root / "data" / "b1"
    (build / "scripts").mkdir(parents=True)
    (build / "data" / "subject").mkdir(parents=True)
    (build / "scripts" / "verify_sd01_a.py").write_text("print('SCRIPT RAN')\n")
    return root, build


def no_layout(build_dir, framework_root):
    return LayoutResult("S", [], 0, [])


def run_gate(root, **kwargs):
    out = io.StringIO()
    kwargs.setdefault("layout", no_layout)
    code = gate.cmd_gate_run(root, "b1", out=out, running=lambda: [], **kwargs)
    return code, out.getvalue()


def test_carried_12_a_changed_carried_path_fails_the_gate_before_any_script(tmp_path):
    root, build = gate_build(tmp_path)
    seen = []

    def carried(build_dir):
        seen.append(build_dir)
        return 3, ["tests/test_a.py"]

    code, text = run_gate(root, carried=carried)
    assert code == 1
    assert "[deltactl gate] carried: tests/test_a.py\n" in text
    assert text.endswith(
        "[deltactl gate] FAILED carried check: 1 path(s) changed; no gate script run\n"
    )
    assert "SCRIPT RAN" not in text
    assert seen == [build]
    assert (build / "data" / "subject").is_dir()
    assert not (build / "data" / ".gate-archive").exists()
    assert not (build / ".ai" / "reports" / "gate_runs").exists()  # no RUNS.md, no stale lock


def test_carried_12_each_change_prints_a_line_then_the_count(tmp_path):
    root, _ = gate_build(tmp_path)
    code, text = run_gate(root, carried=lambda b: (4, ["a.py", "b.py (missing)"]))
    assert code == 1
    assert text.index("carried: a.py\n") < text.index("carried: b.py (missing)\n")
    assert "FAILED carried check: 2 path(s) changed; no gate script run" in text


def test_carried_12_an_unchanged_seed_prints_its_line_and_the_scripts_run(tmp_path):
    root, build = gate_build(tmp_path)
    code, text = run_gate(root, carried=lambda b: (2, []))
    line = "[deltactl gate] carried: 2 carried path(s) unchanged since the seed\n"
    assert code == 0 and text.index(line) < text.index("SCRIPT RAN")
    assert (build / ".ai" / "reports" / "gate_runs" / "RUNS.md").is_file()


def test_carried_12_a_build_with_no_seed_prints_nothing_checked_and_the_scripts_run(tmp_path):
    root, _ = gate_build(tmp_path)
    code, text = run_gate(root, carried=lambda b: (0, []))
    line = "[deltactl gate] carried: not a seeded build; nothing checked\n"
    assert code == 0 and text.index(line) < text.index("SCRIPT RAN")


def test_carried_12_the_carried_check_comes_after_the_layout_check(tmp_path):
    root, _ = gate_build(tmp_path)
    called = []
    code, text = run_gate(
        root,
        layout=lambda b, f: LayoutResult("S", ["A"], 1, ["x.py: stray"]),
        carried=lambda b: called.append(b) or (1, ["y.py"]),
    )
    assert code == 1 and called == []
    assert "FAILED layout check" in text and "carried" not in text


def test_carried_16_the_check_hooks_default_to_the_real_checks():
    defaults = gate.cmd_gate_run.__kwdefaults__
    assert defaults["layout"] is gate.check_layout
    assert defaults["carried"] is check_carried


def test_carried_16_a_gate_run_that_passes_neither_hook_runs_both_checks(tmp_path):
    root, build = gate_build(tmp_path)
    init_repo(build)
    (build / ".ai").mkdir()
    (build / ".ai" / "carried").write_text(f"{'0' * 40}  tests/gone.py\n")
    out = io.StringIO()
    code = gate.cmd_gate_run(root, "b1", out=out, running=lambda: [])
    assert code == 1
    assert "[deltactl gate] carried: tests/gone.py (missing)\n" in out.getvalue()
    assert "SCRIPT RAN" not in out.getvalue()


def test_carried_17_the_run_lock_comes_before_both_checks(tmp_path):
    root, build = gate_build(tmp_path)
    lock = build / ".ai" / "reports" / "gate_runs" / "RUNNING"
    lock.parent.mkdir(parents=True)
    lock.write_text("4242\n")
    called = []
    out = io.StringIO()
    with pytest.raises(RuntimeError, match="4242"):
        gate.cmd_gate_run(
            root,
            "b1",
            out=out,
            running=lambda: [],
            alive=lambda pid: True,
            layout=lambda b, f: called.append("layout") or LayoutResult("S", ["A"], 1, ["x: stray"]),
            carried=lambda b: called.append("carried") or (1, ["y.py"]),
        )
    assert called == []
    assert "layout" not in out.getvalue() and "carried" not in out.getvalue()
    assert lock.read_text() == "4242\n"
