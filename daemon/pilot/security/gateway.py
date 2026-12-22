"""Agent Gateway — source-scoped permissions for shell/browsing/system-control.

Motivated by a real gap: `PermissionChecker` (permissions.py) applies the
same global tier policy no matter where a plan came from, and
`DestructiveCriticAgent` only runs inside server.py's interactive `execute`
RPC handler, before `Executor.execute()` is ever called. Any caller that
reaches `Executor.execute()` a different way — most importantly
`autonomous_submit`'s fire-and-forget background jobs — never passes
through the critic at all. Combined with browser actions previously being
mis-tiered to always-safe (see actions.py's retiered ALWAYS_SAFE set), an
autonomous job could drive the browser with zero confirmation, zero critic
review, and zero audit trail.

This module adds a second, orthogonal gate that sits ALONGSIDE
`PermissionChecker`, never replacing it: `AgentGateway.authorize()` is
called first in `Executor.execute()`, and both it and the existing
`plan_allowed()` check must pass. The gateway can only add denials on top
of the existing tier logic, never relax it.

Scoping model: a small set of source-based profiles (interactive,
autonomous, web_agent, voice, gesture) define an enforced FLOOR per
ActionFamily (shell/browsing/system_control/other). A caller may attach an
optional `TaskScopeOverride` that can only NARROW that floor further, never
widen it — see `resolve_effective_profile()`.
"""

from __future__ import annotations

import logging
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Callable, Iterator

from pydantic import BaseModel, Field

from pilot.actions import ActionType, PermissionTier
from pilot.security.run_rules import (
    BACKGROUND_DENIED_READS,
    BACKGROUND_DENIED_RUNS,
    counts_as,
    opens_a_command,
    refused_everywhere,
    refused_for_source,
)

if TYPE_CHECKING:
    from pilot.actions import ActionPlan
    from pilot.agents.destructive_critic import DestructiveCriticAgent
    from pilot.config import PilotConfig
    from pilot.security.gateway_audit import AgentGatewayAuditStore
    from pilot.security.permissions import PermissionChecker

# Input into whatever program is in front: typing, key presses, clicks and drags. A job no person started never sends
# it (typing into a terminal is a command by another road); it runs in the background only as a trigger's stored step
# the person approved (the "trigger_steps" source).
DESKTOP_INPUT: tuple[str, ...] = tuple(
    sorted(
        kind.value
        for kind in (
            ActionType.KEYBOARD_TYPE,
            ActionType.KEYBOARD_PRESS,
            ActionType.KEYBOARD_HOTKEY,
            ActionType.KEYBOARD_HOLD,
            ActionType.MOUSE_CLICK,
            ActionType.MOUSE_DOUBLE_CLICK,
            ActionType.MOUSE_RIGHT_CLICK,
            ActionType.MOUSE_DRAG,
        )
    )
)

# Sentinel action_index for a plan-level (not per-action) audit row, e.g. the
# critic verdict, which evaluates the whole plan rather than one action.
PLAN_LEVEL_AUDIT_INDEX = -1

logger = logging.getLogger("pilot.security.gateway")

_critic_already_reviewed_context: ContextVar[bool] = ContextVar(
    "heliox_critic_already_reviewed",
    default=False,
)


@contextmanager
def mark_critic_already_reviewed() -> Iterator[None]:
    """Keep nested specialist execution from reviewing one plan twice."""

    token = _critic_already_reviewed_context.set(True)
    try:
        yield
    finally:
        _critic_already_reviewed_context.reset(token)


class InvocationSource(StrEnum):
    """Where a plan being executed originated from. Threaded through
    `Executor.execute()` rather than stored on `Action`/`ActionPlan` itself,
    to avoid touching the ~150 existing action-dispatch call sites.

    Values matching a specialist agent are deliberately identical to that
    agent's `AgentRole.value` (see `pilot.agents.base_agent.AgentRole`) so
    `BaseAgent.get_invocation_source()` can derive one from the other with
    a single `InvocationSource(self.role.value)` — one canonical name per
    agent, not two enums drifting independently."""

    INTERACTIVE = "interactive"
    AUTONOMOUS = "autonomous"
    WEB_AGENT = "web_agent"
    VOICE = "voice"
    GESTURE = "gesture"
    NEURAL = "neural"
    MCP = "mcp"
    SELF_HEALING = "self_healing"
    # A trigger's stored steps, fixed and approved when the person made the trigger (pilot.system.triggers).
    TRIGGER_STEPS = "trigger_steps"
    # Per-specialist-agent sources — see docs/SECURITY_DESIGN.md's Agent Gateway section
    # for why these were added: previously only web_agent/autonomous/voice/
    # gesture/self_healing were ever explicitly declared, so ~20 other
    # sub-agent call sites (SystemAgent, CodeAgent, CommunicationAgent,
    # ForensicsAgent, etc.) silently fell through to the unrestricted
    # "interactive" floor regardless of which specialist agent actually
    # issued the action.
    SYSTEM_AGENT = "system_agent"
    SSH_AGENT = "ssh_agent"
    CODE_AGENT = "code_agent"
    MONITOR_AGENT = "monitor_agent"
    COMMUNICATION_AGENT = "comm_agent"
    RSS_AGENT = "rss_agent"
    CALENDAR_AGENT = "calendar_agent"
    FORENSICS_AGENT = "forensics_agent"
    SEMANTIC_SEARCH_AGENT = "semantic_search_agent"
    FILE_AGENT = "file_agent"
    PACKAGE_AGENT = "package_agent"
    SERVICE_AGENT = "service_agent"
    DESKTOP_AGENT = "desktop_agent"
    AUTOMATION_AGENT = "automation_agent"
    INTEGRATION_AGENT = "integration_agent"
    VISION_AGENT = "vision_agent"
    PLUGIN_RUNTIME_AGENT = "plugin_runtime_agent"
    NETWORK_AGENT = "network_agent"
    GIT_AGENT = "git_agent"
    # A job the person started from a paired phone (pilot.security.source_scope.JobOrigin.PHONE).
    PHONE = "phone"
    # A plan that reached the gateway without saying where it came from: every step is refused (``profile_for``).
    UNKNOWN = "unknown"


