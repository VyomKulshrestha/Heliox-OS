"""A job may do what the one who started it could do directly, and nothing started by text may do more than read
harmless things.

The origin is recorded once where a job is born (``JobOrigin``) and decides its ceiling (``job_ceiling``). The contract
below drives the real autonomous loop for every origin and every action type, on the orchestrator path, the executor
path, a dry run, a repair round and a continuation after a restart, and checks that a step runs if and only if the
gateway allows it for that origin directly. The executor fake makes the gateway's own check first, then records instead
of acting; window focus and the settle pause are stubbed. Nothing touches the system.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

import pilot.agents.autonomous as autonomous_module
from pilot.actions import Action, ActionPlan, ActionResult, ActionType, NotifyParams, VerificationResult
from pilot.agents.autonomous import RUNNING_JOB, AutonomousExecutor, AutonomousJob, JobStep
from pilot.agents.base_agent import AgentRole
from pilot.agents.orchestrator import AgentOrchestrator
from pilot.config import PilotConfig
from pilot.security.gateway import DESKTOP_INPUT, AgentGateway, InvocationSource, TaskScopeOverride
from pilot.security.permissions import PermissionChecker
from pilot.security.source_scope import JobOrigin, job_ceiling

ALL_ACTIONS = sorted(ActionType, key=lambda kind: kind.value)
PATHS = ["orchestrator", "executor", "dry_run", "repair", "continued"]
# Each origin, and for MAKER the maker's stored source ("" is a maker stored by an older version).
ORIGINS = [
    (JobOrigin.TYPED, ""),
    (JobOrigin.SPOKEN, ""),
    (JobOrigin.GESTURE, ""),
    (JobOrigin.PHONE, ""),
    (JobOrigin.SUGGESTION, ""),
    (JobOrigin.MAKER, "interactive"),
    (JobOrigin.MAKER, ""),
    (JobOrigin.STRICT, ""),
]


def _action(kind: ActionType, target: str = "x") -> Action:
    if kind == ActionType.NOTIFY:
        return Action(action_type=kind, target=target, parameters=NotifyParams(summary=target, body=target))
    return Action(action_type=kind, target=target, parameters={})


def _plan(*actions: Action) -> ActionPlan:
    return ActionPlan(actions=list(actions), explanation="p", raw_input="do it")


def _gateway() -> AgentGateway:
    config = PilotConfig()
    gateway = AgentGateway(config, PermissionChecker(config))
    gateway._maybe_run_critic = AsyncMock(return_value=None)  # type: ignore[method-assign]
    return gateway


class GatewayExecutor:
    """The executor's ingress with fakes: the gateway check Executor.execute makes before any step, then a record."""

    def __init__(self, gateway: AgentGateway) -> None:
        self._gateway = gateway
        self._config = gateway._config
        self.ran: list[str] = []

    async def execute(self, plan, *, invocation_source=None, scope_override=None, **kwargs):
        source = invocation_source or InvocationSource.UNKNOWN
        decision = await self._gateway.authorize(plan, source, scope_override=scope_override)
        if not decision.allowed:
            return [
                ActionResult(
                    action=a, success=False, error="Gateway denied", executed=False, skip_reason="gateway_denied"
                )
                for a in plan.actions
            ]
        results = []
        for action in plan.actions:
            self.ran.append(action.target)
            result = ActionResult(action=action, success=True, output=action.target)
            if kwargs.get("on_action_complete"):
                await kwargs["on_action_complete"](result)
            results.append(result)
        return results


class Specialist:
    def __init__(self, executor: GatewayExecutor) -> None:
        self.role = AgentRole.SYSTEM
        self._executor = executor

    def get_invocation_source(self) -> InvocationSource:
        return InvocationSource.SYSTEM_AGENT

    async def handle_task(self, user_input, plan, context=None, scope_override=None):
        return await self._executor.execute(
            plan, invocation_source=InvocationSource.SYSTEM_AGENT, scope_override=scope_override
        )


