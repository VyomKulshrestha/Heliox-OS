"""A note said in passing, and a reminder, are confirmed within the spoken word cap whatever the day, and the day that
was understood is named. The clock is always given; the words are counted as the voice says them, dates in words."""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta

import pytest

from pilot.conversation.layer import SPOKEN_WORD_CAP
from pilot.conversation.style import speakable_numbers
from pilot.live.spoken import ordinal_words, year_words
from pilot.personal.memory_talk import MemoryTalk
from pilot.spoken_length import Reply, spoken_form, words_said
from pilot.workflows.reminders import ReminderStore
from pilot.workflows.user_profile import UserProfile

WEEKDAYS = tuple(calendar.day_name)
MONDAY = datetime(2026, 11, 9, 9, 0)
EDGES = [
    datetime(2026, 9, 30, 9, 0),
    datetime(2026, 12, 25, 9, 0),  # a Friday: "Friday" is 1 January
    datetime(2026, 12, 31, 23, 59),
    datetime(2027, 1, 1, 0, 1),
    datetime(2027, 1, 31, 9, 0),
    datetime(2027, 2, 28, 9, 0),
    datetime(2028, 2, 28, 9, 0),
    datetime(2028, 2, 29, 9, 0),
]
TODAYS = [MONDAY + timedelta(days=n) for n in range(7)] + EDGES


async def confirm(tmp_path, said: str, now: datetime) -> tuple[str, str]:
    """(what the window shows, what the voice says)"""
    profile = UserProfile(tmp_path / "profile.json", clock=now.timestamp)
    shown = await MemoryTalk(profile=lambda: profile, now=lambda: now).answer(said)
    spoken = spoken_form(shown, SPOKEN_WORD_CAP, now.date())
    assert words_said(spoken, now.date()) <= SPOKEN_WORD_CAP, spoken
    assert re.search(r'"forget about my [^"]+"', spoken), spoken
    return shown, speakable_numbers(spoken, now.date())


@pytest.mark.asyncio
@pytest.mark.parametrize("weekday", range(7), ids=WEEKDAYS)
@pytest.mark.parametrize("now", TODAYS, ids=lambda now: f"{now:%a-%Y-%m-%d}")
async def test_a_weekday_named_on_any_day(tmp_path, now, weekday):
    ahead = (weekday - now.weekday()) % 7 or 7  # today's own weekday means a week from now
    day = now.date() + timedelta(days=ahead)
    shown, spoken = await confirm(tmp_path, f"my flight is on {WEEKDAYS[weekday]}", now)
    assert spoken == (
        f"Okay, your flight is on {WEEKDAYS[weekday]} the {ordinal_words(day.day)}. I'll keep that until the day "
        'after, unless you say "forget about my flight".'
    )
    assert speakable_numbers(shown, now.date()) == spoken  # said whole


@pytest.mark.asyncio
@pytest.mark.parametrize("now", TODAYS, ids=lambda now: f"{now:%a-%Y-%m-%d}")
async def test_any_date_and_any_length_is_within_the_cap_and_names_the_day(tmp_path, now):
    tail = "at half past ten with the whole design team from the second floor of the other building"
    for ahead in (0, 1, 7, 14, 15, 200, 364):
        day = now.date() + timedelta(days=ahead)
        said = {0: "today", 1: "tomorrow"}.get(ahead, f"on {day.day} {calendar.month_name[day.month]}")
        for thing in ("flight", "quarterly budget review planning meeting"):
            for rest in (" at ten", f" {tail}"):
                shown, spoken = await confirm(tmp_path, f"my {thing} is {said}{rest}", now)
                assert ordinal_words(day.day) in spoken, spoken
                assert rest.strip() in shown and "until the day after" in shown  # the rest is on the screen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("now", "said", "spoken"),
    [
        (EDGES[1], "my flight is today", "Okay, your flight is today (Friday the twenty-fifth). I'll keep"),
        (EDGES[1], "my flight is tomorrow", "Okay, your flight is tomorrow (Saturday the twenty-sixth). I'll keep"),
        (EDGES[1], "my flight is on Friday 29 January", "Okay, your flight is on Friday the twenty-ninth of January."),
        (EDGES[1], "my flight is on Saturday 1 January 2028", "Saturday the first of January twenty twenty-eight. Say"),
        (EDGES[1], "my flight is on Friday 3 March 2028", "of March twenty twenty-eight. Say"),
        (datetime(2027, 12, 1, 9, 0), "my flight is on 29 February", "Okay, your flight is on 29 February. I'll keep"),
        (datetime(2028, 3, 20, 9, 0), "my flight is on 29 February", "is on the twenty-ninth of February. I'll keep"),
    ],
)
async def test_each_distance(tmp_path, now, said, spoken):
    assert spoken in (await confirm(tmp_path, said, now))[1]


