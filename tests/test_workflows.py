import subprocess

import pytest

from delta_console import cli, framework, gitflow, workflows
from delta_console.framework import FrameworkUnavailable
from delta_console.session import load_session, save_session
from tests.gitrepo import branch_of, commit_file, git, head, init_repo, log, snapshot, status

NO_THREAD = "no thread recorded for b1 — plan it first or pass --thread"


def refuse(*args, **kwargs):
    raise AssertionError(f"a real boundary was reached: {args}")


@pytest.fixture(autouse=True)
def work(tmp_path, monkeypatch):
    """An empty cwd for the session, no reporter, and no way to a real child process."""
    path = tmp_path / "work"
    path.mkdir()
    monkeypatch.chdir(path)
    monkeypatch.setattr(framework, "_probe", refuse)
    monkeypatch.setattr(framework, "_stream", refuse)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    return path


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "root"
    (path / "data" / "b1").mkdir(parents=True)
    return path.resolve()


def plannable(root):
    """What `plan` requires: `data/b1` its own clean repository on `main`, and the directive."""
    init_repo(root / "data" / "b1")
    (root / "d.md").write_text("directive\n")


def skipped(stem="d"):
    return f"[deltactl plan] carry check skipped for {stem}: no golden sidecar"


def make_containerized(root, name="b1"):
    (root / "data" / name / "docker-compose.yml").write_text("services: {}\n")


class Boundary:
    """Every framework call `workflows` makes, recorded in order."""

    def __init__(self):
        self.events = []
        self.flag = "--build"
        self.lines = []
        self.codes = {}
        self.during = None  # (key, script_args, on_line) -> an exit code, or None for the usual

    def names(self):
        return [event[0] for event in self.events]

    def args_of(self, name):
        found = [event[1:] for event in self.events if event[0] == name]
        assert len(found) == 1, self.events
        return found[0]

    def script_args(self):
        return self.args_of("run_script")[2]


@pytest.fixture
def boundary(monkeypatch):
    spy = Boundary()

    def preflight(root, key):
        spy.events.append(("preflight", root, key))

    def preflight_flag(root, key):
        spy.events.append(("preflight_flag", root, key))
        return spy.flag

    async def run_script(root, key, script_args, on_line):
        spy.events.append(("run_script", root, key, list(script_args)))
        for line in spy.lines:
            on_line(line)
        code = spy.codes.get("run_script", 0)
        if key == "plan" and code == 0:
            # A planner writes into its build: with nothing written there is nothing to commit.
            with (root / "data" / script_args[-1] / "plan.md").open("a") as plan:
                plan.write(f"{script_args[1]}\n")
        if spy.during is not None:
            given = spy.during(key, script_args, on_line)
            code = code if given is None else given
        return code

    def runner(name):
        async def run(target, on_line):
            spy.events.append((name, target))
            return spy.codes.get(name, 0)

        return run

    monkeypatch.setattr(workflows, "preflight", preflight)
    monkeypatch.setattr(workflows, "preflight_flag", preflight_flag)
    monkeypatch.setattr(workflows, "run_script", run_script)
    for name in ("compose_up", "host_install", "venv_install"):
        monkeypatch.setattr(workflows, name, runner(name))
    return spy


# --- init and the target .env ------------------------------------------------------------------


async def test_init_passes_no_runtime_and_seeds_the_env(root, boundary):
    make_containerized(root)
    (root / ".env").write_text("API_KEY=s3cret\nHOST_PROJECT_ROOT=/old-root-a\nOTHER=1\n")

    assert await workflows.cmd_init("b1", root, echo=lambda line: None) == 0

    assert boundary.args_of("run_script") == (root, "init", ["--name", "b1", "--no-runtime"])
    assert boundary.args_of("preflight") == (root, "init")
    assert (root / "data" / "b1" / ".env").read_text() == (
        f"API_KEY=s3cret\nHOST_PROJECT_ROOT={root}/data/b1\nOTHER=1\n"
    )


async def test_a_failed_init_script_short_circuits_before_the_seed(root, boundary):
    make_containerized(root)
    (root / ".env").write_text("API_KEY=s3cret\n")
    boundary.codes["run_script"] = 7
    lines = []

    assert await workflows.cmd_init("b1", root, echo=lines.append) == 7

    assert not (root / "data" / "b1" / ".env").exists()
    assert boundary.names() == ["preflight", "run_script"]
    assert lines == []


@pytest.mark.parametrize("framework_env", ["API_KEY=k", "API_KEY=k\n"])
def test_seed_appends_the_root_line_on_its_own_line(root, framework_env):
    (root / ".env").write_text(framework_env)

    path = workflows.seed_target_env(root, "b1")

    assert path == root / "data" / "b1" / ".env"
    assert path.read_text() == f"API_KEY=k\nHOST_PROJECT_ROOT={root}/data/b1\n"


def test_seed_writes_a_minimal_env_with_no_framework_env(root):
    path = workflows.seed_target_env(root, "b1")

    assert path.read_text() == f"HOST_PROJECT_ROOT={root}/data/b1\n"


