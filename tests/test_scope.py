"""§4.9 7–13, 15–24: the routing replay, the scope check, and the hooks in `plan` and `gate run`."""

import inspect
import io
import json
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from delta_console.gate import cmd_gate_run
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
from delta_console.workflows import cmd_plan
from tests.gitrepo import commit_file, git, head, init_repo, snapshot, status

# ---- fixtures: a contract with sections the goldens can cover --------------------------------


def body(**edits):
    """A contract with sections 4, 4.1–4.5, 5, 6, 7.1 and 9; `edits` replaces a section's text."""
    text = {
        "4": "intro-4",
        "4.1": "text-4.1",
        "4.2": "text-4.2",
        "4.3": "text-4.3",
        "4.4": "text-4.4",
        "4.5": "text-4.5",
        "5": "text-5",
        "6": "text-6",
        "7.1": "text-7.1",
        "9": "text-9",
    }
    text.update({key.replace("_", "."): value for key, value in edits.items()})
    lines = ["# Contract", ""]
    for section, content in text.items():
        level = "###" if "." in section else "##"
        lines += [f"{level} {section} Title {section}", content, ""]
    return "\n".join(lines)


def changes(golden, **edits):
    """Whether `routed_text` differs when the contract's sections in `edits` change."""
    return routed_text(body(), golden) != routed_text(body(**edits), golden)


COVER_44 = "**Global sections:** §4.1\n\n1. **M1 - A (Covers Contract §4.2–§4.4).**\n"


# ---- 7 ----------------------------------------------------------------------------------------


def test_7_a_covered_section_the_golden_and_a_second_line_marker_change_it():
    golden = "1. **M1 - A (Covers Contract §4.2).**\n"
    assert changes(golden, **{"4_2": "edited"})
    assert routed_text(body(), golden) != routed_text(body(), golden + "extra\n")
    second = "1. **M1 - A (Covers Contract §4.2).**\n   continued (Covers Contract §4.3)\n"
    assert changes(second, **{"4_3": "edited"})
    assert not changes(golden, **{"4_3": "edited"})


def test_7_a_section_no_marker_and_no_global_covers_changes_nothing():
    golden = "**Global sections:** §4.1\n\n1. **M1 - A (Covers Contract §4.2).**\n"
    assert not changes(golden, **{"9": "edited"})
    assert not changes(golden, **{"5": "edited"})
    assert changes(golden, **{"4_1": "edited"})


def test_7_a_dash_range_within_one_parent_covers_every_section_between():
    assert changes(COVER_44, **{"4_3": "edited"})
    assert changes(COVER_44, **{"4_2": "edited"}) and changes(COVER_44, **{"4_4": "edited"})
    assert not changes(COVER_44, **{"4_5": "edited"})


@pytest.mark.parametrize("marker", ["§4.2–§6", "§4.2–3", "§4.2-§3"])
def test_7_a_short_endpoint_inherits_the_prefix_and_covers_4_3_not_6(marker):
    golden = f"1. **M1 - A (Covers Contract {marker}).**\n"
    assert changes(golden, **{"4_3": "edited"})
    assert not changes(golden, **{"6": "edited"})
    assert not changes(golden, **{"5": "edited"})


def test_7_a_range_across_parents_covers_only_its_two_ends():
    golden = "1. **M1 - A (Covers Contract §4.2–§7.1).**\n"
    assert not changes(golden, **{"4_3": "edited"})
    assert not changes(golden, **{"5": "edited"}) and not changes(golden, **{"6": "edited"})
    assert changes(golden, **{"4_2": "edited"}) and changes(golden, **{"7_1": "edited"})


def test_7_a_list_splits_on_plus_and_comma():
    golden = "1. **M1 - A (Covers Contract §4.1 + §4.4, §5).**\n"
    for key in ("4_1", "4_4", "5"):
        assert changes(golden, **{key: "edited"})
    assert not changes(golden, **{"4_2": "edited"})


def test_7_a_covered_child_brings_its_unlisted_parents_intro():
    golden = "1. **M1 - A (Covers Contract §4.2).**\n"
    assert changes(golden, **{"4": "edited intro"})