@pytest.mark.parametrize(
    ("now", "said", "last_day"),
    [
        (EDGES[1], "my flight is on Friday 3 March 2028", date(2028, 3, 3)),
        (EDGES[1], "my flight is on 20 January", date(2027, 1, 20)),
        (datetime(2027, 12, 1, 9, 0), "my flight is on 29 February", date(2028, 2, 29)),
        (datetime(2028, 3, 20, 9, 0), "my flight is on 29 February", date(2032, 2, 29)),
    ],
)
def test_the_note_is_kept_until_the_day_after_the_date_it_names(now, said, last_day):
    from pilot.personal.passing import passing_note

    note = passing_note(said, now)
    assert note.day == last_day
    assert datetime.fromtimestamp(note.expires).date() == last_day + timedelta(days=1)


@pytest.mark.parametrize("now", TODAYS, ids=lambda now: f"{now:%a-%Y-%m-%d}")
def test_a_reminder_is_confirmed_within_the_cap(tmp_path, now):
    long = "send the signed quarterly report to everyone on the second floor before they all leave for the holidays"
    whens = [f"on {day} at 9:15 am" for day in WEEKDAYS] + [f"every {day} at 9:15 am" for day in WEEKDAYS]
    for when in (*whens, "every weekday at 9:15 am", "every weekend at 9:15 am", "every hour", "tomorrow at 9:15 am"):
        for what in ("stretch", long):
            store = ReminderStore(tmp_path / "r.json", deliver=None, clock=now.timestamp)
            reply = store.answer(f"remind me {when} to {what}")
            assert reply.startswith("Okay, I'll remind you ") and what in reply, reply
            spoken = spoken_form(reply, SPOKEN_WORD_CAP, now.date())
            assert words_said(spoken, now.date()) <= SPOKEN_WORD_CAP, spoken
            store.cancel()


def test_a_reply_with_no_shorter_form_is_said_as_it_is():
    long = " ".join(["word"] * 40)
    assert spoken_form(long, 25) == long
    assert spoken_form(Reply(long, "Shorter.", "Short."), 25) == "Shorter."


@pytest.mark.asyncio
async def test_the_window_shows_it_whole_and_the_voice_says_the_shorter_form(tmp_path):
    """Through the server's voice road, on 25 December, a Friday."""
    from unittest.mock import AsyncMock

    from pilot.config import PilotConfig
    from pilot.server import PilotServer

    now = EDGES[1]
    server = PilotServer(PilotConfig())
    server._wall_clock = lambda: now
    server._user_profile = UserProfile(tmp_path / "profile.json", clock=now.timestamp)
    server._broadcast_notification = AsyncMock()
    server._speak_voice_response = AsyncMock()
    await server._voice_command_dispatch("my flight is on Friday 29 January at half past ten in the morning")
    shown = [
        c.args[1]["message"] for c in server._broadcast_notification.await_args_list if c.args[0] == "voice_result"
    ]
    assert shown[-1].startswith("Okay, your flight is on Friday 29 January at half past ten in the morning. I'll keep")
    assert server._speak_voice_response.await_args.args[0] == (
        'Okay, your flight is on Friday 29 January at half past ten in the morning. Say "forget about my flight" to '
        "drop it."
    )