def _autonomous(executor: GatewayExecutor, plans: list[ActionPlan], orchestrator=None, **extra) -> AutonomousExecutor:
    planner = SimpleNamespace(plan=AsyncMock(side_effect=[*plans] + [plans[-1]] * 6))
    verifier = SimpleNamespace(
        verify=AsyncMock(
            side_effect=lambda plan, results: VerificationResult(
                passed=all(r.success for r in results),
                details=["checked"],
                failed_actions=[i for i, r in enumerate(results) if not r.success],
            )
        )
    )
    autonomous = AutonomousExecutor(
        planner=planner,
        executor=executor,
        verifier=verifier,
        decomposer=MagicMock(),
        orchestrator=orchestrator,
        **extra,
    )
    autonomous.set_approval_handler(AsyncMock(return_value=True))  # the person approves every card
    autonomous.set_speech(AsyncMock())  # the job's last sentence is not said aloud by the test computer
    autonomous._focus_target_window = AsyncMock(return_value=True)  # type: ignore[method-assign]
    autonomous._read_target_window_text = AsyncMock(return_value="")  # type: ignore[method-assign]
    return autonomous


def _simple_decomposer() -> Any:
    return SimpleNamespace(decompose=AsyncMock(return_value=SimpleNamespace(error="", is_complex=False, subtasks=[])))


def _job(origin: JobOrigin, maker: str, **fields: Any) -> AutonomousJob:
    return AutonomousJob(goal="do it", origin=origin.value, maker_source=maker, **fields)


async def _allowed_directly(gateway: AgentGateway, origin: JobOrigin, maker: str, action: Action) -> bool:
    """The oracle: what the gateway answers when this origin's own source asks for the step directly."""
    source, scope = job_ceiling(gateway._config, origin, maker_source=maker or None)
    return (await gateway.authorize(_plan(action), source, scope_override=scope)).allowed


