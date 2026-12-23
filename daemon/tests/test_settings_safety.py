"""Settings changes are saved safely, never destroy the person's files, and announce themselves."""

from __future__ import annotations

import json
import os
import tomllib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import pilot.config as config_module
from pilot.agents.autonomous import AutonomousJob, JobStatus
from pilot.config import ConfigWriteBlocked, PilotConfig
from pilot.server import CONFIG_MUTATING_RPC_METHODS, SETTINGS_RPC_METHODS, JsonRpcRequest, PilotServer


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_module, "CONFIG_FILE", tmp_path / "config.toml")
    monkeypatch.setattr(config_module, "RESTRICTIONS_FILE", tmp_path / "restrictions.toml")
    return tmp_path


def test_an_unreadable_config_file_is_kept_and_never_overwritten(config_dir):
    broken = '[voice]\ntts_engine = "kokoro"\n[mystery_section]\nx = 1\n'
    (config_dir / "config.toml").write_text(broken, encoding="utf-8")

    config = PilotConfig.load()

    assert config.load_errors and "config.toml could not be read" in config.load_errors[0]
    assert list(config_dir.glob("config.toml.unreadable-*"))[0].read_text(encoding="utf-8") == broken
    with pytest.raises(ConfigWriteBlocked):
        config.save()
    assert (config_dir / "config.toml").read_text(encoding="utf-8") == broken

    config.clear_load_errors()  # what Reset to defaults does
    config.save()
    assert tomllib.loads((config_dir / "config.toml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ["config.toml", "restrictions.toml"])
def test_a_file_that_stays_broken_is_copied_once(config_dir, name):
    PilotConfig().save()
    path = config_dir / name
    config = PilotConfig.load()
    path.write_text("[[[ first", encoding="utf-8")
    for _ in range(4):  # each attempted change reads the files again
        assert config.reload_if_edited() is False
        with pytest.raises(ConfigWriteBlocked):
            config.save()
        PilotConfig.load()
    [copy] = config_dir.glob("*.unreadable-*")
    assert copy.read_text(encoding="utf-8") == "[[[ first"
    assert str(copy) in config.load_errors[0]
    path.write_text("[[[ second", encoding="utf-8")
    config.reload_if_edited()
    path.write_text("[[[ first", encoding="utf-8")  # broken the first way again
    config.reload_if_edited()
    assert len(list(config_dir.glob("*.unreadable-*"))) == 2 and str(copy) in config.load_errors[0]


def test_at_most_five_copies_are_kept_the_first_and_the_newest(config_dir, monkeypatch):
    clock = iter(range(100))
    stamps = SimpleNamespace(strftime=lambda _form: f"20261224-0000{next(clock) // 2:02d}")
    monkeypatch.setattr(config_module, "time", stamps)
    path = config_dir / "config.toml"
    (config_dir / "restrictions.toml.unreadable-20250101-000000").write_text("another file's", encoding="utf-8")
    for stamp in ("20250101-000000", "20250102-000000"):  # an earlier version made one for each attempt
        (config_dir / f"config.toml.unreadable-{stamp}").write_text("[[[ old", encoding="utf-8")
    for number in range(8):  # two of them in each second
        path.write_text(f"[[[ {number}", encoding="utf-8")
        PilotConfig.load()
    copies = sorted(config_dir.glob("config.toml.unreadable-*"))
    assert [copy.read_text(encoding="utf-8") for copy in copies] == ["[[[ old", "[[[ 4", "[[[ 5", "[[[ 6", "[[[ 7"]
    assert copies[0].name.endswith("20250101-000000")
    assert len(copies) == config_module.MAX_UNREADABLE_COPIES
    assert len(list(config_dir.glob("restrictions.toml.unreadable-*"))) == 1


def test_hand_edits_made_while_running_are_picked_up_and_overrides_survive(config_dir):
    config = PilotConfig()
    config.save()
    loaded = PilotConfig.load()
    loaded.set_runtime_override("security", "dry_run", True)
    text = (config_dir / "config.toml").read_text(encoding="utf-8")
    (config_dir / "config.toml").write_text(
        text.replace("rate_limit_rpm = 60", "rate_limit_rpm = 42"), encoding="utf-8"
    )

    assert loaded.reload_if_edited() is True
    assert loaded.model.rate_limit_rpm == 42
    assert loaded.security.dry_run is True  # this run's --dry-run stays on
    assert loaded.reload_if_edited() is False


@pytest.mark.parametrize("broken_at", ["start", "while running"])
@pytest.mark.parametrize("name", ["config.toml", "restrictions.toml"])
def test_a_file_repaired_while_heliox_runs_is_adopted_and_can_be_saved_again(config_dir, broken_at, name):
    PilotConfig().save()
    path = config_dir / name
    good = path.read_text(encoding="utf-8") if path.exists() else ""
    if broken_at == "start":
        path.write_text(good + "\n[[[", encoding="utf-8")
    loaded = PilotConfig.load()
    if broken_at == "while running":
        path.write_text(good + "\n[[[", encoding="utf-8")
        assert loaded.reload_if_edited() is False
    for _ in range(2):  # still broken
        assert loaded.reload_if_edited() is False and loaded.load_errors
        with pytest.raises(ConfigWriteBlocked, match="Fix the file, or use Reset to defaults"):
            loaded.save()

    path.write_text(good + "\n# repaired\n", encoding="utf-8")
    assert loaded.reload_if_edited() is True and loaded.load_errors == []
    loaded.model.rate_limit_rpm = 41
    loaded.save()
    assert PilotConfig.load().model.rate_limit_rpm == 41


def test_putting_the_file_back_as_it_was_ends_the_block_too(config_dir):
    PilotConfig().save()
    path = config_dir / "config.toml"
    loaded, good, stamp = PilotConfig.load(), path.read_bytes(), path.stat()
    path.write_text("[[[", encoding="utf-8")
    loaded.reload_if_edited()
    assert loaded.load_errors
    path.write_bytes(good)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))  # a copy put back keeps its time
    loaded.reload_if_edited()
    assert loaded.load_errors == []


