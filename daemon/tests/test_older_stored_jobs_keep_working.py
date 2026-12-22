"""Schedules, recordings and triggers stored before a stored job kept who made it.

Fixtures are written in the shape the older versions stored (the v0.16.0 scheduled-run row and recording record, and
the trigger store entry before ``created_source``). What is enforced:
- A schedule or a recording (only the window could make one) is a typed maker's, within what a background job could
  do then (``source_scope.PRE_MAKER_CEILING``), and that maker is written back on it once.
- A trigger whose stored steps include one that needs approval and are approved (approved on a card in the window) is
  a typed maker's in the same way; any other trigger keeps the narrowest scope, and the person is told once, across
  restarts, that it was made with an older version and how to bring it back.
- A record that names its maker is left as it is.
- A stored skill step whose skill waits for approval is not run, and the person is told once how to approve it.
"""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from pilot.actions import Action, ActionPlan, ActionResult, ActionType, FileParams, SkillRunParams
from pilot.agents.planner import Planner
from pilot.config import PilotConfig
from pilot.security.gateway import AgentGateway, InvocationSource, SourceProfile, TaskScopeOverride
from pilot.security.source_scope import (
    PRE_MAKER_CEILING,
    JobOrigin,
    job_ceiling,
    refused_under,
    source_scope,
)
from pilot.system import triggers
from pilot.workflows.recorded_workflows import RecordedWorkflowStore
from pilot.workflows.scheduled_runs import ScheduledRunStore

PRE = PRE_MAKER_CEILING.model_dump(mode="json")


def _action(action_type: ActionType, target: str, **params: Any) -> Action:
    return Action(action_type=action_type, target=target, parameters=Planner._parse_parameters(action_type, params))


def _runs_for(maker_source: str, maker_scope: dict[str, Any] | None, action: Action, config=None) -> bool:
    scope = TaskScopeOverride.model_validate(maker_scope) if maker_scope else None
    source, ceiling = job_ceiling(config, JobOrigin.MAKER, maker_source=maker_source or None, maker_scope=scope)
    return not refused_under(config, action, source, ceiling)


SLACK = _action(ActionType.API_SLACK, "#team", message="Daily numbers are in")
NAVIGATE = _action(ActionType.BROWSER_NAVIGATE, "https://example.com", url="https://example.com")
DELETE = _action(ActionType.FILE_DELETE, "C:\\w\\old", path="C:\\w\\old")
SHUTDOWN = _action(ActionType.POWER_SHUTDOWN, "now")


# ── Schedules ────────────────────────────────────────────────────────


def _old_schedule_row(db, run_id: str = "run-1", **extra: Any) -> None:
    """A schedule as v0.16.0 stored it (ScheduledRun.to_dict of that version), plus ``extra``."""
    record = {
        "run_id": run_id, "name": "Morning numbers", "goal": "Post the numbers to the team channel",
        "allowed_actions": ["api_slack", "browser_navigate"], "every_minutes": 0, "daily_at": "08:30",
        "weekdays": [], "enabled": True, "next_run_at": 0.0, "last_run_at": 0.0, "last_job_id": "",
        "last_status": "", "created_at": 1.0, **extra,
    }  # fmt: skip
    with sqlite3.connect(db) as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS scheduled_runs (run_id TEXT PRIMARY KEY, record_json TEXT NOT NULL)"
        )
        connection.execute("INSERT INTO scheduled_runs VALUES (?, ?)", (run_id, json.dumps(record)))


def _row(db, run_id: str) -> dict[str, Any]:
    with sqlite3.connect(db) as connection:
        (raw,) = connection.execute("SELECT record_json FROM scheduled_runs WHERE run_id = ?", (run_id,)).fetchone()
    return json.loads(raw)


async def test_an_older_schedule_is_a_typed_makers_within_what_it_could_do_then_and_is_recorded_once(tmp_path):
    db = tmp_path / "scheduled_runs.db"
    _old_schedule_row(db)
    [run] = await ScheduledRunStore(db).list()
    assert (run.created_source, run.created_scope) == ("interactive", PRE)
    assert (_row(db, "run-1")["created_source"], _row(db, "run-1")["created_scope"]) == ("interactive", PRE)
    # What it ran yesterday it runs today; nothing a background job could not do then.
    assert _runs_for(run.created_source, run.created_scope, SLACK)
    assert _runs_for(run.created_source, run.created_scope, NAVIGATE)
    assert not _runs_for(run.created_source, run.created_scope, DELETE)
    assert not _runs_for(run.created_source, run.created_scope, SHUTDOWN)