class ActionFamily(StrEnum):
    SHELL = "shell"
    BROWSING = "browsing"
    SYSTEM_CONTROL = "system_control"
    OTHER = "other"


# ── Action-type family groupings ──
# These are the gateway's own classification, distinct from actions.py's
# tier-oriented sets (READ_ONLY_ACTIONS/DESTRUCTIVE_ACTIONS/etc.) — a family
# groups *what kind of surface* an action touches, not how risky it is.

SHELL_ACTIONS: set[ActionType] = {
    ActionType.SHELL_COMMAND,
    ActionType.SHELL_SCRIPT,
    ActionType.PTY_EXEC,
    ActionType.CODE_EXECUTE,
    ActionType.CODE_GENERATE_AND_RUN,
    ActionType.SSH_COMMAND,
    ActionType.SSH_SCRIPT,
}

BROWSING_ACTIONS: set[ActionType] = {
    *(action for action in ActionType if action.value.startswith("browser_")),
    ActionType.API_REQUEST,
    ActionType.API_GITHUB,
    ActionType.API_SCRAPE,
}

SYSTEM_CONTROL_ACTIONS: set[ActionType] = {
    ActionType.MOUSE_CLICK,
    ActionType.MOUSE_DOUBLE_CLICK,
    ActionType.MOUSE_RIGHT_CLICK,
    ActionType.MOUSE_MOVE,
    ActionType.MOUSE_DRAG,
    ActionType.MOUSE_SCROLL,
    ActionType.KEYBOARD_TYPE,
    ActionType.KEYBOARD_PRESS,
    ActionType.KEYBOARD_HOTKEY,
    ActionType.KEYBOARD_HOLD,
    ActionType.PROCESS_KILL,
    ActionType.FILE_DELETE,
    ActionType.FILE_PERMISSIONS,
    ActionType.SERVICE_START,
    ActionType.SERVICE_STOP,
    ActionType.SERVICE_RESTART,
    ActionType.SERVICE_ENABLE,
    ActionType.SERVICE_DISABLE,
    ActionType.POWER_SHUTDOWN,
    ActionType.POWER_RESTART,
    ActionType.POWER_LOGOUT,
    ActionType.WIFI_CONNECT,
    ActionType.WIFI_DISCONNECT,
    ActionType.DISK_MOUNT,
    ActionType.DISK_UNMOUNT,
    ActionType.REGISTRY_WRITE,
    ActionType.WINDOW_CLOSE,
}


def action_family(action_type: ActionType) -> ActionFamily:
    if action_type in SHELL_ACTIONS:
        return ActionFamily.SHELL
    if action_type in BROWSING_ACTIONS:
        return ActionFamily.BROWSING
    if action_type in SYSTEM_CONTROL_ACTIONS:
        return ActionFamily.SYSTEM_CONTROL
    return ActionFamily.OTHER


@dataclass
class SourceProfile:
    """The enforced floor for one InvocationSource: a per-family tier
    ceiling, an explicit deny list, and whether root/Tier-4 actions are
    reachable at all (independent of the per-family tier ceiling, since a
    ceiling of ROOT_CRITICAL would otherwise implicitly allow root).

    Defaults fail closed: a profile that does not say otherwise is read-only
    with root denied, and a family missing from ``max_tier`` is treated as
    READ_ONLY when a plan is checked."""

    max_tier: dict[str, int] = field(
        default_factory=lambda: {f.value: int(PermissionTier.READ_ONLY) for f in ActionFamily}
    )
    deny_action_types: list[str] = field(default_factory=list)
    allow_root: bool = False


