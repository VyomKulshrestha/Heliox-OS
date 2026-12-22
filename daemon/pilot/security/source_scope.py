"""The gateway profile of the source a request or job came from, carried everywhere its plan runs.

The gateway (``pilot.security.gateway``) checks each step under the profile of whoever runs it: the specialist agent
the orchestrator gives it to, or the caller of the executor. A request's own source (typed, spoken, MCP, a background
job, a voice or gesture workflow) narrows that profile through a ``TaskScopeOverride`` built here, so a step its source
refuses is refused whichever specialist carries it, on every path: the orchestrator, the plain executor, a repair
round, a resumed or later-approved plan. A stored plan keeps its source and that override, and is checked again
under them before it runs.
"""

from __future__ import annotations

import contextvars
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from pilot.actions import ActionType, PermissionTier
from pilot.security.gateway import (
    ActionFamily,
    InvocationSource,
    SourceProfile,
    TaskScopeOverride,
    action_family,
    profile_for,
    resolve_effective_profile,
)

if TYPE_CHECKING:
    from pilot.config import PilotConfig

# The names a typed request arrives with ("source" of an execute call from the window; it sends none).
TYPED_SOURCE_NAMES = frozenset({"", "interactive", "text", "chat", "typed"})

# The sources whose plans can leave a checkpoint or a durable task: the request pipeline's (typed, spoken, MCP) and
# the voice and gesture workflows' steps.
STORED_PLAN_SOURCES = (
    InvocationSource.INTERACTIVE,
    InvocationSource.VOICE,
    InvocationSource.MCP,
    InvocationSource.GESTURE,
)

# A plan stored without its source runs narrowed by every one of STORED_PLAN_SOURCES (``legacy_scope``), under this
# name: MCP's profile is the one with the longest deny list among them.
LEGACY_SOURCE = InvocationSource.MCP

# Where a job's words came from, when that place has a profile of its own: the job runs under its origin's ceiling
# (``job_ceiling``) narrowed by this one too. Any other job source (a trigger, a schedule, a phone, a recording, a
# proactive suggestion, the window) adds nothing.
JOB_ORIGIN_SOURCES = {
    "voice": InvocationSource.VOICE,
    "gesture": InvocationSource.GESTURE,
    "neural": InvocationSource.NEURAL,
    "mcp": InvocationSource.MCP,
}


# The source and scope of the request or job whose plan is running, for a step that stores work to run later (a
# trigger's steps): set by the orchestrator, or by the executor when it is called directly.
CREATING: contextvars.ContextVar[tuple[InvocationSource, TaskScopeOverride | None] | None] = contextvars.ContextVar(
    "heliox_creating_scope", default=None
)


def creating_scope() -> tuple[InvocationSource | None, TaskScopeOverride | None]:
    """The source and scope of the plan now running, or (None, None) outside one."""
    found = CREATING.get()
    return found if found is not None else (None, None)


def config_of(holder: Any) -> PilotConfig | None:
    """The config ``holder`` (an executor or a gateway) keeps, when it is one with saved source profiles; None makes
    every profile its built-in one."""
    config = getattr(holder, "_config", None)
    profiles = getattr(getattr(config, "gateway", None), "source_profiles", None)
    return config if isinstance(profiles, dict) else None


def as_override(profile: SourceProfile) -> TaskScopeOverride:
    return TaskScopeOverride(
        max_tier=dict(profile.max_tier),
        deny_action_types=list(profile.deny_action_types),
        allow_root=profile.allow_root,
    )


def source_scope(
    config: PilotConfig | None, source: InvocationSource, *narrower: TaskScopeOverride | None
) -> TaskScopeOverride:
    """``source``'s profile, narrowed by each of ``narrower`` (None adds nothing), as an override."""
    profile = profile_for(config, source)
    for override in narrower:
        profile = resolve_effective_profile(profile, override)
    return as_override(profile)


def interaction_source(name: str | None) -> InvocationSource:
    """The gateway source of a request by the name it arrived with: typed, ``voice`` or ``mcp``. Any other name is
    ``UNKNOWN``, which the gateway refuses outright: a new entry must say which source it is."""
    key = str(name or "").strip().lower()
    if key in TYPED_SOURCE_NAMES:
        return InvocationSource.INTERACTIVE
    if key == "voice":
        return InvocationSource.VOICE
    if key == "mcp":
        return InvocationSource.MCP
    return InvocationSource.UNKNOWN


