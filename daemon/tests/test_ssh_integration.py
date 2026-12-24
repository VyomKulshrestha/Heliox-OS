"""Secure SSH configuration and connection-test contracts."""

from __future__ import annotations

import io
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pilot.actions import Action, ActionPlan, ActionType
from pilot.agents.ssh_agent import SshAgent
from pilot.config import PilotConfig, SshHostConfig
from pilot.server import PilotServer


def _server() -> PilotServer:
    server = PilotServer.__new__(PilotServer)
    server.config = PilotConfig()
    server.config.save = MagicMock()
    server._vault = MagicMock()
    server._vault.get_key = AsyncMock(return_value=None)
    server._vault.store_key = AsyncMock()
    server._vault.delete_key = AsyncMock()
    # The person approves in the daemon's dialog (test_guard_changes.py drives it); this file is about storage.
    server._approve_widenings = AsyncMock(return_value=None)
    return server


@pytest.mark.asyncio
async def test_save_host_keeps_private_key_out_of_config():
    server = _server()

    result = await server._handle_ssh_save_host(
        {
            "name": "build-box",
            "hostname": "10.0.0.7",
            "port": 22,
            "username": "builder",
            "private_key": "-----BEGIN OPENSSH PRIVATE KEY-----\nsecret\n-----END OPENSSH PRIVATE KEY-----",
            "passphrase": "key-passphrase",
            "strict_host_key_checking": True,
            "enabled": True,
        },
        None,
    )

    assert result["status"] == "ok"
    host = server.config.ssh.allowed_hosts[0]
    assert host.private_key_provider == "ssh:build-box:private-key"
    assert host.passphrase_provider == "ssh:build-box:passphrase"
    assert not hasattr(host, "private_key")
    stored_providers = [call.args[0] for call in server._vault.store_key.await_args_list]
    assert stored_providers == ["ssh:build-box:private-key", "ssh:build-box:passphrase"]
    assert server._vault.store_key.await_count == 2
    server.config.save.assert_called_once()


@pytest.mark.asyncio
async def test_save_host_requires_key_for_new_alias_and_validates_port():
    server = _server()

    missing_key = await server._handle_ssh_save_host(
        {"name": "host", "hostname": "example.test", "username": "user", "port": 22},
        None,
    )
    bad_port = await server._handle_ssh_save_host(
        {
            "name": "host",
            "hostname": "example.test",
            "username": "user",
            "port": 70000,
            "private_key": "key",
        },
        None,
    )

    assert "private key" in missing_key["message"].lower()
    assert "port" in bad_port["message"].lower()
    server.config.save.assert_not_called()


@pytest.mark.asyncio
async def test_enable_switch_is_persisted_and_type_checked():
    server = _server()

    enabled = await server._handle_ssh_set_enabled({"enabled": True}, None)
    invalid = await server._handle_ssh_set_enabled({"enabled": "yes"}, None)

    assert enabled == {"status": "ok", "enabled": True}
    assert server.config.ssh.enabled is True
    assert "boolean" in invalid["message"]
    server.config.save.assert_called_once()


@pytest.mark.asyncio
async def test_list_and_delete_host_expose_no_secret_material():
    server = _server()
    server.config.ssh.allowed_hosts = [
        SshHostConfig(
            name="host",
            hostname="example.test",
            username="user",
            private_key_provider="ssh:host:private-key",
            passphrase_provider="ssh:host:passphrase",
        )
    ]
    server._vault.get_key = AsyncMock(side_effect=["private-key-material", "passphrase"])

    listed = await server._handle_ssh_list_hosts({}, None)

    assert listed["hosts"][0]["has_private_key"] is True
    assert listed["hosts"][0]["has_passphrase"] is True
    assert "private_key_provider" not in listed["hosts"][0]

    deleted = await server._handle_ssh_delete_host({"name": "host"}, None)
    assert deleted["status"] == "ok"
    assert server.config.ssh.allowed_hosts == []
    assert server._vault.delete_key.await_count == 2


@pytest.mark.asyncio
async def test_connection_test_fails_closed_for_unknown_alias():
    config = PilotConfig()
    config.ssh.enabled = True
    router = MagicMock()
    router.get_config.return_value = config
    router.get_vault.return_value = SimpleNamespace(get_key=AsyncMock())
    agent = SshAgent(router)

    result = await agent.test_connection("missing")

    assert result["status"] == "error"
    assert "unknown" in result["message"].lower()