def test_7_a_marker_naming_no_heading_is_skipped():
    golden = "1. **M1 - A (Covers Contract §8.8).**\n"
    assert routed_text(body(), golden) == golden + "\x1e"


def test_7_the_result_is_the_golden_a_separator_and_the_joined_spans():
    golden = "1. **M1 - A (Covers Contract §5, §9).**\n"
    assert routed_text(body(), golden) == golden + "\x1e## 5 Title 5\ntext-5\n\n## 9 Title 9\ntext-9"


# ---- 13, 21, 24 -------------------------------------------------------------------------------


def test_13_an_indented_carry_line_routes_the_section_it_names():
    golden = (
        "1. **M1 - A (Covers Contract §4.1).**\n"
        "   *Carry:* §4.3 [Group] 1–2; §6 3\n"
    )
    assert changes(golden, **{"4_3": "edited"}) and changes(golden, **{"6": "edited"})
    assert not changes(golden, **{"5": "edited"}) and not changes(golden, **{"4_4": "edited"})


def test_13_scope_check_counts_such_a_stem_changed(tmp_path):
    world = World(tmp_path, golden_a="1. **M1 - A (Covers Contract §4.1).**\n   *Carry:* §4.3 [G] 1; §6 3\n")
    world.write("A", world.a_text.replace("other-text", "edited-carried"))
    with pytest.raises(ValueError) as caught:
        scope_check(world.build, ["A"])
    assert "changed since" in str(caught.value) and ": A;" in str(caught.value)


def test_21_a_carry_line_outside_every_bullet_routes_nothing():
    outside = "*Carry:* §4.3\n\n1. **M1 - A (Covers Contract §4.1).**\n"
    inside = "1. **M1 - A (Covers Contract §4.1).**\n   *Carry:* §4.3\n"
    assert not changes(outside, **{"4_3": "edited"})
    assert changes(inside, **{"4_3": "edited"})


def test_24_a_coverage_map_quoted_in_code_routes_nothing():
    golden = (
        "1. **M1 - A (Covers Contract §4.2).**\n"
        "   `   2. indented (Covers Contract §4.4)`\n"
        "\n"
        "```\n"
        "3. **M3 - Fenced (Covers Contract §4.5).**\n"
        "**Global sections:** §4.3\n"
        "```\n"
    )
    for key in ("4_3", "4_4", "4_5"):
        assert not changes(golden, **{key: "edited"})
    assert changes(golden, **{"4_2": "edited"})


def test_24_an_unclosed_fence_stays_open_to_the_end():
    golden = "1. **M1 - A (Covers Contract §4.2).**\n```\n2. **M2 (Covers Contract §4.4).**\n"
    assert not changes(golden, **{"4_4": "edited"})


def test_mask_code_keeps_lengths_offsets_and_line_breaks():
    text = "a `b` c\n```py\nx = 1\n```\n``q`` end\n   ```\nopen\n"
    masked = mask_code(text)
    assert len(masked) == len(text)
    assert [len(line) for line in masked.splitlines()] == [len(line) for line in text.splitlines()]
    assert masked.splitlines()[0] == "a     c"
    assert masked.splitlines()[1:4] == [" " * 5, " " * 5, " " * 3]
    assert masked.splitlines()[4] == " " * 5 + " end"
    assert masked.splitlines()[5:] == [" " * 6, " " * 4]


# ---- section_span, consumed_tags, tag_section -------------------------------------------------


def test_section_span_runs_to_the_next_heading_of_equal_or_higher_level():
    text = body()
    assert section_span(text, "4.2") == "### 4.2 Title 4.2\ntext-4.2"
    assert section_span(text, "4").startswith("## 4 Title 4\nintro-4\n\n### 4.1")
    assert section_span(text, "4").endswith("text-4.5")
    assert section_span(text, "9") == "## 9 Title 9\ntext-9"
    assert section_span(text, "8.8") is None


