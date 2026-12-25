"""The microphone survives a real desk: a stream that fails or stalls, a call app taking the device, the default
microphone changing, a configured microphone coming back, and a muted device sending pure zeros. Fake capture
backends only; no audio packages are needed."""

from __future__ import annotations

import asyncio
import threading

import numpy as np
import pytest

from pilot.config import PilotConfig
from pilot.system import audio_health
from pilot.system.audio_health import CaptureState, CaptureWatchdog


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def state(frames: int, **changes) -> CaptureState:
    values = {"frames": frames, "error": "", "zero_seconds": 0.0, "active": True, "default_name": "USB mic"}
    values.update(changes)
    return CaptureState(**values)


def test_a_stream_that_stops_delivering_is_reopened_after_three_seconds():
    clock = Clock()
    dog = CaptureWatchdog(clock)
    dog.opened("USB mic")
    assert dog.check(state(10)).action == "ok"
    clock.now += 2.9
    assert dog.check(state(10)).action == "ok"
    clock.now += 0.2
    decision = dog.check(state(10))
    assert (decision.action, decision.reason) == ("reopen", "no_audio")
    assert "stopped sending sound" in decision.message


def test_a_failed_stream_is_reopened_at_once_and_recovery_is_reported_once():
    clock = Clock()
    dog = CaptureWatchdog(clock)
    dog.opened("USB mic")
    dog.check(state(10))
    decision = dog.check(state(11, error="AUDCLNT_E_DEVICE_INVALIDATED"))  # a call app took the headset
    assert (decision.action, decision.reason) == ("reopen", "stream_failed")
    dog.reopen_succeeded("USB mic")
    assert not dog.recovered(state(12))  # not yet: hardly any sound since
    assert dog.recovered(state(20))
    assert not dog.recovered(state(30))
    assert dog.problem == ""


def test_the_default_microphone_is_followed_only_when_the_setting_is_auto():
    clock = Clock()
    dog = CaptureWatchdog(clock)
    dog.opened("USB mic")
    assert dog.check(state(1, default_name="Headset (Jabra)", auto=False)).action == "ok"
    decision = dog.check(state(2, default_name="Headset (Jabra)"))
    assert (decision.action, decision.reason) == ("reopen", "default_changed")
    assert "Headset (Jabra)" in decision.message
    dog.reopen_succeeded("Headset (Jabra)")
    assert dog.check(state(3, default_name="Headset (Jabra)")).action == "ok"
    assert dog.check(state(4, default_name="")).action == "ok"  # unknown default: no switching


def test_the_configured_microphone_is_taken_back_when_it_returns():
    dog = CaptureWatchdog(Clock())
    dog.opened("Laptop mic")
    decision = dog.check(state(1, auto=False, using_fallback=True, configured_available=True))
    assert (decision.action, decision.reason) == ("reopen", "device_returned")


def test_pure_zeros_are_reported_then_retried_every_thirty_seconds():
    clock = Clock()
    dog = CaptureWatchdog(clock)
    dog.opened("USB mic")
    frames = 0
    actions = []
    for _ in range(70):
        clock.now += 1.0
        frames += 20
        zero = max(0.0, clock.now - 105.0)  # silent from 5 s in
        actions.append(dog.check(state(frames, zero_seconds=zero)).action)
    assert actions.count("notice") == 1
    assert actions.count("reopen") == 2  # cheap, and sometimes wins the device back from another app
    assert dog.problem == "silent"
    assert dog.recovered(state(frames + 50, zero_seconds=0.0))


def test_reopening_backs_off_while_it_brings_no_sound():
    clock = Clock()
    dog = CaptureWatchdog(clock)
    dog.opened("USB mic")
    reopened_at = []
    for _ in range(1200):  # two minutes of a dead device, checked every 0.1 s
        clock.now += 0.1
        if dog.check(state(5)).action == "reopen":
            reopened_at.append(round(clock.now - 100.0, 1))
            dog.reopen_succeeded("USB mic")  # it opens, but nothing comes
    gaps = [b - a for a, b in zip(reopened_at, reopened_at[1:], strict=False)]
    assert gaps[0] == pytest.approx(3.0, abs=0.15)
    assert max(gaps) >= 29.0  # settles at one try every 30 s
    assert len(reopened_at) <= 10