async def test_an_older_schedule_never_runs_wider_than_a_typed_maker_may_today(tmp_path):
    db = tmp_path / "scheduled_runs.db"
    _old_schedule_row(db)
    [run] = await ScheduledRunStore(db).list()
    config = PilotConfig()
    config.gateway.source_profiles["interactive"] = SourceProfile(
        max_tier={"shell": 4, "browsing": 4, "system_control": 4, "other": 4},
        deny_action_types=["api_slack"],
        allow_root=True,
    )
    assert not _runs_for(run.created_source, run.created_scope, SLACK, config)


async def test_a_schedule_that_names_its_maker_is_left_as_it_is(tmp_path):
    db = tmp_path / "scheduled_runs.db"
    voice = source_scope(None, InvocationSource.VOICE).model_dump(mode="json")
    _old_schedule_row(db, created_source="voice", created_scope=voice)
    [run] = await ScheduledRunStore(db).list()
    assert (run.created_source, run.created_scope) == ("voice", voice)
    assert _row(db, "run-1")["created_source"] == "voice"


# ── Recordings ───────────────────────────────────────────────────────


def _old_recording(**extra: Any) -> dict[str, Any]:
    """A saved recording as v0.16.0 stored it."""
    return {
        "id": "rec-1", "name": "Fill the weekly form", "goal": "Fill the weekly form",
        "created_at": "2026-10-20T09:00:00+00:00",
        "steps": [{"action_type": "mouse_click", "parameters": {"x": 10, "y": 20, "button": "left", "clicks": 1}}],
        "samples": [], "omitted_actions": 0, "overlap_warning": False, "visual_gaps": 0, "schedule": None,
        "feedback": [], **extra,
    }  # fmt: skip


def _recordings(tmp_path, *records: dict[str, Any]) -> RecordedWorkflowStore:
    store = RecordedWorkflowStore(tmp_path / "recordings.enc", key_provider=lambda: b"k" * 32)
    with store._records_lock:
        store._write(list(records))
    return store


def test_an_older_recording_replays_as_a_typed_makers_and_is_recorded_once(tmp_path):
    store = _recordings(tmp_path, _old_recording())
    [workflow] = store.list()
    assert (workflow["created_source"], workflow["created_scope"]) == ("interactive", PRE)
    with store._records_lock:
        [kept] = store._read()
    assert kept["created_source"] == "interactive"
    click = _action(ActionType.MOUSE_CLICK, "10,20", x=10, y=20)
    assert _runs_for(workflow["created_source"], workflow["created_scope"], click)


def test_a_recording_that_names_its_maker_is_left_as_it_is(tmp_path):
    gesture = source_scope(None, InvocationSource.GESTURE).model_dump(mode="json")
    store = _recordings(tmp_path, _old_recording(created_source="gesture", created_scope=gesture))
    [workflow] = store.list()
    assert (workflow["created_source"], workflow["created_scope"]) == ("gesture", gesture)


# ── Triggers ─────────────────────────────────────────────────────────

SHELL = _action(ActionType.SHELL_COMMAND, "echo saved", command="echo saved")
NOTE = Action(
    action_type=ActionType.FILE_WRITE,
    target="C:\\w\\seen.txt",
    parameters=FileParams(path="C:\\w\\seen.txt", content="seen", append=True),
)


def _old_trigger(trigger_id: str, *, steps: list[Action], approved: bool, command: str = "x", **extra: Any):
    """A trigger store entry as written before ``created_source`` existed."""
    return {
        "id": trigger_id, "name": trigger_id, "trigger_type": "file_modified", "condition": {"path": "C:\\w\\a.txt"},
        "action_command": command, "enabled": True, "fire_count": 0, "max_fires": 0, "cooldown_seconds": 60,
        "last_fired": 0, "created_at": "2026-11-20T09:00:00", "disabled_reason": "", "condition_held": None,
        "steps": [step.model_dump(mode="json") for step in steps], "steps_approved": approved, "pending": None,
        "last_outcome": "", "notify_only": False, "local_hosts": [], **extra,
    }  # fmt: skip


