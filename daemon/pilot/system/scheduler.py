"""Tasks in the system's own scheduler: create, list, read back, delete.

A schedule has one form everywhere (``pilot.system.schedule_form``). Here it is written for each system and read back
into the same form: a Task Scheduler definition given to ``schtasks /create /xml`` on Windows (its times do not depend
on the region's way of writing a date), a launchd property list on macOS, a crontab line on Linux. A command is one
program with its arguments; no shell reads it on Windows or macOS, and in the crontab every part of it is quoted.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import plistlib
import re
import shlex
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from xml.etree import ElementTree
from xml.parsers.expat import ExpatError
from xml.sax.saxutils import escape as xml_escape

from pilot.actions import ActionType
from pilot.system import schedule_form
from pilot.system.platform_detect import CURRENT_PLATFORM, Platform, run_command, run_powershell

logger = logging.getLogger("pilot.system.scheduler")

# What a Windows task made by Heliox carries, so the list can tell it from the computer's other tasks.
_WINDOWS_SOURCE = "Heliox OS"

# launchd and cron have no year. A task for one date starts through this fixed script, which does nothing in any other
# year; the year, the program and its arguments are handed to it as separate arguments, never put into its text.
_ONCE_SCRIPT = '[ "$(date +%Y)" = "$1" ] || exit 0; shift; exec "$@"'
_ONCE_ARGUMENTS = ["/bin/sh", "-c", _ONCE_SCRIPT, "heliox-once"]


def on_windows() -> bool:
    return CURRENT_PLATFORM == Platform.WINDOWS


def _has_crontab() -> bool:
    return shutil.which("crontab") is not None


def schedule_refusal(name: str, command: str, schedule: Any, *, now: datetime | None = None) -> str:
    """Why this task cannot be set up on this computer, in a sentence for the person; "" when it can. Asked before
    anything changes: when a plan is made, when it is validated and again when the step runs."""
    where = "this Mac" if CURRENT_PLATFORM == Platform.MACOS else "this computer"
    cron = CURRENT_PLATFORM not in {Platform.WINDOWS, Platform.MACOS}
    refused = (
        schedule_form.refusal(schedule, cron=cron, where=where, now=now or datetime.now())
        or schedule_form.name_refusal(name)
        or schedule_form.command_refusal(command, windows=CURRENT_PLATFORM == Platform.WINDOWS)
    )
    if not refused and cron and not _has_crontab():
        return (
            "I can't schedule tasks on this computer, because it has no crontab program. Install cron and ask me "
            "again, or use a schedule inside Heliox."
        )
    return refused


# ── Windows ──────────────────────────────────────────────────────────


def _windows_trigger(form: dict[str, Any], now: datetime) -> str:
    today = now.date().isoformat()
    if form["every"] in {"minutes", "hours"}:
        # Counted from midnight, as cron counts, so a task every two hours runs at even hours.
        interval = f"PT{form['count']}{'M' if form['every'] == 'minutes' else 'H'}"
        return (
            f"<TimeTrigger><Repetition><Interval>{interval}</Interval><StopAtDurationEnd>false</StopAtDurationEnd>"
            f"</Repetition><StartBoundary>{today}T00:00:00</StartBoundary><Enabled>true</Enabled></TimeTrigger>"
        )
    day = form["date"] if form["every"] == "once" else today
    start = f"<StartBoundary>{day}T{form['at']}:00</StartBoundary><Enabled>true</Enabled>"
    if form["every"] == "once":
        return f"<TimeTrigger>{start}</TimeTrigger>"
    if form["every"] == "day":
        rule = "<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>"
    elif form["every"] == "week":
        days = "".join(f"<{day.capitalize()} />" for day in form["on"])
        rule = f"<ScheduleByWeek><DaysOfWeek>{days}</DaysOfWeek><WeeksInterval>1</WeeksInterval></ScheduleByWeek>"
    else:
        months = "".join(f"<{month} />" for month in schedule_form.MONTHS)
        rule = (
            f"<ScheduleByMonth><DaysOfMonth><Day>{form['day']}</Day></DaysOfMonth><Months>{months}</Months>"
            "</ScheduleByMonth>"
        )
    return f"<CalendarTrigger>{start}{rule}</CalendarTrigger>"


def _windows_definition(command: str, form: dict[str, Any], now: datetime) -> str:
    """The task as Task Scheduler's own XML. It runs as the person, without administrator rights, while they are
    signed in, on battery too, as cron and launchd do."""
    program, *rest = schedule_form.split_command(command, windows=True)
    arguments = f"<Arguments>{xml_escape(rest[0])}</Arguments>" if rest else ""
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
        f"<RegistrationInfo><Source>{_WINDOWS_SOURCE}</Source></RegistrationInfo>"
        f"<Triggers>{_windows_trigger(form, now)}</Triggers>"
        '<Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType>'
        "<RunLevel>LeastPrivilege</RunLevel></Principal></Principals>"
        "<Settings><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"
        "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><Enabled>true</Enabled></Settings>"
        f'<Actions Context="Author"><Exec><Command>{xml_escape(program)}</Command>{arguments}</Exec></Actions></Task>'
    )


def _form_from_windows(definition: str) -> dict[str, Any] | None:
    """The form of a task's XML, or None for a timing no form says (several triggers, an end date, some months)."""
    try:
        root = ElementTree.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", definition))
    except ElementTree.ParseError:
        return None
    for element in root.iter():
        element.tag = str(element.tag).rsplit("}", 1)[-1]
    triggers = root.findall("Triggers/*")
    enabled = [root.findtext("Settings/Enabled"), *(trigger.findtext("Enabled") for trigger in triggers)]
    if len(triggers) != 1 or "false" in enabled:
        return None
    trigger = triggers[0]
    if {child.tag for child in trigger} - {
        "Repetition", "StartBoundary", "Enabled", "ScheduleByDay", "ScheduleByWeek", "ScheduleByMonth",
    }:  # fmt: skip
        return None
    start = re.fullmatch(r"(\d{4}-\d\d-\d\d)T(\d\d:\d\d):\d\d", trigger.findtext("StartBoundary") or "")
    if start is None:
        return None
    day, at = start.groups()
    repetition = trigger.find("Repetition")
    if trigger.tag == "TimeTrigger":
        if repetition is None:
            return schedule_form.parse({"every": "once", "date": day, "at": at})
        every = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", repetition.findtext("Interval") or "")
        if every is None or repetition.find("Duration") is not None:
            return None
        days, hours, minutes = (int(part or 0) for part in every.groups())
        return schedule_form.parse({"every": "minutes", "count": days * 1440 + hours * 60 + minutes})
    if trigger.tag != "CalendarTrigger" or repetition is not None:
        return None
    if trigger.findtext("ScheduleByDay/DaysInterval") == "1":
        return schedule_form.parse({"every": "day", "at": at})
    if trigger.findtext("ScheduleByWeek/WeeksInterval") == "1":
        chosen = [item.tag for item in trigger.findall("ScheduleByWeek/DaysOfWeek/*")]
        return schedule_form.parse({"every": "week", "on": chosen, "at": at})
    numbers = [item.text or "" for item in trigger.findall("ScheduleByMonth/DaysOfMonth/Day")]
    months = {item.tag for item in trigger.findall("ScheduleByMonth/Months/*")}
    if len(numbers) == 1 and numbers[0].isdigit() and months == set(schedule_form.MONTHS):
        return schedule_form.parse({"every": "month", "day": int(numbers[0]), "at": at})
    return None


