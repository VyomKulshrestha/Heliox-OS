"""Telling Heliox what to remember and forget, and asking what it knows, in the words people use.

The profile (``pilot.workflows.user_profile``) already takes "remember that I ...", "my sister is Ana", "I prefer
...", "forget that I ..." and "what do you know about me". Measured against ordinary phrasing, these slipped past it
and went to the planner as tasks (a model call and a plan for a sentence that only needed storing):

* "remember that the stand-up is at ten on Mondays", "remember my car is a blue Corolla", "note that Ana is vegan":
  anything not starting with "I";
* "what did I tell you about my car?", "what do you know about Ana?", "do you remember anything about the stand-up?";
* "forget what I just told you", "forget that last one";
* "forget that the stand-up is at ten" when nothing matched: the planner was asked to forget something.

This handler takes those, after the profile's own handler, and answers in one sentence that says exactly what was
stored, found or removed. Storing goes through ``UserProfile.add`` (so keys and passwords are refused and the entry
is mirrored into long-term memory); forgetting goes through ``UserProfile`` too, which retracts the mirrored fact.
English phrasing only; another language falls through to the conversation layer, which can still answer.
"""

from __future__ import annotations

import calendar
import logging
import re
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from pilot.personal.context import words
from pilot.personal.passing import Note, never_kept, passing_note
from pilot.spoken_length import Reply
from pilot.workflows.user_profile import forgotten_sentence, kept_sentence, said_on, spoken_fact

logger = logging.getLogger("pilot.personal.memory_talk")

_NORM = re.compile(r"[^\w\s'-]")

REMEMBER = re.compile(
    r"^(?:please )?(?:remember|keep in mind|note|make a note|bear in mind)(?: that)? (?P<text>.+)$", re.IGNORECASE
)
RECALL = re.compile(
    r"^(?:please )?(?:what did i (?:tell|say to) you about|what have i told you about|what do you know about"
    r"|what do you remember about|do you remember (?:anything )?about|tell me what you know about"
    r"|what did i say about) (?P<what>.+?)\??$",
    re.IGNORECASE,
)
# What a person asks about the kinds of fact Heliox keeps, in their own words: "when do I stop work?", "where do I
# live?", "who is my manager?", "what do I prefer?", "when is my flight?". Answered only when something stored
# matches; anything else ("when is my meeting?" with nothing kept about it) goes on to the planner or the model.
ASK = re.compile(
    r"^(?:so |and |remind me,? )?(?:when|where|what time|who|what|how|which)(?:'s| is| are| do| does| did| am| was"
    r"| were)? (?:i|my|me)\b ?(?P<what>.*?)\??$",
    re.IGNORECASE,
)
_ASK_FILLER = frozenset({"i", "my", "me", "do", "does", "did", "usually", "normally", "again", "the", "a", "an", "at"})
# "When did I tell you about my flight?": the one question whose answer includes the day it was said.
WHEN_SAID = re.compile(
    r"^(?:so )?when did i (?:tell you|say|mention)(?: that| about)? (?P<what>.+?)\??$", re.IGNORECASE
)
FORGET_LAST = re.compile(
    r"^(?:please )?forget (?:what i just (?:said|told you)|that last (?:one|thing)|the last thing i (?:said|told you))$"
)
FORGET = re.compile(r"^(?:please )?forget (?:that |about )?(?P<what>.+?)$")
_SELF = frozenset({"me", "myself", "me please"})
_TOO_VAGUE = frozenset({"it", "that", "this", "them", "him", "her", "everything", "anything", "something"})
# "remember to buy milk" is a reminder, and "remember when ..." is a question: neither is a fact to keep.
_NOT_A_FACT = re.compile(r"^(?:to|when|where|how|what|why|who|if|whether|the time|me)\b", re.IGNORECASE)
# A fact states something: "remember that thing we talked about" has no verb that states anything.
_STATES = re.compile(
    r"\b(?:is|are|was|were|has|have|had|\w+'s|starts?|ends?|lives?|works?|likes?|loves?|hates?|needs?|wants?"
    r"|prefers?|goes|takes?|uses?|costs?|opens?|closes?|meets?|runs?|can|can't|cannot|will|won't|should|must"
    r"|doesn't|don't|isn't|aren't|wasn't|weren't|never|always|usually)\b",
    re.IGNORECASE,
)