def _write_store(path, *entries: dict[str, Any]) -> None:
    path.write_text(json.dumps({"version": 1, "engine_running": False, "triggers": list(entries)}), encoding="utf-8")


def _engine(path, monkeypatch) -> triggers.TriggerEngine:
    engine = triggers.TriggerEngine()
    engine.attach_store(path)
    monkeypatch.setattr(triggers, "_engine", engine)
    return engine


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def execute(self, plan: ActionPlan, **kwargs: Any) -> list[ActionResult]:
        self.calls.append(kwargs)
        return [ActionResult(action=a, success=True, output="ok") for a in plan.actions]


def _server(executor: Any, job: Any = None):
    from pilot.server import PilotServer

    server = PilotServer(PilotConfig())
    server._running = True
    server._executor = executor
    server._broadcast_notification = AsyncMock()
    server._speak_companion_text = AsyncMock()
    server._task_receipts = None
    server._agent_gateway = AgentGateway(server.config, MagicMock())
    server._orchestrator = None
    server._autonomous = SimpleNamespace(
        submit=AsyncMock(return_value=SimpleNamespace(job_id="job-1")), get_job=lambda _job_id: job
    )
    return server


def _told(server) -> list[str]:
    return [c.args[1]["text"] for c in server._broadcast_notification.await_args_list if c.args[0] == "watch_fired"]


OLDER = (
    "It was made with an older version of Heliox, which did not keep who made it, and Heliox no longer runs that for "
    "a trigger without knowing. Ask for the trigger again by typing it in the window, and it will run as before."
)


async def test_an_older_trigger_whose_approved_steps_needed_a_card_runs_them_as_a_typed_makers(tmp_path, monkeypatch):
    path = tmp_path / "triggers.json"
    _write_store(path, _old_trigger("approved", steps=[SHELL], approved=True))
    engine = _engine(path, monkeypatch)
    trigger = engine.get_trigger("approved")
    assert (trigger.created_source, trigger.created_scope) == ("interactive", PRE)
    assert json.loads(path.read_text(encoding="utf-8"))["triggers"][0]["created_source"] == "interactive"
    recorder = _Recorder()
    server = _server(recorder)
    await server._dispatch_reactive_trigger(trigger)
    [call] = recorder.calls
    assert call["invocation_source"] == InvocationSource.TRIGGER_STEPS
    expected = source_scope(None, InvocationSource.INTERACTIVE, PRE_MAKER_CEILING)
    assert call["scope_override"].model_dump(mode="json") == expected.model_dump(mode="json")


async def test_an_older_trigger_whose_steps_were_never_approved_keeps_the_narrow_scope_and_is_told_once(
    tmp_path, monkeypatch
):
    path = tmp_path / "triggers.json"
    _write_store(path, _old_trigger("waiting", steps=[SHELL], approved=False))
    engine = _engine(path, monkeypatch)
    assert engine.get_trigger("waiting").created_source == ""
    recorder = _Recorder()
    server = _server(recorder)
    await server._dispatch_reactive_trigger(engine.get_trigger("waiting"))
    await server._dispatch_reactive_trigger(engine.get_trigger("waiting"))
    # A restart: the store is read again, and the same trigger fires again.
    again = _engine(path, monkeypatch)
    later = _server(_Recorder())
    await later._dispatch_reactive_trigger(again.get_trigger("waiting"))
    assert recorder.calls == []
    [said] = _told(server)
    assert said.endswith(OLDER)
    assert _told(later) == []
    assert again.get_trigger("waiting").pending["why"] == "older maker"


async def test_an_older_trigger_with_only_harmless_approved_steps_keeps_the_narrow_scope(tmp_path, monkeypatch):
    path = tmp_path / "triggers.json"
    _write_store(path, _old_trigger("note", steps=[NOTE], approved=True))
    engine = _engine(path, monkeypatch)
    assert engine.get_trigger("note").created_source == ""


