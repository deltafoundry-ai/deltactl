"""§7.1 [Workflows] 1-8, 10-13: the init / plan / run handlers, every boundary stubbed."""

import pytest

from delta_console import cli, workflows
from delta_console.framework import FrameworkUnavailable
from delta_console.session import load_session, update_session
from tests.gitrepo import init_repo


class Boundary:
    """One spy for every boundary the handlers call; `events` holds them in call order."""

    def __init__(self, tmp_path):
        self.events = []
        self.script_args = {}
        self.script_code = {}
        self.script_lines = {}
        self.compose_code = 0
        self.host_install_code = 0
        self.venv_install_code = 0
        self.flag = "--build"
        self.env_at_install = None

    def calls(self, kind):
        return [event for event in self.events if event[0] == kind]

    def kinds(self):
        return [event[0] for event in self.events]


@pytest.fixture
def boundary(monkeypatch, tmp_path):
    spy = Boundary(tmp_path)

    def preflight(root, key):
        spy.events.append(("preflight", root, key))
        return root / "script.py"

    def preflight_flag(root, key):
        spy.events.append(("preflight_flag", root, key))
        return spy.flag

    async def run_script(root, key, args, on_line):
        spy.events.append(("script", key, list(args)))
        spy.script_args[key] = list(args)
        if key == "plan":
            # A real plan writes milestone files: a plan: commit has something to record.
            target = root / "data" / args[-1]
            if target.is_dir():
                (target / f"planned-{len(spy.calls('script'))}.txt").write_text("x")
        for line in spy.script_lines.get(key, []):
            on_line(line)
        return spy.script_code.get(key, 0)

    async def compose_up(target_dir, on_line):
        spy.events.append(("compose_up", target_dir))
        return spy.compose_code

    async def host_install(target_dir, on_line):
        spy.events.append(("host_install", target_dir))
        spy.env_at_install = (target_dir / ".env").is_file()
        return spy.host_install_code

    async def venv_install(target_dir, on_line):
        spy.events.append(("venv_install", target_dir))
        spy.env_at_install = (target_dir / ".env").is_file()
        return spy.venv_install_code

    monkeypatch.setattr(workflows, "preflight", preflight)
    monkeypatch.setattr(workflows, "preflight_flag", preflight_flag)
    monkeypatch.setattr(workflows, "run_script", run_script)
    monkeypatch.setattr(workflows, "compose_up", compose_up)
    monkeypatch.setattr(workflows, "host_install", host_install)
    monkeypatch.setattr(workflows, "venv_install", venv_install)
    monkeypatch.setattr(workflows, "NEXT_REPORT", None)
    monkeypatch.chdir(tmp_path)
    return spy


def make_root(tmp_path, name="b1", compose=True, env=None):
    root = (tmp_path / "fw").resolve()
    target = root / "data" / name
    target.mkdir(parents=True)
    if compose:
        (target / "docker-compose.yml").write_text("services: {}\n")
    if env is not None:
        (root / ".env").write_bytes(env)
    return root


def make_git_root(tmp_path, name="b1"):
    """A framework root (no `.git` of its own) holding a git target `data/<name>` on a clean main."""
    root = (tmp_path / "fw").resolve()
    init_repo(root / "data" / name)
    return root


def make_source(tmp_path, *templates, files=()):
    source = (tmp_path / "src").resolve()
    (source / "scaffold").mkdir(parents=True)
    for template in templates:
        (source / "scaffold" / template).mkdir()
    for file in files:
        (source / "scaffold" / file).write_text("x")
    return source


# ---- 1 ----------------------------------------------------------------------------------------


async def test_1_init_passes_no_runtime_and_seeds_the_env_on_exit_0(boundary, tmp_path):
    root = make_root(tmp_path, env=b"API_KEY=s3cret\nHOST_PROJECT_ROOT=/inherited-root-x\nOTHER=1\n")
    code = await workflows.cmd_init("b1", root)
    assert code == 0
    assert boundary.script_args["init"] == ["--name", "b1", "--no-runtime"]
    env = (root / "data" / "b1" / ".env").read_text()
    assert env == f"API_KEY=s3cret\nHOST_PROJECT_ROOT={root}/data/b1\nOTHER=1\n"
    assert "/inherited-root-x" not in env


