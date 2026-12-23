"""Plan steps written in the form Heliox's own actions take (pilot.agents.typed_steps). No model, no network."""

from __future__ import annotations

import json
import ntpath
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from pilot.actions import (
    Action,
    ActionPlan,
    ActionResult,
    ActionType,
    FileParams,
    GitParams,
    ShellCommandParams,
    ShellScriptParams,
)
from pilot.agents.planner import Planner
from pilot.agents.typed_steps import as_typed, full_path, repository_files
from pilot.config import PilotConfig
from pilot.result_sentences import effect_said, step_said
from pilot.security.sanitizer import SanitizationError, Sanitizer


def planned(actions: list[dict], request: str = "do it") -> ActionPlan:
    planner = Planner(MagicMock(), MagicMock())
    return planner._parse_response(json.dumps({"explanation": "x", "actions": actions}), request)


# ── git steps: file names in the repository ─────────────────────────────────────────────────────────────────────


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    folder = tmp_path / "repo"
    (folder / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main", str(folder)], check=True, capture_output=True)
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "t"), ("commit.gpgsign", "false")):
        subprocess.run(["git", "-C", str(folder), "config", key, value], check=True, capture_output=True)
    (folder / "README.md").write_text("# one\n", encoding="utf-8")
    (folder / "src" / "a.py").write_text("print(1)\n", encoding="utf-8")
    return folder


def _git_step(kind: str, repo: Path, files: list[str]) -> dict:
    parameters = {"repo_path": str(repo), "files": files, "message": "Update readme"}
    return {"action_type": kind, "target": str(repo), "parameters": parameters}


@pytest.mark.parametrize("kind", ["git_stage", "git_commit"])
def test_a_relative_file_is_the_full_path_in_the_plan_the_card_shows(repo, kind):
    plan = planned([_git_step(kind, repo, ["README.md", "src/a.py"])])
    assert plan.actions[0].parameters.files == [str(repo / "README.md"), str(repo / "src" / "a.py")]
    check = Sanitizer(PilotConfig())
    for name in plan.actions[0].parameters.files:
        check.validate_path(name, 0)


@pytest.mark.parametrize("name", ["../outside.txt", "src/../../outside.txt", "..", "~/notes.txt", ":(top)", "*.py"])
def test_a_name_that_leaves_the_repository_or_is_a_pattern_is_still_refused(repo, name):
    files = planned([_git_step("git_stage", repo, [name])]).actions[0].parameters.files
    assert files == [name]
    with pytest.raises(SanitizationError):
        Sanitizer(PilotConfig()).validate_path(files[0], 0)


