"""The local speech recognisers run in a process of their own (pilot.system.asr_process): a crash, a hang or rubbish
there costs a sentence and never the daemon; it is started again once, then stays stopped until the person asks, also
after Heliox is started again; and the person is told once, in plain words."""

from __future__ import annotations

import ast
import asyncio
import json
import os
import subprocess
import sys
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import psutil
import pytest
import websockets

from pilot.config import PilotConfig
from pilot.system import asr_process, model_health, voice
from pilot.system.asr_process import Child, Recognisers, RecogniserStopped, StopRecord, WhisperModel
from tests.test_typed_before_ready import _reply, held_server  # noqa: F401

FAKE = Path(__file__).with_name("fake_asr_child.py")
PILOT = Path(voice.__file__).parents[1]
VERSIONS = {"faster-whisper": "1.2.1", "ctranslate2": "4.8.1", "Python": "3.12.6"}
UTTERANCE = np.zeros(8000, np.float32)


class World:
    """A daemon's recognisers over the fake process, with a clock the test moves and a record in the test's folder."""

    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        self.path, self.monkeypatch = tmp_path / "stops.json", monkeypatch
        self.now = 1_000_000.0
        self.versions = dict(VERSIONS)
        self.modes: list[str] = []
        self.children: list[Child] = []
        self.told: list[dict] = []

    def daemon(self, *modes: str, **options) -> Recognisers:
        """A daemon that starts now; each process it starts behaves as the next mode (the last one repeats)."""
        self.modes = list(modes)
        record = StopRecord(self.path, clock=lambda: self.now, versions=lambda: dict(self.versions))
        hearing = Recognisers(start=self._start, record=record, **options)
        hearing.on_stop = self.told.append
        self.monkeypatch.setattr(asr_process, "_shared", hearing)
        return hearing

    def _start(self, on_end) -> Child:
        mode = self.modes.pop(0) if len(self.modes) > 1 else self.modes[0]
        process = subprocess.Popen(
            [sys.executable, str(FAKE), mode],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "PYTHONPATH": str(PILOT.parent)},
        )
        self.children.append(Child(process, on_end))
        return self.children[-1]


@pytest.fixture
def world(tmp_path, monkeypatch):
    made = World(tmp_path, monkeypatch)
    yield made
    for child in made.children:
        child.close()
        assert child.process.wait(timeout=20) is not None


def whisper(device: str = "cpu") -> WhisperModel:
    return WhisperModel("base", label="Whisper base", device=device, compute_type="int8")


def hear(model: WhisperModel) -> str:
    return model.transcribe(UTTERANCE, beam_size=5)[0][0].text


# ── The process ──


def test_a_working_process_loads_once_and_reads_the_samples_it_is_given(world):
    world.daemon("works")
    model = whisper()
    assert hear(model) == "8000 samples"
    segments, info = model.transcribe(np.zeros(16000 * 20, np.float32))  # larger than a pipe's buffer
    assert segments[0].text == "320000 samples" and segments[0].no_speech_prob == 0.0 and info.language == "en"
    assert len(world.children) == 1 and world.told == []


def test_a_crash_at_load_is_tried_once_more_and_then_stays_stopped(world):
    hearing = world.daemon("crash_at_load")
    for _ in range(2):
        with pytest.raises(RecogniserStopped):
            whisper()
    for _ in range(3):  # nothing starts a third process
        with pytest.raises(RecogniserStopped, match="Typing still works"):
            whisper()
    assert len(world.children) == 2 and hearing.stops == 2
    assert [told["again"] for told in world.told] == [True, False]
    told = world.told[-1]
    assert told["message"] == (
        "Speech recognition stopped working on this computer, so I can't hear you. Typing still works."
    )
    assert "ended with an access violation (" in told["detail"] and "while loading Whisper base" in told["detail"]
    assert "ctranslate2 4.8.1" in told["detail"] and told["advice"].startswith("What to try: ")
    if sys.platform == "win32":
        assert "0xC0000005" in told["detail"] and "Visual C++" in told["advice"]