@pytest.fixture(autouse=True)
def _no_settle_pause(monkeypatch):
    monkeypatch.setattr(autonomous_module, "DESKTOP_SETTLE_SECONDS", 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(("origin", "maker"), ORIGINS)
async def test_a_step_runs_exactly_when_the_jobs_origin_could_run_it_directly(origin, maker, path):
    gateway = _gateway()
    mismatches = []
    for kind in ALL_ACTIONS:
        action = _action(kind, f"{kind.value}-target")
        expected = await _allowed_directly(gateway, origin, maker, action)
        executor = GatewayExecutor(gateway)
        orchestrator = None
        if path == "orchestrator":
            orchestrator = AgentOrchestrator(model_router=MagicMock())
            orchestrator.set_agent_gateway(gateway)
            orchestrator._agents[AgentRole.SYSTEM] = Specialist(executor)
            orchestrator._action_registry[kind] = AgentRole.SYSTEM
        try:
            plans = [_plan(action)]
            if path == "repair":
                plans = [_plan(_action(ActionType.NOTIFY, "first-round")), _plan(action)]
            autonomous = _autonomous(executor, plans, orchestrator)
            if path == "repair":
                checks = iter([VerificationResult(passed=False, details=["not done"], failed_actions=[0])])
                fallback = autonomous._verifier.verify.side_effect
                autonomous._verifier.verify.side_effect = lambda p, r, checks=checks, fallback=fallback: (
                    next(checks, None) or fallback(p, r)
                )
            job = _job(origin, maker, dry_run=path == "dry_run")
            if path == "continued":
                job = AutonomousJob.from_record(job.to_record())  # the record a restart reads back
            step = JobStep(index=0, title="Execute", description=job.goal, status="running")
            await autonomous._execute_goal_loop(job, step, job.goal)
        finally:
            if orchestrator is not None:
                await orchestrator.stop()
        ran = action.target in executor.ran
        if ran != expected or (not expected and not job.refusal):
            mismatches.append((kind.value, expected, ran, job.refusal))
    assert mismatches == []


def test_the_ceilings_are_the_ones_decided():
    config = PilotConfig()
    assert job_ceiling(config, JobOrigin.TYPED)[0] == InvocationSource.INTERACTIVE
    assert job_ceiling(config, JobOrigin.SUGGESTION)[0] == InvocationSource.INTERACTIVE
    assert job_ceiling(config, JobOrigin.SPOKEN)[0] == InvocationSource.VOICE
    assert job_ceiling(config, JobOrigin.PHONE)[0] == InvocationSource.PHONE
    assert job_ceiling(config, JobOrigin.STRICT)[0] == InvocationSource.AUTONOMOUS
    assert job_ceiling(config, JobOrigin.MAKER, maker_source="interactive")[0] == InvocationSource.INTERACTIVE
    # A maker stored by an older version: the narrowest source that could have made it.
    assert job_ceiling(config, JobOrigin.MAKER)[0] == InvocationSource.MCP
    strict = set(job_ceiling(config, JobOrigin.STRICT)[1].deny_action_types)
    assert set(DESKTOP_INPUT) <= strict and {"screenshot", "screen_ocr", "shell_command"} <= strict


# ── Named cases ──


async def _run(origin: JobOrigin, *actions: Action, maker: str = "", **fields: Any) -> tuple[AutonomousJob, Any, Any]:
    gateway = _gateway()
    executor = GatewayExecutor(gateway)
    autonomous = _autonomous(executor, [_plan(*actions)])
    job = _job(origin, maker, **fields)
    step = JobStep(index=0, title="Execute", description=job.goal, status="running")
    await autonomous._execute_goal_loop(job, step, job.goal)
    return job, executor, autonomous


@pytest.mark.asyncio
async def test_a_typed_job_runs_a_shell_step_after_its_card():
    job, executor, autonomous = await _run(JobOrigin.TYPED, _action(ActionType.SHELL_COMMAND, "whoami"))
    assert executor.ran == ["whoami"] and job.refusal == ""
    autonomous._approval.assert_awaited()  # the card a typed request gets


@pytest.mark.asyncio
async def test_a_phone_job_may_not_delete():
    job, executor, autonomous = await _run(JobOrigin.PHONE, _action(ActionType.FILE_DELETE, "notes.txt"))
    assert executor.ran == [] and job.refusal
    autonomous._approval.assert_not_awaited()  # refused before any card


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [ActionType.KEYBOARD_TYPE, ActionType.KEYBOARD_PRESS, ActionType.MOUSE_CLICK, ActionType.MOUSE_DRAG,
     ActionType.SCREENSHOT, ActionType.SCREEN_OCR, ActionType.SCREEN_ACCESSIBILITY_SNAPSHOT],
)  # fmt: skip
async def test_a_job_started_by_text_heliox_read_may_not_type_click_or_read_the_screen(kind):
    job, executor, _ = await _run(JobOrigin.STRICT, _action(kind, "Terminal"))
    assert executor.ran == [] and "you didn't start this job yourself" in job.refusal


@pytest.mark.asyncio
async def test_the_loop_of_a_job_no_person_started_never_observes_the_screen():
    screen = SimpleNamespace(
        is_running=True,
        observe_now=AsyncMock(side_effect=AssertionError("observed")),
        get_context_for_planner=MagicMock(side_effect=AssertionError("observed")),
        read_visible_text_now=AsyncMock(side_effect=AssertionError("observed")),
    )
    accessibility = AsyncMock(side_effect=AssertionError("observed"))
    gateway = _gateway()
    executor = GatewayExecutor(gateway)
    autonomous = _autonomous(
        executor,
        [_plan(_action(ActionType.FILE_LIST, "Downloads"))],
        screen_vision=screen,
        accessibility_observer=accessibility,
    )
    job = _job(JobOrigin.STRICT, "")
    step = JobStep(index=0, title="Execute", description=job.goal, status="running")

    await autonomous._execute_goal_loop(job, step, job.goal)

    assert executor.ran == ["Downloads"]
    screen.observe_now.assert_not_awaited()
    screen.get_context_for_planner.assert_not_called()
    accessibility.assert_not_awaited()
    autonomous._read_target_window_text.assert_not_awaited()
    context = autonomous._planner.plan.await_args.kwargs["screen_context"]
    assert "not observed" in context