def test_seed_rewrites_every_duplicate_root_line(root):
    (root / ".env").write_text("HOST_PROJECT_ROOT=/old-root-a\nK=1\nHOST_PROJECT_ROOT=/old-root-b\n")

    content = workflows.seed_target_env(root, "b1").read_text()

    line = f"HOST_PROJECT_ROOT={root}/data/b1\n"
    assert content == f"{line}K=1\n{line}"


@pytest.mark.parametrize("odd", ["a\\1b", "a\\\\b", "a\\gb"])
def test_seed_writes_a_backslash_path_byte_for_byte(tmp_path, odd):
    root = tmp_path.resolve() / odd
    (root / "data" / "b1").mkdir(parents=True)
    (root / ".env").write_text("HOST_PROJECT_ROOT=/old-root-a\n")

    path = workflows.seed_target_env(root, "b1")

    assert path.read_bytes() == f"HOST_PROJECT_ROOT={root}/data/b1\n".encode()


# --- Host install ------------------------------------------------------------------------------


async def test_init_installs_after_the_seed(root, boundary, monkeypatch):
    make_containerized(root)
    seen = []

    async def host_install(target, on_line):
        seen.append((target, (target / ".env").is_file()))
        return 0

    monkeypatch.setattr(workflows, "host_install", host_install)
    lines = []

    assert await workflows.cmd_init("b1", root, echo=lines.append) == 0

    assert seen == [(root / "data" / "b1", True)]
    assert "venv_install" not in boundary.names()
    assert any(str(root / "data" / "b1" / ".env") in line for line in lines)
    assert lines[-1] == "Next: deltactl plan"


async def test_a_failed_poetry_install_is_reported_and_returned(root, boundary):
    make_containerized(root)
    boundary.codes["host_install"] = 5
    lines = []

    assert await workflows.cmd_init("b1", root, echo=lines.append) == 5

    assert "[FAILED] poetry install exited 5" in lines
    assert any("poetry install" in line and "[FAILED]" not in line for line in lines)
    assert "Next: deltactl plan" not in lines


async def test_a_host_direct_target_gets_a_venv(root, boundary):
    lines = []

    assert await workflows.cmd_init("b1", root, echo=lines.append) == 0

    assert boundary.args_of("venv_install") == (root / "data" / "b1",)
    assert "host_install" not in boundary.names()
    assert lines[-1] == "Next: deltactl plan"


async def test_a_failed_venv_install_is_reported_with_its_remedy(root, boundary):
    boundary.codes["venv_install"] = 4
    lines = []

    assert await workflows.cmd_init("b1", root, echo=lines.append) == 4

    assert "[FAILED] venv install exited 4" in lines
    remedy = "python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'"
    assert any(remedy in line for line in lines)
    assert "Next: deltactl plan" not in lines


# --- Source and template -----------------------------------------------------------------------


def make_source(path, *templates):
    (path / "scaffold").mkdir(parents=True)
    for name in templates:
        (path / "scaffold" / name).mkdir()
    return path.resolve()


async def test_init_forwards_neither_source_nor_template_by_default(root, boundary):
    await workflows.cmd_init("b1", root, echo=lambda line: None)

    assert boundary.script_args() == ["--name", "b1", "--no-runtime"]


async def test_a_relative_source_is_made_absolute_against_the_cwd(root, work, boundary):
    source = make_source(work / "src", "only")
    make_source(root / "src", "decoy")

    await workflows.cmd_init("b1", root, source="src", echo=lambda line: None)

    assert boundary.script_args() == [
        "--name", "b1", "--no-runtime", "--source", str(source), "--template", "only",
    ]  # fmt: skip


async def test_a_named_template_of_the_source_is_forwarded(root, tmp_path, boundary):
    source = make_source(tmp_path / "src", "a", "z")

    await workflows.cmd_init("b1", root, source=str(source), template="z", echo=lambda line: None)

    assert boundary.script_args()[-4:] == ["--source", str(source), "--template", "z"]


async def test_a_template_with_no_source_is_forwarded_unchecked(root, boundary, monkeypatch):
    monkeypatch.setattr(workflows, "source_template", refuse)

    await workflows.cmd_init("b1", root, template="t", echo=lambda line: None)

    assert boundary.script_args() == ["--name", "b1", "--no-runtime", "--template", "t"]


async def refused(root, boundary, source, template=None):
    with pytest.raises(ValueError) as error:
        await workflows.cmd_init("b1", root, source=str(source), template=template)
    assert boundary.events == []
    return str(error.value)


async def test_a_source_with_no_template_is_refused(root, tmp_path, boundary):
    source = make_source(tmp_path / "src")

    assert await refused(root, boundary, source) == (
        f"{source} holds 0 templates under scaffold/ (none): name one with --template"
    )


async def test_a_source_with_two_templates_is_refused(root, tmp_path, boundary):
    source = make_source(tmp_path / "src", "b", "a")

    assert await refused(root, boundary, source) == (
        f"{source} holds 2 templates under scaffold/ (a, b): name one with --template"
    )


