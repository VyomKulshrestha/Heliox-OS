"""Deleting, pausing, turning on and describing a trigger by what it watches and does (pilot.agents.trigger_requests,
TriggerEngine.resolve). The store is a scratch file; no model, no loop, no real time."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from pilot.actions import ActionResult, ActionType, TriggerParams
from pilot.agents.planner import Planner
from pilot.agents.trigger_requests import asked, described, plan_for
from pilot.reply_rules import ear_faults, screen_faults
from pilot.result_sentences import effect_said, step_said
from pilot.system import triggers
from pilot.task_reply import with_reply

GENERATED = ("watched-txt-change", "cpu-alert", "notes-watch-copy", "gone-check")


def _write(path: Path, content: str) -> dict:
    parameters = {"path": str(path), "content": content, "append": True}
    return {"action_type": "file_write", "target": str(path), "parameters": parameters}


@pytest.fixture
def engine(tmp_path: Path, monkeypatch) -> triggers.TriggerEngine:
    engine = triggers.TriggerEngine()
    engine.attach_store(tmp_path / "store" / "triggers.json")
    monkeypatch.setattr(triggers, "_engine", engine)

    async def no_loop() -> None:
        engine._running = True

    monkeypatch.setattr(engine, "start", no_loop)
    monkeypatch.setattr(engine, "is_running", lambda: engine._running)
    return engine


@pytest.fixture
def four(engine, tmp_path: Path) -> dict[str, triggers.Trigger]:
    watched, notes = str(tmp_path / "watched.txt"), str(tmp_path / "notes.txt")
    return {
        "watched": engine.create_trigger(
            GENERATED[0], "file_modified", {"path": watched}, "add it",
            steps=[_write(tmp_path / "fired.log", "seen a change")],
        ),
        "cpu": engine.create_trigger(GENERATED[1], "cpu_threshold", {"threshold": 90}, "", notify_only=True),
        "copy": engine.create_trigger(GENERATED[2], "file_modified", {"path": notes}, "copy it to the backup folder"),
        "gone": engine.create_trigger(GENERATED[3], "file_deleted", {"path": notes}, "", notify_only=True),
    }  # fmt: skip


async def _planned(request: str):
    model = MagicMock()
    model.generate = MagicMock(side_effect=AssertionError("no model is asked"))
    plan = await Planner(model, MagicMock()).plan(request)
    assert plan.error is None, plan.error
    return plan


def _plain(text: str) -> None:
    assert not any(name in text for name in GENERATED), text
    assert screen_faults(text) == []


# ── which trigger the words are about ──


@pytest.mark.parametrize(
    ("words", "which"),
    [
        ("the trigger that watches watched.txt", ["watched"]),
        ('the trigger that adds "seen a change" to fired.log', ["watched"]),
        ("the trigger that appends to fired.log when watched.txt changes", ["watched"]),
        ("my cpu trigger", ["cpu"]),
        ("the trigger that alerts me when the processor goes above 90 percent", ["cpu"]),
        ("the trigger that watches notes.txt", ["copy", "gone"]),
        ("the trigger that copies notes.txt", ["copy"]),
        ("the trigger that fires when notes.txt is deleted", ["gone"]),
        ("the trigger that fires when notes.txt changes", ["copy"]),
        ("the trigger that fires when watched.txt is deleted", []),
        ("the trigger that watches notes.txt and emails Bob", []),
        ("the trigger that watches other.txt", []),
        ("the trigger that alerts me when the processor goes above 80 percent", []),
        ("the trigger", ["watched", "cpu", "copy", "gone"]),
    ],
)
def test_the_words_are_held_against_what_each_trigger_is(engine, four, words, which) -> None:
    assert engine.resolve(words) == [four[key] for key in which]


def test_the_full_path_and_names_in_any_script(engine, tmp_path: Path) -> None:
    a = engine.create_trigger("a", "file_modified", {"path": str(tmp_path / "one" / "रिपोर्ट.txt")}, "tell me")
    b = engine.create_trigger("b", "file_modified", {"path": str(tmp_path / "two" / "報告.txt")}, "tell me")
    assert engine.resolve("the trigger that watches रिपोर्ट.txt") == [a]
    assert engine.resolve("the trigger that watches 報告.txt") == [b]
    assert engine.resolve(f"the trigger that watches {tmp_path / 'one' / 'रिपोर्ट.txt'}") == [a]


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 11, 12, 15, 0),
        datetime(2026, 12, 31, 23, 59, 58),
        datetime(2027, 1, 1, 14, 0, 30),
        datetime(2028, 2, 29, 15, 0),
        datetime(2027, 3, 14, 15, 0),  # clocks go forward in the United States
    ],
    ids=str,
)
def test_when_it_was_made(engine, four, now) -> None:
    ages = {"watched": 0, "cpu": 1, "copy": 3, "gone": 10}
    for key, days in ages.items():
        four[key].created_at = (now - timedelta(days=days)).isoformat()

    def resolve(words: str) -> list[triggers.Trigger]:
        return engine.resolve(words, now=now)

    assert resolve("the trigger I made today") == [four["watched"]]
    assert resolve("the trigger I created yesterday") == [four["cpu"]]
    assert resolve(f"the trigger I made on {(now - timedelta(days=3)):%A}") == [four["copy"]]
    assert resolve("my newest trigger") == [four["watched"]]
    assert resolve("the oldest trigger") == [four["gone"]]
    assert resolve("the newest trigger that watches notes.txt") == [four["copy"]]
    assert resolve("the trigger I made this morning") == []
    assert resolve("the trigger I made last week") == []


# ── the requests ──


@pytest.mark.parametrize(
    ("request_words", "verb", "what"),
    [
        ("Delete the trigger that watches watched.txt", "delete", "the trigger that watches watched.txt"),
        ("can you get rid of the trigger I made yesterday?", "delete", "the trigger I made yesterday"),
        ("Pause the notes.txt trigger, please.", "pause", "the notes.txt trigger"),
        ("turn the notes.txt trigger off", "pause", "the notes.txt trigger"),
        ("Turn the trigger that watches notes.txt back on", "resume", "the trigger that watches notes.txt"),
        ("resume the trigger for notes.txt", "resume", "the trigger for notes.txt"),
    ],
)
def test_a_request_about_one_trigger_is_read(request_words, verb, what) -> None:
    assert asked(request_words) == (verb, what)


@pytest.mark.parametrize(
    "words",
    [
        "delete all my triggers",
        "delete the trigger that watches a.txt and make one for b.txt",
        "pause the trigger on notes.txt for an hour",
        "delete the file trigger.txt",
        "delete the word trigger from notes.txt",
        "Create a trigger: whenever a.txt changes, append a line to b.log",
        "delete notes.txt",
        "",
    ],
)
def test_anything_else_goes_to_the_planner_s_model(words) -> None:
    assert asked(words) is None and plan_for(words) is None


# ── one fits ──


@pytest.mark.asyncio
async def test_delete_by_what_it_watches_plans_that_one_and_says_it(engine, four) -> None:
    plan = await _planned("Delete the trigger that watches watched.txt")
    (action,) = plan.actions
    assert action.action_type is ActionType.TRIGGER_DELETE and action.parameters.trigger_id == four["watched"].id
    assert effect_said(action).shown == "Remove the trigger that watches watched.txt."
    output = await triggers.trigger_delete(action.parameters.trigger_id)
    said = step_said(ActionResult(action=action, success=True, output=output))
    assert said.shown == said.spoken == "I've stopped watching watched.txt."
    assert four["watched"].id not in {item["id"] for item in engine.list_triggers()}
    _plain(plan.explanation)


@pytest.mark.asyncio
async def test_pause_and_turn_on_one_trigger_and_keep_it_over_a_restart(engine, four, tmp_path: Path) -> None:
    from pilot.agents.postconditions.triggers_schedules import trigger_engine_running, trigger_engine_stopped

    engine.set_wanted_running(True)
    engine._running = True
    (pause,) = (await _planned("Pause the trigger that watches watched.txt")).actions
    assert effect_said(pause).shown == "Pause the trigger that watches watched.txt until you turn it on again."
    output = await triggers.trigger_stop_engine(pause.parameters.trigger_id)
    result = ActionResult(action=pause, success=True, output=output)
    assert step_said(result).spoken == (
        "I've paused the trigger that watches watched.txt. It won't fire until you turn it on again."
    )
    assert "is paused" in str(await trigger_engine_stopped(result))
    assert engine._running and four["cpu"].enabled  # the others keep watching

    again = triggers.TriggerEngine()
    again.attach_store(engine.store_path)
    assert again.get_trigger(four["watched"].id).can_fire() is False
    assert again.get_trigger(four["cpu"].id).can_fire() is True
    listed = ActionResult(
        action=pause.model_copy(update={"action_type": ActionType.TRIGGER_LIST, "parameters": TriggerParams()}),
        success=True,
        output=await triggers.trigger_list(),
    )
    assert 'add "seen a change" to fired.log (paused)' in step_said(listed).shown
    _plain(step_said(listed).shown)

    (resume,) = (await _planned("turn the trigger that watches watched.txt back on")).actions
    result = ActionResult(
        action=resume, success=True, output=await triggers.trigger_start_engine(resume.parameters.trigger_id)
    )
    assert step_said(result).spoken == "The trigger that watches watched.txt is on again."
    assert "is on" in str(await trigger_engine_running(result)) and four["watched"].enabled


@pytest.mark.asyncio
async def test_turning_one_on_while_all_are_paused_says_the_others_are_on_too(engine, four) -> None:
    await triggers.trigger_stop_engine()
    engine._running = False
    (resume,) = (await _planned("resume the trigger that watches watched.txt")).actions
    output = await triggers.trigger_start_engine(resume.parameters.trigger_id)
    said = step_said(ActionResult(action=resume, success=True, output=output)).spoken
    assert said == (
        "The trigger that watches watched.txt is on again. All your triggers were paused, so the other 3 are on too."
    )


@pytest.mark.asyncio
async def test_a_file_changed_while_its_trigger_was_paused_does_not_fire_when_it_is_on_again(engine, tmp_path) -> None:
    import os

    watched = tmp_path / "watched.txt"
    watched.write_text("1", encoding="utf-8")
    os.utime(watched, (1000, 1000))
    made = engine.create_trigger("w", "file_modified", {"path": str(watched)}, "tell me", cooldown_seconds=0)
    assert await engine.evaluate_once() == []
    engine.set_enabled(made.id, False)
    os.utime(watched, (2000, 2000))
    assert await engine.evaluate_once() == []
    engine.set_enabled(made.id, True)
    assert await engine.evaluate_once() == []
    os.utime(watched, (3000, 3000))
    assert await engine.evaluate_once() == [made]


@pytest.mark.asyncio
async def test_every_trigger_is_still_paused_and_turned_on_together(engine, four) -> None:
    engine.set_enabled(four["cpu"].id, False)
    assert await triggers.trigger_stop_engine("all my triggers") == "Trigger engine stopped"
    assert engine.wanted_running is False
    assert await triggers.trigger_start_engine("") == "Trigger engine started with 4 triggers"
    assert four["cpu"].enabled and engine.wanted_running


@pytest.mark.asyncio
async def test_asking_for_a_paused_trigger_again_turns_it_on_and_makes_no_twin(engine, tmp_path) -> None:
    settings = ("w", "file_modified", {"path": str(tmp_path / "a.txt")}, "copy it")
    first = json.loads(await triggers.trigger_create(*settings))
    engine.set_enabled(first["id"], False)
    second = json.loads(await triggers.trigger_create(*settings))
    assert second["id"] == first["id"] and second["enabled"] is True and "note" not in second
    assert len(engine.list_triggers()) == 1


# ── several fit, none fits ──


@pytest.mark.asyncio
async def test_several_are_named_by_what_they_do_and_the_next_reply_picks(engine, four) -> None:
    plan = await _planned("Delete the trigger that watches notes.txt")
    assert plan.actions == []
    assert plan.explanation == (
        "2 triggers match that, so nothing was deleted. Which one should I delete? The one that watches notes.txt and "
        "is set to copy it to the backup folder; and the one that watches notes.txt and is set to tell you."
    )
    _plain(plan.explanation)
    reply = with_reply({"status": "success", "explanation": plan.explanation, "message": plan.explanation})
    assert reply["spoken"] and ear_faults(reply["spoken"]) == []

    request, note = triggers.pick_request("the second one")
    assert note == "Deleting: the one that watches notes.txt and is set to tell you"
    (action,) = (await _planned(request)).actions
    assert action.parameters.trigger_id == four["gone"].id


@pytest.mark.asyncio
async def test_a_pick_after_a_pause_question_pauses_and_never_deletes(engine, four) -> None:
    await _planned("Pause the trigger that watches notes.txt")
    request, _note = triggers.pick_request("both of them")
    steps = (await _planned(request)).actions
    assert [step.action_type for step in steps] == [ActionType.TRIGGER_STOP] * 2
    assert triggers.pick_request("delete the first one")[0].startswith("Delete the trigger with the id ")
    assert triggers.kept_sentence("neither") == "Okay, I've kept both triggers; nothing was paused."


def test_the_candidates_for_a_which_one_question_are_ids_with_plain_words(engine, four) -> None:
    words = [
        "the one that watches notes.txt and is set to copy it to the backup folder",
        "the one that watches notes.txt and is set to tell you",
    ]
    assert triggers.candidates("Delete the trigger that watches notes.txt") == [
        (four["copy"].id, words[0], words[0]),
        (four["gone"].id, words[1], words[1]),
    ]


def test_twins_are_told_apart_by_when_they_fire_and_were_made(engine, tmp_path: Path) -> None:
    path = {"path": str(tmp_path / "a.txt")}
    one = engine.create_trigger("x", "file_modified", path, "", notify_only=True)
    two = engine.create_trigger("y", "file_deleted", path, "", notify_only=True)
    assert triggers.described_apart([one, two]) == [
        "the one that watches a.txt and is set to tell you, when it changes",
        "the one that watches a.txt and is set to tell you, when it is deleted",
    ]
    three = engine.create_trigger("z", "file_modified", path, "", notify_only=True)
    one.created_at, three.created_at = "2026-05-03T09:05:00", "2026-05-04T10:06:07"
    assert triggers.described_apart([one, three]) == [
        "the one that watches a.txt and is set to tell you, when it changes, made on 3 May at 09:05:00",
        "the one that watches a.txt and is set to tell you, when it changes, made on 4 May at 10:06:07",
    ]


@pytest.mark.asyncio
async def test_none_fits_names_the_ones_there_are(engine, tmp_path: Path) -> None:
    assert (await _planned("delete the trigger that watches a.txt")).explanation == (
        "No trigger matches that, so nothing was deleted. There are no triggers."
    )
    engine.create_trigger("gen-name", "file_modified", {"path": str(tmp_path / "b.txt")}, "", notify_only=True)
    plan = await _planned("delete the trigger that watches a.txt")
    assert plan.actions == [] and plan.explanation == (
        "No trigger matches that, so nothing was deleted. There is one: the one that watches b.txt and is set to "
        "tell you."
    )


@pytest.mark.asyncio
async def test_a_model_s_step_that_fits_several_gets_the_same_question_and_no_generated_name(engine, four) -> None:
    from pilot.actions import Action
    from pilot.failure_sentences import failure_sentence
    from pilot.server import _is_terminal_execution_failure

    for kind, run in (
        (ActionType.TRIGGER_DELETE, triggers.trigger_delete),
        (ActionType.TRIGGER_STOP, triggers.trigger_stop_engine),
        (ActionType.TRIGGER_START, triggers.trigger_start_engine),
    ):
        action = Action(action_type=kind, target="x", parameters=TriggerParams(name="notes.txt"))
        with pytest.raises(triggers.TriggerNotFound) as caught:
            await run("notes.txt")
        shown, spoken = failure_sentence(action, str(caught.value))
        assert shown.startswith("2 triggers match that, so nothing was ") and "Which one should I " in shown
        assert ear_faults(spoken) == []
        _plain(shown)
        assert _is_terminal_execution_failure([ActionResult(action=action, success=False, error=str(caught.value))])
        action.parameters.name = GENERATED[0]
        _plain(failure_sentence(action, "the store is locked")[0])


# ── what does it do ──


def test_what_a_trigger_does_is_answered_from_the_stored_one(engine, four) -> None:
    four["watched"].fire_count = 2
    engine.set_enabled(four["gone"].id, False)
    assert described("What does the trigger that watches watched.txt do?") == (
        'The trigger that watches watched.txt is set to add "seen a change" to fired.log when it changes. It has '
        "fired 2 times."
    )
    assert described("describe the trigger that fires when notes.txt is deleted") == (
        "The trigger that watches notes.txt is set to tell you when it is deleted. It has not fired yet. It is paused."
    )
    assert described("tell me what the cpu trigger does") == (
        "The trigger that watches the processor is set to tell you when it goes above 90 percent. It has not fired yet."
    )
    assert described("what does the trigger that watches x.txt do").startswith("No trigger matches that. There are 4: ")
    assert triggers.pick_request("both of them") is None  # a question offers nothing to delete
    assert described("what does the word trigger mean") is None