# What every background job could do before stored jobs kept who made them (the autonomous profile a schedule or a
# recording ran under, and the trigger_steps profile a trigger's stored steps ran under, both the same). A stored job
# from then never runs wider than it did, and never wider than its maker may today.
PRE_MAKER_CEILING = TaskScopeOverride(
    max_tier={
        ActionFamily.SHELL.value: int(PermissionTier.SYSTEM_MODIFY),
        ActionFamily.BROWSING.value: int(PermissionTier.SYSTEM_MODIFY),
        ActionFamily.SYSTEM_CONTROL.value: int(PermissionTier.USER_WRITE),
        ActionFamily.OTHER.value: int(PermissionTier.SYSTEM_MODIFY),
    },
    deny_action_types=["browser_execute_js", "power_shutdown", "power_restart", "registry_write"],
    allow_root=False,
)


def window_made_before_makers() -> tuple[str, dict[str, Any]]:
    """(created_source, created_scope) for a stored job only a person at the window could have made, stored before
    its maker was kept: a schedule, a recording, or a trigger whose stored steps the person approved on a card. The
    typed source, narrowed by ``PRE_MAKER_CEILING``."""
    return InvocationSource.INTERACTIVE.value, PRE_MAKER_CEILING.model_dump(mode="json")


def stored_source(value: str | None) -> InvocationSource | None:
    """The source a stored plan recorded, or None when it recorded none (stored by an older version)."""
    try:
        return InvocationSource(str(value or "").strip()) if value else None
    except ValueError:
        return InvocationSource.UNKNOWN


def legacy_scope(config: PilotConfig | None) -> tuple[InvocationSource, TaskScopeOverride]:
    """The source and scope for a plan stored with no source recorded: every source that could have made it narrows
    it, so it never runs wider than the narrowest of them."""
    return LEGACY_SOURCE, source_scope(
        config, LEGACY_SOURCE, *(as_override(profile_for(config, s)) for s in STORED_PLAN_SOURCES)
    )


def stored_plan_scope(
    config: PilotConfig | None, source: str | None, override: TaskScopeOverride | None
) -> tuple[InvocationSource, TaskScopeOverride]:
    """The source and scope a stored plan runs under again: its own source narrowed by the override it was made under,
    or ``legacy_scope`` when it recorded no source."""
    recorded = stored_source(source)
    if recorded is None:
        legacy, scope = legacy_scope(config)
        return legacy, source_scope(config, legacy, scope, override)
    return recorded, source_scope(config, recorded, override)


def job_scope(
    config: PilotConfig | None,
    invocation_source: InvocationSource,
    job_source: str,
    override: TaskScopeOverride | None,
) -> TaskScopeOverride:
    """The scope every plan of a job runs under: ``invocation_source`` (autonomous for a background job, voice or
    gesture for a workflow), narrowed by the profile of where the job came from (``JOB_ORIGIN_SOURCES``) and by the
    override the job was given."""
    origin = JOB_ORIGIN_SOURCES.get(str(job_source or "").strip().lower())
    narrower = [as_override(profile_for(config, origin))] if origin is not None and origin != invocation_source else []
    return source_scope(config, invocation_source, *narrower, override)


class JobOrigin(StrEnum):
    """Who started a job, recorded once where the job is born from which entry made it (never from its text).

    A job may do what the one who started it could do directly; nothing started by text may do more than read harmless
    things. ``job_ceiling`` turns an origin into the gateway source and scope its plans run under."""

    TYPED = "typed"  # the person at the window: autonomous_submit, a job continued from the window
    SPOKEN = "spoken"  # the person speaking (a voice workflow)
    GESTURE = "gesture"  # the person's gesture workflow
    PHONE = "phone"  # the person, from a paired phone
    SUGGESTION = "suggestion"  # the person accepted a suggestion Heliox made; its words are Heliox's
    MAKER = "maker"  # a trigger, scheduled run or recording: whoever made it (its stored source and scope)
    STRICT = "strict"  # text Heliox read, a job Heliox started by itself, or an origin nobody can establish