DEFAULT_SOURCE_PROFILES: dict[str, SourceProfile] = {
    # Strict no-op floor — interactive traffic already goes through
    # PermissionChecker's tier/confirmation gate and (for Tier 3/4 plans)
    # the critic; the gateway must not add any additional restriction here.
    "interactive": SourceProfile(
        max_tier={f.value: int(PermissionTier.ROOT_CRITICAL) for f in ActionFamily},
        allow_root=True,
    ),
    "autonomous": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.SYSTEM_MODIFY),
            ActionFamily.BROWSING.value: int(PermissionTier.SYSTEM_MODIFY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.USER_WRITE),
            ActionFamily.OTHER.value: int(PermissionTier.SYSTEM_MODIFY),
        },
        # A job no person started (pilot.security.source_scope.JobOrigin.STRICT) plans from text Heliox read. It never
        # reads the screen, the clipboard or the environment (pilot.security.run_rules.BACKGROUND_READS), never takes a
        # picture of the screen, never sends desktop input (DESKTOP_INPUT), never runs a command or code nothing
        # isolates and never leaves one for the system to run later (CODE_RUNNERS). Those run in the background only as
        # a trigger's stored steps made by a request that may run them itself ("trigger_steps").
        deny_action_types=sorted(
            {"browser_execute_js", "power_shutdown", "power_restart", "registry_write", "screenshot"}
            | set(BACKGROUND_DENIED_READS)
            | set(BACKGROUND_DENIED_RUNS)
            | set(DESKTOP_INPUT)
        ),
        allow_root=False,
    ),
    # A trigger's stored steps. A fire always runs them narrowed by the scope of whoever made the trigger
    # (Trigger.created_scope, or the narrowest one for a trigger stored without it), and they were judged as that
    # creator's own when the trigger was made, so this profile adds only that no stored step runs as root.
    "trigger_steps": SourceProfile(
        max_tier={f.value: int(PermissionTier.DESTRUCTIVE) for f in ActionFamily},
        allow_root=False,
    ),
    "web_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.SYSTEM_MODIFY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.OTHER.value: int(PermissionTier.USER_WRITE),
        },
        deny_action_types=["browser_execute_js"],
        allow_root=False,
    ),
    # A request from a paired phone: the voice ceilings (nothing destructive), and none of the reads that only make
    # sense for someone at the computer (FIXED_DENIALS["phone"]).
    "phone": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.USER_WRITE),
            ActionFamily.BROWSING.value: int(PermissionTier.USER_WRITE),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.USER_WRITE),
            ActionFamily.OTHER.value: int(PermissionTier.SYSTEM_MODIFY),
        },
        deny_action_types=sorted(set(BACKGROUND_DENIED_READS) | {"dbus_call", "schedule_create"}),
        allow_root=False,
    ),
    "voice": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.USER_WRITE),
            ActionFamily.BROWSING.value: int(PermissionTier.USER_WRITE),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.USER_WRITE),
            ActionFamily.OTHER.value: int(PermissionTier.SYSTEM_MODIFY),
        },
        allow_root=False,
    ),
    "gesture": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.SYSTEM_MODIFY),
            ActionFamily.OTHER.value: int(PermissionTier.USER_WRITE),
        },
        allow_root=False,
    ),
    # Neural input releases only the exact Tier-0/1 action types compiled in
    # pilot.neural.goals. The exhaustive deny-list prevents a routing bug or
    # newly added action type from inheriting this profile's family ceiling.
    "neural": SourceProfile(
        max_tier={family.value: int(PermissionTier.USER_WRITE) for family in ActionFamily},
        deny_action_types=[
            action.value
            for action in ActionType
            if action
            not in {
                ActionType.SYSTEM_INFO,
                ActionType.CPU_USAGE,
                ActionType.MEMORY_USAGE,
                ActionType.DISK_USAGE,
                ActionType.NETWORK_INFO,
                ActionType.BATTERY_INFO,
                ActionType.PROCESS_LIST,
                ActionType.WINDOW_LIST,
                ActionType.VOLUME_GET,
                ActionType.OPEN_APPLICATION,
                ActionType.NOTIFY,
            }
        ],
        allow_root=False,
    ),
    # Local MCP is an authenticated automation ingress, not a second UI.
    # Every submitted action is separately forced through the visible UI
    # approval gate by PilotServer. This ceiling also makes several classes
    # of action unreachable even if a future planner or adapter regresses.
    "mcp": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.USER_WRITE),
            ActionFamily.BROWSING.value: int(PermissionTier.USER_WRITE),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.USER_WRITE),
            ActionFamily.OTHER.value: int(PermissionTier.SYSTEM_MODIFY),
        },
        deny_action_types=[
            "browser_execute_js",
            "power_shutdown",
            "power_restart",
            "power_logout",
            "registry_write",
        ],
        allow_root=False,
    ),
    # AutonomousHealingEngine's own tiered check (see agents/autonomous_healing.py)
    # already restricts auto-exec-without-confirmation to low-tier/reversible
    # plans -- this ceiling is the second, independent gate that also covers
    # its propose-and-wait-for-confirmation branch, so it must stay wide
    # enough to reach genuinely useful remediation actions (kill a runaway
    # process, restart a stuck service, clear temp files) once a human has
    # approved them, while still permanently denying the handful of action
    # types that could never be a legitimate health remediation.
    "self_healing": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.SYSTEM_MODIFY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.DESTRUCTIVE),
            ActionFamily.OTHER.value: int(PermissionTier.SYSTEM_MODIFY),
        },
        # A health alert is a background job: the same reads, runs and desktop input are refused as for "autonomous".
        deny_action_types=sorted(
            {"power_shutdown", "power_restart", "power_logout", "registry_write", "browser_execute_js"}
            | set(BACKGROUND_DENIED_READS)
            | set(BACKGROUND_DENIED_RUNS)
            | set(DESKTOP_INPUT)
        ),
        allow_root=False,
    ),
    # ── Per-specialist-agent profiles ──
    # Ceilings below are derived directly from each agent's own declared
    # capabilities (pilot/agents/*.py's get_capabilities()/can_handle()),
    # not guessed — see docs/SECURITY_DESIGN.md for the full accounting. Where an
    # agent's job genuinely needs broad reach (SystemAgent), the profile
    # matches "interactive"'s own ceiling: the point isn't to further
    # restrict a role whose job requires this much, it's that the action
    # is now explicitly attributed to "system_agent" in the audit log
    # instead of silently defaulting to an untagged floor.
    "system_agent": SourceProfile(
        max_tier={f.value: int(PermissionTier.ROOT_CRITICAL) for f in ActionFamily},
        allow_root=True,
    ),
    # SshAgent never routes through the shared Executor at all (it opens
    # its own Paramiko connections, hard-restricted to
    # config.ssh.allowed_hosts) — this profile exists only so
    # `_profile_for()` never has to guess if that ever changes.
    "ssh_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.SYSTEM_MODIFY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.OTHER.value: int(PermissionTier.READ_ONLY),
        },
        allow_root=False,
    ),
    # CODE_EXECUTE/SHELL_COMMAND/SHELL_SCRIPT/PTY_EXEC/SKILL_RUN all top
    # out at SYSTEM_MODIFY under actions.py's own permission_tier property;
    # DESTRUCTIVE leaves headroom without granting root, which no
    # code-execution action should ever need through this agent.
    "code_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.DESTRUCTIVE),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.OTHER.value: int(PermissionTier.USER_WRITE),
        },
        allow_root=False,
    ),
    # Read-only system-metrics reporting only (BackgroundTaskManager driven
    # directly, doesn't route through the shared Executor today either —
    # profiled for when/if it ever does).
    "monitor_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.OTHER.value: int(PermissionTier.USER_WRITE),
        },
        allow_root=False,
    ),
    # API_SEND_EMAIL/API_SLACK/API_DISCORD/API_WEBHOOK/NOTIFY are all
    # "other"-family, topping out at SYSTEM_MODIFY — this agent has no
    # legitimate reason to ever touch shell/browsing/system_control.
    "comm_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.OTHER.value: int(PermissionTier.SYSTEM_MODIFY),
        },
        allow_root=False,
    ),
    # API_REQUEST only (ALWAYS_SAFE-tier) — a narrow read/fetch role, and
    # (like monitor_agent) doesn't route through the shared Executor today.
    "rss_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.OTHER.value: int(PermissionTier.USER_WRITE),
        },
        allow_root=False,
    ),
    # CALENDAR_DELETE_EVENT is DESTRUCTIVE-tier ("other" family); nothing
    # this agent does ever touches shell/browsing/system_control (talks to
    # caldav/icalendar directly, doesn't route through the shared Executor
    # today either).
    "calendar_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.OTHER.value: int(PermissionTier.DESTRUCTIVE),
        },
        allow_root=False,
    ),
    # LOG_ANALYZE is its only action, read-only — this agent should never
    # need to write/modify anything at all.
    "forensics_agent": SourceProfile(
        max_tier={f.value: int(PermissionTier.READ_ONLY) for f in ActionFamily},
        allow_root=False,
    ),
    # WORKSPACE_INDEX/WORKSPACE_SEARCH are both read-only (talks to the
    # local workspace index directly, doesn't route through the shared
    # Executor today either).
    "semantic_search_agent": SourceProfile(
        max_tier={f.value: int(PermissionTier.READ_ONLY) for f in ActionFamily},
        allow_root=False,
    ),
    "file_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.DESTRUCTIVE),
            ActionFamily.OTHER.value: int(PermissionTier.USER_WRITE),
        },
        allow_root=False,
    ),
    "package_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.OTHER.value: int(PermissionTier.DESTRUCTIVE),
        },
        allow_root=False,
    ),
    "service_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.SYSTEM_MODIFY),
            ActionFamily.OTHER.value: int(PermissionTier.READ_ONLY),
        },
        allow_root=False,
    ),
    "desktop_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.SYSTEM_MODIFY),
            ActionFamily.OTHER.value: int(PermissionTier.USER_WRITE),
        },
        allow_root=False,
    ),
    "automation_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.DESTRUCTIVE),
            ActionFamily.OTHER.value: int(PermissionTier.DESTRUCTIVE),
        },
        allow_root=False,
    ),
    "integration_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.OTHER.value: int(PermissionTier.SYSTEM_MODIFY),
        },
        allow_root=False,
    ),
    "vision_agent": SourceProfile(
        max_tier={f.value: int(PermissionTier.READ_ONLY) for f in ActionFamily},
        allow_root=False,
    ),
    "plugin_runtime_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.OTHER.value: int(PermissionTier.SYSTEM_MODIFY),
        },
        allow_root=False,
    ),
    "network_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.SYSTEM_MODIFY),
            ActionFamily.OTHER.value: int(PermissionTier.USER_WRITE),
        },
        allow_root=False,
    ),
    "git_agent": SourceProfile(
        max_tier={
            ActionFamily.SHELL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.BROWSING.value: int(PermissionTier.READ_ONLY),
            ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.READ_ONLY),
            ActionFamily.OTHER.value: int(PermissionTier.SYSTEM_MODIFY),
        },
        allow_root=False,
    ),
}


