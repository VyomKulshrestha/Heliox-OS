"""What a person may ask for by typing, they may ask for by speaking; only a click in the window approves it.

A spoken request whose step the voice ceiling does not allow outright and the typed ceiling does is not refused: it
raises one approval card, which a spoken "yes" never resolves, and runs only after a click. What only a typed request
may do (administrator rights, a system schedule, a local address) stays refused with the spoken-request sentence, and a
phone request, a job nobody started and a trigger's fire are unchanged. Driven through the daemon's execute handler
with the real gateway and permission checker, a fake planner and an executor that makes the gateway's own run-time
check and then records instead of acting.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from pilot.actions import (
    Action,
    ActionPlan,
    ActionResult,
    ActionType,
    ApiRequestParams,
    FileParams,
    GitParams,
    ScheduleParams,
    ShellCommandParams,
    WindowParams,
)
from pilot.config import PilotConfig
from pilot.reply_rules import ear_faults
from pilot.security.gateway import AgentGateway, InvocationSource
from pilot.security.permissions import PermissionChecker
from tests.test_reply_never_empty import _Planner, _server, _ws

WORK = "C:/Users/me/work"


class _GatewayExecutor:
    """The executor's ingress: the gateway's run-time check, then a record of what would run."""

    def __init__(self, gateway: AgentGateway) -> None:
        self.gateway = gateway
        self.runs = 0
        self.ran: list[str] = []

    async def execute(self, plan, *, invocation_source=None, scope_override=None, **kwargs):
        decision = await self.gateway.authorize(plan, invocation_source, scope_override=scope_override)
        if not decision.allowed:
            return [
                ActionResult(
                    action=a, success=False, error="Gateway denied", executed=False, skip_reason="gateway_denied"
                )
                for a in plan.actions
            ]
        self.runs += 1
        self.ran.extend(action.action_type.value for action in plan.actions)
        return [ActionResult(action=a, success=True, output="done") for a in plan.actions]


def _delete() -> Action:
    path = f"{WORK}/drafts/old.md"
    return Action(action_type=ActionType.FILE_DELETE, target=path, parameters=FileParams(path=path))


def _close_window() -> Action:
    return Action(action_type=ActionType.WINDOW_CLOSE, target="Notepad", parameters=WindowParams(title="Notepad"))


def _commit() -> Action:
    return Action(action_type=ActionType.GIT_COMMIT, target=WORK, parameters=GitParams(repo_path=WORK, name="ship"))


def _script_and_run() -> list[Action]:
    path = f"{WORK}/tidy.py"
    return [
        Action(
            action_type=ActionType.FILE_WRITE, target=path, parameters=FileParams(path=path, content="print('tidy')")
        ),
        Action(
            action_type=ActionType.SHELL_COMMAND,
            target="python tidy.py",
            parameters=ShellCommandParams(command="python tidy.py", working_directory=WORK),
        ),
    ]


def _elevated() -> Action:
    return Action(
        action_type=ActionType.SHELL_COMMAND,
        target="apt-get update",
        parameters=ShellCommandParams(command="apt-get update", elevated=True),
    )


def _schedule() -> Action:
    return Action(
        action_type=ActionType.SCHEDULE_CREATE,
        target="nightly",
        parameters=ScheduleParams(name="nightly", command="backup.cmd", schedule="0 2 * * *"),
    )


def _local_get() -> Action:
    url = "http://127.0.0.1:8797/busy"
    return Action(
        action_type=ActionType.API_REQUEST,
        target=url,
        parameters=ApiRequestParams(method="GET", url=url, allow_private_network=True),
    )


class _Socket:
    """The window's socket: on a card, a spoken "yes" is tried first (it must not approve), then the click."""

    def __init__(self, server, click: bool) -> None:
        self.server = server
        self.click = click
        self.sent: list[str] = []
        self.spoken_yes: list[dict] = []

    async def send(self, message):
        self.sent.append(message)
        payload = json.loads(message)
        if payload.get("method") != "confirm_required":
            return
        plan_id = payload["params"]["plan_id"]
        with patch("pilot.system.pty_session.PtySessionManager.interrupt_all"):
            self.spoken_yes.append(await self.server._handle_interject({"input": "yes, do it"}, None))
        pending = self.server._pending_confirms[plan_id]
        assert pending.resolved is False and not pending.event.is_set()  # the spoken word approved nothing
        await self.server._handle_confirm({"plan_id": plan_id, "confirmed": self.click}, self)

    def cards(self) -> int:
        return sum(1 for sent in self.sent if json.loads(sent).get("method") == "confirm_required")


async def _speak(actions: list[Action], *, click: bool = True, source: str = "voice"):
    executor = _GatewayExecutor(AgentGateway(PilotConfig(), MagicMock()))
    server = _server(_Planner(ActionPlan(actions=actions, explanation="As asked.")), executor)
    server._agent_gateway = executor.gateway
    server._permission_checker = PermissionChecker(server.config)
    socket = _Socket(server, click)
    response = await server._handle_execute({"input": "do what I said", "source": source}, socket)
    return response, executor, socket


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "actions",
    [[_delete()], [_close_window()], [_commit()], _script_and_run()],
    ids=["delete", "close-window", "commit", "write-a-script-and-run-it"],
)
async def test_a_spoken_step_typing_allows_raises_one_card_and_runs_only_after_a_click(actions):
    response, executor, socket = await _speak(actions)
    assert socket.cards() == 1
    assert [reply["status"] for reply in socket.spoken_yes] == ["approval_requires_dialog"]
    assert executor.runs == 1 and executor.ran == [action.action_type.value for action in actions]
    assert response.get("denied_kind") != "gateway_denied"


