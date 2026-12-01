"""Scoped builds: the scope check (DeltaConsoleCore §4.9, REQUIRED 7–11, 13, 15, 16, 18)."""

from __future__ import annotations

import inspect
import io
import json
import shutil
from pathlib import Path

import pytest

from delta_console import workflows
from delta_console.gate import cmd_gate_run
from delta_console.layout import check_layout
from delta_console.scope import (
    ScopeResult,
    consumed_tags,
    plan_base,
    routed_text,
    scope_check,
    section_span,
    tag_section,
    write_scope,
)
from delta_console.seed import SeedPlan, SeedRecord, apply_seed, check_carried, plan_seed
from delta_console.workflows import cmd_plan
from tests.gitrepo import branch_of, commit_file, git, head, init_repo, status

GIT_BIN = shutil.which("git")
FENCE = "```"
NAME = "b1"
# A tag's declaration, built in two parts so this file declares no tag of its own.
DECL = "`@" + "produces: "


# --------------------------------------------------------------------------------------------
# Isolation
# --------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def only_git_on_path(tmp_path_factory, monkeypatch):
    """`PATH` holds `git` alone: a stray `docker`, `claude` or `poetry` call cannot start."""
    bin_dir = tmp_path_factory.mktemp("only-git-bin")
    (bin_dir / "git").symlink_to(GIT_BIN)
    monkeypatch.setenv("PATH", str(bin_dir))


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "scope test")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "scope@test.invalid")


# --------------------------------------------------------------------------------------------
# Contracts and goldens
# --------------------------------------------------------------------------------------------


SECTIONS = [
    ("##", "4"),
    ("###", "4.1"),
    ("###", "4.2"),
    ("###", "4.3"),
    ("###", "4.4"),
    ("###", "4.5"),
    ("##", "5"),
    ("##", "6"),
    ("##", "7"),
    ("###", "7.1"),
    ("###", "7.2"),
    ("##", "8"),
    ("###", "8.1"),
    ("###", "8.2"),
    ("##", "9"),
]


def doc(bodies: dict[str, str] | None = None) -> str:
    """A contract with every section of `SECTIONS`, each body `bodies[id]` or a default."""
    bodies = bodies or {}
    lines = ["# Contract", ""]
    for marks, ident in SECTIONS:
        lines += [f"{marks} {ident}. Title {ident}", "", bodies.get(ident, f"Body of §{ident}."), ""]
    return "\n".join(lines)


def block(lines: list[str], lang: str = "text") -> str:
    return FENCE + lang + "\n" + "".join(f"{line}\n" for line in lines) + FENCE


def golden(covers: str, *, second_line: str = "", carry: str = "") -> str:
    text = "# Golden\n\n**Global sections:** §8.1\n\n" f"1. **M1 - One (Covers Contract {covers}).**\n"
    if second_line:
        text += f"   {second_line}\n"
    text += "   Body of the bullet.\n"
    if carry:
        text += f"   *Carry:* {carry}\n"
    text += "2. **M2 - Two.**\n   Second bullet.\n"
    return text


def edited(ident: str, bodies: dict[str, str] | None = None) -> str:
    bodies = dict(bodies or {})
    bodies[ident] = bodies.get(ident, f"Body of §{ident}.") + "\nEdited."
    return doc(bodies)


# --------------------------------------------------------------------------------------------
# 7, 13: routed_text
# --------------------------------------------------------------------------------------------


def test_07_routed_text_follows_markers_globals_and_the_golden():
    g = golden("§4.2", second_line="(Covers Contract §4.3)")
    base = routed_text(doc(), g)
    assert routed_text(edited("4.2"), g) != base
    assert routed_text(edited("4.3"), g) != base
    assert routed_text(doc(), g + "3. **M3.**\n") != base
    assert routed_text(edited("9"), g) == base
    assert routed_text(edited("8.1"), g) != base  # the global section
    assert routed_text(doc(), g).startswith(g + "\x1e")
    # Without the second-line marker, §4.3 is not covered.
    assert routed_text(edited("4.3"), golden("§4.2")) == routed_text(doc(), golden("§4.2"))


@pytest.mark.parametrize("covers", ["§4.2–§4.4", "§4.2–§6", "§4.2–3", "§4.2-§3"])
def test_07_ranges_cover_the_sections_between(covers):
    g = golden(covers)
    base = routed_text(doc(), g)
    assert routed_text(edited("4.3"), g) != base
    if covers != "§4.2–§4.4":
        assert routed_text(edited("6"), g) == base