def test_device_probes_are_empty_without_the_audio_packages(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "soundcard", None)
    assert audio_health.default_microphone_name() == ""
    assert audio_health.default_speaker_name() == ""
    assert not audio_health.microphone_present("USB mic")


# ── the recorder ──


def test_the_recorder_measures_runs_of_exact_zeros():
    from pilot.system.voice import _ContinuousRecorder

    recorder = _ContinuousRecorder()
    recorder._publish_audio_block(np.zeros(800, dtype=np.int16))
    assert recorder.zero_seconds >= 0.0 and recorder._zeros_since is not None
    recorder._publish_audio_block(np.full(800, 3, dtype=np.int16))  # one LSB of hiss is signal
    assert recorder.zero_seconds == 0.0


@pytest.mark.asyncio
async def test_reopening_keeps_the_queue_so_a_waiting_utterance_carries_on(monkeypatch):
    from pilot.system import voice

    recorder = voice._ContinuousRecorder()
    opened = []

    def fake_open() -> bool:
        opened.append(True)
        recorder._stream = object()
        return True

    monkeypatch.setattr(recorder, "_open_capture", fake_open)
    assert recorder.start()
    queue = recorder._queue
    assert recorder.reopen()
    assert recorder._queue is queue and queue.empty()  # no stop sentinel: the wait is not ended
    assert len(opened) == 2


# ── the listener ──


class FakeRecorder:
    """A capture backend that can die and come back."""

    def __init__(self) -> None:
        self.alive = True
        self._frames = 0
        self.last_error = ""
        self.zero_seconds = 0.0
        self.is_active = True
        self.using_fallback_input = False
        self.preferred_device = "auto"
        self.input_device_name = "Microphone (USBAudio1.0)"
        self.reopened = 0
        self.lock = threading.Lock()

    @property
    def frames_received(self) -> int:
        with self.lock:
            if self.alive:
                self._frames += 5
            return self._frames

    def reopen(self) -> bool:
        self.reopened += 1
        self.alive = True
        self.last_error = ""
        return True


@pytest.mark.asyncio
async def test_the_listener_reopens_a_dead_microphone_and_says_so(monkeypatch):
    from pilot.system.voice import ContinuousVoiceListener

    monkeypatch.setattr(audio_health, "STALL_SECONDS", 0.05)
    statuses: list[tuple[str, dict]] = []

    async def on_status(name, data):
        statuses.append((name, data))

    listener = ContinuousVoiceListener(wake_words=["hey heliox"], on_status=on_status, config=PilotConfig())
    fake = FakeRecorder()
    listener._recorder = fake
    listener._running = True
    watch = asyncio.ensure_future(listener._watch_capture(every_seconds=0.01))
    await asyncio.sleep(0.05)
    fake.alive = False  # 15:41:58: a call app takes the headset and the stream stops
    for _ in range(500):
        if any(name == "microphone_recovered" for name, _data in statuses):
            break
        await asyncio.sleep(0.01)
    listener._running = False
    await asyncio.wait_for(watch, 5)
    names = [name for name, _data in statuses]
    assert names[:2] == ["microphone_problem", "microphone_recovered"]
    assert statuses[0][1]["reason"] == "no_audio" and fake.reopened == 1
    assert listener._capture_watchdog.problem == "" and listener.capture_notice == ""


@pytest.mark.asyncio
async def test_the_listener_follows_a_new_default_microphone(monkeypatch):
    from pilot.system import voice
    from pilot.system.platform_detect import Platform

    names = iter(["USB mic", "USB mic", "Headset (Jabra)"] + ["Headset (Jabra)"] * 100)
    monkeypatch.setattr(voice, "CURRENT_PLATFORM", Platform.WINDOWS)
    monkeypatch.setattr(audio_health, "default_microphone_identity", lambda: (lambda n: (n, n))(next(names)))
    monkeypatch.setattr(audio_health, "default_speaker_name", lambda: "")
    statuses: list[tuple[str, dict]] = []

    async def on_status(name, data):
        statuses.append((name, data))

    listener = voice.ContinuousVoiceListener(wake_words=["hey heliox"], on_status=on_status, config=PilotConfig())
    fake = FakeRecorder()
    listener._recorder = fake
    listener._running = True
    watch = asyncio.ensure_future(listener._watch_capture(every_seconds=0.01))
    for _ in range(300):
        if fake.reopened:
            break
        await asyncio.sleep(0.01)
    listener._running = False
    await asyncio.wait_for(watch, 5)
    assert fake.reopened == 1
    assert statuses[0][1]["reason"] == "default_changed"