@pytest.mark.asyncio
async def test_a_spoken_delete_whose_card_is_declined_runs_nothing():
    response, executor, socket = await _speak([_delete()], click=False)
    assert socket.cards() == 1 and executor.runs == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("make", [_elevated, _schedule, _local_get], ids=["elevated", "system-schedule", "local"])
async def test_what_only_a_typed_request_may_do_is_still_refused_with_the_spoken_sentence(make, monkeypatch):
    from pilot.security import run_rules
    from pilot.server import GATEWAY_SPOKEN_SENTENCE

    monkeypatch.setattr(run_rules, "elevation_platform", lambda: "linux")  # the system with an elevation route
    response, executor, socket = await _speak([make()])
    assert socket.cards() == 0 and executor.runs == 0
    assert response["denied_kind"] == "gateway_denied"
    assert response["spoken"] == response["message"] == GATEWAY_SPOKEN_SENTENCE
    assert ear_faults(response["spoken"]) == []


@pytest.mark.asyncio
async def test_the_same_delete_typed_asks_once_and_runs():
    response, executor, socket = await _speak([_delete()], source="")
    assert socket.cards() == 1 and executor.runs == 1


def test_the_preview_and_the_run_time_check_agree_and_only_for_someone_speaking():
    gateway = AgentGateway(PilotConfig(), MagicMock())
    from pilot.security.source_scope import source_scope

    voice_scope = source_scope(gateway._config, InvocationSource.VOICE)
    for action in (_delete(), _close_window(), _script_and_run()[1]):  # each above the voice ceiling
        assert gateway.preview_denials([action], [InvocationSource.VOICE], voice_scope, spoken=True) == []
        assert gateway.preview_denials([action], [InvocationSource.VOICE], voice_scope, spoken=False)  # no band
    # A phone request and a job nobody started keep their ceilings.
    assert gateway.preview_denials([_delete()], [InvocationSource.PHONE])
    assert gateway.preview_denials([_delete()], [InvocationSource.AUTONOMOUS])
    # A trigger made by voice and fired later is its maker's, not someone speaking now.
    assert gateway.preview_denials([_delete()], [InvocationSource.TRIGGER_STEPS], voice_scope)


@pytest.mark.asyncio
async def test_a_spoken_job_asks_and_a_phone_or_strict_job_is_still_refused():
    from pilot.agents.autonomous import JobStep
    from pilot.security.source_scope import JobOrigin
    from tests.test_job_origin_ceilings import GatewayExecutor, _autonomous, _gateway, _job, _plan

    for origin, runs in ((JobOrigin.SPOKEN, True), (JobOrigin.PHONE, False), (JobOrigin.STRICT, False)):
        executor = GatewayExecutor(_gateway())
        autonomous = _autonomous(executor, [_plan(_delete())])
        cards = MagicMock(side_effect=lambda *a, **k: _true())
        autonomous.set_approval_handler(cards)
        job = _job(origin, "")
        await autonomous._execute_goal_loop(job, JobStep(index=0, title="E", description="", status="running"), "g")
        assert (_delete().target in executor.ran) is runs, origin
        assert cards.call_count == (1 if runs else 0), origin


async def _true() -> bool:
    return True


class _ListeningSocket(_Socket):
    """The window's socket, also keeping what Heliox says aloud about the card while it is open."""

    def __init__(self, server, click: bool) -> None:
        super().__init__(server, click)
        self.said_about_card: list[str] = []

    async def send(self, message):
        if json.loads(message).get("method") == "confirm_required":
            self.said_about_card.append(str(self.server._interaction_runtime.status().get("approval_line") or ""))
        await super().send(message)


@pytest.mark.asyncio
async def test_a_spoken_delete_says_its_card_in_the_step_words_and_a_spoken_yes_approves_nothing():
    from pilot.conversation.handover import APPROVAL_TAIL, is_approval_sentence

    executor = _GatewayExecutor(AgentGateway(PilotConfig(), MagicMock()))
    server = _server(_Planner(ActionPlan(actions=[_delete()], explanation="As asked.")), executor)
    server._agent_gateway = executor.gateway
    server._permission_checker = PermissionChecker(server.config)
    socket = _ListeningSocket(server, click=False)

    await server._handle_execute({"input": "delete old.md in drafts", "source": "voice"}, socket)

    assert socket.cards() == 1 and len(socket.said_about_card) == 1
    line = socket.said_about_card[0]
    assert line.startswith("This one needs your approval. Delete ") and "old.md" in line
    assert line.endswith(APPROVAL_TAIL) and is_approval_sentence(line) and not ear_faults(line)
    reply = socket.spoken_yes[0]
    assert reply["status"] == "approval_requires_dialog" and "never approve" in reply["message"]
    assert executor.runs == 0  # the spoken yes approved nothing, and the card was declined in the window
