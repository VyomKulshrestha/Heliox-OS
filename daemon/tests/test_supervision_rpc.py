"""Tests for PilotServer's supervision_status/supervision_config_update RPC
handlers -- including the start/stop-on-transition wiring that (unlike
narration/self-healing's simpler config-flip-only handlers) actually starts
or stops the background task and the keyboard/mouse hook."""

from unittest.mock import AsyncMock

import pytest

from pilot.config import PilotConfig
from pilot.server import PilotServer


class _FakeHook:
    def __init__(self):
        self.started = False
        self.stopped_count = 0
        self.start_count = 0

    def start(self) -> None:
        self.started = True
        self.start_count += 1

    def stop(self) -> None:
        self.started = False
        self.stopped_count += 1

    def is_running(self) -> bool:
        return self.started


class _FakeBackground:
    def __init__(self):
        self.started_tasks: list[str] = []
        self.stopped_tasks: list[str] = []

    def start(self, task_id: str) -> bool:
        self.started_tasks.append(task_id)
        return True

    def stop(self, task_id: str) -> bool:
        self.stopped_tasks.append(task_id)
        return True


@pytest.mark.asyncio
async def test_status_reports_config_defaults():
    server = PilotServer(PilotConfig())
    result = await server._handle_supervision_status({}, ws=None)
    assert result["status"] == "ok"
    assert result["enabled"] is False
    assert result["keyboard_mouse_hook_enabled"] is False
    assert result["cognitive_coaching_enabled"] is True
    assert result["risk_pattern_detection_enabled"] is True
    assert result["hook_healthy"] is False


@pytest.mark.asyncio
async def test_status_reports_screen_reading_state():
    server = PilotServer(PilotConfig())
    result = await server._handle_supervision_status({}, ws=None)
    assert result["screen_reading"] == {"available": True, "reason": "", "retry_in_seconds": None}

    class _Engine:
        def screen_reading_status(self):
            return {"available": False, "reason": "no engine", "retry_in_seconds": 120}

    server._supervision = _Engine()
    result = await server._handle_supervision_status({}, ws=None)
    assert result["screen_reading"] == {"available": False, "reason": "no engine", "retry_in_seconds": 120}
    assert result["hook_healthy"] is False


@pytest.mark.asyncio
async def test_status_without_background_or_hook_initialized_is_safe():
    """Mirrors how a freshly-constructed PilotServer (before initialize())
    has neither _background nor _supervision_hook set -- must not raise."""
    server = PilotServer(PilotConfig())
    assert not hasattr(server, "_supervision_hook")
    result = await server._handle_supervision_status({}, ws=None)
    assert result["hook_healthy"] is False


@pytest.mark.asyncio
async def test_config_update_persists_enabled_toggle(monkeypatch):
    config = PilotConfig()
    monkeypatch.setattr(config, "save", lambda: None)
    server = PilotServer(config)

    result = await server._handle_supervision_config_update({"enabled": True}, ws=None)
    assert result["status"] == "ok"
    assert result["enabled"] is True
    assert server.config.supervision.enabled is True


@pytest.mark.asyncio
async def test_config_update_without_background_or_hook_is_safe(monkeypatch):
    """Toggling enabled/keyboard_mouse_hook_enabled before initialize() has
    run (no _background/_supervision_hook yet) must not raise."""
    config = PilotConfig()
    monkeypatch.setattr(config, "save", lambda: None)
    server = PilotServer(config)

    result = await server._handle_supervision_config_update(
        {"enabled": True, "keyboard_mouse_hook_enabled": True}, ws=None
    )
    assert result["status"] == "ok"
    assert result["hook_healthy"] is False


