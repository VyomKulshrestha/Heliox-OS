"""Action validator — enforces schema compliance and parameter safety.

Every action from the Planner must pass through this validator before
reaching the Executor. Malformed or dangerous actions are rejected entirely.

Updated for the expanded action set with cross-platform support.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

from pilot.actions import (
    Action,
    ActionPlan,
    ActionType,
    DBusParams,
    DownloadParams,
    FileParams,
    GitParams,
    GitResolveParams,
    GnomeSettingParams,
    LogAnalyzeParams,
    NotifyParams,
    OpenApplicationParams,
    OpenUrlParams,
    PackageParams,
    RegistryParams,
    ScheduleParams,
    ServiceParams,
    ShellCommandParams,
    ShellScriptParams,
    SkillRunParams,
    SshCommandParams,
    SshScriptParams,
    WasmCallParams,
)
from pilot.security.sanitizer import SanitizationError, Sanitizer

if TYPE_CHECKING:
    from pilot.config import PilotConfig

logger = logging.getLogger("pilot.security.validator")


def heliox_private_dirs() -> tuple[Path, ...]:
    """Folders holding Heliox's configuration, auth tokens, MCP server list, undo copies, receipts and timeline."""
    from pilot.config import CONFIG_DIR, DATA_DIR, RUNTIME_DIR

    return (CONFIG_DIR, RUNTIME_DIR, DATA_DIR / "undo", DATA_DIR / "receipts", DATA_DIR / "timeline")


def inside_heliox_private_dirs(path: str) -> bool:
    """True when ``path`` resolves into a folder that actions must never read or change."""
    if not path:
        return False
    from pilot.security.path_rules import path_within

    try:
        resolved = os.path.realpath(os.path.expanduser(path))
    except (OSError, ValueError):
        return False
    for root in heliox_private_dirs():
        try:
            base = os.path.realpath(str(root))
        except (OSError, ValueError):
            continue
        if path_within(resolved, base):  # case-insensitive on Windows and macOS, as their file systems are
            return True
    return False


class ValidationError(Exception):
    def __init__(self, action_index: int, message: str) -> None:
        self.action_index = action_index
        super().__init__(f"Action [{action_index}]: {message}")