# Denials fixed in code for the background sources, on top of whatever profile is saved for them: a settings file
# written before these rules (every settings save writes each profile out) cannot leave them out.
FIXED_DENIALS: dict[str, frozenset[str]] = {
    "autonomous": frozenset(BACKGROUND_DENIED_READS) | frozenset(BACKGROUND_DENIED_RUNS) | frozenset(DESKTOP_INPUT),
    "self_healing": frozenset(BACKGROUND_DENIED_READS) | frozenset(BACKGROUND_DENIED_RUNS) | frozenset(DESKTOP_INPUT),
    # The screen, OCR, screenshots, the accessibility tree, the clipboard, environment variables and process command
    # lines (the strict profile's reads), a desktop bus call and a system schedule: none from another device.
    "phone": frozenset(BACKGROUND_DENIED_READS) | frozenset({"dbus_call", "schedule_create"}),
}


def profile_for(config: PilotConfig | None, source: InvocationSource) -> SourceProfile:
    """The floor ``source`` runs under: its saved profile, else its built-in one, else read-only, with the source's
    ``FIXED_DENIALS`` added whatever was saved.

    A source with neither never inherits the interactive profile's full access. ``UNKNOWN`` (a caller that did not say
    where a plan came from) gets a profile that refuses every action type: each entry names its own source."""
    if source == InvocationSource.UNKNOWN:
        return SourceProfile(deny_action_types=sorted(action.value for action in ActionType))
    profiles = config.gateway.source_profiles if config is not None else {}
    found = profiles.get(source.value) or DEFAULT_SOURCE_PROFILES.get(source.value) or SourceProfile()
    fixed = FIXED_DENIALS.get(source.value, frozenset())
    if fixed - set(found.deny_action_types):
        found = SourceProfile(
            max_tier=dict(found.max_tier),
            deny_action_types=sorted(set(found.deny_action_types) | fixed),
            allow_root=found.allow_root,
        )
    return found


class TaskScopeOverride(BaseModel):
    """Untrusted, caller-supplied restriction on top of a SourceProfile —
    e.g. an `autonomous_submit` RPC param. Pydantic validates the shape;
    `resolve_effective_profile()` guarantees it can only narrow the floor,
    never widen it, regardless of what values are supplied here."""

    max_tier: dict[str, int] | None = None
    deny_action_types: list[str] = Field(default_factory=list)
    allow_root: bool | None = None


