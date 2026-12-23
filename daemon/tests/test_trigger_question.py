"""Requests about one trigger and the one question "which one do you mean?" (pilot.agents.trigger_requests makes the
plan, pilot.agents.clarify the question): one that fits is acted on, two to four are the choices of one question whose
answer is carried out, and more, or none, end with a sentence. The planner is the real one and asks no model; the
executor, the window and the store are scratch ones."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pilot.actions import Action, ActionPlan, ActionType, TriggerParams
from pilot.agents.clarify import Clarifier
from pilot.agents.planner import Planner
from pilot.reply_rules import ear_faults
from pilot.system import triggers
from tests.test_clarify import _FakePermissionChecker, _FakeWs, _sent, _type, daemon, reports  # noqa: F401
from tests.test_clarify import docs as docs  # noqa: PLC0414 - fixtures this file's own ones are built on
from tests.test_trigger_requests import _plain, engine, four  # noqa: F401

COPY = "the one that watches notes.txt and is set to copy it to the backup folder"
TELL = "the one that watches notes.txt and is set to tell you"
VERBS = [
    ("Delete the trigger that watches notes.txt", ActionType.TRIGGER_DELETE),
    ("Pause the trigger that watches notes.txt", ActionType.TRIGGER_STOP),
    ("Turn the trigger that watches notes.txt back on", ActionType.TRIGGER_START),
]


@pytest.fixture
def server(daemon, four):  # noqa: F811
    model = MagicMock()
    model.generate = MagicMock(side_effect=AssertionError("no model is asked"))
    daemon._planner = Planner(model, MagicMock())
    return daemon


def _steps(server) -> list[tuple[ActionType, str]]:
    return [(a.action_type, a.parameters.trigger_id) for plan in server._executor.ran for a in plan.actions]


@pytest.mark.parametrize(("words", "kind"), VERBS)
async def test_one_that_fits_is_acted_on_with_no_question(server, four, words, kind):  # noqa: F811
    reply = await _type(server, words.replace("notes.txt", "watched.txt"))
    assert _steps(server) == [(kind, four["watched"].id)]
    assert "question" not in reply and _sent(server, "question_asked") == []


async def test_deleting_the_one_that_fits_still_shows_its_card(server):
    server._permission_checker = _FakePermissionChecker(requires_confirmation=True)

    class _Window(_FakeWs):
        cards = 0

        async def send(self, message):
            if '"confirm_required"' in message:
                _Window.cards += 1
                plan_id = next(iter(server._pending_confirms))
                await server._handle_confirm({"plan_id": plan_id, "confirmed": False}, self)

    reply = await _type(server, "Delete the trigger that watches watched.txt", _Window())
    assert _Window.cards == 1 and reply["status"] == "cancelled" and _steps(server) == []


@pytest.mark.parametrize("answer", ["the second one", "the one that tells me", "the backup one", None])
@pytest.mark.parametrize(("words", "kind"), VERBS)
async def test_two_that_fit_make_one_question_and_the_answer_is_carried_out(server, four, words, kind, answer):  # noqa: F811
    reply = await _type(server, words)
    assert reply["message"] == f"Which trigger do you mean, {COPY} or {TELL}?"
    assert reply["spoken"] == "Two triggers fit that, and they are on the screen. Which one do you mean?"
    assert ear_faults(reply["spoken"]) == [] and _steps(server) == []
    assert [c["label"] for c in reply["question"]["candidates"]] == [COPY, TELL]
    _plain(reply["message"])
    assert triggers.get_engine().offered() == []  # one place waits for the answer, not two

    if answer is None:
        reply = await _type(server, TELL, question_id=reply["question"]["id"], choice=1)
    else:
        reply = await _type(server, answer)
    picked = four["copy" if answer == "the backup one" else "gone"].id
    assert _steps(server) == [(kind, picked)] and reply["status"] == "success"
    assert len(_sent(server, "question_asked")) == 1 and "Which" not in reply["message"]


async def test_the_answer_planned_again_is_still_that_trigger(server, four):  # noqa: F811
    """A review or a failed step may ask for a new plan: it is made from the pick, not from the words that fit two."""
    await _type(server, "Pause the trigger that watches notes.txt")
    chosen = server._open_question.current.choose([1])
    plan = await server._planner.plan(chosen.planner_input())
    assert [(a.action_type, a.parameters.trigger_id) for a in plan.actions] == [
        (ActionType.TRIGGER_STOP, four["gone"].id)
    ]


async def test_more_than_four_and_none_get_a_sentence_and_no_question(server, engine, tmp_path):  # noqa: F811
    none = await _type(server, "Delete the trigger that watches other.txt")
    assert none["message"].startswith("No trigger matches that, so nothing was deleted. There are 4: the one that ")
    for word in ("red", "green", "blue"):
        engine.create_trigger(word, "file_modified", {"path": str(tmp_path / "notes.txt")}, f"print the {word} page")
    many = await _type(server, "Delete the trigger that watches notes.txt")
    assert many["message"].startswith(
        "5 triggers match that, so nothing was deleted. Say what the one you mean watches, what it does or when you "
        f"made it. {COPY[0].upper()}{COPY[1:]}; "
    )
    assert "?" not in many["message"] and _sent(server, "question_asked") == [] and _steps(server) == []
    assert ear_faults(many["spoken"]) == [] and ear_faults(none["spoken"]) == []
    await _type(server, "Delete the trigger that prints the green page and watches notes.txt")
    assert [kind for kind, _id in _steps(server)] == [ActionType.TRIGGER_DELETE]


async def test_with_asking_turned_off_the_reply_itself_asks_once_and_the_next_one_picks(server, four):  # noqa: F811
    server.config.conversation.ask_when_unsure = False
    reply = await _type(server, "Pause the trigger that watches notes.txt")
    assert reply["message"].startswith("2 triggers match that, so nothing was paused. Which one should I pause? ")
    assert _sent(server, "question_asked") == [] and _steps(server) == []
    await _type(server, "the second one")
    assert _steps(server) == [(ActionType.TRIGGER_STOP, four["gone"].id)]


def _find(request: str, *steps: Action):
    return Clarifier(roots=list, triggers=triggers.candidates).find(request, ActionPlan(actions=list(steps)))


def _step(kind: ActionType, name: str) -> Action:
    return Action(action_type=kind, target=name, parameters=TriggerParams(name=name))


def test_a_model_s_step_is_asked_about_before_its_card_in_any_language(engine, four):  # noqa: F811
    step = _step(ActionType.TRIGGER_STOP, "the trigger that watches notes.txt")
    unclear = _find("Mets en pause le declencheur de notes.txt", step)
    assert (unclear.use, [c.value for c in unclear.candidates]) == ("pause", [four["copy"].id, four["gone"].id])
    assert _find("Supprime le declencheur", _step(ActionType.TRIGGER_DELETE, "the trigger on watched.txt")) is None


def test_every_trigger_at_once_is_not_a_question(engine, four):  # noqa: F811
    for request, name in (("pause my triggers", ""), ("stop the triggers", "my triggers")):
        assert _find(request, _step(ActionType.TRIGGER_STOP, name)) is None


async def test_the_conversation_keeps_the_question_without_names_and_how_the_answer_ended(server):
    """Typed: what a model elsewhere may read of the question holds no name found here, and after the answer the last
    task is the one that was done, so no reply can say it was not."""
    kept = SimpleNamespace(turns=[], ended=[])

    class _Turn:
        def finish(self, status, _result, said=""):
            kept.ended.append((status, said))

    server._conversation = SimpleNamespace(answered=lambda words="": kept.turns.append(words) or _Turn())
    server._model_router = MagicMock()
    server._conversation_ready = lambda: bool(server._open_question.current is None and _sent(server, "question_asked"))
    question = await _type(server, "Pause the trigger that watches notes.txt")
    assert server._question_kept(question) == "Which trigger do you mean?"
    server._interaction_runtime.transition = AsyncMock()
    done = await _type(server, "the second one")
    assert kept.turns == ["the second one"]
    assert kept.ended == [("success", done["spoken"] or done["message"])]


async def test_a_job_with_nobody_present_says_so_and_leaves_nothing_to_pick_from(server):
    plan = await server._planner.plan("Delete the trigger that watches notes.txt")
    said = await server._job_is_unclear("Delete the trigger that watches notes.txt", plan)
    assert said == "Two triggers fit the request and it does not say which one is meant, so nothing was changed."
    assert triggers.get_engine().offered() == []
