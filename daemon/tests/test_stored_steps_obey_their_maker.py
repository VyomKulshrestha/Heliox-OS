"""A trigger's stored steps obey the ceiling of whoever made the trigger, when it is made and at every fire.

What is enforced, with fakes (nothing is fetched, no picture is taken, no command runs):
- At creation, in the preview before any card and in the gateway at run time, each stored step is judged as if the
  trigger's maker had asked for that step directly (carried by the specialist that would carry it, under the maker's
  scope); a step the maker could not run means nothing is stored, and the reply says which step. A system schedule's
  command is judged as the shell command it will run.
- The trigger records its maker's source and scope; a fire runs the steps under ``trigger_steps`` narrowed by them,
  checked again then, and a step refused then is not run: the fire waits, said once.
- A trigger stored without its maker fires under the narrowest source that could have made it.
- A resumed plan approved on a card stores its trigger's steps as approved.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from pilot.actions import (
    Action,
    ActionPlan,
    ActionResult,
    ActionType,
    ApiRequestParams,
    FileParams,
    PermissionTier,
    ScheduleParams,
    TriggerParams,
)
from pilot.agents.planner import Planner
from pilot.config import PilotConfig
from pilot.security.gateway import DEFAULT_SOURCE_PROFILES, AgentGateway, InvocationSource, ceiling_reason
from pilot.security.source_scope import CREATING, source_scope
from pilot.system import triggers

LOCAL = "http://192.168.1.1/"


def _variants(action_type: ActionType) -> list[Action]:
    found = []
    for params in ({}, {"method": "POST"}, {"allow_private_network": True}):
        try:
            parsed = Planner._parse_parameters(action_type, dict(params))
        except Exception:  # noqa: BLE001 - this action takes no such parameter
            continue
        found.append(Action(action_type=action_type, target="t", parameters=parsed))
    return found


def _trigger(*steps: Action) -> Action:
    return Action(
        action_type=ActionType.TRIGGER_CREATE,
        target="t",
        parameters=TriggerParams(
            name="t",
            action_command="do what the steps say",
            trigger_type="file_modified",
            condition={"path": "C:\\w\\a.txt"},
            steps=list(steps),
        ),
    )


def _shot() -> Action:
    from pilot.actions import ScreenshotParams

    return Action(action_type=ActionType.SCREENSHOT, target="screen", parameters=ScreenshotParams())


@pytest.fixture
async def carriers():
    """The orchestrator's own choice of specialist for a step, from the daemon's agents (fakes for their tools)."""
    from pilot.agents.agent_mesh import AgentMesh
    from pilot.agents.orchestrator import AgentOrchestrator
    from pilot.agents.registry import AgentRegistry

    orchestrator = AgentOrchestrator(MagicMock(), agent_mesh=AgentMesh())
    AgentRegistry.discover_agents()
    offered = {"executor": MagicMock(), "background_manager": MagicMock(), "model_router": MagicMock(),
               "config": PilotConfig(), "vault": MagicMock(), "memory": MagicMock()}  # fmt: skip
    for cls in AgentRegistry.get_all_agents().values():
        parameters = inspect.signature(cls.__init__).parameters
        orchestrator.register_agent(cls(**{k: v for k, v in offered.items() if k in parameters}))
    yield lambda steps: orchestrator.invocation_sources(ActionPlan(actions=list(steps)))
    await orchestrator.stop()


def _gateway(resolver: Any = None, config: PilotConfig | None = None) -> AgentGateway:
    gateway = AgentGateway(config or PilotConfig(), MagicMock())
    gateway.set_carrier_resolver(resolver)
    return gateway


# ── The contract ─────────────────────────────────────────────────────


def _may_make_triggers(gateway: AgentGateway, source: InvocationSource) -> bool:
    scope = source_scope(None, source)
    return not gateway.preview_denials([_trigger()], [InvocationSource.AUTOMATION_AGENT], scope)


@pytest.mark.parametrize("source", [s for s in InvocationSource if s.value in DEFAULT_SOURCE_PROFILES], ids=str)
async def test_a_stored_step_is_kept_and_fires_exactly_when_its_maker_could_run_it_directly(source, carriers) -> None:
    gateway = _gateway(carriers)
    if not _may_make_triggers(gateway, source):
        pytest.skip(f"{source.value} may not make a trigger at all")
    scope = source_scope(None, source)
    for action_type in ActionType:
        if action_type in {ActionType.TRIGGER_CREATE, ActionType.SCHEDULE_CREATE, ActionType.TRIGGER_DELETE,
                           ActionType.TRIGGER_START, ActionType.TRIGGER_STOP, ActionType.SCHEDULE_DELETE}:  # fmt: skip
            continue
        for step in _variants(action_type):
            if step.permission_tier == PermissionTier.ROOT_CRITICAL:
                continue  # a stored step never runs as root
            [carrier] = carriers([step])
            profile = gateway._profile_for(carrier)
            from pilot.security.gateway import resolve_effective_profile

            direct = not ceiling_reason(
                step, carrier, resolve_effective_profile(profile, scope), scope, gateway._allowances_for(carrier)
            )
            created = not gateway.preview_denials([_trigger(step)], [InvocationSource.AUTOMATION_AGENT], scope)
            fires = not gateway.steps_reason([step], source, scope)
            label = (source.value, action_type.value, step.permission_tier.name)
            assert created == direct, label
            assert fires == created, label


# ── Creation ─────────────────────────────────────────────────────────


async def test_a_background_job_cannot_store_a_screenshot_and_a_typed_or_spoken_request_can(carriers) -> None:
    gateway = _gateway(carriers)
    outer = [InvocationSource.AUTOMATION_AGENT]
    job = source_scope(None, InvocationSource.AUTONOMOUS)
    assert gateway.preview_denials([_trigger(_shot())], outer, job)
    assert gateway.preview_denials([_trigger(_shot())], outer, source_scope(None, InvocationSource.INTERACTIVE)) == []
    assert gateway.preview_denials([_trigger(_shot())], outer, source_scope(None, InvocationSource.VOICE)) == []


async def test_a_spoken_trigger_cannot_store_a_step_to_a_local_address(carriers) -> None:
    gateway = _gateway(carriers)
    step = Action(action_type=ActionType.API_REQUEST, target=LOCAL,
                  parameters=ApiRequestParams(url=LOCAL, allow_private_network=True))  # fmt: skip
    voice = source_scope(None, InvocationSource.VOICE)
    [(index, reason)] = gateway.preview_denials([_trigger(step)], [InvocationSource.AUTOMATION_AGENT], voice)
    assert reason.startswith("Step 1 of the trigger (api_request) may not be stored")
    typed = source_scope(None, InvocationSource.INTERACTIVE)
    assert gateway.preview_denials([_trigger(step)], [InvocationSource.AUTOMATION_AGENT], typed) == []


async def test_the_gateway_at_run_time_refuses_what_the_preview_refuses(carriers) -> None:
    gateway = _gateway(carriers)
    decision = await gateway.authorize(
        ActionPlan(actions=[_trigger(_shot())]),
        InvocationSource.AUTOMATION_AGENT,
        scope_override=source_scope(None, InvocationSource.AUTONOMOUS),
        critic_already_reviewed=True,
    )
    assert decision.allowed is False and "may not be stored" in decision.reasons[0]


def test_a_spoken_schedule_cannot_store_a_shell_command() -> None:
    gateway = _gateway()
    schedule = Action(action_type=ActionType.SCHEDULE_CREATE, target="nightly",
                      parameters=ScheduleParams(name="nightly", command="del C:\\w\\*.tmp", schedule="0 2 * * *"))  # fmt: skip
    voice = source_scope(None, InvocationSource.VOICE)
    [(_i, reason)] = gateway.preview_denials([schedule], [InvocationSource.VOICE], voice)
    assert reason.startswith("Step 1 of the schedule (shell_command) may not be stored")
    assert gateway.preview_denials([schedule], [InvocationSource.INTERACTIVE], None) == []


def test_the_reply_names_the_refused_step() -> None:
    from pilot.server import _stored_step_sentence

    reason = "Step 2 of the trigger (screenshot) may not be stored: screenshot is denied for source 'vision_agent'."
    assert _stored_step_sentence(["other", reason]) == (
        "I didn't make that trigger: its step 2, screenshot, isn't allowed for a request like this one, so nothing "
        "was stored."
    )


async def test_the_trigger_records_who_made_it(tmp_path, monkeypatch) -> None:
    from tests.test_failed_actions_are_failures import _executor

    engine = triggers.TriggerEngine()
    engine.attach_store(tmp_path / "triggers.json")
    monkeypatch.setattr(triggers, "_engine", engine)
    voice = source_scope(None, InvocationSource.VOICE)
    step = Action(action_type=ActionType.FILE_WRITE, target="C:\\w\\log.txt",
                  parameters=FileParams(path="C:\\w\\log.txt", content="seen", append=True))  # fmt: skip
    token = CREATING.set((InvocationSource.VOICE, voice))
    try:
        result = await _executor(ActionType.TRIGGER_CREATE, "_exec_trigger_create")._execute_single(
            _trigger(step), snapshot_id=None
        )
    finally:
        CREATING.reset(token)
    assert result.success, result.error
    [made] = engine._triggers.values()
    assert made.created_source == "voice" and made.created_scope == voice.model_dump(mode="json")
    again = triggers.TriggerEngine()
    again.attach_store(tmp_path / "triggers.json")
    [loaded] = again._triggers.values()
    assert (loaded.created_source, loaded.created_scope) == ("voice", voice.model_dump(mode="json"))
    await engine.stop()


# ── Fires ────────────────────────────────────────────────────────────


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def execute(self, plan: ActionPlan, **kwargs: Any) -> list[ActionResult]:
        self.calls.append(kwargs)
        return [ActionResult(action=a, success=True, output="ok") for a in plan.actions]


def _server(executor: Any):
    from pilot.server import PilotServer

    server = PilotServer(PilotConfig())
    server._running = True
    server._executor = executor
    server._broadcast_notification = AsyncMock()
    server._speak_companion_text = AsyncMock()
    server._task_receipts = None
    server._agent_gateway = AgentGateway(server.config, MagicMock())
    server._orchestrator = None
    server._autonomous = SimpleNamespace(submit=AsyncMock(return_value=SimpleNamespace(job_id="job-1")))
    return server


def _told(server) -> list[str]:
    return [c.args[1]["text"] for c in server._broadcast_notification.await_args_list if c.args[0] == "watch_fired"]


def _stored(engine: triggers.TriggerEngine, step: Action, source: str, scope: Any) -> triggers.Trigger:
    return engine.create_trigger(
        "t", "file_modified", {"path": "C:\\w\\a.txt"}, "x", steps=[step], steps_approved=True,
        created_source=source, created_scope=scope.model_dump(mode="json") if scope is not None else None,
    )  # fmt: skip


@pytest.fixture
def engine(tmp_path, monkeypatch) -> triggers.TriggerEngine:
    fresh = triggers.TriggerEngine()
    fresh.attach_store(tmp_path / "triggers.json")
    monkeypatch.setattr(triggers, "_engine", fresh)
    return fresh


async def test_a_fire_runs_under_its_makers_scope(engine) -> None:
    typed = source_scope(None, InvocationSource.INTERACTIVE)
    made = _stored(engine, _shot(), "interactive", typed)
    recorder = _Recorder()
    server = _server(recorder)
    await server._dispatch_reactive_trigger(made)
    [call] = recorder.calls
    assert call["invocation_source"] == InvocationSource.TRIGGER_STEPS
    assert call["scope_override"].model_dump(mode="json") == typed.model_dump(mode="json")


async def test_a_step_its_maker_may_no_longer_run_waits_and_is_said_once(engine) -> None:
    from pilot.security.gateway import SourceProfile

    typed = source_scope(None, InvocationSource.INTERACTIVE)
    made = _stored(engine, _shot(), "interactive", typed)
    recorder = _Recorder()
    server = _server(recorder)
    # The person tightened the typed profile since: screenshots are no longer allowed from it.
    server.config.gateway.source_profiles["interactive"] = SourceProfile(
        max_tier=dict(DEFAULT_SOURCE_PROFILES["interactive"].max_tier),
        deny_action_types=["screenshot"],
        allow_root=True,
    )
    await server._dispatch_reactive_trigger(made)
    await server._dispatch_reactive_trigger(engine.get_trigger(made.id))
    assert recorder.calls == []
    assert len(_told(server)) == 1 and "not allowed from where the trigger was made" in _told(server)[0]
    assert engine.get_trigger(made.id).pending["why"] == "not allowed"


async def test_a_trigger_stored_without_its_maker_fires_under_the_narrowest_scope(engine) -> None:
    shell = Action(action_type=ActionType.SHELL_COMMAND, target="echo hi",
                   parameters=Planner._parse_parameters(ActionType.SHELL_COMMAND, {"command": "echo hi"}))  # fmt: skip
    made = _stored(engine, shell, "", None)
    recorder = _Recorder()
    server = _server(recorder)
    await server._dispatch_reactive_trigger(made)
    assert recorder.calls == [] and engine.get_trigger(made.id).pending["why"] == "not allowed"


async def test_a_trigger_stored_as_words_fires_as_a_job_no_wider_than_its_maker(engine) -> None:
    voice = source_scope(None, InvocationSource.VOICE)
    made = engine.create_trigger("t", "file_modified", {"path": "C:\\w\\a.txt"}, "Back up the notes folder",
                                 created_source="voice", created_scope=voice.model_dump(mode="json"))  # fmt: skip
    server = _server(_Recorder())
    await server._dispatch_reactive_trigger(made)
    kwargs = server._autonomous.submit.await_args.kwargs
    assert (kwargs["origin"], kwargs["maker_source"]) == ("maker", "voice")
    assert kwargs["maker_scope"] == voice.model_dump(mode="json")
    from pilot.security.gateway import TaskScopeOverride
    from pilot.security.source_scope import JobOrigin, job_ceiling

    source, scope = job_ceiling(
        None, JobOrigin.MAKER, maker_source="voice", maker_scope=TaskScopeOverride.model_validate(kwargs["maker_scope"])
    )
    assert source == InvocationSource.VOICE and scope.model_dump(mode="json") == voice.model_dump(mode="json")


# ── A resumed plan ───────────────────────────────────────────────────


async def test_a_resumed_plan_approved_on_its_card_runs_as_approved(tmp_path) -> None:
    from pilot.workflows.checkpoints import WorkflowCheckpointStore
    from tests.test_resume_needs_approval import Person, _ws
    from tests.test_resume_needs_approval import _server as _resume_server

    checkpoints = WorkflowCheckpointStore(tmp_path / "checkpoints.db")
    seen: list[bool] = []
    server, _recorder = _resume_server(checkpoints, Person(confirmed=True))

    async def execute(plan, **kwargs):
        seen.append(kwargs.get("user_confirmed", False))
        return [ActionResult(action=a, success=True, output="ok") for a in plan.actions]

    server._executor = SimpleNamespace(execute=execute)
    plan = ActionPlan(actions=[_trigger(_shot())], explanation="x", raw_input="make a trigger")
    await checkpoints.start_plan("plan-1", "make a trigger", plan)
    await server._handle_resume_plan({"plan_id": "plan-1"}, _ws())
    assert seen == [True]
