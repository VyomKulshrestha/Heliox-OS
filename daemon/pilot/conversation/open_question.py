"""The one question Heliox is waiting on (pilot.agents.clarify makes it), and how often it asks.

The request that raised the question has ended by the time it is shown: nothing runs and nothing is held while it
waits. It waits here, in the daemon, so it outlives the window: a window that opens meanwhile is shown it. It ends when
it is answered, when the person drops it or asks for something else, when another question takes its place, or after
``WAIT_SECONDS`` without an answer, the time an approval card waits. It is kept in memory only: after a restart there
is no question, and nothing was done.

``QuestionCounts`` keeps six whole numbers and the day counting began, in the state folder: plans looked at, questions
asked, and how the questions ended. No words, no file names. Shown in Settings and sent nowhere.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import date
from pathlib import Path
from typing import Any

from pilot.agents.clarify import Question

logger = logging.getLogger("pilot.conversation.open_question")

WAIT_SECONDS = 300.0

ANSWERED, DROPPED, MOVED_ON, UNANSWERED = "answered", "dropped", "moved_on", "unanswered"
KEYS = ("plans", "asked", ANSWERED, DROPPED, MOVED_ON, UNANSWERED)


class OpenQuestion:
    """At most one question waits. ``closed`` is told of every end, with the question and why it ended."""

    def __init__(
        self,
        closed: Callable[[Question, str], Awaitable[None]],
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        wait_seconds: float = WAIT_SECONDS,
    ) -> None:
        self._closed = closed
        self._sleep = sleep
        self._clock = clock
        self._wait = wait_seconds
        self._timer: asyncio.Task[None] | None = None
        self.current: Question | None = None

    async def ask(self, question: Question) -> None:
        """``question`` waits from now on. One that was still waiting ends unanswered."""
        await self.close(UNANSWERED)
        question.asked_at = self._clock()
        self.current = question
        self._timer = asyncio.create_task(self._expire(question))

    async def close(self, why: str) -> Question | None:
        """End the waiting question, if there is one. Taken out before anything is awaited, so it ends once."""
        question, self.current = self.current, None
        timer, self._timer = self._timer, None
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()
        if question is not None:
            await self._closed(question, why)
        return question

    def shown(self) -> dict[str, Any] | None:
        """The waiting question as a window gets it, or None."""
        if self.current is None:
            return None
        left = self._wait - (self._clock() - self.current.asked_at)
        return self.current.shown(max(0, round(left)))

    def stop(self) -> None:
        """The daemon stops: the timer goes, and nothing is said."""
        self.current = None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    async def _expire(self, question: Question) -> None:
        await self._sleep(self._wait)
        if self.current is question:
            await self.close(UNANSWERED)


class QuestionCounts:
    def __init__(self, path: Path, *, today: Callable[[], date] = date.today) -> None:
        self._path = Path(path)
        self._today = today

    def read(self) -> dict[str, Any]:
        """Each of ``KEYS`` as a whole number, and ``since`` as YYYY-MM-DD."""
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        counts: dict[str, Any] = {}
        for key in KEYS:
            value = raw.get(key)
            counts[key] = value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
        try:
            counts["since"] = date.fromisoformat(str(raw.get("since"))).isoformat()
        except ValueError:
            counts["since"] = self._today().isoformat()
        return counts

    def add(self, key: str) -> None:
        counts = self.read()
        counts[key] += 1
        self._write(counts)

    def reset(self) -> dict[str, Any]:
        counts: dict[str, Any] = {**dict.fromkeys(KEYS, 0), "since": self._today().isoformat()}
        self._write(counts)
        return counts

    def _write(self, counts: dict[str, Any]) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(counts), encoding="utf-8")
        except OSError:
            logger.warning("Could not keep the question counts", exc_info=True)