def test_section_span_ignores_a_heading_inside_a_fence():
    text = "## 4 A\ntext\n```\n## 4.1 fake\n```\nmore\n## 5 B\n"
    assert section_span(text, "4.1") is None
    assert "more" in section_span(text, "4")


def test_consumed_tags_reads_the_producer_and_tag():
    text = (
        "## 8.2 Consumed\n\n```\n"
        "from delta_console.a import x  # A DeltaConsole/a.x\n"
        "\n"
        "from delta_console.d import z  # D untagged\n"
        "import delta_console.e  # E E.tag trailing words\n"
        "```\n"
    )
    assert consumed_tags(text) == [("A", "DeltaConsole/a.x"), ("D", None), ("E", "E.tag")]


def test_consumed_tags_is_empty_without_a_section_8_2():
    assert consumed_tags(body()) == []


def test_consumed_tags_refuses_a_line_with_no_producer_comment():
    text = "## 8.2 Consumed\n\n```\nfrom delta_console.a import x\n```\n"
    with pytest.raises(ValueError) as caught:
        consumed_tags(text)
    assert str(caught.value) == "§8.2 line 1 names no producer: 'from delta_console.a import x'"


def test_tag_section_finds_the_declaration_line_not_the_bare_tag():
    text = (
        "## 4 Top\n\n### 4.1 Early\nthe name `T.one` stands alone here\n\n"
        "### 4.2 Late\n- `@produces: T.one`\n\n### 4.3 After\n`T.two`\n"
    )
    assert tag_section(text, "T.one") == "4.2"
    assert tag_section(text, "T.two") is None
    assert tag_section(text, "T.three") is None


# ---- a satellite world ------------------------------------------------------------------------


def a_contract(s42="surface", s43="other-text", gate="gate-a", y_decl=True, gate_heading=True):
    lines = [
        "# A", "",
        "## 4 Behaviour", "intro", "",
        "### 4.1 Overview", "Names `DeltaConsole/a.x` and `DeltaConsole/a.y` are described.", "",
        "### 4.2 Surface", s42, "- `@produces: DeltaConsole/a.x`", "",
        "### 4.3 Other", s43, "- `@produces: DeltaConsole/a.y`" if y_decl else "- (declaration removed)", "",
        "## 6 Reference", "ref", "",
    ]
    if gate_heading:
        lines += ["## 7 Gates", "", "### 7.2 Gate", gate, ""]
    return "\n".join(lines)


def consumer_contract(name, producer_comment, gate="gate"):
    return "\n".join(
        [
            f"# {name}", "",
            "## 4 Behaviour", "intro", "",
            "## 7 Gates", "", "### 7.2 Gate", gate, "",
            "## 8.2 Consumed", "", "```",
            f"from delta_console.a import q  # {producer_comment}",
            "```", "",
        ]
    )


A_GOLDEN = "**Global sections:** §4.1\n\n1. **M1 - A (Covers Contract §4.2).**\n"


class World:
    """A satellite checkout (contracts A–D, a promotion commit `Plan-Source: p`) and a seeded build."""

    def __init__(self, tmp_path, scope=("A",), golden_a=A_GOLDEN, promote=True):
        self.src = init_repo((tmp_path / "sat").resolve(), commit=False)
        self.dir = self.src / ".ai" / "_directives"
        self.dir.mkdir(parents=True)
        self.a_text = a_contract()
        self.write("A", self.a_text)
        (self.dir / "A.golden.md").write_text(golden_a)
        self.write("B", consumer_contract("B", "A DeltaConsole/a.x"))
        self.write("C", consumer_contract("C", "A DeltaConsole/a.y"))
        self.write("D", consumer_contract("D", "A untagged"))
        git(self.src, "add", "-A")
        git(self.src, "commit", "-m", "first tree")
        self.p = head(self.src)
        if promote:
            commit_file(self.src, "promoted.txt", "x\n", f"promote\n\nPlan-Source: {self.p}")
        self.seed_source = head(self.src)
        self.build = init_repo((tmp_path / "build").resolve())
        (self.build / ".ai").mkdir(exist_ok=True)
        (self.build / ".ai" / "source_root").write_text(f"{self.src}\n")
        self.seed(scope)

    def write(self, stem, text):
        (self.dir / f"{stem}.contract.md").write_text(text)

    def commit(self, message="edit"):
        git(self.src, "add", "-A")
        git(self.src, "commit", "-m", message)

    def seed(self, scope):
        git(
            self.build, "commit", "--allow-empty", "-m", f"seed: carry 0 file(s) for {','.join(scope)}",
            "-m", f"Seed-Source: {self.seed_source}\nSeed-Scope: {','.join(scope)}",
        )


