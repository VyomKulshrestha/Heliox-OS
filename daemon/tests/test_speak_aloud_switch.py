"""One switch says whether Heliox speaks aloud: "Speak aloud" in Settings, Voice (voice.speak_aloud, on by default).

Off, nothing reaches the voice from any road (a reply, an approval reason the window asks to be said, a warning, a
suggestion, a Live catch, a background job's announcement) and no voice is loaded for it. On, each is said once, and
the warm-up runs as before. Step narration keeps its own switch (narration.narrate_steps). Fakes only: the speech coordinator and the voice loader are replaced; no worker starts.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from pilot.config import PilotConfig
from pilot.server import PilotServer
from pilot.system.companion_speech import SpeechChannel, SpeechOutcome

ROADS = [
    SpeechChannel.FINAL_ANSWER,  # a reply
    SpeechChannel.APPROVAL_RISK,  # an approval card's reason, a waiting job card
    SpeechChannel.TASK_FAILURE,  # a budget or circuit-breaker warning, a failed background job
    SpeechChannel.PROACTIVE_SUGGESTION,  # a suggestion, a reminder
    SpeechChannel.TASK_NARRATION,  # a step narrated
    SpeechChannel.EMERGENCY_STOP,  # "Stopping now."
]


def _server(speaks: bool, *, narrate: bool = True) -> tuple[PilotServer, AsyncMock]:
    config = PilotConfig()
    config.voice.speak_aloud = speaks
    config.narration.narrate_steps = narrate
    config.voice.tts_engine = "kokoro_tts"
    server = PilotServer(config)
    coordinator = AsyncMock()
    coordinator.speak = AsyncMock(
        side_effect=lambda text, **kw: SpeechOutcome("spoken", SpeechChannel(kw["channel"]), "Speech completed")
    )
    server._speech_coordinator = coordinator
    return server, coordinator.speak


@pytest.fixture
def loads(monkeypatch) -> list[str]:
    calls: list[str] = []
    from pilot.system import local_tts_worker

    monkeypatch.setattr(local_tts_worker, "prewarm_local_voice", lambda _voice: calls.append("load"))
    monkeypatch.setattr(local_tts_worker, "make_fixed_speech_ahead", lambda *_a, **_k: calls.append("made ahead"))
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ROADS, ids=[road.value for road in ROADS])
async def test_with_speaking_off_no_road_reaches_the_voice(channel):
    server, speak = _server(speaks=False)
    outcome = await server._speak_companion_text("The invented report is ready.", channel=channel)
    assert outcome.status == "suppressed"
    speak.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ROADS, ids=[road.value for road in ROADS])
async def test_with_speaking_on_each_road_is_said_once(channel):
    server, speak = _server(speaks=True)
    outcome = await server._speak_companion_text("The invented report is ready.", channel=channel)
    assert outcome.status == "spoken"
    assert speak.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("speaks", [False, True])
async def test_the_windows_speech_follows_the_switch(speaks):
    """What the window asks to be said (an approval reason, a warning, a suggestion) goes through speak_text."""
    server, speak = _server(speaks=speaks)
    result = await server._handle_speak_text(
        {"text": "This one needs your approval.", "channel": "approval_risk"}, None
    )
    assert result["status"] == ("spoken" if speaks else "suppressed")
    assert speak.await_count == (1 if speaks else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("speaks", [False, True])
async def test_a_live_catch_follows_the_switch(speaks):
    from pilot.personal.wiring import live_speak

    server, speak = _server(speaks=speaks)
    server._live = None  # no floor to ask: the catch goes straight to the voice
    status = await live_speak(server, "The fourteenth of March is a Friday, not a Tuesday.", urgent=True)
    assert status == ("spoken" if speaks else "suppressed")
    assert speak.await_count == (1 if speaks else 0)


@pytest.mark.parametrize("speaks", [False, True])
def test_the_warm_up_loads_the_voice_only_when_heliox_speaks(loads, speaks):
    server, _speak = _server(speaks=speaks)
    server._prewarm_voice()
    assert loads == (["load", "made ahead"] if speaks else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("speaks", [False, True])
async def test_the_windows_focus_loads_the_voice_only_when_heliox_speaks(loads, monkeypatch, speaks):
    from pilot.system import local_tts_worker

    monkeypatch.setattr(type(local_tts_worker.manager()), "running", property(lambda self: False), raising=False)
    server, _speak = _server(speaks=speaks)
    result = await server._handle_voice_prepare({"reason": "focus"}, None)
    assert result == {"status": "ok", "started": speaks}
    assert loads == (["load", "made ahead"] if speaks else [])


def test_a_config_written_before_the_switch_speaks_as_before():
    from pilot.config import _merge_config

    older = _merge_config(PilotConfig(), {"voice": {"tts_engine": "kokoro_tts", "quiet_in_calls": True}})
    assert older.voice.speak_aloud is True
    assert PilotServer(older)._speaks_aloud() is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "channel", [SpeechChannel.FINAL_ANSWER, SpeechChannel.APPROVAL_RISK, SpeechChannel.TASK_FAILURE]
)
async def test_step_narration_off_keeps_replies_approvals_and_warnings_aloud(channel):
    server, speak = _server(speaks=True, narrate=False)
    outcome = await server._speak_companion_text("The invented report is ready.", channel=channel)
    assert outcome.status == "spoken"
    assert speak.await_count == 1


@pytest.mark.asyncio
async def test_step_narration_off_drops_only_the_steps():
    from tests.test_narrator import _action, _narrator

    narrator, _, broadcast = _narrator(narrate_steps=False)
    await narrator.on_action_start(_action())
    assert broadcast.calls == []  # no step is narrated; the speech road above stays open


@pytest.mark.asyncio
async def test_the_voice_test_in_settings_plays_with_speaking_off():
    server, speak = _server(speaks=False)
    result = await server._handle_speak_text(
        {"text": "Heliox voice is ready.", "channel": "user_speech", "dedupe_key": "voice-test:1716768000000"}, None
    )
    assert result["status"] == "spoken"
    assert speak.await_count == 1


def test_the_hum_follows_the_switch():
    from pilot.conversation.adapters import _speaks_aloud

    assert _speaks_aloud(_server(speaks=False)[0]) is False
    assert _speaks_aloud(_server(speaks=True)[0]) is True


@pytest.mark.parametrize("value", [False, True])
def test_turning_it_on_or_off_asks_for_no_approval(value):
    from pilot.security.guard_changes import section_widenings

    assert section_widenings("voice", PilotConfig().voice, {"speak_aloud": value}) == []