def test_on_macos_silence_also_points_at_the_microphone_permission():
    assert "Privacy & Security" in audio_health.silence_message("darwin")
    assert "Privacy" not in audio_health.silence_message("win32")
    assert "Privacy" not in audio_health.silence_message("linux")


def test_reopening_a_portaudio_microphone_rereads_the_device_list(monkeypatch):
    from pilot.system import voice

    recorder = voice._ContinuousRecorder()
    recorder.capture_backend = "portaudio"
    refreshed = []
    monkeypatch.setattr(voice, "_refresh_audio_devices", lambda: refreshed.append(True))
    monkeypatch.setattr(recorder, "_open_capture", lambda: True)
    assert recorder.reopen() and refreshed == [True]
    recorder.capture_backend = "windows_wasapi"  # WASAPI sees new devices without a refresh
    assert recorder.reopen() and refreshed == [True]


@pytest.mark.asyncio
async def test_a_refused_macos_permission_is_said_at_once(monkeypatch):
    from pilot.system import macos_permissions
    from pilot.system.voice import ContinuousVoiceListener

    monkeypatch.setattr(macos_permissions, "microphone_state", lambda: macos_permissions.PermissionState.DENIED)
    statuses: list[tuple[str, dict]] = []

    async def on_status(name, data):
        statuses.append((name, data))

    listener = ContinuousVoiceListener(wake_words=["hey heliox"], on_status=on_status, config=PilotConfig())
    fake = FakeRecorder()
    fake.zero_seconds = 5.0  # macOS gives a refused app pure zeros
    listener._recorder = fake
    listener._running = True
    watch = asyncio.ensure_future(listener._watch_capture(every_seconds=0.01))
    for _ in range(300):
        if statuses:
            break
        await asyncio.sleep(0.01)
    listener._running = False
    await asyncio.wait_for(watch, 5)
    name, data = statuses[0]
    assert (name, data["reason"]) == ("microphone_problem", "permission")
    assert "Privacy & Security" in data["message"]
    assert len([s for s in statuses if s[1]["reason"] == "permission"]) == 1  # said once, not every second
    assert not listener._capture_watchdog.recovered(
        CaptureState(frames=10_000, error="", zero_seconds=5.0, active=True)
    )  # still zeros: not recovered


@pytest.mark.asyncio
async def test_off_macos_the_permission_check_says_nothing(monkeypatch):
    from pilot.system import macos_permissions
    from pilot.system.voice import ContinuousVoiceListener

    monkeypatch.setattr(macos_permissions, "microphone_state", lambda: macos_permissions.PermissionState.CANNOT_TELL)
    listener = ContinuousVoiceListener(wake_words=["hey heliox"], config=PilotConfig())
    assert not await listener._check_microphone_permission()


class FakeSoundcard:
    """soundcard as the WASAPI path uses it: the first recorder dies with "device invalidated", the next works."""

    class SoundcardRuntimeWarning(Warning):
        pass

    def __init__(self) -> None:
        self.opened = 0

    def all_microphones(self, include_loopback=False):
        return [self.default_microphone()]

    def default_microphone(self):
        card = self

        class Recorder:
            def __init__(self, dies: bool) -> None:
                self.dies, self.blocks = dies, 0

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def record(self, numframes):
                import time as _time

                self.blocks += 1
                if self.dies and self.blocks > 3:
                    raise RuntimeError("Error 0x88890004")  # AUDCLNT_E_DEVICE_INVALIDATED: a call app took it
                _time.sleep(0.005)
                return np.full((numframes, 1), 0.01, dtype=np.float32)

        class Microphone:
            name = "Headset (Jabra)"

            def recorder(self, samplerate, channels, blocksize):
                card.opened += 1
                return Recorder(dies=card.opened == 1)

        return Microphone()


