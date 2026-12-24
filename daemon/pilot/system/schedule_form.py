"""The one form a system schedule is written in, the same on Windows, macOS and Linux.

A schedule is a small object whose "every" names its kind. Every time is the computer's own local time:

    {"every": "once", "date": "2027-03-05", "at": "09:00"}
    {"every": "minutes", "count": 30}            {"every": "hours", "count": 2}
    {"every": "day", "at": "09:00"}
    {"every": "week", "on": ["mon", "wed"], "at": "18:05"}
    {"every": "month", "day": 31, "at": "06:00"}  a month without that day is skipped

``canonical`` turns what a plan holds into that form (one spelling for one schedule, so two can be compared), and
translates the texts earlier versions kept (a crontab timing, a ``schtasks /sc`` text) when they have one meaning.
Anything else stays as it was and is refused by ``refusal``. ``words`` says a form in words. This module is pure: it
reads no clock and asks no system; ``pilot.system.scheduler`` writes a form for each system and reads it back.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Collection
from datetime import date, datetime
from typing import Any

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MONTHS = (
    "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
    "December",
)  # fmt: skip
_WORKDAYS = list(WEEKDAYS[:5])
_CRON_DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
_TIME = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# The intervals cron keeps evenly: a step of minutes that divides an hour, a step of hours that divides a day.
CRON_MINUTES = (1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30)
CRON_HOURS = (1, 2, 3, 4, 6, 8, 12)

NAME_LIMIT = 64
COMMAND_LIMIT = 261  # what schtasks takes; the same everywhere


# ── reading a schedule ───────────────────────────────────────────────


def _time(value: Any) -> str | None:
    found = _TIME.fullmatch(value.strip()) if isinstance(value, str) else None
    return f"{int(found.group(1)):02d}:{found.group(2)}" if found else None


def _weekday(value: Any) -> str | None:
    text = value.strip().casefold() if isinstance(value, str) else ""
    return next((day for day in WEEKDAYS if text in {day, day[:3]}), None)


def _whole(value: Any, low: int, high: int) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high else None


def _interval(minutes: int) -> dict[str, Any] | None:
    if not 1 <= minutes < 24 * 60:
        return None
    if minutes % 60 == 0:
        return {"every": "hours", "count": minutes // 60}
    return {"every": "minutes", "count": minutes}


def _weekly(days: list[str | None], at: str | None) -> dict[str, Any] | None:
    if not days or None in days or at is None:
        return None
    chosen = [day for day in WEEKDAYS if day in days]
    if len(chosen) == 7:
        return {"every": "day", "at": at}
    return {"every": "week", "on": chosen, "at": at}


_KEYS = {
    "once": {"date", "at"},
    "minutes": {"count"},
    "hours": {"count"},
    "day": {"at"},
    "week": {"on", "at"},
    "month": {"day", "at"},
}


def _from_object(value: dict[str, Any]) -> dict[str, Any] | None:
    given = {key: item for key, item in value.items() if item is not None}
    kind = given.pop("every", None)
    if not isinstance(kind, str) or _KEYS.get(kind) != set(given):
        return None  # a key that kind does not have changes the meaning, so it is never dropped
    if kind == "minutes":
        count = _whole(given["count"], 1, 24 * 60 - 1)
        return _interval(count) if count else None
    if kind == "hours":
        count = _whole(given["count"], 1, 23)
        return _interval(count * 60) if count else None
    at = _time(given["at"])
    if at is None:
        return None
    if kind == "once":
        day = given["date"]
        if not isinstance(day, str) or not _DATE.fullmatch(day):
            return None
        try:
            return {"every": "once", "date": date.fromisoformat(day).isoformat(), "at": at}
        except ValueError:
            return None
    if kind == "day":
        return {"every": "day", "at": at}
    if kind == "week":
        days = given["on"]
        return _weekly([_weekday(day) for day in days], at) if isinstance(days, list) else None
    number = _whole(given["day"], 1, 31)
    return {"every": "month", "day": number, "at": at} if number else None


def _number(text: str, low: int, high: int) -> int | None:
    return int(text) if re.fullmatch(r"[0-9]{1,4}", text) and low <= int(text) <= high else None


def _cron_weekdays(field: str) -> list[str | None]:
    days: list[str | None] = []
    for part in field.casefold().split(","):
        ends = [
            _CRON_DAYS.index(end) if end in _CRON_DAYS else _number(end, 0, 7) for end in part.split("-", 1)
        ]  # Sunday is 0 and 7
        if None in ends or ends[0] > ends[-1]:  # type: ignore[operator]
            return [None]
        days += [WEEKDAYS[(number - 1) % 7] for number in range(ends[0], ends[-1] + 1)]  # type: ignore[arg-type, operator]
    return days


_CRON_NAMES = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
}


def from_cron(text: str) -> dict[str, Any] | None:
    """The form of a crontab timing that has one, else None."""
    fields = _CRON_NAMES.get(text.strip().casefold(), text).split()
    if len(fields) != 5 or fields[3] != "*":
        return None
    minute, hour, day, _month, weekday = fields
    if day == weekday == "*":
        if hour == "*":
            step = 1 if minute == "*" else _number(minute[2:], 1, 59) if minute.startswith("*/") else None
            if step in CRON_MINUTES:  # cron runs any other step unevenly, so it has no single meaning here
                return _interval(step)
            return _interval(60) if _number(minute, 0, 0) == 0 else None
        if hour.startswith("*/"):
            step = _number(hour[2:], 1, 23)
            return _interval(step * 60) if step in CRON_HOURS and _number(minute, 0, 0) == 0 else None
    at_hour, at_minute = _number(hour, 0, 23), _number(minute, 0, 59)
    if at_hour is None or at_minute is None:
        return None
    at = f"{at_hour:02d}:{at_minute:02d}"
    if day == weekday == "*":
        return {"every": "day", "at": at}
    if day == "*":
        return _weekly(_cron_weekdays(weekday), at)
    number = _number(day, 1, 31)
    return {"every": "month", "day": number, "at": at} if number and weekday == "*" else None


def from_schtasks(text: str) -> dict[str, Any] | None:
    """The form of a ``schtasks /sc`` text ("DAILY /ST 09:00") that says everything, else None: one without its start
    time or day took them from the moment it was made, and a date is written the way one computer's region writes it."""
    kind, *rest = text.upper().split() or [""]
    if len(rest) % 2:
        return None
    options = dict(zip(rest[::2], rest[1::2], strict=True))
    if len(options) * 2 != len(rest):
        return None
    every = _number(options.pop("/MO", "1"), 1, 1439)
    if every is None:
        return None
    if kind in {"MINUTE", "HOURLY"}:
        if options or (kind == "HOURLY" and every > 23):
            return None
        return _interval(every * (60 if kind == "HOURLY" else 1))
    at, day = _time(options.pop("/ST", None)), options.pop("/D", None)
    if options or at is None or every != 1:
        return None
    if kind == "DAILY" and day is None:
        return {"every": "day", "at": at}
    if kind == "WEEKLY" and day is not None:
        return _weekly([_weekday(part) for part in day.split(",")], at)
    if kind == "MONTHLY" and day is not None and (number := _number(day, 1, 31)):
        return {"every": "month", "day": number, "at": at}
    return None