def resolve_effective_profile(profile: SourceProfile, override: TaskScopeOverride | None) -> SourceProfile:
    """Combine a SourceProfile floor with an optional override, guaranteeing
    the result is never less restrictive than `profile` — per-family tiers
    take the MIN of floor and override, deny lists take the UNION, and
    allow_root is ANDed. A malicious override claiming a wider tier or
    root access is silently clamped back to the floor, not honored."""
    if override is None:
        return profile

    effective_tier = dict(profile.max_tier)
    if override.max_tier:
        for family, ceiling in override.max_tier.items():
            if family in effective_tier:
                effective_tier[family] = min(effective_tier[family], ceiling)

    effective_deny = sorted(set(profile.deny_action_types) | set(override.deny_action_types))

    effective_allow_root = profile.allow_root
    if override.allow_root is not None:
        effective_allow_root = effective_allow_root and override.allow_root

    return SourceProfile(
        max_tier=effective_tier,
        deny_action_types=effective_deny,
        allow_root=effective_allow_root,
    )


# The skip reasons of a step Heliox's own rules refused: the gateway's ceilings, families and deny lists per source
# (interactive, voice, autonomous, phone, MCP, each specialist), and the permission checker's tiers. Asking again,
# with a repaired plan or another approval card, gets the same answer, so a denial is final (``denied_by_policy``).
GATEWAY_DENIED = "gateway_denied"
POLICY_DENIALS = frozenset({GATEWAY_DENIED, "permission_denied"})


def denied_by_policy(results: Any) -> bool:
    """Whether any step of ``results`` was refused by Heliox's own rules (``POLICY_DENIALS``)."""
    return any(getattr(result, "skip_reason", None) in POLICY_DENIALS and not result.success for result in results)


# Steps a specialist declares that its family ceiling would refuse at the tier the step can have: each named, with
# the highest tier it may run at. Fixed in code (a saved profile cannot add to it). A listed step still needs every
# approval its tier asks for; nothing else of its family is widened. Each was checked against the catalog: the
# interactive request asks for approval and then runs it (the system agent, whose ceiling is the interactive one,
# declares the desktop and vision ones too; the web agent carries the API ones up to SYSTEM_MODIFY).
SPECIALIST_ACTION_CEILINGS: dict[str, dict[str, int]] = {
    # A POST, a GitHub write, or an address on this computer or the person's own network (allow_private_network).
    "integration_agent": {
        ActionType.API_REQUEST.value: int(PermissionTier.SYSTEM_MODIFY),
        ActionType.API_SCRAPE.value: int(PermissionTier.SYSTEM_MODIFY),
        ActionType.API_GITHUB.value: int(PermissionTier.SYSTEM_MODIFY),
    },
    # A desktop setting written or a desktop service called (SYSTEM_MODIFY, "other": a service call asks every time),
    # and a window closed (DESTRUCTIVE: unsaved work; it asks).
    "desktop_agent": {
        ActionType.GNOME_SETTING_WRITE.value: int(PermissionTier.SYSTEM_MODIFY),
        ActionType.DBUS_CALL.value: int(PermissionTier.SYSTEM_MODIFY),
        ActionType.WINDOW_CLOSE.value: int(PermissionTier.DESTRUCTIVE),
    },
    # A screenshot saves a picture (USER_WRITE, "other"); saved into a place the system runs files from by itself it
    # asks every time (SYSTEM_MODIFY, pilot.security.autorun_places).
    "vision_agent": {ActionType.SCREENSHOT.value: int(PermissionTier.SYSTEM_MODIFY)},
    # A file written, copied or moved into a place the system runs files from by itself, or a launcher file written
    # anywhere: asked every time (SYSTEM_MODIFY, pilot.security.run_rules).
    "file_agent": {
        ActionType.FILE_WRITE.value: int(PermissionTier.SYSTEM_MODIFY),
        ActionType.FILE_COPY.value: int(PermissionTier.SYSTEM_MODIFY),
        ActionType.FILE_MOVE.value: int(PermissionTier.SYSTEM_MODIFY),
    },
    # A download the person approved: one to an address on this computer or their own network, or one beyond the
    # default size limit (both asked every time).
    "network_agent": {ActionType.DOWNLOAD_FILE.value: int(PermissionTier.SYSTEM_MODIFY)},
}


def reaches_local_address(action: Any) -> bool:
    """Whether ``action`` reaches this computer, the person's own network or a metadata address: a request, scrape or
    download with ``allow_private_network``, or a browser step whose address needs approval."""
    kind = getattr(action, "action_type", None)
    flagged = kind in {ActionType.API_REQUEST, ActionType.API_SCRAPE, ActionType.DOWNLOAD_FILE} and bool(
        getattr(getattr(action, "parameters", None), "allow_private_network", False)
    )
    return flagged or getattr(action, "local_address_reason", None) is not None