@pytest.mark.asyncio
async def test_config_update_sets_sub_toggles_and_thresholds(monkeypatch):
    config = PilotConfig()
    monkeypatch.setattr(config, "save", lambda: None)
    server = PilotServer(config)

    result = await server._handle_supervision_config_update(
        {
            "cognitive_coaching_enabled": False,
            "risk_pattern_detection_enabled": False,
            "stress_coaching_threshold": 0.5,
            "ocr_snippet_max_chars": 100,
        },
        ws=None,
    )
    assert result["cognitive_coaching_enabled"] is False
    assert result["risk_pattern_detection_enabled"] is False
    assert server.config.supervision.stress_coaching_threshold == 0.5
    assert server.config.supervision.ocr_snippet_max_chars == 100


@pytest.mark.asyncio
async def test_status_reflects_updated_config(monkeypatch):
    config = PilotConfig()
    monkeypatch.setattr(config, "save", lambda: None)
    server = PilotServer(config)

    await server._handle_supervision_config_update({"enabled": True}, ws=None)
    result = await server._handle_supervision_status({}, ws=None)
    assert result["enabled"] is True


@pytest.mark.asyncio
async def test_enabling_starts_background_task(monkeypatch):
    config = PilotConfig()
    monkeypatch.setattr(config, "save", lambda: None)
    server = PilotServer(config)
    server._background = _FakeBackground()

    await server._handle_supervision_config_update({"enabled": True}, ws=None)

    assert server._background.started_tasks == ["user_supervision"]
    assert server._background.stopped_tasks == []


@pytest.mark.asyncio
async def test_disabling_stops_background_task(monkeypatch):
    config = PilotConfig()
    config.supervision.enabled = True
    monkeypatch.setattr(config, "save", lambda: None)
    server = PilotServer(config)
    server._background = _FakeBackground()

    await server._handle_supervision_config_update({"enabled": False}, ws=None)

    assert server._background.stopped_tasks == ["user_supervision"]
    assert server._background.started_tasks == []


@pytest.mark.asyncio
async def test_enabling_hook_while_already_enabled_starts_hook(monkeypatch):
    config = PilotConfig()
    config.supervision.enabled = True
    config.live.app_mode = "except"
    monkeypatch.setattr(config, "save", lambda: None)
    server = PilotServer(config)
    server._background = _FakeBackground()
    server._supervision_hook = _FakeHook()

    result = await server._handle_supervision_config_update({"keyboard_mouse_hook_enabled": True}, ws=None)

    assert server._supervision_hook.started is True
    assert result["hook_healthy"] is True


@pytest.mark.asyncio
async def test_disabling_hook_stops_hook(monkeypatch):
    config = PilotConfig()
    config.supervision.enabled = True
    config.supervision.keyboard_mouse_hook_enabled = True
    monkeypatch.setattr(config, "save", lambda: None)
    server = PilotServer(config)
    server._background = _FakeBackground()
    server._supervision_hook = _FakeHook()
    server._supervision_hook.started = True

    result = await server._handle_supervision_config_update({"keyboard_mouse_hook_enabled": False}, ws=None)

    assert server._supervision_hook.started is False
    assert result["hook_healthy"] is False


@pytest.mark.asyncio
async def test_disabling_overall_enabled_also_stops_hook(monkeypatch):
    config = PilotConfig()
    config.supervision.enabled = True
    config.supervision.keyboard_mouse_hook_enabled = True
    monkeypatch.setattr(config, "save", lambda: None)
    server = PilotServer(config)
    server._background = _FakeBackground()
    server._supervision_hook = _FakeHook()
    server._supervision_hook.started = True

    await server._handle_supervision_config_update({"enabled": False}, ws=None)

    assert server._supervision_hook.started is False
    assert server._background.stopped_tasks == ["user_supervision"]


