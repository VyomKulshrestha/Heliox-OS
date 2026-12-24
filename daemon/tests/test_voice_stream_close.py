"""Closing a microphone or speaker stream whose driver hangs: Heliox hears and speaks again within a bound, and the
streams left behind are counted, silent and capped. Counted clocks and stand-in drivers only."""

from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from pilot.config import PilotConfig
from pilot.system import audio_health, voice
from pilot.system.platform_detect import Platform

SYSTEMS = [Platform.LINUX, Platform.MACOS, Platform.WINDOWS]


class Driver:
    """PortAudio's streams, and the clock their closes are waited on. ``hangs`` names the calls that do not return
    (until ``let_go``); ``stop()`` always hangs, as it does for a source that delivers nothing."""

    class CallbackAbort(Exception):
        pass

    def __init__(self, hangs: tuple[str, ...] = ()) -> None:
        self.hangs = hangs
        self.now = 0.0
        self.streams: list = []
        self.stuck = 0
        self.given_up = 0
        self.let_go = threading.Event()
        self.default = SimpleNamespace(device=(0, 0))
        self.refreshed = 0
        driver = self

        class Stream:
            def __init__(self, callback=None, **_options) -> None:
                self.callback, self.calls, self.active, self.latency = callback, [], False, 0.0
                driver.streams.append(self)

            def start(self) -> None:
                self.active = True

            def _call(self, name: str) -> None:
                self.calls.append(name)
                if name == "stop" or name in driver.hangs:
                    driver.stuck += 1
                    driver.let_go.wait(30)  # ended by the fixture; the limits run on the counted clock
                self.active = False

            def stop(self) -> None:
                self._call("stop")

            def abort(self) -> None:
                self._call("abort")

            def close(self) -> None:
                self._call("close")

            def deliver(self) -> None:
                try:
                    self.callback(np.ones((800, 1), dtype=np.int16), 800, None, None)
                except driver.CallbackAbort:
                    self.active = False

        self.InputStream = self.OutputStream = Stream

    def query_devices(self, index=None, kind=None):
        found = {"name": "pulse", "max_input_channels": 2, "max_output_channels": 2, "hostapi": 0, "index": 0}
        return [found] if index is None and kind is None else found

    def query_hostapis(self, _index=None):
        return {"name": "ALSA"} if _index is not None else [{"name": "ALSA"}]

    def check_input_settings(self, **_options) -> None:
        pass

    def _terminate(self) -> None:
        self.refreshed += 1

    def _initialize(self) -> None:
        pass

    # the clock
    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def wait(self, event: threading.Event, seconds: float) -> bool:
        """True when the close returned; False, ``seconds`` later on the counted clock, once a call has hung."""
        for _ in range(4000):  # a safety stop, never a verdict
            if event.is_set():
                return True
            if self.stuck > self.given_up:
                self.given_up += 1
                self.now += seconds
                return False
            time.sleep(0.005)
        raise AssertionError("neither closed nor hung")


@pytest.fixture
def desk(monkeypatch):
    made: list[Driver] = []

    def make(system: Platform, hangs: tuple[str, ...] = ()) -> Driver:
        driver = Driver(hangs)
        made.append(driver)
        monkeypatch.setitem(sys.modules, "sounddevice", driver)
        monkeypatch.setattr(voice, "CURRENT_PLATFORM", system)
        monkeypatch.setattr(voice, "_close_clock", driver)
        monkeypatch.setattr(voice, "_portaudio_inputs_open", 0)
        monkeypatch.setattr(voice, "_streams_closing", {"microphone": 0, "speaker": 0})
        monkeypatch.setattr(voice, "_output_line", voice._OutputLine())
        monkeypatch.setattr(voice, "_same_core_audio_device", lambda *_args: False)
        monkeypatch.setattr(voice._ContinuousRecorder, "_start_windows_wasapi", lambda self: False)
        monkeypatch.setattr(audio_health, "pulse_sources", lambda: [])
        monkeypatch.setattr(audio_health, "default_speaker_name", lambda: "")
        monkeypatch.setattr(audio_health, "default_microphone_identity", lambda: ("mic", "Mic"))
        return driver

    yield make
    for driver in made:
        driver.let_go.set()
    for thread in threading.enumerate():
        if thread.name in ("heliox-microphone-close", "heliox-speaker-close"):
            thread.join(5)


@pytest.mark.parametrize("system", SYSTEMS)
@pytest.mark.parametrize("hangs", [(), ("abort", "close")])
def test_the_microphone_is_open_again_within_the_bound_whatever_the_driver_does(desk, system, hangs):
    driver = desk(system, hangs)
    recorder = voice._ContinuousRecorder()
    assert recorder._open_capture(), recorder.last_error
    old = driver.streams[0]
    old.deliver()
    assert recorder.frames_received == 1
    assert recorder.reopen() and recorder.is_active
    assert driver.now <= voice.STREAM_CLOSE_WAIT_SECONDS + voice.CALLBACK_END_SECONDS + 0.05
    assert "stop" not in old.calls
    old.deliver()  # the old stream still delivers while its driver holds it: none of it is heard twice
    assert recorder.frames_received == 1
    driver.streams[-1].deliver()
    assert recorder.frames_received == 2
    # PortAudio is not ended under a stream that is still closing.
    assert (driver.refreshed > 0) == (not hangs)
    assert voice._portaudio_inputs_open == (2 if hangs else 1)