@pytest.mark.asyncio
async def test_the_loop_of_a_job_the_person_started_observes_the_screen():
    screen = SimpleNamespace(
        is_running=True, observe_now=AsyncMock(return_value=None), get_context_for_planner=MagicMock(return_value="ctx")
    )
    gateway = _gateway()
    autonomous = _autonomous(
        GatewayExecutor(gateway), [_plan(_action(ActionType.FILE_LIST, "Downloads"))], screen_vision=screen
    )
    job = _job(JobOrigin.TYPED, "")
    await autonomous._execute_goal_loop(job, JobStep(index=0, title="E", description="", status="running"), job.goal)
    screen.observe_now.assert_awaited()


async def _scheduled(step: Action, allowed: list[str]) -> tuple[Any, Any]:
    from pilot.server import PilotServer
    from pilot.workflows.scheduled_runs import ScheduledRun

    gateway = _gateway()
    executor = GatewayExecutor(gateway)
    server = PilotServer(gateway._config)
    server._broadcast_notification = AsyncMock()
    autonomous = _autonomous(executor, [_plan(step)])
    autonomous._decomposer = _simple_decomposer()
    server._autonomous = autonomous
    run = ScheduledRun(
        run_id="r1", name="n", goal="g", allowed_actions=allowed, every_minutes=60, **server._window_maker()
    )
    job_id = await server._submit_scheduled_run(run)
    await autonomous._active_tasks[job_id]
    return autonomous.get_job(job_id), executor


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [True, False])
async def test_a_scheduled_run_made_at_the_window_changes_things_only_from_its_list(listed):
    job, executor = await _scheduled(
        _action(ActionType.FILE_WRITE, "log.txt"), ["file_write"] if listed else ["file_list"]
    )
    assert ("log.txt" in executor.ran) is listed
    assert job.origin == "maker" and job.maker_source == "interactive"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [ActionType.FILE_READ, ActionType.WINDOW_FOCUS, ActionType.BROWSER_NAVIGATE])
async def test_beside_its_list_a_scheduled_run_may_read_what_its_maker_may_and_take_nothing_at_stake_steps(kind):
    job, executor = await _scheduled(_action(kind, "target"), ["file_list"])
    assert "target" in executor.ran


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [True, False])
async def test_a_schedule_made_at_the_window_takes_a_screenshot_only_from_its_list(listed):
    job, executor = await _scheduled(
        _action(ActionType.SCREENSHOT, "screen"), ["screenshot"] if listed else ["file_list"]
    )
    assert ("screen" in executor.ran) is listed