# The gateway source each origin's plans run under (MAKER: the maker's stored one).
ORIGIN_SOURCES: dict[JobOrigin, InvocationSource] = {
    JobOrigin.TYPED: InvocationSource.INTERACTIVE,
    JobOrigin.SUGGESTION: InvocationSource.INTERACTIVE,
    JobOrigin.SPOKEN: InvocationSource.VOICE,
    JobOrigin.PHONE: InvocationSource.PHONE,  # the voice ceilings, without the reads at the computer
    JobOrigin.GESTURE: InvocationSource.GESTURE,
    JobOrigin.STRICT: InvocationSource.AUTONOMOUS,
}

# Jobs a person started (or set up to run): their loop may observe the screen, since that is what was asked. A STRICT
# job's loop never does; it works only from what its allowed steps return.
OBSERVING_ORIGINS = frozenset(
    {
        JobOrigin.TYPED,
        JobOrigin.SPOKEN,
        JobOrigin.GESTURE,
        JobOrigin.PHONE,
        JobOrigin.SUGGESTION,
        JobOrigin.MAKER,
    }
)

# Jobs whose goal is the person's own words: those words, and nothing the job reads later, decide which local
# addresses its steps may reach (Planner.plan's person_words).
PERSON_WORDS_ORIGINS = frozenset({JobOrigin.TYPED, JobOrigin.SPOKEN, JobOrigin.GESTURE, JobOrigin.PHONE})

# Narrowest first: a job created while another runs takes the narrower of the two origins (and both scopes).
_ORIGIN_ORDER = (
    JobOrigin.STRICT,
    JobOrigin.PHONE,
    JobOrigin.GESTURE,
    JobOrigin.SPOKEN,
    JobOrigin.MAKER,
    JobOrigin.SUGGESTION,
    JobOrigin.TYPED,
)


def origin_of(value: Any) -> JobOrigin:
    """The origin a job record or a caller names; anything not one of ``JobOrigin`` is STRICT."""
    try:
        return JobOrigin(str(value or "").strip().lower())
    except ValueError:
        return JobOrigin.STRICT


def narrower_origin(first: JobOrigin, second: JobOrigin) -> JobOrigin:
    return first if _ORIGIN_ORDER.index(first) <= _ORIGIN_ORDER.index(second) else second


def requested_origin(name: str | None) -> JobOrigin:
    """The origin of a job the window submits by the source it names: typed names are TYPED, "voice" SPOKEN, "phone"
    PHONE, "gesture" GESTURE; any other name is STRICT. A name can only narrow what the window may start."""
    key = str(name or "").strip().lower()
    if key in TYPED_SOURCE_NAMES:
        return JobOrigin.TYPED
    return {"voice": JobOrigin.SPOKEN, "phone": JobOrigin.PHONE, "gesture": JobOrigin.GESTURE}.get(
        key, JobOrigin.STRICT
    )


def job_ceiling(
    config: PilotConfig | None,
    origin: JobOrigin,
    *,
    job_source: str = "",
    maker_source: str | None = None,
    maker_scope: TaskScopeOverride | None = None,
    override: TaskScopeOverride | None = None,
) -> tuple[InvocationSource, TaskScopeOverride]:
    """The gateway source and scope every plan of a job runs under, from its origin: the profile of who started it
    (``ORIGIN_SOURCES``; for MAKER the maker's stored source and scope, ``stored_plan_scope``, the narrowest one for
    a maker stored by an older version), narrowed by where the job's words came from (``JOB_ORIGIN_SOURCES``) and by
    the job's own override (an approved action list, a parent job's scope). The gateway's profiles are the data."""
    if origin == JobOrigin.MAKER:
        source, scope = stored_plan_scope(config, maker_source or None, maker_scope)
    else:
        source = ORIGIN_SOURCES[origin]
        # A phone job is never wider than a spoken request either (a saved voice profile narrows it too).
        also = [as_override(profile_for(config, InvocationSource.VOICE))] if origin == JobOrigin.PHONE else []
        scope = source_scope(config, source, *also)
    words_from = JOB_ORIGIN_SOURCES.get(str(job_source or "").strip().lower())
    narrower = [as_override(profile_for(config, words_from))] if words_from not in {None, source} else []
    return source, source_scope(config, source, scope, *narrower, override)


