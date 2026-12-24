"""A schedule this computer cannot keep is refused in Heliox's own sentence, also when the model made no plan for it."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pilot.agents.planner import Planner
from pilot.system import scheduler
from pilot.system.platform_detect import Platform
from pilot.system.schedule_form import asked_interval

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday"]


@pytest.mark.parametrize(
    ("request_text", "form"),
    [
        ("Run C:\\w\\backup.cmd every 45 minutes on weekdays", {"every": "minutes", "count": 45, "on": DAYS}),
        ("Schedule /w/backup.sh every 2 hours on Monday and Friday.", {"every": "hours", "count": 2,
                                                                        "on": ["monday", "friday"]}),
        ("Please start backup.cmd every 7 min", {"every": "minutes", "count": 7}),
        ("Run backup.cmd every weekday at 9", None),
        ("Run backup.cmd every 45 minutes until I say stop", None),
        ("Remind me every 45 minutes on weekdays to stand up", None),
        ("What runs every 45 minutes on weekdays?", None),
    ],
)  # fmt: skip
def test_the_interval_a_request_ends_with(request_text, form):
    assert asked_interval(request_text) == form


async def _planned(request: str, monkeypatch, platform: Platform) -> str:
    monkeypatch.setattr(scheduler, "CURRENT_PLATFORM", platform)
    monkeypatch.setattr(scheduler, "_has_crontab", lambda: True)
    answer = '{"explanation": "The scheduler cannot do that, I am afraid.", "actions": []}'
    model = SimpleNamespace(generate=AsyncMock(return_value=answer))
    memory = MagicMock(get_context=AsyncMock(return_value=""), get_history=AsyncMock(return_value=[]))
    plan = await Planner(model, memory).plan(request, person_words=request)
    assert plan.actions == [] and plan.error is None
    return plan.explanation


@pytest.mark.parametrize("platform", [Platform.WINDOWS, Platform.MACOS, Platform.LINUX])
async def test_an_interval_on_some_days_gets_heliox_own_sentence(monkeypatch, platform):
    said = await _planned("Run /w/backup.sh every 45 minutes on weekdays", monkeypatch, platform)
    where = "this Mac" if platform == Platform.MACOS else "this computer"
    assert said.startswith(f"I can't schedule 'every 45 minutes on weekdays' on {where}. I can do every ")
    assert said.endswith(", or weekdays at a set time.")


async def test_what_can_be_scheduled_or_is_worded_otherwise_keeps_the_models_sentence(monkeypatch):
    for request in ("Run /w/backup.sh every 30 minutes", "Run /w/backup.sh every other full moon"):
        assert await _planned(request, monkeypatch, Platform.LINUX) == "The scheduler cannot do that, I am afraid."