@pytest.mark.asyncio
async def test_a_wasapi_stream_invalidated_by_a_call_app_is_reopened(monkeypatch):
    """10 November 15:41:58: record() raised 0x88890004, the pump thread ended, but the recorder still looked open."""
    import sys

    from pilot.system import voice
    from pilot.system.platform_detect import Platform

    card = FakeSoundcard()
    monkeypatch.setitem(sys.modules, "soundcard", card)
    monkeypatch.setattr(voice, "CURRENT_PLATFORM", Platform.WINDOWS)
    # The stall check stays well behind the pump's error, as it does in use (3 s against milliseconds): at 0.2 s a
    # loaded machine could starve the pump thread long enough for "no_audio" to be decided first.
    monkeypatch.setattr(audio_health, "STALL_SECONDS", 2.0)
    monkeypatch.setattr(audio_health, "default_microphone_identity", lambda: ("", ""))
    monkeypatch.setattr(audio_health, "default_speaker_name", lambda: "")
    statuses: list[tuple[str, dict]] = []

    async def on_status(name, data):
        statuses.append((name, data))

    listener = voice.ContinuousVoiceListener(wake_words=["hey heliox"], on_status=on_status, config=PilotConfig())
    recorder = listener._recorder
    assert recorder.start() and recorder.capture_backend == "windows_wasapi"
    listener._running = True
    watch = asyncio.ensure_future(listener._watch_capture(every_seconds=0.02))
    for _ in range(1000):
        if any(name == "microphone_recovered" for name, _data in statuses):
            break
        await asyncio.sleep(0.01)
    listener._running = False
    await asyncio.wait_for(watch, 5)
    recorder.stop()
    assert recorder.is_active is False
    assert statuses[0][0] == "microphone_problem" and statuses[0][1]["reason"] == "stream_failed"
    assert "0x88890004" in statuses[0][1]["message"]
    assert card.opened == 2 and any(name == "microphone_recovered" for name, _data in statuses)


def test_the_default_microphone_key_is_the_pulse_source_name_on_linux_and_the_name_elsewhere(monkeypatch):
    import sys
    from types import SimpleNamespace

    mic = SimpleNamespace(id="bluez_input.F4_4E.headset-head-unit", name="Rockerz 415")
    monkeypatch.setitem(sys.modules, "soundcard", SimpleNamespace(default_microphone=lambda: mic))
    assert audio_health.default_microphone_key("linux") == "bluez_input.F4_4E.headset-head-unit"
    assert audio_health.default_microphone_key("darwin") == "Rockerz 415"  # CoreAudio ids change on replug
    assert audio_health.default_microphone_key("win32") == "Rockerz 415"


@pytest.mark.skipif(not __import__("os").environ.get("HELIOX_REAL_PULSE"), reason="needs PulseAudio; opt-in (CI)")
def test_real_pulseaudio_names_and_opening_a_chosen_source():
    """CI, Linux platform readers: null sources "heliox_headset" (the default) and "heliox_mic". soundcard names
    the default by its source name; PortAudio's "pulse" device opens the source PULSE_SOURCE names."""
    import os
    import subprocess
    import time

    pytest.importorskip("sounddevice")
    from pilot.system import voice

    assert audio_health.default_microphone_key() == "heliox_headset"
    assert subprocess.run(["pactl", "get-default-source"], capture_output=True, text=True).stdout.strip() == (
        "heliox_headset"
    )
    sources = {entry["id"] for entry in audio_health.pulse_sources()}
    assert {"pulse::heliox_headset", "pulse::heliox_mic"} <= sources
    recorder = voice._ContinuousRecorder(preferred_device="auto")
    recorder.headset_input_choices = {"heliox_headset": "pulse::heliox_mic"}
    recorder._loop = None
    assert recorder._open_capture(), recorder.last_error
    try:
        time.sleep(1.0)
        short = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True, text=True).stdout
        mic_index = next(line.split("\t")[0] for line in short.splitlines() if "\theliox_mic\t" in line)
        outputs = subprocess.run(["pactl", "list", "source-outputs"], capture_output=True, text=True).stdout
        assert f"Source: {mic_index}" in outputs, outputs
        assert os.environ.get("PULSE_SOURCE") == "heliox_mic"
    finally:
        recorder._close_capture()


