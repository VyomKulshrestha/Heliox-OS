"""Code a model or a plan wrote runs without an approval card only in a backend that isolates it; anywhere else it asks
every time, its card says it runs with the person's own access, and a background job may not run it.

Fakes only: no code, command or container runs. The isolation this computer has is set by hand
(``record_isolation``), and every backend's ``run`` is replaced by a fake that fails the test if it is reached when it
must not be.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from pilot.actions import (
    Action,
    ActionType,
    CodeExecParams,
    DBusParams,
    FileParams,
    OpenApplicationParams,
    PermissionTier,
    PtyExecParams,
    ShellCommandParams,
    ShellScriptParams,
)
from pilot.agents import request_match
from pilot.config import PilotConfig
from pilot.security.gateway import DEFAULT_SOURCE_PROFILES, AgentGateway, InvocationSource, TaskScopeOverride
from pilot.system import sandbox_exec
from pilot.system.sandbox_exec import SandboxConfig, SecureExecutionSandbox, backend_isolates, record_isolation


@pytest.fixture(autouse=True)
def _unknown_isolation():
    sandbox_exec.forget_isolation()
    yield
    sandbox_exec.forget_isolation()


def _isolated() -> None:
    record_isolation("docker", SandboxConfig(network=False))


def _not_isolated() -> None:
    record_isolation("restricted", SandboxConfig())


def _generated() -> Action:
    return Action(
        action_type=ActionType.CODE_GENERATE_AND_RUN,
        target="rename",
        parameters=CodeExecParams(task_description="write a python script that renames these files"),
    )


def _code() -> Action:
    return Action(action_type=ActionType.CODE_EXECUTE, target="python", parameters=CodeExecParams(code="print(1)"))


def _shell() -> Action:
    return Action(action_type=ActionType.SHELL_COMMAND, target="ls", parameters=ShellCommandParams(command="ls"))


def _opens(name: str, *args: str) -> Action:
    return Action(
        action_type=ActionType.OPEN_APPLICATION,
        target=name,
        parameters=OpenApplicationParams(name=name, args=list(args)),
    )


def _gateway() -> AgentGateway:
    return AgentGateway(PilotConfig(), MagicMock())


def _override(name: str) -> TaskScopeOverride:
    profile = DEFAULT_SOURCE_PROFILES[name]
    return TaskScopeOverride(max_tier=profile.max_tier, deny_action_types=profile.deny_action_types)


# ── What isolates ──


def test_only_a_container_with_no_network_isolates() -> None:
    assert backend_isolates("docker", SandboxConfig(network=False))
    assert not backend_isolates("docker", SandboxConfig(network=True))
    for mode in ("restricted", "none", "firecracker", ""):
        assert not backend_isolates(mode, SandboxConfig())


def test_isolation_is_unknown_until_the_backend_was_resolved_and_unknown_counts_as_none() -> None:
    assert not sandbox_exec.isolation_known()
    assert not sandbox_exec.isolation_available()
    _isolated()
    assert sandbox_exec.isolation_available()


def test_resolving_the_backend_records_what_it_isolates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox_exec, "_docker_available", lambda: False)
    assert sandbox_exec.probe_isolation(SandboxConfig(mode="auto")) is False
    assert sandbox_exec.isolation_known() and not sandbox_exec.isolation_available()
    monkeypatch.setattr(sandbox_exec, "_docker_available", lambda: True)
    assert sandbox_exec.probe_isolation(SandboxConfig(mode="auto")) is True
    assert sandbox_exec.isolation_available()


# ── The sandbox refuses code that must be isolated when it is not ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "network", "docker"),
    [("restricted", False, False), ("none", False, False), ("auto", False, False), ("docker", True, True)],
)
async def test_code_that_must_be_isolated_does_not_run_in_a_backend_that_does_not_isolate(
    monkeypatch: pytest.MonkeyPatch, mode: str, network: bool, docker: bool
) -> None:
    async def must_not_run(*_args, **_kwargs):
        raise AssertionError("ran code that needed isolation")

    monkeypatch.setattr(sandbox_exec, "_docker_available", lambda: docker)
    monkeypatch.setattr(sandbox_exec.RestrictedBackend, "run", must_not_run)
    monkeypatch.setattr(sandbox_exec.DockerBackend, "run", must_not_run)
    answer = await SecureExecutionSandbox(SandboxConfig(mode=mode, network=network)).run(
        "print(1)", "python", require_isolation=True
    )
    assert answer is not None and answer.startswith("ERROR: This code was not run")


@pytest.mark.asyncio
async def test_code_that_must_be_isolated_runs_in_the_container(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_container(_self, code, language, config):
        return f"ran {language} with network={config.network}"

    monkeypatch.setattr(sandbox_exec, "_docker_available", lambda: True)
    monkeypatch.setattr(sandbox_exec.DockerBackend, "run", fake_container)
    answer = await SecureExecutionSandbox(SandboxConfig(mode="auto")).run("print(1)", "python", require_isolation=True)
    assert answer == "ran python with network=False"


@pytest.mark.asyncio
async def test_generated_code_is_always_run_with_isolation_required(monkeypatch: pytest.MonkeyPatch) -> None:
    import pilot.models.ollama as ollama
    from pilot.system import code_exec

    class _Client:
        async def is_available(self) -> bool:
            return True

        async def list_models(self) -> list[str]:
            return ["small"]

        async def generate(self, *_args, **_kwargs) -> str:
            return "print('renamed')"

    seen: dict = {}

    async def execute(code, language, timeout, **kwargs):
        seen.update(kwargs, code=code)
        return "renamed"

    monkeypatch.setattr(ollama, "OllamaClient", _Client)
    monkeypatch.setattr(code_exec, "execute_code", execute)
    await code_exec.generate_and_execute("rename these files", "python", 5, sandbox_cfg=SandboxConfig())
    assert seen["require_isolation"] is True


@pytest.mark.asyncio
async def test_code_execute_does_not_run_model_fixed_code_without_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    from pilot.agents.executor import Executor

    runs: list[str] = []

    async def failing(code, *_args, **_kwargs):
        runs.append(code)
        return "Traceback\n[EXIT CODE: 1]"

    class _Model:
        async def generate(self, *_args, **_kwargs):
            raise AssertionError("asked a model for new code that nobody would approve")

    monkeypatch.setattr("pilot.system.code_exec.execute_code", failing)
    _not_isolated()
    executor = object.__new__(Executor)
    executor._config = PilotConfig()
    executor._model = _Model()
    executor._last_output = ""
    executor._largest_output = ""
    with pytest.raises(RuntimeError):
        await executor._exec_code_execute(_code())
    assert len(runs) == 1


# ── Tiers and approval ──


def test_generated_code_runs_without_a_card_only_where_it_is_isolated() -> None:
    _isolated()
    assert _generated().permission_tier == PermissionTier.USER_WRITE
    assert not _generated().asks_every_time
    _not_isolated()
    assert _generated().permission_tier == PermissionTier.SYSTEM_MODIFY
    assert _generated().asks_every_time


@pytest.mark.parametrize(
    "action",
    [
        _shell(),
        Action(action_type=ActionType.SHELL_SCRIPT, target="s", parameters=ShellScriptParams(script="echo 1")),
        Action(action_type=ActionType.PTY_EXEC, target="p", parameters=PtyExecParams(command="ls")),
        _opens("powershell", "-Command", "Get-ChildItem"),
        _opens("C:\\Windows\\System32\\cmd.exe", "/c", "dir"),
        _opens("tidy.ps1"),
        _opens("setup.bat"),
        Action(
            action_type=ActionType.DBUS_CALL,
            target="systemd",
            parameters=DBusParams(service="org.freedesktop.systemd1", object_path="/a", interface="b.c", method="d"),
        ),
    ],
    ids=["shell_command", "shell_script", "pty_exec", "powershell", "cmd", "ps1", "bat", "dbus"],
)
def test_a_command_nothing_isolates_asks_every_time_and_says_so(action: Action) -> None:
    assert action.permission_tier >= PermissionTier.SYSTEM_MODIFY
    assert action.asks_every_time  # no setting skips it
    assert not action.is_irreversible  # asked every time, not "cannot be undone"
    assert "your own access" in action.asks_every_time_reason


def test_code_execute_asks_every_time_unless_isolated() -> None:
    _not_isolated()
    assert _code().asks_every_time and "your own access" in _code().asks_every_time_reason
    _isolated()
    assert _code().permission_tier == PermissionTier.SYSTEM_MODIFY  # the card still shows the code
    assert not _code().asks_every_time


def test_opening_a_program_without_a_command_is_unchanged() -> None:
    for action in (_opens("notepad"), _opens("firefox", "https://example.com"), _opens("code", "notes.md")):
        assert action.permission_tier == PermissionTier.USER_WRITE
        assert action.asks_every_time_reason == ""


def test_the_card_says_the_command_runs_with_the_persons_own_access() -> None:
    from pilot.server import _approval_effect

    assert "your own access" in _approval_effect(_shell())
    _not_isolated()
    assert "Nothing on this computer isolates it" in _approval_effect(_code())


# ── Who may run it ──


def test_generated_code_is_refused_for_every_source_without_isolation_and_runs_isolated() -> None:
    gateway = _gateway()
    sources = [
        InvocationSource.INTERACTIVE,
        InvocationSource.VOICE,
        InvocationSource.AUTONOMOUS,
        InvocationSource.TRIGGER_STEPS,
        InvocationSource.CODE_AGENT,
    ]
    _not_isolated()
    for source in sources:
        assert gateway.preview_denials([_generated()], [source]), source
    _isolated()
    assert gateway.preview_denials([_generated()], [InvocationSource.INTERACTIVE]) == []
    assert gateway.preview_denials([_generated()], [InvocationSource.AUTONOMOUS]) == []
    assert gateway.preview_denials([_generated()], [InvocationSource.CODE_AGENT], _override("autonomous")) == []


@pytest.mark.parametrize("make", [_shell, _code, lambda: _opens("powershell", "-Command", "x")])
def test_a_background_job_never_runs_a_command_and_the_stored_steps_source_does(make) -> None:
    _not_isolated()
    gateway = _gateway()
    action = make()
    assert gateway.preview_denials([action], [InvocationSource.AUTONOMOUS])
    assert gateway.preview_denials([action], [InvocationSource.SELF_HEALING])
    assert gateway.preview_denials([action], [InvocationSource.CODE_AGENT], _override("autonomous"))
    assert gateway.preview_denials([action], [InvocationSource.SYSTEM_AGENT], _override("autonomous"))
    assert gateway.preview_denials([action], [InvocationSource.TRIGGER_STEPS]) == []
    assert gateway.preview_denials([action], [InvocationSource.INTERACTIVE]) == []


def test_a_spoken_request_runs_a_command_through_open_application_only_after_a_click() -> None:
    gateway = _gateway()
    command = _opens("powershell", "-Command", "x")
    # Above the voice ceiling: refused without the spoken band, and with it a card that always asks.
    assert gateway.preview_denials([command], [InvocationSource.VOICE], spoken=False)
    assert gateway.preview_denials([command], [InvocationSource.VOICE], spoken=True) == []
    assert command.asks_every_time
    assert gateway.preview_denials([_opens("notepad")], [InvocationSource.VOICE]) == []


# ── The planner's checks ──


def test_a_plan_with_generated_code_is_planned_again_with_the_code_written_out() -> None:
    _not_isolated()
    assert "code_execute" in request_match.generated_code_hint([_generated()])
    _isolated()
    assert request_match.generated_code_hint([_generated()]) == ""


def test_a_repair_may_write_out_the_code_a_generated_step_failed_with_and_may_not_turn_to_a_shell() -> None:
    assert request_match.repair_escalation([_code()], [_generated()]) is None
    assert request_match.repair_escalation([_shell()], [_generated()]).rule == "repair_escalation"
    write = Action(action_type=ActionType.FILE_WRITE, target="a", parameters=FileParams(path="a", content="x"))
    assert request_match.repair_escalation([_code()], [write]).rule == "repair_escalation"


def test_a_read_done_by_code_is_still_planned_again_as_a_typed_read() -> None:
    read = Action(action_type=ActionType.FILE_READ, target="log", parameters=FileParams(path="log.txt"))
    tail = Action(
        action_type=ActionType.CODE_EXECUTE,
        target="python",
        parameters=CodeExecParams(code="print('\\n'.join(PREV_OUTPUT.splitlines()[-5:]))"),
    )
    assert "tail_lines" in request_match.read_done_by_code([read, tail])


# ── What the person hears, and what the planner is told ──


def test_a_refused_generated_step_is_a_final_failure_with_a_plain_sentence() -> None:
    from pilot.failure_sentences import FailureKind, classify, failure_sentence, is_final
    from pilot.security.run_rules import refused_everywhere

    _not_isolated()
    error = f"Gateway denied: {refused_everywhere(_generated())}"
    assert classify(error) is FailureKind.GATEWAY_DENIED and is_final(_generated(), error)
    shown, _spoken = failure_sentence(_generated(), error)
    assert shown.startswith("I didn't run that code: this computer can't isolate code a model writes")


def test_the_planner_prompt_says_what_is_true_on_every_computer_and_stays_the_same() -> None:
    from pilot.agents.planner import SYSTEM_PROMPT

    _isolated()
    first = SYSTEM_PROMPT
    _not_isolated()
    assert first == SYSTEM_PROMPT  # one fixed text: the prompt never depends on this computer
    flat = " ".join(first.split())
    assert "code_generate_and_run runs isolated, without access to the person's files, where the computer can" in flat
    assert "anywhere else it is refused" in flat