def test_a_crash_on_the_tenth_utterance_loads_the_model_again_and_the_second_time_stops(world):
    world.daemon("crash_on_tenth")
    model = whisper()
    for _ in range(2):
        assert [hear(model) for _ in range(9)] == ["8000 samples"] * 9
        with pytest.raises(RecogniserStopped):
            hear(model)
    with pytest.raises(RecogniserStopped):
        hear(model)
    assert len(world.children) == 2
    assert "while reading speech with Whisper base" in world.told[-1]["detail"]


def test_a_stop_is_remembered_after_heliox_starts_again_until_a_version_changes(world):
    world.daemon("crash_at_load")
    for _ in range(2):
        with pytest.raises(RecogniserStopped):
            whisper()
    world.now += 30 * 24 * 3600
    later = world.daemon("works")
    assert later.status()["stopped"] and "access violation" in later.status()["detail"]
    with pytest.raises(RecogniserStopped):
        whisper()
    assert len(world.children) == 2  # not even started
    world.versions["ctranslate2"] = "4.9.0"
    updated = world.daemon("works")
    assert updated.status() == {"stopped": False} and hear(whisper()) == "8000 samples"


def test_one_crash_is_remembered_too_so_a_second_start_of_heliox_gets_one_try(world):
    world.daemon("crash_at_load")
    with pytest.raises(RecogniserStopped):
        whisper()
    world.daemon("crash_at_load")
    with pytest.raises(RecogniserStopped):
        whisper()
    assert world.told[-1]["again"] is False


def test_crashes_more_than_a_day_apart_never_add_up(world):
    world.daemon("crash_at_load")
    for _ in range(4):
        with pytest.raises(RecogniserStopped):
            whisper()
        world.now += 25 * 3600
    assert [told["again"] for told in world.told] == [True] * 4


def test_try_again_gives_one_more_try(world):
    hearing = world.daemon("crash_at_load", "crash_at_load", "crash_at_load", "works")
    for _ in range(2):
        with pytest.raises(RecogniserStopped):
            whisper()
    hearing.record.one_more_try()
    assert hearing.status() == {"stopped": False}
    with pytest.raises(RecogniserStopped):
        whisper()
    assert hearing.status()["stopped"] and len(world.children) == 3
    hearing.record.one_more_try()
    assert hear(whisper()) == "8000 samples"


def test_a_process_that_hangs_is_ended_and_counted(world):
    waits: list[float] = []

    def wait(future, seconds):
        """A clock that runs out at once for a transcription, and waits as usual for the load."""
        waits.append(seconds)
        if len(waits) == 1:
            return future.result(timeout=60)
        raise TimeoutError

    hearing = world.daemon("hangs", wait=wait)
    with pytest.raises(RecogniserStopped):
        hear(whisper())
    assert world.children[0].process.poll() is not None
    assert waits == [asr_process.LOAD_TIMEOUT_SECONDS, asr_process.REQUEST_TIMEOUT_SECONDS + 10.0]
    assert hearing.record.last["how"] == "stopped answering" and hearing.record.last["code"] is None


def test_an_answer_that_cannot_be_read_ends_the_process(world):
    hearing = world.daemon("rubbish")
    with pytest.raises(RecogniserStopped):
        hear(whisper())
    assert world.children[0].process.poll() is not None
    assert hearing.record.last["how"] == "gave an answer that could not be read"


def test_a_process_that_cannot_be_started_counts_as_a_stop(tmp_path):
    def start(_on_end):
        raise OSError(1455, "The paging file is too small")

    hearing = Recognisers(start=start, record=StopRecord(tmp_path / "s.json", versions=dict))
    for _ in range(2):
        with pytest.raises(RecogniserStopped):
            hearing.call("cards")
    assert "could not be started (The paging file is too small)" in hearing.status()["detail"]


def test_ended_on_purpose_is_not_a_stop(world):
    hearing = world.daemon("works")
    model = whisper()
    hearing.close()
    assert world.children[0].process.wait(timeout=20) == 0
    assert hearing.stops == 0 and world.told == []
    assert hear(model) == "8000 samples"  # asked again, it starts again with the model