async def test_a_template_the_source_does_not_hold_is_refused(root, tmp_path, boundary):
    source = make_source(tmp_path / "src", "a")

    assert await refused(root, boundary, source, "nope") == (
        f"{source}/scaffold/nope does not exist: init.py would make a bare project "
        f"(templates in {source}/scaffold: a)"
    )


async def test_a_template_that_is_a_plain_file_is_refused(root, tmp_path, boundary):
    source = make_source(tmp_path / "src", "a")
    (source / "scaffold" / "file").write_text("x")

    message = await refused(root, boundary, source, "file")

    assert f"{source}/scaffold/file does not exist" in message
    assert f"(templates in {source}/scaffold: a)" in message


@pytest.mark.parametrize("form", ["itself", "symlink"])
async def test_the_framework_root_is_no_source(root, tmp_path, boundary, form):
    make_source(root, "a")
    source = root
    if form == "symlink":
        source = tmp_path / "link-to-root"
        source.symlink_to(root, target_is_directory=True)

    assert await refused(root, boundary, source) == (
        f"{root} is the framework root: a framework build takes no --source; omit it"
    )


# --- plan --------------------------------------------------------------------------------------


async def test_plan_echoes_every_line_and_records_the_last_thread(root, boundary):
    plannable(root)
    boundary.lines = ["planning", "Thread: first-id", "Thread: 1f0c-last-id", "done"]
    lines = []

    assert await workflows.cmd_plan(["d.md"], "b1", root, echo=lines.append) == 0

    assert lines == [
        skipped(),
        *boundary.lines,
        f"Milestones: {root}/data/b1/.ai/milestones",
        "Next: deltactl run --build b1",
    ]
    assert load_session() == {"project": "b1", "directive": "d.md", "thread": "1f0c-last-id"}


async def test_only_a_line_that_begins_with_thread_counts(root, boundary):
    plannable(root)
    boundary.lines = ["  Thread: x", "the Thread: y"]

    await workflows.cmd_plan(["d.md"], "b1", root, echo=lambda line: None)

    assert load_session()["thread"] is None


async def test_plan_returns_the_script_code(root, boundary):
    plannable(root)
    boundary.codes["run_script"] = 6

    assert await workflows.cmd_plan(["d.md"], "b1", root, echo=lambda line: None) == 6


@pytest.mark.parametrize("flag", ["--build", "--project"])
@pytest.mark.parametrize("command", ["plan", "run"])
async def test_the_probed_flag_names_the_build(root, boundary, monkeypatch, command, flag):
    # The real `preflight_flag` over a counted probe: one probe for each command.
    probes = []

    def probe(at, key):
        probes.append(key)
        return at / "script.py", f"usage: x\n\noptions:\n  {flag} NAME  the build\n"

    monkeypatch.setattr(framework, "_probe", probe)
    monkeypatch.setattr(workflows, "preflight_flag", framework.preflight_flag)

    if command == "plan":
        plannable(root)
        await workflows.cmd_plan(["d.md"], "b1", root, echo=lambda line: None)
        assert boundary.script_args() == ["--directive", "d.md", flag, "b1"]
        assert probes == ["plan"]
    else:
        await workflows.cmd_run("b1", "t1", root, echo=lambda line: None)
        assert boundary.script_args() == ["--thread", "t1", flag, "b1"]
        assert probes == ["foreman"]


# --- run ---------------------------------------------------------------------------------------


async def test_run_probes_then_brings_up_then_runs_the_foreman(root, boundary):
    make_containerized(root)

    assert await workflows.cmd_run("b1", "t1", root) == 0

    assert boundary.names() == ["preflight_flag", "compose_up", "run_script"]
    assert boundary.args_of("preflight_flag") == (root, "foreman")
    assert boundary.args_of("compose_up") == (root / "data" / "b1",)
    assert boundary.args_of("run_script")[:2] == (root, "foreman")


async def test_a_failed_bring_up_returns_its_code_without_the_foreman(root, boundary):
    make_containerized(root)
    boundary.codes["compose_up"] = 17

    assert await workflows.cmd_run("b1", "t1", root) == 17

    assert boundary.names() == ["preflight_flag", "compose_up"]


async def test_run_on_a_host_direct_target_starts_no_container(root, boundary):
    lines = []

    assert await workflows.cmd_run("b1", "t1", root, echo=lines.append) == 0

    assert boundary.names() == ["preflight_flag", "run_script"]
    assert lines == [
        f"{root}/data/b1 has no docker-compose.yml: a host-direct build, no container to start"
    ]


async def test_run_with_an_empty_session_raises(root, boundary):
    with pytest.raises(ValueError):
        await workflows.cmd_run("b1", None, root)

    assert boundary.events == []


@pytest.mark.parametrize(("given", "used"), [(None, "from-session"), ("from-arg", "from-arg")])
async def test_the_session_lends_its_thread_and_the_argument_beats_it(root, boundary, given, used):
    save_session({"project": "b1", "thread": "from-session", "directive": None})

    await workflows.cmd_run("b1", given, root, echo=lambda line: None)

    assert boundary.script_args() == ["--thread", used, "--build", "b1"]