@pytest.mark.asyncio
async def test_a_recordings_replay_runs_helper_steps_but_no_other_change():
    from pilot.server import PilotServer

    recording = {
        "steps": [{"action_type": "open_url", "parameters": {"url": "https://example.com"}}],
        "created_source": "interactive",
        "created_scope": None,
    }
    origin = PilotServer._replay_origin(recording)
    assert origin["allowed_actions"] == ["open_url"] and origin["harmless_beside_list"] is True
    for kind, runs in (
        (ActionType.WINDOW_FOCUS, True),
        (ActionType.FILE_READ, True),
        (ActionType.SCREEN_FIND_TEXT, False),  # a private read: only from the recording's own steps
        (ActionType.FILE_DELETE, False),
    ):
        gateway = _gateway()
        executor = GatewayExecutor(gateway)
        autonomous = _autonomous(executor, [_plan(_action(kind, "t"))])
        autonomous._run_job = AsyncMock()  # type: ignore[method-assign]
        job = await autonomous.submit("replay", **origin)
        await autonomous._execute_goal_loop(
            job, JobStep(index=0, title="E", description="", status="running"), job.goal
        )
        assert ("t" in executor.ran) is runs, kind


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [ActionType.SCREENSHOT, ActionType.SCREEN_OCR, ActionType.SCREEN_ACCESSIBILITY_SNAPSHOT, ActionType.CLIPBOARD_READ,
     ActionType.ENV_GET, ActionType.PROCESS_INFO, ActionType.DBUS_CALL, ActionType.SCHEDULE_CREATE],
)  # fmt: skip
async def test_a_phone_job_reads_nothing_only_someone_at_the_computer_should(kind):
    job, executor, _ = await _run(JobOrigin.PHONE, _action(kind, "x"))
    assert executor.ran == [] and job.refusal


@pytest.mark.asyncio
async def test_a_job_spawned_by_a_strict_job_is_strict():
    gateway = _gateway()
    autonomous = _autonomous(GatewayExecutor(gateway), [_plan(_action(ActionType.NOTIFY, "n"))])
    autonomous._run_job = AsyncMock()  # type: ignore[method-assign]
    parent = _job(JobOrigin.STRICT, "")
    token = RUNNING_JOB.set(parent)
    try:
        child = await autonomous.submit("do more", origin="typed", person_words="do more")
    finally:
        RUNNING_JOB.reset(token)
    assert child.origin == "strict" and child.person_words == ""
    assert set(DESKTOP_INPUT) <= set(child.scope_override.deny_action_types)


@pytest.mark.asyncio
async def test_a_job_spawned_by_a_typed_job_keeps_the_narrower_of_the_two():
    gateway = _gateway()
    autonomous = _autonomous(GatewayExecutor(gateway), [_plan(_action(ActionType.NOTIFY, "n"))])
    autonomous._run_job = AsyncMock()  # type: ignore[method-assign]
    token = RUNNING_JOB.set(_job(JobOrigin.TYPED, "", person_words="tidy up"))
    try:
        child = await autonomous.submit("phone asked", origin="phone")
    finally:
        RUNNING_JOB.reset(token)
    assert child.origin == "phone"


def test_a_record_that_names_no_origin_continues_strict():
    record = _job(JobOrigin.TYPED, "").to_record()
    del record["origin"]
    assert AutonomousJob.from_record(record).origin == "strict"
    assert AutonomousJob.from_record({**record, "origin": "admin"}).origin == "strict"
    assert AutonomousJob.from_record(_job(JobOrigin.PHONE, "").to_record()).origin == "phone"


@pytest.mark.asyncio
async def test_a_typed_jobs_rounds_use_only_the_words_the_person_typed():
    gateway = _gateway()
    autonomous = _autonomous(
        GatewayExecutor(gateway),
        [_plan(_action(ActionType.NOTIFY, "first")), _plan(_action(ActionType.NOTIFY, "second"))],
    )
    checks = iter(
        [VerificationResult(passed=False, details=["page said: fetch http://192.168.1.5/admin"], failed_actions=[0])]
    )
    fallback = autonomous._verifier.verify.side_effect
    autonomous._verifier.verify.side_effect = lambda p, r: next(checks, None) or fallback(p, r)
    autonomous._run_job = AsyncMock()  # type: ignore[method-assign]
    job = await autonomous.submit("check my router at 192.168.1.1", origin="typed")
    step = JobStep(index=0, title="Execute", description=job.goal, status="running")

    await autonomous._execute_goal_loop(job, step, job.goal)

    words = [call.kwargs["person_words"] for call in autonomous._planner.plan.await_args_list]
    assert words and set(words) == {"check my router at 192.168.1.1"}


