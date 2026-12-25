"""Things said to Heliox in passing: "my flight is on Friday", "I moved the meeting to three".

Said to Heliox, these used to reach only the short-term conversation, which lapses after ten quiet minutes, so a day
later "when is my flight?" found nothing. Now they are kept as a note in the person's profile, in their own words with
the day written out ("My flight is on Friday 13 November", said on Thursday 12 November, so "Friday" still means the
right day next week), and Heliox says so: "Noted: ...". A newer note about the same thing replaces the older one ("I
moved the meeting to three" after "my meeting is at two"). Notes lapse by themselves: the day after the date they
name, or a week after they were said when they name none. "Forget about my flight" removes one at once.

Only sentences said or typed to Heliox reach this (never speech overheard near the microphone), it is parsed in code,
and what is kept goes where every profile line goes: the planner's and the conversation model's context.

Never kept this way, whatever the wording (``never_kept``): anything that looks like a password, key or code (the
profile's own refusal also applies); health (appointments with a doctor or dentist, treatment, conditions,
medication); money amounts (a price, a salary, the rent); and other people's private details beyond a name and a
relation (someone's address, number, email, health or money). Heliox says it did not keep it and why. One switch,
``memory.passing_notes`` (on by default), turns the whole thing off.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

# The one rule, for every store. Its patterns stay importable from here: the conversation layer's never_sent
# reads them by name.
from pilot.personal.never_kept import _HEALTH, _MONEY, _PRIVATE_OF_OTHERS, _SECRET, never_kept  # noqa: F401

KEEP_WITHOUT_DATE = timedelta(days=7)

_THING = r"[a-z][\w'-]*(?: [a-z][\w'-]*){0,4}?"
PASSING = re.compile(
    rf"^(?:my|our) (?P<t1>{_THING}) (?:is|are|was)(?: now)? (?P<p1>on|at|in|until|from|tomorrow|today|tonight|next)\b"
    rf"(?P<r1>.*)$"
    rf"|^i(?: have|'ve)? (?:moved|changed|rescheduled|pushed|put) (?:the|my|our) (?P<t2>{_THING}) (?P<p2>to|on|at) "
    rf"(?P<r2>.+)$"
    rf"|^(?:the|my|our) (?P<t3>{_THING}) (?:has been |got |was |is )?(?:moved|changed|rescheduled|pushed) "
    rf"(?P<p3>to|on|at) (?P<r3>.+)$"
)
# A request riding along ("my meeting is at three, remind me before") belongs to the planner, not to a note.
_REQUEST = re.compile(r"\b(?:remind|tell me|book|set|schedule|can you|could you|would you|please|cancel)\b|\?")
_NOT_A_THING = frozenset({"name", "it", "this", "that"})  # secrets are parsed so never_kept can say no
_DAYS = [d.casefold() for d in calendar.day_name]
_MONTHS = [m.casefold() for m in calendar.month_name[1:]]
_MONTH = (
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december"
    r"|(?:jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\b\.?)"
)
_YEAR = r"(?:,? (?P<y>(?:19|20)\d\d)\b)?"
# "20 January", "20th January", "the 20th of January", with or without a year.
_DAY_FIRST = re.compile(
    rf"(?<![\w:./-])(?P<the>the )?(?P<d>\d{{1,2}})(?P<th>st|nd|rd|th)?(?P<of> of)? (?P<m>{_MONTH})(?![\w'’]){_YEAR}",
    re.IGNORECASE,
)
# "January 20", "Jan 20th", "January the 20th", but not a time or a count after the month.
_MONTH_FIRST = re.compile(
    rf"(?<![\w-])(?P<m>{_MONTH}) (?:the )?(?P<d>\d{{1,2}})(?P<th>st|nd|rd|th)?\b"
    rf"(?![:.]\d|%| ?(?:[ap]\.?m\b|o'clock|percent|people|of\b)){_YEAR}",
    re.IGNORECASE,
)
# "the 20th" alone: only where the sentence goes on as it does after a day ("the 20th floor", "the 20th of the month"
# and "the 20th century" are none).
_DAY_ALONE = re.compile(
    r"\bthe (?P<d>\d{1,2})(?:st|nd|rd|th)(?= ?$| ?[,;.)]|\s(?:at|from|until|till|to|through|and|or|in|with|by|before|"
    r"after|around|for|not|instead|because|so|but|morning|afternoon|evening|night)\b)",
    re.IGNORECASE,
)
_BEFORE_A_DAY = frozenset({"", "on", "until", "till", "from", "to", "by", "through", "and", "or", *_DAYS})


@dataclass(frozen=True)
class Note:
    thing: str  # "flight", "meeting": what a newer note replaces
    text: str  # "My flight is on Friday 13 November (said on Thursday 12 November)"
    expires: float  # a timestamp
    day: date | None = None  # the latest day it names; the note is kept until the day after


def _day_words(day: date) -> str:
    return f"{calendar.day_name[day.weekday()]} {day.day} {calendar.month_name[day.month]}"


def _next_date(day: int, month: int, today: date) -> date | None:
    """The day and month as a person means them: this year's, or a later year's once it is more than a week past
    (29 February: the next year that has one). None for a date no year has."""
    for year in range(today.year, today.year + 9):  # 1896 to 1904 and 2096 to 2104 are eight years without one
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if candidate >= today - timedelta(days=7):
            return candidate
    return None


def _resolve(rest: str, today: date, prep: str = "", *, past: bool = False) -> tuple[str, date | None, bool]:
    """Relative days written out, the latest day the note names, and whether ``rest`` begins with a date. ``prep`` is
    the word the sentence has before ``rest``."""
    named: list[date] = []

    def relative(match: re.Match[str]) -> str:
        word = match.group(0).casefold()
        if word in ("today", "tonight"):
            day = today
        elif word == "tomorrow":
            day = today + timedelta(days=1)
        else:
            day = today + timedelta(days=(_DAYS.index(word) - today.weekday()) % 7 or 7)
        named.append(day)
        return f"{match.group(0)} ({_day_words(day)})" if word in ("today", "tonight", "tomorrow") else _day_words(day)

    # A weekday already followed by a date ("Friday 13 November", "Friday, Jan 13") is left as it is.
    pattern = r"\b(?:today|tonight|tomorrow|" + "|".join(_DAYS) + rf")\b(?!,? ?(?:the )?(?:\d|{_MONTH} (?:the )?\d))"
    out = re.sub(pattern, relative, rest, flags=re.IGNORECASE)
    dates = _dates_in(out, prep, today)
    named.extend(day for _start, _end, day in dates)
    out, alone = _days_alone(out, prep, today, past=past)
    named.extend(day for _start, day in alone)
    return out, max(named) if named else None, 0 in {start for start, *_ in (*dates, *alone)}


def _word_before(text: str, start: int, prep: str) -> str:
    """The word a date follows, "" for none; ``prep`` is the one the sentence put before ``text``."""
    before = f"{prep} {text[:start]}".casefold().split()
    return before[-1] if before else ""


def _dates_in(text: str, prep: str, today: date) -> list[tuple[int, int, date]]:
    """(start, end, the day) of each date written with its month."""
    found: list[tuple[int, int, date]] = []
    for pattern in (_DAY_FIRST, _MONTH_FIRST):
        for match in pattern.finditer(text):
            before = _word_before(text, match.start(), prep).rstrip(",")
            said = match.groupdict()
            sure = bool(said["th"] or said.get("the"))
            if any(start < match.end() and match.start() < end for start, end, _day in found):
                continue
            if said.get("of") and not sure:
                continue  # "20 of January's orders"
            if not sure and before in ("at", "around", "about"):
                continue  # "at 3 may be late"
            if not sure and said["m"] in ("may", "march", "mar") and before not in _BEFORE_A_DAY:
                continue  # the verbs: "six of us, 2 may come"
            if pattern is _MONTH_FIRST and not sure and before == "in":
                continue  # "in January 20 guests"
            day, month = int(said["d"]), [m[:3] for m in _MONTHS].index(said["m"].casefold()[:3]) + 1
            try:
                when = date(int(said["y"]), month, day) if said["y"] else _next_date(day, month, today)
            except ValueError:
                continue
            if when is not None:
                found.append((match.start(), match.end(), when))
    return found


def _next_day_of_month(day: int, start: date) -> date | None:
    """The first ``day``th on or after ``start``, in a month that has one."""
    for ahead in range(12):
        year, month = divmod(start.month - 1 + ahead, 12)
        try:
            candidate = date(start.year + year, month + 1, day)
        except ValueError:
            continue
        if candidate >= start:
            return candidate
    return None


def _days_alone(text: str, prep: str, today: date, *, past: bool) -> tuple[str, list[tuple[int, date]]]:
    """ "The 20th" written out as the next one ("Wednesday 20 January"), and those days. In "from the 28th to the 3rd"
    the 3rd is the one after the 28th. ``past``: "my flight was on the 20th" is about one that is over."""
    if past:
        return text, []
    found: list[tuple[int, date]] = []
    out, at = "", 0
    for match in _DAY_ALONE.finditer(text):
        before = _word_before(text, match.start(), prep).rstrip(",")
        if before not in _BEFORE_A_DAY:
            continue
        joined = bool(found) and text[at : match.start()].strip().casefold() in (
            "to",
            "until",
            "till",
            "through",
            "and",
        )
        day = _next_day_of_month(int(match["d"]), found[-1][1] if joined else today)
        if day is None or (before in _DAYS and _DAYS.index(before) != day.weekday()):
            continue  # "Friday the 13th" when the next 13th is no Friday: which one is not certain
        written = f"{day.day} {calendar.month_name[day.month]}" if before in _DAYS else _day_words(day)
        out += text[at : match.start()] + written
        at = match.end()
        found.append((match.start(), day))
    return out + text[at:], found


def passing_note(said: str, now: datetime) -> Note | None:
    """A note from a sentence said in passing, or None when it is not one."""
    text = " ".join(said.split()).strip().rstrip(".!")
    low = text.casefold()
    if _REQUEST.search(low):
        return None
    match = PASSING.match(low)
    if match is None:
        return None
    thing = (match["t1"] or match["t2"] or match["t3"] or "").strip()
    prep = (match["p1"] or match["p2"] or match["p3"] or "").strip()
    rest = (match["r1"] if match["t1"] else match["r2"] if match["t2"] else match["r3"] or "").strip(" ,")
    if not thing or thing.split()[-1] in _NOT_A_THING:
        return None
    # Keep the person's own capitals for the rest ("Gate B12", "Lisbon").
    start = low.rfind(rest) if rest else -1
    rest = text[start : start + len(rest)] if start >= 0 else rest
    if prep in ("tomorrow", "today", "tonight", "next"):
        rest, prep = f"{prep} {rest}".strip(), ""
    if not rest:
        return None
    today = now.date()
    past = bool(match["t1"]) and re.search(r" was(?: now)? $", low[: match.start("p1")]) is not None
    rest, day, dated = _resolve(rest, today, prep, past=past)
    if prep == "to":
        prep = "on" if dated or re.match(r"(?i)(?:" + "|".join(_DAYS) + r"|tomorrow)\b", rest) else "at"
    said_on = _day_words(today)
    body = f"My {thing} is {prep} {rest}".replace("  ", " ")
    if day is not None:
        expires = datetime.combine(day + timedelta(days=1), time(23, 59)).timestamp()
    else:
        expires = (now + KEEP_WITHOUT_DATE).timestamp()
    return Note(thing=thing, text=f"{body} (said on {said_on})", expires=expires, day=day)


__all__ = ["Note", "never_kept", "passing_note"]