# Two microphones of the same model share a name: the watch tells them apart by the system's own identifier.
TWINS = {
    "linux": ("alsa_input.usb-0d8c_USB_Audio-00.mono", "alsa_input.usb-0d8c_USB_Audio-01.mono"),  # PulseAudio sources
    "win32": ("{0.0.1.00000000}.{6a7c1f0e-0001}", "{0.0.1.00000000}.{6a7c1f0e-0002}"),  # WASAPI endpoint ids
    "darwin": ("71", "84"),  # CoreAudio AudioObjectIDs
}


@pytest.mark.parametrize("system", sorted(TWINS))
def test_the_identity_of_the_default_microphone_is_the_system_s_own_id(system, monkeypatch):
    import sys
    from types import SimpleNamespace

    first, _second = TWINS[system]
    mic = SimpleNamespace(id=first, name="USB Audio Device")
    monkeypatch.setitem(sys.modules, "soundcard", SimpleNamespace(default_microphone=lambda: mic))
    assert audio_health.default_microphone_identity() == (first, "USB Audio Device")
    mic.id = ""  # no identifier given: the name stands in
    assert audio_health.default_microphone_identity() == ("USB Audio Device", "USB Audio Device")


@pytest.mark.parametrize("system", sorted(TWINS))
def test_switching_between_two_microphones_with_one_name_is_seen(system):
    first, second = TWINS[system]
    clock = [0.0]
    watchdog = audio_health.CaptureWatchdog(clock=lambda: clock[0])
    watchdog.opened("USB Audio Device", "", first)

    def state(key: str) -> audio_health.CaptureState:
        clock[0] += 1.0
        return audio_health.CaptureState(
            frames=int(clock[0]) * 10, error="", zero_seconds=0.0, active=True,
            default_name="USB Audio Device", default_key=key,
        )  # fmt: skip

    assert watchdog.check(state(first)).action == "ok"
    decision = watchdog.check(state(second))
    assert decision.action == "reopen" and decision.reason == "default_changed"
    watchdog.reopen_succeeded("USB Audio Device", "", second)
    assert watchdog.check(state(second)).action == "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize("system", sorted(TWINS))
async def test_the_listener_follows_a_new_default_with_the_same_name(system, monkeypatch):
    from pilot.system import voice
    from pilot.system.platform_detect import Platform

    first, second = TWINS[system]
    keys = iter([first, first, second] + [second] * 100)
    monkeypatch.setattr(voice, "CURRENT_PLATFORM", {"linux": Platform.LINUX, "win32": Platform.WINDOWS,
                                                    "darwin": Platform.MACOS}[system])  # fmt: skip
    monkeypatch.setattr(audio_health, "default_microphone_identity", lambda: (next(keys), "USB Audio Device"))
    monkeypatch.setattr(audio_health, "default_speaker_name", lambda: "")
    listener = voice.ContinuousVoiceListener(wake_words=["hey heliox"], config=PilotConfig())
    from unittest.mock import AsyncMock

    listener._check_microphone_permission = AsyncMock()  # macOS: no real permission check in a test
    fake = FakeRecorder()
    listener._recorder = fake
    listener._running = True
    watch = asyncio.ensure_future(listener._watch_capture(every_seconds=0.01))
    for _ in range(300):
        if fake.reopened:
            break
        await asyncio.sleep(0.01)
    listener._running = False
    await asyncio.wait_for(watch, 5)
    assert fake.reopened == 1