def test_on_linux_a_given_up_input_ends_its_own_thread_before_it_is_aborted(desk):
    driver = desk(Platform.LINUX)
    recorder = voice._ContinuousRecorder()
    assert recorder._open_capture()
    stream = driver.streams[0]
    seen: list[bool] = []
    real_abort = stream.abort
    stream.abort = lambda: (seen.append(stream.active), real_abort())
    driver.sleep = lambda seconds: (setattr(driver, "now", driver.now + seconds), stream.deliver())
    recorder._close_capture()
    assert seen == [False] and driver.now < voice.CALLBACK_END_SECONDS


def test_streams_left_behind_are_capped_and_the_device_opens_again_once_they_are_let_go(desk):
    driver = desk(Platform.LINUX, ("abort",))
    recorder = voice._ContinuousRecorder()
    assert recorder._open_capture()
    results = [recorder.reopen() for _ in range(20)]
    assert results == [True] * (voice.STREAMS_CLOSING_MAX - 1) + [False] * (21 - voice.STREAMS_CLOSING_MAX)
    assert len(driver.streams) == voice.STREAMS_CLOSING_MAX
    assert recorder.last_error == voice.not_released("microphone") and "restart Heliox" in recorder.last_error
    with pytest.raises(voice.StreamsNotReleased):
        voice._record_samples(driver, 1, 16000)
    assert len(driver.streams) == voice.STREAMS_CLOSING_MAX

    driver.let_go.set()
    for _ in range(1000):
        if not voice._streams_closing["microphone"]:
            break
        time.sleep(0.005)
    assert recorder.reopen() and recorder.last_error == ""


@pytest.mark.asyncio
async def test_a_microphone_that_is_never_let_go_is_said_once(desk, monkeypatch):
    driver = desk(Platform.LINUX, ("abort",))
    said: list[tuple[str, str]] = []

    async def on_status(name, data):
        said.append((name, data.get("reason", "")))

    listener = voice.ContinuousVoiceListener(wake_words=["hey heliox"], on_status=on_status, config=PilotConfig())
    recorder = listener._recorder
    assert recorder._open_capture()
    clock = [0.0]
    ticks = 0
    real_sleep = voice.asyncio.sleep
    watchdog = audio_health.CaptureWatchdog
    monkeypatch.setattr(audio_health, "CaptureWatchdog", lambda: watchdog(lambda: clock[0]))

    async def tick(_seconds):
        nonlocal ticks
        ticks += 1
        clock[0] += 1.0  # the source delivers nothing at any time
        listener._running = ticks < 200
        await real_sleep(0)

    monkeypatch.setattr(voice.asyncio, "sleep", tick)
    listener._running = True
    await listener._watch_capture()
    reasons = [reason for name, reason in said if name == "microphone_problem"]
    assert reasons.count("not_released") == 1 and reasons[-1] == "not_released"
    assert listener.capture_notice == voice.not_released("microphone")
    assert len(driver.streams) == voice.STREAMS_CLOSING_MAX


@pytest.mark.parametrize("system", SYSTEMS)
def test_the_speakers_are_open_again_within_the_bound_and_capped(desk, system):
    driver = desk(system, ("abort", "close"))
    line = voice._output_line
    line.ensure(24000, 1)
    before = driver.now
    line.device_lost("no audio")
    assert driver.now - before == voice.STREAM_CLOSE_WAIT_SECONDS and line.stream is None
    for _ in range(voice.STREAMS_CLOSING_MAX - 1):
        line.ensure(24000, 1)
        line.close()
    with pytest.raises(voice.StreamsNotReleased, match="speaker"):
        line.ensure(24000, 1)
    assert len(driver.streams) == voice.STREAMS_CLOSING_MAX and driver.refreshed == 0


def test_a_native_windows_stream_that_hangs_is_left_and_feeds_nothing(desk, monkeypatch):
    driver = desk(Platform.WINDOWS)
    monkeypatch.setattr(audio_health, "soundcard_module", lambda: None)
    released: list[bool] = []

    def pump_hangs() -> None:
        driver.stuck += 1
        driver.let_go.wait(30)

    pump = threading.Thread(target=pump_hangs, daemon=True)
    recorder = voice._ContinuousRecorder()
    recorder._soundcard_thread, recorder._soundcard_stop = pump, threading.Event()
    recorder._soundcard_recorder = SimpleNamespace(__exit__=lambda *_args: released.append(pump.is_alive()))
    stop = recorder._soundcard_stop
    pump.start()
    recorder._close_capture()
    assert driver.now == voice.STREAM_CLOSE_WAIT_SECONDS and not recorder.is_active and stop.is_set()
    assert released == []  # never released while its reader still uses it
    driver.let_go.set()
    for _ in range(1000):
        if released:
            break
        time.sleep(0.005)
    assert released == [False]


def test_a_recording_from_a_silent_microphone_ends_in_an_error(desk, monkeypatch):
    driver = desk(Platform.LINUX)
    waits: list[float] = []
    real_wait = driver.wait

    def wait(event, seconds):
        waits.append(seconds)
        if len(waits) == 1:  # the recording itself: nothing arrives
            return False
        return real_wait(event, seconds)

    monkeypatch.setattr(driver, "wait", wait)
    with pytest.raises(RuntimeError, match="sent only 0.0 of 3 s"):
        voice._record_samples(driver, 3, 16000)
    assert waits[0] == 3 + voice.RECORDING_GRACE_SECONDS
    assert driver.streams[0].calls == ["abort", "close"] and voice._portaudio_inputs_open == 0


def test_a_recording_is_its_own_length(desk, monkeypatch):
    driver = desk(Platform.LINUX)
    real_wait = driver.wait

    def wait(event, seconds):
        for _ in range(25):  # 1.25 s of blocks
            driver.streams[0].deliver()
        return real_wait(event, seconds)

    monkeypatch.setattr(driver, "wait", wait)
    assert len(voice._record_samples(driver, 1, 16000)) == 16000
