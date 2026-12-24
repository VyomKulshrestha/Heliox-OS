"""Every row on an approval card says what its step will do, in one plain sentence built in code.

The contract: every action type that can raise a card has a sentence in pilot.result_sentences.EFFECTS or is on
EFFECT_FALLBACKS with a reason; a new action type in neither fails here. Every sentence, for a representative step
of its type (tests/test_reply_contract.py's cases), passes the screen and speech rules. The sentences state a number
only when pilot.effect_facts measured it; the measurement shares one budget per card. Names and sizes are invented.
"""

from __future__ import annotations

import os
import re
import stat
from types import SimpleNamespace

import pytest

from pilot.actions import (
    READ_ONLY_ACTIONS,
    Action,
    ActionPlan,
    ActionType,
    ApiRequestParams,
    CodeExecParams,
    FileParams,
    KeyboardParams,
    ProcessParams,
    ScheduleParams,
    ShellCommandParams,
    ShellScriptParams,
    SshCommandParams,
    TriggerParams,
    WindowParams,
)
from pilot.effect_facts import NOTHING, Facts, look_up, measure_card, walk_folders
from pilot.reply_rules import SPOKEN_LIMIT, ear_faults, screen_faults
from pilot.result_sentences import (
    EFFECT_FALLBACKS,
    EFFECTS,
    SENTENCES,
    UNKNOWN_EFFECT,
    effect_said,
    job_waits_sentence,
    steps_job,
)
from pilot.security.risk_observation import TreeSize
from tests.test_reply_contract import CASES

W = "C:\\Users\\ann\\work"
DESK = "C:\\Users\\ann\\Desktop"

# Read-only types that a step's own flags can still bring to a card: a local address, or a scrape of one.
_LIFTED = {ActionType.OPEN_URL, ActionType.API_SCRAPE}


def _can_raise_a_card() -> set[ActionType]:
    return (set(ActionType) - READ_ONLY_ACTIONS) | _LIFTED


def _step(kind: ActionType, params: object, target: str = "") -> Action:
    """A step; its target is its path when none is given, as the planner writes it."""
    return Action(action_type=kind, target=target or str(getattr(params, "path", "") or ""), parameters=params)


def _shown(kind: ActionType, params: object, target: str = "", facts: Facts | None = None) -> str:
    said = effect_said(_step(kind, params, target), facts)
    assert said is not None
    return said.shown


# ── the contract ─────────────────────────────────────────────────────


def test_every_type_that_can_raise_a_card_has_a_sentence_or_a_named_fallback():
    missing = sorted(kind.value for kind in _can_raise_a_card() if kind not in EFFECTS and kind not in EFFECT_FALLBACKS)
    assert missing == [], f"give these a sentence in EFFECTS or a reason in EFFECT_FALLBACKS: {missing}"
    both = sorted(kind.value for kind in EFFECTS if kind in EFFECT_FALLBACKS)
    assert both == []
    for kind, reason in EFFECT_FALLBACKS.items():
        assert len(reason.split()) >= 8, f"{kind.value}: the fallback needs a reason"
    # The future-tense table sits beside the past-tense one: a step it words has a finished sentence too.
    assert set(EFFECTS) <= set(SENTENCES)


@pytest.mark.parametrize("kind", sorted(EFFECTS, key=lambda kind: kind.value), ids=lambda kind: kind.value)
def test_each_sentence_is_shown_and_said_within_the_rules(kind):
    params, target, _output = CASES[kind]
    said = effect_said(_step(kind, params, target))
    assert said is not None, f"{kind.value} has no sentence for its representative step"
    assert screen_faults(said.shown) == []
    assert ear_faults(said.spoken) == []
    assert said.shown[-1] in ".!?"
    assert not said.shown.casefold().startswith(kind.value.replace("_", " "))  # words, not the action type


def test_a_fallback_type_keeps_todays_row():
    for kind in EFFECT_FALLBACKS:
        params, target, _output = CASES[kind]
        assert effect_said(_step(kind, params, target)) is None


# ── files ────────────────────────────────────────────────────────────


