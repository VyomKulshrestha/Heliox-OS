"""Contract tests that walk the action catalog, so a new action type cannot be forgotten:

1. every action that runs code or a command is in ``CODE_RUNNERS`` with its rule, and its rule holds;
2. every action that writes a file goes through the start-up place check (``WRITES_FILES``), or is named below with
   the reason it writes no file a step chooses;
3. every read a step can do is classed as allowed or not for a background job, with a reason, and the background
   profiles deny exactly the reads classed as not allowed. A screen read follows the screenshot's rule for every
   source: a typed or spoken request may, a background job may not, a trigger's stored step may.

Fakes only: nothing reads the screen or the clipboard, nothing runs.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from pilot.actions import READ_ONLY_ACTIONS, Action, ActionType, EmptyParams, PermissionTier, ScreenVisionParams
from pilot.agents.step_stakes import _RUNS, STAKES
from pilot.config import PilotConfig
from pilot.security.autorun_places import WRITES_FILES
from pilot.security.gateway import (
    DEFAULT_SOURCE_PROFILES,
    SHELL_ACTIONS,
    AgentGateway,
    InvocationSource,
    TaskScopeOverride,
)
from pilot.security.run_rules import (
    ASKS,
    ASKS_EVERY_TIME,
    BACKGROUND_DENIED_READS,
    BACKGROUND_READS,
    CODE_RUNNERS,
    INSTALLED,
    ISOLATED_ONLY,
)
from pilot.system import sandbox_exec
from pilot.system.sandbox_exec import SandboxConfig

A = ActionType
BACKGROUND = ("autonomous", "self_healing")


@pytest.fixture(autouse=True)
def _no_isolation():
    sandbox_exec.record_isolation("restricted", SandboxConfig())
    yield
    sandbox_exec.forget_isolation()


# ── 1. Code and commands ──


def test_every_action_that_runs_code_or_a_command_has_a_rule() -> None:
    runs = set(SHELL_ACTIONS) | {kind for kind, (_stake, reason) in STAKES.items() if reason == _RUNS}
    runs |= {A.OPEN_APPLICATION, A.SCHEDULE_CREATE, A.ENV_SET, A.PACKAGE_INSTALL, A.PACKAGE_UPDATE, A.MCP_CALL_TOOL}
    assert runs - set(CODE_RUNNERS) == set()
    for kind, runner in CODE_RUNNERS.items():
        assert runner.rule in {ISOLATED_ONLY, ASKS_EVERY_TIME, INSTALLED, ASKS}, kind
        assert runner.runs_on, kind


def test_each_runner_that_may_not_run_in_the_background_is_denied_there_and_runs_as_a_stored_step() -> None:
    for kind, runner in CODE_RUNNERS.items():
        for name in BACKGROUND:
            denied = kind.value in DEFAULT_SOURCE_PROFILES[name].deny_action_types
            assert denied == (not runner.background), (kind, name)
        if kind not in (A.BROWSER_EXECUTE_JS,):  # denied everywhere a plan runs unattended
            assert kind.value not in DEFAULT_SOURCE_PROFILES["trigger_steps"].deny_action_types, kind


def _sample(kind: ActionType) -> Action:
    from pilot.actions import (
        CodeExecParams,
        DBusParams,
        OpenApplicationParams,
        PtyExecParams,
        ScheduleParams,
        ShellCommandParams,
        ShellScriptParams,
        SshCommandParams,
        SshScriptParams,
    )

    params = {
        A.CODE_GENERATE_AND_RUN: CodeExecParams(task_description="x"),
        A.CODE_EXECUTE: CodeExecParams(code="print(1)"),
        A.SHELL_COMMAND: ShellCommandParams(command="ls"),
        A.SHELL_SCRIPT: ShellScriptParams(script="ls"),
        A.PTY_EXEC: PtyExecParams(command="ls"),
        A.SSH_COMMAND: SshCommandParams(host="h", command="ls"),
        A.SSH_SCRIPT: SshScriptParams(host="h", script="ls"),
        A.OPEN_APPLICATION: OpenApplicationParams(name="powershell", args=["-Command", "x"]),
        A.SCHEDULE_CREATE: ScheduleParams(name="n", command="c", schedule="daily"),
        A.DBUS_CALL: DBusParams(service="a.b", object_path="/a", interface="a.b", method="c"),
    }.get(kind, EmptyParams())
    return Action(action_type=kind, target="t", parameters=params)


def test_every_runner_that_asks_every_time_does_so_without_isolation() -> None:
    for kind, runner in CODE_RUNNERS.items():
        if runner.rule in (ASKS_EVERY_TIME, ISOLATED_ONLY) and kind != A.ENV_SET:
            action = _sample(kind)
            assert action.permission_tier >= PermissionTier.SYSTEM_MODIFY, kind
            assert action.asks_every_time, kind


# ── 2. File writes ──

# Action types that write no file at a path a step chooses, with the reason.
_NO_CHOSEN_FILE = {
    A.FILE_DELETE: "removes a file; it puts nothing anywhere",
    A.CLIPBOARD_WRITE: "the clipboard, not a file",
    A.WORKSPACE_INDEX: "Heliox's own index folder, at a fixed place",
    A.REGISTRY_WRITE: "the registry; refused for background jobs and asks by its tier",
    A.ENV_SET: "a variable; a persistent one or one that decides what runs asks (run_rules)",
    A.SCHEDULE_CREATE: "the task scheduler; asks every time and is refused for background jobs",
    A.TRIGGER_CREATE: "Heliox's own trigger store; its steps are checked one by one",
    A.GIT_PUSH: "a remote repository",
    A.PACKAGE_INSTALL: "the package manager's own folders, by its tier",
    A.PACKAGE_UPDATE: "the package manager's own folders, by its tier",
    A.PACKAGE_REMOVE: "removes a package",
}
_NO_FILE_PREFIXES = (
    "mouse_", "keyboard_", "window_", "volume_", "brightness_", "power_", "service_", "wifi_", "disk_", "trigger_",
    "browser_", "api_", "email_", "calendar_", "process_", "schedule_", "gnome_", "dbus_", "ssh_", "mcp_", "user_",
)  # fmt: skip
_RUNS_CODE_INSTEAD = set(CODE_RUNNERS)  # their writes are the code's, under the code's rule


def test_every_action_that_writes_a_file_goes_through_the_start_up_place_check() -> None:
    for kind in ActionType:
        if kind in WRITES_FILES:
            continue
        reason = (
            kind in READ_ONLY_ACTIONS
            or kind in _NO_CHOSEN_FILE
            or kind in _RUNS_CODE_INSTEAD
            or kind.value.startswith(_NO_FILE_PREFIXES)
            or kind in {A.NOTIFY, A.REQUEST_HUMAN_HELP, A.OPEN_URL, A.GIT_RESOLVE}
        )
        assert reason, f"{kind.value} is neither checked for start-up places nor named as writing no chosen file"
    # A file-writing type among the prefixes is checked all the same.
    for kind in (A.BROWSER_SCREENSHOT, A.CALENDAR_CREATE_EVENT, A.CALENDAR_SYNC, A.SCREENSHOT, A.DOWNLOAD_FILE):
        assert kind in WRITES_FILES


# ── 3. Reads in the background ──


def test_every_read_is_classed_for_background_jobs_with_a_reason() -> None:
    reads = set(READ_ONLY_ACTIONS) | {A.SCREENSHOT, A.CLIPBOARD_READ, A.PROCESS_INFO}
    assert reads - set(BACKGROUND_READS) == set()
    for kind, read in BACKGROUND_READS.items():
        assert read.reason, kind


@pytest.mark.parametrize("profile", BACKGROUND)
def test_the_background_profiles_deny_exactly_the_reads_classed_as_not_allowed(profile: str) -> None:
    deny = set(DEFAULT_SOURCE_PROFILES[profile].deny_action_types)
    for kind, read in BACKGROUND_READS.items():
        assert (kind.value in deny) == (not read.allowed), (profile, kind)
    assert set(BACKGROUND_DENIED_READS) <= deny


def _override(name: str) -> TaskScopeOverride:
    profile = DEFAULT_SOURCE_PROFILES[name]
    return TaskScopeOverride(max_tier=profile.max_tier, deny_action_types=profile.deny_action_types)


@pytest.mark.parametrize("kind", [A.SCREEN_OCR, A.SCREEN_ANALYZE, A.SCREENSHOT, A.CLIPBOARD_READ, A.ENV_LIST])
def test_a_private_read_runs_on_a_request_and_as_a_stored_step_but_never_in_a_background_job(kind) -> None:
    gateway = AgentGateway(PilotConfig(), MagicMock())
    params = ScreenVisionParams() if kind.value.startswith("screen_") else EmptyParams()
    step = Action(action_type=kind, target="screen", parameters=params)
    agent = InvocationSource.VISION_AGENT if kind.value.startswith("screen") else InvocationSource.SYSTEM_AGENT
    assert gateway.preview_denials([step], [InvocationSource.INTERACTIVE]) == []  # typed
    assert gateway.preview_denials([step], [agent]) == []  # typed, on the agent path
    assert gateway.preview_denials([step], [agent], _override("voice")) == []  # spoken
    assert gateway.preview_denials([step], [InvocationSource.AUTONOMOUS])  # a job, on the executor path
    assert gateway.preview_denials([step], [agent], _override("autonomous"))  # a job, on the agent path
    assert gateway.preview_denials([step], [InvocationSource.SELF_HEALING])
    assert gateway.preview_denials([step], [InvocationSource.TRIGGER_STEPS]) == []  # a trigger's stored step


def test_the_live_companion_reads_the_screen_through_its_own_engine_not_through_steps() -> None:
    from pathlib import Path

    import pilot.live

    sources = "\n".join(path.read_text(encoding="utf-8") for path in Path(pilot.live.__file__).parent.glob("*.py"))
    assert "Executor" not in sources and ".execute(" not in sources


def test_a_settings_file_saved_before_these_rules_cannot_leave_them_out() -> None:
    from pilot.actions import ShellCommandParams
    from pilot.security.gateway import SourceProfile

    config = PilotConfig()
    old = DEFAULT_SOURCE_PROFILES["autonomous"]
    config.gateway.source_profiles["autonomous"] = SourceProfile(
        max_tier=dict(old.max_tier),
        deny_action_types=["browser_execute_js", "power_shutdown", "power_restart", "registry_write", "screenshot"],
    )
    gateway = AgentGateway(config, MagicMock())
    ocr = Action(action_type=A.SCREEN_OCR, target="screen", parameters=ScreenVisionParams())
    shell = Action(action_type=A.SHELL_COMMAND, target="ls", parameters=ShellCommandParams(command="ls"))
    assert gateway.preview_denials([ocr], [InvocationSource.AUTONOMOUS])
    assert gateway.preview_denials([shell], [InvocationSource.AUTONOMOUS])
    assert gateway.preview_denials([ocr], [InvocationSource.TRIGGER_STEPS]) == []
