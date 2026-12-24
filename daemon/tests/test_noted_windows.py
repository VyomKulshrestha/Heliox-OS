"""What Heliox notes about the apps in front, to base suggestions on: the app's name and never a window's title, nothing
before the person has chosen which apps it may read, and the person's own button that removes the names. A real ledger
in the test's folder; made-up windows."""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import pilot.server as server_module
from pilot.agents import screen_vision
from pilot.agents.proactive import ProactiveSuggestionEngine
from pilot.agents.screen_vision import ScreenVisionAgent
from pilot.config import PilotConfig
from pilot.intelligence.experience import ExperienceEventType, ExperienceLedger
from pilot.intelligence.online_learning import VerifiedOnlineLearner
from pilot.live.focused_text_policy import AppAccess
from pilot.server import PilotServer
from pilot.system.screen_pace import ScreenPace, Signs

APP, TITLE = "powershell", "Traceback - Jordan's payroll"


@pytest.fixture
async def ledger(tmp_path):
    found = ExperienceLedger(tmp_path / "experience.db")
    await found.initialize()
    yield found
    await found.close()


def on_disk(folder) -> bytes:
    return b"".join(path.read_bytes() for path in folder.glob("experience.db*"))


def engine_for(vision, ledger, tmp_path) -> ProactiveSuggestionEngine:
    engine = ProactiveSuggestionEngine(screen_vision=vision, feedback_path=tmp_path / "feedback.json")
    engine.set_experience_ledger(ledger)
    return engine


async def test_a_window_seen_and_a_suggestion_shown_store_the_app_and_never_the_title(ledger, tmp_path):
    engine = engine_for(None, ledger, tmp_path)
    seen = SimpleNamespace(active_app=APP, active_window_title=TITLE)
    await engine._check_patterns(seen)
    engine._app_dwell_tracker = {key: 0.0 for key in engine._app_dwell_tracker}  # in front for long enough
    await engine._check_patterns(seen)
    events = await ledger.list_events()
    kinds = [event.event_type for event in events]
    assert kinds == [ExperienceEventType.OBSERVATION, ExperienceEventType.SUGGESTION_SHOWN]
    assert events[0].payload == {"active_app": APP, "raw_media_excluded": True}
    assert events[1].payload["context_app"] == APP and "trigger_reason" not in events[1].payload
    assert "jordan" not in str([event.payload for event in events]).lower()
    assert "payroll" in engine._pending_suggestions[0].trigger_reason  # the card on the screen still says why


@pytest.mark.parametrize("mode", ["", "none"])
async def test_nothing_is_noted_without_a_choice_of_apps_even_after_a_task_looked(ledger, tmp_path, monkeypatch, mode):
    monkeypatch.setattr(screen_vision, "_get_active_window", lambda: (APP, TITLE))
    chosen = [AppAccess(mode=mode)]
    vision = ScreenVisionAgent(pace=ScreenPace(Signs(), access=lambda: chosen[0]))
    vision._running = True
    vision._capture_screenshot_hash = AsyncMock(return_value="picture")
    engine = engine_for(vision, ledger, tmp_path)

    async def watch_once():
        current = engine._current_live_screen_state()
        if current and current.active_app:
            await engine._check_patterns(current)

    await vision.observe_now()
    await vision.ready_for_request()
    await watch_once()
    assert await ledger.list_events() == [] and await ledger.noted_windows() == (0, 0)
    chosen[0] = AppAccess()
    await vision.observe_now()
    await watch_once()
    assert (await ledger.noted_windows())[0] == 1


async def filled(ledger) -> None:
    """What an earlier version left: titles in both kinds of record, among records of what the person asked for."""
    add = ledger.append
    await add(
        ExperienceEventType.OBSERVATION, idempotency_key="o", source="screen_context",
        payload={"active_app": APP, "window_title": TITLE},
    )  # fmt: skip
    await add(
        ExperienceEventType.OBSERVATION, idempotency_key="v", source="screen_vision", payload={"context_length": 12}
    )
    await add(
        ExperienceEventType.SUGGESTION_SHOWN, idempotency_key="s", source="proactive",
        payload={"suggestion_id": "s1", "pattern_id": "p", "context_app": APP, "trigger_reason": TITLE},
    )  # fmt: skip
    await add(
        ExperienceEventType.SUGGESTION_FEEDBACK, idempotency_key="f", source="proactive",
        payload={"suggestion_id": "s1", "pattern_id": "p", "decision": "accepted", "context_app": APP},
    )  # fmt: skip
    await add(ExperienceEventType.INTENT, idempotency_key="i", source="person", payload={"text": "open powershell"})