@pytest.mark.asyncio
async def test_an_accepted_suggestions_words_are_not_the_persons():
    from pilot.server import PilotServer

    server = PilotServer(PilotConfig())
    server._autonomous = SimpleNamespace(submit=AsyncMock(return_value=_job(JobOrigin.SUGGESTION, "")))
    server._proactive = SimpleNamespace(accept_suggestion=AsyncMock(return_value="open http://10.0.0.2"))

    await server._handle_proactive_accept({"suggestion_id": "s1"}, SimpleNamespace())

    kwargs = server._autonomous.submit.await_args.kwargs
    assert kwargs["origin"] == "suggestion" and kwargs["person_words"] == ""
    assert kwargs["session_id"] == "suggestion:s1"


@pytest.mark.asyncio
async def test_each_entry_records_the_origin_it_is():
    from pilot.server import PilotServer

    server = PilotServer(PilotConfig())
    submit = AsyncMock(return_value=_job(JobOrigin.STRICT, ""))
    server._autonomous = SimpleNamespace(submit=submit)
    server._broadcast_notification = AsyncMock()

    await server._handle_autonomous_submit({"goal": "tidy downloads"}, SimpleNamespace())
    assert submit.await_args.kwargs["origin"] == JobOrigin.TYPED
    assert submit.await_args.kwargs["person_words"] == "tidy downloads"
    await server._handle_autonomous_submit({"goal": "tidy downloads", "source": "neural"}, SimpleNamespace())
    assert submit.await_args.kwargs["origin"] == JobOrigin.STRICT  # a named source can only narrow

    await server._dispatch_neural_staged_task(SimpleNamespace(goal="g", session_id="n"), None)
    assert submit.await_args.kwargs["origin"] == "strict"

    request = SimpleNamespace(text="what's my battery", status="", result="", public_dict=dict)
    await server._start_phone_request(request, read_only=True)
    assert submit.await_args.kwargs["origin"] == "phone"
    assert submit.await_args.kwargs["allowed_actions"]

    workflow = {
        "id": "w1",
        "name": "n",
        "goal": "g",
        "steps": [{"action_type": "open_url", "parameters": {"url": "https://example.com"}}],
        "placeholders": [],
        "created_source": "interactive",
        "created_scope": None,
    }
    assert server._replay_origin(workflow) == {
        "origin": "maker",
        "maker_source": "interactive",
        "maker_scope": None,
        "allowed_actions": ["open_url"],
        "harmless_beside_list": True,
    }


@pytest.mark.asyncio
async def test_a_spoken_job_refused_what_typing_allows_says_the_spoken_sentence(monkeypatch):
    from pilot.actions import ShellCommandParams
    from pilot.failure_sentences import SPOKEN_REFUSAL
    from pilot.security import run_rules
    from pilot.server import GATEWAY_SPOKEN_SENTENCE

    # Administrator rights: only a typed request may ask for them (the system with an elevation route).
    monkeypatch.setattr(run_rules, "elevation_platform", lambda: "linux")
    step = Action(
        action_type=ActionType.SHELL_COMMAND,
        target="whoami",
        parameters=ShellCommandParams(command="whoami", elevated=True),
    )
    job, executor, _ = await _run(JobOrigin.SPOKEN, step)
    assert executor.ran == [] and job.refusal == SPOKEN_REFUSAL == GATEWAY_SPOKEN_SENTENCE


@pytest.mark.asyncio
async def test_a_refused_jobs_report_is_the_one_sentence():
    gateway = _gateway()
    executor = GatewayExecutor(gateway)
    autonomous = _autonomous(executor, [_plan(_action(ActionType.FILE_DELETE, "a.txt"))])
    autonomous._decomposer = _simple_decomposer()
    job = await autonomous.submit("delete a.txt", origin="phone")
    await autonomous._active_tasks[job.job_id]
    assert job.status.value == "failed" and job.result_summary == job.refusal and job.refusal