def test_the_process_ends_when_the_daemon_is_killed():
    """The real process with no model asked of it, under a parent that is killed without a chance to clean up."""
    code = (
        "from pilot.system import asr_process\n"
        "child = asr_process._spawn()\n"
        "print(child.pid, flush=True)\n"
        "import threading; threading.Event().wait(120)\n"
    )
    env = {**os.environ, "PYTHONPATH": str(PILOT.parent)}
    parent = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, env=env)
    try:
        child = psutil.Process(int(parent.stdout.readline()))
    finally:
        parent.kill()
        parent.wait(timeout=20)
        parent.stdout.close()
    psutil.wait_procs([child], timeout=30)
    assert not child.is_running()


# ── The graphics card ──


def test_a_crash_on_the_graphics_card_is_the_card_s_fault_and_the_processor_takes_over(world, monkeypatch):
    from pilot.system import gpu_arbiter

    faults: list[str] = []
    monkeypatch.setattr(
        gpu_arbiter, "arbiter", lambda: SimpleNamespace(record_fault=lambda component, _m: faults.append(component))
    )
    hearing = world.daemon("crash_at_load", "works")
    with pytest.raises(RecogniserStopped):
        whisper("cuda")
    assert faults == ["whisper"] and world.told[-1]["again"] is True and hearing.card_failed
    assert voice._faster_whisper_runtime("base") == ("cpu", "int8")
    assert voice._faster_whisper_device_reason == asr_process.CARD_REASON
    assert hear(whisper("cpu")) == "8000 samples"
    assert world.daemon("works").card_failed  # after Heliox starts again too
    world.now += asr_process.CARD_REMEMBERED_SECONDS + 1
    assert not world.daemon("works").card_failed


def test_parakeet_leaves_a_card_the_process_crashed_on(world, tmp_path):
    from pilot.system.parakeet_asr import FILES, ParakeetTranscriber

    for name in FILES:
        (tmp_path / name).write_bytes(b"x")
    hearing = world.daemon("works")
    parakeet = ParakeetTranscriber(tmp_path, provider="cuda")
    hearing.record.add(device="cuda", code=None, how="ended", doing="reading speech with Parakeet")
    parakeet._open = lambda _library: SimpleNamespace(
        create_stream=lambda: SimpleNamespace(accept_waveform=lambda *_a: None), decode_stream=lambda _s: None
    )
    assert parakeet.load() and parakeet.provider == "cpu" and parakeet.device_reason == asr_process.CARD_REASON


# ── Words, and what is never started ──


@pytest.mark.parametrize(
    ("code", "words"),
    [
        (0xC0000005, "ended with an access violation (0xC0000005)"),
        (0xC0000409, "ended with a fatal error in one of its libraries (0xC0000409)"),
        (0xC0001234, "ended with a system error (0xC0001234)"),
        (-11, "ended with an access violation (SIGSEGV)"),
        (3, "ended unexpectedly (exit code 3)"),
        (None, "ended"),
    ],
)
def test_the_exit_code_is_said_in_words(code, words):
    assert asr_process.exit_words(code) == words


def test_what_to_try_fits_the_system_and_the_reason():
    assert "Visual C++ Redistributable" in asr_process.advice(0xC0000005, system="win32")
    for system in ("darwin", "linux"):
        assert "reinstall Heliox's speech packages" in asr_process.advice(-11, system=system)
        assert "free memory" in asr_process.advice(-9, system=system)
    assert "smaller Whisper model" in asr_process.advice(None, asr_process.HUNG)


def test_without_a_recogniser_or_its_model_no_process_is_started(monkeypatch):
    from pilot.system.model_presence import SpeechModelMissing

    def start(_on_end):
        raise AssertionError("a process was started")

    monkeypatch.setattr(asr_process, "_shared", Recognisers(start=start))
    voice._faster_whisper_model_cache.clear()
    with pytest.raises(ImportError):
        voice._get_faster_whisper_model("base")  # the package is not installed
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace())
    monkeypatch.setattr("pilot.system.model_presence.faster_whisper_source", lambda _name: None)
    with pytest.raises(SpeechModelMissing):
        voice._get_faster_whisper_model("base")  # its model is not on this computer
    assert asr_process.nvidia_cards() == (0, [])
    assert asr_process.TurnDetector().load() is False