def test_07_range_across_parents_keeps_its_two_ends():
    g = golden("§4.2–§7.1")
    base = routed_text(doc(), g)
    assert routed_text(edited("4.2"), g) != base
    assert routed_text(edited("7.1"), g) != base
    for ident in ("4.3", "4.4", "5", "6", "7.2", "9"):
        assert routed_text(edited(ident), g) == base, ident


def test_13_indented_carry_line_routes_its_sections():
    g = golden("§4.2", carry="§7.1 [Group] 1–2; §6 3")
    assert "   *Carry:* §7.1 [Group] 1–2; §6 3\n" in g
    base = routed_text(doc(), g)
    assert routed_text(edited("7.1"), g) != base
    assert routed_text(edited("6"), g) != base
    assert routed_text(edited("5"), g) == base
    plain = golden("§4.2")
    assert routed_text(edited("6"), plain) == routed_text(doc(), plain)


def test_section_span_stops_at_its_level_and_skips_fences():
    text = "## 4. A\n\nintro\n\n### 4.1 B\n\nb\n\n" + FENCE + "\n## 5. fenced\n" + FENCE + "\n\n## 5. C\n\nc\n"
    assert section_span(text, "4.1") == "### 4.1 B\n\nb\n\n" + FENCE + "\n## 5. fenced\n" + FENCE + "\n"
    assert section_span(text, "4").startswith("## 4. A") and "## 5. C" not in section_span(text, "4")
    assert section_span(text, "5") == "## 5. C\n\nc"
    assert section_span(text, "6") is None


# --------------------------------------------------------------------------------------------
# Tags
# --------------------------------------------------------------------------------------------


def test_consumed_tags_reads_each_comment():
    text = doc(
        {
            "8.2": block(
                [
                    "from delta_console.a import x  # A DeltaConsole/a.x",
                    "",
                    "from delta_console.a import z  # A untagged",
                ],
                "python",
            )
        }
    )
    assert consumed_tags(text) == [("A", "DeltaConsole/a.x"), ("A", None)]
    assert consumed_tags(doc()) == []
    bad = doc({"8.2": block(["import json", "from delta_console.a import x"], "python")})
    with pytest.raises(ValueError) as caught:
        consumed_tags(bad)
    assert str(caught.value) == "§8.2 line 1 names no producer: 'import json'"


def test_tag_section_reads_the_declaration_never_the_bare_tag():
    text = doc({"4.1": "`DeltaConsole/a.x` stands bare here.", "4.2": f"{DECL}DeltaConsole/a.x`"})
    assert tag_section(text, "DeltaConsole/a.x") == "4.2"
    assert tag_section(doc({"4.1": "`DeltaConsole/a.x` alone."}), "DeltaConsole/a.x") is None


# --------------------------------------------------------------------------------------------
# A satellite checkout and its seeded build
# --------------------------------------------------------------------------------------------


def a_bodies(**edits: str) -> dict[str, str]:
    bodies = {
        "4.1": "The names `DeltaConsole/a.x` and `DeltaConsole/a.y` stand bare here.",
        "4.2": f"{DECL}DeltaConsole/a.x`\n\nx behaves.",
        "4.3": f"{DECL}DeltaConsole/a.y`\n\ny behaves.",
        "7.2": "The gate, version one.",
        "8.1": block(["delta_console/a.py"]),
    }
    bodies.update(edits)
    return bodies