def test_soundcard_is_usable_from_any_thread_on_windows(monkeypatch):
    """soundcard initialises COM only on the thread that imports it; every other thread (each asyncio.to_thread
    worker) gets COM initialised before its first call, once, and the importing thread is left to soundcard."""
    import ctypes
    import sys
    import threading
    from types import SimpleNamespace

    calls: list[tuple[int, object, int]] = []
    fake_ole32 = SimpleNamespace(CoInitializeEx=lambda reserved, mode: calls.append((threading.get_ident(), reserved,
                                                                                    mode)) or 0)  # fmt: skip
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(ole32=fake_ole32), raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    import importlib.abc
    import importlib.util
    import types

    card = types.ModuleType("soundcard")
    card.default_microphone = lambda: SimpleNamespace(id="{0.0.1}.{a}", name="USB Audio Device")

    class Finder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
        """Imports the fake soundcard the way the real one is imported (it initialises COM itself then)."""

        def find_spec(self, name, path, target=None):
            return importlib.util.spec_from_loader(name, self) if name == "soundcard" else None

        def create_module(self, spec):
            return card

        def exec_module(self, module):
            return None

    def in_thread(fn):
        out = []
        t = threading.Thread(target=lambda: out.append(fn()))
        t.start()
        t.join()
        return out[0]

    monkeypatch.delitem(sys.modules, "soundcard", raising=False)
    monkeypatch.setattr(sys, "meta_path", [Finder(), *sys.meta_path])
    monkeypatch.setattr(audio_health, "_COM", threading.local())
    first_import = audio_health.soundcard_module
    assert in_thread(first_import) is card and calls == []
    assert in_thread(audio_health.default_microphone_identity) == ("{0.0.1}.{a}", "USB Audio Device")
    assert len(calls) == 1 and calls[0][1:] == (None, 0)  # the multithreaded apartment, on that thread
    worker = threading.Thread(target=lambda: [audio_health.soundcard_module() for _ in range(3)])
    worker.start()
    worker.join()
    assert len(calls) == 2  # once per thread, however many calls
    monkeypatch.delitem(sys.modules, "soundcard")


# ── a microphone chosen by its PulseAudio/PipeWire source name (Linux), with the sources passed in ──

USB = "alsa_input.usb-Blue_Yeti-00.analog-stereo"
BUILT_IN = "alsa_input.pci-0000_00_1f.3.analog-stereo"


class PulseDesk:
    """The sources PulseAudio lists, and PortAudio's one "pulse" device, which opens whatever PULSE_SOURCE names."""

    def __init__(self, monkeypatch) -> None:
        import os
        import sys
        from types import SimpleNamespace

        from pilot.system import voice
        from pilot.system.platform_detect import Platform

        self.sources = [USB, BUILT_IN]
        self.opened_on: list[str] = []
        desk = self

        class InputStream:
            def __init__(self, **_kwargs) -> None:
                pass

            def start(self) -> None:
                desk.opened_on.append(os.environ.get("PULSE_SOURCE", "the default"))

            def stop(self) -> None:
                pass

            close = stop

        pulse = {"name": "pulse", "max_input_channels": 32, "hostapi": 0}
        sounddevice = SimpleNamespace(
            InputStream=InputStream,
            default=SimpleNamespace(device=(0, 0)),
            query_devices=lambda index=None: [pulse] if index is None else pulse,
            query_hostapis=lambda _index: {"name": "ALSA"},
            check_input_settings=lambda **_kwargs: None,
        )
        monkeypatch.setitem(sys.modules, "sounddevice", sounddevice)
        monkeypatch.setattr(voice, "CURRENT_PLATFORM", Platform.LINUX)
        monkeypatch.setattr(voice, "_refresh_audio_devices", lambda: None)
        monkeypatch.setattr(voice, "_portaudio_inputs_open", 0)
        monkeypatch.setattr(audio_health, "pulse_sources", self.listed)
        monkeypatch.setattr(audio_health, "default_microphone_identity", lambda: (BUILT_IN, "Built-in Audio"))
        monkeypatch.setattr(audio_health, "default_microphone_key", lambda: BUILT_IN)
        monkeypatch.setattr(audio_health, "default_microphone_name", lambda: "Built-in Audio")
        monkeypatch.setattr(audio_health, "default_speaker_name", lambda: "")
        monkeypatch.setenv("PULSE_SOURCE", "")  # put back afterwards, whatever the recorder leaves there
        self.sounddevice = sounddevice

    def listed(self) -> list[dict[str, str]]:
        names = {USB: "Blue Yeti", BUILT_IN: "Built-in Audio"}
        return [{"id": f"pulse::{s}", "name": names[s], "hostapi": "PulseAudio"} for s in self.sources]