@pytest.mark.asyncio
async def test_disabled_action_points_user_to_secure_settings():
    config = PilotConfig()
    router = MagicMock()
    router.get_config.return_value = config
    router.get_vault.return_value = SimpleNamespace(get_key=AsyncMock())
    agent = SshAgent(router)
    plan = ActionPlan(
        actions=[
            Action(
                action_type=ActionType.SSH_COMMAND,
                target="",
                parameters={"host": "build-box", "command": "uname -a"},
            )
        ]
    )

    result = await agent.handle_task("inspect build box", plan)

    assert len(result) == 1
    assert result[0].success is False
    assert result[0].error == "SSH is disabled. Enable it in Settings > Integrations > SSH."


class _UnknownHost:
    """A paramiko whose server is in no known-hosts file. As in the real one, the policy decides inside ``connect``:
    ``RejectPolicy`` raises before the sign-in, ``AutoAddPolicy`` goes on."""

    def __init__(self, monkeypatch) -> None:
        self.events: list[str] = []
        events = self.events

        class RejectPolicy:
            pass

        class AutoAddPolicy:
            pass

        class Key:
            @classmethod
            def from_private_key(cls, _file, password=None):
                return cls()

        class Stdout(io.BytesIO):
            channel = SimpleNamespace(recv_exit_status=lambda: 0)

        class SSHClient:
            policy: object = RejectPolicy()

            def load_system_host_keys(self) -> None:
                events.append("known hosts read")

            def set_missing_host_key_policy(self, policy) -> None:
                self.policy = policy

            def connect(self, **_kwargs) -> None:
                if isinstance(self.policy, RejectPolicy):
                    raise RuntimeError("Server 'build.example.test' not found in known_hosts")
                events.append("signed in")

            def exec_command(self, command, timeout=None):
                events.append(f"ran {command}")
                return io.BytesIO(), Stdout(b"Linux"), io.BytesIO()

            def close(self) -> None:
                events.append("closed")

        module = ModuleType("paramiko")
        module.RejectPolicy, module.AutoAddPolicy = RejectPolicy, AutoAddPolicy  # type: ignore[attr-defined]
        module.SSHClient, module.Ed25519Key = SSHClient, Key  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "paramiko", module)


def _agent(**host) -> SshAgent:
    config = PilotConfig()
    config.ssh.enabled = True
    config.ssh.allowed_hosts = [
        SshHostConfig(
            name="build-box",
            hostname="build.example.test",
            username="builder",
            private_key_provider="ssh:build-box:private-key",
            **host,
        )
    ]
    router = MagicMock()
    router.get_config.return_value = config
    router.get_vault.return_value = SimpleNamespace(get_key=AsyncMock(return_value="key"))
    return SshAgent(router)


async def _by_action(agent: SshAgent) -> str | None:
    action = Action(action_type=ActionType.SSH_COMMAND, target="", parameters={"host": "build-box", "command": "uname"})
    (result,) = await agent.handle_task("inspect build box", ActionPlan(actions=[action]))
    return None if result.success else result.error


async def _by_probe(agent: SshAgent) -> str | None:
    try:
        await agent.run_probe("build-box", "uname", timeout_seconds=5)
    except RuntimeError as error:
        return str(error)
    return None


async def _by_connection_test(agent: SshAgent) -> str | None:
    reply = await agent.test_connection("build-box")
    return None if reply["status"] == "ok" else reply["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("connect", [_by_action, _by_probe, _by_connection_test])
async def test_a_host_with_no_known_key_is_refused_before_the_sign_in(connect, monkeypatch):
    unknown = _UnknownHost(monkeypatch)

    error = await connect(_agent())  # strict_host_key_checking left at its default

    assert error is not None and "known_hosts" in error
    assert unknown.events == ["known hosts read", "closed"]  # no sign-in, and no command sent


@pytest.mark.asyncio
@pytest.mark.parametrize("connect", [_by_action, _by_probe, _by_connection_test])
async def test_a_host_whose_key_check_the_person_turned_off_is_signed_in_to(connect, monkeypatch):
    unknown = _UnknownHost(monkeypatch)

    assert await connect(_agent(strict_host_key_checking=False)) is None
    assert unknown.events[:2] == ["known hosts read", "signed in"] and unknown.events[-1] == "closed"