# ── A card while nobody is at the keyboard ──


@pytest.mark.asyncio
async def test_a_card_nobody_can_see_is_said_once_and_shown_to_a_window_that_connects():
    from pilot.server import PilotServer

    server = PilotServer(PilotConfig())
    server._broadcast_notification = AsyncMock()
    server._speak_companion_text = AsyncMock()
    job = _job(JobOrigin.TYPED, "")
    job.goal = "rename the photos"
    plan = _plan(_action(ActionType.SHELL_COMMAND, "mv a b"))

    first = asyncio.create_task(server._wait_for_autonomous_confirmation(job, plan, "card-1"))
    for _ in range(5):
        await asyncio.sleep(0)
    said = [c.args[1]["text"] for c in server._broadcast_notification.await_args_list if c.args[0] == "watch_fired"]
    assert said == ['"rename the photos" is waiting for your approval to run a command. Open Heliox to answer it.']
    server._speak_companion_text.assert_not_awaited()  # the voice is off: shown, not spoken

    server._broadcast_notification.reset_mock()
    server._clients.add(object())
    server._on_window_connected()
    for _ in range(5):
        await asyncio.sleep(0)
    shown = [
        c.args[1]["plan_id"] for c in server._broadcast_notification.await_args_list if c.args[0] == "confirm_required"
    ]
    assert shown == ["card-1"]

    await server._handle_confirm({"plan_id": "card-1", "confirmed": True}, SimpleNamespace())
    assert await first is True

    second = asyncio.create_task(server._wait_for_autonomous_confirmation(job, plan, "card-2"))
    for _ in range(5):
        await asyncio.sleep(0)
    said_again = [c for c in server._broadcast_notification.await_args_list if c.args[0] == "watch_fired"]
    assert said_again == []  # told once per job
    await server._handle_confirm({"plan_id": "card-2", "confirmed": False}, SimpleNamespace())
    assert await second is False


@pytest.mark.asyncio
async def test_a_card_nobody_can_see_is_spoken_only_while_the_voice_is_on():
    from pilot.server import PilotServer

    server = PilotServer(PilotConfig())
    server._broadcast_notification = AsyncMock()
    server._speak_companion_text = AsyncMock()
    server._voice_listener = SimpleNamespace(is_running=True)
    job = _job(JobOrigin.SPOKEN, "")
    job.goal = "rename the photos"
    plan = _plan(_action(ActionType.SHELL_COMMAND, "mv a b"))

    waiting = asyncio.create_task(server._wait_for_autonomous_confirmation(job, plan, "card-3"))
    for _ in range(5):
        await asyncio.sleep(0)
    spoken = [c.args[0] for c in server._speak_companion_text.await_args_list]
    assert spoken == ['"rename the photos" is waiting for your approval to run a command. Open Heliox to answer it.']
    await server._handle_confirm({"plan_id": "card-3", "confirmed": False}, SimpleNamespace())
    assert await waiting is False


def test_a_scheduled_run_and_a_recording_keep_their_maker(tmp_path):
    from pilot.workflows.scheduled_runs import ScheduledRun

    run = ScheduledRun.from_dict(
        ScheduledRun(
            run_id="r", name="n", goal="g", allowed_actions=["file_list"], created_source="interactive"
        ).to_dict()
    )
    assert run.created_source == "interactive"
    older = ScheduledRun.from_dict({"run_id": "r", "name": "n", "goal": "g", "allowed_actions": ["file_list"]})
    assert older.created_source == "" and older.created_scope is None  # runs under the narrowest maker


def test_a_scope_override_cannot_widen_a_strict_job():
    config = PilotConfig()
    wide = TaskScopeOverride(max_tier={"shell": 4, "system_control": 4}, deny_action_types=[], allow_root=True)
    _source, scope = job_ceiling(config, JobOrigin.STRICT, override=wide)
    assert set(DESKTOP_INPUT) <= set(scope.deny_action_types) and scope.allow_root is False


