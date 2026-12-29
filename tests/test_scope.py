"""§4.9's routing replay, the scope check, and its place in `plan`.

Each `test_case_NN` is the carried case of that number; the rest of the 26 are in `test_seed`.
"""

import json
from pathlib import Path

import pytest

from delta_console import framework, workflows
from delta_console.scope import (
    ScopeResult,
    consumed_tags,
    plan_base,
    routed_text,
    scope_check,
    section_span,
    tag_section,
)
from delta_console.seed import SeedRecord
from tests.gitrepo import branch_of, commit_file, git, head, init_repo, log, status


def refuse(*args, **kwargs):
    raise AssertionError(f"a real boundary was reached: {args}")


@pytest.fixture(autouse=True)
def _sealed(monkeypatch, tmp_path):
    """A cwd of the test's own, no reporter and no factory script."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(framework, "_probe", refuse)
    monkeypatch.setattr(framework, "_stream", refuse)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)


# --- A checkout with a promotion, and builds seeded from it --------------------------------------


def declared(tag: str) -> str:
    # Built in pieces: no file here holds a declaration of its own.
    return "`@" "produces: " + tag + "`"


A_X, A_Y, A_Z = "DeltaConsole/a.x", "DeltaConsole/a.y", "DeltaConsole/a.z"
GATE = "## 7 Verification\n\n### 7.2 Gate\nrun the gate\n"
A_CONTRACT = (
    "# A\n\n## 4 Core\n\n"
    f"### 4.1 Names\n`{A_X}` `{A_Y}` `{A_Z}`\n\n"
    f"### 4.2 Reading\n{declared(A_X)}\nread one line\n\n"
    f"### 4.3 Writing\n{declared(A_Y)}\nwrite one line\n\n"
    f"{GATE}"
)
GOLDEN = "1. **M1 - Core (Covers Contract §4.1 + §4.2 + §4.3).** Build it.\n"


def consumer(stem: str, tag: str) -> str:
    return (
        f"# {stem}\n\n{GATE}\n## 8 Interface\n\n### 8.2 Consumed\n\n"
        f"```python\nfrom delta_console.a import name  # A {tag}\n```\n"
    )


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def commit_all(repo: Path, *message: str) -> str:
    git(repo, "add", "-A")
    flags = [word for part in message or ("edit",) for word in ("-m", part)]
    git(repo, "commit", "--allow-empty", *flags)
    return head(repo)


def contract_of(source: Path, stem: str) -> Path:
    return source / ".ai" / "_directives" / f"{stem}.contract.md"


def golden_of(source: Path, stem: str) -> Path:
    return source / ".ai" / "_directives" / f"{stem}.golden.md"


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def make_checkout(path: Path, *, promoted: bool = True) -> tuple[Path, str]:
    """Contracts A to D and A's golden, then the promotion of that commit; its sha is `<p>`."""
    init_repo(path, commit=False)
    write(contract_of(path, "A"), A_CONTRACT)
    write(golden_of(path, "A"), GOLDEN)
    for stem, tag in (("B", A_X), ("C", A_Y), ("D", "untagged")):
        write(contract_of(path, stem), consumer(stem, tag))
    planned = commit_all(path, "directives")
    if promoted:
        commit_all(path, "promote: a build", f"Plan-Source: {planned}")
    return path, planned


def make_build(path: Path, source: Path, scope: str, seed_source: str | None = None) -> Path:
    """A build with a seed commit for `scope`, seeded from `source`'s `HEAD` by default."""
    init_repo(path)
    commit_file(path, ".ai/source_root", f"{source}\n")
    commit_all(
        path,
        f"seed: carry 0 file(s) for {scope}",
        f"Seed-Source: {seed_source or head(source)}\nSeed-Scope: {scope}",
    )
    return path


@pytest.fixture
def checkout(tmp_path):
    return make_checkout(tmp_path.resolve() / "checkout")


def edit_covered_section(source: Path) -> str:
    edit(contract_of(source, "A"), "read one line", "read two lines")
    return commit_all(source)


def refusal(build: Path, planned: list[str]) -> str:
    with pytest.raises(ValueError) as error:
        scope_check(build, planned)
    return str(error.value)


# --- Routing replay ------------------------------------------------------------------------------

SECTIONS = ["4.1", "4.2", "4.3", "4.4", "4.5", "4.6", "5", "6", "7.1", "9"]
NUMBERED = (
    "# N\n\n## 4 Four\ntext of 4\n"
    + "".join(f"### 4.{n} Part\ntext of 4.{n}\n" for n in range(1, 7))
    + "## 5 Five\ntext of 5\n## 6 Six\ntext of 6\n## 7 Seven\n### 7.1 Part\ntext of 7.1\n"
    + "## 9 Nine\ntext of 9\n"
)