def consumer(owned: str, line: str) -> str:
    return doc({"8.1": block([owned]), "8.2": block([line], "python")})


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def make_checkout(tmp_path: Path, *, promote: bool = True, a_golden: str | None = None) -> tuple[Path, str]:
    """Contracts A–D committed at `<p>`, then (with `promote`) a commit carrying `Plan-Source: <p>`."""
    source = init_repo(tmp_path / "checkout")
    directives = ".ai/_directives"
    write(source, f"{directives}/A.contract.md", doc(a_bodies()))
    write(source, f"{directives}/A.golden.md", a_golden or golden("§4.2–§4.3"))
    write(
        source,
        f"{directives}/B.contract.md",
        consumer("delta_console/b.py", "from delta_console.a import x  # A DeltaConsole/a.x"),
    )
    write(
        source,
        f"{directives}/C.contract.md",
        consumer("delta_console/c.py", "from delta_console.a import y  # A DeltaConsole/a.y"),
    )
    write(
        source,
        f"{directives}/D.contract.md",
        consumer("delta_console/d.py", "from delta_console.a import z  # A untagged"),
    )
    for stem in "BCD":
        write(source, f"{directives}/{stem}.golden.md", golden("§4.1"))
    for stem in "abcd":
        write(source, f"delta_console/{stem}.py", f"{stem} = 1\n")
    git(source, "add", "-A")
    git(source, "commit", "-m", "the directives")
    planned = head(source)
    if promote:
        git(source, "commit", "--allow-empty", "-m", "promote", "-m", f"Plan-Source: {planned}")
    return source, planned


def edit_a(source: Path, message: str = "edit A", **edits: str) -> str:
    write(source, ".ai/_directives/A.contract.md", doc(a_bodies(**edits)))
    git(source, "add", "-A")
    git(source, "commit", "-m", message)
    return head(source)


def seeded(tmp_path: Path, source: Path, scope: list[str], name: str = NAME) -> Path:
    """A satellite build of `source`, seeded for `scope` from the checkout's `HEAD`."""
    build = init_repo(tmp_path / "fw-root" / "data" / name)
    commit_file(build, ".ai/source_root", f"{source}\n", "record the source")
    apply_seed(build, SeedPlan(source=source, head=head(source), scope=scope, carried=[]))
    return build


# --------------------------------------------------------------------------------------------
# 8, 9, 10, 15, 18: scope_check
# --------------------------------------------------------------------------------------------


def test_08_changed_consumers_and_minimal(tmp_path):
    source, p = make_checkout(tmp_path)
    edit_a(source, **{"4.2": f"{DECL}DeltaConsole/a.x`\n\nx behaves differently."})
    build = seeded(tmp_path, source, ["A", "B", "D"])
    assert plan_base(source, head(source)) == p
    result = scope_check(build, ["A", "B", "D"])
    assert result.plan_source == p
    assert result.seed.source == head(source)
    assert result.changed == ["A"]
    assert result.consumers == ["B", "D"]
    assert result.minimal == ["A", "B", "D"]
    assert result.gates_rerun == []
    a_now = (source / ".ai/_directives/A.contract.md").read_text()
    assert tag_section(a_now, "DeltaConsole/a.x") == "4.2"


def test_08_an_edit_to_ys_section_makes_c_the_consumer(tmp_path):
    source, p = make_checkout(tmp_path)
    edit_a(source, **{"4.3": f"{DECL}DeltaConsole/a.y`\n\ny behaves differently."})
    build = seeded(tmp_path, source, ["A", "C", "D"])
    result = scope_check(build, ["A", "C", "D"])
    assert (result.changed, result.consumers, result.minimal) == (["A"], ["C", "D"], ["A", "C", "D"])


def test_09_gate_edit_alone_reruns_the_gate(tmp_path):
    source, p = make_checkout(tmp_path)
    edit_a(source, **{"7.2": "The gate, version two."})
    build = seeded(tmp_path, source, ["A"])
    result = scope_check(build, ["A"])
    assert result.changed == [] and result.minimal == [] and result.consumers == []
    assert result.gates_rerun == ["A"]


def test_09_no_plan_source_changes_every_stem(tmp_path):
    source, _ = make_checkout(tmp_path, promote=False)
    build = seeded(tmp_path, source, ["A", "B", "C", "D"])
    assert plan_base(source, head(source)) is None
    result = scope_check(build, ["D", "C", "B", "A"])
    assert result.plan_source is None
    assert result.changed == ["A", "B", "C", "D"]
    assert result.consumers == []
    assert result.minimal == ["A", "B", "C", "D"]


def test_10_no_seed_commit_is_not_checked(tmp_path):
    source, _ = make_checkout(tmp_path)
    build = init_repo(tmp_path / "build")
    commit_file(build, ".ai/source_root", f"{source}\n", "record the source")
    assert scope_check(build, ["Anything"]) is None


