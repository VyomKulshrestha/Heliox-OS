"""A step that fails validation is never dropped quietly (pilot.agents.left_out): the approval card names it and the
approved rest runs, or the plan does not start; the result never says the whole request was done."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pilot.actions import (
    Action,
    ActionPlan,
    ActionResult,
    ActionType,
    CalendarParams,
    FileParams,
    KeyboardParams,
    OpenApplicationParams,
    PackageParams,
    ScheduleParams,
    ShellCommandParams,
    SystemInfoParams,
    VerificationResult,
)
from pilot.agents.autonomous import AutonomousExecutor
from pilot.agents.base_agent import AgentRole
from pilot.agents.executor import Executor
from pilot.agents.left_out import LEFT_OUT, NOT_STARTED, VALIDATION_FAILED, card_line, steps_left_out
from pilot.agents.orchestrator import AgentOrchestrator
from pilot.agents.verifier import Verifier
from pilot.config import PilotConfig
from pilot.conversation.layer import SPOKEN_WORD_CAP
from pilot.response_contract import failure_reply
from pilot.security.audit import AuditLogger
from pilot.security.gateway import InvocationSource
from pilot.security.permissions import PermissionChecker
from pilot.security.validator import ActionValidator
from pilot.server import _is_terminal_execution_failure
from tests.test_execute_tracked import _FakeWs, _server_ready_for_handle_execute


def _write(path: object, content: str = "x", **more) -> Action:
    params = FileParams(path=str(path), content=content)
    return Action(action_type=ActionType.FILE_WRITE, target=str(path), parameters=params, **more)


def _read(path: object) -> Action:
    return Action(action_type=ActionType.FILE_READ, target=str(path), parameters=FileParams(path=str(path)))


def _info() -> Action:
    return Action(
        action_type=ActionType.SYSTEM_INFO, target="system", parameters=SystemInfoParams(categories=["memory"])
    )


def _echo(*args: str) -> Action:
    return Action(
        action_type=ActionType.SHELL_COMMAND,
        target="echo",
        parameters=ShellCommandParams(command="echo", args=list(args)),
    )


@pytest.fixture
def config(tmp_path) -> PilotConfig:
    made = PilotConfig()
    (tmp_path / "private").mkdir()
    made.restrictions.protected_folders = [str(tmp_path / "private")]
    return made


# ── which steps ──


def test_the_later_steps_that_need_the_step_go_with_it(config, tmp_path):
    bad = tmp_path / "private" / "a.txt"
    actions = [
        _info(),
        _write(bad),
        _write(tmp_path / "other.txt"),
        _read(bad),
        _echo("-la", "a.txt"),
        _write(tmp_path / "copy.txt", "{PREV_OUTPUT}"),
        _echo("a.txt.bak"),
    ]
    left = steps_left_out(ActionValidator(config), actions)
    assert sorted(left) == [1, 3, 4, 5]
    assert "is in protected folder" in left[1].reason and left[1].needs is None
    assert left[4].needs == 1 and left[5].needs is not None


def test_a_step_that_needs_a_needing_step_goes_too(config):
    missing = Action(
        action_type=ActionType.PACKAGE_INSTALL, target="bad;name", parameters=PackageParams(name="bad;name")
    )
    opens = Action(
        action_type=ActionType.OPEN_APPLICATION, target="bad;name", parameters=OpenApplicationParams(name="bad;name")
    )
    types = Action(action_type=ActionType.KEYBOARD_PRESS, target="", parameters=KeyboardParams(key="enter"))
    left = steps_left_out(ActionValidator(config), [missing, _info(), opens, types])
    assert {index: item.needs for index, item in left.items()} == {0: None, 2: 0, 3: 2}


def test_a_step_its_own_specialist_checks_is_not_judged_here(config):
    event = Action(
        action_type=ActionType.CALENDAR_DELETE_EVENT, target="", parameters=CalendarParams(event_uid="event-1")
    )
    validator = ActionValidator(config)
    assert steps_left_out(validator, [event], unjudged={ActionType.CALENDAR_DELETE_EVENT}) == {}
    assert steps_left_out(validator, [event])[0].reason == "Empty target"


def test_the_check_does_not_change_the_steps(config):
    action = Action(
        action_type=ActionType.SHELL_COMMAND,
        target="rm",
        destructive=True,
        parameters=ShellCommandParams(command="rm", args=["-rf", "build"]),
    )
    steps_left_out(ActionValidator(config), [action])
    assert action.dangerous_flags == []


def test_the_card_names_the_step_and_why(config, tmp_path):
    bad = tmp_path / "private" / "a.txt"
    actions = [_echo("hi"), _write(bad), _echo("a.txt")]
    line = card_line(actions, steps_left_out(ActionValidator(config), actions))
    assert line == (
        f"Step 2 of 3 (file write, a.txt) is left out. Path {bad} is in protected folder {tmp_path / 'private'}. "
        "Step 3 (shell command, echo) needs step 2, so it is left out too. Only the steps listed here run when you "
        "approve."
    )
    assert card_line(actions, {}) == ""


# ── a plan nobody was told about does not start ──


async def test_the_executor_starts_nothing(config, tmp_path):
    executor = Executor(
        config, ActionValidator(config), PermissionChecker(config), AuditLogger(audit_file=tmp_path / "audit.jsonl")
    )
    good = tmp_path / "good.txt"
    plan = ActionPlan(actions=[_write(good), _write(tmp_path / "private" / "a.txt")], explanation="x")
    results = await executor.execute(plan, user_confirmed=True, invocation_source=InvocationSource.INTERACTIVE)
    assert not good.exists()
    assert [result.skip_reason for result in results] == [NOT_STARTED, VALIDATION_FAILED]
    assert len(plan.actions) == 2 and not any(result.executed or result.success for result in results)
    verification = await Verifier(MagicMock()).verify(plan, results)
    assert not verification.passed
    reply = failure_reply(results, verification)
    assert reply.shown.startswith("I can't do step 2 (file write, a.txt): Path ")
    assert reply.shown.endswith("I haven't started the plan.")
    assert reply.spoken == "I can't do step 2, file write, a.txt. The reason is on screen. I haven't started the plan."
    assert not _is_terminal_execution_failure(results)  # planning again may find another way


async def test_no_specialist_gets_a_part_of_a_plan_with_such_a_step(config, tmp_path):
    orchestrator = AgentOrchestrator(model_router=MagicMock())
    orchestrator._agents = {AgentRole.SYSTEM: SimpleNamespace(_executor=_Runs(config))}
    orchestrator._execute_plan_inner = MagicMock(side_effect=AssertionError("nothing may start"))
    try:
        plan = ActionPlan(actions=[_info(), _write(tmp_path / "private" / "a.txt")], explanation="x")
        results = await orchestrator.execute_plan("x", plan, source=InvocationSource.INTERACTIVE)
    finally:
        await orchestrator.stop()
    assert [result.skip_reason for result in results] == [NOT_STARTED, VALIDATION_FAILED]


async def test_a_background_job_shows_no_card_for_such_a_plan_and_says_why(config, tmp_path):
    plan = ActionPlan(actions=[_echo("one"), _write(tmp_path / "private" / "a.txt")], explanation="x")
    executor = _Runs(config)
    job = AutonomousExecutor(
        planner=MagicMock(), executor=executor, verifier=MagicMock(), decomposer=MagicMock(), orchestrator=None
    )
    said = job._impossible_step(plan)
    assert said.startswith("I can't do step 2 (file write, a.txt): Path ")
    assert said.endswith("I haven't started the plan.")
    assert job._impossible_step(ActionPlan(actions=[_echo("one")], explanation="x")) == ""


def test_a_reason_that_is_a_sentence_is_said_as_it_is():
    from pilot.agents.left_out import LeftOut, not_started

    schedule = Action(action_type=ActionType.SCHEDULE_CREATE, target="n", parameters=ScheduleParams(name="n"))
    said = "I can't schedule 'every 5 hours' on this computer. I can do every 4 hours or every 6 hours."
    reply = failure_reply(not_started([_info(), schedule], {1: LeftOut(reason=said)}), None)
    assert reply.shown == f"{said} I haven't started the plan."
    assert len(reply.spoken.split()) <= SPOKEN_WORD_CAP


# ── a request with a card, through the server ──


class _Runs:
    """Runs nothing and says each step it was given worked."""

    def __init__(self, config: PilotConfig) -> None:
        self._validator = ActionValidator(config)
        self.ran: list[list[Action]] = []

    async def execute(self, plan, **_kwargs):
        self.ran.append(list(plan.actions))
        return [ActionResult(action=action, success=True, output="hi") for action in plan.actions]


class _Verifier:
    async def verify(self, plan, results):
        assert [result.action for result in results] == plan.actions
        failed = [index for index, result in enumerate(results) if not result.success]
        return VerificationResult(passed=not failed, details=["checked"], failed_actions=failed)

    async def verify_within(self, plan, results, *, budget):
        return await self.verify(plan, results), None


def _server(config, plan, executor):
    server = _server_ready_for_handle_execute(executor, plan)
    server.config = config
    server._permission_checker = PermissionChecker(config)
    server._verifier = _Verifier()
    server._task_receipts = MagicMock()
    return server


async def test_the_card_leaves_the_step_out_and_the_reply_says_so(config, tmp_path, learned):
    bad = tmp_path / "private" / "a.txt"
    plan = ActionPlan(actions=[_echo("one"), _write(bad), _read(bad), _echo("two")], explanation="x")
    executor = _Runs(config)
    server = _server(config, plan, executor)
    cards: list[dict] = []

    async def approve(plan_id, shown_plan, ws, **kwargs):
        from pilot.server import card_indices

        cards.append(kwargs)
        rows = set(card_indices(shown_plan, kwargs["force_all_actions"], kwargs["left_out"]))
        return True, rows, rows

    server._wait_for_confirmation = approve
    result = await server._handle_execute({"input": "do these four things"}, _FakeWs())

    [card] = cards
    assert card["left_out"] == {1, 2}
    assert card["reason"].startswith("Step 2 of 4 (file write, a.txt) is left out. Path ")
    assert [[action.parameters.args for action in part] for part in executor.ran] == [[["one"], ["two"]]]
    assert result["status"] == "partial_failure"
    assert "I left out 2 of 4 steps; the other 2 are done." in result["message"]
    assert [step["skip_reason"] for step in result["results"]] == [None, LEFT_OUT, LEFT_OUT, None]
    recorded = [call.args[3].skip_reason for call in server._task_receipts.record_action.call_args_list]
    assert recorded == [LEFT_OUT, LEFT_OUT]


class _Learned:
    """What Heliox learned from its checks, for one kind of step: they often did not turn out as asked."""

    def __init__(self, kind: str, *, is_ready: bool = True) -> None:
        self.kind, self.is_ready = kind, is_ready

    def status(self) -> dict:
        return {"transitions": {}}

    def score_transition(self, *, action_type: str, source: str) -> SimpleNamespace:
        bad = action_type == self.kind
        return SimpleNamespace(state="promoted" if bad else "observing", probability=0.2 if bad else 0.5, labels=64)


@pytest.fixture
def learned(monkeypatch):
    """The process-wide risk gate with a learner of this test's own; none unless the test attaches one."""
    from pilot.security.risk_gate import get_risk_gate

    gate = get_risk_gate()
    monkeypatch.setattr(gate, "_online_learner", None)
    return lambda learner: monkeypatch.setattr(gate, "_online_learner", learner)