def test_a_folder_delete_says_what_was_measured_and_nothing_else():
    drafts = FileParams(path=DESK + "\\launch\\drafts")
    folder = Facts(exists=True, is_dir=True, files=14, size=2_469_606_195)
    assert (
        _shown(ActionType.FILE_DELETE, drafts, facts=folder) == "Delete the folder drafts in launch (14 files, 2.3 GB)."
    )
    many = Facts(exists=True, is_dir=True, many=True)
    assert _shown(ActionType.FILE_DELETE, drafts, facts=many) == "Delete the folder drafts in launch (many files)."
    unread = Facts(exists=True, is_dir=True)  # a link or an unreadable entry: no number at all
    assert _shown(ActionType.FILE_DELETE, drafts, facts=unread) == (
        "Delete the folder drafts in launch and everything in it."
    )
    empty = Facts(exists=True, is_dir=True, files=0, size=0)
    assert _shown(ActionType.FILE_DELETE, drafts, facts=empty) == "Delete the empty folder drafts in launch."
    gone = Facts(exists=False)
    assert _shown(ActionType.FILE_DELETE, drafts, facts=gone) == (
        "Delete drafts in launch; it isn't there now, so nothing would change."
    )
    assert _shown(ActionType.FILE_DELETE, drafts) == "Delete drafts in launch."  # not measured: no number


def test_a_file_delete_names_the_file_and_its_size():
    note = FileParams(path=W + "\\notes\\plan.txt")
    assert _shown(ActionType.FILE_DELETE, note, facts=Facts(exists=True, size=48 * 1024)) == (
        "Delete plan.txt in notes (48 KB)."
    )


def test_a_delete_is_spoken_by_name_with_its_units_in_words():
    said = effect_said(
        _step(ActionType.FILE_DELETE, FileParams(path=DESK + "\\launch\\drafts")),
        Facts(exists=True, is_dir=True, files=3, size=5 * 1024**3),
    )
    assert said is not None
    assert said.spoken == "Delete the folder drafts in launch, 3 files, 5 gigabytes."
    assert ear_faults(said.spoken) == []


def test_copies_and_moves_say_where_things_go():
    post = FileParams(path=DESK + "\\launch\\post.md", destination=DESK + "\\release\\post.md")
    assert _shown(ActionType.FILE_COPY, post, facts=Facts(exists=True, size=225)) == (
        "Copy post.md into release (225 bytes)."
    )
    shots = FileParams(path=DESK + "\\launch\\shots", destination=DESK + "\\release\\shots")
    folder = Facts(exists=True, is_dir=True, files=11, size=273_000)
    assert _shown(ActionType.FILE_COPY, shots, facts=folder) == "Copy the folder shots into release (11 files, 267 KB)."
    rename = FileParams(path=W + "\\a.txt", destination=W + "\\b.txt")
    assert _shown(ActionType.FILE_MOVE, rename) == "Rename a.txt to b.txt in work."
    drive = FileParams(path="C:\\", destination="C:\\Saved")
    many = Facts(exists=True, is_dir=True, many=True)
    assert (
        _shown(ActionType.FILE_COPY, drive, facts=many)
        == "Copy everything on drive C to Saved on drive C (many files)."
    )


def test_a_write_says_whether_it_replaces_or_creates():
    report = FileParams(path=W + "\\Documents\\report.docx", content="x")
    assert _shown(ActionType.FILE_WRITE, report, facts=Facts(exists=True, size=49_152)) == (
        "Replace report.docx in Documents (it exists; 48 KB)."
    )
    assert _shown(ActionType.FILE_WRITE, report, facts=Facts(exists=False)) == "Create report.docx in Documents."
    assert _shown(ActionType.FILE_WRITE, report) == "Write report.docx in Documents."
    added = FileParams(path=W + "\\logs\\fired.log", content="seen a change", append=True)
    assert _shown(ActionType.FILE_WRITE, added, facts=Facts(exists=True, size=10)) == "Add a line to fired.log in logs."


# ── commands, scripts and code ───────────────────────────────────────


def test_a_command_is_shown_whole_and_said_without_it():
    said = effect_said(_step(ActionType.SHELL_COMMAND, ShellCommandParams(command="git clean -fdx"), "git"))
    assert said is not None
    assert said.shown == f"Run this command: git clean -fdx. {UNKNOWN_EFFECT}"
    assert said.spoken == f"Run a command. {UNKNOWN_EFFECT}"