def test_10_planned_stems_must_be_the_seeded_ones(tmp_path):
    source, _ = make_checkout(tmp_path)
    build = seeded(tmp_path, source, ["A", "B", "D"])
    with pytest.raises(ValueError) as caught:
        scope_check(build, ["A", "B"])
    assert str(caught.value) == (
        "the build was seeded for A, B, D (Seed-Scope) but plan names A, B: plan exactly the seeded "
        "directives"
    )


def test_10_seeded_scope_smaller_than_the_minimal_one(tmp_path):
    source, p = make_checkout(tmp_path)
    edit_a(source, **{"4.2": f"{DECL}DeltaConsole/a.x`\n\nx behaves differently."})
    build = seeded(tmp_path, source, ["A"])
    with pytest.raises(ValueError) as caught:
        scope_check(build, ["A"])
    assert str(caught.value) == (
        f"the seeded scope A is smaller than the minimal scope A,B,D: changed since {p[:12]}: A; "
        "consumers of a changed item: B, D; seed a new build with --scope A,B,D"
    )


def test_10_smaller_scope_without_a_plan_source_names_the_first_promotion(tmp_path):
    source, _ = make_checkout(tmp_path, promote=False)
    build = seeded(tmp_path, source, ["C"])
    with pytest.raises(ValueError) as caught:
        scope_check(build, ["C"])
    assert str(caught.value) == (
        "the seeded scope C is smaller than the minimal scope A,B,C,D: changed since the first "
        "promotion: A, B, C, D; consumers of a changed item: none; seed a new build with --scope "
        "A,B,C,D"
    )


def test_10_seed_without_a_source_record_is_refused(tmp_path):
    source, _ = make_checkout(tmp_path)
    build = init_repo(tmp_path / "build")
    apply_seed(build, SeedPlan(source=source, head=head(source), scope=["A"], carried=[]))
    with pytest.raises(RuntimeError) as caught:
        scope_check(build, ["A"])
    assert str(caught.value) == (
        f"{build} has a seed commit but no .ai/source_root: its checkout is unknown"
    )


def test_15_planned_stems_may_not_exceed_the_seed(tmp_path):
    source, _ = make_checkout(tmp_path)
    edit_a(source, **{"4.2": f"{DECL}DeltaConsole/a.x`\n\nx behaves differently."})
    build = seeded(tmp_path, source, ["A", "B", "D"])
    assert scope_check(build, ["A", "B", "D"]).minimal == ["A", "B", "D"]
    with pytest.raises(ValueError) as caught:
        scope_check(build, ["A", "B", "C", "D"])
    assert str(caught.value) == (
        "the build was seeded for A, B, D (Seed-Scope) but plan names A, B, C, D: plan exactly the "
        "seeded directives"
    )


def test_18_golden_is_read_from_the_working_tree(tmp_path):
    source, p = make_checkout(tmp_path)
    build = seeded(tmp_path, source, ["D"])
    assert scope_check(build, ["D"]).changed == []
    write(source, ".ai/_directives/D.golden.md", golden("§4.1") + "3. **M3 - Three.**\n")
    result = scope_check(build, ["D"])
    assert result.changed == ["D"]
    assert result.minimal == ["D"]


def test_13_carry_line_edit_counts_its_stem_changed(tmp_path):
    a_golden = golden("§4.2–§4.3", carry="§7.1 [Group] 1–2; §6 3")
    source, p = make_checkout(tmp_path, a_golden=a_golden)
    edit_a(source, **{"9": "Body of §9.\nEdited."})
    build = seeded(tmp_path, source, ["A"])
    assert scope_check(build, ["A"]).changed == []
    edit_a(source, **{"6": "Body of §6.\nEdited."})
    with pytest.raises(ValueError) as caught:
        scope_check(build, ["A"])
    assert str(caught.value) == (
        f"the seeded scope A is smaller than the minimal scope A,D: changed since {p[:12]}: A; "
        "consumers of a changed item: D; seed a new build with --scope A,D"
    )
    build2 = seeded(tmp_path, source, ["A", "D"], name="b2")
    result = scope_check(build2, ["A", "D"])
    assert result.changed == ["A"]
    assert result.consumers == ["D"]


# --------------------------------------------------------------------------------------------
# write_scope
# --------------------------------------------------------------------------------------------


def unsorted_result() -> ScopeResult:
    return ScopeResult(
        seed=SeedRecord(commit="c" * 40, source="5" * 40, scope=["D", "A", "B"]),
        plan_source="9" * 40,
        changed=["D", "A"],
        consumers=["B"],
        minimal=["D", "B", "A"],
        gates_rerun=["Z", "A"],
    )