def parse(value: Any) -> dict[str, Any] | None:
    """The canonical form of a schedule as a plan, a stored step or an earlier version holds it, or None."""
    if isinstance(value, dict):
        return _from_object(value)
    if isinstance(value, str):
        return from_cron(value) or from_schtasks(value)
    return None


def canonical(value: Any) -> Any:
    """``value`` as its canonical form; unchanged when it has none (``refusal`` then says so)."""
    form = parse(value)
    return value if form is None else form


# ── words ────────────────────────────────────────────────────────────


def _listed(items: list[str], last: str = "and") -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} {last} {items[-1]}"


def _clock(at: str) -> str:
    hour, minute = at.split(":")
    return f"{int(hour)}:{minute}"


def _interval_words(minutes: int) -> str:
    count, unit = (minutes // 60, "hour") if minutes % 60 == 0 else (minutes, "minute")
    return f"every {unit}" if count == 1 else f"every {count} {unit}s"


def moment_words(moment: datetime) -> str:
    """A date and time in English whatever the system's language: Friday 15 January 2027 at 9:00."""
    day = WEEKDAYS[moment.weekday()].capitalize()
    return f"{day} {moment.day} {MONTHS[moment.month - 1]} {moment.year} at {moment.hour}:{moment.minute:02d}"


def local_now() -> datetime:
    """This computer's date and time, with its time zone."""
    return datetime.now().astimezone()


def now_line(moment: datetime | None = None) -> str:
    """The date, the weekday, the time and the time zone for a model that has to work out "tomorrow at 9", in words
    and as the numbers a step is written with. It changes every minute: never part of a cached prompt."""
    moment = moment or local_now()
    offset = moment.strftime("%z")
    name = " ".join((moment.tzname() or "").split())
    zone = f"UTC{offset[:3]}:{offset[3:5]}" if offset else ""
    zones = [part for part in (name if name != zone else "", zone) if part]
    return f"Now on this computer: {', '.join([moment_words(moment), moment.strftime('%Y-%m-%d'), *zones])}."


def once_at(form: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(f"{form['date']}T{form['at']}")


def words(form: dict[str, Any], *, brief: bool = False) -> str:
    """A canonical form in words, to stand inside a sentence: "every weekday at 9:00". ``brief`` leaves out what a
    month without the day does and the weekday of a date (for speech, when the screen shows the whole sentence)."""
    kind = form["every"]
    if kind == "once":
        moment = moment_words(once_at(form))
        return f"once on {moment.split(' ', 1)[1] if brief else moment}"
    if kind in {"minutes", "hours"}:
        return _interval_words(form["count"] * (60 if kind == "hours" else 1))
    at = _clock(form["at"])
    if kind == "day":
        return f"every day at {at}"
    if kind == "week":
        days = "weekday" if form["on"] == _WORKDAYS else _listed([day.capitalize() for day in form["on"]])
        return f"every {days} at {at}"
    skipped = f", skipping months without a day {form['day']}" if form["day"] > 28 and not brief else ""
    return f"on day {form['day']} of every month at {at}{skipped}"


# ── refusing ─────────────────────────────────────────────────────────

_CAN_DO = (
    "I can do once at a date and time, every so many minutes or hours, or a set time every day, on chosen weekdays "
    "or on one day of each month."
)


def _quoted_text(text: str) -> str:
    plain = "".join(char if char.isprintable() else " " for char in text)
    plain = " ".join(plain.replace("'", "").split())
    return f"'{plain[:57].rstrip()}...'" if len(plain) > 60 else f"'{plain}'" if plain else "without a time"


def _interval_offer(minutes: int, *, cron: bool) -> str:
    """The interval itself, or the nearest ones cron keeps evenly."""
    if not cron:
        return _interval_words(minutes)
    kept = [*CRON_MINUTES, *(60 * hours for hours in CRON_HOURS)]
    if minutes in kept:
        return _interval_words(minutes)
    near = [max(step for step in kept if step < minutes), *[step for step in kept if step > minutes][:1]]
    return _listed([_interval_words(step) for step in near], "or")


def _interval_with_days(value: Any, *, cron: bool) -> tuple[str, str] | None:
    """(the wish in words, what can be done) for an interval asked for on some weekdays only."""
    if not isinstance(value, dict) or not isinstance(value.get("on"), list):
        return None
    interval = _from_object({key: item for key, item in value.items() if key != "on"})
    days = [_weekday(day) for day in value["on"]]
    if interval is None or interval["every"] not in {"minutes", "hours"} or not days or None in days:
        return None
    chosen = [day for day in WEEKDAYS if day in days]
    named = "weekdays" if chosen == _WORKDAYS else _listed([f"{day.capitalize()}s" for day in chosen])
    minutes = interval["count"] * (60 if interval["every"] == "hours" else 1)
    return (
        f"'{_interval_words(minutes)} on {named}'",
        f"I can do {_interval_offer(minutes, cron=cron)}, or {named} at a set time.",
    )


def refusal(value: Any, *, cron: bool, where: str, now: datetime | None = None) -> str:
    """Why this schedule cannot be set, with what can be; "" when it can. ``cron``: the system keeps schedules in a
    crontab. ``where``: "this Mac" or "this computer". ``now`` (local time): a single run must come after it."""
    form = parse(value)
    if form is None:
        with_days = _interval_with_days(value, cron=cron)
        if with_days is not None:
            return f"I can't schedule {with_days[0]} on {where}. {with_days[1]}"
        wish = _quoted_text(value) if isinstance(value, str) else "that"
        return f"I can't schedule {wish} on {where}. {_CAN_DO}"
    if form["every"] in {"minutes", "hours"}:
        minutes = form["count"] * (60 if form["every"] == "hours" else 1)
        offer = _interval_offer(minutes, cron=cron)
        if offer != _interval_words(minutes):
            return f"I can't schedule '{_interval_words(minutes)}' on {where}. I can do {offer}."
    if form["every"] == "once" and now is not None and once_at(form) <= now:
        return (
            f"I can't schedule something for {moment_words(once_at(form))}, because that time has passed. "
            "Give me a later date or time."
        )
    return ""


_DAY_NAME = "|".join(f"{day}s?" for day in WEEKDAYS)
_ASKED_INTERVAL = re.compile(
    r"^\W*(?:(?:hey|ok|okay|heliox|please|can you|could you),? )*(?:run|start|launch|execute|schedule)\b.*\bevery "
    r"(?P<count>\d{1,4}) ?(?P<unit>minute|min|hour|hr)s?"
    rf"(?: (?:only )?(?:on )?(?P<days>week ?days|weekends?|(?:{_DAY_NAME})(?:(?:,? and |, ?| )(?:{_DAY_NAME}))*)(?: only)?)?$",
    re.IGNORECASE,
)


def asked_interval(request: str) -> dict[str, Any] | None:
    """The interval a request to run something ends with ("... every 45 minutes on weekdays"), in the form a plan
    writes it, its days beside it; None for any other wording."""
    found = _ASKED_INTERVAL.match(" ".join(str(request or "").split()).rstrip(" .!?"))
    if found is None:
        return None
    unit = "hours" if found["unit"].casefold().startswith("h") else "minutes"
    form: dict[str, Any] = {"every": unit, "count": int(found["count"])}
    said = (found["days"] or "").casefold().replace(" ", "")
    if said.startswith("weekday"):
        form["on"] = list(_WORKDAYS)
    elif said.startswith("weekend"):
        form["on"] = list(WEEKDAYS[5:])
    elif said:
        form["on"] = [day for day in WEEKDAYS if day in said]
    return form


# ── names and commands ───────────────────────────────────────────────

_NAME = re.compile(r"\w(?:[\w .-]*[\w-])?")
_VARIABLE = re.compile(r"`|\$[A-Za-z_({]|%[A-Za-z_][A-Za-z0-9_]+%")
_OPERATORS = frozenset("|&;<>()*?")
# Words a shell carries out itself: there is no such program for the scheduler to start.
_SHELL_WORDS = frozenset(
    {
        "!", ".", ":", "alias", "builtin", "case", "cd", "command", "eval", "exec", "export", "for", "function", "if",
        "set", "source", "time", "trap", "unset", "until", "while", "{",
    }
)  # fmt: skip


def name_refusal(name: str) -> str:
    """Why a task cannot have this name, or "". A name is never a path, an option or more than one line."""
    if len(name) <= NAME_LIMIT and _NAME.fullmatch(name) and ".." not in name:
        return ""
    return (
        "I can't schedule a task with that name. Use letters, numbers, spaces, dots, dashes or underscores, starting "
        f"with a letter or number, up to {NAME_LIMIT} characters."
    )


def _outside_quotes(command: str, quotes: str) -> str | None:
    """The characters of a command that stand outside quotes, or None when a quote is not closed."""
    kept, open_quote = [], ""
    for char in command:
        if open_quote:
            open_quote = "" if char == open_quote else open_quote
        elif char in quotes:
            open_quote = char
        else:
            kept.append(char)
    return None if open_quote else "".join(kept)


# Programs that run another one with administrator rights: a scheduled task runs with the person's own.
_ELEVATORS = frozenset({"sudo", "su", "doas", "pkexec", "runas", "gsudo"})
_PROGRAM_SUFFIX = re.compile(r"\.(?:exe|com|cmd|bat)$")


def program_names(program: str) -> set[str]:
    """The ways a program is named, ignoring case: as written, by its file name, and without a Windows suffix."""
    written = program.strip().casefold()
    name = re.split(r"[\\/]", written)[-1]
    return {written, name, _PROGRAM_SUFFIX.sub("", name)}


def blocked_refusal(command: str, blocked: Collection[str], *, windows: bool) -> str:
    """Why the person's own list of blocked commands keeps this one from being scheduled, or ""."""
    try:
        program = split_command(command, windows=windows)[0]
    except (ValueError, IndexError):
        return ""  # refused by command_refusal
    names = program_names(program)
    hit = next((item for item in blocked if item.strip().casefold() in names or program_names(item) & names), None)
    if hit is None:
        return ""
    return f"I can't schedule {hit}, because you have blocked that command in Settings."


def split_command(command: str, *, windows: bool) -> list[str]:
    """A command as its program and arguments. On Windows a program receives its arguments as one text, so the list is
    the program and that text. Raises ValueError when a quote is not closed."""
    text = command.strip()
    if not windows:
        return shlex.split(text)
    if _outside_quotes(text, '"') is None:
        raise ValueError("No closing quotation")
    found = re.match(r'"([^"]*)"\s*|(\S+)\s*', text)
    if not found:
        return []
    program = found.group(1) if found.group(1) is not None else found.group(2)
    rest = text[found.end() :]
    return [program, rest] if rest else [program]


def command_refusal(command: str, *, windows: bool) -> str:
    """Why this command cannot be scheduled, or "": the scheduler starts one program with its arguments and no shell,
    so anything only a shell understands is refused instead of reaching the program as an argument."""
    text = command.strip()
    if not text:
        return "I can't schedule a task without a command. Tell me which program or script to run."
    if len(text) > COMMAND_LIMIT:
        return (
            f"I can't schedule a command longer than {COMMAND_LIMIT} characters. Put it in a script file and I can "
            "schedule that file."
        )
    if not text.isprintable():
        return (
            "I can't schedule a command with line breaks or hidden characters in it. Put it in a script file and I "
            "can schedule that file."
        )
    outside = _outside_quotes(text, '"' if windows else "\"'")
    try:
        parts = split_command(text, windows=windows)
    except ValueError:
        parts = []
    if outside is None or not parts:
        return "I can't schedule that command, because a quote in it is not closed."
    program = parts[0]
    home = any(word.startswith("~") for word in text.replace('"', " ").replace("'", " ").split())
    if (
        _VARIABLE.search(text)
        or _OPERATORS & set(outside)
        or home
        or program.casefold() in _SHELL_WORDS
        or "=" in program
    ):
        return (
            "I can't schedule that command, because the scheduler starts one program and no shell: pipes, redirects, "
            "variables, wildcards and several commands need one. Put them in a script file and I can schedule that file."
        )
    if program_names(program) & _ELEVATORS:
        return "I can't schedule a command that asks for administrator rights. A scheduled task runs with your own."
    if not program.strip() or program.startswith("-"):
        return "I can't schedule that command, because it does not start with a program or a script."
    return ""