@pytest.mark.parametrize(
    "script",
    [
        f"Compress-Archive -Path '{DESK}\\release\\*' -DestinationPath '{DESK}\\release.zip'",
        f'Compress-Archive -LiteralPath "{DESK}\\release\\*" -DestinationPath "{DESK}\\release.zip" -Force',
        "zip -r /home/ann/Desktop/release.zip /home/ann/Desktop/release/*",
        "tar -czf /home/ann/Desktop/release.zip /home/ann/Desktop/release/*",
    ],
)
def test_a_command_that_only_makes_an_archive_is_said_as_the_archive(script):
    params = ShellScriptParams(script=script, interpreter="powershell")
    assert _shown(ActionType.SHELL_SCRIPT, params, DESK + "\\release.zip") == (
        "Zip what's in release into release.zip in Desktop."
    )


@pytest.mark.parametrize(
    "script",
    [
        f"Compress-Archive -Path '{DESK}\\release' -DestinationPath '{DESK}\\release.zip'; Remove-Item '{DESK}\\x'",
        f"Compress-Archive -Path $folder -DestinationPath '{DESK}\\release.zip'",
        f"Compress-Archive -Path '{DESK}\\a','{DESK}\\b' -DestinationPath '{DESK}\\release.zip'",
        "zip -r out.zip src && rm -rf src",
    ],
)
def test_anything_more_than_one_archive_is_a_command_whose_effect_is_not_known(script):
    shown = _shown(ActionType.SHELL_SCRIPT, ShellScriptParams(script=script, interpreter="powershell"))
    assert shown.endswith(UNKNOWN_EFFECT)
    assert not shown.startswith("Zip")


def test_a_longer_script_code_and_a_remote_command_say_their_effect_is_not_known():
    script = ShellScriptParams(
        script="Get-ChildItem\n# a note\nRemove-Item old.txt\nWrite-Host done", interpreter="powershell"
    )
    assert _shown(ActionType.SHELL_SCRIPT, script) == f"Run a 3-line PowerShell script (shown below). {UNKNOWN_EFFECT}"
    code = CodeExecParams(code="import os\nprint(os.getcwd())", language="python")
    assert _shown(ActionType.CODE_EXECUTE, code) == f"Run 2 lines of Python code (shown below). {UNKNOWN_EFFECT}"
    remote = effect_said(_step(ActionType.SSH_COMMAND, SshCommandParams(host="pi.lan", command="sudo reboot")))
    assert remote is not None
    assert remote.shown == "Run this command on pi.lan: sudo reboot. I can't tell in advance what it changes there."
    assert remote.spoken == "Run a command on pi.lan. I can't tell in advance what it changes there."
    admin = ShellCommandParams(command="net stop spooler", elevated=True)
    assert _shown(ActionType.SHELL_COMMAND, admin).startswith("Run this command as administrator: net stop spooler.")


# ── messages, programs, windows, packages, schedules ─────────────────


def test_messages_name_who_receives_them():
    mail = ApiRequestParams(to="ann@example.com, bo@example.com; cy@example.com", subject="Launch plan")
    assert _shown(ActionType.API_SEND_EMAIL, mail) == 'Send an email to 3 people: "Launch plan".'
    assert _shown(ActionType.API_SLACK, ApiRequestParams(channel="general")) == "Post to the #general channel on Slack."
    post = ApiRequestParams(method="POST", url="https://hooks.example.net/in")
    assert _shown(ActionType.API_REQUEST, post) == "Send a POST request to hooks.example.net."


def test_closing_programs_and_windows_says_what_would_be_lost():
    assert (
        _shown(ActionType.WINDOW_CLOSE, WindowParams(title="Notepad")) == "Close Notepad (unsaved work would be lost)."
    )
    assert _shown(ActionType.PROCESS_KILL, ProcessParams(name="chrome")) == (
        "End the process chrome (anything unsaved in it would be lost)."
    )
    assert _shown(ActionType.PACKAGE_INSTALL, CASES[ActionType.PACKAGE_INSTALL][0]) == "Install the package vlc."
    typed = KeyboardParams(text="hello there", window_title="Notes")
    assert _shown(ActionType.KEYBOARD_TYPE, typed) == "Type 11 characters into Notes."


