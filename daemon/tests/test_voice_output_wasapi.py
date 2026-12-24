"""Windows output through WASAPI in shared mode, with MME as the way back (voice._OutputLine, OUTPUT_INTERFACES).

A stand-in sound library with one entry per device and sound interface. Nothing is played and no clock is waited on:
the test hands each stream its blocks, or a stream started with ``plays`` runs them from its own thread until the
piece ends."""

from __future__ import annotations

import logging
import sys
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from pilot.config import PilotConfig
from pilot.system import local_tts_worker, speech_trace, voice
from pilot.system.platform_detect import Platform

RATE = 24000
BLOCK = 240
SPEAKERS = "Speakers (Example Audio Device)"
HEADSET = "Headphones (Example Headset Pro)"
MME, WASAPI = 0, 1
LATENCY = {MME: 0.09, WASAPI: 0.025}


class SoundLibrary:
    """sounddevice as the line uses it. Every device appears under both interfaces, MME's name cut at 31 characters."""

    def __init__(self, *names: str) -> None:
        self.names = list(names)
        self.default = names[0]
        self.appearing: list[str] = []  # seen only after the device list is read again
        self.refreshes = 0
        self.opened: list[Stream] = []
        self.fails_on_open: set[int] = set()  # interfaces
        self.fails_on_start: set[int] = set()
        self.stops_after: dict[int, int] = {}  # interface: blocks, then the stream is no longer active
        self.goes_quiet_after: dict[int, int] = {}  # interface: blocks, then no more are asked for
        self.mix_rate = 48000
        library = self

        class OutputStream(Stream):
            def __init__(self, **options):
                super().__init__(library, **options)

        class WasapiSettings:
            def __init__(self, exclusive=False, auto_convert=False):
                self.exclusive, self.auto_convert = exclusive, auto_convert

        self.OutputStream = OutputStream
        self.WasapiSettings = WasapiSettings

    def query_hostapis(self):
        return [
            {"name": "MME", "default_output_device": 0},
            {"name": "Windows WASAPI", "default_output_device": len(self.names) + self.names.index(self.default)},
        ]

    def query_devices(self):
        count = len(self.names)
        found = [
            {"index": i, "name": n[:31], "hostapi": MME, "max_output_channels": 2} for i, n in enumerate(self.names)
        ]
        found += [
            {"index": count + i, "name": n, "hostapi": WASAPI, "max_output_channels": 2}
            for i, n in enumerate(self.names)
        ]
        return [*found, {"index": 2 * count, "name": self.default, "hostapi": WASAPI, "max_output_channels": 0}]

    def _terminate(self):
        pass

    def _initialize(self):
        self.refreshes += 1
        self.names += self.appearing
        self.appearing = []


class Stream:
    def __init__(self, library, *, samplerate, channels, dtype, callback, latency, device=None, extra_settings=None):
        self.library = library
        self.api = MME if device is None else library.query_devices()[device]["hostapi"]
        self.name = "" if device is None else library.query_devices()[device]["name"]
        self.samplerate, self.channels, self.callback = samplerate, channels, callback
        self.settings = extra_settings
        self.latency = LATENCY[self.api]
        self.active = False
        self.closed = threading.Event()
        self.heard: list[np.ndarray] = []
        if self.api in library.fails_on_open:
            raise RuntimeError("Unanticipated host error")
        if self.api == WASAPI and samplerate != library.mix_rate and not getattr(extra_settings, "auto_convert", False):
            raise RuntimeError("Invalid sample rate")
        library.opened.append(self)

    def start(self):
        if self.api in self.library.fails_on_start:
            raise RuntimeError("the device is in use")
        self.active = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        """Blocks for the piece on the line, one after another, until it ends or this device fails."""
        played = 0
        while not self.closed.wait(0.0005):
            if played >= self.library.stops_after.get(self.api, sys.maxsize):
                self.active = False
                return
            if played >= self.library.goes_quiet_after.get(self.api, sys.maxsize):
                return
            if voice._output_line.current is None:
                continue
            out = np.zeros((BLOCK, self.channels), dtype=np.float32)
            # The first block of a WASAPI stream is asked for before the device runs, with a time of 0.
            delay = LATENCY[MME] if self.api == MME else 0.0
            self.callback(out, BLOCK, SimpleNamespace(currentTime=5.0, outputBufferDacTime=5.0 + delay), None)
            self.heard.append(out[:, 0].copy())
            played += 1

    def abort(self):
        self.active = False
        self.closed.set()

    close = abort

    def sound(self) -> np.ndarray:
        return np.concatenate(self.heard) if self.heard else np.zeros(0, dtype=np.float32)


