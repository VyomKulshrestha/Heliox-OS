"""The look before an approval card runs off the event loop and within the card's budget.

A lookup or a walk on a network mount that stopped answering blocks its thread; here a fake lookup or walk blocks on
an event instead. The card's clock is counted: its reads on the event loop's thread return the values listed, in
order, so "the budget is spent" is a fact of the test, not of the machine's speed. Every wait in these tests has an
end. Paths and sizes are invented.
"""

from __future__ import annotations

import asyncio
import os
import stat
import threading
from types import SimpleNamespace

import pytest

from pilot import effect_facts
from pilot.actions import Action, ActionType, FileParams
from pilot.effect_facts import NOTHING, Facts, measure_card_async
from pilot.security.risk_observation import TreeSize
from pilot.timeouts import bounded

WAIT_END = 10.0  # seconds: the longest any fake blocks, so a failing test ends


class _CountedClock:
    """Reads on the thread that made it return ``values`` in order (the last one repeats); other threads read 0."""

    def __init__(self, *values: float) -> None:
        self.values = list(values)
        self.reads = 0
        self.thread = threading.get_ident()

    def __call__(self) -> float:
        if threading.get_ident() != self.thread:
            return 0.0
        value = self.values[min(self.reads, len(self.values) - 1)]
        self.reads += 1
        return value


def _abs(*parts: str) -> str:
    return os.path.join(os.path.abspath(os.sep), "invented-off-loop", *parts)


def _step(kind: ActionType, path: str) -> Action:
    return Action(action_type=kind, target=path, parameters=FileParams(path=path, content="x"))


def _file(size: int) -> SimpleNamespace:
    return SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_size=size)


def _folder() -> SimpleNamespace:
    return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_size=0)


class _StuckLookup:
    """lstat: ``stuck`` blocks until released (as a dead mount would), every other path answers at once."""

    def __init__(self, stuck: str, table: dict[str, SimpleNamespace]) -> None:
        self.stuck, self.table = stuck, table
        self.entered, self.release = threading.Event(), threading.Event()
        self.calls: list[str] = []

    def __call__(self, path: str) -> SimpleNamespace:
        self.calls.append(path)
        if path == self.stuck:
            self.entered.set()
            self.release.wait(WAIT_END)
        found = self.table.get(path)
        if found is None:
            raise FileNotFoundError(path)
        return found


async def _until(condition, rounds: int = 500) -> bool:
    """Let the loop and the threads run until ``condition`` holds; False after ``rounds`` short waits."""
    for _ in range(rounds):
        if condition():
            return True
        await asyncio.sleep(0.01)
    return condition()


@pytest.mark.asyncio
async def test_a_lookup_that_does_not_answer_leaves_only_its_row_without_a_fact():
    report, stuck = _abs("a", "report.docx"), _abs("a", "mount", "notes.txt")
    lookup = _StuckLookup(stuck, {report: _file(49_152), stuck: _file(7)})
    # Reads: the card's start, before the report's answer (time left), before the stuck one's (budget spent).
    clock = _CountedClock(0.0, 0.0, 5.0)
    try:
        facts = await bounded(
            measure_card_async(
                [_step(ActionType.FILE_WRITE, report), _step(ActionType.FILE_DELETE, stuck)],
                budget=1.0,
                clock=clock,
                lstat=lookup,
            ),
            timeout=WAIT_END,
        )
        assert facts == [Facts(exists=True, size=49_152), NOTHING]
        assert not lookup.release.is_set()  # the card came back while the lookup was still blocked
    finally:
        lookup.release.set()
    assert await _until(lambda: stuck not in effect_facts._lookups)


@pytest.mark.asyncio
async def test_the_event_loop_keeps_turning_while_a_lookup_is_blocked():
    stuck = _abs("b", "mount", "draft.txt")
    lookup = _StuckLookup(stuck, {stuck: _file(7)})
    card = asyncio.ensure_future(
        measure_card_async(
            [_step(ActionType.FILE_WRITE, stuck)], budget=WAIT_END, clock=_CountedClock(0.0), lstat=lookup
        )
    )
    try:
        assert await asyncio.to_thread(lookup.entered.wait, WAIT_END)
        turns = 0
        for _ in range(50):  # other work on the loop goes on while the lookup is blocked
            await asyncio.sleep(0)
            turns += 1
        assert turns == 50
        assert not card.done()
    finally:
        lookup.release.set()
    facts = await bounded(card, timeout=WAIT_END)
    assert facts == [Facts(exists=True, size=7)]


