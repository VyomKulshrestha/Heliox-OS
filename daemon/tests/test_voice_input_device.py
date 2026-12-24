import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pilot.config import PilotConfig
from pilot.server import PilotServer
from pilot.system.voice import (
    ContinuousVoiceListener,
    _resolve_input_device,
    list_audio_input_devices,
)


class _FakeSoundDevice:
    def __init__(self, devices, *, default_input=-1, usable=()):
        self._devices = devices
        self._usable = set(usable)
        self.default = SimpleNamespace(device=[default_input, 0])

    def query_devices(self, index=None):
        return self._devices if index is None else self._devices[index]

    def check_input_settings(self, *, device, **_kwargs):
        if device not in self._usable:
            raise RuntimeError("unsupported format")

    def query_hostapis(self, index):
        return {"name": {0: "MME", 1: "Windows WASAPI"}.get(index, "Unknown")}


def test_input_device_uses_valid_default_first():
    sounddevice = _FakeSoundDevice(
        [
            {"name": "Default Mic", "max_input_channels": 2},
            {"name": "Microphone Array", "max_input_channels": 4},
        ],
        default_input=0,
        usable={0, 1},
    )

    assert (
        _resolve_input_device(
            sounddevice,
            sample_rate=16000,
            channels=1,
            dtype="int16",
        )
        == 0
    )


def test_input_device_recovers_from_missing_windows_default():
    sounddevice = _FakeSoundDevice(
        [
            {"name": "Stereo Mix", "max_input_channels": 2},
            {"name": "Microphone Array 1", "max_input_channels": 2},
            {"name": "Microphone Array 3", "max_input_channels": 4},
        ],
        default_input=-1,
        usable={0, 2},
    )

    assert (
        _resolve_input_device(
            sounddevice,
            sample_rate=16000,
            channels=1,
            dtype="int16",
        )
        == 2
    )


def test_input_device_honors_stable_hostapi_and_name_selection():
    sounddevice = _FakeSoundDevice(
        [
            {"name": "Headset", "max_input_channels": 1, "hostapi": 0},
            {"name": "Headset", "max_input_channels": 1, "hostapi": 1},
        ],
        default_input=0,
        usable={0, 1},
    )

    assert (
        _resolve_input_device(
            sounddevice,
            sample_rate=16000,
            channels=1,
            dtype="int16",
            preferred_device="Windows WASAPI::Headset",
        )
        == 1
    )


def test_input_device_falls_back_when_saved_selection_disappears():
    sounddevice = _FakeSoundDevice(
        [
            {"name": "Current Default Mic", "max_input_channels": 1, "hostapi": 1},
            {"name": "Stereo Mix", "max_input_channels": 2, "hostapi": 0},
        ],
        default_input=0,
        usable={0, 1},
    )

    assert (
        _resolve_input_device(
            sounddevice,
            sample_rate=16000,
            channels=1,
            dtype="int16",
            preferred_device="Windows WASAPI::Disconnected Headset",
            allow_preferred_fallback=True,
        )
        == 0
    )


def test_input_device_keeps_missing_saved_selection_fail_closed_by_default():
    sounddevice = _FakeSoundDevice(
        [{"name": "Current Default Mic", "max_input_channels": 1, "hostapi": 1}],
        default_input=0,
        usable={0},
    )

    with pytest.raises(RuntimeError, match="no longer available"):
        _resolve_input_device(
            sounddevice,
            sample_rate=16000,
            channels=1,
            dtype="int16",
            preferred_device="Windows WASAPI::Disconnected Headset",
        )


def test_list_audio_input_devices_excludes_incompatible_inputs():
    sounddevice = _FakeSoundDevice(
        [
            {"name": "Legacy Mic", "max_input_channels": 1, "hostapi": 0},
            {"name": "Working Mic", "max_input_channels": 1, "hostapi": 1},
            {"name": "Speakers", "max_input_channels": 0, "hostapi": 1},
        ],
        default_input=1,
        usable={1},
    )

    assert list_audio_input_devices(sounddevice) == [
        {
            "id": "Windows WASAPI::Working Mic",
            "name": "Working Mic",
            "hostapi": "Windows WASAPI",
            "index": 1,
            "is_default": True,
        }
    ]