def test_runtime_overrides_are_never_saved_as_settings(config_dir):
    config = PilotConfig()
    config.set_runtime_override("security", "dry_run", True)
    config.set_runtime_override("model", "ollama_model", "fallback:latest")

    config.save()

    saved = tomllib.loads((config_dir / "config.toml").read_text(encoding="utf-8"))
    assert saved["security"]["dry_run"] is False
    assert saved["model"]["ollama_model"] == PilotConfig().model.ollama_model
    assert config.security.dry_run is True


def test_configs_built_in_memory_never_read_the_real_files(config_dir):
    (config_dir / "config.toml").write_text("first_run_complete = true\n", encoding="utf-8")

    assert PilotConfig().reload_if_edited() is False


def _server() -> PilotServer:
    config = PilotConfig()
    config.save = MagicMock()
    return PilotServer(config)


@pytest.mark.parametrize(
    ("section", "values", "message"),
    [
        ("server", {"auth_token": ""}, "only be changed in config.toml"),
        ("narration", {"enabled": True}, "narration_config_update"),
        ("self_healing", {"auto_execute_max_tier": 4}, "self_healing_config_update"),
        ("gateway", {"source_profiles": {}}, "gateway_policy_update"),
        ("model", {"budget_monthly_limit_usd": float("nan")}, "finite number"),
        ("model", {"gpu_memory_limit_mb": -5}, "cannot be negative"),
        ("calendar", {"caldav_password_provider": "heliox_mesh"}, "caldav vault entry"),
        ("restrictions", {"sandbox_allowed_commands": ["rm"]}, "cannot be changed from Settings"),
        ("restrictions", {"protected_folders": ["", "C:/Data"]}, "non-empty text"),
    ],
)
async def test_update_config_refuses_unsafe_or_dedicated_changes(section, values, message):
    server = _server()

    result = await server._handle_update_config({"section": section, "values": values}, MagicMock())

    assert result["status"] == "error" and message in result["message"]
    server.config.save.assert_not_called()


async def test_restrictions_can_be_edited_from_settings(config_dir):
    server = PilotServer(PilotConfig())

    result = await server._handle_update_config(
        {"section": "restrictions", "values": {"protected_folders": ["C:/Finance", "C:/Finance", " D:/Photos "]}},
        MagicMock(),
    )

    assert result == {"status": "ok", "values": {"protected_folders": ["C:/Finance", "D:/Photos"]}}
    saved = tomllib.loads((config_dir / "restrictions.toml").read_text(encoding="utf-8"))
    assert saved["protected_folders"] == ["C:/Finance", "D:/Photos"]


async def test_a_change_that_cannot_be_saved_is_not_left_active():
    server = _server()
    server.config.save.side_effect = OSError("disk full")
    before = server.config.narration.follow_up_enabled

    result = await server._handle_narration_config_update({"follow_up_enabled": not before}, MagicMock())

    assert result["status"] == "error" and "disk full" in result["message"]
    assert server.config.narration.follow_up_enabled == before


async def test_supervision_does_not_start_the_input_hook_when_saving_fails():
    server = _server()
    server.config.save.side_effect = OSError("locked")
    server._supervision_hook = SimpleNamespace(start=MagicMock(), stop=MagicMock(), is_running=lambda: False)

    result = await server._handle_supervision_config_update(
        {"enabled": True, "keyboard_mouse_hook_enabled": True}, MagicMock()
    )

    assert result["status"] == "error"
    server._supervision_hook.start.assert_not_called()
    assert server.config.supervision.enabled is False


async def test_reset_refuses_while_a_background_job_runs():
    server = _server()
    job = AutonomousJob(job_id="j1", goal="g", status=JobStatus.RUNNING)
    server._autonomous = SimpleNamespace(_active_tasks={"j1": object()}, get_job=lambda job_id: job)

    result = await server._handle_reset_config({}, MagicMock())

    assert result["status"] == "error" and "Stop the running tasks" in result["message"]
    server.config.save.assert_not_called()