def test_only_the_recognisers_process_imports_their_libraries():
    """An import of one of these is enough to end the process it happens in on a computer with mismatched libraries."""
    libraries = {"ctranslate2", "faster_whisper", "whisper", "sherpa_onnx", "onnxruntime"}
    importers = set()
    for path in PILOT.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module or ""]
            if libraries & {name.split(".")[0] for name in names}:
                importers.add(path.relative_to(PILOT).as_posix())
    # turn_detector.SmartTurnDetector is what the process runs; the listener holds asr_process.TurnDetector.
    assert importers == {"system/asr_worker.py", "system/turn_detector.py"}
    assert "SmartTurnDetector" not in Path(voice.__file__).read_text(encoding="utf-8")


# ── The listener and the window ──


def listening(monkeypatch, tmp_path) -> tuple[voice.ContinuousVoiceListener, list[tuple[str, dict]]]:
    """A listener that runs, warm, with Whisper chosen and everything about the microphone left out."""
    config = PilotConfig()
    config.voice.transcription_engine = "faster_whisper"
    config.voice.turn_detection = "silence"
    statuses: list[tuple[str, dict]] = []

    async def on_status(status, data):
        statuses.append((status, data))

    item = voice.ContinuousVoiceListener(wake_words=["hey heliox"], config=config, on_status=on_status)
    item._loop = asyncio.get_running_loop()
    item._running = True
    item._warmed = asyncio.Event()
    asr_process.recognisers().on_stop = item._recognisers_stopped
    voice._faster_whisper_model_cache.clear()
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace())
    monkeypatch.setattr("pilot.system.model_presence.faster_whisper_source", lambda name: name)
    monkeypatch.setattr(voice, "_faster_whisper_runtime", lambda _name="base": ("cpu", "int8"))
    path = tmp_path / "utterance.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(np.zeros(8000, np.int16).tobytes())
    monkeypatch.setattr(voice, "_record_audio", AsyncMock(return_value=str(path)))  # the recorder is not active
    return item, statuses


async def until(condition) -> None:
    for _ in range(2000):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it never happened")


@pytest.mark.asyncio
async def test_a_crash_while_warming_is_tried_again_and_then_heard(world, monkeypatch, tmp_path):
    world.daemon("crash_at_load", "works")
    item, statuses = listening(monkeypatch, tmp_path)
    item._transcriber_warmup_task = asyncio.create_task(item._warm_transcriber())
    await item._transcriber_warmup_task
    await until(lambda: "hearing_ready" in [name for name, _ in statuses])
    assert ("hearing_loading", {"message": "Speech recognition stopped. Starting it again…"}) in statuses
    assert "recogniser_stopped" not in [name for name, _ in statuses]
    assert item.get_stats()["hears"] and await item._record_and_transcribe() == "8000 samples"


@pytest.mark.asyncio
async def test_a_second_crash_is_told_once_and_the_bar_never_says_it_hears(world, monkeypatch, tmp_path):
    world.daemon("crash_at_load")
    item, statuses = listening(monkeypatch, tmp_path)
    item._transcriber_warmup_task = asyncio.create_task(item._warm_transcriber())
    await item._transcriber_warmup_task
    for _ in range(3):
        assert await item._record_and_transcribe() == ""
    await asyncio.sleep(0)
    told = [data for name, data in statuses if name == "recogniser_stopped"]
    assert len(told) == 1 and told[0]["new"] is True and told[0]["message"] == asr_process.STOPPED_MESSAGE
    assert "hearing_ready" not in [name for name, _ in statuses]
    stats = item.get_stats()
    assert stats["hears"] is False and stats["recogniser"]["stopped"] is True
    (entry,) = model_health.recogniser_entries(stats, ["cpu"])
    assert entry["state"] == "unavailable" and entry["reason"] == asr_process.STOPPED_MESSAGE
    assert "access violation" in entry["last_fault"]["message"] and "What to try" in entry["last_fault"]["message"]


@pytest.mark.asyncio
async def test_a_sentence_lost_to_a_crash_is_asked_for_again_and_the_next_is_heard(world, monkeypatch, tmp_path):
    world.daemon("crash_on_tenth", "works")
    item, statuses = listening(monkeypatch, tmp_path)
    await item._warm_transcriber()  # its first inference is the first of the ten
    for _ in range(8):
        assert await item._record_and_transcribe() == "8000 samples"
    assert await item._record_and_transcribe() == ""
    await until(lambda: [name for name, _ in statuses].count("hearing_ready") == 2)
    names = [name for name, _ in statuses]
    assert "hearing_not_ready" in names and "hearing_loading" in names and "recogniser_stopped" not in names
    assert await item._record_and_transcribe() == "8000 samples"