def _normalize(text: str) -> str:
    return " ".join(_NORM.sub(" ", text.casefold()).split())


def _clean(text: str) -> str:
    return " ".join(text.split()).strip().rstrip(".!")


_DAY_DATE = re.compile(
    r"\b(?P<wd>Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) (?P<d>\d{1,2}) (?P<m>January|February|March"
    r"|April|May|June|July|August|September|October|November|December)\b"
    r"(?!,? 20\d\d\b)"  # a date said with its year keeps it
)
_MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                "November", "December")  # fmt: skip


def _ordinal(day: int) -> str:
    return f"{day}{'th' if 10 <= day % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(day % 10, 'th')}"


def _near_date(text: str, now: datetime) -> str:
    """ "Friday 13 November" said within a fortnight of it is "Friday the 13th", as a person says it."""

    def near(found: re.Match[str]) -> str:
        for year in (now.year, now.year + 1, now.year - 1):  # on 25 December, 1 January is a week away
            try:
                when = date(year, _MONTH_NAMES.index(found["m"]) + 1, int(found["d"]))
            except ValueError:
                continue
            if abs((when - now.date()).days) <= 14:
                return f"{found['wd']} the {_ordinal(when.day)}"
        return found.group(0)

    return _DAY_DATE.sub(near, text)


def _day_said(day: date, now: datetime) -> str:
    """ "Friday the 1st" within a fortnight, else "Friday 29 January", with the year when it is not this one."""
    said = f"{calendar.day_name[day.weekday()]} {day.day} {_MONTH_NAMES[day.month - 1]}"
    near = _near_date(said, now) if abs((day - now.date()).days) <= 14 else said
    return near if near != said or day.year == now.year else f"{said} {day.year}"


def _second_person(text: str) -> str:
    for first, second in (("I'm ", "you're "), ("I am ", "you are "), ("I've ", "you've "), ("I ", "you ")):
        if text.startswith(first):
            return second + text[len(first) :]
    return re.sub(r"\bmy\b", "your", text)


