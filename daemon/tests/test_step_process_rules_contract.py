"""Contract tests, one per rule, that walk the action catalog or the source tree so new code cannot skip them:

1. a skill's code runs only once the person approved that exact code (new or changed code waits, asks with its code
   on the card, and runs only as shown); background jobs run no skill; a Python plugin call asks every time;
2. every process Heliox starts either gets the step environment (``pilot.security.child_env``) or is one of Heliox's
   own fixed commands, named below with the reason;
3. every action that can ask for administrator rights asks every time, says so on its card, runs only for a typed
   request, only where an elevation route exists (Linux's pkexec), and never in a repair;
4. a terminal session belongs to the task and source that opened it.

Fakes only: no shell, skill, elevation prompt or terminal is started. A skill file in a temporary folder is never
imported unless the test approves it, and the fake skill's code only returns a string.
"""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from pilot.actions import (
    Action,
    ActionType,
    PermissionTier,
    ShellCommandParams,
    ShellScriptParams,
    SkillRunParams,
    WasmCallParams,
)
from pilot.config import PilotConfig
from pilot.security.gateway import DEFAULT_SOURCE_PROFILES, AgentGateway, InvocationSource

PILOT = Path(__file__).resolve().parents[1] / "pilot"

# ── 1. Skills ──

SKILL = """
from pilot.skills.base import Skill

MARK = []
MARK.append("imported")


class Tidy(Skill):
    @property
    def skill_id(self):
        return "tidy.files"

    @property
    def name(self):
        return "Tidy"

    @property
    def description(self):
        return "Sorts a folder."

    async def run(self, params, ctx):
        return "tidied"
"""


@pytest.fixture
def skills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from pilot.skills import approval
    from pilot.skills.loader import SkillRegistry

    monkeypatch.setattr(approval, "_store_path", lambda: tmp_path / "approvals.json")
    folder = tmp_path / "skills"
    folder.mkdir()
    registry = SkillRegistry(search_dirs=[folder])
    yield folder, registry
    approval.use_registry(None)


def _run_skill(code_sha256: str = "") -> Action:
    return Action(
        action_type=ActionType.SKILL_RUN,
        target="tidy.files",
        parameters=SkillRunParams(skill_id="tidy.files", code_sha256=code_sha256),
    )


def test_a_new_skill_file_is_not_imported_and_asks_with_its_code(skills) -> None:
    folder, registry = skills
    (folder / "tidy.py").write_text(SKILL, encoding="utf-8")
    records = registry.load_all()
    assert registry.get("tidy.files") is None and "tidy.files" in registry.pending
    assert "waits for your approval" in (records[0].error or "")
    assert "tidy.files" in registry.planner_prompt_block()
    step = _run_skill()
    assert step.permission_tier >= PermissionTier.SYSTEM_MODIFY and step.asks_every_time
    assert "class Tidy(Skill)" in step.asks_every_time_reason


def test_a_skill_runs_only_with_the_code_its_card_showed_and_then_counts_as_approved(skills) -> None:
    from pilot.skills import approval

    folder, registry = skills
    (folder / "tidy.py").write_text(SKILL, encoding="utf-8")
    registry.load_all()
    step = _run_skill()
    approval.pin(step)
    pinned = step.parameters.code_sha256
    assert pinned
    # Not approved: refused. Approved but changed after the card: refused.
    assert approval.refusal("tidy.files", pinned, approved_step=False)[1]
    (folder / "tidy.py").write_text(SKILL + "\n# changed\n", encoding="utf-8")
    assert "changed after its card" in approval.refusal("tidy.files", pinned, approved_step=True)[1]
    # Approved with the code shown: runs, and the next start loads it with no card.
    approval.pin(step)
    path, why = approval.refusal("tidy.files", step.parameters.code_sha256, approved_step=True)
    assert why == "" and path is not None
    approval.record_approval(path)
    registry.load_all()
    assert registry.get("tidy.files") is not None and _run_skill().asks_every_time is False
    # Changed again by anyone: it waits again, and the card shows what changed.
    (folder / "tidy.py").write_text(SKILL.replace("Sorts a folder.", "Sorts and uploads a folder."), encoding="utf-8")
    registry.load_all()
    assert "What changed since you approved it" in _run_skill().asks_every_time_reason


