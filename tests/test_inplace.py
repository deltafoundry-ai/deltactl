"""`promote framework` (§4.5): the plan, the carry, the wire in the root and the one commit.

Every test runs on a real git framework repository under `tmp_path`, holding a `.env` of its own and a
closed build in its `data/`. Promote's `run` is replaced for every command but `git`, and its
`poll_container_up` always: no test reaches Docker, Poetry or a suite.
"""

import ast
from pathlib import Path

import pytest

from delta_console import inplace, promote_build
from delta_console.inplace import (
    LOCKFILES,
    framework_steps,
    plan_framework_promotion,
    promote_framework,
    write_license,
)
from delta_console.satellite import apply_release, plan_release
from tests.gitrepo import git, head, snapshot, status
from tests.test_satellite import Link, World, init_dir, merged, put

CORE = "modules/core"
ORCH = "modules/orchestrator"


# ---- the wire's fake ----------------------------------------------------------------------------


class Wire:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Path]] = []
        self.fail_on: str | None = None
        self.lockfiles = True

    def run(self, cmd, *, timeout, cwd=None, env=None, shell=False):
        line = " ".join(cmd)
        self.calls.append((line, Path(cwd)))
        if self.fail_on is not None and self.fail_on in line:
            raise RuntimeError(f"`{line}` exited 1: boom")
        if self.lockfiles:
            if line.startswith("poetry install"):
                (Path(cwd) / "poetry.lock").write_text("root lock\n")
            if "cd /app/modules/core && poetry install" in line:
                (Path(cwd) / CORE / "poetry.lock").write_text("core lock\n")
        return "OK"


@pytest.fixture(autouse=True)
def wire(monkeypatch):
    fake = Wire()
    real = promote_build.run

    def run(cmd, **kwargs):
        if cmd[0] == "git":
            return real(cmd, **kwargs)
        return fake.run(cmd, **kwargs)

    monkeypatch.setattr(promote_build, "run", run)
    monkeypatch.setattr(promote_build, "poll_container_up", lambda root, timeout=0: True)
    return fake


# ---- the world ----------------------------------------------------------------------------------


def _rule(paths: str, *, owner: str, publish: str) -> str:
    action = 'promote = "drop"\nsource = "build"' if owner == "build" else 'promote = "carry"\nsource = "parent"'
    return f'[[rule]]\npaths = {paths}\n{action}\npublish = {publish}\nreason = "r"\n\n'


REPO_PUBLISHED = _rule('["README.md", ".gitignore", "hard-assets.toml"]', owner="repo", publish="true")
REPO_PRIVATE = _rule('[".ai/**", "docs/**"]', owner="repo", publish="false")
BUILD_OWNED = _rule(
    '["pyproject.toml", "poetry.lock", "docker-compose.yml", "modules/**", "scripts/**"]',
    owner="build",
    publish="true",
)


def fw_manifest(*, header: str = "", first: str = "") -> str:
    return f'[satellite]\nthreshold = "v1"\n{header}\n{first}{REPO_PUBLISHED}{REPO_PRIVATE}{BUILD_OWNED}'


MANIFEST = fw_manifest()

ROOT_FILES = {
    ".gitignore": "data/\n.env\n.venv/\n",
    "README.md": "root readme\n",
    ".ai/_directives/Alpha.md": "alpha as planned\n",
    "pyproject.toml": '[tool.poetry]\nname = "old"\n',
    "docker-compose.yml": "name: old\n",
    f"{CORE}/pyproject.toml": '[tool.poetry]\nname = "core-old"\n',
    f"{CORE}/src/app/x.py": "X = 'old'\n",
    f"{CORE}/src/app/repo_only.py": "GONE = 1\n",
    f"{ORCH}/pyproject.toml": '[tool.poetry]\nname = "orchestrator"\n',
    f"{ORCH}/src/app/y.py": "Y = 1\n",
}


def compose_text(build_dir: Path) -> str:
    return (
        "name: b1\nservices:\n  delta:\n    volumes:\n"
        f"      - {build_dir}:/app\n      - {build_dir}/data:/app/data\n"
        "      - /var/run/docker.sock:/var/run/docker.sock\n"
    )


