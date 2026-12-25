"""One schedule form on every system: its words, its translation and reading back, and what is refused.

Everything the scheduler module would run is a fake that keeps what it was given: no test reaches the real Task
Scheduler, launchd or crontab, and files go under tmp_path only.
"""

from __future__ import annotations

import base64
import json
import plistlib
import re
import shlex
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree

import pytest

from pilot.actions import Action, ActionPlan, ActionResult, ActionType, ScheduleParams
from pilot.agents.executor import Executor
from pilot.agents.left_out import steps_left_out
from pilot.agents.planner import Planner, _schedule_refused
from pilot.agents.verifier import Verifier
from pilot.config import PilotConfig
from pilot.conversation.handover import APPROVAL_SENTENCE, approval_sentence
from pilot.conversation.layer import SPOKEN_WORD_CAP
from pilot.failure_sentences import failure_sentence, is_final
from pilot.result_sentences import effect_said, step_said
from pilot.security.validator import ActionValidator
from pilot.system import schedule_form, scheduler
from pilot.system.platform_detect import Platform

NOW = datetime(2026, 12, 24, 10, 30)
SYSTEMS = [Platform.WINDOWS, Platform.MACOS, Platform.LINUX]

# (the form, its words, the crontab timing, the launchd keys)
FORMS = [
    (
        {"every": "once", "date": "2099-01-16", "at": "09:00"},
        "once on Friday 16 January 2099 at 9:00",
        "0 9 16 1 *",
        {"StartCalendarInterval": {"Hour": 9, "Minute": 0, "Month": 1, "Day": 16}},
    ),
    ({"every": "minutes", "count": 1}, "every minute", "* * * * *", {"StartInterval": 60}),
    ({"every": "minutes", "count": 30}, "every 30 minutes", "*/30 * * * *", {"StartInterval": 1800}),
    ({"every": "hours", "count": 1}, "every hour", "0 * * * *", {"StartInterval": 3600}),
    ({"every": "hours", "count": 2}, "every 2 hours", "0 */2 * * *", {"StartInterval": 7200}),
    (
        {"every": "day", "at": "21:05"},
        "every day at 21:05",
        "5 21 * * *",
        {"StartCalendarInterval": {"Hour": 21, "Minute": 5}},
    ),
    (
        {"every": "week", "on": ["monday", "tuesday", "wednesday", "thursday", "friday"], "at": "09:00"},
        "every weekday at 9:00",
        "0 9 * * 1,2,3,4,5",
        {"StartCalendarInterval": [{"Hour": 9, "Minute": 0, "Weekday": day} for day in (1, 2, 3, 4, 5)]},
    ),
    (
        {"every": "week", "on": ["wednesday", "sunday"], "at": "18:05"},
        "every Wednesday and Sunday at 18:05",
        "5 18 * * 0,3",
        {
            "StartCalendarInterval": [
                {"Hour": 18, "Minute": 5, "Weekday": 3},
                {"Hour": 18, "Minute": 5, "Weekday": 0},
            ]
        },
    ),
    (
        {"every": "month", "day": 15, "at": "06:00"},
        "on day 15 of every month at 6:00",
        "0 6 15 * *",
        {"StartCalendarInterval": {"Hour": 6, "Minute": 0, "Day": 15}},
    ),
    (
        {"every": "month", "day": 31, "at": "06:00"},
        "on day 31 of every month at 6:00, skipping months without a day 31",
        "0 6 31 * *",
        {"StartCalendarInterval": {"Hour": 6, "Minute": 0, "Day": 31}},
    ),
]


