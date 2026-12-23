"""A trigger whose condition holds over time fires when it starts to hold, not on every look while it holds and not
again after a restart while it still holds. The condition is a fake the test sets; no system metric is read."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from pilot.system import triggers
from pilot.system.triggers import TriggerEngine


class _Condition:
    def __init__(self, holds: bool) -> None:
        self.holds = holds
        self.looks = 0

    async def __call__(self, _condition: dict) -> bool:  # set on the class, not bound: no engine argument
        self.looks += 1
        return self.holds


@pytest.fixture
def cpu_high(monkeypatch: pytest.MonkeyPatch) -> _Condition:
    condition = _Condition(True)
    monkeypatch.setattr(TriggerEngine, "_check_cpu", condition)
    return condition


def _engine(store: Path) -> TriggerEngine:
    engine = TriggerEngine()
    engine.attach_store(store)
    return engine


@pytest.mark.asyncio
async def test_a_condition_that_still_holds_does_not_fire_again_after_two_restarts(
    tmp_path: Path, cpu_high: _Condition
) -> None:
    store = tmp_path / "triggers.json"
    first = _engine(store)
    made = first.create_trigger("busy", "cpu_threshold", {"threshold": 90}, "tell me the CPU is busy", 0, 0)

    assert [trigger.id for trigger in await first.evaluate_once()] == [made.id]  # it started to hold: fires once
    assert await first.evaluate_once() == []  # still holds: nothing new

    second = _engine(store)  # the daemon restarted
    assert await second.evaluate_once() == []
    third = _engine(store)  # and again
    assert await third.evaluate_once() == []
    assert cpu_high.looks == 4
    assert third.get_trigger(made.id).fire_count == 1

    # A real change fires again, and that is kept across a restart too.
    cpu_high.holds = False
    assert await third.evaluate_once() == []
    cpu_high.holds = True
    assert [trigger.id for trigger in await third.evaluate_once()] == [made.id]
    fourth = _engine(store)
    assert await fourth.evaluate_once() == []
    assert fourth.get_trigger(made.id).fire_count == 2


@pytest.mark.asyncio
async def test_a_condition_that_stopped_holding_while_stopped_fires_when_it_holds_again(
    tmp_path: Path, cpu_high: _Condition
) -> None:
    store = tmp_path / "triggers.json"
    engine = _engine(store)
    engine.create_trigger("busy", "cpu_threshold", {"threshold": 90}, "tell me", 0, 0)
    await engine.evaluate_once()

    cpu_high.holds = False
    restarted = _engine(store)
    assert await restarted.evaluate_once() == []  # the store now remembers it stopped holding
    stored = json.loads(store.read_text(encoding="utf-8"))["triggers"][0]
    assert stored["condition_held"] is False

    cpu_high.holds = True
    assert len(await _engine(store).evaluate_once()) == 1


@pytest.mark.asyncio
async def test_a_store_written_before_this_field_fires_once_then_remembers(
    tmp_path: Path, cpu_high: _Condition
) -> None:
    store = tmp_path / "triggers.json"
    engine = _engine(store)
    engine.create_trigger("busy", "cpu_threshold", {"threshold": 90}, "tell me", 0, 0)
    data = json.loads(store.read_text(encoding="utf-8"))
    del data["triggers"][0]["condition_held"]  # as an older Heliox wrote it
    store.write_text(json.dumps(data), encoding="utf-8")

    assert len(await _engine(store).evaluate_once()) == 1
    assert await _engine(store).evaluate_once() == []


@pytest.mark.asyncio
async def test_a_time_interval_still_fires_by_its_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _engine(tmp_path / "triggers.json")
    engine.create_trigger("tick", "time_interval", {}, "say tick", 0, 0)

    assert len(await engine.evaluate_once()) == 1
    assert len(await engine.evaluate_once()) == 1  # an interval is not a state: each due look fires
    assert triggers.TriggerType.TIME_INTERVAL not in triggers.LEVEL_TRIGGERS


# ── file triggers over a restart, on a controlled clock ──


class _Clock:
    """time.time as the engine reads it; the files' own times are set by the test."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 1_000_000.0
        monkeypatch.setattr(triggers.time, "time", lambda: self.now)


def _change(path: Path, clock: _Clock) -> None:
    path.write_text(f"at {clock.now}\n", encoding="utf-8")
    os.utime(path, (clock.now, clock.now))


@pytest.mark.asyncio
async def test_a_change_in_the_first_minute_after_a_restart_fires_when_the_cooldown_ends(tmp_path, monkeypatch):
    clock, watched, store = _Clock(monkeypatch), tmp_path / "watched.txt", tmp_path / "triggers.json"
    _change(watched, clock)
    engine = _engine(store)
    made = engine.create_trigger("w", "file_modified", {"path": str(watched)}, "add a line")
    assert await engine.evaluate_once() == []  # the first look
    clock.now += 5
    _change(watched, clock)
    assert [t.id for t in await engine.evaluate_once()] == [made.id]

    clock.now += 10
    restarted = _engine(store)
    assert await restarted.evaluate_once() == []  # nothing fires at the start; the file is looked at
    clock.now += 40
    _change(watched, clock)  # 50 s after the fire: still in the 60 s cooldown
    clock.now += 5
    assert await restarted.evaluate_once() == []
    clock.now += 6
    assert [t.id for t in await restarted.evaluate_once()] == [made.id]
    clock.now += 61
    assert await restarted.evaluate_once() == []  # one change, one fire
    assert restarted.get_trigger(made.id).fire_count == 2