class SilentStream:
    """A stream on MME that asks for nothing."""

    latency = LATENCY[MME]
    active = True

    def __init__(self, **options):
        assert "device" not in options

    def start(self):
        pass

    abort = close = start


@pytest.fixture
def windows(monkeypatch):
    library = SoundLibrary(SPEAKERS, HEADSET)
    monkeypatch.setitem(sys.modules, "sounddevice", library)
    monkeypatch.setattr("pilot.system.audio_health.default_speaker_name", lambda: library.default)
    monkeypatch.setattr(voice, "CURRENT_PLATFORM", Platform.WINDOWS)
    monkeypatch.setattr(voice, "_output_line", voice._OutputLine())
    monkeypatch.setattr(voice, "_portaudio_inputs_open", 0)
    monkeypatch.setattr(voice, "_keep_com_ready", lambda: None)
    monkeypatch.setattr(voice, "DEFAULT_OUTPUT_CHECK_SECONDS", -1.0)  # the default is read before every sentence
    monkeypatch.setattr(voice, "OUTPUT_WATCH_STEP_SECONDS", 0.002)
    config = PilotConfig()
    monkeypatch.setattr(voice, "_daemon_config", config)
    library.voice_settings = config.voice
    yield library
    voice._output_line.close()


def ramp(samples: int) -> np.ndarray:
    """A sentence whose every sample says where it belongs."""
    return np.arange(1, samples + 1, dtype=np.float32) / (2 * samples)


def places(sound: np.ndarray, samples: int) -> list[int]:
    """Which samples of ramp() were heard, in order (silence left out)."""
    return [round(float(value) * 2 * samples) - 1 for value in sound if value > 0]


# ── which interface ──


def test_automatic_opens_the_default_output_through_wasapi_in_shared_mode_with_conversion(windows):
    line = voice._output_line
    stream = line.ensure(RATE, 1)
    assert stream.api == WASAPI and stream.name == SPEAKERS
    assert stream.settings.exclusive is False and stream.settings.auto_convert is True
    assert (stream.samplerate, stream.channels) == (RATE, 1)  # the device runs at 48000 Hz in stereo
    assert line.interface == "wasapi" and line.device_name == SPEAKERS
    assert line.ensure(RATE, 1) is stream and len(windows.opened) == 1


@pytest.mark.parametrize("platform", [Platform.MACOS, Platform.LINUX])
def test_macos_and_linux_never_ask_for_wasapi(windows, monkeypatch, platform):
    monkeypatch.setattr(voice, "CURRENT_PLATFORM", platform)
    windows.voice_settings.output_interface = "wasapi"
    monkeypatch.setattr(voice, "_wasapi_output_index", lambda *_a: pytest.fail("asked for WASAPI"))
    assert voice._output_line.ensure(RATE, 1) is windows.opened[0]
    assert voice._output_line.interface == "" and voice._output_line._plan is None


def test_classic_keeps_mme_and_a_choice_takes_effect_at_the_next_sentence(windows):
    windows.voice_settings.output_interface = "classic"
    line = voice._output_line
    assert line.ensure(RATE, 1).api == MME
    windows.voice_settings.output_interface = "wasapi"
    assert line.ensure(RATE, 1).api == WASAPI
    line.current = object()  # a sentence is playing
    windows.voice_settings.output_interface = "classic"
    assert line.ensure(RATE, 1).api == WASAPI  # never moved under it
    line.current = None
    assert line.ensure(RATE, 1).api == MME