def edited(contract: str, section: str) -> str:
    old = f"text of {section}\n"
    assert old in contract
    return contract.replace(old, f"text of {section}, changed\n")


def routed_sections(golden: str, contract: str = NUMBERED) -> list[str]:
    """The sections whose edit changes what `golden` routes."""
    before = routed_text(contract, golden)
    return [s for s in SECTIONS if routed_text(edited(contract, s), golden) != before]


def bullet(covers: str) -> str:
    return f"1. **M1 - One (Covers Contract {covers}).** Build.\n"


def test_case_07_markers_ranges_and_lists():
    golden = bullet("§4.1")
    assert routed_sections(golden) == ["4.1"]
    assert routed_text(NUMBERED, golden) != routed_text(NUMBERED, golden + "more\n")
    assert routed_sections("**Global sections:** §5 + §9\n\n" + golden) == ["4.1", "5", "9"]
    second_line = bullet("§4.1") + "   and (Covers Contract §4.3) too\n"
    assert routed_sections(second_line) == ["4.1", "4.3"]

    assert routed_sections(bullet("§4.2–§4.4")) == ["4.2", "4.3", "4.4"]
    assert routed_sections(bullet("§4.2–5")) == ["4.2", "4.3", "4.4", "4.5"]
    assert routed_sections(bullet("§4.2–§6")) == ["4.2", "4.3", "4.4", "4.5", "4.6"]
    assert routed_sections(bullet("§4.2–3")) == ["4.2", "4.3"]
    assert routed_sections(bullet("§4.2-§3")) == ["4.2", "4.3"]
    assert routed_sections(bullet("§4.2—§4.4")) == ["4.2", "4.3", "4.4"]
    assert routed_sections(bullet("§4.2–§7.1")) == ["4.2", "7.1"]
    assert routed_sections(bullet("§4.1 + §4.4, §5")) == ["4.1", "4.4", "5"]

    for prose, expected in (
        ("§4.1 and §4.2", ["4.1", "4.2"]),
        ("section §4.2", ["4.2"]),
        ("sections 4.4 and 5, plus §9", ["4.4", "5", "9"]),
        ("§6 and §4.2–§4.4 with §9", ["4.2", "4.3", "4.4", "6", "9"]),
    ):
        assert routed_sections(bullet(prose)) == expected, prose

    with pytest.raises(ValueError, match="§8.2 has no fenced block"):
        consumed_tags("# A\n\n## 8 Interface\n\n### 8.2 Consumed\n\nOnly prose here.\n")


def test_case_13_a_carry_line_routes_its_sections(tmp_path):
    golden = bullet("§4.1") + "   Build it.\n   *Carry:* §7.1 [Group] 1–2; §6 3\n"
    assert routed_sections(golden) == ["4.1", "6", "7.1"]

    source = init_repo(tmp_path.resolve() / "checkout", commit=False)
    write(contract_of(source, "N"), NUMBERED)
    write(golden_of(source, "N"), golden)
    planned = commit_all(source)
    commit_all(source, "promote", f"Plan-Source: {planned}")
    build = make_build(tmp_path / "build", source, "N")

    for section, changed in (("7.1", ["N"]), ("6", ["N"]), ("9", [])):
        write(contract_of(source, "N"), edited(NUMBERED, section))
        assert scope_check(build, ["N"]).changed == changed, section


def test_case_21_a_carry_line_outside_every_bullet_routes_nothing():
    carry = "*Carry:* §4.3\n"

    assert routed_sections(carry + bullet("§4.1")) == ["4.1"]
    assert routed_sections(bullet("§4.1") + carry) == ["4.1", "4.3"]


def test_case_24_a_coverage_map_quoted_in_code_routes_nothing():
    golden = (
        bullet("§4.2")
        + "   `   2. indented (Covers Contract §4.4)`\n"
        + "\n```text\n3. **M3 - Fenced (Covers Contract §4.5).**\n**Global sections:** §4.3\n```\n"
    )

    assert routed_sections(golden) == ["4.2"]


def test_case_26_spans_are_joined_by_a_blank_line():
    contract = "## 4 A\nfour\n### 4.1 B\none\n### 4.2 C\ntwo\n### 4.3 D\nthree\n"
    golden = bullet("§4.1 + §4.3")

    assert routed_text(contract, golden) == (
        golden + "\x1e## 4 A\nfour\n\n\n### 4.1 B\none\n\n\n### 4.3 D\nthree\n"
    )
    assert section_span(contract, "4.2") == "### 4.2 C\ntwo\n"
    assert section_span(contract, "8") is None


