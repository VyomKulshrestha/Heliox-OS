"""A command's switches name nothing (pilot.agents.request_match): "/Y" is not a file the plan left out. Windows, macOS
and Linux forms, with the system passed in."""

from __future__ import annotations

import pytest

from pilot.actions import Action, ActionType, FileParams, ShellCommandParams
from pilot.agents.request_match import check_plan, named_in, places_in


def _shell(command: str, *args: str) -> Action:
    return Action(
        action_type=ActionType.SHELL_COMMAND,
        target=command,
        parameters=ShellCommandParams(command=command, args=list(args)),
    )


def _move(path: str, destination: str) -> Action:
    return Action(
        action_type=ActionType.FILE_MOVE, target=path, parameters=FileParams(path=path, destination=destination)
    )


@pytest.mark.parametrize("switch", ["/Y", "/-Y", "/y", "/?", "/MIR", "/XD:old", "/s /q", "/s/q", "-f", "-Force"])
def test_a_windows_switch_is_no_path(switch):
    named = named_in(rf"Run `move {switch} C:\w\a.txt C:\w\b.txt`", windows=True)
    assert named.absolute == (r"c:\w\a.txt", r"c:\w\b.txt") and not named.relative and not named.names
    assert places_in(rf"Run `move {switch} C:\w\a.txt C:\w\b.txt`", windows=True) == (r"C:\w\a.txt", r"C:\w\b.txt")


@pytest.mark.parametrize("switch", ["-f", "-rf", "--no-clobber", "-Force", "-i.bak", "--backup", "--suffix=.old"])
@pytest.mark.parametrize("windows", [True, False])
def test_a_dash_switch_is_no_name_on_any_system(switch, windows):
    named = named_in(f"Run `mv {switch} /home/sam/a.txt /home/sam/b.txt`", windows=windows)
    assert named.absolute == (r"\home\sam\a.txt", r"\home\sam\b.txt") and not named.relative and not named.names


def test_a_slash_name_stays_a_path_on_linux_and_macos():
    assert named_in("Copy a.txt to /Y", windows=False).absolute == (r"\y",)
    assert named_in("Copy a.txt to /tmp", windows=False).absolute == (r"\tmp",)
    assert named_in("Copy a.txt to /tmp/out", windows=True).absolute == (r"\tmp\out",)


def test_the_value_of_a_switch_and_dashes_in_names_stay():
    assert named_in("Run `tool --config=app.toml`", windows=False).names == ("app.toml",)
    assert named_in("Delete my-notes.txt", windows=True).names == ("my-notes.txt",)


@pytest.mark.parametrize(
    ("request_text", "step", "windows"),
    [
        (r"Run `move /Y C:\w\a.txt C:\w\b.txt`", _shell("move", "/Y", r"C:\w\a.txt", r"C:\w\b.txt"), True),
        (r"Run move /Y C:\w\a.txt C:\w\b.txt", _move(r"C:\w\a.txt", r"C:\w\b.txt"), True),
        ("Run `mv -f /w/a.txt /w/b.txt`", _shell("mv", "-f", "/w/a.txt", "/w/b.txt"), False),
        ("Run `cp --no-clobber /w/a.txt /w/b.txt`", _shell("cp", "--no-clobber", "/w/a.txt", "/w/b.txt"), False),
    ],
)
def test_a_plan_that_runs_the_command_is_what_was_asked(request_text, step, windows):
    assert check_plan(request_text, [step], windows=windows) is None


@pytest.mark.parametrize("folder", [r"C:\w", "C:\\" + "a long folder name".replace(" ", "-") * 15])
def test_a_command_given_word_for_word_keeps_its_switch(folder):
    request = rf"Run `move /Y {folder}\a.txt {folder}\b.txt`"
    missing = check_plan(request, [_move(rf"{folder}\a.txt", rf"{folder}\b.txt")], windows=True)
    assert missing.rule == "value_dropped" and missing.step == "leave out '/Y', which you asked for"
    assert "one shell_command step" in missing.for_model