async def test_reset_keeps_the_auth_token_restrictions_and_finished_setup(monkeypatch):
    server = _server()
    server.config.server.auth_token = "secret-token"
    server.config.restrictions.protected_folders = ["C:/Finance"]
    server.config.first_run_complete = True
    server.config.security.dry_run = True
    server._vault = SimpleNamespace(available=True)
    monkeypatch.setattr("pilot.air_handoff.AirHandoffManager", lambda vault, **kwargs: SimpleNamespace())
    monkeypatch.setattr("pilot.air_handoff.AirHandoffServer", lambda manager, **kwargs: SimpleNamespace(running=False))

    result = await server._handle_reset_config({}, MagicMock())

    assert result["status"] == "ok"
    assert server.config.server.auth_token == "secret-token"
    assert server.config.restrictions.protected_folders == ["C:/Finance"]
    assert server.config.first_run_complete is True
    assert server.config.security.dry_run is False


@pytest.mark.parametrize("name", ["heliox_mesh", "ssh:prod:private-key", "air_handoff:phone"])
async def test_api_key_rpcs_cannot_touch_vault_entries_owned_by_other_features(name):
    server = _server()
    server._vault = SimpleNamespace(store_key=AsyncMock(), delete_key=AsyncMock())

    stored = await server._handle_store_api_key({"provider": name, "api_key": "x"}, MagicMock())
    deleted = await server._handle_delete_api_key({"provider": name}, MagicMock())

    assert stored["status"] == deleted["status"] == "error"
    server._vault.store_key.assert_not_awaited()
    server._vault.delete_key.assert_not_awaited()


async def test_settings_changes_announce_config_updated_only_after_success():
    server = _server()
    server._broadcast_notification = AsyncMock()
    server._handlers = {
        "risk_gate_config_update": server._handle_risk_gate_config_update,
        "update_config": server._handle_update_config,
    }
    ok = JsonRpcRequest(method="risk_gate_config_update", params={"enabled": False}, id=1)
    response = await server._dispatch(ok, MagicMock())
    await server._announce_config_change(ok, response)
    server._broadcast_notification.assert_awaited_once_with(
        "config_updated", {"method": "risk_gate_config_update", "section": ""}
    )

    server._broadcast_notification.reset_mock()
    bad = JsonRpcRequest(method="update_config", params={"section": "server", "values": {"port": 1}}, id=2)
    response = await server._dispatch(bad, MagicMock())
    await server._announce_config_change(bad, response)
    assert json.loads(response)["result"]["status"] == "error"
    server._broadcast_notification.assert_not_awaited()


def test_settings_rpcs_do_not_wait_behind_a_running_task():
    assert {"update_config", "narration_config_update", "get_config"} <= SETTINGS_RPC_METHODS
    assert CONFIG_MUTATING_RPC_METHODS <= SETTINGS_RPC_METHODS


async def test_get_config_reports_unreadable_files(config_dir):
    (config_dir / "config.toml").write_text("[mystery]\nx = 1\n", encoding="utf-8")
    server = PilotServer(PilotConfig.load())

    data = await server._handle_get_config({}, MagicMock())

    assert data["load_errors"] and "server" not in data


@pytest.mark.parametrize(
    ("content", "what"),
    [
        ('[voice]\ntts_engine = "kokoro_tts"\n[model]\nprovider = "clau', "half written"),
        ('[voice]\ntts_engine = "kokoro_tts"\nwake_word_model = "v2"\n', "a key from a newer version"),
    ],
)
def test_a_half_written_file_or_a_newer_versions_key_starts_on_defaults_and_keeps_the_file(config_dir, content, what):
    (config_dir / "config.toml").write_text(content, encoding="utf-8")

    config = PilotConfig.load()

    assert config.voice.tts_engine == PilotConfig().voice.tts_engine  # defaults, not a half-applied mix
    message = config.load_errors[0]
    assert "config.toml could not be read" in message and "A copy was kept at" in message  # which file, what
    with pytest.raises(ConfigWriteBlocked):
        config.save()
    assert (config_dir / "config.toml").read_text(encoding="utf-8") == content, what  # never rewritten


def test_a_config_file_that_cannot_be_opened_starts_on_defaults_and_says_so(config_dir, monkeypatch):
    (config_dir / "config.toml").write_text('[voice]\ntts_engine = "os_native"\n', encoding="utf-8")
    real_read = config_module.Path.read_text

    def denied(self, *args, **kwargs):
        if self.name == "config.toml":
            raise PermissionError(13, "Permission denied", str(self))
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(config_module.Path, "read_text", denied)
    config = PilotConfig.load()

    assert config.voice.tts_engine == PilotConfig().voice.tts_engine
    assert "Permission denied" in config.load_errors[0]
    with pytest.raises(ConfigWriteBlocked):
        config.save()


@pytest.fixture(autouse=True)
def _the_person_approves_setting_changes(monkeypatch):
    """These tests are about checking and saving settings; asking before a widening is test_guard_changes.py's."""
    from pilot.server import PilotServer

    async def approved(self, ws, found):
        return None

    monkeypatch.setattr(PilotServer, "_approve_widenings", approved)