def test_a_link_out_of_the_repository_is_still_refused(repo, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("x", encoding="utf-8")
    link = repo / "linked"
    if os.name == "nt":  # a junction needs no special right
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    try:
        assert repository_files(str(repo), ["linked/secret.txt"]) == ["linked/secret.txt"]
    finally:
        os.rmdir(link) if os.name == "nt" else link.unlink()


def test_full_paths_and_a_step_without_a_repository_folder_stay_as_written(repo, tmp_path):
    elsewhere = str(tmp_path / "x.txt")
    assert repository_files(str(repo), [elsewhere, ""]) == [elsewhere, ""]
    assert repository_files(".", ["README.md"]) == ["README.md"]
    assert repository_files("", ["README.md"]) == ["README.md"]


def test_a_trigger_s_git_step_is_read_the_same_way(repo):
    step = {
        "action_type": "trigger_create",
        "target": "t",
        "parameters": {
            "name": "t",
            "trigger_type": "file_modified",
            "condition": {"path": str(repo / "README.md")},
            "action_command": "stage it",
            "steps": [_git_step("git_stage", repo, ["README.md"])],
        },
    }
    assert planned([step]).actions[0].parameters.steps[0].parameters.files == [str(repo / "README.md")]


@pytest.mark.asyncio
async def test_stage_and_commit_by_relative_name_work_the_first_time(repo):
    from pilot.agents.git_agent import GitAgent

    for kind in ("git_stage", "git_commit"):
        action = planned([_git_step(kind, repo, ["README.md"])]).actions[0]
        done = await GitAgent(repo_path=str(repo)).execute(kind, action.parameters.model_dump())
        assert done["success"], done
        said = step_said(ActionResult(action=action, success=True, output=json.dumps(done))).spoken
        assert said == (
            "Staged README.md in repo." if kind == "git_stage" else 'Committed 1 file to repo on main: "Update readme".'
        )


def test_the_whole_repository_is_still_called_every_change(repo):
    action = planned([_git_step("git_stage", repo, ["."])]).actions[0]
    assert action.parameters.files == [str(repo)]
    assert effect_said(action).shown == "Stage every change in repo."
    assert step_said(ActionResult(action=action, success=True, output="{}")).spoken == "Staged every change in repo."
    one = Action(
        action_type=ActionType.GIT_STAGE,
        target=str(repo),
        parameters=GitParams(repo_path=str(repo), files=[str(repo / "README.md")]),
    )
    assert effect_said(one).shown == "Stage README.md in repo."


# ── shell and code steps that are one of Heliox's own actions ───────────────────────────────────────────────────


def _mkdir(folder: Path | str, **parameters) -> dict:
    return {
        "action_type": "shell_command",
        "target": str(folder),
        "parameters": {"command": "mkdir", "args": [str(folder)], **parameters},
    }


def _file(kind: str, path: Path | str, destination: Path | str = "", **more) -> dict:
    parameters = {"path": str(path), **({"destination": str(destination)} if destination else {}), **more}
    return {"action_type": kind, "target": str(path), "parameters": parameters}


def _kinds(plan: ActionPlan) -> list[str]:
    assert plan.error is None, plan.error
    return [action.action_type.value for action in plan.actions]


def _asks(plan: ActionPlan) -> bool:
    return any(action.requires_confirmation or action.asks_every_time for action in plan.actions)


def test_make_a_folder_and_move_a_file_into_it_needs_no_card(tmp_path):
    archive, note = tmp_path / "archive", tmp_path / "notes" / "note.txt"
    plan = planned([_mkdir(archive), _file("file_move", note, archive / "note.txt")], f"Make {archive} and move {note}")
    assert _kinds(plan) == ["file_move"] and not _asks(plan)
    assert plan.actions[0].parameters.destination == str(archive / "note.txt")


@pytest.mark.asyncio
async def test_a_move_to_the_folder_itself_still_goes_into_it(tmp_path):
    from pilot.system.filesystem import file_move

    note, archive = tmp_path / "note.txt", tmp_path / "archive"
    note.write_text("x", encoding="utf-8")
    plan = planned([_mkdir(archive), _file("file_move", note, archive)], "Make the folder and move the note in")
    assert _kinds(plan) == ["file_move"]
    await file_move(plan.actions[0].parameters.path, plan.actions[0].parameters.destination)
    assert (archive / "note.txt").read_text(encoding="utf-8") == "x"


def test_two_folders_each_with_a_file_step_and_a_nested_one(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    steps = [
        _mkdir(a), _mkdir(a / "deep"), _mkdir(b),
        _file("file_write", a / "deep" / "x.txt", content="x"),
        _file("file_copy", a / "deep" / "x.txt", b / "x.txt"),
    ]  # fmt: skip
    assert _kinds(planned(steps, "make them")) == ["file_write", "file_copy"]


@pytest.mark.parametrize("script", ['mkdir "{0}"', "mkdir -p {0}", "mkdir '{0}'"])
def test_a_one_line_script_that_makes_the_folder_goes_too(tmp_path, script):
    folder = tmp_path / "archive"
    step = {"action_type": "shell_script", "target": "x", "parameters": {"script": script.format(folder)}}
    assert _kinds(planned([step, _file("file_write", folder / "x.txt", content="x")], "do it")) == ["file_write"]


def test_every_other_folder_step_keeps_its_card(tmp_path):
    folder = tmp_path / "archive"
    write = _file("file_write", folder / "x.txt", content="x")
    elsewhere = _file("file_write", tmp_path / "x.txt", content="x")
    shell = {"action_type": "shell_command", "target": "x", "parameters": {"command": "dir", "args": [str(folder)]}}
    script = {"action_type": "shell_script", "target": "x", "parameters": {"script": f"mkdir {folder} && del *"}}
    for steps, request in (
        ([_mkdir(folder)], "make an empty folder"),
        ([_mkdir(folder), elsewhere], "make a folder and write a file"),
        ([_mkdir(folder), shell, write], "do it"),
        ([_mkdir(folder, elevated=True), write], "do it"),
        ([_mkdir(str(folder) + "%X%"), write], "do it"),
        ([_mkdir(folder), _file("file_copy", tmp_path / "src", folder, recursive=True)], "do it"),
        ([script, write], "do it"),
        ([_mkdir(folder), write], "run the command mkdir for the folder, then write the file"),
    ):
        plan = planned(steps, request)
        assert _kinds(plan) == [step["action_type"] for step in steps]
        assert _asks(plan)


@pytest.mark.parametrize(("command", "kind"), [("mv", "file_move"), ("cp", "file_copy")])
def test_a_plain_move_or_copy_is_the_file_action(tmp_path, command, kind):
    a, b = str(tmp_path / "a.txt"), str(tmp_path / "b.txt")
    step = {"action_type": "shell_command", "target": a, "parameters": {"command": command, "args": [a, b]}}
    plan = planned([step], "move it")
    assert _kinds(plan) == [kind] and not _asks(plan)
    assert (plan.actions[0].parameters.path, plan.actions[0].parameters.destination) == (a, b)


# The same forms as each system's shells read them, whatever system the test runs on.


def _line(line: str | list[str], interpreter: str | None = None) -> Action:
    """A list is a shell_command with its arguments, a text a one-line shell_script."""
    if isinstance(line, list):
        params = ShellCommandParams(command=line[0], args=line[1:])
        return Action(action_type=ActionType.SHELL_COMMAND, target="x", parameters=params)
    params = ShellScriptParams(script=line, interpreter=interpreter)
    return Action(action_type=ActionType.SHELL_SCRIPT, target="x", parameters=params)


def _typed(*steps: Action, windows: bool) -> list[tuple[str, str, str]]:
    """(kind, path, destination) of each step."""
    actions, _said = as_typed(steps, "do it", windows=windows)
    return [
        (a.action_type.value, getattr(a.parameters, "path", "") or "", getattr(a.parameters, "destination", "") or "")
        for a in actions
    ]


WIN_A, WIN_B, SPACED = r"C:\w\a.txt", r"C:\w\b.txt", r"C:\w\my notes.txt"


@pytest.mark.parametrize(
    ("line", "interpreter", "windows", "expected"),
    [
        (["mv", "/w/a.txt", "/w/b.txt"], None, False, ("file_move", "/w/a.txt", "/w/b.txt")),
        (["cp", "/w/my notes.txt", "/w/b.txt"], None, False, ("file_copy", "/w/my notes.txt", "/w/b.txt")),
        (["mv", "/y", "/w/b.txt"], None, False, ("file_move", "/y", "/w/b.txt")),  # a file in the top folder
        ("mv '/w/my notes.txt' \"/w/b.txt\"", None, False, ("file_move", "/w/my notes.txt", "/w/b.txt")),
        ("cp /w/a,b=c+d.txt /w/b.txt", "sh", False, ("file_copy", "/w/a,b=c+d.txt", "/w/b.txt")),
        (["move", WIN_A, WIN_B], None, True, ("file_move", WIN_A, WIN_B)),
        (["COPY", SPACED, WIN_B], None, True, ("file_copy", SPACED, WIN_B)),
        (["mv", WIN_A, WIN_B], None, True, ("file_move", WIN_A, WIN_B)),
        ([f'move "{SPACED}" {WIN_B}'], None, True, ("file_move", SPACED, WIN_B)),  # a whole line as the command
        (f"move {WIN_A} {WIN_B}", "cmd", True, ("file_move", WIN_A, WIN_B)),
        (f"move '{SPACED}' \"{WIN_B}\"", None, True, ("file_move", SPACED, WIN_B)),
        ("copy C:/w/a.txt C:/w/b.txt", "powershell", True, ("file_copy", "C:/w/a.txt", "C:/w/b.txt")),
    ],
)
def test_the_exact_forms_of_each_shell_become_the_file_action(line, interpreter, windows, expected):
    assert _typed(_line(line, interpreter), windows=windows) == [expected]


POSIX_COMMANDS = [
    ["mv", "-f", "/w/a", "/w/b"], ["mv", "-n", "/w/a", "/w/b"], ["cp", "-n", "/w/a", "/w/b"],
    ["cp", "-r", "/w/a", "/w/b"], ["mv", "--", "/w/a", "/w/b"], ["mv", "/w/*.txt", "/w/d"],
    ["cp", "/w/[ab].txt", "/w/d"], ["mv", "/w/a", "/w/b", "/w/d"], ["mv", "a", "/w/b"], ["mv", "~/a", "/w/b"],
    ["mv", "'/w/a'", "/w/b"], ["mv", "/w/a", "/w/d/"], ["mv", r"/w/a\b", "/w/c"], ["mv", WIN_A, WIN_B],
    ["mv /w/a /w/b"], ["move", "/w/a", "/w/b"], ["copy", "/w/a", "/w/b"], ["MV", "/w/a", "/w/b"],
    "mv /w/a /w/b /w/d", "mv /w/a /w/b && rm /w/c", "mv /w/a /w/b # old", 'mv "/w/a""/w/b"', "mv /w/a\u00a0/w/b",
    'cp "$HOME/a" /w/b', "mv /w/my notes.txt /w/b", "mv /w/a /w/b\nrm /w/b",
]  # fmt: skip
WINDOWS_COMMANDS = [
    ["move", "/Y", WIN_A, WIN_B], ["copy", "/Y", WIN_A, WIN_B], ["move", "/y", WIN_A], ["copy", "/-Y", WIN_A, WIN_B],
    ["xcopy", WIN_A, WIN_B], ["robocopy", r"C:\w", r"C:\d"], ["move", r"C:\w\*.txt", r"C:\d"],
    ["copy", WIN_A, SPACED, WIN_B], ["copy", r"C:\w\a+b.txt", WIN_B], ["copy", r"C:\w\a,b.txt", WIN_B],
    ["copy", "C:/w/a.txt", "C:/w/b.txt"], ["move", "a.txt", WIN_B], ["move", WIN_A, WIN_B, "&", "del", WIN_A],
    ["move", WIN_A, "C:\\d\\"], ["mv", "/w/a", "/w/b"], ["move", r"C:\%TEMP%\a", WIN_B], ["move", "C:a.txt", WIN_B],
    f"Move-Item -Force {WIN_A} {WIN_B}", f"Copy-Item {WIN_A} {WIN_B}", f"move -Force {WIN_A} {WIN_B}",
    f"copy {WIN_A},{SPACED} {WIN_B}", f"mv {WIN_A} {WIN_B}; del {WIN_A}", f"copy C:\\w\\\u2019a.txt {WIN_B}",
    r"copy $env:TEMP\a.txt C:\w\b.txt",
]  # fmt: skip


@pytest.mark.parametrize(
    ("line", "windows"), [(c, False) for c in POSIX_COMMANDS] + [(c, True) for c in WINDOWS_COMMANDS]
)
def test_every_other_form_stays_the_command_it_is(line, windows):
    step = _line(line)
    assert as_typed([step], "do it", windows=windows)[0] == [step]


def test_a_script_for_another_system_s_shell_or_no_shell_stays():
    for script, interpreter, windows in (
        ("mv /c/w/a /c/w/b", "bash", True),  # Git's bash has paths of its own
        ("mv /w/a /w/b", "pwsh", False),
        (f'move "{SPACED}" {WIN_B}', "cmd", True),  # its quotes are changed on the way to cmd
        ("mv /w/a /w/b", "python", False),
        ("mv /w/a /w/b", "fish", False),
    ):
        step = _line(script, interpreter)
        assert as_typed([step], "do it", windows=windows)[0] == [step], script


def test_a_folder_copied_and_a_move_onto_a_name_a_folder_holds_stay(tmp_path):
    source, folder = tmp_path / "a.txt", tmp_path / "d"
    folder.mkdir()
    for args, kind in (
        (["cp", str(folder), str(tmp_path / "e")], "shell_command"),
        (["mv", str(source), str(folder)], "file_move"),
    ):
        assert _typed(_line(args), windows=os.name == "nt")[0][0] == kind
    (folder / "a.txt").write_text("x", encoding="utf-8")
    assert _typed(_line(["mv", str(source), str(folder)]), windows=os.name == "nt")[0][0] == "shell_command"


def test_a_powershell_move_that_would_refuse_to_replace_a_file_stays(tmp_path, monkeypatch):
    monkeypatch.setattr("pilot.agents.typed_steps.os.path.isfile", lambda path: path == WIN_B)
    there, free = _line(f"move {WIN_A} {WIN_B}"), _line(f"move {WIN_A} C:\\w\\c.txt")
    assert as_typed([there], "do it", windows=True)[0] == [there]
    assert _typed(free, windows=True) == [("file_move", WIN_A, r"C:\w\c.txt")]
    # An earlier step may put a file there; cmd's move and PowerShell's copy replace it either way.
    write = Action(action_type=ActionType.FILE_WRITE, target="x", parameters=FileParams(path=r"C:\w\c.txt"))
    assert _typed(write, free, windows=True)[1][0] == "shell_script"
    for replaces in (_line(["move", WIN_A, WIN_B]), _line(f"copy {WIN_A} {WIN_B}")):
        assert _typed(replaces, windows=True)[0][0] in {"file_move", "file_copy"}


def _put(path: str, destination: str) -> Action:
    params = FileParams(path=path, destination=destination)
    return Action(action_type=ActionType.FILE_MOVE, target=path, parameters=params)


@pytest.mark.parametrize(
    ("line", "windows"),
    [
        (["mkdir", "/w/d"], False), (["mkdir", "-p", "/w/d"], False), ("mkdir --parents '/w/d'", False),
        (["mkdir", r"C:\w\d"], True), (["md", r"C:\w\d"], True), (r"mkdir -p C:\w\d", True), ("md 'C:/w/d'", True),
        ([r'mkdir "C:\w\d"'], True),
    ],
)  # fmt: skip
def test_a_plain_mkdir_of_each_shell_goes_before_a_step_into_the_folder(line, windows):
    source, folder = (WIN_A, r"C:\w\d") if windows else (r"/w/a\b.txt", "/w/d")
    name = "a.txt" if windows else r"a\b.txt"  # a backslash is part of a name on Linux and macOS
    into = ntpath.join(folder, name) if windows else f"{folder}/{name}"
    assert _typed(_line(line), _put(source, into), windows=windows) == [("file_move", source, into)]
    assert _typed(_line(line), _put(source, folder), windows=windows) == [("file_move", source, into)]


@pytest.mark.parametrize(
    ("line", "windows"),
    [
        (["mkdir", "-p", r"C:\w\d"], True),  # to cmd "-p" is a second folder
        (r"mkdir --parents C:\w\d", True), (["mkdir", "/w/d"], True), (["mkdir", "/w/d", "/w/e"], False),
        (["mkdir", "-m", "700", "/w/d"], False), (["md", "/w/d"], False), ("mkdir /w/{d,e}", False),
        (["mkdir", r"C:\w\d"], False), (["mkdir", "w/d"], False),
    ],
)  # fmt: skip
def test_every_other_mkdir_stays(line, windows):
    step = _line(line)
    put = _put(WIN_A, r"C:\w\d\a.txt") if windows else _put("/w/a.txt", "/w/d/a.txt")
    assert as_typed([step, put], "do it", windows=windows)[0] == [step, put]


@pytest.mark.parametrize(
    ("text", "windows", "posix"),
    [
        (r"C:\w\a", True, False), ("C:/w/a", True, False), (r"\\server\share\a", True, False), ("/w/a", False, True),
        ("C:a", False, False), (r"\w\a", False, False), ("a", False, False), ("~/a", False, False), ("", False, False),
    ],
)  # fmt: skip
def test_what_a_full_path_is_on_each_system(text, windows, posix):
    assert (full_path(text, True), full_path(text, False)) == (windows, posix)


FETCH = {"action_type": "api_request", "target": "https://example.com", "parameters": {"url": "https://example.com"}}
TITLES = (
    "import re\nm = re.search(r'<title[^>]*>(.*?)</title>', PREV_OUTPUT, re.I | re.S)\n"
    "print(m.group(1).strip() if m else 'No title found')",
    "import re\nm = re.search(r'<title[^>]*>(.*?)</title>', PREV_OUTPUT, re.I | re.S)\n"
    "print('Page title: ' + m.group(1).strip() if m else 'No <title> tag found in the response')",
    "from bs4 import BeautifulSoup\nsoup = BeautifulSoup(PREV_OUTPUT, 'html.parser')\nprint(soup.title.string)",
    "import json, re\nbody = json.loads(PREV_OUTPUT)['body']\nprint(re.findall('<title>(.*?)</title>', body)[0])",
)
TEXTS = (
    "import re\nprint(re.sub(r'<[^>]+>', ' ', PREV_OUTPUT))",
    "from bs4 import BeautifulSoup\nprint(BeautifulSoup(PREV_OUTPUT, 'html.parser').get_text())",
)


def _code(code: str) -> dict:
    parameters = {"code": code, "language": "python"}
    return {"action_type": "code_execute", "target": "", "parameters": parameters, "use_previous_output": True}


@pytest.mark.parametrize("code", TITLES)
def test_code_that_only_reads_the_title_goes_and_the_fetch_answers(code):
    plan = planned(
        [FETCH, _code(code)], "Fetch https://example.com with an HTTP GET request and tell me the page title"
    )
    assert _kinds(plan) == ["api_request"] and not _asks(plan)
    assert plan.explanation == "Fetch the page at example.com and give its title."
    body = {"status": 200, "url": "https://example.com", "body": "<head><title>Example Domain</title></head><p>Hi</p>"}
    said = step_said(ActionResult(action=plan.actions[0], success=True, output=json.dumps(body)))
    assert said.spoken == "Example.com answered 200. The page title is Example Domain."


@pytest.mark.parametrize("code", TEXTS)
def test_code_that_only_reads_the_text_is_a_scrape(code):
    plan = planned([FETCH, _code(code)], "read https://example.com to me")
    assert _kinds(plan) == ["api_scrape"] and not _asks(plan)
    assert plan.actions[0].parameters.url == "https://example.com" and not plan.actions[0].parameters.selector


@pytest.mark.parametrize(
    "code",
    [
        TITLES[0] + "\nopen('x.txt', 'w').write(PREV_OUTPUT)",
        TITLES[0] + "\nprint(PREV_OUTPUT[:200])",
        TITLES[0].replace("'No title found'", "PREV_OUTPUT"),
        "import os\n" + TITLES[0],
        "import re\nprint(re.findall('<h1>(.*?)</h1>', PREV_OUTPUT))",
        "import re\nprint(re.search('<title>(.*?)</title>', PREV_OUTPUT).group(1), re.sub('<[^>]+>', '', PREV_OUTPUT))",
        "print(PREV_OUTPUT.count('title'))",
        "print(PREV_OUTPUT)",
        "__import__('os').system('x')\n" + TITLES[0],
        "print(",
        "",
    ],
)
def test_code_that_does_anything_else_keeps_its_card(code):
    plan = planned([FETCH, _code(code)], "tell me about the page")
    assert _kinds(plan) == ["api_request", "code_execute"] and _asks(plan)


def test_a_request_for_code_a_later_step_or_a_post_keeps_the_code_step(tmp_path):
    save = {**_file("file_write", tmp_path / "t.txt", content="{PREV_OUTPUT}"), "use_previous_output": True}
    post = {**FETCH, "parameters": {"url": "https://example.com", "method": "POST"}}
    assert "code_execute" in _kinds(planned([FETCH, _code(TITLES[0])], "use Python code to get the page title"))
    assert "code_execute" in _kinds(planned([FETCH, _code(TITLES[0]), save], "save the page title"))
    assert "code_execute" in _kinds(planned([post, _code(TITLES[0])], "post it and tell me the title"))