# --- The scope check -----------------------------------------------------------------------------


def test_section_span_ignores_a_heading_inside_code():
    text = "## 4 Real\n\n```\n## 5 Fake\n```\n\nstill four\n\n## 6 Next\n"
    assert "still four" in section_span(text, "4")
    assert section_span(text, "5") is None


def test_a_consumed_line_with_no_producer_is_named_by_its_number():
    block = "from a import x  # A t\n\nfrom z import w\n"
    with pytest.raises(ValueError) as error:
        consumed_tags(f"# A\n\n## 8 Interface\n\n### 8.2 Consumed\n\n```python\n{block}```\n")
    assert str(error.value).startswith("§8.2 line 3 ")


def test_case_08_the_consumers_of_a_changed_item(tmp_path, checkout):
    source, planned = checkout
    assert tag_section(A_CONTRACT, A_X) == "4.2"
    assert consumed_tags(consumer("D", "untagged")) == [("A", None)]
    seed_source = edit_covered_section(source)
    build = make_build(tmp_path / "build", source, "A,B,D")

    result = scope_check(build, ["A", "B", "D"])

    assert result.seed == SeedRecord(head(build), seed_source, ["A", "B", "D"])
    assert result.plan_source == planned
    assert (result.changed, result.consumers) == (["A"], ["B", "D"])
    assert (result.minimal, result.gates_rerun) == (["A", "B", "D"], [])

    edit(contract_of(source, "A"), f"{declared(A_Y)}\n", "")
    wider = make_build(tmp_path / "wider", source, "A,B,C,D")

    assert scope_check(wider, ["A", "B", "C", "D"]).consumers == ["B", "C", "D"]


def test_case_09_only_the_gate_changed_or_nothing_promoted(tmp_path, checkout):
    source, _ = checkout
    edit(contract_of(source, "A"), "run the gate", "run it twice")
    commit_all(source)

    result = scope_check(make_build(tmp_path / "build", source, "A"), ["A"])

    assert (result.changed, result.minimal, result.gates_rerun) == ([], [], ["A"])

    unpromoted, _ = make_checkout(tmp_path.resolve() / "unpromoted", promoted=False)
    build = make_build(tmp_path / "other", unpromoted, "A,B,C,D")

    result = scope_check(build, ["A", "B", "C", "D"])

    assert result.plan_source is None
    assert result.changed == ["A", "B", "C", "D"]


def test_case_10_the_refusals(tmp_path, checkout):
    source, planned = checkout
    edit_covered_section(source)
    build = make_build(tmp_path / "build", source, "A")

    assert refusal(build, ["B"]) == (
        "the build was seeded for A (Seed-Scope) but plan names B: plan exactly the seeded "
        "directives"
    )
    assert refusal(build, ["A"]) == (
        f"the seeded scope A is smaller than the minimal scope A,B,D: changed since "
        f"{planned[:12]}: A; consumers of a changed item: B, D; seed a new build with "
        "--scope A,B,D"
    )
    assert scope_check(init_repo(tmp_path / "unseeded"), ["A"]) is None


def test_case_15_more_planned_than_seeded_is_refused(tmp_path, checkout):
    source, _ = checkout
    edit_covered_section(source)
    build = make_build(tmp_path / "build", source, "A,B,D")

    assert scope_check(build, ["A", "B", "D"]).minimal == ["A", "B", "D"]
    assert refusal(build, ["A", "B", "C", "D"]) == (
        "the build was seeded for A, B, D (Seed-Scope) but plan names A, B, C, D: plan exactly "
        "the seeded directives"
    )


def test_case_18_a_golden_edited_in_the_working_tree(tmp_path, checkout):
    source, _ = checkout
    build = make_build(tmp_path / "build", source, "A,D")
    golden_of(source, "A").write_text(GOLDEN + "one more line\n", encoding="utf-8")

    assert scope_check(build, ["A", "D"]).changed == ["A"]


def test_case_20_a_gate_section_at_one_end_only(tmp_path, checkout):
    unpromoted, _ = make_checkout(tmp_path.resolve() / "unpromoted", promoted=False)
    every = make_build(tmp_path / "every", unpromoted, "A,B,C,D")

    assert scope_check(every, ["A", "B", "C", "D"]).gates_rerun == ["A", "B", "C", "D"]

    source, _ = checkout
    edit(contract_of(source, "A"), "### 7.2 Gate\n", "")
    build = make_build(tmp_path / "build", source, "A")

    assert scope_check(build, ["A"]).gates_rerun == ["A"]