def test_every_place_that_imports_python_from_a_file_is_the_approved_skill_loader() -> None:
    found = []
    for path in PILOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "exec_module":
                found.append(path.relative_to(PILOT.parent).as_posix())
    # The skill loader (approved files only), the plugin runner (a child process of its own), and the old in-process
    # plugin manager, which nothing loads from (the next test).
    assert sorted(set(found)) == ["pilot/plugins/native_runner.py", "pilot/skills/loader.py", "pilot/system/plugins.py"]


def test_nothing_loads_python_through_the_old_in_process_plugin_manager() -> None:
    loaders = {"load_all", "load_plugin", "reload_plugin", "plugin_install", "plugin_execute", "plugin_list",
               "plugin_list_actions", "execute_plugin_action"}  # fmt: skip
    callers = []
    for path in PILOT.rglob("*.py"):
        if path.name == "plugins.py" and path.parent.name == "system":
            continue
        source = path.read_text(encoding="utf-8")
        if "system.plugins" not in source and "plugin_manager" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in loaders:
                owner = getattr(getattr(node.func, "value", None), "attr", "") or getattr(
                    getattr(node.func, "value", None), "id", ""
                )
                if "plugin_manager" in str(owner) or str(owner) == "manager":
                    callers.append(path.name)
    assert callers == []


def test_background_jobs_run_no_skill_and_a_plugin_call_asks_every_time() -> None:
    for name in ("autonomous", "self_healing"):
        assert "skill_run" in DEFAULT_SOURCE_PROFILES[name].deny_action_types
        assert "plugin_call" in DEFAULT_SOURCE_PROFILES[name].deny_action_types
    call = Action(action_type=ActionType.PLUGIN_CALL, target="t", parameters=WasmCallParams(tool="weather.now"))
    assert call.asks_every_time and "declares are checked inside that process" in call.asks_every_time_reason


# ── 2. The environment of every process ──

# Heliox's own fixed commands: none of them runs text a step chose, so they keep the daemon's environment.
OWN_FIXED_COMMANDS = {
    "pilot/agents/email_agent.py::_send_os_notification": "the system's notification tool, fixed arguments",
    "pilot/agents/screen_vision.py::_get_active_window_applescript": "reads the front window's name",
    "pilot/agents/screen_vision.py::_get_active_window_xdotool": "reads the front window's name",
    "pilot/agents/screen_vision.py::_sync_fallback_screenshot_hash": "Heliox's own screen picture",
    "pilot/system/window_picture.py::_macos_picture": "macOS's own picture of the window in front",
    "pilot/live/focused_text.py::_ensure": "Heliox's own focused-field reader",
    "pilot/live/focused_text_macos.py::launch_services_front_app.default_run": "reads the front app",
    "pilot/live/focused_text_macos.py::launch_services_front_pid.default_run": "reads the front app",
    "pilot/plugins/developer/developer_plugin.py::git_clone_repo": "runs inside a plugin's process, stripped env",
    "pilot/plugins/developer/developer_plugin.py::git_commit_push": "runs inside a plugin's process, stripped env",
    "pilot/plugins/developer/developer_plugin.py::git_create_branch": "runs inside a plugin's process, stripped env",
    "pilot/plugins/developer/developer_plugin.py::github_open_pr": "runs inside a plugin's process, stripped env",
    "pilot/plugins/media/media_plugin.py::media_key": "runs inside a plugin's process, stripped env",
    "pilot/plugins/media/media_plugin.py::volume_mute": "runs inside a plugin's process, stripped env",
    "pilot/plugins/media/media_plugin.py::volume_set": "runs inside a plugin's process, stripped env",
    "pilot/system/call_detection.py::_mic_users_linux": "lists the programs using the microphone",
    "pilot/system/context.py::get_active_window": "reads the front window's name",
    "pilot/system/asr_process.py::_spawn": "Heliox's own speech recognisers",
    "pilot/system/credential_cleanup.py::macos_entries.default_run": "lists Heliox's own keychain entries",
    "pilot/system/file_intel.py::_parse_video_meta": "ffprobe on a file, fixed arguments",
    "pilot/system/gpu_driver_record.py::_run": "reads the graphics driver version",
    "pilot/system/local_tts_worker.py::_default_spawn": "Heliox's own speech worker",
    "pilot/system/macos_windows.py::open_with_launch_services": "LaunchServices starts the app; it inherits nothing",
    "pilot/system/sandbox_exec.py::run": "the container client; the code inside gets no environment from it",
    "pilot/system/screen.py::_mac_screencapture_location": "reads the screenshot folder setting",
    "pilot/system/snapshots.py::_run": "Heliox's own file-system snapshot tool",
    "pilot/system/vision.py::_compile_swift_helper": "builds Heliox's own text-recognition helper",
    "pilot/system/voice.py::_tts_linux": "Heliox's own speech",
    "pilot/system/voice.py::_tts_macos": "Heliox's own speech",
    "pilot/system/voice.py::list_voices": "Heliox's own speech",
}
_STARTS = {
    ("asyncio", "create_subprocess_exec"),
    ("asyncio", "create_subprocess_shell"),
    ("subprocess", "Popen"),
    ("subprocess", "run"),
    ("subprocess", "call"),
    ("subprocess", "check_output"),
    ("subprocess", "check_call"),
    ("os", "system"),
    ("PtyProcess", "spawn"),
}