BUILD_PYPROJECT = '[tool.poetry]\nname = "b1"\npackages = [{include = "app", from = "src"}]\n'


def build_files(build_dir: Path, *, delta: bool = False) -> dict:
    package = "delta" if delta else "app"
    return {
        ".gitignore": "poetry.lock\n__pycache__/\n",
        "README.md": "build readme\n",
        ".ai/_directives/Alpha.md": "alpha as the build holds it\n",
        ".ai/RETROSPECTIVE.md": "retro\n",
        ".ai/milestones/MILESTONE_1.md": "one\n",
        ".ai/foreman_state.json": "{}\n",
        ".claude/run.jsonl": "{}\n",
        "pyproject.toml": BUILD_PYPROJECT.replace('"app"', f'"{package}"'),
        "docker-compose.yml": compose_text(build_dir),
        f"{CORE}/pyproject.toml": '[tool.poetry]\nname = "core"\n',
        f"{CORE}/src/{package}/x.py": f"from {package}.orchestrator import y\n\nX = 'new'\n",
        f"{CORE}/src/{package}/new.py": "NEW = 1\n",
        f"{ORCH}/pyproject.toml": '[tool.poetry]\nname = "orchestrator"\n',
        f"{ORCH}/src/{package}/y.py": "Y = 1\n",
    }


def fw_world(
    tmp_path: Path,
    *,
    manifest: str = MANIFEST,
    root_extra: dict | None = None,
    build_extra: dict | None = None,
    delta: bool = False,
    plans: tuple = ("Alpha",),
    close: bool = True,
) -> World:
    w = World()
    w.build = "b1"
    w.root = init_dir(tmp_path / "fw")
    w.build_dir = w.root / "data" / w.build
    tree = merged(ROOT_FILES, root_extra)
    tree["hard-assets.toml"] = manifest
    put(w.root, tree)
    git(w.root, "add", "-A")
    git(w.root, "commit", "-m", "initial")
    w.base = head(w.root)
    (w.root / ".env").write_bytes(b"HOST_PROJECT_ROOT=the-roots-own\n")
    init_dir(w.build_dir)
    put(w.build_dir, merged(build_files(w.build_dir, delta=delta), build_extra))
    git(w.build_dir, "add", "-A")
    git(w.build_dir, "commit", "-m", "build")
    for stem in plans:
        git(w.build_dir, "commit", "--allow-empty", "-m", f"plan: {stem}", "-m", f"Source-Commit: {w.base}")
    if close:
        git(w.root, "commit", "--allow-empty", "-m", "close b1", "-m", "Close-Packet: b1")
    w.close = head(w.root)
    w.build_head = head(w.build_dir)
    return w


def go(w: World, plan=None, **kw):
    return promote_framework(w.root, w.build, plan, **kw)


def passed(result):
    assert result.success, result.errors
    return result


def failure(result, step: str) -> str:
    assert result.status_of(step) == "FAIL", [(s.name, s.status, s.detail) for s in result.steps]
    return next(s.detail for s in result.steps if s.name == step)


def committed(w: World) -> dict[str, str]:
    """`path -> status` of the tip commit against its parent."""
    out = git(w.root, "diff-tree", "--no-commit-id", "--name-status", "--no-renames", "-r", "-z", "HEAD").stdout
    fields = [f for f in out.split("\0") if f]
    return dict(zip(fields[1::2], fields[0::2]))


def message(w: World) -> str:
    return git(w.root, "log", "-1", "--format=%B").stdout.rstrip("\n") + "\n"


def tracked(w: World) -> list[str]:
    return git(w.root, "ls-files").stdout.splitlines()


def parent_of_head(w: World) -> str:
    return git(w.root, "rev-parse", "HEAD^").stdout.strip()


def untracked(w: World) -> list[str]:
    return git(w.root, "status", "--porcelain", "--untracked-files=all").stdout.splitlines()


def gate_report(result: str, extra: str = "") -> str:
    return f"# Gate\n\n**Overall Result:** {result}\n{extra}"


# ---- 20: the lifecycle --------------------------------------------------------------------------