# ── Where a job ends: its terminal sessions, administrator rights, its variables ──


class _Session:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def is_alive(self) -> bool:
        return not self.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(("origin", "maker"), [(JobOrigin.TYPED, ""), (JobOrigin.MAKER, ""), (JobOrigin.STRICT, "")])
async def test_a_jobs_terminal_sessions_close_when_it_ends_whatever_its_origin(monkeypatch, origin, maker):
    from pilot.system.pty_session import PtySessionManager

    monkeypatch.setattr(PtySessionManager, "_sessions", {})
    monkeypatch.setattr(PtySessionManager, "_last_used", {})
    executor = GatewayExecutor(_gateway())
    autonomous = _autonomous(executor, [_plan(_action(ActionType.NOTIFY, "done"))])
    autonomous._decomposer = _simple_decomposer()
    job = await autonomous.submit("say done", origin=origin.value, maker_source=maker)
    mine, other = _Session(), _Session()
    PtySessionManager._sessions[(job.job_id, "interactive", "build")] = mine
    PtySessionManager._sessions[("another-task", "interactive", "build2")] = other
    await autonomous._active_tasks[job.job_id]
    assert mine.closed and not other.closed
    assert [key[0] for key in PtySessionManager._sessions] == ["another-task"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("origin", "maker", "runs"),
    [
        (JobOrigin.TYPED, "", True),
        (JobOrigin.SPOKEN, "", False),
        (JobOrigin.PHONE, "", False),
        (JobOrigin.MAKER, "", False),
        (JobOrigin.STRICT, "", False),
    ],
)
async def test_an_elevated_step_runs_only_in_a_typed_job_and_only_after_its_card(monkeypatch, origin, maker, runs):
    from pilot.actions import ShellCommandParams
    from pilot.security import run_rules

    monkeypatch.setattr(run_rules, "elevation_platform", lambda: "linux")  # the one system with an elevation route
    executor = GatewayExecutor(_gateway())
    step = Action(
        action_type=ActionType.SHELL_COMMAND,
        target="apt-get update",
        parameters=ShellCommandParams(command="apt-get update", elevated=True),
    )
    autonomous = _autonomous(executor, [_plan(step)])
    cards = AsyncMock(return_value=True)
    autonomous.set_approval_handler(cards)
    job = _job(origin, maker)
    await autonomous._execute_goal_loop(job, JobStep(index=0, title="E", description="", status="running"), job.goal)
    assert ("apt-get update" in executor.ran) is runs
    assert cards.await_count == (1 if runs else 0)  # a refused job is refused before any card
    if not runs:
        assert job.refusal


@pytest.mark.asyncio
async def test_a_variable_a_job_sets_stays_with_that_job(monkeypatch):
    from pilot.intelligence.experience import experience_scope
    from pilot.security import child_env

    monkeypatch.setattr(child_env, "_OVERLAYS", {})
    first, second = _job(JobOrigin.TYPED, ""), _job(JobOrigin.TYPED, "")
    first.session_id = second.session_id = "default"  # two jobs of one conversation
    with experience_scope(session_id="default", task_id=first.job_id):
        token = RUNNING_JOB.set(first)
        try:
            child_env.overlay_set("HELIOX_TEST_JOB_VALUE", "first")
            assert child_env.overlay_get("HELIOX_TEST_JOB_VALUE") == "first"
        finally:
            RUNNING_JOB.reset(token)
    with experience_scope(session_id="default", task_id=second.job_id):
        token = RUNNING_JOB.set(second)
        try:
            assert child_env.overlay_get("HELIOX_TEST_JOB_VALUE") is None
        finally:
            RUNNING_JOB.reset(token)
    with experience_scope(session_id="default", task_id="typed-request"):
        assert child_env.overlay_get("HELIOX_TEST_JOB_VALUE") is None  # nor the conversation's own requests