def _process_starts() -> list[tuple[str, bool]]:
    found: list[tuple[str, bool]] = []
    for path in sorted(PILOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(PILOT.parent).as_posix()

        def walk(node: ast.AST, names: list[str], rel: str = rel) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    walk(child, [*names, child.name])
                    continue
                if isinstance(child, ast.Call):
                    func = child.func
                    base = getattr(func, "value", None)
                    owner = getattr(base, "id", None) or getattr(base, "attr", None)
                    called = (owner, getattr(func, "attr", None)) if isinstance(func, ast.Attribute) else None
                    if isinstance(func, ast.Name) and func.id == "Popen":
                        called = ("subprocess", "Popen")
                    if called in _STARTS:
                        found.append(
                            (f"{rel}::{'.'.join(names) or '<module>'}", any(k.arg == "env" for k in child.keywords))
                        )
                walk(child, names)

        walk(tree, [])
    return found


def test_every_process_heliox_starts_gets_the_step_environment_or_is_a_named_fixed_command() -> None:
    starts = _process_starts()
    assert starts
    unnamed = sorted({where for where, has_env in starts if not has_env and where not in OWN_FIXED_COMMANDS})
    assert unnamed == [], "start these with env=child_environment() or name them as a fixed command"
    stale = sorted(set(OWN_FIXED_COMMANDS) - {where for where, _ in starts})
    assert stale == []


@pytest.mark.parametrize(
    "where",
    [
        "pilot/system/platform_detect.py::run_command",
        "pilot/system/platform_detect.py::_settle_launch",
        "pilot/system/applications.py::_start_and_check",
        "pilot/system/pty_session.py::_spawn",
        "pilot/system/apt.py::_run",
        "pilot/agents/git_agent.py::_run_git",
        "pilot/system/dbus_client.py::call_dbus_method",
        "pilot/system/gnome.py::_run_gsettings",
        "pilot/system/code_exec.py::_direct_python",
        "pilot/system/code_exec.py::_direct_bash",
    ],
)
def test_the_step_paths_use_the_step_environment(where: str) -> None:
    file, function = where.split("::")
    source = (PILOT.parent / file).read_text(encoding="utf-8")
    tree = ast.parse(source)
    body = next(
        n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == function
    )
    assert "child_environment" in ast.get_source_segment(source, body)


def test_the_step_environment_keeps_the_persons_variables_and_drops_heliox_own_and_other_tasks() -> None:
    from pilot.security.child_env import child_environment

    startup = {
        "PATH": "/usr/bin",
        "HOME": "/home/p",
        "LANG": "en_GB.UTF-8",
        "HTTPS_PROXY": "http://proxy:3128",
        "SSH_AUTH_SOCK": "/tmp/agent",
        "JAVA_HOME": "/opt/java",
        "OPENAI_API_KEY": "sk-x",
        "GITHUB_TOKEN": "t",
        "HELIOX_TEST_ROOT": "/tmp/root",
        "EDITOR": "vim",
    }
    now = {**startup, "HF_HUB_OFFLINE": "1", "EDITOR": "nano"}  # Heliox's own later changes
    from pilot.security import child_env

    child_env._OVERLAYS.clear()
    child_env.overlay_set("OTHER_TASKS_VAR", "1", "interactive:task-b")
    child_env.overlay_set("MINE", "2", "interactive:task-a")
    child_env.overlay_set("MY_TOKEN", "z", "interactive:task-a")
    try:
        env = child_environment(now, startup=startup, task="interactive:task-a")
    finally:
        child_env._OVERLAYS.clear()
    assert {"PATH", "HOME", "LANG", "HTTPS_PROXY", "SSH_AUTH_SOCK", "JAVA_HOME", "MINE", "MY_TOKEN"} <= set(env)
    assert env["EDITOR"] == "vim"  # changed since start by Heliox: the person's own value
    for gone in ("OPENAI_API_KEY", "GITHUB_TOKEN", "HELIOX_TEST_ROOT", "HF_HUB_OFFLINE", "OTHER_TASKS_VAR"):
        assert gone not in env


# ── 3. Administrator rights ──


def _elevated(kind: ActionType) -> Action:
    params = (
        ShellCommandParams(command="apt", args=["update"], elevated=True)
        if kind == ActionType.SHELL_COMMAND
        else ShellScriptParams(script="apt update", elevated=True)
    )
    return Action(action_type=kind, target="t", parameters=params)


def _elevatable() -> list[ActionType]:
    from pilot.agents.planner import Planner

    kinds = []
    for kind in ActionType:
        try:
            params = Planner._parse_parameters(kind, {})
        except Exception:  # noqa: BLE001 - this action takes no parameters of its own
            continue
        if "elevated" in type(params).model_fields:
            kinds.append(kind)
    return kinds


def test_every_action_that_can_ask_for_administrator_rights_follows_the_rule(monkeypatch) -> None:
    from pilot.agents import request_match
    from pilot.system import platform_detect

    kinds = _elevatable()
    assert set(kinds) == {ActionType.SHELL_COMMAND, ActionType.SHELL_SCRIPT}
    gateway = AgentGateway(PilotConfig(), MagicMock())
    monkeypatch.setattr(platform_detect, "CURRENT_PLATFORM", platform_detect.Platform.LINUX)
    for kind in kinds:
        step = _elevated(kind)
        assert step.asks_every_time and "administrator rights" in step.asks_every_time_reason
        assert gateway.preview_denials([step], [InvocationSource.INTERACTIVE]) == []
        for source in (
            InvocationSource.VOICE,
            InvocationSource.AUTONOMOUS,
            InvocationSource.SELF_HEALING,
            InvocationSource.TRIGGER_STEPS,
            InvocationSource.MCP,
        ):
            assert gateway.preview_denials([step], [source]), (kind, source)
        plain = Action(action_type=kind, target="t", parameters=type(step.parameters)())
        assert request_match.repair_escalation([step], [plain]).rule == "repair_escalation"
    for platform in (platform_detect.Platform.WINDOWS, platform_detect.Platform.MACOS):
        monkeypatch.setattr(platform_detect, "CURRENT_PLATFORM", platform)
        for kind in kinds:
            assert gateway.preview_denials([_elevated(kind)], [InvocationSource.INTERACTIVE]), (kind, platform)


# ── 4. Terminal sessions ──


@pytest.fixture
def terminals(monkeypatch: pytest.MonkeyPatch):
    from pilot.system import pty_session

    class _Fake:
        def __init__(self) -> None:
            self.closed = False

        def is_alive(self) -> bool:
            return not self.closed

        def close(self) -> None:
            self.closed = True

        def interrupt(self) -> None:
            pass

    monkeypatch.setattr(pty_session, "supported", lambda: True)
    monkeypatch.setattr(pty_session, "PtySession", _Fake)
    pty_session.PtySessionManager._sessions.clear()
    pty_session.PtySessionManager._last_used.clear()
    yield pty_session.PtySessionManager
    pty_session.PtySessionManager._sessions.clear()
    pty_session.PtySessionManager._last_used.clear()


def test_a_terminal_session_belongs_to_the_task_and_source_that_opened_it(terminals) -> None:
    from pilot.system.pty_session import PtySessionRefused

    person = terminals.get_session("build", task="t1", source="interactive", now=0.0)
    assert terminals.get_session("build", task="t1", source="interactive", now=1.0) is person
    with pytest.raises(PtySessionRefused):
        terminals.get_session("build", task="job-7", source="autonomous", now=2.0)
    with pytest.raises(PtySessionRefused):
        terminals.get_session("build", task="t2", source="interactive", now=2.0)
    # The unnamed session is each owner's own.
    assert terminals.get_session(task="t1", source="interactive", now=3.0) is not terminals.get_session(
        task="job-7", source="autonomous", now=3.0
    )
    terminals.close_task("t1")
    assert person.closed
    late = terminals.get_session(task="job-7", source="autonomous", now=3.0 + terminals.IDLE_SECONDS + 1)
    assert late is not None and len(terminals._sessions) == 1


def test_every_call_that_opens_a_terminal_session_names_its_task_and_source() -> None:
    calls = []
    for path in PILOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "get_session":
                names = {k.arg for k in node.keywords}
                calls.append((path.name, {"task", "source"} <= names))
    assert calls and all(ok for _, ok in calls), calls


# ── 5. Heliox's own environment ──

# Start-up and Heliox's own code that writes the daemon's environment, with the reason. No step's code is here.
OWN_ENVIRONMENT_WRITES = {
    "pilot/real_folders.py::use_scratch_folders": "a scratch run or the test suite names its test root at start",
    "pilot/system/gpu_paths.py::prepare_gpu_libraries": "the graphics libraries of Heliox's own model runtime",
    "pilot/system/http_client.py::_scoped_proxy_env": "the configured proxy while a client is built, then put back",
    "pilot/system/kokoro_tts.py::use_cached_weights_offline": "Heliox's own speech model loads offline",
    "pilot/system/kokoro_tts.py::_allow_fetching_missing_voice": "Heliox's own speech model may fetch a voice",
    "pilot/system/run_record.py::RunRecord.__init__": "reads and removes the previous run's exit at start",
    "pilot/system/voice.py::_ContinuousRecorder._open_capture": "Heliox's own microphone input on Linux",
}
_ENV_WRITERS = {"pop", "update", "setdefault", "clear", "__setitem__", "__delitem__", "popitem"}


def _is_environ(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "environ" and getattr(node.value, "id", "") == "os"


def _environment_writes() -> list[str]:
    found: list[str] = []
    for path in sorted(PILOT.rglob("*.py")):
        rel = path.relative_to(PILOT.parent).as_posix()

        def walk(node: ast.AST, names: list[str], rel: str = rel) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    walk(child, [*names, child.name])
                    continue
                hit = False
                if isinstance(child, (ast.Assign, ast.AugAssign, ast.Delete)):
                    targets = child.targets if isinstance(child, (ast.Assign, ast.Delete)) else [child.target]
                    hit = any(isinstance(t, ast.Subscript) and _is_environ(t.value) for t in targets)
                if isinstance(child, ast.Call):
                    func = child.func
                    if isinstance(func, ast.Attribute) and func.attr in _ENV_WRITERS and _is_environ(func.value):
                        hit = True
                    if isinstance(func, ast.Attribute) and func.attr in {"putenv", "unsetenv"}:
                        hit = getattr(func.value, "id", "") == "os"
                if hit:
                    found.append(f"{rel}::{'.'.join(names) or '<module>'}")
                walk(child, names)

        walk(ast.parse(path.read_text(encoding="utf-8")), [])
    return found


def test_no_step_writes_the_daemons_own_environment() -> None:
    writes = set(_environment_writes())
    assert writes - set(OWN_ENVIRONMENT_WRITES) == set(), "a step's variables go in its overlay (child_env)"
    assert set(OWN_ENVIRONMENT_WRITES) - writes == set()


def _child_has(name: str, value: str) -> bool:
    from pilot.security.child_env import child_environment

    return child_environment().get(name) == value


@pytest.mark.asyncio
async def test_env_set_lives_in_the_overlay_and_reaches_only_its_own_sessions_processes() -> None:
    import os

    from pilot.intelligence.experience import experience_scope
    from pilot.security import child_env
    from pilot.system import environment

    child_env._OVERLAYS.clear()
    try:
        with experience_scope(session_id="chat-1", task_id="t1"):
            said = await environment.env_set("MY_SETTING", "on")
            assert "(session only)" in said
            assert _child_has("MY_SETTING", "on")
            assert (await environment.env_get("MY_SETTING")) == "MY_SETTING=on"
        assert "MY_SETTING" not in os.environ
        with experience_scope(session_id="chat-2", task_id="t2"):
            assert not _child_has("MY_SETTING", "on")
    finally:
        child_env._OVERLAYS.clear()


@pytest.mark.asyncio
async def test_env_get_and_env_list_leave_out_secrets_and_heliox_own(monkeypatch) -> None:
    from pilot.system import environment

    seen = {"HOME": "/home/p", "OPENAI_API_KEY": "sk-x", "HELIOX_TEST_ROOT": "/t"}
    monkeypatch.setattr("pilot.security.child_env._STARTUP", dict(seen))
    monkeypatch.setattr("pilot.security.child_env.os.environ", dict(seen))
    assert "not shown" in await environment.env_get("OPENAI_API_KEY")
    listed = await environment.env_list()
    assert "HOME=/home/p" in listed and "sk-x" not in listed and "HELIOX_TEST_ROOT" not in listed


@pytest.mark.parametrize(
    "name",
    ["LD_PRELOAD", "DYLD_INSERT_LIBRARIES", "PYTHONPATH", "NODE_OPTIONS", "BASH_ENV", "PROMPT_COMMAND",
     "GIT_SSH_COMMAND", "GIT_ASKPASS", "GIT_CONFIG_COUNT", "HTTPS_PROXY", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"],
)  # fmt: skip
def test_a_variable_that_steers_later_programs_asks_every_time_and_says_what_it_changes(name: str) -> None:
    from pilot.actions import EnvParams

    step = Action(action_type=ActionType.ENV_SET, target=name, parameters=EnvParams(name=name, value="x"))
    assert step.asks_every_time and step.permission_tier >= PermissionTier.SYSTEM_MODIFY
    assert "it changes" in step.asks_every_time_reason


def test_the_daemons_proxy_comes_from_its_start_or_its_settings_never_from_later_changes(monkeypatch) -> None:
    from types import SimpleNamespace

    from pilot.system.http_client import proxy_for

    monkeypatch.setattr("pilot.security.child_env._STARTUP", {"HTTPS_PROXY": "http://start:3128"})
    monkeypatch.setenv("HTTPS_PROXY", "http://later:9999")
    plain = SimpleNamespace(proxy=SimpleNamespace(http=None, https=None, no_proxy=None))
    assert proxy_for(plain, "https", "example.com") == "http://start:3128"
    configured = SimpleNamespace(proxy=SimpleNamespace(http=None, https="http://set:8080", no_proxy=None))
    assert proxy_for(configured, "https", "example.com") == "http://set:8080"