KEYS = ["seed_source", "plan_source", "seed_scope", "changed", "consumers", "minimal", "gates_rerun"]


def test_write_scope_keys_in_order_lists_sorted(tmp_path):
    path = write_scope(tmp_path, unsorted_result())
    assert path == tmp_path / ".ai" / "SCOPE.json"
    text = path.read_text()
    assert text.endswith("}\n")
    record = json.loads(text)
    assert list(record) == KEYS
    assert record == {
        "seed_source": "5" * 40,
        "plan_source": "9" * 40,
        "seed_scope": ["A", "B", "D"],
        "changed": ["A", "D"],
        "consumers": ["B"],
        "minimal": ["A", "B", "D"],
        "gates_rerun": ["A", "Z"],
    }


# --------------------------------------------------------------------------------------------
# 11: cmd_plan's scope step
# --------------------------------------------------------------------------------------------


class PlanFactory:
    """The factory's `plan`: writes a milestone into the build and prints its thread."""

    def __init__(self, target: Path) -> None:
        self.target = target
        self.events: list[str] = []

    def preflight_flag(self, root, key):
        return "--build"

    async def run_script(self, root, key, script_args, on_line):
        self.events.append(key)
        stem = Path(script_args[1]).stem
        milestone = self.target / ".ai" / "milestones" / f"MILESTONE_PLAN_{stem}.md"
        milestone.parent.mkdir(parents=True, exist_ok=True)
        milestone.write_text(f"plan of {stem}\n")
        on_line(f"Thread: thread-{stem}")
        return 0


class ScopeSpy:
    def __init__(self, result=None, error: Exception | None = None):
        self.result = result
        self.error = error
        self.calls: list[tuple] = []

    def __call__(self, project_dir, planned):
        self.calls.append((project_dir, list(planned)))
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture
def plan_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = (tmp_path / "fw-root").resolve()
    target = init_repo(root / "data" / NAME)
    factory = PlanFactory(target)
    monkeypatch.setattr(workflows, "preflight_flag", factory.preflight_flag)
    monkeypatch.setattr(workflows, "run_script", factory.run_script)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    return root, target, factory


def delta_branches(target: Path) -> list[str]:
    return git(target, "branch", "--list", "delta/*", "--format=%(refname:short)").stdout.split()


async def test_11_refusal_leaves_main_untouched(plan_env):
    root, target, factory = plan_env
    spy = ScopeSpy(error=ValueError("the seeded scope A is smaller than the minimal scope A,B"))
    with pytest.raises(ValueError, match="smaller than the minimal scope"):
        await cmd_plan(["d1.md", "d2.md"], NAME, root, scope=spy)
    assert spy.calls == [(root / "data" / NAME, ["d1", "d2"])]
    assert branch_of(target) == "main"
    assert status(target) == ""
    assert delta_branches(target) == []
    assert factory.events == []


async def test_11_the_source_refusal_comes_before_the_scope_check(plan_env, tmp_path, monkeypatch):
    root, target, factory = plan_env
    source = init_repo(tmp_path / "src")
    monkeypatch.setattr(workflows, "planned_source", lambda fw, project_dir, d: (source, ["d1.md"]))
    spy = ScopeSpy(error=ValueError("the seeded scope A is smaller than the minimal scope A,B"))
    with pytest.raises(RuntimeError, match=r"HEAD holds no d1\.md\ncommit it before planning$"):
        await cmd_plan(["d1.md"], NAME, root, scope=spy)
    assert spy.calls == []
    assert branch_of(target) == "main" and delta_branches(target) == []
    assert factory.events == []


async def test_11_result_prints_its_lines_and_commits_scope_json(plan_env, capsys):
    root, target, factory = plan_env
    spy = ScopeSpy(result=unsorted_result())
    assert await cmd_plan(["d1.md", "d2.md"], NAME, root, scope=spy) == 0
    out = capsys.readouterr().out.splitlines()
    scope_line = (
        f"[deltactl plan] scope: seeded for D,A,B at {'5' * 12}; base {'9' * 12}; changed: D, A; "
        "consumers: B; minimal: D, B, A"
    )
    gates_line = "[deltactl plan] gates to run again (§7.2 changed): Z, A"
    assert out[:2] == [scope_line, gates_line]
    assert factory.events == ["plan", "plan"]
    commits = git(target, "log", "--reverse", "--format=%H %s", "main..HEAD").stdout.splitlines()
    first, subject = commits[0].split(" ", 1)
    assert subject == "plan: d1"
    record = json.loads(git(target, "show", f"{first}:.ai/SCOPE.json").stdout)
    assert list(record) == KEYS
    assert record["seed_scope"] == ["A", "B", "D"]
    assert record["gates_rerun"] == ["A", "Z"]
    assert record["minimal"] == ["A", "B", "D"]