@pytest.mark.asyncio
async def test_a_file_that_did_not_change_after_the_restart_does_not_fire(tmp_path, monkeypatch):
    clock, watched, store = _Clock(monkeypatch), tmp_path / "watched.txt", tmp_path / "triggers.json"
    _change(watched, clock)
    engine = _engine(store)
    made = engine.create_trigger("w", "file_modified", {"path": str(watched)}, "add a line")
    engine.get_trigger(made.id).last_fired = clock.now
    engine._save()
    clock.now += 5
    _change(watched, clock)  # while Heliox was stopped: before the first look, so it is the starting point
    restarted = _engine(store)
    for _ in range(20):
        assert await restarted.evaluate_once() == []
        clock.now += 5


@pytest.mark.asyncio
async def test_a_trigger_that_can_never_fire_again_is_not_looked_at(tmp_path, monkeypatch):
    clock, watched = _Clock(monkeypatch), tmp_path / "watched.txt"
    _change(watched, clock)
    engine = _engine(tmp_path / "triggers.json")
    off = engine.create_trigger("off", "file_modified", {"path": str(watched)}, "add a line")
    done = engine.create_trigger("done", "file_modified", {"path": str(watched)}, "add a line", max_fires=1)
    off.enabled, done.fire_count = False, 1
    assert await engine.evaluate_once() == [] and engine._file_cache == {}


@pytest.mark.asyncio
async def test_the_first_file_put_into_an_empty_folder_fires(tmp_path, monkeypatch):
    clock, folder = _Clock(monkeypatch), tmp_path / "inbox"
    folder.mkdir()
    engine = _engine(tmp_path / "triggers.json")
    made = engine.create_trigger("in", "file_created", {"path": str(folder)}, "tell me")
    assert await engine.evaluate_once() == []
    _change(folder / "first.txt", clock)
    assert [t.id for t in await engine.evaluate_once()] == [made.id]


# ── a trigger on one named file that is not there yet, or not any more ──


async def _fires(engine: TriggerEngine, looks: int = 1) -> int:
    return sum([len(await engine.evaluate_once()) for _ in range(looks)])


@pytest.mark.asyncio
async def test_a_named_file_that_is_deleted_fires_once_and_again_after_it_was_back(tmp_path, monkeypatch):
    clock, watched, store = _Clock(monkeypatch), tmp_path / "watched.txt", tmp_path / "triggers.json"
    _change(watched, clock)
    engine = _engine(store)
    engine.create_trigger("gone", "file_deleted", {"path": str(watched)}, "tell me", 0, 0)
    assert await _fires(engine, 2) == 0
    watched.unlink()
    assert await _fires(engine) == 0  # it may be a save that puts a new file in its place
    assert await _fires(engine) == 1
    assert await _fires(engine, 3) == 0
    assert await _fires(_engine(store), 3) == 0  # a restart with the file gone is not a deletion
    _change(watched, clock)
    assert await _fires(engine, 2) == 0
    watched.unlink()
    assert await _fires(engine, 2) == 1


@pytest.mark.asyncio
async def test_a_named_file_that_does_not_exist_yet_fires_when_it_is_made(tmp_path, monkeypatch):
    clock, watched = _Clock(monkeypatch), tmp_path / "report.txt"
    engine = _engine(tmp_path / "triggers.json")
    engine.create_trigger("made", "file_created", {"path": str(watched)}, "tell me", 0, 0)
    assert await _fires(engine, 2) == 0
    _change(watched, clock)
    assert await _fires(engine) == 1
    clock.now += 5
    _change(watched, clock)
    assert await _fires(engine, 2) == 0  # changed, not made


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "fired"), [("file_created", 0), ("file_deleted", 0), ("file_modified", 1)])
async def test_a_save_that_replaces_the_file_is_a_change_and_neither_a_deletion_nor_a_new_file(
    tmp_path, monkeypatch, kind, fired
):
    clock, watched = _Clock(monkeypatch), tmp_path / "watched.txt"
    _change(watched, clock)
    engine = _engine(tmp_path / "triggers.json")
    engine.create_trigger("w", kind, {"path": str(watched)}, "tell me", 0, 0)
    assert await _fires(engine) == 0
    watched.unlink()
    assert await _fires(engine) == 0  # a look between the two halves of the save
    clock.now += 5
    _change(watched, clock)
    assert await _fires(engine, 3) == fired


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["file_created", "file_deleted"])
async def test_a_drive_that_goes_away_and_comes_back_deletes_and_makes_nothing(tmp_path, monkeypatch, kind):
    clock, drive = _Clock(monkeypatch), tmp_path / "drive"
    drive.mkdir()
    _change(drive / "a.txt", clock)
    engine = _engine(tmp_path / "triggers.json")
    engine.create_trigger("w", kind, {"path": str(drive / "a.txt")}, "tell me", 0, 0)
    assert await _fires(engine) == 0
    drive.rename(tmp_path / "away")
    assert await _fires(engine, 3) == 0
    (tmp_path / "away").rename(drive)
    assert await _fires(engine, 3) == 0


@pytest.mark.asyncio
async def test_a_file_that_may_not_be_read_is_not_a_deleted_one(tmp_path, monkeypatch):
    clock, watched = _Clock(monkeypatch), tmp_path / "watched.txt"
    _change(watched, clock)
    engine = _engine(tmp_path / "triggers.json")
    engine.create_trigger("w", "file_deleted", {"path": str(watched)}, "tell me", 0, 0)
    assert await _fires(engine) == 0
    real = os.stat

    def refused(path, *args, **kwargs):
        if str(path) == str(watched):
            raise PermissionError(13, "Access is denied")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(triggers.os, "stat", refused)
    assert await _fires(engine, 3) == 0