def test_a_chosen_pulse_source_is_opened_by_name_and_named_as_the_person_knows_it(monkeypatch):
    from pilot.system import voice

    desk = PulseDesk(monkeypatch)
    recorder = voice._ContinuousRecorder(preferred_device=f"pulse::{USB}")
    assert recorder._open_capture(), recorder.last_error
    assert desk.opened_on == [USB]
    assert recorder.input_device_name == "Blue Yeti" and not recorder.using_fallback_input

    desk.sources = [BUILT_IN]
    assert recorder.reopen()
    assert desk.opened_on[-1] == "the default" and recorder.using_fallback_input
    assert USB in recorder.input_device_notice

    desk.sources = [USB, BUILT_IN]
    assert recorder.reopen()
    assert desk.opened_on[-1] == USB and not recorder.using_fallback_input and recorder.input_device_notice == ""


def test_a_chosen_pulse_source_is_still_asked_for_when_pulseaudio_does_not_answer(monkeypatch):
    from pilot.system import voice

    desk = PulseDesk(monkeypatch)
    desk.sources = []
    assert audio_health.chosen_microphone_present(f"pulse::{USB}") is None
    recorder = voice._ContinuousRecorder(preferred_device=f"pulse::{USB}")
    assert recorder._open_capture(), recorder.last_error
    assert desk.opened_on == [USB] and not recorder.using_fallback_input
    assert recorder.input_device_name == "pulse"  # never the name of another microphone, the system default


@pytest.mark.asyncio
@pytest.mark.parametrize("instead_of_a_headset", [False, True])
@pytest.mark.parametrize("back_at", [4, 6])
async def test_an_unplugged_pulse_microphone_is_left_and_taken_up_again(monkeypatch, instead_of_a_headset, back_at):
    """PulseAudio moves the stream to another source without an error, so only the source list shows the loss. Back by
    the next look (4), the microphone in between is left at once and never announced as the one listened on."""
    from pilot.system import voice

    desk = PulseDesk(monkeypatch)
    statuses: list[tuple[str, str]] = []

    async def on_status(name, data):
        statuses.append((name, data.get("reason") or data.get("message", "")))

    listener = voice.ContinuousVoiceListener(wake_words=["hey heliox"], on_status=on_status, config=PilotConfig())
    recorder = listener._recorder
    if instead_of_a_headset:
        recorder.headset_input_choices = {BUILT_IN: f"pulse::{USB}"}
    else:
        recorder.preferred_device = f"pulse::{USB}"
    assert recorder._open_capture(), recorder.last_error
    real_sleep = asyncio.sleep
    ticks = 0

    async def tick(_seconds):
        nonlocal ticks
        ticks += 1
        recorder.frames_received += 10
        if ticks == 3:
            desk.sources = [BUILT_IN]
        elif ticks == back_at:
            desk.sources = [USB, BUILT_IN]
        elif ticks == 10:
            listener._running = False
        await real_sleep(0)

    monkeypatch.setattr(voice.asyncio, "sleep", tick)
    listener._running = True
    await listener._watch_capture()
    recorder._close_capture()
    assert desk.opened_on == [USB, "the default", USB]
    between = [("microphone_recovered", "Listening on Built-in Audio.")] if back_at == 6 else []
    assert statuses == [
        ("microphone_problem", "device_gone"),
        *between,
        ("microphone_problem", "device_returned"),
        ("microphone_recovered", "Listening on Blue Yeti."),
    ]


@pytest.mark.parametrize("setting", ["auto", "ALSA::pulse"])
def test_the_system_default_on_linux_is_named_as_the_person_knows_it(monkeypatch, setting):
    from pilot.system import voice

    desk = PulseDesk(monkeypatch)
    recorder = voice._ContinuousRecorder(preferred_device=setting)
    assert recorder._open_capture(), recorder.last_error
    assert desk.opened_on == ["the default"]
    assert recorder.input_device_name == "Built-in Audio"
    assert not recorder.using_fallback_input and recorder.input_device_notice == ""

    monkeypatch.setattr(audio_health, "default_microphone_name", lambda: "")  # the sound server gives no name
    assert recorder.reopen()
    assert recorder.input_device_name == "pulse"
    assert audio_health.listening_on(recorder.input_device_name) == "Listening on the system default microphone."