def harmless_beside_list(action: Any) -> bool:
    """Whether ``action`` may run beside a scheduled run's approved list or a recording's own steps: a read
    (``pilot.agents.step_stakes``, an HTTP request only while its method reads) or a step with nothing at stake, except
    the private reads a background job is denied (``run_rules.BACKGROUND_DENIED_READS``: the screen, the accessibility
    tree, the clipboard, environment variables, process command lines), which run only from the list. The job's
    ceiling still decides whether its maker may do it."""
    from pilot.agents.step_stakes import Stake, step_stake
    from pilot.security.run_rules import BACKGROUND_DENIED_READS

    action_type = getattr(getattr(action, "action_type", None), "value", "")
    if action_type in BACKGROUND_DENIED_READS:
        return False
    return step_stake(action) in {Stake.READ, Stake.NOTHING_AT_STAKE}


def harmless_kinds() -> list[str]:
    """The action types whose kind is a read or has nothing at stake (``step_stakes.stake_of``), without the private
    reads a background job is denied (``run_rules.BACKGROUND_DENIED_READS``)."""
    from pilot.agents.step_stakes import Stake, stake_of
    from pilot.security.run_rules import BACKGROUND_DENIED_READS

    return sorted(
        kind.value
        for kind in ActionType
        if stake_of(kind) in {Stake.READ, Stake.NOTHING_AT_STAKE} and kind.value not in BACKGROUND_DENIED_READS
    )


def refused_under(
    config: PilotConfig | None,
    action: Any,
    source: InvocationSource,
    scope: TaskScopeOverride | None,
    *,
    spoken: bool = False,
) -> str:
    """Why the gateway's rule (``ceiling_reason``) refuses ``action`` asked for directly under ``source`` narrowed by
    ``scope``; "" when it does not. With ``spoken`` (a person speaking asked for it) a step the voice ceiling refuses
    and a typed request may run after its card is not refused (``gateway.spoken_may_ask``). Nothing is recorded."""
    from pilot.security.gateway import ceiling_reason, spoken_may_ask, stored_steps

    if config is not None and not config.gateway.enabled:
        return ""
    profile = resolve_effective_profile(profile_for(config, source), scope)
    reason = ceiling_reason(action, source, profile, scope)
    if reason and spoken and not stored_steps(action) and spoken_may_ask(config, action, source, scope):
        return ""
    return reason


def refusals(
    gateway: Any, actions: list[Any], source: InvocationSource, override: TaskScopeOverride | None
) -> list[tuple[int, str]]:
    """(index, reason) for each of ``actions`` the gateway refuses under ``source`` and ``override``, before anything
    runs or an approval card is shown. Nothing is recorded and the critic is not asked. Uses the gateway's own preview
    when it has one; otherwise the same rule ``AgentGateway.authorize`` applies (deny list, family ceiling, root)."""
    if gateway is None or not actions:
        return []
    preview = getattr(gateway, "preview_denials", None)
    if callable(preview):
        return list(preview(list(actions), [source] * len(actions), override))
    config = getattr(gateway, "_config", None)
    if config is not None and not config.gateway.enabled:
        return []
    from pilot.security.run_rules import counts_as, opens_a_command, refused_everywhere

    profile = resolve_effective_profile(profile_for(config, source), override)
    found: list[tuple[int, str]] = []
    for index, action in enumerate(actions):
        action_type: ActionType = action.action_type
        family = action_family(ActionType.SHELL_COMMAND if opens_a_command(action) else action_type)
        tier = int(action.permission_tier)
        ceiling = profile.max_tier.get(family.value, int(PermissionTier.READ_ONLY))
        everywhere = refused_everywhere(action)
        if everywhere:
            found.append((index, everywhere))
        elif action_type.value in profile.deny_action_types or counts_as(action) & set(profile.deny_action_types):
            found.append((index, f"{action_type.value} is denied for source '{source.value}' by gateway policy."))
        elif tier > ceiling:
            found.append(
                (
                    index,
                    f"{action_type.value} (tier={PermissionTier(tier).name}, family={family.value}) exceeds the "
                    f"'{source.value}' source's allowed ceiling ({PermissionTier(ceiling).name}).",
                )
            )
        elif action.permission_tier == PermissionTier.ROOT_CRITICAL and not profile.allow_root:
            found.append((index, f"{action_type.value} requires root, which is denied for source '{source.value}'."))
    return found