async def test_1_a_non_zero_factory_exit_short_circuits_before_the_seed(boundary, tmp_path):
    root = make_root(tmp_path, env=b"A=1\n")
    boundary.script_code["init"] = 5
    assert await workflows.cmd_init("b1", root) == 5
    assert not (root / "data" / "b1" / ".env").exists()
    assert boundary.kinds() == ["preflight", "script"]


async def test_1_every_duplicate_host_project_root_is_replaced(boundary, tmp_path):
    root = make_root(tmp_path, env=b"HOST_PROJECT_ROOT=/one-x\nK=v\nHOST_PROJECT_ROOT=/two-x\n")
    await workflows.cmd_init("b1", root)
    env = (root / "data" / "b1" / ".env").read_text()
    assert env.count(f"HOST_PROJECT_ROOT={root}/data/b1\n") == 2
    assert "/one-x" not in env and "/two-x" not in env and "K=v" in env


# ---- 2 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "original, expected_tail",
    [(b"A=1\n", "A=1\n"), (b"A=1", "A=1\n"), (b"", "")],
)
def test_2_seed_appends_the_root_on_its_own_line(tmp_path, original, expected_tail):
    root = make_root(tmp_path, env=original)
    path = workflows.seed_target_env(root, "b1")
    assert path == root / "data" / "b1" / ".env"
    assert path.read_text() == f"{expected_tail}HOST_PROJECT_ROOT={root}/data/b1\n"


def test_2_seed_writes_a_minimal_env_when_the_framework_env_is_absent(tmp_path):
    root = make_root(tmp_path)
    assert not (root / ".env").exists()
    path = workflows.seed_target_env(root, "b1")
    assert path.read_text() == f"HOST_PROJECT_ROOT={root}/data/b1\n"


@pytest.mark.parametrize("fragment", [r"\1", r"\\", r"\g<0>", r"\g"])
@pytest.mark.parametrize("present", [True, False])
def test_2_a_backslash_in_the_root_is_written_byte_for_byte(tmp_path, fragment, present):
    root = (tmp_path / f"r{fragment}x").resolve()
    (root / "data" / "b1").mkdir(parents=True)
    (root / ".env").write_text("K=v\nHOST_PROJECT_ROOT=/old-root-q\n" if present else "K=v\n")
    path = workflows.seed_target_env(root, "b1")
    assert f"HOST_PROJECT_ROOT={root}/data/b1\n" in path.read_text()
    assert "K=v\n" in path.read_text()


def test_2_seed_keeps_crlf_endings_and_comments(tmp_path):
    root = make_root(tmp_path, env=b"# HOST_PROJECT_ROOT=/commented-x\r\nHOST_PROJECT_ROOT=/old-x\r\nK=v\r\n")
    path = workflows.seed_target_env(root, "b1")
    assert path.read_bytes() == (
        f"# HOST_PROJECT_ROOT=/commented-x\r\nHOST_PROJECT_ROOT={root}/data/b1\r\nK=v\r\n".encode()
    )


# ---- 3 ----------------------------------------------------------------------------------------


async def test_3_plan_captures_a_thread_line_into_the_session(boundary, tmp_path):
    boundary.script_lines["plan"] = ["planning...", "Thread: 1234-abcd", "done"]
    root = make_git_root(tmp_path)
    code = await workflows.cmd_plan(["d.md"], "b1", root)
    assert code == 0
    session = load_session()
    assert session["thread"] == "1234-abcd"
    assert session["project"] == "b1" and session["directive"] == "d.md"


async def test_3_only_a_line_beginning_with_thread_counts(boundary, tmp_path):
    boundary.script_lines["plan"] = ["  Thread: x", "the Thread: y", "thread: z"]
    await workflows.cmd_plan(["d.md"], "b1", make_git_root(tmp_path))
    assert load_session()["thread"] is None


async def test_3_a_later_thread_line_replaces_an_earlier_one(boundary, tmp_path):
    boundary.script_lines["plan"] = ["Thread: first", "Thread: second"]
    await workflows.cmd_plan(["d.md"], "b1", make_git_root(tmp_path))
    assert load_session()["thread"] == "second"