@pytest.mark.parametrize(
    "session",
    [{"project": "other", "thread": "someone-elses"}, {"thread": "someone-elses"}],
)
async def test_another_builds_thread_is_never_used(root, boundary, session):
    make_containerized(root)
    save_session(session)

    with pytest.raises(ValueError) as error:
        await workflows.cmd_run("b1", None, root)

    assert str(error.value) == NO_THREAD
    assert boundary.events == []


def test_the_no_thread_message_through_main(root, boundary, capsys):
    assert cli.main(["run", "--build", "b1", "--framework-root", str(root)]) == 2

    assert capsys.readouterr().err == f"error: {NO_THREAD}\n"
    assert boundary.events == []


@pytest.mark.parametrize(
    "routing",
    [
        {},
        {"phase1_model": "m-one"},
        {"phase1_model_map": "/maps/map.json"},
        {"phase1_model": "m-one", "phase1_model_map": "/maps/map.json"},
        {"model": "m-run"},
        {"effort": "high"},
        {"phase1_effort": "low"},
        {"effort": "high", "phase1_effort": "medium"},
    ],
)
async def test_routing_flags_are_forwarded_only_when_set(root, boundary, routing):
    await workflows.cmd_run("b1", "t1", root, echo=lambda line: None, **routing)

    expected = ["--thread", "t1", "--build", "b1"]
    for key, value in routing.items():
        expected += [f"--{key.replace('_', '-')}", value]
    assert boundary.script_args() == expected


async def test_an_unavailable_framework_stops_run_before_any_bring_up(
    root, boundary, monkeypatch
):
    make_containerized(root)

    def unavailable(at, key):
        raise FrameworkUnavailable("gone")

    monkeypatch.setattr(workflows, "preflight_flag", unavailable)

    with pytest.raises(FrameworkUnavailable):
        await workflows.cmd_run("b1", "t1", root)

    assert boundary.events == []


# --- The next-step report ----------------------------------------------------------------------


def reporter(monkeypatch):
    calls = []

    def report(at, project):
        calls.append((at, project))
        return ["report one", "report two"]

    monkeypatch.setattr(workflows, "NEXT_REPORT", report)
    return calls


@pytest.mark.parametrize(("code", "reported"), [(0, True), (1, False)])
async def test_plan_ends_with_the_report_in_place_of_the_next_command(
    root, boundary, monkeypatch, capsys, code, reported
):
    plannable(root)
    calls = reporter(monkeypatch)
    boundary.codes["run_script"] = code
    boundary.lines = ["planning"]

    assert await workflows.cmd_plan(["d.md"], "b1", root) == code

    ending = f"Milestones: {root}/data/b1/.ai/milestones\nreport one\nreport two\n"
    assert capsys.readouterr().out == f"{skipped()}\nplanning\n" + (ending if reported else "")
    assert calls == ([(root, "b1")] if reported else [])


@pytest.mark.parametrize(("code", "reported"), [(0, True), (2, True), (1, False)])
async def test_run_reports_after_exit_0_and_2_only(
    root, boundary, monkeypatch, capsys, code, reported
):
    make_containerized(root)
    calls = reporter(monkeypatch)
    boundary.codes["run_script"] = code

    assert await workflows.cmd_run("b1", "t1", root) == code

    assert capsys.readouterr().out == ("report one\nreport two\n" if reported else "")
    assert calls == ([(root, "b1")] if reported else [])


@pytest.mark.parametrize("code", [0, 1, 2])
async def test_run_with_no_reporter_prints_no_report(root, boundary, capsys, code):
    make_containerized(root)
    boundary.codes["run_script"] = code

    await workflows.cmd_run("b1", "t1", root)

    assert capsys.readouterr().out == ""


# --- The default build and thread ---------------------------------------------------------------


async def test_workflows_9_the_session_lends_the_build_and_its_thread(root, boundary):
    with pytest.raises(ValueError) as error:
        await workflows.cmd_run(None, None, root)
    assert str(error.value) == "no project"
    assert boundary.events == []

    save_session({"project": "b1", "thread": "from-session", "directive": None})
    await workflows.cmd_run("", "", root, echo=lambda line: None)

    assert boundary.script_args() == ["--thread", "from-session", "--build", "b1"]


async def test_g14_run_takes_its_build_from_the_session(root, boundary):
    save_session({"project": "b1", "thread": "t-session", "directive": None})

    await workflows.cmd_run(None, None, root, echo=lambda line: None)

    assert boundary.script_args() == ["--thread", "t-session", "--build", "b1"]


async def test_g14_run_with_no_build_and_no_session_raises(root, boundary):
    with pytest.raises(ValueError, match="no project"):
        await workflows.cmd_run(None, "t1", root)

    assert boundary.events == []


async def test_g14_a_given_build_and_thread_beat_the_session(root, boundary):
    save_session({"project": "other", "thread": "t-other", "directive": None})

    await workflows.cmd_run("b1", "t-given", root, echo=lambda line: None)

    assert boundary.script_args() == ["--thread", "t-given", "--build", "b1"]


# --- init's scaffold commit ----------------------------------------------------------------------