@pytest.mark.asyncio
async def test_already_enabled_transition_does_not_restart_hook(monkeypatch):
    """Flipping an unrelated field while enabled/hook stay both True must
    not re-issue start()."""
    config = PilotConfig()
    config.supervision.enabled = True
    config.supervision.keyboard_mouse_hook_enabled = True
    monkeypatch.setattr(config, "save", lambda: None)
    server = PilotServer(config)
    server._background = _FakeBackground()
    server._supervision_hook = _FakeHook()
    server._supervision_hook.started = True

    await server._handle_supervision_config_update({"ocr_snippet_max_chars": 50}, ws=None)

    assert server._supervision_hook.start_count == 0
    assert server._background.started_tasks == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"enabled": "false"}, "enabled must be a boolean"),
        ({"stress_coaching_threshold": 1.1}, "stress_coaching_threshold must be at most 1"),
        ({"tick_interval_seconds": float("nan")}, "tick_interval_seconds must be finite"),
        ({"ocr_snippet_max_chars": False}, "ocr_snippet_max_chars must be an integer"),
    ],
)
async def test_config_update_rejects_coercive_values_atomically(monkeypatch, params, message):
    config = PilotConfig()
    monkeypatch.setattr(config, "save", lambda: pytest.fail("invalid config was saved"))
    server = PilotServer(config)

    result = await server._handle_supervision_config_update(
        {"cognitive_coaching_enabled": False, **params},
        ws=None,
    )

    assert result == {"status": "error", "message": message}
    assert config.supervision.cognitive_coaching_enabled is True
    assert config.supervision.enabled is False


@pytest.fixture(autouse=True)
def _the_person_approves_setting_changes(monkeypatch):
    """These tests are about the supervision handler's work; asking before it watches is test_guard_changes.py's."""
    from pilot.server import PilotServer

    async def approved(self, ws, found):
        return None

    monkeypatch.setattr(PilotServer, "_approve_widenings", approved)


def _with_hook(mode: str, monkeypatch, tmp_path) -> PilotServer:
    import pilot.server as server_module

    monkeypatch.setattr(server_module, "DATA_DIR", tmp_path)
    config = PilotConfig()
    config.supervision.enabled = config.supervision.keyboard_mouse_hook_enabled = True
    config.live.app_mode = mode
    monkeypatch.setattr(config, "save", lambda: None)
    server = PilotServer(config)
    server._background = _FakeBackground()
    server._supervision_hook = _FakeHook()
    server._wait_for_confirmation = AsyncMock(return_value=(True, {0}, {0}))
    server._task_receipts = None
    return server


async def _choose(server, mode):
    return await server._handle_update_config({"section": "live", "values": {"app_mode": mode}}, None)


@pytest.mark.parametrize("mode", ["", "none"])
async def test_the_hook_is_not_installed_until_a_choice_lets_heliox_read(monkeypatch, tmp_path, mode):
    server = _with_hook(mode, monkeypatch, tmp_path)
    hook = server._supervision_hook
    server._keep_supervision_hook()  # as at start, and on each tick
    assert not hook.start_count
    status = await server._handle_supervision_status({}, None)
    assert status["hook_waits_for_choice"] is True and status["hook_healthy"] is False
    result = await server._handle_supervision_config_update({"keyboard_mouse_hook_enabled": True}, None)
    assert result["hook_waits_for_choice"] is True and not hook.start_count

    assert (await _choose(server, "except"))["status"] == "ok" and hook.started
    assert (await server._handle_supervision_status({}, None))["hook_waits_for_choice"] is False
    assert (await _choose(server, "none"))["status"] == "ok" and not hook.started


async def test_a_choice_alone_does_not_install_the_hook_and_a_stopping_heliox_never_does(monkeypatch, tmp_path):
    server = _with_hook("", monkeypatch, tmp_path)
    server.config.supervision.keyboard_mouse_hook_enabled = False
    await _choose(server, "except")
    assert not server._supervision_hook.start_count
    server.config.supervision.keyboard_mouse_hook_enabled = True
    server._supervision_ends = True
    server._keep_supervision_hook()
    assert not server._supervision_hook.start_count


async def test_every_tick_follows_a_choice_changed_in_the_settings_file():
    from pilot.agents.user_supervision import UserSupervisionEngine

    config = PilotConfig()
    kept = []
    engine = UserSupervisionEngine(config, None, None, None, keep_hook=lambda: kept.append(1))
    await engine.tick()  # also when supervision was turned off there
    assert kept == [1]