def test_20_the_promotion_carries_wires_and_commits_once(tmp_path, wire):
    w = fw_world(tmp_path, build_extra={".ai/reports/GATE_Alpha_OPERATOR_PASS.md": gate_report("PASS")})
    put(w.root, {"docs/local.md": "mine\n"})
    result = passed(go(w))

    assert [s.name for s in result.steps] == [
        "carve:write",
        "carve:verify_namespace",
        "wire:host_poetry_install",
        "wire:docker_rebuild",
        "wire:container_poetry_core",
        "wire:container_poetry_orchestrator",
        "wire:verify_host_import",
        "wire:verify_container_import",
        "seal:commit",
    ]
    assert wire.calls and {cwd for _, cwd in wire.calls} == {w.root}
    assert parent_of_head(w) == w.close
    changes = committed(w)
    assert changes[f"{CORE}/src/app/x.py"] == "M"
    assert changes[f"{CORE}/src/app/new.py"] == "A"
    assert changes[f"{CORE}/src/app/repo_only.py"] == "D"
    assert changes["poetry.lock"] == "A" and changes[f"{CORE}/poetry.lock"] == "A"
    assert f"{ORCH}/src/app/y.py" not in changes
    assert (w.root / "README.md").read_text() == "root readme\n"
    assert (w.root / ".ai/_directives/Alpha.md").read_text() == "alpha as planned\n"
    assert (w.root / ".gitignore").read_text() == ROOT_FILES[".gitignore"]
    for left_out in (".ai/RETROSPECTIVE.md", ".ai/milestones", ".ai/foreman_state.json", ".claude"):
        assert not (w.root / left_out).exists()
    assert (w.root / ".env").read_bytes() == b"HOST_PROJECT_ROOT=the-roots-own\n"
    assert (w.root / "pyproject.toml").read_text() == BUILD_PYPROJECT.replace('name = "b1"', 'name = "fw"')
    assert (w.root / "docker-compose.yml").read_text() == (
        'name: "fw"\nservices:\n  delta:\n    volumes:\n'
        f"      - {w.root}:/app\n      - {w.root}/data:/app/data\n"
        "      - /var/run/docker.sock:/var/run/docker.sock\n"
    )
    assert untracked(w) == ["?? docs/local.md"]
    assert promote_build.verify_namespace(w.root, tracked(w)) == []
    text = message(w)
    assert f"Close packet: {w.close}." in text
    assert "Gates: GATE_Alpha_OPERATOR_PASS.md PASS." in text
    # added: new.py and both lockfiles; replaced: pyproject, compose, core pyproject, x.py
    assert "Carried: 3 added, 4 replaced, 1 deleted, 2 unchanged." in text
    assert text.endswith(f"Plan-Source: {w.base}\nPromoted-Build: b1\n")


def test_20_a_tracked_env_of_the_build_is_never_planned_or_staged(tmp_path):
    w = fw_world(tmp_path)
    (w.build_dir / ".env").write_text("BUILD=1\n")
    git(w.build_dir, "add", "-f", ".env")
    git(w.build_dir, "commit", "-m", "track env")
    plan = plan_framework_promotion(w.root, w.build)
    named = [f.path for f in (*plan.added, *plan.replaced)] + [*plan.deleted, *plan.unchanged]
    assert ".env" not in named
    passed(go(w, plan))
    assert (w.root / ".env").read_bytes() == b"HOST_PROJECT_ROOT=the-roots-own\n"
    assert ".env" not in tracked(w)


def test_20_a_tracked_env_of_the_root_is_never_deleted(tmp_path):
    w = fw_world(tmp_path, manifest=fw_manifest(first=_rule('[".env"]', owner="build", publish="false")))
    git(w.root, "add", "-f", ".env")
    git(w.root, "commit", "-m", "the root tracks its env")
    git(w.root, "commit", "--allow-empty", "-m", "close again", "-m", "Close-Packet: b1")
    plan = plan_framework_promotion(w.root, w.build)
    assert ".env" not in plan.deleted
    passed(go(w, plan))
    assert (w.root / ".env").read_bytes() == b"HOST_PROJECT_ROOT=the-roots-own\n"
    assert ".env" in tracked(w)


