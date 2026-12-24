"""One spoken turn with both sides stood in for: the recogniser in a process of its own (tests/fake_asr_child.py) and
the output line on a made-up sound library (tests/test_voice_output_wasapi.py). Nothing is recorded or played."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from pilot.server import PilotServer
from pilot.system import asr_process, voice
from pilot.system.companion_speech import CompanionSpeechCoordinator
from tests.test_asr_process import listening, until, world  # noqa: F401
from tests.test_voice_output_wasapi import LATENCY, MME, RATE, WASAPI, ramp, windows  # noqa: F401

LONG, SHORT = ramp(RATE * 60), ramp(RATE // 50)


@pytest.fixture
def turn(world, windows, monkeypatch, tmp_path):  # noqa: F811
    """A server whose listener hears through the fake process and whose voice plays each sentence on the line."""
    made = SimpleNamespace(said=[], long=False, windows=windows, world=world)

    async def speak(text, **_kwargs):
        made.said.append(text)
        await voice._play_local_tts_file(SimpleNamespace(audio=LONG if made.long else SHORT, rate=RATE, text=text))
        return "Spoken"

    async def start():
        item, made.statuses = listening(monkeypatch, tmp_path)
        server = PilotServer(item.config)
        server._broadcast_notification = AsyncMock()
        server._speech_coordinator = CompanionSpeechCoordinator(
            speaker=lambda text, recorder: voice.speak_interruptible(text, recorder)
        )
        server._voice_listener = item
        shown = item._on_status

        async def on_status(status, data):
            await shown(status, data)
            await server._voice_status_broadcast(status, data)

        item._on_status = on_status
        item._recorder.start = lambda: True
        monkeypatch.setattr(type(item._recorder), "is_active", property(lambda _self: False))
        return server, item

    monkeypatch.setattr(voice, "speak", speak)
    made.start = start
    return made


@pytest.mark.asyncio
@pytest.mark.parametrize(("choice", "interface"), [("auto", WASAPI), ("classic", MME)])
async def test_a_turn_is_heard_answered_and_cut_with_the_lines_own_latency(turn, monkeypatch, choice, interface):
    turn.world.daemon("works")
    server, item = await turn.start()
    item.config.voice.output_interface = turn.windows.voice_settings.output_interface = choice
    await item._warm_transcriber()
    assert await item._record_and_transcribe() == "8000 samples"

    turn.long = True
    watching = asyncio.Event()

    async def talks_over_it(self, _timeout=None):
        await until(lambda: voice._output_line.current is not None and voice._output_line.current.position > 0)
        self.detected_at = self.clock()
        self.listener.note_interruption()
        watching.set()
        return True

    monkeypatch.setattr(voice.BargeInWatcher, "_wait_for_speech_start", talks_over_it)
    monkeypatch.setattr(voice.BargeInWatcher, "is_active", property(lambda _self: True))
    before = time.monotonic()
    outcome = await server._speak_companion_text("Here is the whole report.", dedupe_key="report")
    line = voice._output_line
    assert outcome.status == "interrupted" and watching.is_set()
    await until(lambda: line.current is None)  # faded out, and the line plays silence: nothing was drained
    assert sum(len(block) for block in turn.windows.opened[-1].heard) < len(LONG)
    # What the device still held is Heliox's own voice: both the listener's rules reach past it, by this line's figure.
    held = voice.FADE_SECONDS + LATENCY[interface]
    assert line.heard_until >= before + held
    assert item._heliox_quiet_since >= line.heard_until - 0.001
    assert item.barge_echo[0] >= before + held
    # The person's words over it are heard by the same process.
    assert await item._record_and_transcribe() == "8000 samples" and len(turn.world.children) == 1
    await server._speech_coordinator.close()


@pytest.mark.asyncio
async def test_with_the_recogniser_stopped_the_voice_says_so_once_through_the_line_and_goes_on_speaking(turn):
    turn.world.daemon("crash_at_load")
    server, item = await turn.start()
    await item._warm_transcriber()
    for _ in range(3):
        assert await item._record_and_transcribe() == ""
    await until(lambda: turn.said and voice._output_line.current is None and voice._output_line.stream is not None)
    assert turn.said == [
        "Speech recognition stopped working on this computer, so I can't hear you. Typing still works."
    ]
    [stream] = turn.windows.opened
    await until(lambda: stream.sound().max(initial=0.0) > 0.49)  # the end of the sentence was played
    assert [name for name, _ in turn.statuses].count("recogniser_stopped") == 1
    outcome = await server._speak_companion_text("The file is saved.", dedupe_key="next")
    assert outcome.status == "spoken" and turn.said[1:] == ["The file is saved."]
    assert not item.get_stats()["hears"] and asr_process.recognisers().status()["stopped"]
    await server._speech_coordinator.close()


# ── starting and stopping the listener ──


def quiet_microphone(monkeypatch, item) -> None:
    item._running = False
    item._loop = None
    monkeypatch.setattr(item._recorder, "start", lambda: True)
    monkeypatch.setattr(item._recorder, "wait_until_receiving", AsyncMock(return_value=True))
    for name in ("_listen_loop", "_watch_calls", "_watch_capture"):
        monkeypatch.setattr(item, name, AsyncMock())


@pytest.mark.asyncio
async def test_a_first_start_without_a_model_says_what_is_missing(world, monkeypatch, tmp_path):  # noqa: F811
    world.daemon("works")
    item, statuses = listening(monkeypatch, tmp_path)
    quiet_microphone(monkeypatch, item)
    monkeypatch.setattr(item, "recogniser_presence", lambda: {"whisper": False, "parakeet": False})
    monkeypatch.setattr("pilot.system.model_presence.faster_whisper_source", lambda _name: None)
    await item.start()
    await until(lambda: statuses)
    await item._transcriber_warmup_task
    await item.stop()
    names = [name for name, _ in statuses]
    assert names[0] == "recogniser_missing" and names.count("recogniser_missing") == 1
    assert statuses[0][1]["settings"] == "voice-models" and statuses[0][1]["message"]


@pytest.mark.asyncio
async def test_turn_taking_switched_on_while_listening_is_loaded_once_and_ends_with_the_listener(
    world,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    world.daemon("works")
    item, _statuses = listening(monkeypatch, tmp_path)
    started, ended = [], []

    async def never_ready():
        started.append(1)
        try:
            await asyncio.Event().wait()
        finally:
            ended.append(1)

    monkeypatch.setattr(item, "_warm_turn_taking", never_ready)
    item.config.voice.turn_detection = "smart_turn"
    for _ in range(3):  # one call per utterance
        item._configure_turn_taking()
    await until(lambda: started)
    assert started == [1] and ended == []
    warming = item._turn_warmup_task
    await item.stop()
    assert ended == [1] and warming.cancelled() and item._turn_warmup_task is None