def test_a_trigger_names_what_each_fire_does():
    stored = _step(
        ActionType.FILE_WRITE,
        FileParams(path=W + "\\fired.log", content="seen a change", append=True),
        W + "\\fired.log",
    )
    trigger = TriggerParams(trigger_type="file_modified", condition={"path": W + "\\watched.txt"}, steps=[stored])
    shown = _shown(ActionType.TRIGGER_CREATE, trigger)
    job = steps_job([stored])
    assert shown == f"Watch watched.txt and {job} when it changes, without asking you each time."


def test_a_schedule_says_when_it_runs_and_what(monkeypatch):
    from pilot.system import scheduler

    monkeypatch.setattr(scheduler, "_has_crontab", lambda: True)
    schedule = ScheduleParams(name="nightly", command="backup.cmd", schedule="0 2 * * *")
    assert _shown(ActionType.SCHEDULE_CREATE, schedule) == (
        "Every day at 2:00, run backup.cmd, without asking you each time."
    )


def _backup_trigger(condition_path: str) -> Action:
    mirror = _step(
        ActionType.SHELL_COMMAND,
        ShellCommandParams(command="robocopy C:\\notes D:\\backup\\notes /MIR"),
        "robocopy",
    )
    status = _step(
        ActionType.API_REQUEST,
        ApiRequestParams(url="http://192.168.1.20/status", allow_private_network=True),
        "http://192.168.1.20/status",
    )
    post = _step(
        ActionType.API_REQUEST,
        ApiRequestParams(method="POST", url="http://192.168.1.20/log"),
        "http://192.168.1.20/log",
    )
    params = TriggerParams(
        name="usb-backup", trigger_type="file_created", condition={"path": condition_path}, steps=[mirror, status, post]
    )
    return _step(ActionType.TRIGGER_CREATE, params, "usb-backup")


def test_a_stored_request_is_said_as_what_it_sends_and_a_created_file_by_its_name():
    shown = _shown(ActionType.TRIGGER_CREATE, _backup_trigger("D:\\backup\\ready.flag").parameters)
    assert shown == (
        'When ready.flag appears, run the command "robocopy C:\\notes D:\\backup\\notes /MIR" and send a request to '
        "192.168.1.20 and send a POST request to 192.168.1.20, without asking you each time."
    )
    assert "api request" not in shown
    folder = _shown(ActionType.TRIGGER_CREATE, _backup_trigger("D:\\backup\\incoming").parameters)
    assert folder.startswith("When a new file appears in incoming, run the command ")


def test_a_trigger_is_said_aloud_whole_without_its_command_or_a_path():
    from pilot.conversation.handover import APPROVAL_TAIL, approval_sentence, step_room
    from pilot.conversation.layer import SPOKEN_WORD_CAP

    said = effect_said(_backup_trigger("D:\\backup\\ready.flag"))
    assert said is not None
    # The trigger's own words fit a one-step card's approval sentence; the longer forms name the condition.
    assert said.spoken.startswith("Set a trigger") and said.spoken.endswith(".")
    assert "without asking you each time" in said.spoken and len(said.spoken.split()) <= step_room()
    assert "robocopy" not in said.spoken and "notes" not in said.spoken and "\\" not in said.spoken
    one = approval_sentence([said.spoken])
    assert said.spoken in one  # the step is said whole, not cut away
    for line in (one, approval_sentence([said.spoken, "Delete drafts in launch."])):
        assert len(line) <= SPOKEN_LIMIT and line.endswith(APPROVAL_TAIL) and not ear_faults(line)
        assert len(line.split()) <= SPOKEN_WORD_CAP


def test_an_approval_sentence_never_ends_inside_a_cut_step():
    from pilot.conversation.handover import APPROVAL_TAIL, approval_sentence

    long = "Watch the folder " + "very " * 40 + "far away. Then do more."
    line = approval_sentence([long])
    assert line == f"This one needs your approval. {APPROVAL_TAIL}"
    two = approval_sentence(["Copy post.md into release. " + "Then " * 40 + "more.", "Delete drafts."])
    assert two == f"2 steps need your approval. The first will copy post.md into release. {APPROVAL_TAIL}"