def check(world, planned=("A",)):
    return scope_check(world.build, list(planned))


# ---- 8, 9 -------------------------------------------------------------------------------------


def test_8_a_covered_edit_attributes_the_change_and_its_consumers(tmp_path):
    world = World(tmp_path, scope=("A", "B", "D"))
    world.write("A", a_contract(s42="edited surface"))
    result = check(world, ["A", "B", "D"])
    assert isinstance(result, ScopeResult)
    assert result.changed == ["A"] and result.consumers == ["B", "D"]
    assert result.minimal == ["A", "B", "D"] and result.plan_source == world.p
    assert result.seed.source == world.seed_source and result.gates_rerun == []


def test_8_the_tag_declaration_is_found_past_the_bare_tag_in_an_earlier_section(tmp_path):
    world = World(tmp_path)
    assert tag_section(world.a_text, "DeltaConsole/a.x") == "4.2"
    assert tag_section(world.a_text, "DeltaConsole/a.y") == "4.3"
    assert "`DeltaConsole/a.x`" in section_span(world.a_text, "4.1")


def test_8_a_removed_declaration_names_no_section_and_its_consumer_counts(tmp_path):
    world = World(tmp_path, scope=("A", "B", "C", "D"))
    world.write("A", a_contract(s42="edited surface", y_decl=False))
    result = check(world, ["A", "B", "C", "D"])
    assert result.changed == ["A"] and result.consumers == ["B", "C", "D"]


def test_8_a_declaration_missing_at_the_base_counts_too(tmp_path):
    world = World(tmp_path, scope=("A", "B", "C", "D"))
    world.write("A", a_contract(y_decl=False, s42="edited surface"))
    world.commit()
    result = check(world, ["A", "B", "C", "D"])
    assert result.consumers == ["B", "C", "D"]


def test_8_nothing_edited_changes_nothing(tmp_path):
    world = World(tmp_path)
    result = check(world)
    assert (result.changed, result.consumers, result.minimal, result.gates_rerun) == ([], [], [], [])
    assert result.seed == SeedRecord(commit=result.seed.commit, source=world.seed_source, scope=["A"])


def test_9_only_a_gate_edit_reruns_the_gate_and_changes_no_scope(tmp_path):
    world = World(tmp_path)
    world.write("A", a_contract(gate="edited gate"))
    result = check(world)
    assert result.changed == [] and result.minimal == [] and result.gates_rerun == ["A"]


def test_9_with_no_plan_source_every_stem_is_changed(tmp_path):
    world = World(tmp_path, scope=("A", "B", "C", "D"), promote=False)
    result = check(world, ["A", "B", "C", "D"])
    assert result.plan_source is None
    assert result.changed == ["A", "B", "C", "D"] and result.minimal == ["A", "B", "C", "D"]
    assert result.consumers == []


# ---- 10, 15 -----------------------------------------------------------------------------------


def test_10_planned_stems_must_equal_the_seeded_scope(tmp_path):
    world = World(tmp_path, scope=("A", "B"))
    with pytest.raises(ValueError) as caught:
        check(world, ["A"])
    assert str(caught.value) == (
        "the build was seeded for A, B (Seed-Scope) but plan names A: plan exactly the seeded directives"
    )


def test_10_a_seeded_scope_below_the_minimal_one_names_the_union(tmp_path):
    world = World(tmp_path)
    world.write("A", a_contract(s42="edited surface"))
    with pytest.raises(ValueError) as caught:
        check(world)
    assert str(caught.value) == (
        f"the seeded scope A is smaller than the minimal scope A,B,D: changed since {world.p[:12]}: A; "
        "consumers of a changed item: B, D; seed a new build with --scope A,B,D"
    )