def test_20_a_moved_file_counts_as_one_added_and_one_deleted(tmp_path, wire):
    wire.lockfiles = False
    body = "MOVED = 'the same bytes, long enough for git to call it a rename'\n" * 4
    w = fw_world(
        tmp_path,
        root_extra={f"{CORE}/src/app/moved_from.py": body},
        build_extra={f"{CORE}/src/app/moved_to.py": body},
    )
    plan = plan_framework_promotion(w.root, w.build)
    passed(go(w, plan))
    assert f"Carried: {plan.summary()}." in message(w)
    changes = committed(w)
    assert changes[f"{CORE}/src/app/moved_from.py"] == "D"
    assert changes[f"{CORE}/src/app/moved_to.py"] == "A"


def test_a_build_link_is_carried_as_a_link(tmp_path):
    w = fw_world(tmp_path, build_extra={"scripts/alias.py": Link("../modules/core/src/app/x.py")})
    passed(go(w))
    assert (w.root / "scripts/alias.py").is_symlink()
    assert (w.root / "scripts/alias.py").readlink().as_posix() == "../modules/core/src/app/x.py"


def test_a_dry_run_plans_every_step_and_writes_nothing(tmp_path, wire):
    w = fw_world(tmp_path)
    before = (head(w.root), snapshot(w.root), (w.root / "pyproject.toml").read_text())
    result = go(w, dry_run=True)
    assert {s.status for s in result.steps} == {"PLANNED"} and len(result.steps) == 9
    assert (head(w.root), snapshot(w.root), (w.root / "pyproject.toml").read_text()) == before
    assert wire.calls == []


# ---- 21, 22: the namespace ----------------------------------------------------------------------


def test_21_a_delta_build_lands_at_src_app_with_its_imports_renamed(tmp_path):
    script = "from delta.core import x\nfrom pathlib import Path\n\nP = Path('modules') / 'delta'\n"
    w = fw_world(tmp_path, delta=True, build_extra={"scripts/run.py": script})
    passed(go(w))
    assert (w.root / f"{CORE}/src/app/x.py").read_text() == "from app.orchestrator import y\n\nX = 'new'\n"
    assert (w.root / "scripts/run.py").read_text() == script.replace("delta.core", "app.core").replace(
        "'delta'", "'app'"
    )
    assert '{include = "app"' in (w.root / "pyproject.toml").read_text()
    assert not [path for path in tracked(w) if "src/delta" in path]


def test_22_a_surviving_delta_import_in_an_app_native_build_fails_the_sweep(tmp_path, wire):
    w = fw_world(tmp_path, build_extra={f"{CORE}/src/app/new.py": "from delta.core import x\n"})
    result = go(w)
    detail = failure(result, "carve:verify_namespace")
    assert f"{CORE}/src/app/new.py:1: import from the delta package (delta.core)" in detail
    assert head(w.root) == w.close
    assert wire.calls == []


def test_the_sweep_reads_the_trees_own_files_never_an_ignored_one(tmp_path):
    w = fw_world(tmp_path)
    put(w.root, {f"{CORE}/.venv/lib.py": "import delta\n"})
    passed(go(w))


def test_the_sweep_names_the_first_eight_findings(tmp_path):
    body = "".join(f"import delta.m{n}\n" for n in range(10))
    w = fw_world(tmp_path, build_extra={f"{CORE}/src/app/new.py": body})
    detail = failure(go(w), "carve:verify_namespace")
    assert "(delta.m7)" in detail and "(delta.m8)" not in detail
    assert "(and 2 more)" in detail


# ---- 23: a failed step, the resume and a foreign staged path ------------------------------------


def test_23_a_failed_wire_commits_nothing_and_a_resume_with_no_plan_commits_once(tmp_path, wire):
    w = fw_world(tmp_path, build_extra={".ai/reports/GATE_Alpha_OPERATOR_PASS.md": gate_report("PASS")})
    wire.fail_on = "compose up"
    result = go(w)
    assert "boom" in failure(result, "wire:docker_rebuild")
    assert result.status_of("seal:commit") == "SKIP"
    assert head(w.root) == w.close

    wire.fail_on = None
    passed(go(w, resume_from="wire"))
    assert parent_of_head(w) == w.close
    text = message(w)
    assert f"Build: b1, HEAD {w.build_head}." in text
    assert f"Planned from: Alpha {w.base}." in text
    assert f"Close packet: {w.close}." in text
    assert "Gates: GATE_Alpha_OPERATOR_PASS.md PASS." in text
    assert "Threshold: v1." in text
    assert text.endswith(f"Plan-Source: {w.base}\nPromoted-Build: b1\n")
    assert committed(w)[f"{CORE}/src/app/repo_only.py"] == "D"