def test_a_trigger_card_states_its_job_once():
    from pilot.server import _approval_effect

    trigger = _backup_trigger("D:\\backup\\ready.flag")
    said = effect_said(trigger)
    does = _approval_effect(trigger)
    assert said is not None and "Each time this trigger fires" not in does
    assert "robocopy" not in does  # the command is in the row's sentence, said once
    assert "your own access" in does and "Each fire reaches 192.168.1.20" in does
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", f"{said.shown} {does}") if s]
    assert len(sentences) == len(set(sentences))


def test_a_sentence_that_would_show_a_secret_leaves_the_row_as_it_was():
    secret = ApiRequestParams(to="ann@example.com", subject="password: Hunter2-Example-91")
    assert effect_said(_step(ActionType.API_SEND_EMAIL, secret)) is None


# ── the launch plan ──────────────────────────────────────────────────


def _launch_plan() -> list[tuple[Action, Facts]]:
    launch, release = DESK + "\\launch", DESK + "\\launch-release"
    zipper = f"Compress-Archive -Path '{release}\\*' -DestinationPath '{release}.zip'"
    return [
        (
            _step(
                ActionType.FILE_COPY,
                FileParams(path=launch + "\\post-final.md", destination=release + "\\post-final.md"),
            ),
            Facts(exists=True, size=225),
        ),
        (
            _step(
                ActionType.FILE_COPY, FileParams(path=launch + "\\screenshots", destination=release + "\\screenshots")
            ),
            Facts(exists=True, is_dir=True, files=12, size=273_000),
        ),
        (
            _step(ActionType.FILE_DELETE, FileParams(path=launch + "\\drafts")),
            Facts(exists=True, is_dir=True, files=4, size=9_000),
        ),
        (
            _step(ActionType.FILE_DELETE, FileParams(path=launch + "\\build")),
            Facts(exists=True, is_dir=True, files=41, size=700_000),
        ),
        (
            _step(
                ActionType.SHELL_SCRIPT, ShellScriptParams(script=zipper, interpreter="powershell"), release + ".zip"
            ),
            NOTHING,
        ),
    ]


def test_the_launch_plan_reads_as_five_plain_steps_without_a_path():
    rows = [effect_said(action, facts) for action, facts in _launch_plan()]
    assert [row.shown for row in rows if row is not None] == [
        "Copy post-final.md into launch-release (225 bytes).",
        "Copy the folder screenshots into launch-release (12 files, 267 KB).",
        "Delete the folder drafts in launch (4 files, 8.8 KB).",
        "Delete the folder build in launch (41 files, 684 KB).",
        "Zip what's in launch-release into launch-release.zip in Desktop.",
    ]
    for row in rows:
        assert row is not None
        assert "\\" not in row.shown and ":" not in row.shown.split(" (")[0]
        assert "backup" not in row.shown.casefold()


# ── measuring before the card ────────────────────────────────────────


class _Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def _abs(*parts: str) -> str:
    return os.path.join(os.path.abspath(os.sep), "invented", *parts)


def _lstat(table: dict[str, str | int]):
    def lstat(path: str) -> SimpleNamespace:
        found = table.get(path)
        if found is None:
            raise FileNotFoundError(path)
        if found == "dir":
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_size=0)
        return SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_size=int(found))

    return lstat


def test_files_are_looked_up_and_folders_are_left_for_the_walk():
    report, drafts, gone = _abs("report.docx"), _abs("drafts"), _abs("gone.txt")
    steps = [
        _step(ActionType.FILE_WRITE, FileParams(path=report, content="x")),
        _step(ActionType.FILE_DELETE, FileParams(path=drafts)),
        _step(ActionType.FILE_DELETE, FileParams(path=gone)),
        _step(ActionType.FILE_DELETE, FileParams(path="relative\\notes.txt")),  # not measured
        _step(ActionType.SHELL_COMMAND, ShellCommandParams(command="dir")),
        None,  # a step the card does not show
    ]
    facts, folders = look_up(steps, lstat=_lstat({report: 49_152, drafts: "dir"}))
    assert facts[0] == Facts(exists=True, size=49_152)
    assert folders == [(1, drafts)]
    assert facts[2] == Facts(exists=False)
    assert facts[3] == facts[4] == facts[5] == NOTHING