def test_10_the_first_promotion_names_itself_when_no_base_exists(tmp_path):
    world = World(tmp_path, promote=False)
    with pytest.raises(ValueError) as caught:
        check(world)
    assert str(caught.value) == (
        "the seeded scope A is smaller than the minimal scope A,B,C,D: changed since the first promotion: "
        "A, B, C, D; consumers of a changed item: none; seed a new build with --scope A,B,C,D"
    )


def test_10_a_build_with_no_seed_commit_returns_none(tmp_path):
    build = init_repo(tmp_path / "plain")
    assert scope_check(build, ["A"]) is None


def test_10_a_seed_with_no_source_record_is_refused(tmp_path):
    world = World(tmp_path)
    (world.build / ".ai" / "source_root").unlink()
    with pytest.raises(RuntimeError, match="has a seed commit but no .ai/source_root: its checkout is unknown"):
        check(world)


def test_15_planned_stems_beyond_the_seeded_scope_are_refused_too(tmp_path):
    world = World(tmp_path, scope=("A", "B", "D"))
    world.write("A", a_contract(s42="edited surface"))
    assert check(world, ["A", "B", "D"]).minimal == ["A", "B", "D"]
    with pytest.raises(ValueError) as caught:
        check(world, ["A", "B", "C", "D"])
    assert str(caught.value) == (
        "the build was seeded for A, B, D (Seed-Scope) but plan names A, B, C, D: "
        "plan exactly the seeded directives"
    )


# ---- 18, 20, 22, 23 ---------------------------------------------------------------------------


def test_18_an_edit_to_only_the_golden_in_the_working_tree_counts(tmp_path):
    world = World(tmp_path)
    (world.dir / "A.golden.md").write_text(A_GOLDEN + "\n2. **M2 - B (Covers Contract §4.3).**\n")
    assert git(world.src, "diff", "--stat", "--", ".ai/_directives/A.contract.md").stdout == ""
    with pytest.raises(ValueError, match=r"changed since \w{12}: A;"):
        check(world)


def test_18_a_golden_missing_now_reads_as_empty(tmp_path):
    world = World(tmp_path)
    (world.dir / "A.golden.md").unlink()
    with pytest.raises(ValueError, match=r"changed since \w{12}: A;"):
        check(world)


def test_20_a_gate_section_present_at_one_end_only_counts(tmp_path):
    world = World(tmp_path / "again", scope=("A", "B", "C", "D"), promote=False)
    assert check(world, ["A", "B", "C", "D"]).gates_rerun == ["A", "B", "C", "D"]
    world = World(tmp_path / "third", scope=("A",))
    world.write("A", a_contract(gate_heading=False))
    assert check(world).gates_rerun == ["A"]


def test_22_the_base_is_the_newest_plan_source_reachable_from_the_seed_source(tmp_path):
    world = World(tmp_path)
    assert plan_base(world.src, world.seed_source) == world.p
    forty_f = "f" * 40
    commit_file(world.src, "later.txt", "x\n", f"later promotion\n\nPlan-Source: {forty_f}")
    assert plan_base(world.src, head(world.src)) == forty_f
    assert plan_base(world.src, world.seed_source) == world.p
    assert plan_base(world.src, world.p) is None


def test_22_a_checkout_with_no_promotion_commit_has_no_base(tmp_path):
    src = init_repo(tmp_path / "plain")
    assert plan_base(src, head(src)) is None


def test_23_the_check_writes_nothing_into_the_source_checkout(tmp_path):
    world = World(tmp_path)
    world.write("A", a_contract(gate="edited gate"))
    world.commit("edit gate")
    before = snapshot(world.src)
    result = check(world)
    assert result.gates_rerun == ["A"]
    assert snapshot(world.src) == before and status(world.src) == ""
    assert not (world.src / ".ai" / "SCOPE.json").exists()
    write_scope(world.build, result)
    assert not (world.src / ".ai" / "SCOPE.json").exists()


