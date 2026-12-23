"""The clarifying question ("Which report do you mean, ...?") and a task's cost limit, in one request.

The question comes first, waiting for its answer spends nothing, and neither takes the other's answer. A fake provider
reports usage through the real router, budget tracker and server; no model is called and no real file is touched."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from pilot.actions import ActionPlan
from pilot.conversation.open_question import OpenQuestion, QuestionCounts
from pilot.models import task_cost as tc
from pilot.workflows.file_finder import FileFinder
from tests.test_clarify import _delete, _file, _Timer
from tests.test_task_cost import CALL_USD, INFO, _config, _Setup, make  # noqa: F401

BUSY = "I'm still on another task. Tell me which one when it's done."


@pytest.fixture
def reports(tmp_path) -> tuple[str, str]:
    docs = tmp_path / "home" / "Documents"
    return _file(docs, "report-march.docx"), _file(docs, "report-april.docx")


@pytest.fixture
async def build(make, reports, tmp_path):  # noqa: F811
    servers = []

    async def built(cap: float) -> _Setup:
        setup = await make(_config(default_task_cap_usd=cap))
        setup.plan = _delete(reports[0])
        server = setup.server
        server._file_finder = FileFinder(roots=lambda: [tmp_path / "home"])
        server._question_counts_store = QuestionCounts(tmp_path / "state" / "question_counts.json")
        server._speak_voice_response = AsyncMock(return_value=False)
        server._voice_listener = None
        server._spawn_interaction_speech = MagicMock()
        server.timer = _Timer()
        server._open_question = OpenQuestion(server._question_closed, sleep=server.timer)
        servers.append(server)
        return setup

    yield built
    for server in servers:
        server._open_question.stop()


async def _ask(setup: _Setup) -> dict[str, Any]:
    reply = await setup.request("Delete the report", task_id="asked")
    assert reply["message"].startswith("Which report do you mean, ")
    return reply["question"]


async def _pause(setup: _Setup) -> dict[str, Any]:
    for _ in range(5000):  # the search for other matches and the approval checks run in threads
        if setup.questions():
            return setup.questions()[0]
        await asyncio.sleep(0.001)
    raise AssertionError("no question about the limit was asked")


async def test_the_question_is_asked_before_the_limit_can_pause_the_task(build) -> None:
    setup = await build(0.03)  # planning alone costs $0.035: the limit is reached before the question
    await _ask(setup)
    assert setup.questions() == [] and setup.ran == 0
    running = asyncio.ensure_future(setup.request("the April one"))
    pause = await _pause(setup)  # only the answered task pauses, for the planning before the question
    assert pause["cost_pause"]["spent_usd"] == pytest.approx(CALL_USD)
    assert setup.server._open_question.current is None and setup.ran == 0
    await setup.server._handle_confirm(
        {"plan_id": pause["plan_id"], "confirmed": False, "input_channel": "dialog"}, setup.ws
    )
    assert (await running)["status"] == "cancelled" and setup.ran == 0


@pytest.mark.parametrize("cap", [0.0, 0.03])
async def test_a_waiting_question_spends_nothing(build, cap: float) -> None:
    setup = await build(cap)
    await _ask(setup)
    server = setup.server
    asked = server._latest_cost
    await asyncio.gather(*server._memory_record_tasks)
    server._on_window_connected()
    timer = server._open_question._timer
    server.timer.up.set()
    await timer  # it ends without an answer
    assert (setup.router.calls, asked.calls, asked.usd) == (1, 1, pytest.approx(CALL_USD))  # the planning, no more
    assert setup.questions() == [] and asked.pauses == []


async def test_the_answered_task_counts_the_planning_before_the_question(build) -> None:
    setup = await build(0.0)
    await _ask(setup)
    await setup.request("the April one")
    assert setup.router.calls == 2  # the plan was not made again: one planning call, one step
    [preview] = setup.ws.params("plan_preview")
    assert preview["cost"]["spent_usd"] == pytest.approx(CALL_USD)
    assert setup.server._latest_cost.usd == pytest.approx(2 * CALL_USD)
    probe = tc.RequestCost("now", models=tc.models_key(setup.config))
    # The record starts at the plan, so it holds the step alone.
    assert await setup.tracker.earlier_task_costs(probe) == [pytest.approx(CALL_USD)]


async def test_a_plan_made_again_after_the_answer_is_recorded_whole(build, reports) -> None:
    setup = await build(0.0)
    setup.plan = ActionPlan(actions=[], explanation="Which report should I delete?")
    await _ask(setup)
    setup.plan = _delete(reports[1])
    await setup.request("the April one")
    assert setup.router.calls == 3
    assert setup.server._latest_cost.usd == pytest.approx(3 * CALL_USD)
    probe = tc.RequestCost("now", models=tc.models_key(setup.config))
    assert await setup.tracker.earlier_task_costs(probe) == [pytest.approx(CALL_USD)]


async def test_the_question_and_the_limit_never_take_each_others_answer(build) -> None:
    setup = await build(0.07)
    question = await _ask(setup)
    server = setup.server
    setup.plan = ActionPlan(actions=[INFO.model_copy(deep=True) for _ in range(3)], explanation="Look")
    running = asyncio.ensure_future(setup.request(source="mcp"))  # another program's task: the question waits on
    for _ in range(5000):
        if cards := setup.ws.params("confirm_required"):  # such a task always shows its approval card first
            break
        await asyncio.sleep(0.001)
    rows = [row["index"] for row in cards[0]["actions"]]
    approval = {"confirmed": True, "approved_indices": rows, "input_channel": "dialog"}
    await server._handle_confirm({"plan_id": cards[0]["plan_id"], **approval}, setup.ws)
    pause = await _pause(setup)

    # Naming a file, typed or said, answers neither the limit nor corrects the paused task.
    typed = await server._handle_interject({"input": "the April one"}, setup.ws)
    assert (typed["status"], typed["message"]) == ("answered", BUSY)
    await server._voice_command_dispatch("The April one.")
    assert server._speak_voice_response.await_args.args[0] == BUSY
    # Neither one's id is taken for the other's.
    crossed = {"plan_id": question["id"], "confirmed": True, "approved_indices": [0], "input_channel": "dialog"}
    assert (await server._handle_confirm({**crossed, "cost_cap_usd": 5}, setup.ws))["status"] == "error"
    pressed = await setup.request("x", task_id="t2", question_id=pause["plan_id"], choice=0)
    assert pressed["status"] == "busy"
    assert server._latest_cost.cap_usd == 0.07 and server._live_correction is None
    assert not server._pending_confirms[pause["plan_id"]].resolved
    assert server._open_question.current.id == question["id"]

    # "No" while both wait is about the paused task; the question is still there, and takes its answer afterwards.
    await server._voice_command_dispatch("No.")
    assert (await running)["message"].startswith("I stopped at the limit of $0.07")
    assert server._open_question.current.id == question["id"]
    late = await setup.request("x", task_id="t3", question_id=pause["plan_id"], choice=0)
    assert late["message"].startswith("That question has closed")
    assert server._open_question.current.id == question["id"]