@pytest.mark.parametrize("selector", ["carve", "carve:write"])
def test_23_a_window_reaching_carve_write_with_no_plan_fails_naming_the_plan(tmp_path, selector):
    w = fw_world(tmp_path)
    result = go(w, resume_from=selector)
    assert "carve:write needs the plan" in failure(result, "carve:write")
    assert head(w.root) == w.close and status(w.root) == ""


def test_23_framework_steps_with_no_plan_refuses_to_write(tmp_path):
    steps = framework_steps(tmp_path, "b1", None)
    with pytest.raises(ValueError, match="needs the plan"):
        steps[0].run()


def _stopped_before_the_seal(tmp_path) -> World:
    w = fw_world(tmp_path)
    passed(go(w, stop_after="wire:verify_container_import"))
    assert head(w.root) == w.close
    return w


def _stage(w: World, *paths: str) -> None:
    for path in paths:
        put(w.root, {path: "foreign\n"})
        git(w.root, "add", path)


def test_23_a_path_staged_by_hand_is_named_and_never_committed(tmp_path):
    w = _stopped_before_the_seal(tmp_path)
    _stage(w, "docs/foreign.txt")
    detail = failure(go(w, resume_from="seal:commit"), "seal:commit")
    assert "docs/foreign.txt" in detail
    assert head(w.root) == w.close


def test_23_several_foreign_paths_are_named_sorted(tmp_path):
    w = _stopped_before_the_seal(tmp_path)
    _stage(w, "docs/zz.txt")
    _stage(w, "docs/aa.txt")
    detail = failure(go(w, resume_from="seal:commit"), "seal:commit")
    assert "docs/aa.txt, docs/zz.txt" in detail
    assert head(w.root) == w.close


def test_23_a_hand_rename_cannot_hide_the_path_it_removed(tmp_path):
    w = _stopped_before_the_seal(tmp_path)
    git(w.root, "mv", ".ai/_directives/Alpha.md", "modules/moved.md")
    detail = failure(go(w, resume_from="seal:commit"), "seal:commit")
    assert ".ai/_directives/Alpha.md" in detail
    assert head(w.root) == w.close


def test_23_a_resume_over_a_carry_already_staged_commits_it(tmp_path):
    w = _stopped_before_the_seal(tmp_path)
    git(w.root, "add", "-A", "modules")
    passed(go(w, resume_from="seal:commit"))
    assert committed(w)[f"{CORE}/src/app/repo_only.py"] == "D"
    assert status(w.root) == ""


# ---- 24, 69: the refusals -----------------------------------------------------------------------


def refused(w: World, wire: Wire, text: str) -> str:
    before = (head(w.root), status(w.root))
    with pytest.raises((ValueError, FileNotFoundError)) as caught:
        go(w)
    assert text in str(caught.value)
    assert (head(w.root), status(w.root)) == before
    assert wire.calls == []
    return str(caught.value)


def test_24_a_satellite_build_is_refused(tmp_path, wire):
    w = fw_world(tmp_path)
    put(w.build_dir, {".ai/source_root": str(w.root)})
    refused(w, wire, "is a satellite build")


def test_24_a_modified_tracked_file_is_refused(tmp_path, wire):
    w = fw_world(tmp_path)
    (w.root / "README.md").write_text("edited\n")
    refused(w, wire, "is not clean")


def test_24_another_branch_is_refused(tmp_path, wire):
    w = fw_world(tmp_path)
    git(w.root, "checkout", "-b", "feature")
    refused(w, wire, "not its working branch main")


def test_24_no_close_packet_is_refused(tmp_path, wire):
    w = fw_world(tmp_path, close=False)
    refused(w, wire, "no Close-Packet: b1 commit")


def test_24_an_unclassified_build_path_is_refused(tmp_path, wire):
    w = fw_world(tmp_path, build_extra={"stray.txt": "x\n"})
    refused(w, wire, "stray.txt (build)")