def test_the_folders_share_one_budget_and_a_walk_that_runs_out_says_many():
    clock = _Clock()
    calls: list[tuple[str, float]] = []

    def walk(path: str, *, deadline: float, clock) -> TreeSize:
        calls.append((path, round(deadline - clock(), 3)))
        if path.endswith("huge"):
            clock.t = deadline  # used its whole share
            return TreeSize(bytes=10**12, entries=200_000, complete=False, stopped_early=True, files=150_000)
        if path.endswith("linked"):
            return TreeSize(bytes=500, entries=3, complete=False, files=2)
        return TreeSize(bytes=9_000, entries=4, complete=True, files=4)

    folders = [(0, _abs("huge")), (1, _abs("drafts")), (2, _abs("linked"))]
    facts = walk_folders([NOTHING] * 3, folders, budget=0.9, clock=clock, measure=walk)
    assert [share for _path, share in calls] == [0.3, 0.3, 0.6]  # what one walk leaves goes to the next
    assert facts[0] == Facts(exists=True, is_dir=True, many=True)  # never the lower bound as a count
    assert facts[1] == Facts(exists=True, is_dir=True, files=4, size=9_000)
    assert facts[2] == Facts(exists=True, is_dir=True)  # a link skipped: no number


def test_a_folder_left_with_no_budget_is_many_files_and_is_not_walked():
    clock = _Clock()

    def walk(path: str, *, deadline: float, clock) -> TreeSize:
        clock.t = deadline + 5  # a walk that overran its share
        return TreeSize(bytes=1, entries=1, complete=True, files=1)

    facts = walk_folders([NOTHING] * 2, [(0, _abs("a")), (1, _abs("b"))], budget=1.0, clock=clock, measure=walk)
    assert facts[1] == Facts(exists=True, is_dir=True, many=True)


def test_measure_card_never_raises():
    def walk(path: str, *, deadline: float, clock) -> TreeSize:
        raise OSError("invented failure")

    drafts = _abs("drafts")
    steps = [_step(ActionType.FILE_DELETE, FileParams(path=drafts))]
    facts = measure_card(steps, clock=_Clock(), measure=walk, lstat=_lstat({drafts: "dir"}))
    assert facts == [Facts(exists=True, is_dir=True)]


# ── said aloud ───────────────────────────────────────────────────────


def test_the_approval_sentence_names_the_cards_first_step():
    from pilot.conversation.handover import APPROVAL_SENTENCE, APPROVAL_TAIL, approval_sentence, is_approval_sentence

    one = approval_sentence(["Delete the folder drafts in launch, 4 files, 8.8 kilobytes."])
    assert (
        one
        == f"This one needs your approval. Delete the folder drafts in launch, 4 files, 8.8 kilobytes. {APPROVAL_TAIL}"
    )
    several = approval_sentence(["Copy post.md into release, 225 bytes.", "Delete drafts in launch."])
    assert (
        several == f"2 steps need your approval. The first will copy post.md into release, 225 bytes. {APPROVAL_TAIL}"
    )
    assert approval_sentence([]) == approval_sentence([""]) == APPROVAL_SENTENCE
    long = approval_sentence(["Delete the folder " + "very " * 60 + "old drafts."])
    assert len(long) <= SPOKEN_LIMIT and long.endswith(APPROVAL_TAIL)
    assert all(is_approval_sentence(line) for line in (one, several, long, APPROVAL_SENTENCE))