def test_without_the_default_outputs_name_automatic_keeps_mme_and_wasapi_uses_its_own_default(windows, monkeypatch):
    monkeypatch.setattr("pilot.system.audio_health.default_speaker_name", lambda: "")
    line = voice._output_line
    assert line.ensure(RATE, 1).api == MME
    windows.voice_settings.output_interface = "wasapi"
    assert line.ensure(RATE, 1).name == SPEAKERS


def test_a_sounddevice_without_the_conversion_falls_back_when_the_rates_differ(windows):
    del windows.WasapiSettings
    assert voice._output_line.ensure(RATE, 1).api == MME
    windows.mix_rate = RATE
    voice.output_interface_chosen()
    assert voice._output_line.ensure(RATE, 1).api == WASAPI


def test_com_is_ready_before_the_device_is_opened(windows, monkeypatch):
    """On a real computer a WASAPI stream opened on a thread without COM did not start (24 December)."""
    order = []
    monkeypatch.setattr(voice, "_keep_com_ready", lambda: order.append(len(windows.opened)))
    voice._output_line.ensure(RATE, 1)
    assert order == [0] and len(windows.opened) == 1


# ── which device ──


def test_the_chosen_output_is_found_by_its_full_name_and_followed(windows):
    line = voice._output_line
    line.ensure(RATE, 1)
    windows.default = HEADSET
    assert line.ensure(RATE, 1).name == HEADSET  # as MME's Sound Mapper would have followed it
    assert line.device_name == HEADSET


def test_an_output_that_appeared_later_is_found_after_the_list_is_read_again(windows):
    late = "Speakers (Example Dock)"
    windows.appearing = [late]
    line = voice._output_line
    windows.query_hostapis = lambda: [{"name": "MME"}, {"name": "Windows WASAPI", "default_output_device": -1}]
    windows.default = late
    assert line.ensure(RATE, 1).name == late and windows.refreshes == 1


def test_a_new_output_never_closes_a_microphone_open_through_portaudio(windows, monkeypatch):
    """Reading the device list again would close that microphone: MME speaks, and follows the default by itself."""
    monkeypatch.setattr(voice, "_portaudio_inputs_open", 1)
    windows.appearing = ["Speakers (Example Dock)"]
    windows.default = "Speakers (Example Dock)"
    windows.query_hostapis = lambda: [{"name": "MME"}, {"name": "Windows WASAPI", "default_output_device": -1}]
    line = voice._output_line
    windows.query_devices = lambda: []  # the list as PortAudio read it, without the new output
    windows.OutputStream = SilentStream
    assert line.ensure(RATE, 1) is not None and line.interface == "" and windows.refreshes == 0


def test_two_outputs_of_one_name_use_wasapis_own_default_and_never_a_guess(windows):
    windows.names = [SPEAKERS, SPEAKERS]
    assert voice._wasapi_output_index(windows, SPEAKERS) == 2
    windows.query_hostapis = lambda: [{"name": "MME"}, {"name": "Windows WASAPI", "default_output_device": 9}]
    assert voice._wasapi_output_index(windows, SPEAKERS) is None


# ── fallback ──


@pytest.mark.parametrize("where", ["fails_on_open", "fails_on_start"])
def test_a_device_that_fails_to_open_speaks_the_whole_sentence_through_mme_and_is_remembered(windows, caplog, where):
    setattr(windows, where, {WASAPI})
    audio = ramp(2400)
    with caplog.at_level(logging.WARNING, logger="pilot.system.voice"):
        voice._Playback(audio, RATE).play()
        voice._Playback(audio, RATE).play()
    spoken = [stream for stream in windows.opened if stream.api == MME]
    assert len(spoken) == 1 and places(spoken[0].sound(), 2400) == [*range(2400), *range(2400)]
    lines = [record.getMessage() for record in caplog.records if "WASAPI" in record.getMessage()]
    assert len(lines) == 1 and SPEAKERS in lines[0] and "until Heliox restarts" in lines[0]


def test_the_failure_is_remembered_for_that_output_only_and_a_new_choice_tries_again(windows):
    windows.fails_on_open = {WASAPI}
    line = voice._output_line
    assert line.ensure(RATE, 1).api == MME
    windows.fails_on_open = set()
    assert line.ensure(RATE, 1).api == MME
    windows.default = HEADSET
    assert line.ensure(RATE, 1).api == WASAPI
    windows.default = SPEAKERS
    assert line.ensure(RATE, 1).api == MME
    voice.output_interface_chosen()
    assert line.ensure(RATE, 1).api == WASAPI