# ---- write_scope ------------------------------------------------------------------------------


def test_write_scope_has_seven_keys_in_order_and_sorted_lists(tmp_path):
    seed = SeedRecord(commit="c" * 40, source="s" * 40, scope=["B", "A"])
    result = ScopeResult(
        seed=seed, plan_source=None, changed=["B", "A"], consumers=["D", "C"],
        minimal=["D", "B", "A", "C"], gates_rerun=["B", "A"],
    )
    path = write_scope(tmp_path, result)
    assert path == tmp_path / ".ai" / "SCOPE.json"
    data = json.loads(path.read_text())
    assert list(data) == [
        "seed_source", "plan_source", "seed_scope", "changed", "consumers", "minimal", "gates_rerun",
    ]
    assert data["plan_source"] is None and data["seed_scope"] == ["A", "B"]
    assert data["minimal"] == ["A", "B", "C", "D"] and data["gates_rerun"] == ["A", "B"]
    assert path.read_text() == json.dumps(data, indent=2) + "\n"


# ---- 11, 19: cmd_plan -------------------------------------------------------------------------


class PlanBoundary:
    def __init__(self):
        self.scripts = []


@pytest.fixture
def plan_boundary(monkeypatch, tmp_path):
    spy = PlanBoundary()

    def preflight_flag(root, key):
        return "--build"

    async def run_script(root, key, args, on_line):
        spy.scripts.append(key)
        if key == "plan":  # a real planner writes milestones: each plan: commit has something to record
            (root / "data" / args[-1] / f"planned-{len(spy.scripts)}.txt").write_text("x")
        return 0

    monkeypatch.setattr("delta_console.workflows.preflight_flag", preflight_flag)
    monkeypatch.setattr("delta_console.workflows.run_script", run_script)
    monkeypatch.chdir(tmp_path)
    return spy


def result_for(**over):
    values = dict(
        seed=SeedRecord(commit="c" * 40, source="1234567890abcdef" + "0" * 24, scope=["B", "A"]),
        plan_source="abcdef0123456789" + "0" * 24,
        changed=["A"], consumers=["B"], minimal=["B", "A"], gates_rerun=[],
    )
    values.update(over)
    return ScopeResult(**values)


def plan_root(tmp_path):
    root = (tmp_path / "fw").resolve()
    init_repo(root / "data" / "b1")
    return root


def delta_branches(path):
    return git(path, "for-each-ref", "--format=%(refname:short)", "refs/heads/delta/").stdout.split()


async def test_11_a_refusal_leaves_the_build_on_main_with_no_branch_and_no_planner(plan_boundary, tmp_path):
    root = plan_root(tmp_path)
    target = root / "data" / "b1"

    def refusing(project_dir, planned):
        raise ValueError("scope refused")

    before = snapshot(target)
    with pytest.raises(ValueError, match="scope refused"):
        await cmd_plan(["d.md"], "b1", root, scope=refusing)
    assert snapshot(target) == before and delta_branches(target) == []
    assert plan_boundary.scripts == []


async def test_11_a_result_prints_the_scope_line_and_commits_scope_json(plan_boundary, tmp_path, capsys):
    root = plan_root(tmp_path)
    target = root / "data" / "b1"
    calls = []

    def scope(project_dir, planned):
        calls.append((project_dir, planned))
        return result_for()

    assert await cmd_plan(["x/d.md", "e.md"], "b1", root, scope=scope) == 0
    assert calls == [(target, ["d", "e"])]
    lines = capsys.readouterr().out.splitlines()
    assert (
        "[deltactl plan] scope: seeded for B,A at 1234567890ab; base abcdef012345; changed: A; "
        "consumers: B; minimal: B, A"
    ) in lines
    assert not any("gates to run again" in line for line in lines)
    assert plan_boundary.scripts == ["plan", "plan"]
    first = git(target, "log", "--reverse", "--format=%H %s", "--grep=^plan: ").stdout.splitlines()[0]
    assert first.endswith("plan: d")
    files = git(target, "show", "--name-only", "--format=", first.split()[0]).stdout.split()
    assert ".ai/SCOPE.json" in files
    shown = git(target, "show", f"{first.split()[0]}:.ai/SCOPE.json").stdout
    data = json.loads(shown)
    assert list(data) == [
        "seed_source", "plan_source", "seed_scope", "changed", "consumers", "minimal", "gates_rerun",
    ]
    assert data["seed_scope"] == ["A", "B"] and data["minimal"] == ["A", "B"]