def _marked_windows(definition: str) -> bool:
    """Whether a task's XML carries Heliox's mark. A task made by a version before the mark has none, like any other
    program's."""
    return re.search(rf"<Source>\s*{re.escape(_WINDOWS_SOURCE)}\s*</Source>", definition) is not None


async def _create_windows(name: str, command: str, form: dict[str, Any], now: datetime, *, replace: bool) -> None:
    with tempfile.NamedTemporaryFile(mode="w", suffix=".xml", delete=False, encoding="utf-16") as f:
        f.write(_windows_definition(command, form, now))
        path = f.name
    try:
        # /f overwrites whatever has the name, so it is given only for a task known to be Heliox's own.
        force = ["/f"] if replace else []
        code, out, err = await run_command(["schtasks", "/create", "/tn", name, "/xml", path, *force])
    finally:
        os.unlink(path)
    if code != 0:
        raise RuntimeError(f"Task creation failed: {err.strip() or out.strip()}")


# ── macOS ────────────────────────────────────────────────────────────


def _launch_agent_path(plist_name: str) -> str:
    return os.path.expanduser(f"~/Library/LaunchAgents/{plist_name}.plist")


def _launchd_definition(name: str, command: str, form: dict[str, Any]) -> dict[str, Any]:
    arguments = schedule_form.split_command(command, windows=False)
    definition: dict[str, Any] = {"Label": f"com.pilot.{name}", "ProgramArguments": arguments}
    if form["every"] in {"minutes", "hours"}:
        definition["StartInterval"] = form["count"] * (60 if form["every"] == "minutes" else 3600)
        return definition
    hour, minute = (int(part) for part in form["at"].split(":"))
    moment: dict[str, Any] = {"Hour": hour, "Minute": minute}
    if form["every"] == "once":
        day = schedule_form.once_at(form)
        moment.update(Month=day.month, Day=day.day)
        definition["ProgramArguments"] = [*_ONCE_ARGUMENTS, str(day.year), *arguments]
    elif form["every"] == "month":
        moment["Day"] = form["day"]
    elif form["every"] == "week":
        numbers = [(schedule_form.WEEKDAYS.index(day) + 1) % 7 for day in form["on"]]
        moments = [{**moment, "Weekday": number} for number in numbers]
        definition["StartCalendarInterval"] = moments[0] if len(moments) == 1 else moments
        return definition
    definition["StartCalendarInterval"] = moment
    return definition


