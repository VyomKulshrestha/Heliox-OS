"""What a task costs: measured, estimated only from earlier tasks, and capped by the person (pilot.models.task_cost).

A fake provider reports usage through the real router, budget tracker and server; no model is called."""

from __future__ import annotations

import asyncio
import itertools
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from pilot.actions import (
    Action,
    ActionPlan,
    ActionResult,
    ActionType,
    LogAnalyzeParams,
    SystemInfoParams,
    VerificationResult,
)
from pilot.config import PilotConfig
from pilot.models import cloud
from pilot.models import task_cost as tc
from pilot.models.budget_tracker import BudgetTracker, TaskCapStoppedError, claude_cost_usd
from pilot.models.router import ModelRouter
from pilot.reply_rules import SPOKEN_LIMIT, for_ear
from tests.test_execute_tracked import _server_ready_for_handle_execute

MODEL = "claude-opus-5"  # $5 in, $25 out per million tokens
CALL = (2000, 1000)  # one call's reported tokens: $0.035
CALL_USD = 0.035
_NUMBERS = itertools.count()


def _config(provider: str = "cloud", **model: Any) -> PilotConfig:
    config = PilotConfig()
    config.model.provider = provider
    config.model.cloud_provider = "claude" if provider == "cloud" else ""
    config.model.cloud_model = MODEL if provider == "cloud" else ""
    config.model.max_usd_per_task = 0.0
    for key, value in model.items():
        setattr(config.model, key, value)
    config.narration.proactive_review_enabled = False
    return config


def _router(config: PilotConfig, tracker: BudgetTracker) -> ModelRouter:
    with (
        patch("pilot.models.router.OllamaClient"),
        patch("pilot.models.router.CloudClient"),
        patch("pilot.models.router.LLMCache"),
        patch("pilot.models.router.RedisCacheAdapter"),
    ):
        router = ModelRouter(config, MagicMock())
    router.calls = 0

    async def answer(*_args: Any, **_kwargs: Any) -> str:
        router.calls += 1
        cloud._usage_capture.get().calls.append(
            cloud.CloudCallUsage(config.model.cloud_provider, config.model.cloud_model, *CALL, reported=True)
        )
        return "ok"

    router._generate_with_cache = answer
    router.set_budget_tracker(tracker)
    return router