@pytest.mark.parametrize("how", ["stops_after", "goes_quiet_after"])
@pytest.mark.parametrize("blocks", [0, 1, 10])
def test_a_stream_that_fails_while_speaking_goes_on_through_mme_and_loses_nothing(windows, monkeypatch, how, blocks):
    monkeypatch.setattr(voice, "OUTPUT_START_LOOKS", 12)
    setattr(windows, how, {WASAPI: blocks})
    samples = 24 * BLOCK
    voice._Playback(ramp(samples), RATE).play()
    first, second = windows.opened
    assert (first.api, second.api) == (WASAPI, MME)
    given = places(first.sound(), samples)
    rest = places(second.sound(), samples)
    held = round(LATENCY[WASAPI] * RATE)  # what the device had been given and may not have played
    assert given == list(range(blocks * BLOCK))
    assert rest == list(range(max(0, blocks * BLOCK - held), samples))


def test_an_output_removed_mid_sentence_finishes_on_mme_and_the_next_sentence_uses_the_new_default(windows):
    windows.stops_after = {WASAPI: 4}
    voice._Playback(ramp(4800), RATE).play()
    windows.stops_after = {}
    windows.default = HEADSET
    voice._Playback(ramp(480), RATE).play()
    assert [(s.api, s.name) for s in windows.opened] == [(WASAPI, SPEAKERS), (MME, ""), (WASAPI, HEADSET)]


def test_a_stream_that_stopped_between_sentences_is_opened_again_before_the_next(windows):
    line = voice._output_line
    line.ensure(RATE, 1).active = False
    assert line.ensure(RATE, 1) is windows.opened[1] and windows.opened[1].api == WASAPI


def test_a_cut_while_the_device_fails_says_nothing_more(windows):
    line = voice._output_line
    playback = voice._Playback(ramp(4800), RATE)
    playback.stream = line.ensure(RATE, 1)
    playback.cut()
    voice._go_on_through_classic(playback, "the device stopped")
    assert len(windows.opened) == 1 and line.stream is None


class Chunks:
    """A streamed piece (local_tts_worker.StreamedPiece) whose chunks have all arrived."""

    rate = RATE

    def __init__(self, chunks):
        self.chunks = chunks

    def take(self, taken, _wait):
        return self.chunks[taken : taken + 1], taken + 1 >= len(self.chunks)


@pytest.mark.parametrize("blocks", [0, 1, 17])
def test_a_streamed_sentence_goes_on_from_the_sample_not_yet_heard(windows, monkeypatch, blocks):
    monkeypatch.setattr(voice, "OUTPUT_START_LOOKS", 12)
    windows.stops_after = {WASAPI: blocks}
    samples = 24 * BLOCK
    voice._StreamedPlayback(Chunks(np.array_split(ramp(samples), 7))).play()
    held = round(LATENCY[WASAPI] * RATE)
    assert places(windows.opened[0].sound(), samples) == list(range(blocks * BLOCK))
    assert places(windows.opened[1].sound(), samples) == list(range(max(0, blocks * BLOCK - held), samples))


def test_going_back_across_chunks_lands_on_the_right_sample():
    piece = voice._StreamedPlayback(Chunks([]))
    piece.sample_rate = 10
    for chunk in np.array_split(np.arange(30, dtype=np.float32), 3):
        piece._append(chunk[:, None])
    piece._next, piece._offset, piece.position = 3, 0, 30
    piece.rewind(1.2)
    out = np.zeros((12, 1), dtype=np.float32)
    piece.callback(out, 12, None, None)
    assert out[:, 0].tolist() == list(range(18, 30))


# ── the reported latency reaches what depends on it ──