@pytest.mark.parametrize("learner", [None, _Learned("shell_command")], ids=["nothing", "shell-steps-went-wrong"])
async def test_a_plan_whose_only_step_that_asks_is_left_out_shows_no_card(config, tmp_path, learned, learner):
    learned(learner)
    rejected = Action(
        action_type=ActionType.SHELL_COMMAND, target="nosuch", parameters=ShellCommandParams(command="nosuch")
    )
    good = tmp_path / "good.txt"
    good.write_text("old", encoding="utf-8")
    plan = ActionPlan(actions=[_read(good), rejected], explanation="x")
    executor = Executor(
        config, ActionValidator(config), PermissionChecker(config), AuditLogger(audit_file=tmp_path / "audit.jsonl")
    )
    server = _server(config, plan, executor)

    async def no_card(*_args, **_kwargs):
        raise AssertionError("nothing is left to approve")

    server._wait_for_confirmation = no_card
    result = await server._handle_execute({"input": "read and run"}, _FakeWs())
    assert result["status"] == "partial_failure"
    assert result["message"].startswith("I can't do step 2 (shell command, nosuch): Command 'nosuch' is not in the")
    assert "I haven't started the plan." in result["message"]


@pytest.mark.parametrize(
    "learner",
    [_Learned("file_read"), _Learned("none", is_ready=False)],
    ids=["reads-went-wrong", "still-loading"],
)
async def test_a_card_for_a_harmless_rest_still_reports_the_step_left_out(config, tmp_path, learned, learner):
    """What Heliox learned, or has not loaded yet, may ask about the step that is left: the answer stays right."""
    learned(learner)
    rejected = Action(
        action_type=ActionType.SHELL_COMMAND, target="nosuch", parameters=ShellCommandParams(command="nosuch")
    )
    executor = _Runs(config)
    server = _server(config, ActionPlan(actions=[_read(tmp_path / "a.txt"), rejected], explanation="x"), executor)
    cards: list[dict] = []

    async def approve(plan_id, shown_plan, ws, **kwargs):
        cards.append(kwargs)
        return True, {0}, {0}

    server._wait_for_confirmation = approve
    result = await server._handle_execute({"input": "read and run"}, _FakeWs())
    [card] = cards
    assert card["left_out"] == {1} and card["reason"].startswith("Step 2 of 2 (shell command, nosuch) is left out. ")
    assert [len(part) for part in executor.ran] == [1]
    assert result["status"] == "partial_failure"
    assert "I left out 1 of 2 steps; the other is done." in result["message"]


def test_the_spoken_approval_line_says_a_step_is_missing():
    from pilot.server import PilotServer

    plan = ActionPlan(actions=[_echo("one")], explanation="x")
    line = PilotServer._approval_line(plan, [0], [], left_out=1)
    assert line == (
        "This one needs your approval, without one step I can't do. Press Approve on the screen to go ahead."
    )
    assert len(line.split()) <= SPOKEN_WORD_CAP


def test_a_left_out_step_starts_no_repair_round():
    result = ActionResult(action=_echo("x"), success=False, error="no", executed=False, skip_reason=LEFT_OUT)
    assert _is_terminal_execution_failure([result])