async def test_scaffold_6_init_on_a_target_with_no_git_makes_no_commit(root, boundary):
    init_repo(root)
    before = log(root)

    assert await workflows.cmd_init("b1", root, echo=lambda line: None) == 0

    assert log(root) == before


@pytest.mark.parametrize(
    ("containerized", "install"), [(True, "host_install"), (False, "venv_install")]
)
async def test_scaffold_7_a_failed_install_still_leaves_the_commit(
    root, boundary, containerized, install
):
    target = init_repo(root / "data" / "b1", branch="master", commit=False)
    (target / "app.py").write_text("app\n")
    if containerized:
        make_containerized(root)
    boundary.codes[install] = 9

    assert await workflows.cmd_init("b1", root, echo=lambda line: None) == 9

    assert branch_of(target) == "main"
    assert git(target, "log", "--format=%s").stdout == "chore: initial project scaffold\n"
    assert status(target) == ""


async def test_a_failed_scaffold_commit_runs_no_install(root, boundary):
    target = init_repo(root / "data" / "b1", commit=False)
    (target / ".git" / "index.lock").touch()

    with pytest.raises(RuntimeError, match="git add . failed"):
        await workflows.cmd_init("b1", root, echo=lambda line: None)

    assert boundary.names() == ["preflight", "run_script"]


# --- plan on its delta branch --------------------------------------------------------------------


@pytest.fixture
def build(root):
    """`data/b1`, its own repository on a clean `main`."""
    return init_repo(root / "data" / "b1")


def quiet(line):
    pass