async def test_11_the_gates_line_prints_only_when_gates_rerun_is_not_empty(plan_boundary, tmp_path, capsys):
    root = plan_root(tmp_path)
    result = result_for(plan_source=None, changed=[], consumers=[], minimal=[], gates_rerun=["A", "C"])
    assert await cmd_plan(["d.md"], "b1", root, scope=lambda project_dir, planned: result) == 0
    lines = capsys.readouterr().out.splitlines()
    assert (
        "[deltactl plan] scope: seeded for B,A at 1234567890ab; base none; changed: none; "
        "consumers: none; minimal: none"
    ) in lines
    assert "[deltactl plan] gates to run again (§7.2 changed): A, C" in lines
    assert lines.index("[deltactl plan] gates to run again (§7.2 changed): A, C") == lines.index(
        next(line for line in lines if line.startswith("[deltactl plan] scope:"))
    ) + 1


async def test_11_a_build_with_no_seed_writes_no_scope_json(plan_boundary, tmp_path):
    root = plan_root(tmp_path)
    target = root / "data" / "b1"
    assert await cmd_plan(["d.md"], "b1", root, scope=lambda project_dir, planned: None) == 0
    assert not (target / ".ai" / "SCOPE.json").exists()


async def test_19_the_source_commit_refusal_comes_before_the_scope_check(plan_boundary, tmp_path):
    root = (tmp_path / "fw").resolve()
    target = init_repo(root / "data" / "b1")
    sat = init_repo((tmp_path / "sat").resolve())
    commit_file(sat, "held.md", "x\n")
    commit_file(sat, "held.contract.md", "x\n")
    commit_file(sat, "held.golden.md", "x\n")
    commit_file(target, ".ai/source_root", f"{sat}\n")
    called = []

    def scope(project_dir, planned):
        called.append(planned)
        raise ValueError("scope would refuse")

    before = snapshot(target)
    with pytest.raises(RuntimeError, match=r"HEAD holds no .*gone\.md.*commit it before planning"):
        await cmd_plan([str(sat / "held.md"), str(sat / "gone.md")], "b1", root, scope=scope)
    assert called == [] and snapshot(target) == before
    assert delta_branches(target) == [] and plan_boundary.scripts == []


# ---- 12, 16, 17: cmd_gate_run -----------------------------------------------------------------

FIXED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def nothing_checked(build_dir, framework_root):
    return SimpleNamespace(source="S", directives=[], owned=0, violations=[])


@pytest.fixture
def fw(tmp_path):
    root = (tmp_path / "fw").resolve()
    scripts = root / "data" / "b1" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "verify_sd01_a.py").write_text("open('ran', 'w').write('x')\nprint('script output')\n")
    return root


def run_gate(fw, **kwargs):
    out = io.StringIO()
    kwargs.setdefault("layout", nothing_checked)
    code = cmd_gate_run(
        fw, "b1", None, out=out, python=sys.executable, running=lambda: [], clock=lambda: FIXED, **kwargs
    )
    return code, out.getvalue()


def test_12_a_change_fails_before_any_script_archive_or_index_row(fw):
    build = fw / "data" / "b1"
    (build / "data" / "subj").mkdir(parents=True)
    (build / "data" / "subj" / "keep.txt").write_text("k")
    code, text = run_gate(fw, carried=lambda build_dir: (3, ["delta_console/a.py"]))
    assert code == 1
    assert "[deltactl gate] carried: delta_console/a.py\n" in text
    assert text.endswith("[deltactl gate] FAILED carried check: 1 path(s) changed; no gate script run\n")
    assert "gate run summary" not in text and "script output" not in text
    assert not (build / "ran").exists() and (build / "data" / "subj" / "keep.txt").exists()
    assert not (build / "data" / ".gate-archive").exists()
    assert not (build / ".ai/reports/gate_runs/RUNS.md").exists()
    assert not (build / ".ai/reports/gate_runs/RUNNING").exists()