async def test_3_plan_streams_the_script_lines_to_stdout(boundary, tmp_path, capsys):
    boundary.script_lines["plan"] = ["hello from plan"]
    await workflows.cmd_plan(["d.md"], "b1", make_git_root(tmp_path))
    assert "hello from plan" in capsys.readouterr().out


# ---- 4 ----------------------------------------------------------------------------------------


async def test_4_run_orders_preflight_then_compose_up_then_foreman(boundary, tmp_path):
    root = make_root(tmp_path)
    code = await workflows.cmd_run("b1", "t-1", root)
    assert code == 0
    assert boundary.kinds() == ["preflight_flag", "compose_up", "script"]
    assert boundary.calls("compose_up")[0][1] == root / "data" / "b1"
    assert boundary.calls("preflight_flag")[0][2] == "foreman"


async def test_4_a_failed_compose_up_returns_its_code_without_the_foreman(boundary, tmp_path):
    root = make_root(tmp_path)
    boundary.compose_code = 17
    assert await workflows.cmd_run("b1", "t-1", root) == 17
    assert boundary.calls("script") == []


async def test_4_no_thread_and_an_empty_session_raises_before_any_boundary(boundary, tmp_path):
    root = make_root(tmp_path)
    with pytest.raises(ValueError, match="no thread"):
        await workflows.cmd_run("b1", None, root)
    assert boundary.events == []


async def test_4_the_session_thread_is_used_when_none_is_passed(boundary, tmp_path):
    root = make_root(tmp_path)
    update_session(thread="from-session")
    await workflows.cmd_run("b1", None, root)
    assert boundary.script_args["foreman"] == ["--thread", "from-session", "--build", "b1"]


async def test_4_an_explicit_thread_beats_the_session(boundary, tmp_path):
    root = make_root(tmp_path)
    update_session(thread="from-session")
    await workflows.cmd_run("b1", "explicit", root)
    assert boundary.script_args["foreman"][:2] == ["--thread", "explicit"]


# ---- 5 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"phase1_model": "m1"}, ["--phase1-model", "m1"]),
        ({"phase1_model_map": "/p/map.json"}, ["--phase1-model-map", "/p/map.json"]),
        (
            {"phase1_model": "m1", "phase1_model_map": "/p/map.json"},
            ["--phase1-model", "m1", "--phase1-model-map", "/p/map.json"],
        ),
        ({}, []),
    ],
)
async def test_5_phase1_routing_is_forwarded_only_when_set(boundary, tmp_path, kwargs, expected):
    root = make_root(tmp_path)
    await workflows.cmd_run("b1", "t", root, **kwargs)
    assert boundary.script_args["foreman"] == ["--thread", "t", "--build", "b1", *expected]


async def test_5_the_map_value_is_passed_unparsed(boundary, tmp_path):
    root = make_root(tmp_path)
    await workflows.cmd_run("b1", "t", root, phase1_model_map="not/a/file {weird}")
    assert "not/a/file {weird}" in boundary.script_args["foreman"]


# ---- 6 ----------------------------------------------------------------------------------------


async def test_6_a_failed_host_install_prints_failed_and_no_next_step(boundary, tmp_path, capsys):
    root = make_root(tmp_path, env=b"A=1\n")
    boundary.host_install_code = 4
    assert await workflows.cmd_init("b1", root) == 4
    out = capsys.readouterr().out
    assert "[FAILED] poetry install exited 4" in out
    assert "poetry install" in out.split("[FAILED]")[1]
    assert "Next: deltactl plan" not in out


async def test_6_host_install_runs_after_the_seed(boundary, tmp_path, capsys):
    root = make_root(tmp_path, env=b"A=1\n")
    assert await workflows.cmd_init("b1", root) == 0
    assert boundary.env_at_install is True
    assert boundary.calls("host_install")[0][1] == root / "data" / "b1"
    out = capsys.readouterr().out
    assert "Next: deltactl plan" in out
    assert str(root / "data" / "b1" / ".env") in out


async def test_6_no_install_when_the_factory_exits_non_zero(boundary, tmp_path):
    root = make_root(tmp_path)
    boundary.script_code["init"] = 1
    await workflows.cmd_init("b1", root)
    assert boundary.calls("host_install") == [] and boundary.calls("venv_install") == []