def write(path, text="text\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def scripts(boundary, key):
    """The argv of each run of the factory script `key`."""
    return [event[3] for event in boundary.events if event[0] == "run_script" and event[2] == key]


def subjects(build):
    """The subjects of `HEAD`'s history, newest first."""
    return git(build, "log", "--format=%s").stdout.splitlines()


def message(build, at="HEAD"):
    return git(build, "log", "-1", "--format=%B", at).stdout.rstrip("\n")


def untouched(build, before):
    """On `main`, clean, at the commit it had and with no delta branch."""
    assert (branch_of(build), status(build), log(build)) == ("main", "", before)
    assert git(build, "branch", "--list", "delta/*").stdout == ""


async def plan(root, *directives, echo=quiet):
    return await workflows.cmd_plan(list(directives), "b1", root, echo=echo)


@pytest.mark.parametrize("state", ["dirty", "branch"])
async def test_g4_plan_refuses_before_any_branch_is_cut(root, build, boundary, state):
    write(root / "d.md")
    if state == "dirty":
        write(build / "new")
    else:
        git(build, "checkout", "-b", "feature")
    before = snapshot(build)

    with pytest.raises(RuntimeError):
        await plan(root, "d.md")

    assert snapshot(build) == before
    assert git(build, "branch", "--list", "delta/*").stdout == ""
    assert scripts(boundary, "plan") == []


async def test_g5_two_directives_share_one_branch_and_commit_each(root, build, boundary):
    write(root / "one.md")
    write(root / "sub" / "two.md")

    assert await plan(root, "one.md", "sub/two.md") == 0

    assert git(build, "branch", "--list", "delta/*", "--format=%(refname:short)").stdout == (
        f"{branch_of(build)}\n"
    )
    assert branch_of(build).startswith("delta/") and branch_of(build).endswith("-b1")
    assert subjects(build) == ["plan: two", "plan: one", "edit README.md"]
    assert scripts(boundary, "plan") == [
        ["--directive", "one.md", "--build", "b1"],
        ["--directive", "sub/two.md", "--build", "b1"],
    ]


async def test_g6_a_failed_preflight_leaves_main(root, build, boundary, monkeypatch):
    write(root / "d.md")
    before = log(build)

    def broken(at, key):
        raise RuntimeError("broken factory")

    monkeypatch.setattr(workflows, "preflight_flag", broken)

    with pytest.raises(RuntimeError, match="broken factory"):
        await plan(root, "d.md")

    untouched(build, before)


async def test_case_9_an_unavailable_framework_cuts_no_branch(root, build, boundary, monkeypatch):
    write(root / "d.md")
    before = log(build)

    def unavailable(at, key):
        raise FrameworkUnavailable("gone")

    monkeypatch.setattr(workflows, "preflight_flag", unavailable)

    with pytest.raises(FrameworkUnavailable):
        await plan(root, "d.md")

    untouched(build, before)


async def test_g7_a_failed_plan_script_stops_the_batch(root, build, boundary):
    write(root / "one.md")
    write(root / "two.md")

    def fail(key, script_args, on_line):
        write(build / "half-a-plan")
        return 7

    boundary.during = fail

    assert await plan(root, "one.md", "two.md") == 7

    assert subjects(build) == ["edit README.md"]
    assert len(scripts(boundary, "plan")) == 1


async def test_g8_a_failing_plan_commit_names_gits_stderr(root, build, boundary):
    write(root / "d.md")
    script = "#!/bin/sh\necho hook-said-no >&2\nexit 1\n"
    hook = write(build / ".git" / "hooks" / "pre-commit", script)
    hook.chmod(0o755)

    with pytest.raises(RuntimeError, match="hook-said-no"):
        await plan(root, "d.md")


def failing_git(monkeypatch, verb, stdout="", stderr=""):
    """git as the plan step runs it, with `verb` failing."""

    def fake(project_dir, args):
        if args[0] == verb:
            return subprocess.CompletedProcess(args, 1, stdout, stderr)
        return gitflow._git(project_dir, args)

    monkeypatch.setattr(workflows, "_git", fake)


@pytest.mark.parametrize(("verb", "step"), [("add", "add -A"), ("commit", "commit")])
async def test_g16_a_failed_plan_step_is_named_with_the_build(
    root, build, boundary, monkeypatch, verb, step
):
    write(root / "d.md")
    failing_git(monkeypatch, verb, stderr="fatal: refused\n")

    with pytest.raises(RuntimeError) as error:
        await plan(root, "d.md")

    assert str(error.value) == f"git {step} failed in {build}: fatal: refused"


async def test_case_10_nothing_to_commit_on_stdout_reaches_the_error(root, build, boundary):
    write(root / "d.md")

    def revert(key, script_args, on_line):
        (build / "plan.md").unlink()

    boundary.during = revert

    with pytest.raises(RuntimeError, match="nothing to commit"):
        await plan(root, "d.md")


async def test_case_10_a_blank_stderr_gives_way_to_stdout(root, build, boundary, monkeypatch):
    write(root / "d.md")
    failing_git(monkeypatch, "commit", stdout="nothing to commit\n", stderr="  \n")

    with pytest.raises(RuntimeError, match="nothing to commit"):
        await plan(root, "d.md")


# --- The thread each plan commit records ---------------------------------------------------------


def threads(*ids):
    def speak(key, script_args, on_line):
        for one in ids:
            on_line(f"Thread: {one}")

    return speak


@pytest.mark.parametrize(
    "session",
    [None, {"project": "other", "thread": "t-other"}, {"project": "b1", "thread": "t-stale"}],
)
async def test_g18a_run_takes_the_builds_own_thread(
    root, build, boundary, tmp_path, monkeypatch, session
):
    write(root / "d.md")
    boundary.during = threads("t-first", "t-b1")

    await plan(root, "d.md")

    assert message(build) == "plan: d\n\nPlan-Thread: t-b1"
    assert status(build) == ""
    commit_file(build, "notes", "n", "plan: hand edit")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    if session is not None:
        save_session(session)
    boundary.during = None

    for given, used in ((None, "t-b1"), ("t-given", "t-given")):
        boundary.events.clear()
        await workflows.cmd_run("b1", given, root, echo=quiet)
        assert boundary.script_args() == ["--thread", used, "--build", "b1"]


async def test_g18b_a_plan_of_two_leaves_the_seconds_thread(root, build, boundary):
    write(root / "one.md")
    write(root / "two.md")

    def speak(key, script_args, on_line):
        on_line(f"Thread: t-{script_args[1]}")

    boundary.during = speak

    await plan(root, "one.md", "two.md")

    assert gitflow.planned_thread(build) == "t-two.md"
    assert load_session() == {"project": "b1", "directive": "two.md", "thread": "t-two.md"}


def test_g18c_a_build_with_no_git_has_no_thread(root):
    init_repo(root)
    git(root, "commit", "--allow-empty", "-m", "plan: d", "-m", "Plan-Thread: t-root")

    assert gitflow.planned_thread(root / "data" / "b1") is None


def test_g18d_a_repository_with_no_trailer_has_no_thread(build):
    assert gitflow.planned_thread(build) is None


# --- The source a plan records -------------------------------------------------------------------


def add_directive(source, name, golden=True):
    """The directive's files, uncommitted, under `source/.ai/_directives`."""
    folder = source / ".ai" / "_directives"
    write(folder / f"{name}.md", f"{name}\n")
    write(folder / f"{name}.contract.md")
    if golden:
        write(folder / f"{name}.golden.md")
    return folder / f"{name}.md"


def commit_all(repo):
    git(repo, "add", ".")
    git(repo, "commit", "-m", "directives")
    return head(repo)


@pytest.fixture
def satellite(tmp_path, build):
    """A satellite repository that `data/b1` records as its source."""
    path = init_repo(tmp_path.resolve() / "satellite")
    commit_file(build, ".ai/source_root", f"{path}\n")
    return path


@pytest.fixture
def factory(root, build):
    """A framework root that is its own repository and ignores its builds."""
    init_repo(root, commit=False)
    commit_file(root, ".gitignore", "data/\n")
    return root


def trailer(build, at="HEAD"):
    found = git(build, "log", "-1", "--format=%(trailers:key=Source-Commit,valueonly)", at)
    return found.stdout.strip()


async def test_case_13_a_satellite_plan_records_its_head(root, build, satellite, boundary):
    one = str(add_directive(satellite, "one", golden=False))
    two = str(add_directive(satellite, "two", golden=False))
    sha = commit_all(satellite)
    write(satellite / "elsewhere")

    await plan(root, one, two)

    assert subjects(build)[:2] == ["plan: two", "plan: one"]
    assert (trailer(build, "HEAD~1"), trailer(build)) == (sha, sha)
    assert [args[1] for args in scripts(boundary, "plan")] == [one, two]


@pytest.mark.parametrize("case", ["outside-satellite", "root-no-repo", "outside-root"])
async def test_case_14_a_directive_with_no_source_commits_with_no_trailer(
    root, build, boundary, tmp_path, case
):
    if case == "outside-satellite":
        satellite = init_repo(tmp_path / "satellite")
        commit_file(build, ".ai/source_root", f"{satellite}\n")
        directive = str(write(tmp_path / "out" / "d.md"))
    elif case == "root-no-repo":
        write(root / "d.md")
        directive = "d.md"
    else:
        init_repo(root, commit=False)
        commit_file(root, ".gitignore", "data/\n")
        directive = str(write(tmp_path / "out" / "d.md"))

    assert await plan(root, directive) == 0

    assert message(build) == "plan: d"


async def test_case_15_a_relative_directive_is_located_against_the_root(
    factory, build, work, boundary
):
    commit_file(factory, "d.md", "d\n")
    write(work / "d.md", "decoy\n")

    await plan(factory, "d.md")

    assert trailer(build) == head(factory)


def modified_front(satellite, folder):
    write(folder / "two.md", "changed\n")


def staged_contract(satellite, folder):
    write(folder / "two.contract.md", "changed\n")
    git(satellite, "add", ".")


def untracked_golden(satellite, folder):
    write(folder / "two.golden.md")


def deleted_golden(satellite, folder):
    write(folder / "two.golden.md")
    commit_all(satellite)
    (folder / "two.golden.md").unlink()


@pytest.mark.parametrize(
    ("spoil", "named"),
    [
        (modified_front, "two.md"),
        (staged_contract, "two.contract.md"),
        (untracked_golden, "two.golden.md"),
        (deleted_golden, "two.golden.md"),
    ],
)
async def test_case_16_an_uncommitted_source_file_refuses_before_the_branch(
    root, build, satellite, boundary, spoil, named
):
    one = str(add_directive(satellite, "one"))
    two = add_directive(satellite, "two", golden=False)
    commit_all(satellite)
    spoil(satellite, two.parent)
    before = log(build)

    with pytest.raises(RuntimeError) as error:
        await plan(root, one, str(two))

    assert named in str(error.value)
    assert str(error.value).endswith("commit it before planning")
    assert scripts(boundary, "plan") == []
    untouched(build, before)


async def test_case_16_a_front_door_in_a_submodule_is_not_held(
    root, build, satellite, boundary, tmp_path
):
    sub = init_repo(tmp_path / "sub")
    commit_file(sub, "two.md", "two\n")
    git(satellite, "-c", "protocol.file.allow=always", "submodule", "add", str(sub), "sm")
    one = str(add_directive(satellite, "one"))
    commit_all(satellite)
    before = log(build)

    with pytest.raises(RuntimeError) as error:
        await plan(root, one, str(satellite / "sm" / "two.md"))

    assert "HEAD holds no sm/two.md" in str(error.value)
    assert str(error.value).endswith("commit it before planning")
    assert scripts(boundary, "plan") == []
    untouched(build, before)


async def test_case_16_a_source_that_is_no_repository_holds_no_commit(
    root, build, boundary, tmp_path, monkeypatch
):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.resolve()))
    source = tmp_path.resolve() / "plain"
    two = str(add_directive(source, "two"))
    commit_file(build, ".ai/source_root", f"{source}\n")
    outside = str(write(tmp_path / "out" / "one.md"))
    before = log(build)

    with pytest.raises(RuntimeError) as error:
        await plan(root, outside, two)

    assert "git found no commit there" in str(error.value)
    assert str(error.value).endswith("commit it before planning")
    assert scripts(boundary, "plan") == []
    untouched(build, before)