async def test_an_older_trigger_stored_as_words_keeps_the_narrow_scope_and_a_refusal_is_told_once(
    tmp_path, monkeypatch
):
    path = tmp_path / "triggers.json"
    _write_store(path, _old_trigger("words", steps=[], approved=False, command="Post the numbers to the team"))
    engine = _engine(path, monkeypatch)
    trigger = engine.get_trigger("words")
    assert trigger.created_source == ""
    job = SimpleNamespace(refusal="I didn't run the api slack step.")
    server = _server(_Recorder(), job)
    await server._dispatch_reactive_trigger(trigger)
    kwargs = server._autonomous.submit.await_args.kwargs
    assert (kwargs["origin"], kwargs["maker_source"]) == ("maker", "")
    for job_id in ("job-1", "job-2"):
        server.__dict__.setdefault("_trigger_jobs", {})[job_id] = "words"
        await server._finish_trigger_job({"job_id": job_id, "status": "failed"})
    [said] = _told(server)
    assert said.endswith(OLDER)


def test_a_job_refused_for_an_older_trigger_says_how_to_bring_it_back():
    from pilot.failure_sentences import job_origin_refusal

    older = job_origin_refusal("maker", SLACK, typing_allows=True, maker_known=False)
    assert "older version of Heliox" in older and "typing it in the window" in older
    known = job_origin_refusal("maker", SLACK, typing_allows=True)
    assert known.startswith("I didn't run the api slack step: whoever set this up couldn't do that directly")


async def test_asking_for_an_older_trigger_again_records_who_asked(tmp_path, monkeypatch):
    path = tmp_path / "triggers.json"
    _write_store(path, _old_trigger("words", steps=[], approved=False, command="Post the numbers to the team"))
    engine = _engine(path, monkeypatch)
    typed = source_scope(None, InvocationSource.INTERACTIVE)
    await triggers.trigger_create(
        "words", "file_modified", {"path": "C:\\w\\a.txt"}, "Post the numbers to the team",
        created_by=(InvocationSource.INTERACTIVE, typed),
    )  # fmt: skip
    trigger = engine.get_trigger("words")
    assert (trigger.created_source, trigger.created_scope) == ("interactive", typed.model_dump(mode="json"))
    await engine.stop()


async def test_a_trigger_that_names_its_maker_is_left_as_it_is(tmp_path, monkeypatch):
    path = tmp_path / "triggers.json"
    voice = source_scope(None, InvocationSource.VOICE).model_dump(mode="json")
    _write_store(
        path, _old_trigger("spoken", steps=[SHELL], approved=True, created_source="voice", created_scope=voice)
    )
    engine = _engine(path, monkeypatch)
    trigger = engine.get_trigger("spoken")
    assert (trigger.created_source, trigger.created_scope) == ("voice", voice)


# ── A stored skill step ──────────────────────────────────────────────


@pytest.fixture
def waiting_skill(tmp_path, monkeypatch):
    from pilot.skills import approval

    skill_file = tmp_path / "numbers.py"
    skill_file.write_text("# a skill\n", encoding="utf-8")
    registry = SimpleNamespace(pending={"team.numbers": str(skill_file)})
    monkeypatch.setattr(approval, "_registry", registry)
    return registry


async def test_an_older_skill_step_waits_for_its_code_to_be_approved_and_is_told_once(
    tmp_path, monkeypatch, waiting_skill
):
    skill = Action(
        action_type=ActionType.SKILL_RUN, target="team.numbers", parameters=SkillRunParams(skill_id="team.numbers")
    )
    path = tmp_path / "triggers.json"
    _write_store(path, _old_trigger("skill", steps=[skill], approved=True))
    engine = _engine(path, monkeypatch)
    recorder = _Recorder()
    server = _server(recorder)
    await server._dispatch_reactive_trigger(engine.get_trigger("skill"))
    await server._dispatch_reactive_trigger(engine.get_trigger("skill"))
    assert recorder.calls == []
    [said] = _told(server)
    assert said.endswith(
        "but I did not run the skill team.numbers: Heliox now runs a skill only after you approve its code. Ask for "
        "team.numbers once by typing it in the window: its code is shown on a card, and after you approve it, this "
        "trigger runs it again."
    )
    # The person approved the skill's code by typing: it is no longer waiting, and the next fire runs it.
    waiting_skill.pending.clear()
    await server._dispatch_reactive_trigger(engine.get_trigger("skill"))
    assert len(recorder.calls) == 1