async def test_11_no_gates_line_without_gates_to_rerun(plan_env, capsys):
    root, target, factory = plan_env
    result = unsorted_result()
    result.gates_rerun = []
    result.plan_source = None
    result.consumers = []
    assert await cmd_plan(["d1.md"], NAME, root, scope=ScopeSpy(result=result)) == 0
    out = capsys.readouterr().out
    assert (
        f"[deltactl plan] scope: seeded for D,A,B at {'5' * 12}; base none; changed: D, A; "
        "consumers: none; minimal: D, B, A\n"
    ) in out
    assert "gates to run again" not in out


async def test_11_no_seed_writes_no_scope_record(plan_env, capsys):
    root, target, factory = plan_env
    assert await cmd_plan(["d1.md"], NAME, root, scope=ScopeSpy(result=None)) == 0
    assert "[deltactl plan] scope:" not in capsys.readouterr().out
    assert git(target, "ls-files", ".ai/SCOPE.json").stdout == ""
    assert not (target / ".ai" / "SCOPE.json").exists()


# --------------------------------------------------------------------------------------------
# 16: each hook defaults to its real check
# --------------------------------------------------------------------------------------------


def test_16_hook_defaults_are_the_real_checks():
    gate_params = inspect.signature(cmd_gate_run).parameters
    assert gate_params["layout"].default is check_layout
    assert gate_params["carried"].default is check_carried
    assert inspect.signature(cmd_plan).parameters["scope"].default is scope_check


def test_16_gate_run_with_no_hooks_runs_the_carried_check(tmp_path):
    checkout = init_repo(tmp_path / "checkout")
    write(checkout, ".ai/_directives/A.contract.md", doc({"8.1": block(["delta_console/a.py"]), "8.2": block([])}))
    write(checkout, ".ai/_directives/B.contract.md", doc({"8.1": block(["delta_console/b.py"]), "8.2": block([])}))
    write(checkout, "delta_console/a.py", "a = 1\n")
    git(checkout, "add", "-A")
    git(checkout, "commit", "-m", "checkout")
    root = (tmp_path / "fw-root").resolve()
    build = init_repo(root / "data" / NAME)
    apply_seed(build, plan_seed(checkout, ["B"]))
    write(build, "scripts/verify_sd01_a.py", "open('ran.marker', 'w').close()\n")
    (build / "delta_console/a.py").write_text("a = 2\n")
    out = io.StringIO()
    assert cmd_gate_run(root, NAME, out=out, running=lambda: []) == 1
    lines = out.getvalue().splitlines()
    assert any(line.startswith("[deltactl gate] layout: ") for line in lines)
    assert lines[-2:] == [
        "[deltactl gate] carried: delta_console/a.py",
        "[deltactl gate] FAILED carried check: 1 path(s) changed; no gate script run",
    ]
    assert not (build / "ran.marker").exists()


async def test_16_plan_with_no_hook_runs_the_scope_check(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source, _ = make_checkout(tmp_path)
    build = seeded(tmp_path, source, ["A", "B"])
    root = (tmp_path / "fw-root").resolve()
    factory = PlanFactory(build)
    monkeypatch.setattr(workflows, "preflight_flag", factory.preflight_flag)
    monkeypatch.setattr(workflows, "run_script", factory.run_script)
    # (1a) comes before the scope check; this checkout's HEAD holds no A.md, so (1a) is set aside here
    monkeypatch.setattr(workflows, "planned_source", lambda *args: None)
    with pytest.raises(ValueError, match=r"seeded for A, B \(Seed-Scope\) but plan names A"):
        await cmd_plan([str(source / ".ai/_directives/A.md")], NAME, root)
    assert factory.events == []
    assert branch_of(build) == "main"