async def test_forgetting_takes_the_names_out_of_the_file_and_leaves_every_other_record(ledger, tmp_path):
    await filled(ledger)
    records, size = await ledger.noted_windows()
    assert records == 3 and size > 0
    assert await ledger.forget_noted_windows() == 3
    assert await ledger.noted_windows() == (0, 0)
    events = {event.idempotency_key: event.payload for event in await ledger.list_events()}
    assert events == {
        "v": {"context_length": 12},
        "s": {"suggestion_id": "s1", "pattern_id": "p"},
        "f": {"suggestion_id": "s1", "pattern_id": "p", "decision": "accepted"},
        "i": {"text": "open powershell"},
    }
    assert b"Jordan" not in on_disk(tmp_path)  # overwritten in the file, not only unlinked
    with sqlite3.connect(tmp_path / "experience.db") as db:  # and the ledger refuses changes as before
        for change in ("DELETE FROM experience_events", "UPDATE experience_events SET source = 'x'"):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                db.execute(change)
    again = await ledger.append(ExperienceEventType.INTENT, idempotency_key="n", source="person", payload={})
    assert again.sequence == 6  # numbers are never used twice


async def test_a_clear_that_fails_changes_nothing(ledger, monkeypatch):
    from pilot.intelligence import experience

    await filled(ledger)
    monkeypatch.setattr(experience, "_APPEND_ONLY_TRIGGERS", ("not sql",))
    with pytest.raises(sqlite3.Error):
        await ledger.forget_noted_windows()
    assert (await ledger.noted_windows())[0] == 3
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        async with ledger._require_pool().write() as db:
            await db.execute("DELETE FROM experience_events")


# ── the button in Your data ──


@pytest.fixture
async def server(ledger, tmp_path, monkeypatch):
    monkeypatch.setattr(server_module, "DATA_DIR", tmp_path)
    server = PilotServer(PilotConfig())
    server._experience_ledger = ledger
    learner = VerifiedOnlineLearner(tmp_path / "learner.json")
    ledger.subscribe(learner.consume)
    await learner.initialize(ledger)
    server._online_learning = learner
    server._learner_key = AsyncMock(return_value=b"k" * 32)
    server.asked = []

    async def answer(plan_id, plan, ws, **kwargs):
        server.asked += kwargs["shown"]
        return server.says_yes, {0} if server.says_yes else set(), {0}

    server.says_yes = True
    server._wait_for_confirmation = answer
    return server


async def rows(server) -> dict:
    return {row["key"]: row for row in (await server._handle_privacy_inventory({}, MagicMock()))["stores"]}


async def test_the_button_says_what_it_removes_asks_and_clears_what_was_learned_too(server, ledger, tmp_path):
    await filled(ledger)
    await ledger.drain_subscribers()
    learner = server._online_learning
    await server._save_learner_snapshot()
    snapshot = tmp_path / server_module.LEARNER_SNAPSHOT_FILE
    assert APP in str(learner.status()["routine_patterns"]) and APP.encode() in snapshot.read_bytes()
    row = (await rows(server))["noted_windows"]
    assert row["label"] == "Apps and windows Heliox noted" and row["items"] == 3 and row["bytes"] > 0
    assert not row["memory_only"]

    server.says_yes = False
    reply = await server._handle_privacy_clear({"key": "noted_windows"}, MagicMock())
    assert reply["status"] == "cancelled" and (await rows(server))["noted_windows"]["items"] == 3

    server.says_yes = True
    assert (await server._handle_privacy_clear({"key": "noted_windows"}, MagicMock()))["status"] == "ok"
    assert "removes the names of apps and windows Heliox noted" in server.asked[-1]["description"]
    assert (await rows(server))["noted_windows"]["items"] == 0
    assert learner.status()["routine_patterns"] == [] and learner.status()["suggestions"]["replay_samples"] == 0
    assert APP.encode() not in snapshot.read_bytes()


async def test_it_waits_for_the_learner_that_is_still_reading_the_ledger(server, ledger):
    await filled(ledger)
    server._online_learning = SimpleNamespace(is_ready=False)
    reply = await server._handle_privacy_clear({"key": "noted_windows"}, MagicMock())
    assert reply == {"status": "error", "message": "Heliox is still loading what it learned. Try again in a moment."}
    assert (await ledger.noted_windows())[0] == 3
    server._late_parts().mark("online_learning", "failed", "x")
    assert (await server._handle_privacy_clear({"key": "noted_windows"}, MagicMock()))["status"] == "ok"
    assert (await ledger.noted_windows())[0] == 0