# Action types that don't need a target field
NO_TARGET_REQUIRED = {
    ActionType.OPEN_URL,
    ActionType.OPEN_APPLICATION,
    ActionType.NOTIFY,
    ActionType.REQUEST_HUMAN_HELP,
    ActionType.PACKAGE_UPDATE,
    ActionType.SHELL_COMMAND,
    ActionType.SHELL_SCRIPT,
    ActionType.PROCESS_LIST,
    ActionType.PROCESS_KILL,
    ActionType.PROCESS_INFO,
    ActionType.CLIPBOARD_READ,
    ActionType.CLIPBOARD_WRITE,
    ActionType.SYSTEM_INFO,
    ActionType.DISK_USAGE,
    ActionType.MEMORY_USAGE,
    ActionType.CPU_USAGE,
    ActionType.NETWORK_INFO,
    ActionType.BATTERY_INFO,
    ActionType.POWER_SHUTDOWN,
    ActionType.POWER_RESTART,
    ActionType.POWER_SLEEP,
    ActionType.POWER_LOCK,
    ActionType.POWER_LOGOUT,
    ActionType.SCHEDULE_CREATE,
    ActionType.SCHEDULE_LIST,
    ActionType.SCHEDULE_DELETE,
    ActionType.ENV_GET,
    ActionType.ENV_SET,
    ActionType.ENV_LIST,
    ActionType.WINDOW_LIST,
    ActionType.WINDOW_FOCUS,
    ActionType.WINDOW_CLOSE,
    ActionType.WINDOW_MINIMIZE,
    ActionType.WINDOW_MAXIMIZE,
    ActionType.VOLUME_GET,
    ActionType.VOLUME_SET,
    ActionType.VOLUME_MUTE,
    ActionType.BRIGHTNESS_GET,
    ActionType.BRIGHTNESS_SET,
    ActionType.SCREENSHOT,
    ActionType.WIFI_LIST,
    ActionType.WIFI_CONNECT,
    ActionType.WIFI_DISCONNECT,
    ActionType.DISK_LIST,
    ActionType.DISK_MOUNT,
    ActionType.DISK_UNMOUNT,
    ActionType.USER_LIST,
    ActionType.USER_INFO,
    ActionType.DOWNLOAD_FILE,
    ActionType.REGISTRY_READ,
    ActionType.REGISTRY_WRITE,
    ActionType.LOG_ANALYZE,
    # Tier 1: Game Changers
    ActionType.MOUSE_CLICK,
    ActionType.MOUSE_DOUBLE_CLICK,
    ActionType.MOUSE_RIGHT_CLICK,
    ActionType.MOUSE_MOVE,
    ActionType.MOUSE_DRAG,
    ActionType.MOUSE_SCROLL,
    ActionType.MOUSE_POSITION,
    ActionType.KEYBOARD_TYPE,
    ActionType.KEYBOARD_PRESS,
    ActionType.KEYBOARD_HOTKEY,
    ActionType.KEYBOARD_HOLD,
    ActionType.SCREEN_OCR,
    ActionType.SCREEN_FIND_TEXT,
    ActionType.SCREEN_ANALYZE,
    ActionType.SCREEN_ELEMENT_MAP,
    ActionType.SCREEN_ACCESSIBILITY_SNAPSHOT,
    ActionType.BROWSER_NAVIGATE,
    ActionType.BROWSER_CLICK,
    ActionType.BROWSER_CLICK_TEXT,
    ActionType.BROWSER_TYPE,
    ActionType.BROWSER_SELECT,
    ActionType.BROWSER_HOVER,
    ActionType.BROWSER_SCROLL,
    ActionType.BROWSER_EXTRACT,
    ActionType.BROWSER_EXTRACT_TABLE,
    ActionType.BROWSER_EXTRACT_LINKS,
    ActionType.BROWSER_EXECUTE_JS,
    ActionType.BROWSER_SCREENSHOT,
    ActionType.BROWSER_FILL_FORM,
    ActionType.BROWSER_NEW_TAB,
    ActionType.BROWSER_CLOSE_TAB,
    ActionType.BROWSER_LIST_TABS,
    ActionType.BROWSER_SWITCH_TAB,
    ActionType.BROWSER_BACK,
    ActionType.BROWSER_FORWARD,
    ActionType.BROWSER_REFRESH,
    ActionType.BROWSER_WAIT,
    ActionType.BROWSER_CLOSE,
    ActionType.BROWSER_PAGE_INFO,
    ActionType.BROWSER_SNAPSHOT,
    ActionType.TRIGGER_CREATE,
    ActionType.TRIGGER_LIST,
    ActionType.TRIGGER_DELETE,
    ActionType.TRIGGER_START,
    ActionType.TRIGGER_STOP,
    # Tier 2: Massive Multipliers
    ActionType.CODE_EXECUTE,
    ActionType.CODE_GENERATE_AND_RUN,
    ActionType.FILE_PARSE,
    ActionType.FILE_SEARCH_CONTENT,
    ActionType.API_REQUEST,
    ActionType.API_GITHUB,
    ActionType.API_SEND_EMAIL,
    ActionType.API_WEBHOOK,
    ActionType.API_SLACK,
    ActionType.API_DISCORD,
    ActionType.API_SCRAPE,
    ActionType.SKILL_RUN,
    # SSH remote exec is parameter-driven (host alias)
    ActionType.SSH_COMMAND,
    ActionType.SSH_SCRIPT,
    ActionType.GIT_RESOLVE,
    ActionType.GIT_STATUS,
    ActionType.GIT_DIFF,
    ActionType.GIT_LOG,
    ActionType.GIT_BRANCH,
    ActionType.GIT_STAGE,
    ActionType.GIT_COMMIT,
    ActionType.GIT_PUSH,
    ActionType.WASM_CALL,
    ActionType.PLUGIN_CALL,
    ActionType.MCP_LIST_TOOLS,
    ActionType.MCP_CALL_TOOL,
}

# File action types
FILE_ACTION_TYPES = {
    ActionType.FILE_READ,
    ActionType.FILE_WRITE,
    ActionType.FILE_DELETE,
    ActionType.FILE_MOVE,
    ActionType.FILE_COPY,
    ActionType.FILE_LIST,
    ActionType.FILE_SEARCH,
    ActionType.DIRECTORY_SUMMARY,
    ActionType.DIRECTORY_SIZE,
    ActionType.FILE_HASH,
    ActionType.FILE_COMPARE,
    ActionType.FILE_PERMISSIONS,
}