class FakeSystem:
    """schtasks, the Task Scheduler service, launchctl and crontab, keeping what they are given. Their messages are
    in German: nothing Heliox decides may come from them."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.crontab: str | None = None
        self.crontab_error = ""
        self.tasks: dict[str, str] = {}
        self.loaded: set[str] = set()
        self.calls: list[list[str]] = []
        self.fail_change = ""

    async def run(self, args, **_kwargs):
        args = list(args)
        self.calls.append(args)
        program, *rest = args
        if program == "crontab":
            if rest == ["-e"]:  # the editor changes nothing; a crontab that cannot be read never reaches it
                assert _kwargs["env"]["EDITOR"] == _kwargs["env"]["VISUAL"] == "true"
                return (1, "", self.crontab_error) if self.crontab_error else (0, "", "Keine Änderungen")
            if rest == ["-l"]:
                if self.crontab_error:
                    return 1, "", self.crontab_error
                return (1, "", "keine Crontab für diese Person") if self.crontab is None else (0, self.crontab, "")
            if self.fail_change:
                return 1, "", self.fail_change
            self.crontab = Path(rest[0]).read_text(encoding="utf-8")
            return 0, "", ""
        if program == "launchctl":
            verb, *what = rest
            if verb == "list":
                if what:
                    return (0, "", "") if what[0] in self.loaded else (113, "", "Der Dienst wurde nicht gefunden")
                return 0, "PID\tStatus\tLabel\n" + "\n".join(f"-\t0\t{label}" for label in sorted(self.loaded)), ""
            label = Path(what[0]).name.removesuffix(".plist")
            if verb == "unload":
                self.loaded.discard(label)
                return 0, "", ""
            if self.fail_change:
                return 1, "", self.fail_change
            self.loaded.add(label)
            return 0, "", ""
        assert program == "schtasks", args
        if rest[0] == "/create":
            if self.fail_change:
                return 1, "", self.fail_change
            if rest[2] in self.tasks and "/f" not in rest:
                return 1, "", "WARNUNG: Der Aufgabenname ist bereits vorhanden."
            self.tasks[rest[2]] = Path(rest[4]).read_text(encoding="utf-16")
            return 0, "SUCCESS", ""
        if rest[0] == "/delete":
            self.tasks.pop(rest[2])
            return 0, "SUCCESS", ""
        raise AssertionError(f"Heliox reads nothing from {args}")

    def _facts(self, name: str) -> dict:
        root = ElementTree.fromstring(re.sub(r"^<\?xml[^>]*\?>", "", self.tasks[name].strip()))
        space = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        path = root.findtext(".//t:Command", namespaces=space)
        arguments = root.findtext(".//t:Arguments", default="", namespaces=space)
        actions = [{"path": path, "arguments": arguments}]
        return {
            "found": True,
            "name": name,
            "actions": actions,
            "xml": self.tasks[name],
            "next": "2026-12-25T09:00:00",
        }

    async def powershell(self, script, *, values, **_kwargs):
        for value in values.values():
            assert str(value) not in script or value == "Heliox OS"
        if "source" in values:
            others = [name for name, xml in self.tasks.items() if values["source"] not in xml]
            answer = {
                "tasks": [self._facts(name) for name in self.tasks if name not in others],
                "others": [
                    *({"name": f"\\{name}", "state": 3, "next": "1899-12-30T00:00:00"} for name in others),
                    {"name": "\\Vendor\\Updater", "state": 1, "next": "2027-02-01T03:04:00"},
                ],
            }
        else:
            answer = self._facts(values["name"]) if values["name"] in self.tasks else {"found": False}
        return 0, base64.b64encode(json.dumps(answer).encode()).decode(), ""


@pytest.fixture
def system(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    fake = FakeSystem(tmp_path / "LaunchAgents")
    monkeypatch.setattr(scheduler, "run_command", fake.run)
    monkeypatch.setattr(scheduler, "run_powershell", fake.powershell)
    monkeypatch.setattr(scheduler, "_launch_agent_path", lambda name: str(fake.folder / f"{name}.plist"))
    monkeypatch.setattr(scheduler, "_has_crontab", lambda: True)

    monkeypatch.setattr(scheduler, "_cron_process", lambda: True)

    def on(platform: Platform) -> FakeSystem:
        monkeypatch.setattr(scheduler, "CURRENT_PLATFORM", platform)
        return fake

    return on


def _action(schedule, name: str = "nightly", command: str = "backup.cmd --full") -> Action:
    return Action(
        action_type=ActionType.SCHEDULE_CREATE,
        target=name,
        parameters=ScheduleParams(name=name, command=command, schedule=schedule),
    )


def _changes(fake: FakeSystem) -> list[list[str]]:
    return [call for call in fake.calls if call[1] not in {"-l", "-e", "list"}]


# ── each form on each system, read back into the same form ──


@pytest.mark.parametrize("platform", SYSTEMS)
@pytest.mark.parametrize(("form", "said", "_cron", "_keys"), FORMS)
async def test_each_form_is_set_and_read_back_as_the_same_form(system, platform, form, said, _cron, _keys):
    system(platform)
    output = await scheduler.schedule_create("nightly", "backup.cmd --full", form, now=NOW)
    observed = await scheduler.observe_schedule("nightly")
    assert observed is not None and observed.form == form and observed.loaded
    assert schedule_form.words(form) == said
    assert ("Next run: " in output) is (platform == Platform.WINDOWS)  # only Task Scheduler says it

    result = ActionResult(action=_action(form), success=True, output=output)
    verification = await Verifier(MagicMock()).verify(ActionPlan(actions=[result.action]), [result])
    assert verification.passed, verification.details
    listed = await scheduler.schedule_list()
    assert f"- nightly: {said}, run backup.cmd --full" in listed.splitlines()[1]


@pytest.mark.parametrize(("form", "_said", "cron", "keys"), FORMS)
async def test_each_form_in_the_crontab_and_the_property_list(system, form, _said, cron, keys):
    fake = system(Platform.LINUX)
    await scheduler.schedule_create("nightly", "backup.sh --full", form, now=NOW)
    line = fake.crontab.strip()
    assert line.startswith(f"{cron} ") and line.endswith("backup.sh --full # pilot-task:nightly")

    system(Platform.MACOS)
    await scheduler.schedule_create("nightly", "backup.sh --full", form, now=NOW)
    written = plistlib.loads((fake.folder / "com.pilot.nightly.plist").read_bytes())
    assert {key: value for key, value in written.items() if key.startswith("Start")} == keys
    assert written["ProgramArguments"][-2:] == ["backup.sh", "--full"]


def _trigger(form) -> str:
    return re.search(r"<Triggers>(.*)</Triggers>", scheduler._windows_definition("a.exe", form, NOW)).group(1)


def test_the_windows_definition_of_each_kind():
    assert _trigger({"every": "once", "date": "2027-01-15", "at": "09:00"}) == (
        "<TimeTrigger><StartBoundary>2027-01-15T09:00:00</StartBoundary><Enabled>true</Enabled></TimeTrigger>"
    )
    assert "<Interval>PT45M</Interval>" in _trigger({"every": "minutes", "count": 45})
    assert "<StartBoundary>2026-12-24T00:00:00</StartBoundary>" in _trigger({"every": "hours", "count": 2})
    assert "<DaysOfWeek><Monday /><Friday /></DaysOfWeek><WeeksInterval>1</WeeksInterval>" in _trigger(
        {"every": "week", "on": ["monday", "friday"], "at": "18:05"}
    )
    monthly = _trigger({"every": "month", "day": 31, "at": "06:00"})
    assert "<Day>31</Day>" in monthly and monthly.count(" />") == 12
    whole = scheduler._windows_definition("a.exe", {"every": "day", "at": "09:00"}, NOW)
    assert "<LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel>" in whole


@pytest.mark.parametrize(
    "change",
    [
        ("<Enabled>true</Enabled><Sch", "<Enabled>false</Enabled><Sch"),
        ("<DaysInterval>1<", "<DaysInterval>2<"),
        ("T09:00:00<", "T09:00:00Z<"),
        ("</StartBoundary>", "</StartBoundary><EndBoundary>2027-01-01T00:00:00</EndBoundary>"),
        ("</Triggers>", "<LogonTrigger /></Triggers>"),
    ],
)
def test_a_windows_timing_no_form_says_is_not_read_as_one(change):
    definition = scheduler._windows_definition("a.exe", {"every": "day", "at": "09:00"}, NOW)
    assert scheduler._form_from_windows(definition) == {"every": "day", "at": "09:00"}
    assert change[0] in definition
    assert scheduler._form_from_windows(definition.replace(*change)) is None


@pytest.mark.parametrize(("year", "runs"), [("2026", True), ("2027", False), ("1999", False)])
def test_the_script_of_a_single_run_starts_the_program_in_its_year_only(year, runs):
    """The year comes from a ``date`` given to the shell, so the test means the same on every day."""
    import shutil

    shell = shutil.which("sh")
    if shell is None:
        pytest.skip("no sh on this computer")
    script = 'date() { [ "$*" = "+%Y" ] && echo 2026; }\n' + scheduler._ONCE_SCRIPT
    arguments = [shell, "-c", script, "heliox-once", year, "printf", "%s", "a b; $HOME"]
    said = subprocess.run(arguments, capture_output=True, text=True, timeout=30, check=False)
    assert said.stdout == ("a b; $HOME" if runs else "")


def test_the_shells_own_date_gives_the_year_as_the_script_compares_it():
    import shutil

    shell = shutil.which("sh")
    if shell is None:
        pytest.skip("no sh on this computer")
    said = subprocess.run([shell, "-c", "date +%Y"], capture_output=True, text=True, timeout=30, check=False)
    assert re.fullmatch(r"\d{4}\n", said.stdout)


# ── refusals: before anything changes, with what can be done ──

CAN_DO = (
    "I can do once at a date and time, every so many minutes or hours, or a set time every day, on chosen weekdays or "
    "on one day of each month."
)
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]


@pytest.mark.parametrize(
    ("platform", "schedule", "said"),
    [
        (
            Platform.MACOS,
            {"every": "minutes", "count": 45, "on": WEEKDAYS},
            "I can't schedule 'every 45 minutes on weekdays' on this Mac. I can do every 45 minutes, or weekdays at a "
            "set time.",
        ),
        (
            Platform.LINUX,
            {"every": "minutes", "count": 45, "on": ["sat"]},
            "I can't schedule 'every 45 minutes on Saturdays' on this computer. I can do every 30 minutes or every "
            "hour, or Saturdays at a set time.",
        ),
        (
            Platform.LINUX,
            {"every": "minutes", "count": 45},
            "I can't schedule 'every 45 minutes' on this computer. I can do every 30 minutes or every hour.",
        ),
        (
            Platform.LINUX,
            {"every": "hours", "count": 5},
            "I can't schedule 'every 5 hours' on this computer. I can do every 4 hours or every 6 hours.",
        ),
        (
            Platform.LINUX,
            {"every": "hours", "count": 23},
            "I can't schedule 'every 23 hours' on this computer. I can do every 12 hours.",
        ),
        (
            Platform.WINDOWS,
            {"every": "once", "date": "2026-12-24", "at": "10:30"},
            "I can't schedule something for Thursday 24 December 2026 at 10:30, because that time has passed. Give me "
            "a later date or time.",
        ),
        (Platform.WINDOWS, "@reboot", f"I can't schedule '@reboot' on this computer. {CAN_DO}"),
        (Platform.LINUX, "0 9-17 * * *", f"I can't schedule '0 9-17 * * *' on this computer. {CAN_DO}"),
        (Platform.WINDOWS, "", f"I can't schedule without a time on this computer. {CAN_DO}"),
        (Platform.MACOS, {"every": "login"}, f"I can't schedule that on this Mac. {CAN_DO}"),
    ],
)
async def test_what_a_system_cannot_do_is_refused_before_anything_changes(system, platform, schedule, said):
    fake = system(platform)
    with pytest.raises(ValueError) as refused:
        await scheduler.schedule_create("nightly", "backup.cmd", schedule, now=NOW)
    assert str(refused.value) == said
    assert fake.calls == [] and not fake.folder.exists()


@pytest.mark.parametrize("platform", [Platform.WINDOWS, Platform.MACOS])
async def test_an_uneven_interval_is_exact_where_the_system_can_keep_it(system, platform):
    system(platform)
    await scheduler.schedule_create("nightly", "backup.cmd", {"every": "minutes", "count": 45}, now=NOW)
    assert (await scheduler.observe_schedule("nightly")).form == {"every": "minutes", "count": 45}


@pytest.mark.parametrize(
    "schedule",
    [
        {"every": "day"},
        {"every": "day", "at": "9am"},
        {"every": "day", "at": "24:00"},
        {"every": "day", "at": "09:00", "zone": "UTC"},
        {"every": "day", "at": "09:00\n* * * * * other"},
        {"every": "minutes", "count": 0},
        {"every": "minutes", "count": 1440},
        {"every": "minutes", "count": True},
        {"every": "hours", "count": 24},
        {"every": "week", "on": [], "at": "09:00"},
        {"every": "week", "on": ["mon", "/tn"], "at": "09:00"},
        {"every": "month", "day": 32, "at": "09:00"},
        {"every": "month", "day": "15", "at": "09:00"},
        {"every": "once", "date": "2027-02-30", "at": "09:00"},
        {"every": "once", "date": "01/02/2027", "at": "09:00"},
        {"every": "<Task/>", "at": "09:00"},
        {"every": ["day"], "at": "09:00"},
    ],
)
def test_a_malformed_form_is_kept_as_written_and_refused(schedule):
    assert ScheduleParams(name="n", command="c", schedule=schedule).schedule == schedule
    assert schedule_form.refusal(schedule, cron=False, where="this computer").startswith("I can't schedule that on")


async def test_a_linux_computer_without_crontab_says_so(system, monkeypatch):
    fake = system(Platform.LINUX)
    monkeypatch.setattr(scheduler, "_has_crontab", lambda: False)
    with pytest.raises(ValueError, match="because it has no crontab program. Install cron and ask me again"):
        await scheduler.schedule_create("nightly", "backup.sh", {"every": "day", "at": "09:00"}, now=NOW)
    assert fake.calls == []


# ── hostile names and commands ──


@pytest.mark.parametrize("platform", SYSTEMS)
@pytest.mark.parametrize(
    "name",
    ["", "/tn", "-x", "..", "../../etc/x", "a/b", "\\Microsoft\\Windows\\x", 'a"b', "a\nb", "a\n", "a%b", "a # b",
     "a.", " a", "a$(b)", "a..b", "x" * 65],
)  # fmt: skip
async def test_a_hostile_name_is_refused(system, platform, name):
    fake = system(platform)
    with pytest.raises(ValueError, match="I can't schedule a task with that name"):
        await scheduler.schedule_create(name, "backup.cmd", {"every": "day", "at": "09:00"}, now=NOW)
    assert fake.calls == []


@pytest.mark.parametrize("platform", SYSTEMS)
@pytest.mark.parametrize(
    "command",
    ["", "   ", "a.exe && b.exe", "a | b", "a; b", "a > b", "a < b", "a & b", "a `b`", "a $(b)", 'a "$HOME"', "a $X",
     "a %USERPROFILE%", "a *.tmp", "a\nb", "a\r\n* * * * * b", "a\x00b", 'a "b', "-x", "~/a.sh", 'a "~/b"',
     "X=1 a", "eval 'a; b'", '"" a', "a" * 262],
)  # fmt: skip
async def test_a_command_only_a_shell_understands_is_refused(system, platform, command):
    fake = system(platform)
    with pytest.raises(ValueError, match="I can't schedule"):
        await scheduler.schedule_create("nightly", command, {"every": "day", "at": "09:00"}, now=NOW)
    assert fake.calls == []


# ── the rules a shell command run now obeys ──


@pytest.mark.parametrize("platform", SYSTEMS)
@pytest.mark.parametrize("command", ["robocopy a b", "ROBOCOPY.exe a b", '"/opt/tools/robocopy" a b'])
def test_a_command_the_person_blocked_is_refused_before_the_card(system, platform, command):
    system(platform)
    config = PilotConfig()
    config.restrictions.blocked_commands = ["robocopy"]
    left = steps_left_out(ActionValidator(config), [_action({"every": "day", "at": "09:00"}, command=command)])
    assert left[0].reason == "I can't schedule robocopy, because you have blocked that command in Settings."
    config.restrictions.blocked_commands = ["rob", "copy", ""]
    assert steps_left_out(ActionValidator(config), [_action({"every": "day", "at": "09:00"}, command=command)]) == {}


@pytest.mark.parametrize("platform", SYSTEMS)
async def test_the_handler_asks_again_whether_the_command_is_blocked(system, platform):
    fake = system(platform)
    executor = MagicMock()
    executor._config = PilotConfig()
    executor._config.restrictions.blocked_commands = ["Backup.cmd"]
    with pytest.raises(ValueError, match="I can't schedule Backup.cmd, because you have blocked that command"):
        await Executor._exec_schedule_create(executor, _action({"every": "day", "at": "09:00"}))
    assert fake.calls == []


@pytest.mark.parametrize("platform", SYSTEMS)
@pytest.mark.parametrize("command", ["sudo backup.sh", "/usr/bin/pkexec a", "runas.exe a"])
def test_a_command_that_raises_rights_is_refused(system, platform, command):
    system(platform)
    refused = scheduler.schedule_refusal("nightly", command, {"every": "day", "at": "09:00"}, now=NOW)
    assert refused == (
        "I can't schedule a command that asks for administrator rights. A scheduled task runs with your own."
    )


@pytest.mark.parametrize("platform", SYSTEMS)
def test_an_elevated_command_needs_its_flag_and_dangerous_arguments_mark_the_step(system, platform):
    system(platform)
    validator = ActionValidator(PilotConfig())
    action = _action({"every": "day", "at": "09:00"}, command="rm -rf /srv/cache")
    assert validator.validate_plan(ActionPlan(actions=[action])) == [
        "Action [0]: Elevated command 'rm' requires destructive or root flag"
    ]
    action.destructive = True
    assert validator.validate_plan(ActionPlan(actions=[action])) == []
    assert action.dangerous_flags == ["recursive + force delete"] and action.is_irreversible


async def test_awkward_arguments_reach_the_program_as_they_are(system):
    command = "report --title 'a && b; <c> # 100%' \"it's\""
    arguments = ["report", "--title", "a && b; <c> # 100%", "it's"]
    form = {"every": "day", "at": "09:00"}
    fake = system(Platform.LINUX)
    await scheduler.schedule_create("nightly", command, form, now=NOW)
    entry = fake.crontab.strip().removesuffix(" # pilot-task:nightly")
    assert "\\%" in entry and re.search(r"(?<!\\)%", entry) is None
    assert shlex.split(entry.replace("\\%", "%"))[5:] == arguments
    assert shlex.split((await scheduler.observe_schedule("nightly")).command) == arguments

    system(Platform.MACOS)
    await scheduler.schedule_create("nightly", command, form, now=NOW)
    written = plistlib.loads((fake.folder / "com.pilot.nightly.plist").read_bytes())
    assert written["ProgramArguments"] == arguments

    system(Platform.WINDOWS)
    await scheduler.schedule_create("nightly", '"C:\\My Tools\\r.exe" "a & b" </Exec>'.replace(" </Exec>", ""), form, now=NOW)  # fmt: skip
    assert '<Command>C:\\My Tools\\r.exe</Command><Arguments>"a &amp; b"</Arguments>' in fake.tasks["nightly"]
    created = next(call for call in fake.calls if call[:2] == ["schtasks", "/create"])
    assert created[2:4] == ["/tn", "nightly"] and created[4] == "/xml" and len(created) == 6
    assert not Path(created[5]).exists()  # the definition file is removed


# ── what the system keeps when something fails ──


async def test_a_crontab_that_could_not_be_read_is_never_replaced(system):
    fake = system(Platform.LINUX)
    fake.crontab_error = "crontab: Keine Berechtigung"
    with pytest.raises(RuntimeError, match="Keine Berechtigung"):
        await scheduler.schedule_create("nightly", "backup.sh", {"every": "day", "at": "09:00"}, now=NOW)
    assert _changes(fake) == []


async def test_the_other_lines_of_a_crontab_are_kept(system):
    fake = system(Platform.LINUX)
    fake.crontab = "MAILTO=me\n5 4 * * * own.sh\n0 1 * * * old.sh # pilot-task:nightly\n"
    await scheduler.schedule_create("nightly", "backup.sh", {"every": "day", "at": "09:00"}, now=NOW)
    assert fake.crontab == "MAILTO=me\n5 4 * * * own.sh\n0 9 * * * backup.sh # pilot-task:nightly\n"


async def test_replacing_a_task_on_a_mac_unloads_the_old_timing_first(system):
    fake = system(Platform.MACOS)
    await scheduler.schedule_create("nightly", "a.sh", {"every": "day", "at": "09:00"}, now=NOW)
    before = (fake.folder / "com.pilot.nightly.plist").read_bytes()
    fake.calls.clear()
    await scheduler.schedule_create("nightly", "a.sh", {"every": "day", "at": "10:00"}, now=NOW)
    assert [call[1] for call in fake.calls] == ["unload", "load"]

    (fake.folder / "com.pilot.nightly.plist").write_bytes(before)
    fake.fail_change = "Load failed: 5"
    with pytest.raises(RuntimeError, match="Load failed"):
        await scheduler.schedule_create("nightly", "a.sh", {"every": "day", "at": "11:00"}, now=NOW)
    assert (fake.folder / "com.pilot.nightly.plist").read_bytes() == before
    with pytest.raises(RuntimeError, match="Load failed"):
        await scheduler.schedule_create("other", "a.sh", {"every": "day", "at": "11:00"}, now=NOW)
    assert not (fake.folder / "com.pilot.other.plist").exists()


# ── the cron service ──


def _proc(folder: Path, **processes: str) -> str:
    for number, name in processes.items():
        (folder / number.removeprefix("p")).mkdir(parents=True)
        (folder / number.removeprefix("p") / "comm").write_text(name + "\n", encoding="utf-8")
    (folder / "meminfo").write_text("x", encoding="utf-8")
    return str(folder)


def test_a_cron_daemon_is_seen_among_the_processes(tmp_path):
    assert scheduler._cron_process(_proc(tmp_path / "a", p1="systemd", p42="cron")) is True
    assert scheduler._cron_process(_proc(tmp_path / "b", p1="init", p7="crond")) is True
    assert scheduler._cron_process(_proc(tmp_path / "c", p1="systemd", p7="crontab")) is False
    assert scheduler._cron_process(_proc(tmp_path / "d", p500="bash")) is None  # other people's processes are hidden
    assert scheduler._cron_process(str(tmp_path / "none")) is None


@pytest.mark.parametrize(
    ("process", "systemctl", "running"),
    [
        (True, None, True),
        (None, None, None),
        (False, None, False),  # no systemd on this computer, and no daemon either
        (False, 0, True),
        (False, 3, False),
        (False, 4, False),
        (False, 1, None),
        (False, -1, None),
    ],
)
async def test_whether_cron_runs(monkeypatch, process, systemctl, running):
    run = AsyncMock(return_value=(systemctl, "", "Verbindung zum Bus fehlgeschlagen"))
    monkeypatch.setattr(scheduler, "_cron_process", lambda: process)
    monkeypatch.setattr(scheduler, "_systemd_runs", lambda: systemctl is not None)
    monkeypatch.setattr(scheduler, "run_command", run)
    assert await scheduler.cron_running() is running
    assert run.await_count == (0 if systemctl is None else 1)


@pytest.mark.parametrize(("running", "warned"), [(False, True), (True, False), (None, False)])
async def test_the_entry_is_written_and_the_result_says_cron_is_not_running(system, monkeypatch, running, warned):
    fake = system(Platform.LINUX)
    monkeypatch.setattr(scheduler, "cron_running", AsyncMock(return_value=running))
    form = {"every": "day", "at": "09:00"}
    output = await scheduler.schedule_create("nightly", "backup.cmd --full", form, now=NOW)
    assert "pilot-task:nightly" in fake.crontab
    result = ActionResult(action=_action(form), success=True, output=output)
    said = step_said(result)
    if not warned:
        assert said.shown == "Scheduled nightly: run backup.cmd every day at 9:00."
        return
    assert said.shown == (
        "I wrote nightly to the scheduler: run backup.cmd every day at 9:00. This computer's cron service doesn't seem "
        "to be running, so it won't run until cron is started."
    )
    assert said.spoken == (
        "I wrote nightly to the scheduler, but cron doesn't seem to be running, so it won't run until cron is started."
    )
    assert len(said.spoken.split()) <= SPOKEN_WORD_CAP
    assert (await Verifier(MagicMock()).verify(ActionPlan(actions=[result.action]), [result])).passed


# ── a name something else already has ──

TAKEN = (
    "I can't schedule a task called 'nightly', because {} already has a task with that name that I can't tell is mine, "
    "and I don't replace those. Choose another name, for example 'nightly 2'."
)
DAILY = {"every": "day", "at": "09:00"}


async def test_windows_never_replaces_a_task_without_the_mark(system):
    fake = system(Platform.WINDOWS)
    other = "<Task><RegistrationInfo><Author>Vendor</Author></RegistrationInfo><Triggers /></Task>"
    fake.tasks["nightly"] = other
    with pytest.raises(ValueError) as refused:
        await scheduler.schedule_create("nightly", "backup.cmd", DAILY, now=NOW)
    assert str(refused.value) == TAKEN.format("this computer")
    assert _changes(fake) == [] and fake.tasks["nightly"] == other
    await scheduler.schedule_delete("nightly")  # still removable by its name
    assert fake.tasks == {}


async def test_a_mac_never_replaces_a_file_or_a_label_heliox_did_not_write(system):
    fake = system(Platform.MACOS)
    fake.folder.mkdir()
    path = fake.folder / "com.pilot.nightly.plist"
    program = {"Label": "com.pilot.nightly", "ProgramArguments": ["a.sh"], "StartInterval": 60}
    for foreign in (
        plistlib.dumps({**program, "KeepAlive": True}),
        plistlib.dumps({**program, "Label": "com.other"}),
        b"<plist>",
    ):
        path.write_bytes(foreign)
        with pytest.raises(ValueError) as refused:
            await scheduler.schedule_create("nightly", "backup.sh", DAILY, now=NOW)
        assert str(refused.value) == TAKEN.format("this Mac")
        assert path.read_bytes() == foreign
    path.unlink()
    fake.loaded = {"com.pilot.nightly"}  # loaded from a file somewhere else
    with pytest.raises(ValueError, match="this Mac already has a task"):
        await scheduler.schedule_create("nightly", "backup.sh", DAILY, now=NOW)
    assert _changes(fake) == [] and not path.exists()


async def test_a_mac_task_of_an_earlier_version_is_heliox_s_own(system):
    fake = system(Platform.MACOS)
    fake.folder.mkdir()
    old = {
        "Label": "com.pilot.nightly",
        "ProgramArguments": ["/bin/bash", "-c", "a && b"],
        "StartCalendarInterval": {"Hour": 9, "Minute": 0},
    }
    (fake.folder / "com.pilot.nightly.plist").write_bytes(plistlib.dumps(old))
    assert await scheduler.existing_task("nightly") == "heliox"


async def test_a_crontab_line_without_the_marker_is_never_touched(system):
    fake = system(Platform.LINUX)
    fake.crontab = "0 1 * * * nightly\n0 2 * * * b.sh # nightly\n"
    await scheduler.schedule_create("nightly", "backup.sh", DAILY, now=NOW)
    assert fake.crontab == "0 1 * * * nightly\n0 2 * * * b.sh # nightly\n0 9 * * * backup.sh # pilot-task:nightly\n"


@pytest.mark.parametrize("platform", SYSTEMS)
async def test_the_card_says_it_replaces_heliox_s_own_task(system, platform):
    fake = system(platform)
    step = _action(DAILY)
    assert await scheduler.look_up_names([step]) == {}
    assert "replaces" not in effect_said(step).shown
    await scheduler.schedule_create("nightly", "backup.cmd", {"every": "hours", "count": 1}, now=NOW)
    assert await scheduler.look_up_names([step]) == {}
    assert effect_said(step).shown == (
        "Every day at 9:00, run backup.cmd --full, without asking you each time. It replaces the task nightly I set "
        "up earlier."
    )
    assert "_replaces" not in step.model_dump_json()
    await scheduler.schedule_create("nightly", "backup.cmd", DAILY, now=NOW)
    assert (await scheduler.observe_schedule("nightly")).form == DAILY
    assert fake is not None


async def test_the_name_is_looked_up_before_the_card(system):
    from pilot.server import PilotServer

    fake = system(Platform.WINDOWS)
    fake.tasks["nightly"] = "<Task />"
    server = PilotServer(PilotConfig())
    left = await server._steps_left_out(ActionPlan(actions=[_action(DAILY)], explanation="x"))
    assert left[0].reason == TAKEN.format("this computer")


async def test_a_scheduler_that_does_not_answer_replaces_nothing(system, monkeypatch):
    fake = system(Platform.WINDOWS)
    monkeypatch.setattr(scheduler, "run_powershell", AsyncMock(return_value=(1, "", "Access is denied.")))
    assert await scheduler.look_up_names([_action(DAILY)]) == {}
    with pytest.raises(RuntimeError, match="Access is denied"):
        await scheduler.schedule_create("nightly", "backup.cmd", DAILY, now=NOW)
    assert _changes(fake) == []


# ── nothing depends on the display language or the region ──


@pytest.mark.parametrize("platform", SYSTEMS)
async def test_deleting_a_task_that_is_gone_is_said_in_heliox_s_own_words(system, platform):
    fake = system(platform)
    with pytest.raises(LookupError) as gone:
        await scheduler.schedule_delete("nightly")
    said = "No scheduled task is called 'nightly', so nothing was deleted. List them first."
    assert str(gone.value) == said
    assert _changes(fake) == []
    action = Action(action_type=ActionType.SCHEDULE_DELETE, target="nightly", parameters=ScheduleParams(name="nightly"))
    assert failure_sentence(action, said)[0] == said


@pytest.mark.parametrize("message", ["Access is denied.", "Zugriff verweigert", "アクセスが拒否されました。"])
def test_the_scheduler_s_own_words_are_shown_and_decide_nothing(message):
    action = _action({"every": "day", "at": "09:00"})
    shown, spoken = failure_sentence(action, f"Task creation failed: {message}")
    assert shown == f"I couldn't schedule nightly.\nThe system said: Task creation failed: {message}"
    assert spoken == "I couldn't schedule nightly. The details are on screen."
    assert not is_final(action, f"Task creation failed: {message}")


_FAKE_SERVICE = r"""
$culture = [Globalization.CultureInfo]::GetCultureInfo('CULTURE')
[Threading.Thread]::CurrentThread.CurrentCulture = $culture
[Threading.Thread]::CurrentThread.CurrentUICulture = $culture
$HelioxArgs = @{ name = 'NAME'; source = 'Heliox OS' }
function FakeTask($name, $source, $state) {
  $actions = @([pscustomobject]@{ Type = 0; Path = 'a.exe'; Arguments = '/x' })
  $about = [pscustomobject]@{ Source = $source }
  [pscustomobject]@{ Name = $name; Path = "\$name"; State = $state; Xml = '<Task/>'
    NextRunTime = (New-Object DateTime 2027, 2, 1, 16, 5, 0)
    Definition = [pscustomobject]@{ Actions = $actions; RegistrationInfo = $about } }
}
function FakeFolder($tasks, $folders) {
  $folder = [pscustomobject]@{ Held = $tasks; Inner = $folders }
  $folder | Add-Member ScriptMethod GetTasks { param($flags) $this.Held }
  $folder | Add-Member ScriptMethod GetFolders { param($flags) $this.Inner }
  $folder | Add-Member ScriptMethod GetTask { param($name)
    $found = @($this.Held | Where-Object { $_.Name -eq $name })
    if ($found.Count -eq 0) { throw (New-Object IO.FileNotFoundException 'Das System kann die Datei nicht finden.') }
    $found[0] }
  $folder
}
function FakeService {
  $inner = FakeFolder @((FakeTask 'inner' 'Vendor' 1)) @()
  $root = FakeFolder @((FakeTask 'nightly' 'Heliox OS' 3), (FakeTask 'other' 'Vendor' 3)) @($inner)
  $service = [pscustomobject]@{ Root = $root }
  $service | Add-Member ScriptMethod Connect { }
  $service | Add-Member ScriptMethod GetFolder { param($path) $this.Root }
  $service
}
"""


@pytest.mark.skipif(sys.platform != "win32", reason="runs Windows PowerShell")
@pytest.mark.parametrize("culture", ["en-US", "de-DE", "en-GB", "ja-JP", "ar-SA", "th-TH"])
def test_the_windows_scripts_answer_the_same_in_every_language_and_region(culture):
    """Both scripts as Heliox runs them, against a made-up service: month-first and day-first dates, a twelve-hour
    clock, other calendars, and an error message in another language."""

    def ask(script: str, name: str) -> dict:
        real = "New-Object -ComObject Schedule.Service"
        assert script.count(real) == 1  # the only way to the real scheduler, replaced before anything runs
        fake = _FAKE_SERVICE.replace("CULTURE", culture).replace("NAME", name) + script.replace(real, "FakeService")
        said = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", fake],
            capture_output=True, text=True, timeout=60, check=False,
        )  # fmt: skip
        assert said.returncode == 0 and said.stdout.strip(), said.stderr
        return json.loads(base64.b64decode(said.stdout.strip().splitlines()[-1]))

    task = ask(scheduler._WINDOWS_TASK_ACTIONS_SCRIPT, "nightly")
    assert task["found"] is True and task["next"] == "2027-02-01T16:05:00"
    assert ask(scheduler._WINDOWS_TASK_ACTIONS_SCRIPT, "gone") == {"found": False}
    listed = ask(scheduler._WINDOWS_TASK_LIST_SCRIPT, "")
    assert [item["name"] for item in listed["tasks"]] == ["nightly"]
    assert listed["others"] == [
        {"name": "\\other", "state": 3, "next": "2027-02-01T16:05:00"},
        {"name": "\\inner", "state": 1, "next": "2027-02-01T16:05:00"},
    ]


def test_the_start_of_a_task_is_written_and_read_year_first():
    form = {"every": "once", "date": "2027-02-01", "at": "16:05"}
    definition = scheduler._windows_definition("a.exe", form, NOW)
    assert "<StartBoundary>2027-02-01T16:05:00</StartBoundary>" in definition
    assert scheduler._form_from_windows(definition) == form
    assert schedule_form.moment_words(datetime(2027, 2, 1, 16, 5)) == "Monday 1 February 2027 at 16:05"


def test_no_decision_reads_a_tool_s_words():
    """The messages of schtasks, launchctl, crontab and systemctl are passed on, never searched."""
    source = Path(scheduler.__file__).read_text(encoding="utf-8")
    assert (
        re.findall(r"\bin (?:out|err|error|_out|_err)\b|(?:out|err)\.(?:casefold|lower|find|startswith)\(", source)
        == []
    )
    assert '"/query"' not in source


# ── texts and entries of earlier versions ──


@pytest.mark.parametrize(
    ("text", "form"),
    [
        ("0 9 * * *", {"every": "day", "at": "09:00"}),
        ("@daily", {"every": "day", "at": "00:00"}),
        ("*/15 * * * *", {"every": "minutes", "count": 15}),
        ("* * * * *", {"every": "minutes", "count": 1}),
        ("0 */2 * * *", {"every": "hours", "count": 2}),
        ("5 18 * * 7", {"every": "week", "on": ["sunday"], "at": "18:05"}),
        ("0 9 * * MON-FRI", {"every": "week", "on": list(schedule_form.WEEKDAYS[:5]), "at": "09:00"}),
        ("0 9 * * 0-6", {"every": "day", "at": "09:00"}),
        ("0 6 31 * *", {"every": "month", "day": 31, "at": "06:00"}),
        ("DAILY /ST 09:00", {"every": "day", "at": "09:00"}),
        ("minute /mo 45", {"every": "minutes", "count": 45}),
        ("HOURLY", {"every": "hours", "count": 1}),
        ("WEEKLY /D MON,WED /ST 18:05", {"every": "week", "on": ["monday", "wednesday"], "at": "18:05"}),
        ("MONTHLY /D 15 /ST 06:00", {"every": "month", "day": 15, "at": "06:00"}),
    ],
)
def test_an_old_text_with_one_meaning_is_the_same_form_on_every_system(text, form):
    assert ScheduleParams(name="n", command="c", schedule=text).schedule == form
    assert ScheduleParams.model_validate_json(
        ScheduleParams(name="n", command="c", schedule=form).model_dump_json()
    ).schedule == form  # fmt: skip


@pytest.mark.parametrize(
    "text",
    ["DAILY", "WEEKLY /ST 09:00", "ONCE /SD 01/02/2027 /ST 09:00", "ONLOGON", "DAILY /ST 09:00 /RU SYSTEM",
     "DAILY /ST 09:00 /TR other.exe", "DAILY /ST 09:00 /ST 10:00", "*/45 * * * *", "0 9 1 * 1", "0 9 1 6 *",
     "0,30 9 * * *", "0 9 * * *\n* * * * * other", "0 9 * * 5-1", "9:00", "every day"],
)  # fmt: skip
def test_an_old_text_without_one_meaning_stays_a_text_and_is_refused(text):
    if "\n" in text:
        assert schedule_form.parse(text) is None
    assert ScheduleParams(name="n", command="c", schedule=text).schedule == text
    assert schedule_form.refusal(text, cron=False, where="this computer").startswith("I can't schedule '")


async def test_old_linux_entries_are_listed_and_removable(system):
    fake = system(Platform.LINUX)
    fake.crontab = (
        "5 4 * * * own.sh\n0 9 * * * cd /srv && ./run.sh # pilot-task:old\n0 9-17 * * * a.sh # pilot-task:odd\n"
    )
    assert (await scheduler.schedule_list()).splitlines() == [
        "Scheduled by Heliox:",
        "- old: every day at 9:00, run cd /srv && ./run.sh",
        "- odd: on its own timing (0 9-17 * * *), run a.sh",
        "Other scheduled tasks:",
        "5 4 * * * own.sh",
    ]
    await scheduler.schedule_delete("old")
    await scheduler.schedule_delete("odd")
    assert fake.crontab == "5 4 * * * own.sh\n"


async def test_old_mac_entries_are_listed_and_removable(system):
    fake = system(Platform.MACOS)
    fake.folder.mkdir()
    old = {
        "Label": "com.pilot.old",
        "ProgramArguments": ["/bin/bash", "-c", "a && b"],
        "StartCalendarInterval": {"Minute": 30},
    }
    (fake.folder / "com.pilot.old.plist").write_bytes(plistlib.dumps(old))
    (fake.folder / "com.pilot.broken.plist").write_text("<plist>", encoding="utf-8")
    fake.loaded = {"com.pilot.old"}
    assert (await scheduler.schedule_list()).splitlines() == [
        "Scheduled by Heliox:",
        "- broken: on its own timing. It is not loaded, so it does not run.",
        "- old: on its own timing, run a && b",
    ]
    await scheduler.schedule_delete("old")
    assert not (fake.folder / "com.pilot.old.plist").exists()
    with pytest.raises(LookupError):
        await scheduler.schedule_delete("../other")


async def test_windows_lists_heliox_tasks_in_words_and_the_others_as_they_are(system):
    fake = system(Platform.WINDOWS)
    await scheduler.schedule_create("nightly", "backup.cmd", {"every": "day", "at": "09:00"}, now=NOW)
    fake.tasks["old task"] = "<Task><Triggers /></Task>"  # made by an earlier version: no mark
    listed = await scheduler.schedule_list()
    assert listed.splitlines()[:3] == [
        "Scheduled by Heliox:",
        "- nightly: every day at 9:00, run backup.cmd. Next run: Friday 25 December 2026 at 9:00",
        "Other scheduled tasks:",
    ]
    assert listed.splitlines()[3:] == [
        "old task  ready",
        "Vendor\\Updater  turned off  next run Monday 1 February 2027 at 3:04",
    ]
    await scheduler.schedule_delete("old task")
    assert "old task" not in fake.tasks


# ── what the person sees and hears ──


@pytest.mark.parametrize(("form", "said", "_cron", "_keys"), FORMS)
def test_the_card_says_the_same_words_on_every_system(system, form, said, _cron, _keys):
    cards = set()
    for platform in SYSTEMS:
        system(platform)
        cards.add(effect_said(_action(form)))
    assert len(cards) == 1
    card = cards.pop()
    assert card.shown == f"{said[:1].upper()}{said[1:]}, run backup.cmd --full, without asking you each time."
    spoken = approval_sentence([card.spoken])
    assert spoken != APPROVAL_SENTENCE and " Run " in spoken, spoken
    assert len(spoken.split()) <= SPOKEN_WORD_CAP


def test_several_named_days_are_said_by_their_number_when_the_whole_would_not_fit(system):
    system(Platform.WINDOWS)
    days = {"every": "week", "on": ["mon", "wed", "fri"], "at": "18:05"}
    card = effect_said(_action(days))
    assert card.shown.startswith("Every Monday, Wednesday and Friday at 18:05, run backup.cmd --full,")
    spoken = approval_sentence([card.spoken])
    assert " Run backup.cmd 3 days a week at " in spoken
    assert len(spoken.split()) <= SPOKEN_WORD_CAP


def test_a_long_command_is_shown_whole_below_the_sentence(system):
    system(Platform.WINDOWS)
    command = "C:\\tools\\sync.exe " + " ".join(f"--folder{number}" for number in range(20))
    action = _action({"every": "day", "at": "09:00"}, command=command)
    assert "run sync.exe with the arguments shown below" in effect_said(action).shown
    assert action.asks_every_time_reason.endswith(f"The whole command: {command}")
    assert "in this computer's local time" in action.asks_every_time_reason


def test_the_card_of_a_schedule_that_cannot_be_set_says_nothing_will_be(system):
    system(Platform.LINUX)
    card = effect_said(_action({"every": "minutes", "count": 45}))
    assert card.shown == (
        "Nothing will be scheduled. I can't schedule 'every 45 minutes' on this computer. I can do every 30 minutes or "
        "every hour."
    )
    assert len(approval_sentence([card.spoken]).split()) <= SPOKEN_WORD_CAP


@pytest.mark.parametrize(("form", "said", "_cron", "_keys"), FORMS)
@pytest.mark.parametrize("today", [date(2026, 11, 12), date(2026, 12, 25), date(2027, 1, 1)], ids=str)
def test_the_result_says_what_was_scheduled_and_the_next_run_only_when_the_system_did(
    form, said, _cron, _keys, today, monkeypatch
):
    class Today(date):  # the month and year of the next run are said only when they are not today's
        @classmethod
        def today(cls):
            return today

    monkeypatch.setattr("pilot.live.spoken.date", Today)
    plain = step_said(ActionResult(action=_action(form), success=True, output="Created scheduled task: nightly"))
    assert plain.shown == f"Scheduled nightly: run backup.cmd {said}."
    assert len(plain.spoken.split()) <= SPOKEN_WORD_CAP
    told = step_said(
        ActionResult(
            action=_action(form),
            success=True,
            output="Created scheduled task: nightly\nNext run: 2026-12-25T09:00:00",
        )
    )
    single = form["every"] == "once"
    assert ("Its next run is on Friday 25 December 2026 at 9:00." in told.shown) is not single
    assert len(told.spoken.split()) <= SPOKEN_WORD_CAP


# ── the plan, the validator and the executor ──


def _plan_text(schedule, *more) -> str:
    step = {
        "action_type": "schedule_create",
        "target": "nightly",
        "parameters": {"command": "backup.cmd", "schedule": schedule},
    }
    return json.dumps({"explanation": "Schedule it.", "actions": [step, *more]})


def test_a_plan_that_cannot_be_set_is_an_answer_without_steps(system):
    system(Platform.LINUX)
    planner = Planner.__new__(Planner)
    assert _schedule_refused([_action({"every": "day", "at": "09:00"})]) == ""
    refused = _schedule_refused([_action({"every": "hours", "count": 5})])
    assert refused.endswith("I can do every 4 hours or every 6 hours.")
    assert _schedule_refused([_action("x"), _action("x")]).endswith(" I haven't started the other steps.")
    action = planner._parse_action(json.loads(_plan_text({"every": "day", "at": "9:00"}))["actions"][0])
    assert action.parameters.name == "nightly" and action.parameters.schedule == {"every": "day", "at": "09:00"}


def test_the_validator_refuses_with_the_same_sentence(system):
    system(Platform.LINUX)
    validator = ActionValidator(PilotConfig())
    assert validator.validate_plan(ActionPlan(actions=[_action({"every": "day", "at": "09:00"})])) == []
    errors = validator.validate_plan(ActionPlan(actions=[_action("30 * * * *")]))
    assert errors == [f"Action [0]: I can't schedule '30 * * * *' on this computer. {CAN_DO}"]


@pytest.mark.parametrize("wrapped", ["{}", "Validation failed: Action [0]: {}; Action [1]: Empty target"])
def test_a_refusal_is_said_whole_and_not_tried_again(wrapped):
    said = "I can't schedule 'every 45 minutes' on this computer. I can do every 30 minutes or every hour."
    action = _action({"every": "minutes", "count": 45})
    shown, spoken = failure_sentence(action, wrapped.format(said))
    assert shown == said
    assert len(spoken.split()) <= SPOKEN_WORD_CAP
    assert is_final(action, wrapped.format(said))


async def test_a_stored_step_that_cannot_be_set_is_refused_by_its_handler(system):
    fake = system(Platform.MACOS)
    executor = MagicMock()
    executor._config = PilotConfig()
    with pytest.raises(ValueError, match="on this Mac"):
        await Executor._exec_schedule_create(executor, _action("@reboot"))
    assert fake.calls == []


async def test_a_mismatch_names_both_schedules(system, monkeypatch):
    system(Platform.LINUX)
    held = scheduler.ObservedSchedule(command="backup.cmd --full", form={"every": "day", "at": "10:00"})
    monkeypatch.setattr(scheduler, "observe_schedule", AsyncMock(return_value=held))
    result = ActionResult(action=_action({"every": "day", "at": "09:00"}), success=True, output="")
    verification = await Verifier(MagicMock()).verify(ActionPlan(actions=[result.action]), [result])
    assert not verification.passed
    assert "runs every day at 10:00, not on the requested schedule (every day at 9:00)" in verification.details[0]


async def test_a_refused_schedule_in_a_longer_plan_is_reported_and_nothing_starts(system, tmp_path):
    from types import SimpleNamespace

    from pilot.actions import EmptyParams
    from pilot.agents.verifier import Verifier as StepChecker
    from pilot.security.audit import AuditLogger
    from pilot.security.permissions import PermissionChecker

    fake = system(Platform.LINUX)
    config = PilotConfig()
    executor = Executor(
        config, ActionValidator(config), PermissionChecker(config), AuditLogger(audit_file=tmp_path / "audit.jsonl")
    )
    executor.set_step_checker(StepChecker(MagicMock()))
    executor._snapshot_mgr = SimpleNamespace(
        create_file_snapshot=AsyncMock(return_value="s"), create_snapshot=AsyncMock(return_value="s")
    )
    listing = Action(action_type=ActionType.SCHEDULE_LIST, target="", parameters=EmptyParams())
    plan = ActionPlan(actions=[listing, _action({"every": "hours", "count": 5})], explanation="x")
    results = await executor.execute(plan, user_confirmed=True)
    assert [result.executed for result in results] == [False, False]
    assert "I can do every 4 hours or every 6 hours." in results[1].error
    assert _changes(fake) == []


@pytest.mark.parametrize("platform", SYSTEMS)
@pytest.mark.parametrize("form", [row[0] for row in FORMS])
async def test_create_list_and_delete_through_the_executor(system, monkeypatch, tmp_path, platform, form):
    """The steps tests/test_system_schedule_real.py takes on a CI runner, here on the fakes."""
    from types import SimpleNamespace

    from pilot.actions import EmptyParams
    from pilot.security.audit import AuditLogger
    from pilot.security.gateway import InvocationSource
    from pilot.security.permissions import PermissionChecker

    system(platform)
    config = PilotConfig()
    executor = Executor(
        config, ActionValidator(config), PermissionChecker(config), AuditLogger(audit_file=tmp_path / "audit.jsonl")
    )
    executor._snapshot_mgr = SimpleNamespace(
        create_file_snapshot=AsyncMock(return_value="s"), create_snapshot=AsyncMock(return_value="s")
    )

    async def run(kind, params):
        action = Action(action_type=kind, target=getattr(params, "name", "") or "scheduled tasks", parameters=params)
        plan = ActionPlan(actions=[action], explanation="x")
        results = await executor.execute(plan, user_confirmed=True, invocation_source=InvocationSource.INTERACTIVE)
        assert results[0].success, results[0].error
        verification = await Verifier(MagicMock()).verify(plan, results)
        assert verification.passed, verification.details
        return results[0].output

    await run(ActionType.SCHEDULE_CREATE, ScheduleParams(name="nightly", command="backup.cmd /c", schedule=form))
    assert await scheduler.existing_task("nightly") == "heliox"
    listed = await run(ActionType.SCHEDULE_LIST, EmptyParams())
    assert f"- nightly: {schedule_form.words(form)}, run backup.cmd /c" in listed
    await run(ActionType.SCHEDULE_DELETE, ScheduleParams(name="nightly"))
    assert not await scheduler.schedule_exists("nightly")