class MemoryTalk:
    """Phrase handler over a ``UserProfile`` and the person's goals. ``answer`` returns None when not a phrase."""

    def __init__(
        self,
        *,
        profile: Callable[[], Any],
        goals: Callable[[], list[dict[str, Any]]] = list,
        now: Callable[[], datetime] = datetime.now,
        notes_enabled: Callable[[], bool] = lambda: True,
    ) -> None:
        self._profile = profile
        self._goals = goals
        self._now = now
        self._notes_enabled = notes_enabled  # memory.passing_notes

    async def answer(self, text: str) -> str | None:
        profile = self._profile()
        if profile is None:
            return None
        raw = " ".join(str(text).split()).strip()
        normalized = _normalize(raw)
        if not normalized:
            return None
        prune = getattr(profile, "prune_lapsed", None)
        if prune is not None:
            try:
                await prune()  # notes said in passing whose day is over leave the profile and long-term memory
            except Exception:
                logger.warning("Could not remove lapsed notes", exc_info=True)

        if FORGET_LAST.match(normalized):
            removed = await profile.forget_last()
            return forgotten_sentence(removed) if removed else "You haven't told me anything to forget yet."

        when = WHEN_SAID.match(raw)
        if when:
            return self.recall(_clean(when.group("what")), when_said=True)

        recall = RECALL.match(raw)
        if recall:
            what = _clean(recall.group("what"))
            if _normalize(what) in _SELF:
                return None  # "what do you know about me" is the profile's own reply
            return self.recall(what)

        asked = ASK.match(_normalize(raw))
        if asked:
            topic = " ".join(w for w in asked.group("what").split() if w not in _ASK_FILLER)
            if topic and words(topic):
                # Notes said in passing are left to the model, which sees them with the rest of the context.
                found = self.recall(topic, passing=False)
                if found.startswith("You told me"):
                    return found

        remember = REMEMBER.match(raw)
        if remember:
            fact = _clean(remember.group("text"))
            if (
                not fact
                or _NOT_A_FACT.match(fact)
                or _normalize(fact) in _TOO_VAGUE
                or len(fact.split()) < 3
                or not _STATES.search(fact)
            ):
                return None
            if re.match(r"(?i)^i\b", fact):
                return None  # the profile's own phrase, which it already declined
            try:
                entry = await profile.add("about", fact)
            except ValueError as error:
                return str(error)
            return kept_sentence(entry)

        forget = FORGET.match(normalized)
        if forget:
            what = forget.group("what").strip()
            if what in _TOO_VAGUE or not words(what):
                return None
            removed = await profile.forget_matching(what)
            if removed:
                return forgotten_sentence(removed)
            return f"I don't have anything stored about {what}, so there was nothing to forget."

        if not self._notes_on():
            return None
        note = passing_note(raw, self._now())
        if note is not None:
            why = never_kept(raw)
            if why:
                return f"I haven't kept that, because {why}. I don't keep notes like that from things said in passing."
            return await self._keep(profile, note)
        return None

    def _notes_on(self) -> bool:
        try:
            return bool(self._notes_enabled())
        except Exception:
            return True

    async def _keep(self, profile: Any, note: Note) -> str | None:
        """Keep a note said in passing, replacing an older note about the same thing."""
        for item in list(profile.get().get("about") or []):
            if item.get("note_thing") == note.thing:
                await profile.delete(item["id"])
        try:
            entry = await profile.add("about", note.text, note_thing=note.thing, expires=f"{note.expires:.0f}")
        except ValueError as error:
            return str(error)
        now = self._now()
        fact = spoken_fact(entry["text"])
        kept = f"Okay, {_near_date(fact, now)}." if fact else f'Noted: "{entry["text"].split(" (said on ")[0]}".'
        until = "until the day after" if note.day else "for a week"
        forget = f'"forget about my {note.thing}"'
        noted = f"Okay, noted for {_day_said(note.day, now)}." if note.day else "Okay, noted."
        return Reply(
            f"{kept} I'll keep that {until}, unless you say {forget}.",
            f"{kept} Say {forget} to drop it.",
            f"{noted} Say {forget} to drop it.",
        )

    def recall(self, what: str, *, passing: bool = True, when_said: bool = False) -> str:
        """Everything stored that mentions ``what``, read back in the second person (``passing=False``: leaving out
        notes said in passing). The day a note was said is named only when that was the question (``when_said``)."""
        profile = self._profile()
        asked = words(what)
        if not asked:
            return f"You haven't told me anything about {what}."
        found: list[str] = []
        data = profile.get() if profile is not None else {}
        for key in ("about", "people", "prefers"):
            for item in data.get(key) or []:
                if not passing and item.get("note_thing"):
                    continue
                body = f"{item.get('text', '')} {item.get('name', '')} {item.get('relation', '')}"
                if asked <= words(body) or (len(asked) > 1 and len(asked & words(body)) >= 2):
                    text = str(item.get("text", ""))
                    day = said_on(text)
                    text = _near_date(spoken_fact(text) or text.split(" (said on ")[0], self._now())
                    if when_said and day:
                        text = f"{text} (you told me on {day})"
                    if key == "people":
                        text = f"{item.get('name', '')} is your {item.get('relation', '')}"
                    elif key == "prefers":
                        text = f"you {text}"
                    found.append(_second_person(text))
        try:
            goals = list(self._goals() or [])
        except Exception:
            goals = []
        for goal in goals:
            if asked & words(f"{goal.get('title', '')} {goal.get('next_step', '')}"):
                found.append(f'you have a goal "{goal.get("title", "")}"')
        if not found:
            return f"You haven't told me anything about {what}."
        listed = "; ".join(dict.fromkeys(found[:4]))
        return f"You told me {listed}." if len(found) <= 4 else f"You told me {listed}, and a few more things."


__all__ = ["FORGET", "FORGET_LAST", "RECALL", "REMEMBER", "MemoryTalk"]