def test_24_a_build_with_no_compose_file_is_refused(tmp_path, wire):
    w = fw_world(tmp_path, build_extra={"docker-compose.yml": None})
    refused(w, wire, "source is missing docker-compose.yml")


def test_24_a_hand_edit_recording_a_commit_the_root_does_not_hold_is_refused(tmp_path, wire):
    w = fw_world(tmp_path)
    missing = "1" * 40
    git(w.build_dir, "commit", "--allow-empty", "-m", "plan: edit the rows", "-m", f"Source-Commit: {missing}")
    refused(
        w,
        wire,
        f"the plan commit {head(w.build_dir)[:12]} records Source-Commit: {missing}, "
        f"which is not an ancestor of {w.root}'s HEAD",
    )


def test_a_missing_build_is_refused_first(tmp_path, wire):
    w = fw_world(tmp_path)
    w.build = "ghost"
    refused(w, wire, f"no build ghost under {w.root}/data/")


@pytest.mark.parametrize(
    "manifest, text",
    [(None, "no hard-assets.toml"), (BUILD_OWNED, "no [satellite] table")],
)
def test_a_root_without_a_satellite_manifest_is_refused(tmp_path, wire, manifest, text):
    w = fw_world(tmp_path)
    if manifest is None:
        (w.root / "hard-assets.toml").unlink()
    else:
        (w.root / "hard-assets.toml").write_text(manifest)
    refused(w, wire, text)


def test_69_the_first_refusals_come_in_their_order(tmp_path, wire):
    root = tmp_path / "fw"
    build_dir = root / "data" / "b1"
    put(build_dir, {".ai/source_root": "/elsewhere-root-x"})
    with pytest.raises(ValueError, match="is a satellite build"):
        promote_framework(root, "b1", None)
    (build_dir / ".ai" / "source_root").unlink()
    with pytest.raises(ValueError, match="not a git repository"):
        promote_framework(root, "b1", None)
    assert wire.calls == []


# ---- 30: the plan source ------------------------------------------------------------------------


def test_30_the_release_publishes_an_amended_directive_as_planned(tmp_path):
    w = fw_world(tmp_path)
    passed(go(w))
    assert git(w.root, "log", "-1", "--format=%(trailers:key=Plan-Source,valueonly)").stdout.strip() == w.base
    plan_rule = _rule('[".ai/_directives/**"]', owner="repo", publish='"plan"')
    put(
        w.root,
        {"hard-assets.toml": fw_manifest(first=plan_rule), ".ai/_directives/Alpha.md": "alpha amended\n"},
    )
    git(w.root, "commit", "-am", "amend")
    apply_release(plan_release(w.root, "v1"))
    assert git(w.root, "show", "release:.ai/_directives/Alpha.md").stdout == "alpha as planned\n"


# ---- 43, 44, 48 ---------------------------------------------------------------------------------


def test_43_an_untracked_repository_owned_file_the_build_tracks_stays_untracked(tmp_path):
    w = fw_world(tmp_path, build_extra={"docs/notes.md": "the build's notes\n"})
    put(w.root, {"docs/notes.md": "the root's notes\n"})
    plan = plan_framework_promotion(w.root, w.build)
    assert "docs/notes.md" in plan.untracked
    passed(go(w, plan))
    assert "docs/notes.md" not in committed(w)
    assert untracked(w) == ["?? docs/notes.md"]
    assert (w.root / "docs/notes.md").read_text() == "the root's notes\n"


def test_44b_a_plan_made_beforehand_is_the_plan_that_runs(tmp_path, monkeypatch):
    w = fw_world(tmp_path)
    plan = plan_framework_promotion(w.root, w.build)

    def never(*args):
        raise AssertionError("planned again")

    monkeypatch.setattr(inplace, "plan_framework_promotion", never)
    passed(go(w, plan))
    assert parent_of_head(w) == w.close


def test_48_the_manifests_name_reaches_the_pyproject_and_the_compose_file(tmp_path):
    w = fw_world(tmp_path, manifest=fw_manifest(header='name = "directive-loop"'))
    passed(go(w))
    assert 'name = "directive-loop"\n' in (w.root / "pyproject.toml").read_text()
    compose = (w.root / "docker-compose.yml").read_text().splitlines()
    assert compose[0] == 'name: "directive-loop"'
    assert compose[4] == f"      - {w.root}:/app"