async def test_case_16_a_golden_that_exists_nowhere_is_planned(root, build, satellite, boundary):
    one = str(add_directive(satellite, "one"))
    two = str(add_directive(satellite, "two", golden=False))
    sha = commit_all(satellite)

    assert await plan(root, one, two) == 0

    assert trailer(build) == sha


@pytest.mark.parametrize("move", ["commit", "edit"])
async def test_case_17_a_source_that_moves_during_a_plan_is_not_recorded(
    root, build, satellite, boundary, move
):
    one = str(add_directive(satellite, "one", golden=False))
    two = str(add_directive(satellite, "two", golden=False))
    before = commit_all(satellite)
    after = []

    def meddle(key, script_args, on_line):
        if script_args[1] != one:
            return
        if move == "commit":
            after.append(commit_file(satellite, "later", "l")[:7])
        else:
            write(satellite / ".ai" / "_directives" / "one.contract.md", "edited\n")
            after.append("uncommitted changes")

    boundary.during = meddle
    lines = []

    assert await plan(root, one, two, echo=lines.append) == 0

    assert (
        f"{satellite} changed during the plan of one ({before[:7]} -> {after[0]}): "
        "no Source-Commit recorded"
    ) in lines
    assert trailer(build, "HEAD~1") == ""
    assert trailer(build) == head(satellite)