def test_case_22_the_plan_base_follows_the_seed_source(tmp_path, checkout):
    source, planned = checkout
    seed_source = head(source)

    assert plan_base(source, seed_source) == planned
    commit_all(source, "promote: another", f"Plan-Source: {'f' * 40}")
    assert plan_base(source, "HEAD") == "f" * 40
    assert plan_base(source, seed_source) == planned
    assert plan_base(source, planned) is None
    unpromoted, _ = make_checkout(tmp_path / "unpromoted", promoted=False)
    assert plan_base(unpromoted, "HEAD") is None


def test_case_23_the_check_writes_nothing_into_the_source(tmp_path, checkout):
    source, _ = checkout
    build = make_build(tmp_path / "build", source, "A")
    edit(contract_of(source, "A"), "run the gate", "run it twice")
    commit_all(source)
    write(source / "untracked", "left alone\n")
    before = status(source)

    scope_check(build, ["A"])

    assert status(source) == before
    assert not (source / ".ai" / "SCOPE.json").exists()


def test_case_25_a_new_contract_is_changed(tmp_path, checkout):
    source, _ = checkout
    write(contract_of(source, "E"), "# E\n\n## 4 New\nnew\n")
    build = make_build(tmp_path / "build", source, "E")

    result = scope_check(build, ["E"])

    assert (result.changed, result.minimal, result.consumers) == (["E"], ["E"], [])


# --- plan ----------------------------------------------------------------------------------------


@pytest.fixture
def planning(tmp_path, monkeypatch):
    """A framework root with a clean build `b1` and `d.md`; the planner's runs are recorded."""
    root = tmp_path.resolve() / "root"
    build = init_repo(root / "data" / "b1")
    write(root / "d.md", "directive\n")
    runs = []

    async def run_script(at, key, args, on_line):
        runs.append(key)
        write(build / "plan.md", f"{args}\n")
        return 0

    monkeypatch.setattr(workflows, "preflight_flag", lambda at, key: "--build")
    monkeypatch.setattr(workflows, "run_script", run_script)
    return root, build, runs


def left_alone(build: Path, before: str, runs: list) -> None:
    assert (branch_of(build), status(build), log(build)) == ("main", "", before)
    assert git(build, "branch", "--list", "delta/*").stdout == ""
    assert runs == []


@pytest.mark.parametrize("gates", [["C", "A"], []])
async def test_case_11_plan_with_a_scope_check(planning, gates):
    root, build, runs = planning
    before = log(build)
    lines = []

    def refusing(at, planned):
        raise ValueError("too small")

    with pytest.raises(ValueError, match="too small"):
        await workflows.cmd_plan(["d.md"], "b1", root, echo=lines.append, scope=refusing)
    left_alone(build, before, runs)

    seed = SeedRecord("c" * 40, "5" * 40, ["d", "B"])
    found = ScopeResult(seed, "9" * 40, ["d", "B"], [], ["d", "B"], gates)
    asked = []

    def passing(at, planned):
        asked.append((at, planned))
        return found

    assert await workflows.cmd_plan(["d.md"], "b1", root, echo=lines.append, scope=passing) == 0

    assert asked == [(build, ["d"])]
    assert (
        f"[deltactl plan] scope: seeded for d, B at {'5' * 12}; base {'9' * 12}; "
        "changed: d, B; consumers: none; minimal: d, B"
    ) in lines
    gate_lines = [line for line in lines if "gates to run again" in line]
    assert gate_lines == (
        ["[deltactl plan] gates to run again (§7.2 changed): C, A"] if gates else []
    )
    first = git(build, "log", "--reverse", "--format=%H", "main..HEAD").stdout.split()[0]
    record = json.loads(git(build, "show", f"{first}:.ai/SCOPE.json").stdout)
    assert list(record.items()) == [
        ("seed_source", "5" * 40),
        ("plan_source", "9" * 40),
        ("seed_scope", ["B", "d"]),
        ("changed", ["B", "d"]),
        ("consumers", []),
        ("minimal", ["B", "d"]),
        ("gates_rerun", sorted(gates)),
    ]


async def test_case_19_an_uncommitted_directive_is_refused_before_the_scope(planning, tmp_path):
    root, build, runs = planning
    satellite = init_repo(tmp_path.resolve() / "satellite")
    commit_file(build, ".ai/source_root", f"{satellite}\n")
    path = write(satellite / ".ai" / "_directives" / "new.md", "new\n")
    before = log(build)
    asked = []

    def refusing(at, planned):
        asked.append(planned)
        raise ValueError("too small")

    with pytest.raises(RuntimeError) as error:
        await workflows.cmd_plan([str(path)], "b1", root, echo=lambda line: None, scope=refusing)

    assert "?? .ai/_directives/new.md" in str(error.value)
    assert str(error.value).endswith("commit it before planning")
    assert asked == []
    left_alone(build, before, runs)