def test_12_every_change_has_its_own_line_and_the_count(fw):
    code, text = run_gate(fw, carried=lambda build_dir: (4, ["a (missing)", "b"]))
    assert code == 1
    assert text.splitlines()[-3:] == [
        "[deltactl gate] carried: a (missing)",
        "[deltactl gate] carried: b",
        "[deltactl gate] FAILED carried check: 2 path(s) changed; no gate script run",
    ]


def test_12_an_unchanged_seeded_build_prints_the_count_and_runs_the_scripts(fw):
    code, text = run_gate(fw, carried=lambda build_dir: (2, []))
    assert code == 0 and (fw / "data" / "b1" / "ran").exists()
    line = "[deltactl gate] carried: 2 carried path(s) unchanged since the seed"
    assert line in text and text.index(line) < text.index("script output")


def test_12_a_build_with_no_listing_prints_nothing_checked_and_runs_the_scripts(fw):
    code, text = run_gate(fw, carried=lambda build_dir: (0, []))
    line = "[deltactl gate] carried: not a seeded build; nothing checked"
    assert code == 0 and line in text and text.index(line) < text.index("script output")
    assert (fw / "data" / "b1" / "ran").exists()


def test_12_the_carried_check_comes_after_the_layout_check(fw):
    calls = []

    def layout(build_dir, framework_root):
        calls.append("layout")
        return SimpleNamespace(source="S", directives=["A"], owned=1, violations=["v"])

    code, text = run_gate(fw, layout=layout, carried=lambda build_dir: calls.append("carried") or (0, []))
    assert code == 1 and calls == ["layout"] and "carried" not in text


def test_12_the_real_check_fails_a_build_whose_carried_file_changed(fw, tmp_path):
    build = fw / "data" / "b1"
    init_repo(build)
    (build / "carried.txt").write_text("original\n")
    blob = git(build, "hash-object", "carried.txt").stdout.strip()
    (build / ".ai").mkdir()
    (build / ".ai" / "carried").write_text(f"{blob}  carried.txt\n")
    assert check_carried(build) == (1, [])
    code, text = run_gate(fw)
    assert code == 0 and "carried: 1 carried path(s) unchanged since the seed" in text
    (build / "carried.txt").write_text("changed\n")
    (build / "ran").unlink()
    code, text = run_gate(fw)
    assert code == 1 and "[deltactl gate] carried: carried.txt\n" in text and not (build / "ran").exists()


def test_16_each_hook_defaults_to_its_real_check():
    from delta_console.layout import check_layout
    from delta_console.scope import scope_check as real_scope

    gate_params = inspect.signature(cmd_gate_run).parameters
    assert gate_params["carried"].default is check_carried
    assert gate_params["layout"].default is check_layout
    assert inspect.signature(cmd_plan).parameters["scope"].default is real_scope


def test_17_the_run_lock_comes_before_both_checks(fw):
    lock = fw / "data" / "b1" / ".ai/reports/gate_runs/RUNNING"
    lock.parent.mkdir(parents=True)
    lock.write_text("4242\n")
    calls = []

    def layout(build_dir, framework_root):
        calls.append("layout")
        return SimpleNamespace(source="S", directives=["A"], owned=1, violations=["v"])

    out = io.StringIO()
    with pytest.raises(RuntimeError, match="4242"):
        cmd_gate_run(
            fw, "b1", out=out, python=sys.executable, running=lambda: [], clock=lambda: FIXED,
            alive=lambda pid: True, layout=layout, carried=lambda build_dir: calls.append("carried") or (1, ["x"]),
        )
    assert calls == [] and "layout" not in out.getvalue() and "carried" not in out.getvalue()
    assert lock.read_text() == "4242\n"
