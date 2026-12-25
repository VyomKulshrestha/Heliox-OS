"""Things said to Heliox in passing: kept as a note with the day written out, replaced by a newer note about the
same thing, lapsed after their day, forgettable. Injected clocks; no model."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from pilot.personal.memory_talk import MemoryTalk
from pilot.personal.passing import passing_note
from pilot.workflows.user_profile import UserProfile

THURSDAY = datetime(2026, 11, 12, 11, 0)


@pytest.mark.parametrize(
    ("said", "kept"),
    [
        ("my flight is on Friday", "My flight is on Friday 13 November (said on Thursday 12 November)"),
        ("I moved the meeting to three", "My meeting is at three (said on Thursday 12 November)"),
        ("I moved the standup to Monday", "My standup is on Monday 16 November (said on Thursday 12 November)"),
        ("the review got moved to 20 November", "My review is on 20 November (said on Thursday 12 November)"),
        (
            "my dentist appointment is tomorrow at four",
            "My dentist appointment is tomorrow (Friday 13 November) at four (said on Thursday 12 November)",
        ),
    ],
)
def test_said_in_passing_is_kept_with_the_day_written_out(said, kept):
    assert passing_note(said, THURSDAY).text == kept


@pytest.mark.parametrize(
    "said",
    [
        "my meeting is at three, remind me before",  # a request rides along: the planner's
        "what time is my flight?",
        "my name is Sam",  # the profile's own phrase
        "my sister is Ana",
        "the build is broken",
    ],
)
def test_not_a_note(said):
    assert passing_note(said, THURSDAY) is None


DECEMBER = datetime(2026, 12, 26, 11, 0)  # a Saturday; the next 20th is in the next year


@pytest.mark.parametrize(
    ("said", "day"),
    [
        ("the 20th of January", date(2027, 1, 20)),
        ("the 20th of january at four", date(2027, 1, 20)),
        ("20th January", date(2027, 1, 20)),
        ("20th of January", date(2027, 1, 20)),
        ("20 January", date(2027, 1, 20)),
        ("20 Jan", date(2027, 1, 20)),
        ("January 20th", date(2027, 1, 20)),
        ("January the 20th", date(2027, 1, 20)),
        ("Jan 20", date(2027, 1, 20)),
        ("Jan. 20 at noon", date(2027, 1, 20)),
        ("Sept 9", date(2027, 9, 9)),
        ("may 3", date(2027, 5, 3)),
        ("the 20th of January 2028", date(2028, 1, 20)),
        ("January 20th, 2028", date(2028, 1, 20)),
        ("Jan 20 2028", date(2028, 1, 20)),
        ("20th January, 2028", date(2028, 1, 20)),
        ("Friday, January 1st", date(2027, 1, 1)),
        ("the 31st of December", date(2026, 12, 31)),
        ("the 29th of February", date(2028, 2, 29)),
        ("the 20th", date(2027, 1, 20)),
        ("the 20th at four", date(2027, 1, 20)),
        ("the 31st", date(2026, 12, 31)),
        ("Wednesday the 20th", date(2027, 1, 20)),
    ],
)
@pytest.mark.parametrize("opening", ["my flight is on", "I moved the flight to"])
def test_every_ordinary_way_of_saying_a_date_keeps_the_note_until_that_day(opening, said, day):
    note = passing_note(f"{opening} {said}", DECEMBER)
    assert note.day == day and note.text.startswith("My flight is on ")
    assert datetime.fromtimestamp(note.expires).date() == day + timedelta(days=1)


@pytest.mark.parametrize(
    ("now", "day"),
    [
        (datetime(2026, 12, 19, 9, 0), date(2026, 12, 20)),
        (datetime(2026, 12, 20, 23, 59, 58), date(2026, 12, 20)),  # the 20th itself
        (datetime(2026, 12, 21, 0, 0, 30), date(2027, 1, 20)),
        (datetime(2028, 2, 29, 12, 0), date(2028, 3, 20)),
    ],
)
def test_the_20th_is_the_next_one_and_is_written_out(now, day):
    note = passing_note("my flight is on the 20th", now)
    assert note.day == day
    assert note.text.startswith(f"My flight is on {day:%A} 20 {day:%B} (said on ")


def test_a_day_a_month_does_not_have_is_the_next_month_that_has_it():
    assert passing_note("my flight is on the 31st", datetime(2027, 2, 1, 9, 0)).day == date(2027, 3, 31)
    assert passing_note("my trip is from the 28th to the 3rd", datetime(2026, 12, 1, 9, 0)).day == date(2027, 1, 3)


@pytest.mark.parametrize(
    "said",
    [
        "my review is on the 20th of the month",
        "my party is at noon with 20 of them",
        "my place is at chapter 20",
        "my desk is on the 20th floor",
        "my talk is on the 20th century",
        "my house is in the 5th",
        "my report is on 20 of January's orders",
        "my party is in January 20 guests or more",
        "my class is in January 2027",
        "my lesson is on January 5:30",
        "my meeting is at 3 may be late",
        "my flight is on 31 February",
        "my flight is on Friday the 20th",  # the next 20th is a Wednesday
        "my flight was on the 20th",  # one that is over
        "I moved the meeting to 3 pm",
    ],
)
def test_what_is_not_surely_a_date_is_kept_for_a_week(said):
    note = passing_note(said, DECEMBER)
    assert note.day is None
    assert note.expires == (DECEMBER + timedelta(days=7)).timestamp()


@pytest.mark.asyncio
async def test_the_reply_to_a_date_with_of_says_how_long_it_is_kept(tmp_path):
    profile = UserProfile(tmp_path / "p.json", clock=DECEMBER.timestamp)
    talk = MemoryTalk(profile=lambda: profile, now=lambda: DECEMBER)
    assert await talk.answer("my flight is on the 20th of January") == (
        "Okay, your flight is on the 20th of January. I'll keep that until the day after, unless you say \"forget "
        'about my flight".'
    )
    assert await talk.answer("I moved the flight to the 2nd") == (
        "Okay, your flight is on Saturday the 2nd. I'll keep that until the day after, unless you say \"forget about "
        'my flight".'
    )
    assert [i["text"].split(" (")[0] for i in profile.get()["about"]] == ["My flight is on Saturday 2 January"]


@pytest.mark.asyncio
async def test_kept_replaced_lapsed_and_forgotten(tmp_path):
    clock = [THURSDAY.timestamp()]
    profile = UserProfile(tmp_path / "p.json", clock=lambda: clock[0])
    talk = MemoryTalk(profile=lambda: profile, now=lambda: datetime.fromtimestamp(clock[0]))
    assert await talk.answer("my meeting is at two") == (
        'Okay, your meeting is at two. I\'ll keep that for a week, unless you say "forget about my meeting".'
    )
    assert (await talk.answer("I moved the meeting to three")).startswith("Okay, your meeting is at three.")
    assert [i["text"].split(" (")[0] for i in profile.get()["about"]] == ["My meeting is at three"]
    assert (await talk.answer("my flight is on Friday")).endswith(
        "your flight is on Friday the 13th. I'll keep that until the day after, unless you say \"forget about my "
        'flight".'
    )
    clock[0] += timedelta(days=1).total_seconds()  # the next day: still there
    assert any("My flight is on Friday 13 November" in line for line in profile.context_lines())
    clock[0] += timedelta(days=3).total_seconds()  # Monday: the flight's day is over
    assert not any("flight" in line for line in profile.context_lines())
    await talk.answer("anything at all")  # every answer first drops lapsed notes from the file and memory
    assert "flight" not in (tmp_path / "p.json").read_text(encoding="utf-8")
    assert (await talk.answer("forget about my meeting")).startswith(
        "Okay, I've forgotten that your meeting is at three"
    )
    assert profile.is_empty()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("said", "why"),
    [
        ("my dentist appointment is tomorrow at four", "it is about health"),
        ("my physio session is on Monday", "it is about health"),
        ("my rent payment is on Friday, 1200 euros", "it is about money"),
        ("my bonus is in March", "it is about money"),
        ("my sister's new address is in Leeds, 4 Elm Road", "it is someone else's private details"),
        ("my door code is at the back of the card", "it looks like a password, key or code"),
        ("my password is at the bottom of the drawer", "it looks like a password, key or code"),
    ],
)
async def test_never_kept_whatever_the_wording(tmp_path, said, why):
    profile = UserProfile(tmp_path / "p.json")
    talk = MemoryTalk(profile=lambda: profile, now=lambda: THURSDAY)
    reply = await talk.answer(said)
    assert reply == f"I haven't kept that, because {why}. I don't keep notes like that from things said in passing."
    assert profile.is_empty()


@pytest.mark.asyncio
async def test_one_switch_turns_passing_notes_off(tmp_path):
    on = [False]
    profile = UserProfile(tmp_path / "p.json")
    talk = MemoryTalk(profile=lambda: profile, now=lambda: THURSDAY, notes_enabled=lambda: on[0])
    assert await talk.answer("my flight is on Friday") is None  # left to the conversation; nothing kept
    assert profile.is_empty()
    assert (await talk.answer("remember that the flight is on Friday")).startswith("Remembered")  # asked for: kept
    on[0] = True
    assert (await talk.answer("my train is on Saturday")).startswith(
        "Okay, your train is on Saturday the 14th. I'll keep that until the day after, unless you say"
    )


def test_the_switch_defaults_on_and_loads_from_config():
    from pilot.config import PilotConfig, _merge_config

    assert PilotConfig().memory.passing_notes is True
    assert _merge_config(PilotConfig(), {"memory": {"passing_notes": False}}).memory.passing_notes is False


@pytest.mark.asyncio
async def test_typed_chat_shows_the_same_line(tmp_path):
    """Typed chat has no voice: the reply to a note said in passing is the chat's answer, word for word."""
    from unittest.mock import AsyncMock, MagicMock

    from pilot.config import PilotConfig
    from pilot.server import PilotServer

    config = PilotConfig()
    config.save = MagicMock()
    server = PilotServer(config)
    server._user_profile = UserProfile(tmp_path / "p.json")
    server._memory_talk = MemoryTalk(profile=lambda: server._user_profile, now=lambda: THURSDAY)
    ws = MagicMock()
    ws.send = AsyncMock()
    server._broadcast_notification = AsyncMock()
    result = await server._handle_execute({"input": "my flight is on Friday", "session_id": "chat"}, ws)
    assert result["status"] == "success" and result["explanation"].startswith(
        "Okay, your flight is on Friday the 13th."
    )
    sent = [call.args[0] for call in ws.send.await_args_list]
    assert any(
        "conversation_response" in str(message) and "your flight is on Friday the 13th" in str(message)
        for message in sent
    )