def ceiling_reason(
    action: Any,
    source: InvocationSource,
    profile: SourceProfile,
    override: TaskScopeOverride | None = None,
    allowances: dict[str, int] | None = None,
) -> str:
    """Why ``profile`` (the floor of ``source``, already narrowed by ``override`` when there is one) refuses ``action``;
    "" when it does not. A step is allowed when its family ceiling allows it, or when it is on its specialist's list
    (``SPECIALIST_ACTION_CEILINGS``) at or under the listed tier and within what an override allows. The one rule: the
    gateway's check and the preview before an approval card both use it. A step that reaches a local address is
    judged under the browsing family, whichever family its type belongs to; one that opens a program to run a command
    under the shell family. A step also counts as the types ``pilot.security.run_rules.counts_as`` names for the deny
    list (a command nothing isolates counts as shell_command, a write the system runs later as schedule_create), and
    code written at run time with no isolated sandbox is refused for every source (``refused_everywhere``). Making a
    trigger is judged as making a trigger; its stored steps are judged one by one as their maker's own
    (AgentGateway.stored_step_reason), and its tier, the highest of its steps, decides only its approval card."""
    everywhere = refused_everywhere(action) or refused_for_source(action, source.value)
    if everywhere:
        return everywhere
    if reaches_local_address(action):
        family = ActionFamily.BROWSING
    elif opens_a_command(action):
        family = ActionFamily.SHELL
    else:
        family = action_family(action.action_type)
    tier = (
        int(PermissionTier.USER_WRITE)
        if action.action_type == ActionType.TRIGGER_CREATE
        else int(action.permission_tier)
    )
    # A family the profile does not list is read-only (fail closed).
    ceiling = profile.max_tier.get(family.value, int(PermissionTier.READ_ONLY))
    if action.action_type.value in profile.deny_action_types:
        return f"{action.action_type.value} is denied for source '{source.value}' by gateway policy."
    also = sorted(counts_as(action) & set(profile.deny_action_types))
    if also:
        return (
            f"{action.action_type.value} counts as {also[0]} here ({action.asks_every_time_reason}), which is denied "
            f"for source '{source.value}' by gateway policy."
        )
    listed = (SPECIALIST_ACTION_CEILINGS.get(source.value, {}) if allowances is None else allowances).get(
        action.action_type.value
    )
    if listed is not None and tier > ceiling and tier <= listed:
        narrowed = override is not None and override.max_tier and family.value in override.max_tier
        if not narrowed or tier <= int(override.max_tier[family.value]):  # type: ignore[union-attr, index]
            ceiling = tier
    if tier > ceiling:
        return (
            f"{action.action_type.value} (tier={PermissionTier(tier).name}, family={family.value}) "
            f"exceeds the '{source.value}' source's allowed ceiling "
            f"({PermissionTier(ceiling).name})."
        )
    if action.permission_tier == PermissionTier.ROOT_CRITICAL and not profile.allow_root:
        return f"{action.action_type.value} requires root, which is denied for source '{source.value}'."
    return ""


def allowances_for(config: PilotConfig | None, source: InvocationSource) -> dict[str, int]:
    """The built-in per-action allowances of ``source`` (SPECIALIST_ACTION_CEILINGS), only while the person has
    saved no profile of their own for it: a saved profile is their decision and is never widened."""
    saved = config.gateway.source_profiles.get(source.value) if config is not None else None
    if saved is not None and saved != DEFAULT_SOURCE_PROFILES.get(source.value):
        return {}
    return SPECIALIST_ACTION_CEILINGS.get(source.value, {})


def spoken_request(source: InvocationSource) -> bool:
    """Whether the plan being judged was asked for by a person speaking at the computer: the request's own source
    (``source_scope.CREATING``, else ``source``) is the voice, and no job other than a spoken one is running it (a
    trigger, a schedule or a recording made by voice runs as its maker, not as someone speaking now)."""
    from pilot.security.source_scope import CREATING

    creating = CREATING.get()
    if (creating[0] if creating is not None else source) != InvocationSource.VOICE:
        return False
    autonomous = sys.modules.get("pilot.agents.autonomous")
    job = autonomous.RUNNING_JOB.get() if autonomous is not None else None
    return job is None or str(getattr(job, "origin", "")) == "spoken"


def spoken_may_ask(
    config: PilotConfig | None, action: Any, source: InvocationSource, override: TaskScopeOverride | None = None
) -> bool:
    """For a spoken request: whether a step the voice ceiling refuses may run after a card clicked or confirmed by
    typing in the window. What a person may ask for by typing they may ask for by speaking; a spoken word can deny or
    stop and never approves. The voice ceiling stays "what a spoken request may do without a card". Not for: what only
    a typed request may do (a step that asks for administrator rights, a system schedule or a write the system runs
    later, a step to a local address or a local-only name, whose address must be in the person's own typed words), a
    step the voice profile or the request's scope denies by name, and what the typed ceiling refuses (``source`` is
    the step's carrier; the voice itself is judged as a typed request)."""
    if refused_for_source(action, InvocationSource.VOICE.value) or reaches_local_address(action):
        return False
    if action.action_type == ActionType.SCHEDULE_CREATE or ActionType.SCHEDULE_CREATE.value in counts_as(action):
        return False
    denied = set(profile_for(config, InvocationSource.VOICE).deny_action_types)
    denied |= set(override.deny_action_types if override is not None else ())
    if action.action_type.value in denied or counts_as(action) & denied:
        return False
    typed = InvocationSource.INTERACTIVE if source == InvocationSource.VOICE else source
    return not ceiling_reason(action, typed, profile_for(config, typed), None, allowances_for(config, typed))


def stored_steps(action: Any) -> list[Any]:
    """The steps ``action`` keeps to run later, judged as if its creator asked for each directly: a trigger's stored
    steps, and the command a system schedule will run (as a shell command)."""
    kind = getattr(action, "action_type", None)
    params = getattr(action, "parameters", None)
    if kind == ActionType.TRIGGER_CREATE:
        return list(getattr(params, "steps", None) or [])
    if kind == ActionType.SCHEDULE_CREATE and str(getattr(params, "command", "") or "").strip():
        from pilot.actions import Action, ShellCommandParams

        command = str(params.command).strip()  # type: ignore[union-attr]
        return [
            Action(action_type=ActionType.SHELL_COMMAND, target=command, parameters=ShellCommandParams(command=command))
        ]
    return []


@dataclass
class GatewayDecision:
    allowed: bool
    reasons: list[str] = field(default_factory=list)
    critic_verdict: dict[str, Any] | None = None