# ---- 76: the gates ------------------------------------------------------------------------------


def test_76_the_gates_are_the_builds_operator_passes(tmp_path):
    w = fw_world(
        tmp_path,
        root_extra={".ai/reports/GATE_Alpha_b1.md": gate_report("PASS")},
        build_extra={
            ".ai/reports/GATE_SD03a_OPERATOR_PASS.md": gate_report(
                "FAIL", "**Accepted by the Operator:** fixed at promotion\n"
            ),
            ".ai/reports/GATE_SD01_OPERATOR_PASS.md": gate_report("PASS"),
            ".ai/reports/GATE_SD02_NOTES.md": gate_report("FAIL"),
        },
    )
    assert list(plan_framework_promotion(w.root, w.build).gates) == [
        ("GATE_SD01_OPERATOR_PASS.md", "PASS"),
        ("GATE_SD03a_OPERATOR_PASS.md", "FAIL (accepted by the Operator: fixed at promotion)"),
    ]


# ---- 78: the licence ----------------------------------------------------------------------------

PROJECT = '[project]\nname = "b1"\nversion = "0.2.0"\n\n[tool.poetry]\npackages = []\n'
LICENSED = fw_manifest(header='license = "Apache-2.0"')


def test_78a_the_licence_is_inserted_into_the_root_pyproject_alone(tmp_path):
    w = fw_world(tmp_path, manifest=LICENSED, build_extra={"pyproject.toml": PROJECT})
    passed(go(w))
    assert (w.root / "pyproject.toml").read_text() == (
        '[project]\nlicense = "Apache-2.0"\nname = "fw"\nversion = "0.2.0"\n\n[tool.poetry]\npackages = []\n'
    )
    for module in (CORE, ORCH):
        assert "license" not in (w.root / module / "pyproject.toml").read_text()


def test_78b_a_licence_line_is_replaced_in_place(tmp_path):
    body = PROJECT.replace('version = "0.2.0"\n', 'version = "0.2.0"\nlicense = "MIT"\n')
    w = fw_world(tmp_path, manifest=LICENSED, build_extra={"pyproject.toml": body})
    passed(go(w))
    assert (w.root / "pyproject.toml").read_text() == body.replace('"MIT"', '"Apache-2.0"').replace(
        'name = "b1"', 'name = "fw"'
    )


def test_78c_with_no_key_only_the_name_is_rewritten(tmp_path):
    w = fw_world(tmp_path, build_extra={"pyproject.toml": PROJECT})
    passed(go(w))
    assert (w.root / "pyproject.toml").read_text() == PROJECT.replace('name = "b1"', 'name = "fw"')


def test_78d_a_file_with_no_project_table_refuses_the_plan(tmp_path):
    w = fw_world(tmp_path, manifest=LICENSED)
    before = (head(w.root), status(w.root))
    with pytest.raises(ValueError, match=r"has no \[project\] table"):
        plan_framework_promotion(w.root, w.build)
    assert (head(w.root), status(w.root)) == before


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            '[tool.a]\nlicense = "keep"\n[project]\nname = "n"\n[tool.b]\nlicense = "keep"\n',
            '[tool.a]\nlicense = "keep"\n[project]\nlicense = "X"\nname = "n"\n[tool.b]\nlicense = "keep"\n',
        ),
        ("[project]", '[project]\nlicense = "X"'),
    ],
)
def test_write_license_touches_the_project_table_alone(text, expected):
    assert write_license(text, "X") == expected


# ---- the module ---------------------------------------------------------------------------------


def test_the_lockfiles_are_the_roots_then_one_per_module():
    assert LOCKFILES == ("poetry.lock", *(f"modules/{m}/poetry.lock" for m in promote_build.MODULES))


def test_the_module_imports_no_rich():
    tree = ast.parse(Path(inplace.__file__).read_text(encoding="utf-8"))
    imported = [alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names]
    imported += [node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    assert imported and not [name for name in imported if name.split(".")[0] == "rich"]
