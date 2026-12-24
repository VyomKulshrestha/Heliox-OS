"""Every plan is made with the date, the weekday, the time and the time zone of this computer in front of the model, in
the part of the prompt that changes per request: the fixed part stays the same bytes for every plan."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pilot.actions import ActionPlan
from pilot.agents.destructive_critic import DestructiveCriticAgent
from pilot.agents.execution_companion import ExecutionCompanion
from pilot.agents.planner import Planner
from pilot.models.cloud import CACHE_PREFIX
from pilot.system import schedule_form
from pilot.system.schedule_form import now_line

INDIA = timezone(timedelta(hours=5, minutes=30), "India Standard Time")
MOMENT = datetime(2026, 12, 24, 9, 5, tzinfo=INDIA)
LINE = "Now on this computer: Thursday 24 December 2026 at 9:05, 2026-12-24, India Standard Time, UTC+05:30."


@pytest.fixture
def clock(monkeypatch):
    now = [MOMENT]
    monkeypatch.setattr(schedule_form, "local_now", lambda: now[0])
    return now


def test_the_line_holds_the_day_the_date_the_time_and_the_zone():
    assert now_line(MOMENT) == LINE
    west = datetime(2027, 1, 1, 0, 0, tzinfo=timezone(timedelta(hours=-8), "PST"))
    assert now_line(west).endswith("Friday 1 January 2027 at 0:00, 2027-01-01, PST, UTC-08:00.")
    assert now_line(datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc)).endswith("2027-01-01, UTC, UTC+00:00.")


async def test_the_planner_gets_it_with_each_request_and_the_fixed_part_does_not_change(clock):
    model = SimpleNamespace(generate=AsyncMock(return_value='{"explanation": "Hello there.", "actions": []}'))
    memory = MagicMock(get_context=AsyncMock(return_value=""), get_history=AsyncMock(return_value=[]))
    planner = Planner(model, memory)
    await planner.plan("Run backup.cmd tomorrow at 9 in the morning")
    clock[0] = MOMENT + timedelta(days=3, hours=2)
    await planner.plan("Run backup.cmd tomorrow at 9 in the morning")
    first, second = (call.args[0] for call in model.generate.await_args_list)
    assert LINE in first[-1]["content"] and "never ask the person for today's date" in first[-1]["content"]
    assert "Sunday 27 December 2026 at 11:05" in second[-1]["content"]
    fixed = [[m["content"] for m in messages if m.get(CACHE_PREFIX)] for messages in (first, second)]
    assert fixed[0] == fixed[1] and len(fixed[0]) == 1 and "December" not in fixed[0][0]


async def test_a_repair_round_gets_it_too(clock):
    model = SimpleNamespace(generate=AsyncMock(return_value='{"explanation": "Hello there.", "actions": []}'))
    memory = MagicMock(get_context=AsyncMock(return_value=""), get_history=AsyncMock(return_value=[]))
    await Planner(model, memory).plan("Run backup.cmd tomorrow", error_context="it failed")
    assert LINE in model.generate.await_args.args[0][-1]["content"]


async def test_the_reviewers_can_check_a_date(clock):
    plan = ActionPlan(actions=[], explanation="Once on 25 December.")
    model = SimpleNamespace(generate=AsyncMock(return_value="{}"))
    await ExecutionCompanion(model).review("Run it tomorrow", plan)
    await DestructiveCriticAgent(model).review("Run it tomorrow", plan)
    for call in model.generate.await_args_list:
        said = call.args[0] if isinstance(call.args[0], str) else str(call.args[0])
        assert LINE in said, call


def test_the_card_states_the_date_in_words():
    form = {"every": "once", "date": "2026-12-25", "at": "09:00"}
    assert "Friday 25 December 2026 at 9:00" in schedule_form.words(form)