class AgentGateway:
    """Source-aware second gate, checked alongside `PermissionChecker`.

    Not a replacement for `PermissionChecker` — `authorize()` only ever
    tightens what a plan may do relative to the existing tier system; it
    never grants anything `PermissionChecker` would otherwise deny.
    """

    def __init__(
        self,
        config: PilotConfig,
        permissions: PermissionChecker,
        destructive_critic: DestructiveCriticAgent | None = None,
        audit_store: AgentGatewayAuditStore | None = None,
    ) -> None:
        self._config = config
        self._permissions = permissions
        self._destructive_critic = destructive_critic
        self._audit_store = audit_store
        self._carriers: Callable[[list[Any]], list[InvocationSource]] | None = None

    def set_carrier_resolver(self, resolver: Callable[[list[Any]], list[InvocationSource]] | None) -> None:
        """How to find the source that would carry each of some steps if they were asked for directly (the
        orchestrator's choice of specialist). Without one, a stored step is judged under its creator's own source."""
        self._carriers = resolver

    def stored_step_reason(self, action: Any, source: InvocationSource, scope: TaskScopeOverride | None) -> str:
        """Why ``action``'s stored steps (``stored_steps``) may not be kept: the first step its creator (``source``
        narrowed by ``scope``) could not run if it asked for that step directly, carried by the specialist that would
        carry it; a trigger's step must also be one a fire may run (the ``trigger_steps`` source narrowed by the same
        scope). "" when every stored step may be kept."""
        what = "trigger" if action.action_type == ActionType.TRIGGER_CREATE else "schedule"
        return self.steps_reason(stored_steps(action), source, scope, what=what)

    def steps_reason(
        self, steps: list[Any], source: InvocationSource, scope: TaskScopeOverride | None, *, what: str = "trigger"
    ) -> str:
        """``stored_step_reason`` for steps already stored: at a trigger's fire, under the scope it was made with."""
        if not steps or not self._config.gateway.enabled:
            return ""
        carriers = self._carriers(steps) if self._carriers is not None else [source] * len(steps)
        for index, (step, carrier) in enumerate(zip(steps, carriers, strict=True), start=1):
            profile = resolve_effective_profile(self._profile_for(carrier), scope)
            reason = ceiling_reason(step, carrier, profile, scope, self._allowances_for(carrier))
            if not reason and what == "trigger":
                fire = resolve_effective_profile(self._profile_for(InvocationSource.TRIGGER_STEPS), scope)
                reason = ceiling_reason(step, InvocationSource.TRIGGER_STEPS, fire, scope, {})
            if reason:
                return f"Step {index} of the {what} ({step.action_type.value}) may not be stored: {reason}"
        return ""

    def _profile_for(self, source: InvocationSource) -> SourceProfile:
        return profile_for(self._config, source)

    def _allowances_for(self, source: InvocationSource) -> dict[str, int]:
        return allowances_for(self._config, source)

    def step_reason(
        self,
        action: Any,
        source: InvocationSource,
        scope_override: TaskScopeOverride | None,
        *,
        spoken: bool | None = None,
    ) -> str:
        """Why the gateway refuses ``action`` run by ``source`` under ``scope_override``, or "": the one rule
        (``ceiling_reason``, and ``stored_step_reason`` for work kept for later) that the run-time check and the
        preview before a card share. For a spoken request (``spoken``; by default ``spoken_request``) a step in the
        band ``spoken_may_ask`` names is not refused: it needs a card, which only the window approves."""
        profile = resolve_effective_profile(self._profile_for(source), scope_override)
        reason = ceiling_reason(
            action, source, profile, scope_override, self._allowances_for(source)
        ) or self.stored_step_reason(action, source, scope_override)
        if reason and (spoken_request(source) if spoken is None else spoken):
            if not stored_steps(action) and spoken_may_ask(self._config, action, source, scope_override):
                return ""
        return reason

    async def authorize(
        self,
        plan: ActionPlan,
        source: InvocationSource,
        scope_override: TaskScopeOverride | None = None,
        critic_already_reviewed: bool = False,
        plan_id: str = "",
    ) -> GatewayDecision:
        if not self._config.gateway.enabled:
            return GatewayDecision(allowed=True)

        profile = resolve_effective_profile(self._profile_for(source), scope_override)
        policy_snapshot = {
            "max_tier": profile.max_tier,
            "deny_action_types": profile.deny_action_types,
            "allow_root": profile.allow_root,
        }
        override_applied = scope_override is not None
        override_restricted = override_applied and profile != self._profile_for(source)

        reasons: list[str] = []
        spoken = spoken_request(source)
        for index, action in enumerate(plan.actions):
            family = action_family(action.action_type)
            tier = int(action.permission_tier)
            action_reason = self.step_reason(action, source, scope_override, spoken=spoken)

            if action_reason:
                reasons.append(action_reason)

            await self._record_decision(
                plan_id=plan_id,
                action_index=index,
                action_type=action.action_type.value,
                action_family=family.value,
                target=action.target,
                source=source,
                permission_tier=PermissionTier(tier).name,
                override_applied=override_applied,
                override_restricted=override_restricted,
                decision="denied" if action_reason else "allowed",
                denial_reason=action_reason,
                policy_snapshot=policy_snapshot,
            )

        if reasons:
            return GatewayDecision(allowed=False, reasons=reasons)

        critic_verdict = await self._maybe_run_critic(
            plan,
            critic_already_reviewed or _critic_already_reviewed_context.get(),
            source,
        )
        if critic_verdict is not None and critic_verdict.get("verdict") == "BLOCK":
            reason = f"Blocked by safety critic: {critic_verdict.get('recommendation', '')}"
            await self._record_decision(
                plan_id=plan_id,
                action_index=PLAN_LEVEL_AUDIT_INDEX,
                action_type="__critic_review__",
                action_family=ActionFamily.OTHER.value,
                target="",
                source=source,
                permission_tier="",
                override_applied=override_applied,
                override_restricted=override_restricted,
                decision="denied",
                denial_reason=reason,
                policy_snapshot=policy_snapshot,
            )
            return GatewayDecision(allowed=False, reasons=[reason], critic_verdict=critic_verdict)

        return GatewayDecision(allowed=True, critic_verdict=critic_verdict)

    def preview_denials(
        self,
        actions: list[Any],
        sources: list[InvocationSource],
        scope_override: TaskScopeOverride | None = None,
        *,
        spoken: bool | None = None,
    ) -> list[tuple[int, str]]:
        """Before an approval card: (index, reason) for each step the gateway will refuse whatever the person answers,
        each checked under the source that will run it (``sources``, one per step), by the same rule as the run-time
        check (``step_reason``; ``spoken`` says whether a person speaking asked for the plan). Nothing is recorded;
        the critic is not asked (its verdict is a review, not a ceiling)."""
        if not self._config.gateway.enabled:
            return []
        found = []
        for index, (action, source) in enumerate(zip(actions, sources, strict=True)):
            reason = self.step_reason(action, source, scope_override, spoken=spoken)
            if reason:
                found.append((index, reason))
        return found

    async def record_preview_denials(
        self,
        plan_id: str,
        actions: list[Any],
        sources: list[InvocationSource],
        refusals: list[tuple[int, str]],
        scope_override: TaskScopeOverride | None = None,
    ) -> None:
        """Each step refused before its approval card, in the audit store, marked as the preview's decision."""
        for index, reason in refusals:
            action, source = actions[index], sources[index]
            profile = resolve_effective_profile(self._profile_for(source), scope_override)
            await self._record_decision(
                plan_id=plan_id,
                action_index=index,
                action_type=action.action_type.value,
                action_family=action_family(action.action_type).value,
                target=action.target,
                source=source,
                permission_tier=PermissionTier(int(action.permission_tier)).name,
                override_applied=scope_override is not None,
                override_restricted=scope_override is not None and profile != self._profile_for(source),
                decision="denied",
                denial_reason=reason,
                policy_snapshot={
                    "stage": "preview_before_approval",
                    "max_tier": profile.max_tier,
                    "deny_action_types": profile.deny_action_types,
                    "allow_root": profile.allow_root,
                },
            )

    async def _record_decision(
        self,
        *,
        plan_id: str,
        action_index: int,
        action_type: str,
        action_family: str,
        target: str,
        source: InvocationSource,
        permission_tier: str,
        override_applied: bool,
        override_restricted: bool,
        decision: str,
        denial_reason: str,
        policy_snapshot: dict[str, Any],
    ) -> None:
        if self._audit_store is None:
            return
        try:
            await self._audit_store.record_event(
                plan_id=plan_id,
                action_index=action_index,
                action_type=action_type,
                action_family=action_family,
                target=target,
                source_profile=source.value,
                permission_tier=permission_tier,
                override_applied=override_applied,
                override_restricted=override_restricted,
                decision=decision,
                denial_reason=denial_reason,
                dry_run=self._config.security.dry_run,
                policy_snapshot=policy_snapshot,
            )
        except Exception:
            logger.warning("Failed to record agent gateway audit event (non-fatal)", exc_info=True)

    async def _maybe_run_critic(
        self,
        plan: ActionPlan,
        critic_already_reviewed: bool,
        source: InvocationSource = InvocationSource.INTERACTIVE,
    ) -> dict[str, Any] | None:
        """Re-implements server.py's interactive critic-trigger predicate so
        non-interactive plans (autonomous jobs, web-agent plans) get the same
        safety review interactive requests already receive, instead of
        silently skipping it because they never pass through server.py's
        confirmation-gate code path."""
        from pilot.agents.destructive_critic import (
            HEURISTIC_RISK_THRESHOLD,
            assess_plan_risk,
            constrain_verdict_to_plan_authority,
            plan_changes_state,
        )

        state_changing = plan_changes_state(plan)
        if critic_already_reviewed and (source == InvocationSource.INTERACTIVE or not state_changing):
            return None

        plan_has_tier4 = any(a.permission_tier == PermissionTier.ROOT_CRITICAL for a in plan.actions)
        plan_has_tier3 = any(a.permission_tier == PermissionTier.DESTRUCTIVE for a in plan.actions)
        plan_has_irreversible = any(getattr(a, "is_irreversible", False) for a in plan.actions)
        plan_has_blockable_authority = plan_has_tier4 or plan_has_tier3 or plan_has_irreversible

        import asyncio

        # Off the event loop: the world model may walk folders to size a copy.
        risk_assessment = await asyncio.to_thread(assess_plan_risk, plan, self._config)
        if (
            source != InvocationSource.INTERACTIVE
            and state_changing
            and risk_assessment.model_version == "evaluation-error"
        ):
            return {
                "verdict": "BLOCK",
                "risk_score": risk_assessment.combined_score,
                "issues": risk_assessment.reasons,
                "safe_actions": [],
                "flagged_actions": [action.action_type.value for action in plan.actions],
                "recommendation": "World-model assessment is unavailable for a state-changing plan.",
                "world_model": risk_assessment.to_dict(),
            }
        if critic_already_reviewed:
            return None
        risk_score = risk_assessment.combined_score
        if not plan_has_blockable_authority:
            if not risk_assessment.requires_confirmation:
                return None
            return {
                "verdict": "WARN",
                "risk_score": risk_assessment.combined_score,
                "issues": risk_assessment.reasons,
                "safe_actions": [],
                "flagged_actions": [action.action_type.value for action in plan.actions],
                "recommendation": (
                    "World model predicted a risky outcome; the validated plan has no destructive authority."
                ),
                "critic_skipped": "no_destructive_authority",
                "world_model": risk_assessment.to_dict(),
            }

        needs_review = plan_has_tier4 or risk_score >= HEURISTIC_RISK_THRESHOLD
        if not needs_review:
            return None

        if self._destructive_critic is None:
            if not risk_assessment.requires_confirmation:
                return None
            return {
                "verdict": "WARN",
                "risk_score": risk_assessment.combined_score,
                "issues": risk_assessment.reasons,
                "safe_actions": [],
                "flagged_actions": [action.action_type.value for action in plan.actions],
                "recommendation": "World model predicted a risky outcome; execution requires approval.",
                "world_model": risk_assessment.to_dict(),
            }

        verdict = await self._destructive_critic.review(plan.raw_input, plan)
        verdict = constrain_verdict_to_plan_authority(plan, verdict)
        payload = verdict.to_dict()
        payload["world_model"] = risk_assessment.to_dict()
        return payload
