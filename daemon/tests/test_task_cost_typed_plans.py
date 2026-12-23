"""A plan made cheaper after a model wrote it still costs what was spent: a step rewritten to one of Heliox's own
actions, a review that is not needed, and a plan made in code. A fake provider reports usage through the real router,
planner, budget tracker and server; no model is called and nothing on the disk is changed."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from pilot.actions import ActionType
from pilot.agents.execution_companion import CompanionReview
from pilot.agents.planner import Planner
from pilot.models import cloud
from pilot.models import task_cost as tc
from pilot.system import triggers
from tests.test_task_cost import CALL, CALL_USD, _config, make  # noqa: F401

PAGE = "https://example.com"
FETCH = {"action_type": "api_request", "target": PAGE, "parameters": {"url": PAGE, "method": "GET"}}
TITLE = "import re\nprint(re.search(r'<title>(.*?)</title>', PREV_OUTPUT).group(1))"
CODE = {"action_type": "code_execute", "target": "python", "parameters": {"code": TITLE, "language": "python"}}


async def _planning(make, actions: list[dict[str, Any]], *, cap: float = 0.0, reviews: bool = True):  # noqa: F811
    """A server whose real planner gets ``actions`` from the fake provider, and whose plan review calls it as well."""
    config = _config(default_task_cap_usd=cap)
    config.narration.proactive_review_enabled = reviews
    setup = await make(config)
    asked: list[str] = []

    async def answer(*_args: Any, **_kwargs: Any) -> str:
        setup.router.calls += 1
        cloud._usage_capture.get().calls.append(
            cloud.CloudCallUsage(config.model.cloud_provider, config.model.cloud_model, *CALL, reported=True)
        )
        return json.dumps({"explanation": "Do it.", "actions": actions})

    async def review(*_args: Any, **_kwargs: Any) -> CompanionReview:
        asked.append("review")
        await setup.router.generate("review")
        return CompanionReview(decision="CONTINUE", reason="It does what was asked.")

    setup.router._generate_with_cache = answer
    setup.server._planner = Planner(setup.router, AsyncMock(get_context=AsyncMock(return_value="")))
    setup.server._execution_companion = SimpleNamespace(review=review)
    setup.reviews, setup.steps = asked, []
    real = setup.execute

    async def execute(plan: Any, **kwargs: Any) -> Any:
        setup.steps += [action.action_type for action in plan.actions]
        return await real(plan, **kwargs)

    setup.execute = execute
    setup.step_calls = 0  # a fetch or a copy calls no model
    return setup


def _missing_copy(tmp_path) -> dict[str, Any]:
    source, copy = str(tmp_path / "gone.txt"), str(tmp_path / "copy.txt")
    return {"action_type": "file_copy", "target": source, "parameters": {"path": source, "destination": copy}}


async def test_a_plan_whose_code_became_a_fetch_shows_its_planning_once(make) -> None:  # noqa: F811
    setup = await _planning(make, [FETCH, CODE], reviews=False)
    response = await setup.request(f"Fetch {PAGE} and tell me the page title")
    assert setup.steps == [ActionType.API_REQUEST] and setup.router.calls == 1
    [preview] = setup.ws.params("plan_preview")
    assert preview["cost"]["line"].startswith("Spent so far: $0.035.")
    assert response["cost"] == {"line": "Model cost: $0.035", "spent_usd": pytest.approx(CALL_USD)}
    probe = tc.RequestCost("now", models=tc.models_key(setup.config))
    assert await setup.tracker.earlier_task_costs(probe) == [pytest.approx(0.0)]  # running it called no model


async def test_a_plan_whose_review_is_not_needed_keeps_what_planning_cost(make, tmp_path, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    setup = await _planning(make, [_missing_copy(tmp_path)])
    response = await setup.request(f"Copy {tmp_path / 'gone.txt'} to {tmp_path / 'copy.txt'}")
    assert setup.reviews == [] and setup.steps == [ActionType.FILE_COPY] and setup.router.calls == 1
    [preview] = setup.ws.params("plan_preview")
    assert preview["cost"]["line"].startswith("Spent so far: $0.035.")
    assert response["cost"]["spent_usd"] == pytest.approx(CALL_USD)

    (tmp_path / "gone.txt").write_text("here now", encoding="utf-8")
    setup.server.config.undo.enabled = False  # nothing kept to put back: the review is needed again
    response = await setup.request(f"Copy {tmp_path / 'gone.txt'} to {tmp_path / 'copy.txt'}", task_id="task-2")
    assert setup.reviews == ["review"] and response["cost"]["spent_usd"] == pytest.approx(2 * CALL_USD)


async def test_the_limit_still_holds_the_next_model_call_of_such_a_plan(make, tmp_path, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    setup = await _planning(make, [_missing_copy(tmp_path)], cap=0.03)
    setup.step_calls = 1  # the step fails and a repair asks the model
    running = asyncio.ensure_future(setup.request(f"Copy {tmp_path / 'gone.txt'} to {tmp_path / 'copy.txt'}"))
    question = await setup.question()
    assert question["cost_pause"]["spent_usd"] == pytest.approx(CALL_USD) and setup.router.calls == 1
    await setup.server._handle_confirm(
        {"plan_id": question["plan_id"], "confirmed": False, "input_channel": "dialog"}, setup.ws
    )
    assert (await running)["status"] == "cancelled" and setup.router.calls == 1


async def test_a_trigger_request_planned_in_code_says_no_model_was_called(make, tmp_path, monkeypatch) -> None:  # noqa: F811
    engine = triggers.TriggerEngine()
    engine.attach_store(tmp_path / "triggers.json")
    monkeypatch.setattr(triggers, "_engine", engine)
    engine.create_trigger("x", "file_modified", {"path": str(tmp_path / "ledger.txt")}, "", notify_only=True)
    setup = await _planning(make, [], reviews=False)
    response = await setup.request("Delete the trigger that watches ledger.txt")
    [preview] = setup.ws.params("plan_preview")
    assert preview["cost"]["line"].startswith("No model calls so far.") and setup.router.calls == 0
    assert setup.steps == [ActionType.TRIGGER_DELETE] and "cost" not in response