def _written_by_heliox(definition: Any, label: str) -> bool:
    """Whether a property list is one Heliox writes: its label, one way to start and nothing else, starting a program
    (earlier versions: a command handed to bash)."""
    if not isinstance(definition, dict) or definition.get("Label") != label:
        return False
    starts = [key for key in ("StartInterval", "StartCalendarInterval") if key in definition]
    return len(starts) == 1 and set(definition) == {"Label", "ProgramArguments", *starts}


def _from_launchd(definition: Any) -> tuple[str | None, dict[str, Any] | None]:
    """(the command, the form) of a property list; None for what cannot be told from it."""
    if not isinstance(definition, dict):
        return None, None
    arguments = definition.get("ProgramArguments")
    if not isinstance(arguments, list) or not arguments:
        return None, None
    arguments = [str(item) for item in arguments]
    year = ""
    if arguments[:4] == _ONCE_ARGUMENTS and len(arguments) > 5:
        year, arguments = arguments[4], arguments[5:]
    # Earlier versions handed the whole command to bash.
    command = arguments[2] if len(arguments) == 3 and arguments[:2] == ["/bin/bash", "-c"] else shlex.join(arguments)
    seconds, moment = definition.get("StartInterval"), definition.get("StartCalendarInterval")
    if isinstance(seconds, int) and moment is None and not year:
        return command, schedule_form.parse({"every": "minutes", "count": seconds // 60}) if seconds % 60 == 0 else None
    moments = [moment] if isinstance(moment, dict) else moment
    if seconds is not None or not isinstance(moments, list) or not moments:
        return command, None
    if not all(isinstance(item, dict) and all(type(value) is int for value in item.values()) for item in moments):
        return command, None
    first = moments[0]
    keys = set(first)
    if any(set(item) != keys for item in moments):
        return command, None
    if keys == {"Minute"} and first["Minute"] == 0 and len(moments) == 1 and not year:
        return command, schedule_form.parse({"every": "hours", "count": 1})
    if not {"Hour", "Minute"} <= keys:
        return command, None
    at = f"{first['Hour']}:{first['Minute']:02d}"
    rest = keys - {"Hour", "Minute"}
    form: dict[str, Any] | None = None
    if rest == {"Weekday"} and not year:
        same_time = all((item["Hour"], item["Minute"]) == (first["Hour"], first["Minute"]) for item in moments)
        if same_time and all(0 <= item["Weekday"] <= 7 for item in moments):
            days = [schedule_form.WEEKDAYS[(item["Weekday"] - 1) % 7] for item in moments]
            form = {"every": "week", "on": days, "at": at}
    elif len(moments) > 1:
        form = None
    elif rest == {"Month", "Day"} and year:
        form = {"every": "once", "date": f"{year}-{first['Month']:02d}-{first['Day']:02d}", "at": at}
    elif rest == {"Day"} and not year:
        form = {"every": "month", "day": first["Day"], "at": at}
    elif not rest and not year:
        form = {"every": "day", "at": at}
    return command, schedule_form.parse(form)


async def _create_macos(name: str, command: str, form: dict[str, Any]) -> None:
    path = _launch_agent_path(f"com.pilot.{name}")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    before: bytes | None = None
    if os.path.exists(path):
        # launchd keeps the timing it loaded, so a task that is replaced is unloaded first.
        with open(path, "rb") as handle:
            before = handle.read()
        await run_command(["launchctl", "unload", path])
    with open(path, "wb") as handle:
        handle.write(plistlib.dumps(_launchd_definition(name, command, form)))
    code, out, err = await run_command(["launchctl", "load", path])
    if code == 0:
        return
    # launchd loads every file in this folder at the next sign-in: a task that failed must not start then.
    if before is None:
        os.unlink(path)
    else:
        with open(path, "wb") as handle:
            handle.write(before)
        await run_command(["launchctl", "load", path])
    raise RuntimeError(f"Task creation failed: {err.strip() or out.strip()}")


# ── Linux ────────────────────────────────────────────────────────────


def _crontab_line(name: str, command: str, form: dict[str, Any]) -> str:
    arguments = schedule_form.split_command(command, windows=False)
    if form["every"] == "minutes":
        timing = "* * * * *" if form["count"] == 1 else f"*/{form['count']} * * * *"
    elif form["every"] == "hours":
        timing = "0 * * * *" if form["count"] == 1 else f"0 */{form['count']} * * *"
    else:
        hour, minute = (int(part) for part in form["at"].split(":"))
        timing = f"{minute} {hour} * * *"
        if form["every"] == "week":
            numbers = sorted((schedule_form.WEEKDAYS.index(day) + 1) % 7 for day in form["on"])
            timing = f"{minute} {hour} * * {','.join(str(number) for number in numbers)}"
        elif form["every"] == "month":
            timing = f"{minute} {hour} {form['day']} * *"
        elif form["every"] == "once":
            day = schedule_form.once_at(form)
            timing = f"{minute} {hour} {day.day} {day.month} *"
            arguments = [*_ONCE_ARGUMENTS, str(day.year), *arguments]
    # cron ends the command at a bare "%"; a backslash before it keeps it.
    return f"{timing} {shlex.join(arguments).replace('%', chr(92) + '%')} # pilot-task:{name}"


def _crontab_entry(line: str, name: str) -> str | None:
    """The part of a crontab line before the marker of task ``name``, or None for another task's line.

    The marker must end the line: "# pilot-task:foo" is not the marker of "# pilot-task:foobar".
    """
    marker = f"# pilot-task:{name}"
    stripped = line.rstrip()
    if not stripped.endswith(marker):
        return None
    return stripped[: -len(marker)].rstrip()


def _from_crontab(entry: str) -> tuple[str, str, dict[str, Any] | None]:
    """(the command, the timing's own text, the form or None) of a crontab line without its marker."""
    fields = entry.split()
    width = 1 if fields and fields[0].startswith("@") else 5
    timing = " ".join(fields[:width])
    command = " ".join(fields[width:]).replace("\\%", "%")
    try:
        arguments = shlex.split(command)
    except ValueError:
        arguments = []
    if arguments[:4] == _ONCE_ARGUMENTS and len(arguments) > 5 and width == 5:
        minute, hour, day, month, _any = fields[:5]
        form = None
        if all(part.isdigit() for part in (minute, hour, day, month)):
            when = f"{arguments[4]}-{int(month):02d}-{int(day):02d}"
            form = schedule_form.parse({"every": "once", "date": when, "at": f"{int(hour)}:{int(minute):02d}"})
        return shlex.join(arguments[5:]), timing, form
    return command, timing, schedule_form.from_cron(timing)


async def _read_crontab(failed: str) -> str:
    """The person's crontab, "" when they have none. A failed read raises: a crontab that was not read must never be
    replaced.

    ``crontab -l`` ends with the same code for no crontab and for a failed read, and tells them apart only in words.
    ``crontab -e`` does not: it hands the editor an empty file when there is none and fails when it cannot read the
    crontab. The editor here is ``true``, which changes nothing, so nothing is installed."""
    code, out, err = await run_command(["crontab", "-l"])
    if code == 0:
        return out
    from pilot.security.child_env import child_environment

    unchanged = {**child_environment(), "VISUAL": "true", "EDITOR": "true"}
    asked, _out, _err = await run_command(["crontab", "-e"], env=unchanged)
    if asked == 0:
        return ""
    raise RuntimeError(f"{failed}: {err.strip() or out.strip() or f'crontab exited with {code}'}")


_CRON_PROGRAMS = frozenset({"cron", "crond", "fcron", "cronie", "dcron", "busybox-crond"})
_CRON_UNITS = ("cron.service", "crond.service", "cronie.service", "fcron.service", "dcron.service", "cron.target")


def _cron_process(proc: str = "/proc") -> bool | None:
    """Whether a cron daemon is among the running processes; None when other people's processes cannot be seen."""
    try:
        with open(os.path.join(proc, "1", "comm"), encoding="utf-8"):
            pass
        folders = [name for name in os.listdir(proc) if name.isdigit()]
    except OSError:
        return None
    for folder in folders:
        try:
            with open(os.path.join(proc, folder, "comm"), encoding="utf-8", errors="replace") as handle:
                if handle.read().strip().casefold() in _CRON_PROGRAMS:
                    return True
        except OSError:
            continue  # the process ended meanwhile
    return False


def _systemd_runs() -> bool:
    """Whether systemd started this computer, as sd_booted(3) decides it, and can be asked about its units."""
    return os.path.isdir("/run/systemd/system") and shutil.which("systemctl") is not None


async def cron_running() -> bool | None:
    """Whether something will run the crontab: a cron daemon's process, or an active systemd unit (systemd-cron runs
    crontabs from timers, without a daemon). None when that cannot be told."""
    found = await asyncio.to_thread(_cron_process)
    if found is not False:
        return found
    if not _systemd_runs():
        return False
    code, _out, _err = await run_command(["systemctl", "is-active", "--quiet", *_CRON_UNITS])
    # 0: at least one unit is active; 3: none is; 4: there is no such unit. Any other code is no answer.
    return True if code == 0 else False if code in {3, 4} else None


CRON_NOT_RUNNING = "Cron is not running."


async def _install_crontab(lines: list[str]) -> None:
    with tempfile.NamedTemporaryFile(mode="w", suffix=".cron", delete=False, encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
        tmp_path = f.name
    try:
        code, _out, err = await run_command(["crontab", tmp_path])
    finally:
        os.unlink(tmp_path)
    if code != 0:
        raise RuntimeError(f"Crontab update failed: {err.strip()}")


# ── the actions ──────────────────────────────────────────────────────


async def existing_task(name: str) -> str:
    """ "heliox" when a task Heliox made has this name, "other" when anything else has it, "" when it is free. Raises
    RuntimeError when the scheduler does not answer."""
    if CURRENT_PLATFORM == Platform.WINDOWS:
        answer = await _ask_task_scheduler(_WINDOWS_TASK_ACTIONS_SCRIPT, {"name": name})
        if not answer.get("found"):
            return ""
        return "heliox" if _marked_windows(str(answer.get("xml") or "")) else "other"
    if CURRENT_PLATFORM == Platform.MACOS:
        label = f"com.pilot.{name}"
        path = _launch_agent_path(label)
        if os.path.exists(path):
            return "heliox" if _written_by_heliox(_load_plist(path), label) else "other"
        code, _out, _err = await run_command(["launchctl", "list", label])
        return "other" if code == 0 else ""  # loaded from a file Heliox did not write
    lines = (await _read_crontab("Crontab read failed")).splitlines()
    # A crontab line has no name of its own: only Heliox's marker gives it one, and no other line is touched.
    return "heliox" if any(_crontab_entry(line, name) is not None for line in lines) else ""


def _name_taken(name: str) -> str:
    where = "this Mac" if CURRENT_PLATFORM == Platform.MACOS else "this computer"
    return (
        f"I can't schedule a task called '{name}', because {where} already has a task with that name that I can't "
        f"tell is mine, and I don't replace those. Choose another name, for example '{name} 2'."
    )


async def look_up_names(actions: Sequence[Any]) -> dict[int, str]:
    """Before the approval card: which schedule steps cannot have their name, by index, with the sentence for the
    person. A step whose name is a task Heliox made is marked, so its card says that it replaces it."""
    refused: dict[int, str] = {}
    for index, action in enumerate(actions):
        step = action.parameters
        if action.action_type != ActionType.SCHEDULE_CREATE or schedule_refusal(step.name, step.command, step.schedule):
            continue
        try:
            found = await existing_task(step.name)
        except RuntimeError:
            logger.warning("Could not look up a scheduled task's name before the card", exc_info=True)
            continue  # the step asks again when it runs, and replaces nothing it cannot recognise
        step._replaces = found == "heliox"
        if found == "other":
            refused[index] = _name_taken(step.name)
    return refused


async def schedule_create(name: str, command: str, schedule: Any, *, now: datetime | None = None) -> str:
    """Set up a task in the system's scheduler. One of the same name is replaced only when Heliox made it.

    ``schedule`` is a form of ``pilot.system.schedule_form``. What this system cannot run exactly as asked raises
    ValueError with the sentence for the person, before anything is written.
    """
    now = now or datetime.now()
    refused = schedule_refusal(name, command, schedule, now=now)
    if refused:
        raise ValueError(refused)
    form = schedule_form.canonical(schedule)
    existing_one = await existing_task(name)
    if existing_one == "other":
        raise ValueError(_name_taken(name))
    if CURRENT_PLATFORM == Platform.WINDOWS:
        await _create_windows(name, command, form, now, replace=existing_one == "heliox")
    elif CURRENT_PLATFORM == Platform.MACOS:
        await _create_macos(name, command, form)
    else:
        existing = await _read_crontab("Crontab read failed")
        lines = [line for line in existing.splitlines() if _crontab_entry(line, name) is None]
        await _install_crontab([*lines, _crontab_line(name, command, form)])
    created = f"Created scheduled task: {name}"
    if CURRENT_PLATFORM == Platform.MACOS:
        return created
    if CURRENT_PLATFORM != Platform.WINDOWS:  # cron, like launchd, does not say when a task runs next
        return f"{created}\n{CRON_NOT_RUNNING}" if await cron_running() is False else created
    try:
        observed = await observe_schedule(name)
    except (RuntimeError, ValueError):
        logger.warning("Could not read when a new scheduled task runs next", exc_info=True)
        return created
    return f"{created}\nNext run: {observed.next_run}" if observed is not None and observed.next_run else created


def _entry_line(name: str, command: str | None, form: dict[str, Any] | None, timing: str = "", note: str = "") -> str:
    """One Heliox-made task in the list, in the words its approval card used."""
    if form is not None:
        when = schedule_form.words(form)
        if form["every"] == "once" and not note and schedule_form.once_at(form) <= datetime.now():
            note = "That time has passed."
    else:
        when = f"on its own timing ({timing})" if timing else "on its own timing"
    run = f", run {command}" if command else ""
    return f"- {name}: {when}{run}{f'. {note}' if note else ''}"


HELIOX_TASKS = "Scheduled by Heliox:"
OTHER_TASKS = "Other scheduled tasks:"


def _listed(entries: list[str], others: str) -> str:
    """Heliox's own tasks in words, then the rest as the system prints them."""
    if not entries:
        return others
    own = "\n".join([HELIOX_TASKS, *entries])
    return f"{own}\n{OTHER_TASKS}\n{others}" if others.strip() else own


def _moment(iso: str) -> str:
    return schedule_form.moment_words(datetime.fromisoformat(iso))


_WINDOWS_STATES = {1: "turned off", 2: "queued", 3: "ready", 4: "running"}  # Task Scheduler's TASK_STATE numbers


def _other_windows_task(item: dict[str, Any]) -> str:
    """A task Heliox did not mark, as one line: its name (with its folder), its state and its next run."""
    name = str(item.get("name") or "").removeprefix("\\")
    state = _WINDOWS_STATES.get(item.get("state"), "")
    next_run = _next_run(item)
    return "  ".join(part for part in (name, state, f"next run {_moment(next_run)}" if next_run else "") if part)


async def schedule_list() -> str:
    """List scheduled tasks: the ones Heliox made in words, and the others as the system lists them."""
    from pilot.system.read_limits import noticed, with_cut

    if CURRENT_PLATFORM == Platform.WINDOWS:
        answer = await _ask_task_scheduler(_WINDOWS_TASK_LIST_SCRIPT, {"source": _WINDOWS_SOURCE})
        entries = []
        for item in answer.get("tasks") or []:
            next_run = _next_run(item)
            note = f"Next run: {_moment(next_run)}" if next_run else ""
            form = _form_from_windows(str(item.get("xml") or ""))
            entries.append(_entry_line(str(item.get("name") or ""), _windows_command(item), form, note=note))
        lines = [_other_windows_task(item) for item in answer.get("others") or []]
        table = with_cut("\n".join(lines[:50]), min(len(lines), 50), len(lines), "scheduled tasks")
        return noticed(_listed(entries, table)) if entries else table

    if CURRENT_PLATFORM == Platform.MACOS:
        code, out, err = await run_command(["launchctl", "list"])
        if code != 0:
            raise RuntimeError(f"Task list failed: {err.strip()}")
        lines = out.strip().split("\n")
        entries = []
        folder = os.path.dirname(_launch_agent_path("com.pilot"))
        files = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
        for file in files:
            if not (file.startswith("com.pilot.") and file.endswith(".plist")):
                continue
            label = file.removesuffix(".plist")
            command, form = _from_launchd(_load_plist(os.path.join(folder, file)))
            loaded, _out, _err = await run_command(["launchctl", "list", label])
            note = "" if loaded == 0 else "It is not loaded, so it does not run."
            entries.append(_entry_line(label.removeprefix("com.pilot."), command, form, note=note))
        if entries:
            return _listed(entries, "")
        return with_cut(
            "User launch agents:\n" + "\n".join(lines[:30]), min(len(lines), 30), len(lines), "launch agents"
        )

    existing = (await _read_crontab("Task list failed")).strip()
    if not existing:
        return "No crontab configured"
    entries, others = [], []
    for line in existing.splitlines():
        found = re.fullmatch(r"(?!\s*#)(?P<entry>.*\S)\s+# pilot-task:(?P<name>.+?)\s*", line)
        if found is None:
            others.append(line)
            continue
        command, timing, form = _from_crontab(found["entry"])
        entries.append(_entry_line(found["name"], command, form, timing))
    return _listed(entries, "\n".join(others)) if entries else f"Current crontab:\n{existing}"


@dataclass(frozen=True)
class ObservedSchedule:
    """A scheduled task as the platform's scheduler holds it.

    ``command`` is None when the stored definition cannot be read (a launchd plist that is not a valid property
    list). ``form`` is its timing (``pilot.system.schedule_form``), None when no form says it; ``schedule`` holds the
    crontab's own timing text on Linux. ``loaded`` is False when macOS has the plist file but launchd does not list
    the job. ``next_run`` (local time, ISO) is what Task Scheduler answered; launchd and cron do not say.
    """

    command: str | None
    schedule: str = ""
    loaded: bool = True
    form: dict[str, Any] | None = None
    next_run: str = ""


def command_key(command: str) -> str:
    """A command compared the way each scheduler may store it: quoted in another way, with other spaces; on Windows
    quotes dropped and case ignored, because Task Scheduler keeps the program and its arguments apart."""
    if CURRENT_PLATFORM == Platform.WINDOWS:
        return " ".join(command.replace('"', "").split()).casefold()
    try:
        return shlex.join(shlex.split(command))
    except ValueError:
        return " ".join(command.split())


# The next run is a date value of the service, written here year first whatever the region's calendar and format.
_TASK_FACTS = (
    "function NextRun($task) { "
    "try { ([datetime]$task.NextRunTime).ToString('s', [Globalization.CultureInfo]::InvariantCulture) } catch { '' } }; "
    "function TaskLine($task) { "
    "@{ name = [string]$task.Path; state = [int]$task.State; next = (NextRun $task) } }; "
    "function TaskFacts($task) { "
    "$actions = @($task.Definition.Actions | Where-Object { $_.Type -eq 0 } | "
    "ForEach-Object { @{ path = [string]$_.Path; arguments = [string]$_.Arguments } }); "
    "@{ found = $true; name = [string]$task.Name; actions = $actions; xml = [string]$task.Xml; next = (NextRun $task) } }; "
)
_WINDOWS_TASK_ACTIONS_SCRIPT = (
    "$ErrorActionPreference = 'Stop'; "
    + _TASK_FACTS
    + "$service = New-Object -ComObject Schedule.Service; $service.Connect(); $json = $null; "
    "try { $task = $service.GetFolder('\\').GetTask($HelioxArgs['name']) } catch { "
    # The error's number says that there is no such task (or folder); its message is in the display language.
    "$codes = @(); for ($e = $_.Exception; $e; $e = $e.InnerException) { $codes += $e.HResult }; "
    "if ($codes -contains -2147024894 -or $codes -contains -2147024893) { $json = '{\"found\":false}' } "
    "else { throw } }; "
    "if (-not $json) { $json = ConvertTo-Json -Compress -Depth 5 -InputObject (TaskFacts $task) }; "
    "[Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($json))"
)
_WINDOWS_TASK_LIST_SCRIPT = (
    "$ErrorActionPreference = 'Stop'; "
    + _TASK_FACTS
    + "$service = New-Object -ComObject Schedule.Service; $service.Connect(); "
    "$tasks = New-Object System.Collections.ArrayList; $others = New-Object System.Collections.ArrayList; "
    "$root = $service.GetFolder('\\'); "
    "foreach ($task in @($root.GetTasks(1))) { "
    "$source = ''; try { $source = [string]$task.Definition.RegistrationInfo.Source } catch { }; "
    "if ($source -eq $HelioxArgs['source']) { [void]$tasks.Add((TaskFacts $task)) } "
    "else { [void]$others.Add((TaskLine $task)) } }; "
    # A folder that may not be read is left out, as its tasks cannot be named.
    "function AddFolders($folder) { foreach ($inner in @($folder.GetFolders(0))) { "
    "try { foreach ($task in @($inner.GetTasks(1))) { [void]$others.Add((TaskLine $task)) }; AddFolders $inner } "
    "catch { } } }; AddFolders $root; "
    "$json = ConvertTo-Json -Compress -Depth 5 -InputObject @{ tasks = @($tasks); others = @($others) }; "
    "[Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($json))"
)


async def _ask_task_scheduler(script: str, values: dict[str, object]) -> dict[str, Any]:
    code, out, err = await run_powershell(script, values=values)
    if code != 0:
        raise RuntimeError(f"Task observation failed: {err.strip() or out.strip()}")
    try:
        answer = json.loads(base64.b64decode(out.strip().splitlines()[-1]).decode("utf-8"))
    except (IndexError, ValueError, UnicodeDecodeError) as error:
        raise RuntimeError("Task observation returned invalid data") from error
    if not isinstance(answer, dict):
        raise RuntimeError("Task observation returned invalid data")
    return answer


def _windows_command(answer: dict[str, Any]) -> str:
    commands = [
        " ".join(part for part in (str(item.get("path") or ""), str(item.get("arguments") or "")) if part)
        for item in answer.get("actions") or []
        if isinstance(item, dict)
    ]
    return "\n".join(commands)


def _next_run(answer: dict[str, Any]) -> str:
    """When Task Scheduler says the task runs next, or "": a task with no next run answers a date in 1899."""
    text = str(answer.get("next") or "")
    try:
        return text if datetime.fromisoformat(text).year >= 2000 else ""
    except ValueError:
        return ""


def _load_plist(path: str) -> Any:
    """A property list's content, or None when it cannot be read."""
    try:
        with open(path, "rb") as handle:
            return plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError, ExpatError):
        return None


async def observe_schedule(target: str) -> ObservedSchedule | None:
    """Read a Pilot scheduled task back from the platform's scheduler; None when there is no such task.

    Windows asks the Task Scheduler service through its COM interface (not schtasks,
    which created the task); macOS reads the plist file and asks launchd whether the
    job is loaded; Linux reads the installed crontab. Nothing is run or changed.
    Raises RuntimeError when the scheduler refuses to answer.
    """
    if not target:
        raise ValueError("Scheduled task target is required")

    if CURRENT_PLATFORM == Platform.WINDOWS:
        answer = await _ask_task_scheduler(_WINDOWS_TASK_ACTIONS_SCRIPT, {"name": target})
        if not answer.get("found"):
            return None
        return ObservedSchedule(
            command=_windows_command(answer),
            form=_form_from_windows(str(answer.get("xml") or "")),
            next_run=_next_run(answer),
        )

    if CURRENT_PLATFORM == Platform.MACOS:
        plist_name = f"com.pilot.{target}"
        plist_path = _launch_agent_path(plist_name)
        if not os.path.exists(plist_path):
            return None
        code, _out, _err = await run_command(["launchctl", "list", plist_name])
        command, form = _from_launchd(_load_plist(plist_path))
        return ObservedSchedule(command=command, loaded=code == 0, form=form)

    for line in (await _read_crontab("Crontab observation failed")).splitlines():
        entry = _crontab_entry(line, target)
        if entry is not None:
            command, timing, form = _from_crontab(entry)
            return ObservedSchedule(command=command, schedule=timing, form=form)
    return None


async def schedule_exists(target: str) -> bool:
    """Observe whether an exact Pilot scheduled-task target still exists."""
    if not target:
        raise ValueError("Scheduled task target is required")

    if CURRENT_PLATFORM == Platform.WINDOWS:
        answer = await _ask_task_scheduler(_WINDOWS_TASK_ACTIONS_SCRIPT, {"name": target})
        return bool(answer.get("found"))

    if CURRENT_PLATFORM == Platform.MACOS:
        plist_name = f"com.pilot.{target}"
        plist_path = _launch_agent_path(plist_name)
        code, out, err = await run_command(["launchctl", "list", plist_name])
        return os.path.exists(plist_path) or code == 0

    lines = (await _read_crontab("Crontab observation failed")).splitlines()
    return any(_crontab_entry(line, target) is not None for line in lines)


async def schedule_delete(name: str = "", task_id: str | None = None) -> str:
    """Delete a scheduled task.

    A name that matches no task is a failure on every platform, not a success: the person may
    have misnamed it, and the real task would go on running while Heliox said it was gone.
    """
    target = task_id or name
    if not target:
        raise ValueError("Name the scheduled task to delete")
    outside = CURRENT_PLATFORM == Platform.MACOS and "/" in target  # a task is a file in one folder there
    if outside or not await schedule_exists(target):
        raise LookupError(f"No scheduled task is called {target!r}, so nothing was deleted. List them first.")

    if CURRENT_PLATFORM == Platform.WINDOWS:
        code, out, err = await run_command(["schtasks", "/delete", "/tn", target, "/f"])
        if code != 0:
            raise RuntimeError(f"Task delete failed: {err.strip()}")
        return f"Deleted scheduled task: {target}"

    elif CURRENT_PLATFORM == Platform.MACOS:
        plist_name = f"com.pilot.{target}"
        plist_path = _launch_agent_path(plist_name)
        code, out, err = await run_command(["launchctl", "unload", plist_path])
        if os.path.exists(plist_path):
            os.unlink(plist_path)
        return f"Deleted scheduled task: {target}"

    else:  # Linux
        existing = await _read_crontab("Crontab read failed")
        await _install_crontab([line for line in existing.splitlines() if _crontab_entry(line, target) is None])
        return f"Deleted scheduled task: {target}"