@pytest.mark.asyncio
async def test_audio_input_device_rpc_acknowledges_a_valid_empty_list(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", object())
    monkeypatch.setattr("pilot.system.voice.list_audio_input_devices", lambda _module: [])
    monkeypatch.setattr("pilot.system.audio_health.pulse_sources", lambda: [])
    server = object.__new__(PilotServer)
    server.config = PilotConfig()

    result = await server._handle_list_audio_input_devices({}, None)

    assert result["status"] == "ok"
    assert result["devices"] == []


@pytest.mark.asyncio
async def test_audio_input_device_rpc_marks_enumeration_failures(monkeypatch):
    def fail(_module):
        raise RuntimeError("device backend unavailable")

    monkeypatch.setitem(sys.modules, "sounddevice", object())
    monkeypatch.setattr("pilot.system.voice.list_audio_input_devices", fail)
    monkeypatch.setattr("pilot.system.audio_health.pulse_sources", lambda: [])
    server = object.__new__(PilotServer)
    server.config = PilotConfig()

    result = await server._handle_list_audio_input_devices({}, None)

    assert result["status"] == "error"
    assert result["devices"] == []
    assert result["message"] == "device backend unavailable"


def test_input_device_reports_when_no_format_is_usable():
    sounddevice = _FakeSoundDevice(
        [{"name": "Microphone", "max_input_channels": 2}],
        default_input=-1,
        usable=set(),
    )

    with pytest.raises(RuntimeError, match="No usable microphone"):
        _resolve_input_device(
            sounddevice,
            sample_rate=16000,
            channels=1,
            dtype="int16",
        )


@pytest.mark.asyncio
async def test_listener_does_not_report_running_when_microphone_open_fails():
    listener = ContinuousVoiceListener(config=PilotConfig())
    listener._recorder.start = MagicMock(return_value=False)
    listener._recorder.last_error = "device unavailable"

    result = await listener.start()

    assert listener.is_running is False
    assert listener._task is None
    assert "device unavailable" in result


@pytest.mark.asyncio
async def test_listener_rejects_phantom_microphone_that_delivers_no_frames():
    listener = ContinuousVoiceListener(config=PilotConfig())
    listener._recorder.start = MagicMock(return_value=True)
    listener._recorder.wait_until_receiving = AsyncMock(return_value=False)
    listener._recorder.stop = MagicMock()
    listener._recorder.input_device_name = "Disconnected WDM input"

    result = await listener.start()

    assert listener.is_running is False
    assert listener._task is None
    assert "delivered no audio" in result
    listener._recorder.stop.assert_called_once_with()


@pytest.mark.asyncio
async def test_server_surfaces_microphone_start_failure(monkeypatch):
    class _FailedListener:
        is_running = False

        def __init__(self, **_kwargs):
            pass

        async def start(self):
            return "Voice listener could not start: no microphone"

    monkeypatch.setattr("pilot.system.voice.ContinuousVoiceListener", _FailedListener)
    server = PilotServer(PilotConfig())

    result = await server._handle_voice_listener_start({}, MagicMock())

    assert result["status"] == "error"
    assert "no microphone" in result["message"]
    assert server._voice_listener is None


@pytest.mark.asyncio
async def test_server_recognition_test_starts_and_stops_temporary_listener(monkeypatch):
    instances = []

    class _DiagnosticListener:
        is_running = False

        def __init__(self, **_kwargs):
            self.stopped = False
            instances.append(self)

        async def start(self):
            self.is_running = True
            return "started"

        async def capture_diagnostic(self, timeout_seconds):
            assert timeout_seconds == 12
            return {"transcript": "open GitHub", "language": "en", "latency_ms": 180}

        async def stop(self):
            self.is_running = False
            self.stopped = True

    monkeypatch.setattr("pilot.system.voice.ContinuousVoiceListener", _DiagnosticListener)
    server = PilotServer(PilotConfig())

    result = await server._handle_voice_recognition_test({}, MagicMock())

    assert result == {
        "status": "ok",
        "transcript": "open GitHub",
        "language": "en",
        "latency_ms": 180,
    }
    assert instances[0].stopped is True


@pytest.mark.asyncio
async def test_server_recognition_test_reuses_active_listener():
    listener = MagicMock()
    listener.is_running = True
    listener.capture_diagnostic = AsyncMock(
        return_value={"transcript": "show system information", "language": "en", "latency_ms": 120}
    )
    server = PilotServer(PilotConfig())
    server._voice_listener = listener

    result = await server._handle_voice_recognition_test({"timeout_seconds": 8}, MagicMock())

    assert result["status"] == "ok"
    listener.capture_diagnostic.assert_awaited_once_with(8.0)
    listener.stop.assert_not_called()


def test_listener_stats_expose_transient_signal_and_transcript_diagnostics():
    listener = ContinuousVoiceListener(config=PilotConfig())
    listener._recorder.frames_received = 42
    listener._recorder.last_frame_rms = 0.012
    listener._recorder.peak_frame_rms = 0.08
    listener._recorder.last_above_threshold_at = 123.5
    listener._recorder.utterances_captured = 2
    listener._recorder.using_fallback_input = True
    listener._recorder.input_device_notice = "Using the current default microphone."
    listener.transcripts_received = 1
    listener.last_transcript = "hey heliocs open github"
    listener.last_transcription_ms = 234.4
    listener.last_command_pipeline_ms = 987.6

    stats = listener.get_stats()

    assert stats["frames_received"] == 42
    assert stats["last_frame_rms"] == 0.012
    assert stats["peak_frame_rms"] == 0.08
    assert stats["last_above_threshold_at"] == 123.5
    assert stats["utterances_captured"] == 2
    assert stats["using_fallback_input"] is True
    assert stats["input_device_notice"] == "Using the current default microphone."
    assert stats["transcripts_received"] == 1
    assert stats["last_transcript"] == "hey heliocs open github"
    assert stats["last_transcription_ms"] == 234
    assert stats["last_command_pipeline_ms"] == 988