async def test_case_18_a_factory_plan_records_the_roots_head(factory, build, boundary):
    commit_file(factory, "d.md", "d\n")
    write(factory / "elsewhere")

    await plan(factory, "d.md")

    assert message(build) == f"plan: d\n\nSource-Commit: {head(factory)}"


@pytest.mark.parametrize(
    ("directive", "named"), [("d.md", "d.contract.md"), ("ignored/d.md", "ignored/d.md")]
)
async def test_case_19_a_factory_source_not_in_head_is_refused(
    factory, build, boundary, directive, named
):
    commit_file(factory, "d.md", "d\n")
    commit_file(factory, "d.contract.md", "c\n")
    commit_file(factory, ".gitignore", "data/\nignored/\n")
    if directive == "d.md":
        write(factory / "d.contract.md", "changed\n")
    else:
        write(factory / "ignored" / "d.md")
    before = log(build)

    with pytest.raises(RuntimeError) as error:
        await plan(factory, directive)

    assert named in str(error.value)
    assert scripts(boundary, "plan") == []
    untouched(build, before)


# --- The carry check -----------------------------------------------------------------------------


def with_golden(root, *stems):
    for stem in stems:
        write(root / f"{stem}.md")
        write(root / f"{stem}.golden.md")


async def test_case_20_every_carry_check_runs_before_the_branch(root, build, boundary):
    with_golden(root, "one", "two")
    seen = []

    def watch(key, script_args, on_line):
        seen.append((key, script_args, branch_of(build) == "main"))
        if key == "check_carry":
            on_line(f"checked {script_args[1]}")

    boundary.during = watch
    lines = []

    await plan(root, "one.md", "two.md", echo=lines.append)

    assert seen[:2] == [
        ("check_carry", ["--directive", "one.md"], True),
        ("check_carry", ["--directive", "two.md"], True),
    ]
    assert [key for key, _, _ in seen[2:]] == ["plan", "plan"]
    assert lines[:2] == ["checked one.md", "checked two.md"]


async def test_case_21_a_failed_carry_check_plans_nothing(root, build, boundary):
    with_golden(root, "one", "two")
    before = log(build)
    boundary.during = lambda key, script_args, on_line: int(script_args[1] == "two.md")
    lines = []

    assert await plan(root, "one.md", "two.md", echo=lines.append) == 1

    assert lines == [
        "[deltactl plan] carry check failed for two (exit 1): no branch made, no planner run"
    ]
    assert scripts(boundary, "plan") == []
    untouched(build, before)


async def test_case_22_a_directive_with_no_golden_runs_no_check(root, build, boundary):
    write(root / "one.md")
    with_golden(root, "two")
    lines = []

    assert await plan(root, "one.md", "two.md", echo=lines.append) == 0

    assert scripts(boundary, "check_carry") == [["--directive", "two.md"]]
    assert skipped("one") in lines
    assert skipped("two") not in lines
    assert subjects(build)[:2] == ["plan: two", "plan: one"]


# --- Locating a satellite's directive ------------------------------------------------------------


@pytest.mark.parametrize("spelling", ["SD_01_Web", ".ai/_directives/SD_01_Web.md"])
@pytest.mark.parametrize("second", ["bare", "absolute"])
async def test_case_27_a_satellites_directive_is_never_the_roots(
    root, build, satellite, boundary, work, spelling, second
):
    front = add_directive(satellite, "SD_01_Web")
    other = add_directive(satellite, "SD_02_Api")
    sha = commit_all(satellite)
    write(root / spelling, "decoy\n")
    write(work / spelling, "decoy\n")
    lines = []

    await plan(
        root, spelling, "SD_02_Api" if second == "bare" else str(other), echo=lines.append
    )

    for key in ("check_carry", "plan"):
        assert scripts(boundary, key)[0][:2] == ["--directive", str(front)]
    assert not [line for line in lines if "carry check skipped" in line]
    assert subjects(build)[1] == "plan: SD_01_Web"
    assert trailer(build, "HEAD~1") == sha


@pytest.mark.parametrize(
    ("given", "resolved"),
    [
        ("SD_09_None", ".ai/_directives/SD_09_None.md"),
        ("SD_09_None.md", "SD_09_None.md"),
        ("docs/x.md", "docs/x.md"),
        (".ai/_directives", ".ai/_directives"),
        ("{satellite}/gone.md", "gone.md"),
    ],
)
async def test_case_28_a_missing_satellite_directive_is_refused(
    root, build, satellite, boundary, given, resolved
):
    one = str(add_directive(satellite, "one"))
    commit_all(satellite)
    before = log(build)

    with pytest.raises(FileNotFoundError) as error:
        await plan(root, one, given.format(satellite=satellite))

    assert str(error.value) == (
        f"no directive file {satellite}/{resolved}: nothing planned (a relative --directive "
        f"resolves against the satellite {satellite}, and a bare name against its "
        ".ai/_directives/)"
    )
    assert scripts(boundary, "check_carry") == []
    assert scripts(boundary, "plan") == []
    untouched(build, before)