@pytest.mark.parametrize("opened", ["default", "pulse", "PipeWire"])
def test_only_linux_looks_up_the_name_behind_the_sound_server(monkeypatch, opened):
    monkeypatch.setattr(audio_health, "default_microphone_name", lambda: "Blue Yeti")
    assert audio_health.opened_microphone_name(opened, linux=True) == "Blue Yeti"
    assert audio_health.opened_microphone_name(opened, linux=False) == opened  # Windows and macOS name the device
    assert audio_health.opened_microphone_name("HDA Intel PCH: ALC257", linux=True) == "HDA Intel PCH: ALC257"


@pytest.mark.parametrize(
    ("name", "said"),
    [
        ("Blue Yeti", "Listening on Blue Yeti."),
        ("Microphone (USBAudio1.0)", "Listening on Microphone (USBAudio1.0)."),
        ("default", "Listening on the system default microphone."),
        ("pulse", "Listening on the system default microphone."),
        ("", "Listening on the system default microphone."),
    ],
)
def test_the_sentence_that_says_which_microphone_is_in_use(name, said):
    assert audio_health.listening_on(name) == said


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("server_name", "said"),
    [("Built-in Audio", "Listening on Built-in Audio."), ("", "Listening on the system default microphone.")],
)
async def test_with_the_automatic_microphone_the_voice_bar_names_what_it_listens_on(monkeypatch, server_name, said):
    from pilot.system import voice

    PulseDesk(monkeypatch)
    monkeypatch.setattr(audio_health, "default_microphone_name", lambda: server_name)
    statuses: list[tuple[str, str]] = []

    async def on_status(name, data):
        statuses.append((name, data.get("message", "")))

    listener = voice.ContinuousVoiceListener(wake_words=["hey heliox"], on_status=on_status, config=PilotConfig())
    recorder = listener._recorder
    assert recorder._open_capture(), recorder.last_error
    real_sleep = asyncio.sleep
    ticks = 0

    async def tick(_seconds):
        nonlocal ticks
        ticks += 1
        recorder.frames_received += 10
        if ticks == 2:
            listener._capture_watchdog.report_problem("silent")
        elif ticks == 5:
            listener._running = False
        await real_sleep(0)

    monkeypatch.setattr(voice.asyncio, "sleep", tick)
    listener._running = True
    await listener._watch_capture()
    recorder._close_capture()
    assert statuses == [("microphone_recovered", said)]


def test_a_returned_microphone_that_will_not_open_is_tried_less_and_less_often():
    """It is listed again but another app holds it: sound flows from the other microphone meanwhile, and closing that
    one every second would lose what the person says."""
    clock = Clock()
    dog = CaptureWatchdog(clock)
    dog.opened("USB mic")
    tried_at: list[float] = []
    frames = 0

    def second(available: bool) -> None:
        nonlocal frames
        clock.now += 1.0
        frames += 10
        seen = audio_health.CaptureState(
            frames=frames, error="", zero_seconds=0.0, active=True, default_name="USB mic", auto=False,
            configured_available=available, using_fallback=True,
        )  # fmt: skip
        dog.recovered(seen)
        if dog.check(seen).reason == "device_returned":
            tried_at.append(clock.now)
            dog.reopen_succeeded("USB mic")

    for _ in range(120):
        second(True)
    gaps = [b - a for a, b in zip(tried_at, tried_at[1:], strict=False)]
    assert gaps[:5] == [1.0, 2.0, 5.0, 10.0, 30.0] and set(gaps[5:]) == {30.0}
    second(False)  # unplugged
    before = len(tried_at)
    second(True)  # and plugged in again: tried at once
    assert len(tried_at) == before + 1


def test_settings_offers_the_pulse_sources_by_name_and_keeps_the_portaudio_entries(monkeypatch):
    from pilot.system import voice

    desk = PulseDesk(monkeypatch)
    choices = voice.list_microphone_choices(desk.sounddevice)
    assert [(entry["id"], entry["is_default"]) for entry in choices] == [
        (f"pulse::{USB}", False),
        (f"pulse::{BUILT_IN}", True),
        ("ALSA::pulse", True),
    ]
    desk.sources = []  # Windows, macOS, or no PulseAudio: PortAudio's list alone, as before
    assert [entry["id"] for entry in voice.list_microphone_choices(desk.sounddevice)] == ["ALSA::pulse"]