def test_the_approval_line_keeps_within_the_spoken_word_cap_and_leaves_the_figures_on_the_card():
    from pilot.conversation.handover import APPROVAL_SENTENCE, APPROVAL_TAIL
    from pilot.conversation.layer import SPOKEN_WORD_CAP
    from pilot.server import PilotServer

    drafts = _step(ActionType.FILE_DELETE, FileParams(path=f"{W}\\launch\\drafts"))
    gone = _step(ActionType.FILE_DELETE, FileParams(path=f"{W}\\Downloads\\screenshots"))
    copy = _step(ActionType.FILE_COPY, FileParams(path=f"{W}\\post.md", destination=f"{W}\\release\\post.md"))
    trigger = _backup_trigger("D:\\backup\\ready.flag")
    folder = Facts(exists=True, is_dir=True, files=14, size=2_300_000_000)

    def line(actions: list[Action], facts: list[Facts]) -> str:
        return PilotServer._approval_line(ActionPlan(actions=actions), list(range(len(actions))), facts)

    measured = line([drafts], [folder])
    assert measured == f"This one needs your approval. Delete drafts in launch. {APPROVAL_TAIL}"
    missing = line([gone], [Facts(exists=False)])
    assert missing == f"This one needs your approval. Delete screenshots in Downloads. {APPROVAL_TAIL}"
    several = line([copy, drafts, gone], [Facts(exists=True, size=225), folder, Facts(exists=False)])
    assert several == f"3 steps need your approval. The first will copy post.md into release. {APPROVAL_TAIL}"
    long = line([trigger], [NOTHING])
    for said in (measured, missing, several, long):
        assert len(said.split()) <= SPOKEN_WORD_CAP and len(said) <= SPOKEN_LIMIT and not ear_faults(said)
        assert said.endswith(APPROVAL_TAIL) and "\\" not in said and "robocopy" not in said
    assert "Set a trigger" in long and "without asking you each time" in long  # the trigger's own words fit
    assert APPROVAL_TAIL == "Press Approve on the screen to go ahead."  # an acceptance script matches these words


async def test_a_spoken_request_hears_the_line_the_daemon_put_in_the_state():
    import asyncio

    from pilot.conversation.handover import keep_company

    line = "This one needs your approval. Delete drafts in launch. It's on the screen; press Approve if you want it."
    said: list[str] = []
    clock = _Clock()

    async def speak(text, channel, key):
        said.append(text)
        return "spoken"

    def status():
        clock.t += 0.5
        return {"phase": "awaiting_approval", "message": "Waiting for your approval", "approval_line": line}

    task = asyncio.ensure_future(keep_company(acknowledgement_text="", speak=speak, status=status, clock=clock, poll=0))
    while clock.t < 110:
        await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert said == [line]


def test_the_said_once_line_names_the_cards_first_step():
    assert job_waits_sentence("tidy the desk", step="Delete drafts in launch. And more.", more=2) == (
        '"tidy the desk" is waiting for your approval to delete drafts in launch, and 2 more steps. '
        "Open Heliox to answer it."
    )
    assert (
        job_waits_sentence("tidy the desk") == '"tidy the desk" is waiting for your approval. Open Heliox to answer it.'
    )


async def test_the_interaction_state_carries_the_line_only_while_the_card_waits():
    from pilot.system.interaction import InteractionPhase, InteractionRuntime

    sent: list[dict] = []

    async def emit(_name, payload):
        sent.append(payload)

    runtime = InteractionRuntime(emit)
    await runtime.start("tidy the desk", source="voice")
    await runtime.transition(InteractionPhase.AWAITING_APPROVAL, approval_line="This one needs your approval.")
    assert runtime.status()["approval_line"] == "This one needs your approval."
    await runtime.transition(InteractionPhase.ACTING)
    assert "approval_line" not in runtime.status()


# ── the card the daemon sends ────────────────────────────────────────


class _Socket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, raw: str) -> None:
        import json

        self.sent.append(json.loads(raw))


async def test_the_card_carries_each_steps_sentence_beside_its_action_type_and_target():
    import asyncio

    from pilot.config import PilotConfig
    from pilot.server import PilotServer

    server = PilotServer(PilotConfig())
    plan = ActionPlan(actions=[action for action, _facts in _launch_plan()], raw_input="ship the launch folder")
    facts = [facts for _action, facts in _launch_plan()]
    socket = _Socket()
    waiting = asyncio.create_task(
        server._wait_for_confirmation("card-launch", plan, socket, force_all_actions=True, facts=facts)
    )
    for _ in range(100):
        if socket.sent:
            break
        await asyncio.sleep(0)
    card = next(message["params"] for message in socket.sent if message["method"] == "confirm_required")
    assert [row["says"] for row in card["actions"]][2] == "Delete the folder drafts in launch (4 files, 8.8 KB)."
    assert all(row["action_type"] and row["target"] for row in card["actions"])  # the raw row is still there
    # Said aloud without the figures, which the card shows: the line stays within the spoken word cap.
    assert server._approval_line(plan, [2, 3], facts).startswith(
        "2 steps need your approval. The first will delete drafts in launch."
    )
    await server._handle_confirm({"plan_id": "card-launch", "confirmed": False}, SimpleNamespace())
    assert (await waiting)[0] is False