class _Socket:
    """The window: keeps what it was sent."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    def params(self, method: str) -> list[dict[str, Any]]:
        return [m["params"] for m in self.sent if m.get("method") == method]


INFO = Action(action_type=ActionType.SYSTEM_INFO, target="system", parameters=SystemInfoParams())


class _Setup:
    """A server whose planner calls the model once for a plan and whose steps each call it once."""

    def __init__(self, config: PilotConfig, tracker: BudgetTracker, steps: int = 2, step_calls: int = 1) -> None:
        self.config, self.tracker, self.ran = config, tracker, 0
        self.router = _router(config, tracker)
        self.ws = _Socket()
        self.plan = ActionPlan(actions=[INFO.model_copy(deep=True) for _ in range(steps)], explanation="Look")
        server = self.server = _server_ready_for_handle_execute(self, self.plan)
        server.config = config
        server._budget_tracker = tracker
        tracker.set_cap_handler(server._cost_cap_reached)
        server._clients = {self.ws}
        server._model_router = self.router
        setup = self

        class _Planner:
            async def plan(self, *_args: Any, **_kwargs: Any) -> ActionPlan:
                try:
                    await setup.router.generate("plan")
                except Exception as error:  # as the real planner: an error in the plan, never raised
                    return ActionPlan(error=str(error))
                return setup.plan.model_copy(deep=True)

        class _Verifier:
            async def verify(self, plan: Any, results: list[Any]) -> VerificationResult:
                return VerificationResult(passed=True, details=["VERIFIED"], failed_actions=[])

        server._planner = _Planner()
        server._verifier = _Verifier()

        async def verified(plan: Any, results: list[Any]) -> tuple[Any, None]:
            return VerificationResult(passed=True, details=["VERIFIED"], failed_actions=[]), None

        server._verify_before_reply = verified
        self.step_calls = step_calls

    async def execute(self, plan: ActionPlan, *, cancel_event: Any = None, **_kwargs: Any) -> list[ActionResult]:
        results = []
        for action in plan.actions:
            if cancel_event is not None and cancel_event.is_set():
                break
            error = None
            for _ in range(self.step_calls):
                try:
                    await self.router.generate("step")
                except TaskCapStoppedError as exc:
                    error = str(exc)
            self.ran += error is None
            results.append(ActionResult(action=action, success=error is None, output="read", error=error))
        return results

    async def request(self, text: str = "show all system information", **params: Any) -> dict[str, Any]:
        return await self.server._handle_execute({"input": text, "task_id": "task-1", **params}, self.ws)

    def questions(self) -> list[dict[str, Any]]:
        return [p for m, p in self.server.test_broadcasts if m == "confirm_required" and "cost_pause" in p]

    async def question(self, count: int = 1) -> dict[str, Any]:
        for _ in range(4000):
            if len(self.questions()) >= count:
                return self.questions()[count - 1]
            await asyncio.sleep(0.001)  # the database answers on its own thread
        raise AssertionError("no question about the limit was asked")


@pytest.fixture
async def make(tmp_path):
    trackers = []

    async def build(config: PilotConfig | None = None, **kwargs: Any) -> _Setup:
        config = config or _config()
        tracker = BudgetTracker(config.model, str(tmp_path / f"cost{len(trackers)}.db"))
        await tracker.initialize()
        trackers.append(tracker)
        return _Setup(config, tracker, **kwargs)

    yield build
    for tracker in trackers:
        await tracker.close()


async def _records(setup: _Setup, spends: list[float], *, steps: int = 0, finished: bool = True, **change: Any) -> None:
    """Earlier tasks that had spent $0.01 at the plan and $0.02 at the start, then ``spends`` more from the start."""
    for usd in spends:
        request = tc.RequestCost(f"old-{next(_NUMBERS)}", models=tc.models_key(setup.config))
        request.model_steps, request.usd = steps, 0.01
        for key, value in change.items():
            setattr(request, key, value)
        await setup.tracker.mark_task_cost(request)
        request.usd = 0.02
        await setup.tracker.mark_task_cost(request, started=True)
        async with setup.tracker._pool.write() as db:
            await db.execute("UPDATE task_costs SET total_usd = ? WHERE task_id = ?", (0.02 + usd, request.task_id))
            await db.commit()
        if finished:
            await setup.tracker.finish_task_cost(request)


# ---------------------------------------------------------------- what is measured and estimated


def test_the_call_used_here_costs_what_the_price_table_says() -> None:
    assert claude_cost_usd(MODEL, *CALL) == pytest.approx(CALL_USD)


async def test_the_plan_shows_what_the_provider_reported_and_no_estimate_without_records(make) -> None:
    setup = await make()
    response = await setup.request()
    [preview] = setup.ws.params("plan_preview")
    cost = preview["cost"]
    assert cost["spent_usd"] == pytest.approx(CALL_USD)
    assert (cost["input_tokens"], cost["output_tokens"], cost["earlier_tasks"]) == (*CALL, 0)
    assert cost["line"] == "Spent so far: $0.035. No estimate yet."
    assert "No step of this plan calls a model, but Heliox's own checks may." in cost["details"]
    assert "An estimate needs 5 earlier tasks like this one; there are 0 so far." in cost["details"]
    assert "low_usd" not in cost
    # Planning and both steps: three calls, said beside the receipt.
    assert response["cost"] == {"line": "Model cost: $0.105", "spent_usd": pytest.approx(3 * CALL_USD)}


async def test_the_range_is_the_10th_and_90th_percentile_of_enough_like_tasks(make) -> None:
    setup = await make()
    spends = [0.01, 0.02, 0.03, 0.04, 0.05]
    await _records(setup, spends[:4])
    await _records(setup, [9.0] * 9, steps=1)  # another number of steps that call a model
    await _records(setup, [9.0] * 9, models="other|model|x")
    await _records(setup, [9.0] * 9, finished=False, background=True)
    request = tc.RequestCost("now", models=tc.models_key(setup.config))
    assert len(await setup.tracker.earlier_task_costs(request)) == 4
    assert "low_usd" not in tc.cost_view(setup.config, request, [0.1] * 4)

    await _records(setup, [spends[4]])
    started = await setup.tracker.earlier_task_costs(request, started=True)
    assert tc.cost_range(started) == (pytest.approx(0.014), pytest.approx(0.046))
    await setup.request()
    cost = setup.ws.params("plan_preview")[0]["cost"]
    # From the plan on: each record's spend from the start, and the $0.01 between plan and start.
    assert (cost["low_usd"], cost["high_usd"]) == (pytest.approx(0.024), pytest.approx(0.056))
    assert cost["line"] == "Spent so far: $0.035. Earlier tasks like this cost $0.024 to $0.056 to run."
    assert cost["earlier_tasks"] == 5
    assert "The range rests on 5 earlier tasks on this computer" in " ".join(cost["details"])


async def test_a_finished_task_becomes_a_record_and_a_call_not_measured_keeps_it_out(make) -> None:
    setup = await make()
    await setup.request()
    probe = tc.RequestCost("now", models=tc.models_key(setup.config))
    assert await setup.tracker.earlier_task_costs(probe) == [pytest.approx(2 * CALL_USD)]
    with tc.request_cost_scope(setup.server._latest_cost):  # a call after the reply still belongs to the task
        await setup.tracker.record_usage("claude", MODEL, *CALL, usage_source="reported")
        assert await setup.tracker.earlier_task_costs(probe) == [pytest.approx(3 * CALL_USD)]
        await setup.tracker.record_usage("claude", MODEL, *CALL)  # the provider reported nothing for this one
    assert await setup.tracker.earlier_task_costs(probe) == []
    assert "about" in tc.finished_line(setup.config, setup.server._latest_cost)


async def test_resetting_the_month_forgets_the_records_too(make) -> None:
    setup = await make()
    await _records(setup, [0.01] * 6)
    await setup.tracker.reset_current_month()
    assert await setup.tracker.earlier_task_costs(tc.RequestCost("n", models=tc.models_key(setup.config))) == []


def test_only_a_step_that_calls_a_model_counts() -> None:
    log = Action(action_type=ActionType.SYSTEM_INFO, target="x", parameters=LogAnalyzeParams(llm_contextual=True))
    assert tc.model_steps([INFO, log]) == 1


@pytest.mark.parametrize(
    ("config", "line", "can_cap"),
    [
        (_config("ollama"), "No model charge: the model runs on this computer.", False),
        (
            _config("subscription"),
            "This counts against your subscription's own limits. Heliox has no price for it.",
            False,
        ),
        (
            _config(cloud_model="claude-new-9"),
            "The price of this model is not known to Heliox. This request has used 12,345 tokens in and 678 out.",
            True,
        ),
        (
            _config("ollama", ollama_base_url="http://192.0.2.7:11434"),
            "The price of this model is not known to Heliox. This request has used 12,345 tokens in and 678 out.",
            False,
        ),
    ],
)
def test_the_wording_where_there_is_no_price(config: PilotConfig, line: str, can_cap: bool) -> None:
    request = tc.RequestCost("t", input_tokens=12345, output_tokens=678, calls=2, usd=0.5)
    view = tc.cost_view(config, request, [0.1] * 20)
    assert (view["line"], view["can_cap"]) == (line, can_cap)
    assert "low_usd" not in view


@pytest.mark.parametrize(
    ("usd", "text"),
    [
        (0.0, "$0.00"),
        (0.00004, "less than $0.0001"),
        (0.0001, "$0.0001"),
        (0.0012, "$0.0012"),
        (0.005, "$0.005"),
        (0.00999, "$0.01"),
        (0.035, "$0.035"),
        (0.0567, "$0.057"),
        (0.105, "$0.105"),
        (0.5, "$0.50"),
        (1.25, "$1.25"),
        (1000.0, "$1000.00"),
    ],
)
def test_an_amount_has_no_needless_digits_and_a_small_one_is_not_nothing(usd: float, text: str) -> None:
    assert tc.usd_text(usd) == text


def test_the_line_on_the_cards_is_at_most_two_short_sentences() -> None:
    request = tc.RequestCost("t", usd=0.035, calls=1, plans=1)
    lines = [tc.cost_view(_config(), request, earlier)["line"] for earlier in ([], [0.024] * 6, [0.024, 0.056] * 9)]
    assert lines == [
        "Spent so far: $0.035. No estimate yet.",
        "Spent so far: $0.035. Earlier tasks like this cost about $0.024 to run.",
        "Spent so far: $0.035. Earlier tasks like this cost $0.024 to $0.056 to run.",
    ]
    assert all(len(for_ear(line)) <= SPOKEN_LIMIT for line in lines)  # "what will that cost" says the same line
    request.estimated = True
    view = tc.cost_view(_config(), request)
    assert view["line"] == "Spent so far: about $0.035. No estimate yet."
    assert any(detail.startswith("Part of it is estimated: ") for detail in view["details"])


def test_a_dry_run_and_a_second_plan_say_so() -> None:
    request = tc.RequestCost("t", usd=0.01, calls=1, plans=1)
    assert tc.cost_view(_config(), request, [1.0] * 9, dry_run=True)["line"] == (
        "Spent so far: $0.01. Running this makes no further model calls."
    )
    request.plans = 2
    assert tc.cost_view(_config(), request, [1.0] * 9)["line"] == (
        "Spent so far: $0.01. No estimate for a second plan of the same task."
    )


# ---------------------------------------------------------------- the cap


async def test_the_cap_pauses_before_the_next_call_and_a_click_raises_it(make) -> None:
    setup = await make(_config(default_task_cap_usd=0.07))
    running = asyncio.ensure_future(setup.request())
    question = await setup.question()
    # Planning and the first step spent $0.07: the second step's call has not gone out.
    assert (setup.router.calls, setup.ran) == (2, 1)
    assert question["reason"] == (
        "This task reached its limit of $0.07 for model calls. Set a new limit in the window, or stop."
    )
    assert question["cost_pause"] == {"spent_usd": 0.07, "limit_usd": 0.07, "offered_usd": 0.14}
    assert question["actions"][0]["target"] == "Go on, with a new limit of $0.14"
    assert setup.server._interaction_runtime.status()["approval_line"] == question["reason"]
    # A limit already passed is refused and the question stays open.
    answer = {"plan_id": question["plan_id"], "confirmed": True, "approved_indices": [0], "input_channel": "dialog"}
    low = await setup.server._handle_confirm({**answer, "cost_cap_usd": 0.05}, setup.ws)
    assert low["message"] == "This task has already used $0.07, so the limit must be higher."
    assert (await setup.server._handle_confirm({**answer, "cost_cap_usd": 0.5}, setup.ws))["status"] == "ok"
    response = await running
    assert response["status"] == "success"
    assert (setup.router.calls, setup.ran) == (3, 2)
    [pause] = setup.server._latest_cost.pauses
    assert (pause["answer"], pause["limit_usd"], pause["new_limit_usd"]) == ("a higher limit", 0.07, 0.5)


async def test_stopping_at_the_cap_runs_nothing_more_and_the_receipt_keeps_the_pause(make) -> None:
    setup = await make(_config(default_task_cap_usd=0.07), steps=3)
    kept: list[dict[str, Any]] = []

    class _Receipts:
        async def finalize(self, _key: str, **fields: Any) -> dict[str, Any]:
            kept.append(fields)
            return {"receipt_id": "r1"}

    setup.server._task_receipts = _Receipts()
    running = asyncio.ensure_future(setup.request())
    question = await setup.question()
    await setup.server._handle_confirm(
        {"plan_id": question["plan_id"], "confirmed": False, "input_channel": "dialog"}, setup.ws
    )
    response = await running
    assert response["status"] == "cancelled"
    assert response["message"] == "I stopped at the limit of $0.07 for model calls. Steps already done stay done."
    assert (setup.router.calls, setup.ran) == (2, 1)
    [fields] = kept
    assert fields["model_cost"]["limit_usd"] == 0.07
    assert fields["model_cost"]["pauses"][0]["answer"] == "stopped"
    probe = tc.RequestCost("now", models=tc.models_key(setup.config))
    assert await setup.tracker.earlier_task_costs(probe) == []  # a stopped task is no record of a whole one


async def test_neither_a_spoken_yes_nor_a_gesture_nor_a_model_reply_raises_the_cap(make) -> None:
    setup = await make(_config(default_task_cap_usd=0.07))
    running = asyncio.ensure_future(setup.request())
    question = await setup.question()
    said = await setup.server._handle_interject({"input": "yes"}, setup.ws)
    assert said["status"] == "approval_requires_dialog"
    for channel in ("gesture", "unknown", "internal"):
        refused = await setup.server._handle_confirm(
            {"plan_id": question["plan_id"], "confirmed": True, "approved_indices": [0], "input_channel": channel,
             "cost_cap_usd": 5}, setup.ws,
        )  # fmt: skip
        assert refused["status"] == "error" and "dialog" in refused["message"]
    unnamed = await setup.server._handle_confirm({"plan_id": question["plan_id"], "confirmed": True}, setup.ws)
    assert unnamed["status"] == "error"
    around = await setup.server._handle_task_cost_cap({"task_id": "task-1", "cap_usd": 5}, setup.ws)
    assert around["status"] == "error"
    assert setup.server._latest_cost.cap_usd == 0.07 and setup.router.calls == 2
    await setup.server._handle_abort({}, setup.ws)
    assert (await running)["status"] == "cancelled"
    await asyncio.sleep(0)
    closed = [p["plan_id"] for m, p in setup.server.test_broadcasts if m == "confirmation_closed"]
    assert closed == [question["plan_id"]]
    assert setup.server._pending_confirms == {}


async def test_a_cap_planning_reached_is_asked_before_the_reviews_not_inside_their_time_limit(make) -> None:
    setup = await make(_config(default_task_cap_usd=0.03))
    running = asyncio.ensure_future(setup.request())
    question = await setup.question()
    assert setup.router.calls == 1 and setup.ran == 0
    await setup.server._handle_confirm(
        {"plan_id": question["plan_id"], "confirmed": False, "input_channel": "dialog"}, setup.ws
    )
    response = await running
    assert response["message"].startswith("I stopped at the limit of $0.03")
    assert setup.ran == 0


async def test_with_no_window_open_the_task_stops_instead_of_asking(make) -> None:
    setup = await make(_config(default_task_cap_usd=0.07))
    setup.server._clients = set()
    response = await setup.request()
    assert setup.questions() == []
    assert response["message"].startswith("I stopped at the limit of $0.07")


async def test_calls_after_the_reply_and_timed_reviews_are_refused_without_a_question(make) -> None:
    setup = await make()
    request = tc.RequestCost("t", usd=1.0, cap_usd=1.0)
    with tc.request_cost_scope(request), tc.refused_at_cap(), pytest.raises(TaskCapStoppedError):
        await setup.router.generate("learn")
    assert setup.questions() == [] and not request.stopped


async def test_two_calls_at_the_cap_share_one_question(make) -> None:
    setup = await make()
    request = tc.RequestCost("t", usd=1.0, cap_usd=1.0)
    asked = []

    async def raise_it(found: tc.RequestCost) -> bool:
        asked.append(found)
        await asyncio.sleep(0)
        return not found.set_cap(2.0)

    setup.tracker.set_cap_handler(raise_it)
    with tc.request_cost_scope(request):
        await asyncio.gather(setup.router.generate("a"), setup.router.generate("b"))
    assert len(asked) == 1 and setup.router.calls == 2


async def test_the_plan_card_sets_and_clears_the_cap_while_the_task_runs(make) -> None:
    setup = await make()
    answers = []
    real = setup.execute

    async def execute(plan: Any, **kwargs: Any) -> Any:
        for cap in (0.01, float("nan"), "5", 0.5, None, 0.6):
            answers.append(await setup.server._handle_task_cost_cap({"task_id": "task-1", "cap_usd": cap}, setup.ws))
        answers.append(await setup.server._handle_task_cost_cap({"task_id": "other", "cap_usd": 1}, setup.ws))
        return await real(plan, **kwargs)

    setup.execute = execute
    await setup.request()
    assert [a["status"] for a in answers] == ["error", "error", "error", "ok", "ok", "ok", "error"]
    assert [a.get("cap_usd") for a in answers[3:6]] == [0.5, None, 0.6]
    late = await setup.server._handle_task_cost_cap({"task_id": "task-1", "cap_usd": 1}, setup.ws)
    assert late["message"] == "That task has ended, so its limit cannot be changed."


async def test_the_limit_set_for_this_task_replaces_the_general_one(make) -> None:
    from pilot.models.budget_tracker import TaskBudgetExceededError

    setup = await make(_config(max_usd_per_task=0.10))
    budget = setup.tracker.start_task("plan")
    budget.usd_spent = 0.2
    request = tc.RequestCost("t", usd=0.2)
    with tc.request_cost_scope(request):
        with pytest.raises(TaskBudgetExceededError):
            setup.tracker.check_task_budget("plan")
        assert request.set_cap(0.5) == ""
        setup.tracker.check_task_budget("plan")


# ---------------------------------------------------------------- approval card, older clients


async def test_the_approval_card_carries_the_cost_and_its_approval_the_cap(make) -> None:
    setup = await make()
    setup.server._permission_checker = SimpleNamespace(plan_requires_confirmation=lambda plan: True)
    setup.plan.actions[:] = [INFO.model_copy(update={"destructive": True}, deep=True)]
    running = asyncio.ensure_future(setup.request())
    for _ in range(4000):
        if setup.ws.params("confirm_required"):
            break
        await asyncio.sleep(0.001)
    [card] = setup.ws.params("confirm_required")
    assert card["cost"]["spent_usd"] == pytest.approx(CALL_USD) and card["cost"]["can_cap"] is True
    await setup.server._handle_confirm(
        {
            "plan_id": card["plan_id"],
            "confirmed": True,
            "approved_indices": [row["index"] for row in card["actions"]],
            "input_channel": "dialog",
            "cost_cap_usd": 0.4,
        },
        setup.ws,
    )
    assert (await running)["status"] == "success"
    assert setup.server._latest_cost.cap_usd == 0.4


async def test_an_older_window_answers_the_question_without_an_amount(make) -> None:
    setup = await make(_config(default_task_cap_usd=0.07))
    running = asyncio.ensure_future(setup.request())
    question = await setup.question()
    answer = {"plan_id": question["plan_id"], "confirmed": True, "approved_indices": [0], "input_channel": "dialog"}
    assert (await setup.server._handle_confirm(answer, setup.ws))["status"] == "ok"
    assert (await running)["status"] == "success"
    assert setup.server._latest_cost.cap_usd == 0.14  # the amount the card named


# ---------------------------------------------------------------- background jobs


async def test_a_background_job_stops_at_the_default_cap_and_its_report_says_so(make) -> None:
    from pilot.agents.autonomous import AutonomousExecutor

    setup = await make(_config(default_task_cap_usd=0.03))
    decomposition = SimpleNamespace(error="", is_complex=False, subtasks=[], to_dict=dict)

    async def decompose(_goal: str) -> Any:
        await setup.router.generate("split")
        return decomposition

    jobs = AutonomousExecutor(setup.server._planner, setup, MagicMock(), SimpleNamespace(decompose=decompose))
    jobs.set_cost_scope(lambda key: setup.server._cost_scope(key, background=True))
    said: list[str] = []

    async def speech(text: str, *_args: Any) -> None:
        said.append(text)

    jobs.set_speech(speech)
    job = await jobs.submit("look at the disks", source="scheduled")
    await jobs._active_tasks[job.job_id]
    stopped = "The job stopped at the limit of $0.03 for model calls. Steps already done stay done."
    assert job.result_summary == stopped
    assert said == [f"Task failed. {stopped}"]
    assert setup.questions() == [] and setup.router.calls == 1


# ---------------------------------------------------------------- what is said


async def test_nothing_about_cost_is_said_unasked(make) -> None:
    setup = await make()
    response = await setup.request()
    for text in (response["message"], response.get("spoken", "")):
        assert "$" not in text and "cost" not in text.casefold()


async def test_the_cost_is_answered_when_asked(make) -> None:
    setup = await make()
    server = setup.server
    assert await server._cost_request("what did that cost?") is None  # nothing has run
    await setup.request()
    assert await server._cost_request("What did that cost?") == "That cost $0.105 in model calls."
    assert await server._cost_request("what will that cost") is None  # no plan is open
    server._last_turn_kind = "answer"  # the talk moved on: "that" may be a flight
    assert await server._cost_request("how much did that cost") is None
    assert await server._cost_request("what did that task cost") == "That cost $0.105 in model calls."
    server._interactive_request_active = True
    view = setup.ws.params("plan_preview")[0]["cost"]
    assert (await server._handle_interject({"input": "what will that cost?"}, setup.ws))["message"] == view["line"]
    assert server._live_correction is None


def test_the_pause_and_the_stop_fit_the_spoken_limit() -> None:
    for unpriced in (set(), {"m"}):
        request = tc.RequestCost("t", cap_usd=999.99, unpriced=unpriced)
        for sentence in (tc.pause_sentence(request), tc.stopped_sentence(request)):
            assert len(sentence) <= SPOKEN_LIMIT
            assert for_ear(sentence)


async def test_the_spoken_request_hears_the_pause_after_its_approval() -> None:
    from pilot.conversation.handover import keep_company

    pause = tc.pause_sentence(tc.RequestCost("t", cap_usd=0.07))
    states = [
        {"phase": "awaiting_approval", "approval_line": "Delete it. Press Approve."},
        {"phase": "acting"},
        {"phase": "awaiting_approval", "approval_line": pause},
        {"phase": "awaiting_approval", "approval_line": pause},
    ]
    said: list[str] = []

    async def speak(line: str, _channel: str, _key: str) -> str:
        said.append(line)
        return "spoken"

    class _Done(Exception):
        pass

    def status() -> dict[str, Any]:
        if not states:
            raise _Done
        return states.pop(0)

    with pytest.raises(_Done):
        await keep_company(acknowledgement_text="", speak=speak, status=status, clock=lambda: 0.0, poll=0.0)
    assert said == ["Delete it. Press Approve.", pause]


@pytest.mark.parametrize(
    ("low", "high", "said"),
    [
        (0.0, 0.000299, "up to $0.0003"),
        (0.00004, 0.0003, "up to $0.0003"),
        (0.0001, 0.0003, "$0.0001 to $0.0003"),
        (0.0, 0.00004, "less than $0.0001"),
        (0.0, 0.0, "less than $0.0001"),
        (0.024, 0.024, "about $0.024"),
    ],
)
def test_a_range_never_starts_at_an_amount_that_reads_as_nothing(low: float, high: float, said: str) -> None:
    request = tc.RequestCost("t", usd=0.0005, calls=1, plans=1)
    earlier = [low] * 3 + [high] * 9
    line = tc.cost_view(_config(), request, earlier)["line"]
    assert line == f"Spent so far: $0.0005. Earlier tasks like this cost {said} to run."
    assert "$0.00 " not in line


@pytest.mark.parametrize(
    ("spent", "calls", "limit", "offered"),
    [
        (0.07, 2, 0.07, 0.14),
        (0.000665, 2, 0.0002, 0.001),  # one more call like its own: a limit of $0.0002 would stop the very next one
        (0.0003, 3, 0.0002, 0.0005),
        (0.021, 3, 0.02, 0.041),
        (0.052, 4, 0.05, 0.11),
        (1.004, 90, 1.0, 2.01),
    ],
)
def test_the_offered_limit_fits_the_limit_just_reached(spent, calls, limit, offered) -> None:
    request = tc.RequestCost("t", usd=spent, calls=calls, cap_usd=limit)
    assert tc.suggested_cap(request) == offered > spent