@pytest.mark.asyncio
async def test_a_listener_started_after_a_remembered_stop_says_so_and_tries_only_when_asked(
    world, monkeypatch, tmp_path
):
    hearing = world.daemon("works")
    for _ in range(2):
        hearing.record.add(device="cpu", code=0xC0000005, how=asr_process.exit_words(0xC0000005), doing="")
    item, statuses = listening(monkeypatch, tmp_path)
    item._running = False
    monkeypatch.setattr(item._recorder, "start", lambda: True)
    monkeypatch.setattr(item._recorder, "wait_until_receiving", AsyncMock(return_value=True))
    for name in ("_listen_loop", "_watch_calls", "_watch_capture"):
        monkeypatch.setattr(item, name, AsyncMock())
    monkeypatch.setattr(item, "_note_recogniser_missing", lambda: None)
    await item.start()
    await item._transcriber_warmup_task
    await asyncio.sleep(0)
    assert [name for name, _ in statuses] == ["recogniser_stopped"] and statuses[0][1]["new"] is False
    assert world.children == []

    from pilot.server import PilotServer

    server = PilotServer(item.config)
    server._voice_listener = item
    assert server._readiness()["hears"]["recogniser"]["advice"].startswith("What to try")
    assert (await server._handle_voice_recogniser_retry({}, None))["status"] == "ok"
    await until(lambda: "hearing_ready" in [name for name, _ in statuses])
    assert len(world.children) == 1 and server._readiness()["hears"]["state"] == "on"
    await item.stop()


@pytest.mark.asyncio
async def test_the_stop_is_said_aloud_once_when_new_and_never_for_a_remembered_one(monkeypatch):
    from pilot.server import PilotServer

    server = PilotServer(PilotConfig())
    server._speak_companion_text = AsyncMock()
    server._broadcast_notification = AsyncMock()
    told = {"message": asr_process.STOPPED_MESSAGE, "detail": "d", "advice": "a"}
    await server._voice_status_broadcast("recogniser_stopped", {**told, "new": False})
    await asyncio.sleep(0)
    server._speak_companion_text.assert_not_called()
    await server._voice_status_broadcast("recogniser_stopped", {**told, "new": True})
    await asyncio.sleep(0)
    server._speak_companion_text.assert_awaited_once()
    assert server._speak_companion_text.await_args.args == (asr_process.STOPPED_MESSAGE,)


@pytest.mark.asyncio
async def test_typed_requests_and_the_window_s_connection_carry_on_after_the_crash(held_server, world):  # noqa: F811
    """The daemon with a window connected: the recognisers crash twice, and the same connection still answers."""
    server, release, executed = held_server
    release.set()
    start = asyncio.create_task(server.start())
    await until(lambda: server._server is not None and server._server.sockets)
    port = server._server.sockets[0].getsockname()[1]
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
            await ws.send(json.dumps({"jsonrpc": "2.0", "method": "auth", "params": {"token": "test-token"}, "id": 1}))
            await _reply(ws, 1)
            server._handlers["voice_listener_stats"] = server._handle_voice_listener_stats
            hearing = world.daemon("crash_at_load")
            for _ in range(2):
                with pytest.raises(RecogniserStopped):
                    await asyncio.to_thread(whisper)
            assert hearing.status()["stopped"]
            await ws.send(
                json.dumps({"jsonrpc": "2.0", "method": "execute", "params": {"input": "open my mail"}, "id": 2})
            )
            assert (await _reply(ws, 2))["result"] == {"status": "success", "message": "Opened: open my mail"}
            await ws.send(json.dumps({"jsonrpc": "2.0", "method": "voice_listener_stats", "params": {}, "id": 3}))
            shown = (await _reply(ws, 3))["result"]["recogniser"]
            assert shown["stopped"] and shown["message"] == asr_process.STOPPED_MESSAGE
        assert executed == ["open my mail"]
    finally:
        await start
        await server.stop()