@pytest.mark.asyncio
async def test_a_blocked_lookup_is_not_started_again_by_the_next_card():
    stuck = _abs("c", "mount", "build.log")
    lookup = _StuckLookup(stuck, {stuck: _file(11)})
    steps = [_step(ActionType.FILE_DELETE, stuck)]
    try:
        first = await bounded(
            measure_card_async(steps, budget=1.0, clock=_CountedClock(0.0, 5.0), lstat=lookup), timeout=WAIT_END
        )
        second = await bounded(
            measure_card_async(steps, budget=1.0, clock=_CountedClock(0.0, 5.0), lstat=lookup), timeout=WAIT_END
        )
        assert first == second == [NOTHING]
        assert await asyncio.to_thread(lookup.entered.wait, WAIT_END)
        assert lookup.calls == [stuck]  # one thread for the dead mount, not one per card
    finally:
        lookup.release.set()
    # Once the mount answers, the next card has the fact.
    third = await bounded(
        measure_card_async(steps, budget=WAIT_END, clock=_CountedClock(0.0), lstat=lookup), timeout=WAIT_END
    )
    assert third == [Facts(exists=True, size=11)]
    assert await _until(lambda: stuck not in effect_facts._lookups)


@pytest.mark.asyncio
async def test_a_walk_that_does_not_answer_leaves_the_folder_without_a_number():
    folder = _abs("d", "mount", "photos")
    entered, release = threading.Event(), threading.Event()
    walks: list[str] = []

    def walk(path: str, *, deadline: float, clock) -> TreeSize:
        walks.append(path)
        entered.set()
        release.wait(WAIT_END)
        return TreeSize(bytes=9_000, entries=4, complete=True, files=4)

    def lstat(path: str) -> SimpleNamespace:
        return _folder()

    steps = [_step(ActionType.FILE_DELETE, folder)]
    try:
        # Reads: start, before the lookup's answer, the walk's share (time left), the wait for the walk (spent).
        first = await bounded(
            measure_card_async(steps, budget=1.0, clock=_CountedClock(0.0, 0.0, 0.0, 5.0), measure=walk, lstat=lstat),
            timeout=WAIT_END,
        )
        assert first == [Facts(exists=True, is_dir=True)]
        assert await asyncio.to_thread(entered.wait, WAIT_END)
        # The next card does not walk the same folder again while the first walk is blocked.
        second = await bounded(
            measure_card_async(steps, budget=1.0, clock=_CountedClock(0.0), measure=walk, lstat=lstat),
            timeout=WAIT_END,
        )
        assert second == [Facts(exists=True, is_dir=True)]
        assert walks == [folder]
    finally:
        release.set()
    assert await _until(lambda: folder not in effect_facts._walking)


@pytest.mark.asyncio
async def test_a_walk_that_answers_in_time_gives_its_numbers():
    folder = _abs("e", "drafts")

    def walk(path: str, *, deadline: float, clock) -> TreeSize:
        return TreeSize(bytes=9_000, entries=4, complete=True, files=4)

    facts = await bounded(
        measure_card_async(
            [_step(ActionType.FILE_DELETE, folder)],
            budget=WAIT_END,
            clock=_CountedClock(0.0),
            measure=walk,
            lstat=lambda path: _folder(),
        ),
        timeout=WAIT_END,
    )
    assert facts == [Facts(exists=True, is_dir=True, files=4, size=9_000)]
    assert await _until(lambda: folder not in effect_facts._walking)


def test_the_card_measures_through_the_off_loop_path():
    import inspect

    from pilot.server import card_facts

    source = inspect.getsource(card_facts)
    assert "measure_card_async" in source
    assert "look_up(" not in source