# ---- 7 ----------------------------------------------------------------------------------------


async def test_7_source_and_template_are_forwarded_with_an_absolute_source(boundary, tmp_path):
    root = make_root(tmp_path)
    source = make_source(tmp_path, "a", "b")
    await workflows.cmd_init("b1", root, source=str(source), template="b")
    assert boundary.script_args["init"] == [
        "--name", "b1", "--no-runtime", "--source", str(source), "--template", "b",
    ]


async def test_7_a_source_alone_forwards_its_one_template(boundary, tmp_path):
    root = make_root(tmp_path)
    source = make_source(tmp_path, "only")
    await workflows.cmd_init("b1", root, source=str(source))
    assert boundary.script_args["init"][-4:] == ["--source", str(source), "--template", "only"]


async def test_7_neither_source_nor_template_by_default(boundary, tmp_path):
    root = make_root(tmp_path)
    await workflows.cmd_init("b1", root)
    args = boundary.script_args["init"]
    assert "--source" not in args and "--template" not in args


async def test_7_a_relative_source_is_made_absolute_against_the_cwd(boundary, tmp_path, monkeypatch):
    root = make_root(tmp_path)
    source = make_source(tmp_path, "t")
    monkeypatch.chdir(tmp_path)
    await workflows.cmd_init("b1", root, source="src")
    assert boundary.script_args["init"][boundary.script_args["init"].index("--source") + 1] == str(source)


def assert_refused_before_boundaries(boundary):
    assert boundary.events == []


async def test_7_no_template_under_the_source_is_refused(boundary, tmp_path):
    root = make_root(tmp_path)
    source = make_source(tmp_path)
    with pytest.raises(ValueError) as info:
        await workflows.cmd_init("b1", root, source=str(source))
    assert str(info.value) == (
        f"{source} holds 0 templates under scaffold/ (none): name one with --template"
    )
    assert_refused_before_boundaries(boundary)


async def test_7_two_templates_are_refused(boundary, tmp_path):
    root = make_root(tmp_path)
    source = make_source(tmp_path, "a", "b")
    with pytest.raises(ValueError) as info:
        await workflows.cmd_init("b1", root, source=str(source))
    assert str(info.value) == (
        f"{source} holds 2 templates under scaffold/ (a, b): name one with --template"
    )
    assert_refused_before_boundaries(boundary)


async def test_7_a_named_template_the_source_does_not_hold_is_refused(boundary, tmp_path):
    root = make_root(tmp_path)
    source = make_source(tmp_path, "a")
    with pytest.raises(ValueError) as info:
        await workflows.cmd_init("b1", root, source=str(source), template="zzz")
    assert str(info.value) == (
        f"{source}/scaffold/zzz does not exist: init.py would make a bare project "
        f"(templates in {source}/scaffold: a)"
    )
    assert_refused_before_boundaries(boundary)


async def test_7_a_named_template_that_is_a_plain_file_is_refused(boundary, tmp_path):
    root = make_root(tmp_path)
    source = make_source(tmp_path, "a", files=("file",))
    with pytest.raises(ValueError) as info:
        await workflows.cmd_init("b1", root, source=str(source), template="file")
    assert f"{source}/scaffold/file does not exist" in str(info.value)
    assert f"(templates in {source}/scaffold: a)" in str(info.value)
    assert_refused_before_boundaries(boundary)


async def test_7_a_template_without_a_source_is_forwarded_unchecked(boundary, tmp_path, monkeypatch):
    root = make_root(tmp_path)

    def fail(*args, **kwargs):
        raise AssertionError("source_template must not be called")

    monkeypatch.setattr(workflows, "source_template", fail)
    await workflows.cmd_init("b1", root, template="t")
    assert boundary.script_args["init"] == ["--name", "b1", "--no-runtime", "--template", "t"]


# ---- 8 ----------------------------------------------------------------------------------------


async def test_8_a_host_direct_target_runs_venv_install_not_host_install(boundary, tmp_path, capsys):
    root = make_root(tmp_path, compose=False)
    assert await workflows.cmd_init("b1", root) == 0
    assert boundary.calls("venv_install")[0][1] == root / "data" / "b1"
    assert boundary.calls("host_install") == []
    assert boundary.env_at_install is True
    assert "Next: deltactl plan" in capsys.readouterr().out