class ActionValidator:
    """Validates action plans against security constraints."""

    def __init__(self, config: PilotConfig) -> None:
        self._config = config
        self._sanitizer = Sanitizer(config)

    def validate_plan(self, plan: ActionPlan) -> list[str]:
        """Validate all actions in a plan. Returns list of error messages (empty if valid)."""
        errors: list[str] = []
        for i, action in enumerate(plan.actions):
            try:
                self.validate_action(action, i)
            except (ValidationError, SanitizationError) as e:
                errors.append(str(e))
        return errors

    def validate_action(self, action: Action, index: int = 0) -> None:
        """Validate a single action. Raises ValidationError on failure."""
        self._validate_target(action, index)
        self._validate_parameters(action, index)
        self._validate_root_requirement(action, index)
        self._validate_restrictions(action, index)

    def _validate_target(self, action: Action, idx: int) -> None:
        if action.action_type not in NO_TARGET_REQUIRED and (not action.target or not action.target.strip()):
            raise ValidationError(idx, "Empty target")

        if action.action_type in FILE_ACTION_TYPES:
            self._sanitizer.validate_path(action.target, idx)

    def _validate_parameters(self, action: Action, idx: int) -> None:
        params = action.parameters

        if isinstance(params, FileParams):
            self._sanitizer.validate_path(params.path, idx)
            if params.destination:
                self._sanitizer.validate_path(params.destination, idx)

        elif isinstance(params, GitResolveParams):
            self._sanitizer.validate_path(params.path, idx)

        elif isinstance(params, GitParams):
            self._sanitizer.validate_path(params.repo_path, idx)
            for file_path in params.files:
                self._sanitizer.validate_path(file_path, idx)

        elif isinstance(params, PackageParams):
            self._sanitizer.validate_package_name(params.name, idx)

        elif isinstance(params, ServiceParams):
            self._sanitizer.validate_service_name(params.name, idx)

        elif isinstance(params, GnomeSettingParams):
            self._sanitizer.validate_gsettings_schema(params.schema_id, idx)
            self._sanitizer.validate_gsettings_key(params.key, idx)

        elif isinstance(params, ShellCommandParams):
            self._sanitizer.validate_shell_command(params.command, params.args, idx)
            from pilot.security.sanitizer import ELEVATED_COMMANDS

            if params.command in ELEVATED_COMMANDS:
                if not action.destructive and not action.requires_root:
                    raise ValidationError(idx, f"Elevated command '{params.command}' requires destructive or root flag")

            dangerous_reason = self._sanitizer.check_dangerous_arguments(params.command, params.args)
            if dangerous_reason:
                logger.warning(
                    "Action [%d]: dangerous argument pattern detected (%s) — escalating to irreversible",
                    idx,
                    dangerous_reason,
                )
                action.dangerous_flags.append(dangerous_reason)

        elif isinstance(params, ShellScriptParams):
            # Scripts get validated more loosely — they're inherently powerful
            if not params.script or not params.script.strip():
                raise ValidationError(idx, "Empty script")

        elif isinstance(params, (SshCommandParams, SshScriptParams)):
            if not params.host or not params.host.strip():
                raise ValidationError(idx, "Empty SSH host alias")
            if isinstance(params, SshCommandParams) and (not params.command or not params.command.strip()):
                raise ValidationError(idx, "Empty SSH command")
            if isinstance(params, SshScriptParams) and (not params.script or not params.script.strip()):
                raise ValidationError(idx, "Empty SSH script")

        elif isinstance(params, DBusParams):
            self._sanitizer.validate_dbus_params(params, idx)

        elif isinstance(params, OpenUrlParams):
            self._sanitizer.validate_url(params.url, idx)

        elif isinstance(params, DownloadParams):
            self._sanitizer.validate_url(params.url, idx)
            self._sanitizer.validate_path(params.output_path, idx)

        elif isinstance(params, RegistryParams):
            if not params.key_path:
                raise ValidationError(idx, "Empty registry key_path")

        elif isinstance(params, LogAnalyzeParams):
            if params.log_path:
                import os

                # Validate path safety only if it actually represents a file path rather than a category name
                if "/" in params.log_path or "\\" in params.log_path or os.path.isabs(params.log_path):
                    self._sanitizer.validate_path(params.log_path, idx)

        elif isinstance(params, ScheduleParams):
            if action.action_type == ActionType.SCHEDULE_CREATE:
                from pilot.system.scheduler import schedule_refusal

                refused = schedule_refusal(params.name, params.command, params.schedule)
                if refused:
                    raise ValidationError(idx, refused)
                self._validate_scheduled_command(action, idx)

        elif isinstance(params, SkillRunParams):
            if not params.skill_id or not params.skill_id.strip():
                raise ValidationError(idx, "skill_run requires non-empty skill_id")

        elif isinstance(params, (OpenApplicationParams, NotifyParams)):
            pass

        elif isinstance(params, WasmCallParams):
            if not params.tool and not action.target:
                raise ValidationError(idx, "WASM call requires a tool name")

    def _validate_scheduled_command(self, action: Action, idx: int) -> None:
        """The rules of a shell command run now that hold for a command the system runs later: the person's blocked
        commands, the flag an elevated command needs, and the dangerous arguments that mark a step irreversible."""
        from pilot.security.sanitizer import ELEVATED_COMMANDS
        from pilot.system.schedule_form import blocked_refusal, program_names, split_command
        from pilot.system.scheduler import on_windows

        command = action.parameters.command  # type: ignore[union-attr]
        refused = blocked_refusal(command, self._config.restrictions.blocked_commands, windows=on_windows())
        if refused:
            raise ValidationError(idx, refused)
        program, *args = split_command(command, windows=on_windows())
        elevated = program_names(program) & ELEVATED_COMMANDS
        if elevated and not action.destructive and not action.requires_root:
            raise ValidationError(idx, f"Elevated command '{min(elevated)}' requires destructive or root flag")
        words = [word for arg in args for word in arg.split()] if on_windows() else args
        dangerous = self._sanitizer.check_dangerous_arguments(min(elevated, default=program), words)
        if dangerous:
            action.dangerous_flags.append(dangerous)

    def _validate_root_requirement(self, action: Action, idx: int) -> None:
        if action.requires_root and not self._config.security.root_enabled:
            raise ValidationError(
                idx,
                "Action requires root but root access is disabled. Enable it in settings first.",
            )

    def _validate_restrictions(self, action: Action, idx: int) -> None:  # noqa: C901
        restrictions = self._config.restrictions

        candidates: tuple[str | None, ...] = ()
        if isinstance(action.parameters, (FileParams, GitResolveParams)):
            candidates = (action.parameters.path, getattr(action.parameters, "destination", None))
        elif action.action_type in {ActionType.BROWSER_NAVIGATE, ActionType.BROWSER_NEW_TAB}:
            # A browser step that opens a local file reads it as file_read does, under the same rules.
            candidates = (browser_file_path(str(getattr(action.parameters, "url", "") or "")),)
            if candidates[0] and candidates[0].replace("\\", "/").startswith("//"):
                raise ValidationError(
                    idx, "The browser opens files on this computer only, not files shared from another computer"
                )
        if any(candidates):
            # Built in, whatever the user's restrictions say: config.toml holds the
            # daemon auth token and mcp_servers.json decides which programs may run.
            for candidate in candidates:
                if candidate and inside_heliox_private_dirs(candidate):
                    raise ValidationError(
                        idx,
                        f"{candidate} is inside Heliox's own configuration or runtime folder, "
                        "which actions may not read or change",
                    )

            from pilot.security.path_rules import path_within, resolved

            # Both the path and the destination: a copy or move into a protected folder changes it as much as a write.
            # "~" is expanded on both sides, as the setup wizard and settings invite "~/Documents/private": without
            # it the folder resolved against the daemon's working folder and an absolute path never matched.
            for candidate in candidates:
                if not candidate:
                    continue
                try:
                    resolved_path = resolved(candidate)
                except Exception:
                    resolved_path = candidate

                for protected in restrictions.protected_folders:
                    try:
                        resolved_protected = resolved(protected)
                    except Exception:
                        resolved_protected = protected

                    if path_within(resolved_path, resolved_protected):
                        raise ValidationError(idx, f"Path {candidate} is in protected folder {protected}")

        if isinstance(action.parameters, PackageParams) and action.action_type == ActionType.PACKAGE_REMOVE:
            # Ignoring case, and on Windows a winget id and the name after its last dot are the same package:
            # "firefox" must not slip past a protected "Mozilla.Firefox" (pilot.security.package_names).
            from pilot.security.package_names import is_protected

            if is_protected(action.parameters.name, list(restrictions.protected_packages)):
                raise ValidationError(
                    idx,
                    f"Package '{action.parameters.name}' is protected and cannot be removed",
                )

        if isinstance(action.parameters, ShellCommandParams):
            if action.parameters.command in restrictions.blocked_commands:
                raise ValidationError(idx, f"Command '{action.parameters.command}' is blocked by policy")


def browser_file_path(url: str) -> str | None:
    """The local path a browser step's file: address opens, or None for any other address."""
    import re
    from urllib.parse import unquote, urlsplit
    from urllib.request import url2pathname

    text = url.strip()
    if not re.match(r"^file:", text, re.I):
        return None
    parts = urlsplit(text)
    path = url2pathname(parts.path) if parts.path else ""
    if parts.netloc and parts.netloc.lower() != "localhost":
        path = f"//{parts.netloc}{unquote(parts.path)}"  # a file on another computer's share
    return path or None