@pytest.mark.parametrize(("choice", "latency"), [("auto", 0.025), ("classic", 0.09)])
def test_the_first_sound_is_stamped_when_it_is_expected_at_the_speaker(windows, monkeypatch, choice, latency):
    windows.voice_settings.output_interface = choice
    seen = {}
    monkeypatch.setattr(speech_trace, "sink", lambda event, data: seen.update({event: data}))
    voice._Playback(ramp(480), RATE).play()
    first = seen["first sample"]
    assert first["heard_at"] - first["first_block_at"] == pytest.approx(latency)
    assert seen["output line open"]["interface"] == ("wasapi" if choice == "auto" else "default")
    assert seen["output line open"]["latency_s"] == latency


@pytest.mark.parametrize(("choice", "latency"), [("auto", 0.025), ("classic", 0.09)])
def test_the_mouth_is_told_the_open_lines_latency(windows, choice, latency):
    windows.voice_settings.output_interface = choice
    told = []
    for _ in range(2):  # a line that has just opened, then a running one
        playback = voice._Playback(ramp(2400), RATE)
        heard = threading.Event()
        playback.on_handed = lambda lead, heard=heard: (told.append(lead), heard.set())
        playback.play()
        assert heard.wait(10)
    assert told == pytest.approx([latency, latency])


def test_what_was_heard_of_a_cut_sentence_uses_the_open_lines_latency():
    def heard(latency):
        playing = SimpleNamespace(audio=np.zeros(10 * RATE), sample_rate=RATE, position=5 * RATE)
        if latency is not None:
            playing.output_latency = latency
        return local_tts_worker.SpeechProgress("", ["word " * 100], playing=playing)

    assert heard(None).margin() == local_tts_worker.HEARD_MARGIN_SECONDS  # no line: as before
    assert heard(0.09).margin() == pytest.approx(0.65)
    assert heard(0.025).margin() == pytest.approx(0.585)
    assert heard(0.2).heard_words() < heard(0.025).heard_words()


def test_a_cut_voice_is_heard_until_the_device_has_played_what_it_held(windows, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(voice, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=lambda _s: None))
    line = voice._output_line
    playback = voice._Playback(ramp(4800), RATE)
    playback.stream = line.ensure(RATE, 1)
    playback.cut()
    left = voice.FADE_SECONDS + LATENCY[WASAPI]
    assert line.still_heard_for() == pytest.approx(left)

    listener = voice.ContinuousVoiceListener.__new__(voice.ContinuousVoiceListener)
    listener._wake_free_suppression_depth = 1
    listener.resume_wake_free_commands()
    assert listener._heliox_quiet_since == pytest.approx(100.0 + left)
    now[0] += 1.0
    assert line.still_heard_for() == 0.0


@pytest.mark.asyncio
async def test_the_next_piece_counts_the_end_of_a_cut_one_from_its_last_sound(windows, monkeypatch):
    monkeypatch.setattr(voice._output_line, "still_heard_for", lambda: 0.033)
    listener = SimpleNamespace(_recorder=SimpleNamespace(), barge_echo=None)
    watcher = voice.BargeInWatcher(listener, echo_free=False, clock=lambda: 50.0)
    assert await watcher.wait_for_speech_start(timeout=0.0) is False
    assert listener.barge_echo[0] == pytest.approx(50.033)
    following = voice.BargeInWatcher(listener, echo_free=False, clock=lambda: 50.01)  # starts before that sound ends
    assert following.last_piece_ended == pytest.approx(50.033)


# ── the setting ──


@pytest.mark.asyncio
async def test_the_setting_is_checked_saved_and_starts_with_a_clean_slate(windows, monkeypatch):
    from pilot.server import PilotServer

    server = PilotServer(PilotConfig())
    monkeypatch.setattr(server.config, "save", lambda: None)
    assert server.config.voice.output_interface == "auto"
    refused = await server._handle_update_config({"section": "voice", "values": {"output_interface": "asio"}}, None)
    assert refused["status"] == "error" and "auto, wasapi or classic" in refused["message"]
    voice._output_line._wasapi_failed.add(SPEAKERS)
    taken = await server._handle_update_config({"section": "voice", "values": {"output_interface": "wasapi"}}, None)
    assert taken["status"] != "error" and server.config.voice.output_interface == "wasapi"
    assert not voice._output_line._wasapi_failed