async def test_8_a_failed_venv_install_prints_its_remedy_and_no_next_step(boundary, tmp_path, capsys):
    root = make_root(tmp_path, compose=False)
    boundary.venv_install_code = 9
    assert await workflows.cmd_init("b1", root) == 9
    out = capsys.readouterr().out
    assert "[FAILED] venv install exited 9" in out
    assert "python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'" in out
    assert "Next: deltactl plan" not in out


async def test_8_run_on_a_host_direct_target_never_brings_up_a_container(boundary, tmp_path, capsys):
    root = make_root(tmp_path, compose=False)
    assert await workflows.cmd_run("b1", "t", root) == 0
    assert boundary.calls("compose_up") == []
    assert len(boundary.calls("script")) == 1
    target = root / "data" / "b1"
    assert f"{target} has no docker-compose.yml: a host-direct build, no container to start" in (
        capsys.readouterr().out
    )


# ---- 10 ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("flag", ["--build", "--project"])
async def test_10_plan_passes_the_flag_preflight_returned(boundary, tmp_path, flag):
    boundary.flag = flag
    await workflows.cmd_plan(["d.md"], "b1", make_git_root(tmp_path))
    assert boundary.script_args["plan"] == ["--directive", "d.md", flag, "b1"]
    assert len(boundary.calls("preflight_flag")) == 1
    assert boundary.calls("preflight_flag")[0][2] == "plan"


@pytest.mark.parametrize("flag", ["--build", "--project"])
async def test_10_run_passes_the_flag_preflight_returned(boundary, tmp_path, flag):
    root = make_root(tmp_path)
    boundary.flag = flag
    await workflows.cmd_run("b1", "t-9", root)
    assert boundary.script_args["foreman"] == ["--thread", "t-9", flag, "b1"]
    assert len(boundary.calls("preflight_flag")) == 1


# ---- 11 ---------------------------------------------------------------------------------------


def test_11_a_directive_given_no_value_exits_2_naming_it(capsys):
    with pytest.raises(SystemExit) as info:
        cli.parse_arguments(["plan", "--directive", "--build", "b1"])
    assert info.value.code == 2
    assert "--directive" in capsys.readouterr().err


def test_11_plan_with_no_directive_flag_exits_2_naming_it(capsys):
    with pytest.raises(SystemExit) as info:
        cli.parse_arguments(["plan", "--build", "b1"])
    assert info.value.code == 2
    assert "--directive" in capsys.readouterr().err


# ---- 12 ---------------------------------------------------------------------------------------


def test_12_run_with_no_thread_exits_2_with_the_exact_line(boundary, tmp_path, capsys):
    root = make_root(tmp_path)
    assert cli.main(["--framework-root", str(root), "run", "--build", "b1"]) == 2
    assert capsys.readouterr().err == (
        "error: no thread — run `deltactl plan` first or pass --thread\n"
    )


# ---- 13 ---------------------------------------------------------------------------------------


async def test_13_the_framework_root_is_no_source(boundary, tmp_path):
    root = make_root(tmp_path)
    with pytest.raises(ValueError) as info:
        await workflows.cmd_init("b1", root, source=str(root))
    assert str(info.value) == (
        f"{root} is the framework root: a framework build takes no --source; omit it"
    )
    assert boundary.events == []


async def test_13_a_symlink_to_the_framework_root_is_refused_too(boundary, tmp_path):
    root = make_root(tmp_path)
    link = tmp_path / "link-to-root"
    link.symlink_to(root)
    with pytest.raises(ValueError) as info:
        await workflows.cmd_init("b1", root, source=str(link))
    assert str(info.value) == (
        f"{root} is the framework root: a framework build takes no --source; omit it"
    )
    assert boundary.events == []


# ---- the seam, not a case ---------------------------------------------------------------------


async def test_framework_unavailable_from_init_preflight_propagates(boundary, monkeypatch, tmp_path):
    root = make_root(tmp_path)

    def broken(root, key):
        raise FrameworkUnavailable("no poetry")

    monkeypatch.setattr(workflows, "preflight", broken)
    with pytest.raises(FrameworkUnavailable):
        await workflows.cmd_init("b1", root)
    assert boundary.calls("script") == []
