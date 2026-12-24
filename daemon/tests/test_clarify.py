"""One question when a request fits several things equally well (pilot.agents.clarify, pilot.conversation.open_question).

The first half checks what counts as unclear, how the question is worded and how an answer is read, on files in a
scratch folder. The second drives the daemon's execute handler, its voice dispatch and a background job with a fake
planner, executor and window, and a timer the test ends by hand. Nothing here opens, deletes or copies a real file.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pilot.actions import (
    Action,
    ActionPlan,
    ActionResult,
    ActionType,
    CodeExecParams,
    FileParams,
    TriggerParams,
    VerificationResult,
)
from pilot.agents.clarify import (
    DROPPED,
    Choice,
    Clarifier,
    TwoUnclear,
    is_thinking,
    nobody_to_ask,
    read_all,
    read_answer,
    settled_plan,
)
from pilot.config import PilotConfig, _merge_config
from pilot.conversation.open_question import MOVED_ON, UNANSWERED, OpenQuestion, QuestionCounts
from pilot.conversation.planner_context import HandoverContext
from pilot.reply_rules import ear_faults
from pilot.workflows.file_finder import FileFinder
from tests.test_execute_tracked import _FakePermissionChecker, _FakeWs, _server_ready_for_handle_execute

NOW = datetime(2026, 5, 20, 12, 0)
MARCH, APRIL = datetime(2026, 3, 12, 9, 0), datetime(2026, 4, 14, 9, 0)


def _file(folder, name: str, text: str = "", when: datetime = MARCH) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(text or name, encoding="utf-8")
    os.utime(path, (when.timestamp(), when.timestamp()))
    return str(path)


def _step(kind: ActionType, path: str, **params) -> Action:
    return Action(action_type=kind, target=path, parameters=FileParams(path=path, **params))


def _plan(*actions: Action, explanation: str = "The plan.") -> ActionPlan:
    return ActionPlan(actions=list(actions), explanation=explanation)


def _delete(path: str) -> ActionPlan:
    return _plan(_step(ActionType.FILE_DELETE, path))


@pytest.fixture
def docs(tmp_path):
    return tmp_path / "home" / "Documents"


@pytest.fixture
def reports(docs):
    return _file(docs, "report-march.docx"), _file(docs, "report-april.docx", when=APRIL)


@pytest.fixture
def clarifier(tmp_path):
    return Clarifier(roots=lambda: [tmp_path / "home"], now=lambda: NOW)


# ── what is unclear ──


def test_two_files_the_words_fit_equally_make_one_question_naming_both(clarifier, reports):
    unclear = clarifier.find("Delete the report", _delete(reports[0]))
    assert {c.value for c in unclear.candidates} == set(reports)
    assert unclear.shown == "Which report do you mean, report-march.docx or report-april.docx?"
    assert unclear.spoken(25) == "Which report do you mean, report march or report april?"
    assert [c.detail for c in unclear.candidates] == [
        "in Documents, changed 12 March",
        "in Documents, changed 14 April",
    ]


def test_the_same_name_in_two_folders_is_told_apart_by_the_folder(clarifier, docs, tmp_path):
    first = _file(docs, "report.pdf", "one")
    _file(tmp_path / "home" / "Downloads", "report.pdf", "two")
    unclear = clarifier.find("Delete report.pdf", _delete(first))
    assert unclear.shown == "Which report.pdf do you mean, the one in Documents or the one in Downloads?"
    said = unclear.spoken(25)
    assert said == "Which report.pdf do you mean, the one in Documents or the one in Downloads?"
    assert ear_faults(said) == [] and str(tmp_path) not in unclear.shown


def test_two_folders_of_one_name_are_asked_about(clarifier, tmp_path):
    first = tmp_path / "home" / "Documents" / "launch"
    other = tmp_path / "home" / "Archive" / "launch"
    first.mkdir(parents=True)
    other.mkdir(parents=True)
    unclear = clarifier.find("Delete the launch folder", _delete(str(first)))
    assert unclear.kind == "folder"
    assert unclear.shown == "Which launch folder do you mean, the one in Documents or the one in Archive?"


@pytest.mark.parametrize(
    "request_text",
    [
        "Delete the march report",  # the words tell them apart
        "Delete the report from March",
        "Delete all the reports, every report",
        "Delete the oldest report",
        "Delete it",  # names nothing: the conversation decides, as before
        "Clean my desktop",
    ],
)
def test_words_that_choose_or_name_nothing_make_no_question(clarifier, reports, request_text):
    assert clarifier.find(request_text, _delete(reports[0])) is None


def test_the_date_said_settles_it_when_the_names_do_not(clarifier, docs):
    first = _file(docs, "report-final.docx")
    _file(docs, "report-draft.docx", when=APRIL)
    assert clarifier.find("Delete the report from March", _delete(first)) is None
    assert clarifier.find("Delete the report from April", _delete(first)) is not None  # the plan took the other one


def test_a_full_path_a_whole_name_and_the_kind_of_file_settle_it(clarifier, docs, reports):
    assert clarifier.find(f"Delete {reports[0]}", _delete(reports[0])) is None
    whole = _file(docs, "report.docx")
    assert clarifier.find("Delete the report", _delete(whole)) is None
    pdf = _file(docs, "budget-a.pdf")
    _file(docs, "budget-b.xlsx")
    assert clarifier.find("Delete the budget pdf", _delete(pdf)) is None


def test_the_conversation_settles_it_only_when_it_names_the_plans_pick_alone(clarifier, reports):
    plan = _delete(reports[0])
    find = lambda *texts: clarifier.find("Delete the report", plan, settled_by=texts)  # noqa: E731
    assert find("The March report has the wrong numbers.") is None
    assert find("The April report has the wrong numbers.") is not None  # it names the other one
    assert find("I found the March report and the April report.") is not None
    # The latest line that names one of them decides, and nothing before it.
    assert find("I found the March report and the April report.", "The March report is wrong.") is not None
    assert find("The meeting is in March.") is not None  # not about a report


def test_more_than_four_are_not_asked_about(clarifier, docs):
    paths = [_file(docs, f"report-{word}.docx") for word in ("red", "blue", "green", "pink", "grey")]
    assert clarifier.find("Delete the report", _delete(paths[0])) is None
    os.remove(paths[-1])
    assert len(clarifier.find("Delete the report", _delete(paths[0])).candidates) == 4


def test_a_plan_that_covers_both_and_a_new_file_make_no_question(clarifier, docs, reports):
    both = _plan(*(_step(ActionType.FILE_DELETE, path) for path in reports))
    assert clarifier.find("Delete the report", both) is None
    new = _plan(_step(ActionType.FILE_WRITE, str(docs / "report-may.docx"), content="x"))
    assert clarifier.find("Write a report", new) is None


def test_identical_copies_are_asked_about_only_when_the_pick_itself_changes(clarifier, docs, tmp_path):
    first = _file(docs, "report.pdf", "same")
    _file(tmp_path / "home" / "Downloads", "report.pdf", "same")
    copy = _plan(_step(ActionType.FILE_COPY, first, destination=str(tmp_path / "out" / "report.pdf")))
    assert clarifier.find("Copy report.pdf to out", copy) is None
    assert clarifier.find("Delete report.pdf", _delete(first)) is not None


def test_where_a_file_goes_says_nothing_about_which_file(clarifier, reports, tmp_path):
    target = tmp_path / "home" / "April"
    move = _plan(_step(ActionType.FILE_MOVE, reports[1], destination=str(target / "report-april.docx")))
    assert clarifier.find("Move the report to the April folder", move) is not None


def test_a_pick_that_does_not_exist_and_a_question_from_the_planner_use_the_files_there_are(clarifier, docs, reports):
    missing = _delete(str(docs / "report.docx"))
    assert len(clarifier.find("Delete the report", missing).candidates) == 2
    asked = _plan(explanation="Which report should I delete?")
    unclear = clarifier.find("Delete the report", asked)
    assert len(unclear.candidates) == 2 and unclear.picked == ""
    said = clarifier.find("Delete the report", _plan(explanation="Please give me the full path to the report."))
    assert said == unclear  # with a full stop as with a question mark


def test_two_open_things_stop_when_the_second_would_be_changed_too(clarifier, docs, reports, tmp_path):
    budget = _file(docs, "budget-north.xlsx")
    _file(docs, "budget-south.xlsx")
    plan = _plan(_step(ActionType.FILE_DELETE, reports[0]), _step(ActionType.FILE_DELETE, budget))
    unclear = clarifier.find("Delete the report and the budget", plan)
    assert isinstance(unclear, TwoUnclear)
    assert "which report" in unclear.sentence and "which budget" in unclear.sentence
    copy = _step(ActionType.FILE_COPY, budget, destination=str(tmp_path / "out" / "budget-north.xlsx"))
    first = clarifier.find(
        "Delete the report and copy the budget", _plan(copy, _step(ActionType.FILE_DELETE, reports[0]))
    )
    assert first.thing == "report"  # the one that is deleted is asked about


def test_a_trigger_is_asked_about_by_its_description():
    stored = [("a1", "log alert", '"log alert" (file modified: a.log)'), ("b2", "note alert", '"note alert" (x)')]
    clarifier = Clarifier(roots=list, triggers=lambda request: stored)
    plan = _plan(Action(action_type=ActionType.TRIGGER_DELETE, target="a1", parameters=TriggerParams(trigger_id="a1")))
    unclear = clarifier.find("Delete the alert trigger", plan)
    assert unclear.spoken(25) == "Which trigger do you mean, log alert or note alert?"
    made = settled_plan(plan, unclear, [unclear.candidates[1]])
    assert [a.parameters.trigger_id for a in made.actions] == ["b2"]


@pytest.mark.parametrize("cap", [15, 25, 60])
def test_the_question_stays_within_the_spoken_cap_whatever_the_names(clarifier, docs, cap):
    paths = [
        _file(docs, f"quarterly sales report for the {w} region final version.docx") for w in ("north", "south", "west")
    ]
    unclear = clarifier.find("Delete the quarterly sales report", _delete(paths[0]))
    said = unclear.spoken(cap)
    assert len(said.split()) <= cap and said.endswith("?") and ear_faults(said) == []
    assert len(nobody_to_ask(unclear).split()) <= 25 and ear_faults(nobody_to_ask(unclear)) == []


# ── the answer ──


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ("the April one", [1]),
        ("April", [1]),
        ("april please", [1]),
        ("delete the April one", [1]),
        ("no, the one from April", [1]),
        ("report-april.docx", [1]),
        ("the second", [1]),
        ("the second one", [1]),
        ("2", [1]),
        ("the first", [0]),
        ("the last one", [1]),
        ("the newest", [1]),
        ("the older one", [0]),
        ("both", [0, 1]),
        ("forget it", DROPPED),
        ("Never mind.", DROPPED),
        ("neither", DROPPED),
        ("yes", None),
        ("the third", None),
        ("the May one", None),
        ("not the April one", None),
        ("delete the April invoice", None),
        ("read the April report", None),
        ("what time is it", None),
        ("the report", None),
        ("the first one from April", None),  # the first is March: they contradict each other
        ("march april", None),
    ],
)
def test_an_answer_is_read_in_code(clarifier, reports, words, expected):
    unclear = clarifier.find("Delete the report", _delete(reports[0]))
    assert read_answer("Delete the report", unclear.candidates, words) == expected


def test_thinking_aloud_is_no_answer():
    assert is_thinking("hold on") and is_thinking("Hmm.") and not is_thinking("stop")


def test_the_pick_takes_the_place_of_the_planners_everywhere_in_the_plan(clarifier, reports, tmp_path):
    out = str(tmp_path / "out" / "report-march.docx")
    plan = _plan(_step(ActionType.FILE_COPY, reports[0], destination=out), _step(ActionType.FILE_DELETE, reports[0]))
    unclear = clarifier.find("Move the report to out", plan)
    made = settled_plan(plan, unclear, [c for c in unclear.candidates if c.value == reports[1]])
    assert made.actions[0].parameters.path == made.actions[1].parameters.path == made.actions[1].target == reports[1]
    assert made.actions[0].parameters.destination == str(tmp_path / "out" / "report-april.docx")
    assert made.explanation == "Using report-april.docx in Documents, as you chose."
    code = Action(
        action_type=ActionType.CODE_EXECUTE,
        target="",
        parameters=CodeExecParams(language="python", code=f"open({reports[0]!r})"),
    )
    with_code = _plan(_step(ActionType.FILE_DELETE, reports[0]), code)
    assert settled_plan(with_code, unclear, [unclear.candidates[1]]) is None  # planned again instead


# ── waiting ──


class _Timer:
    """A sleep the test ends by hand."""

    def __init__(self) -> None:
        self.seconds: list[float] = []
        self.up = asyncio.Event()

    async def __call__(self, seconds: float) -> None:
        self.seconds.append(seconds)
        await self.up.wait()


def test_the_counts_are_whole_numbers_and_a_day(tmp_path):
    counts = QuestionCounts(tmp_path / "state" / "q.json", today=lambda: date(2026, 5, 20))
    counts.add("asked")
    counts.add("answered")
    assert counts.read() == {
        "plans": 0, "asked": 1, "answered": 1, "dropped": 0, "moved_on": 0, "unanswered": 0, "since": "2026-05-20",
    }  # fmt: skip
    (tmp_path / "state" / "q.json").write_text('["broken"]', encoding="utf-8")
    assert counts.read()["asked"] == 0


def test_asking_is_on_by_default_and_a_saved_off_is_kept():
    assert PilotConfig().conversation.ask_when_unsure is True
    assert (
        _merge_config(PilotConfig(), {"conversation": {"ask_when_unsure": False}}).conversation.ask_when_unsure is False
    )
    assert (
        _merge_config(PilotConfig(), {"conversation": {"ask_when_unsure": "no"}}).conversation.ask_when_unsure is True
    )


# ── through the daemon ──


class _Executor:
    def __init__(self) -> None:
        self.ran: list[ActionPlan] = []

    async def execute(self, plan, **kwargs):
        self.ran.append(plan)
        return [ActionResult(action=a, success=True, output=f"text of {a.target}") for a in plan.actions]


class _Verifier:
    async def verify(self, plan, results):
        return VerificationResult(
            passed=True, details=[], failed_actions=[], independently_observed_actions=list(range(len(results)))
        )


class _Planner:
    def __init__(self, plan: ActionPlan) -> None:
        self.answer = plan
        self.requests: list[str] = []

    async def plan(self, user_input, error_context="", screen_context="", stream_callback=None, **kwargs):
        self.requests.append(user_input)
        return self.answer


@pytest.fixture
async def daemon(tmp_path, reports):
    server = _server_ready_for_handle_execute(_Executor())
    server._planner = _Planner(_delete(reports[0]))
    server._verifier = _Verifier()
    server._file_finder = FileFinder(roots=lambda: [tmp_path / "home"])
    server._question_counts_store = QuestionCounts(tmp_path / "state" / "question_counts.json")
    server._speak_voice_response = AsyncMock(return_value=False)
    server.timer = _Timer()
    server._open_question = OpenQuestion(server._question_closed, sleep=server.timer)
    yield server
    server._open_question.stop()


async def _type(server, words: str, ws=None, **params) -> dict:
    return await server._handle_execute({"input": words, **params}, ws or _FakeWs())


def _sent(server, method: str) -> list[dict]:
    return [params for name, params in server.test_broadcasts if name == method]


def _deleted(server) -> list[str]:
    return [a.parameters.path for plan in server._executor.ran for a in plan.actions]


async def test_a_request_that_fits_two_files_asks_once_and_runs_nothing(daemon):
    reply = await _type(daemon, "Delete the report")
    assert reply["status"] == "success" and reply["results"] == []
    assert reply["message"] == "Which report do you mean, report-march.docx or report-april.docx?"
    assert reply["spoken"] == "Which report do you mean, report march or report april?"
    assert _deleted(daemon) == []
    (asked,) = _sent(daemon, "question_asked")
    assert [c["label"] for c in asked["candidates"]] == ["report-march.docx", "report-april.docx"]
    assert asked["seconds_left"] == 300 and asked["request"] == "Delete the report"
    assert "home" not in json.dumps(asked)  # no path goes to the window


async def test_the_names_found_are_not_kept_where_a_model_elsewhere_would_read_them(daemon):
    daemon._memory.record = AsyncMock(return_value=None)
    await _type(daemon, "Delete the report")
    await asyncio.sleep(0)
    kept = daemon._memory.record.await_args.args[1]
    assert kept.explanation == "Which report do you mean?"


@pytest.mark.parametrize("answer", ["the April one", "the second", "report-april.docx", None])
async def test_a_typed_answer_and_a_click_complete_the_plan_without_planning_again(daemon, reports, answer):
    question = (await _type(daemon, "Delete the report"))["question"]
    if answer is None:
        reply = await _type(daemon, "report-april.docx", question_id=question["id"], choice=1)
    else:
        reply = await _type(daemon, answer)
    assert reply["status"] == "success" and _deleted(daemon) == [reports[1]]
    assert daemon._planner.requests == ["Delete the report"]
    assert _sent(daemon, "question_closed") == [{"id": question["id"], "reason": "answered"}]
    counts = daemon._question_counts().read()
    assert (counts["plans"], counts["asked"], counts["answered"]) == (1, 1, 1)


async def test_the_card_after_an_answer_still_needs_its_click(daemon, reports):
    """The answer chooses the file; the approval card comes next, and a "yes" said to it approves nothing."""
    daemon._permission_checker = _FakePermissionChecker(requires_confirmation=True)
    await _type(daemon, "Delete the report")
    said: list[dict] = []

    class _Window(_FakeWs):
        async def send(self, message):
            payload = json.loads(message)
            if payload.get("method") == "confirm_required":
                card = payload["params"]
                assert card["actions"][0]["target"] == reports[1]
                assert "report-april.docx" in card["request"]
                with patch("pilot.system.pty_session.PtySessionManager.interrupt_all"):
                    said.append(await daemon._handle_interject({"input": "yes"}, None))
                assert not daemon._pending_confirms[card["plan_id"]].resolved and _deleted(daemon) == []
                await daemon._handle_confirm({"plan_id": card["plan_id"], "confirmed": False}, self)

    reply = await _type(daemon, "the April one", _Window())
    assert said[0]["status"] == "approval_requires_dialog"
    assert reply["status"] == "cancelled" and _deleted(daemon) == []


async def test_words_that_name_no_candidate_are_a_new_request(daemon):
    await _type(daemon, "Delete the report")
    daemon._planner.answer = _plan(explanation="It is noon.")
    reply = await _type(daemon, "delete the April invoice")
    assert reply["message"] == "It is noon."
    assert daemon._planner.requests == ["Delete the report", "delete the April invoice"]
    assert _sent(daemon, "question_closed")[0]["reason"] == MOVED_ON and _deleted(daemon) == []


async def test_forget_it_ends_it_and_an_old_button_does_nothing(daemon):
    question = (await _type(daemon, "Delete the report"))["question"]
    assert (await _type(daemon, "forget it"))["message"] == "Okay, I've left it. Nothing was done."
    late = await _type(daemon, "report-april.docx", question_id=question["id"], choice=1)
    assert late["message"] == "That question has closed, so nothing was done. Ask again if you still want it."
    assert _deleted(daemon) == [] and len(daemon._planner.requests) == 1


@pytest.mark.parametrize("choice", [7, -1, "1", True, None])
async def test_a_choice_that_is_not_one_of_them_is_refused_and_the_question_waits_on(daemon, choice):
    question = (await _type(daemon, "Delete the report"))["question"]
    assert (await _type(daemon, "x", question_id=question["id"], choice=choice))["status"] == "error"
    assert daemon._open_question.current is not None and _deleted(daemon) == []


async def test_a_pick_that_is_gone_by_then_ends_with_a_sentence(daemon, reports):
    await _type(daemon, "Delete the report")
    os.remove(reports[1])
    reply = await _type(daemon, "the April one")
    assert reply["message"] == "report-april.docx in Documents is not there any more, so nothing was done."
    assert _deleted(daemon) == []


async def test_no_answer_in_time_ends_it_with_nothing_done(daemon):
    question = (await _type(daemon, "Delete the report", source="voice"))["question"]
    await asyncio.sleep(0)
    assert daemon.timer.seconds == [300.0]
    timer = daemon._open_question._timer
    daemon.timer.up.set()
    await timer
    sentence = "I got no answer about which report you meant, so nothing was done."
    assert _sent(daemon, "question_closed") == [{"id": question["id"], "reason": UNANSWERED, "message": sentence}]
    assert daemon._speak_voice_response.await_args.args[0] == sentence  # asked aloud, so ended aloud
    assert daemon._open_question.current is None and _deleted(daemon) == []


async def test_a_window_that_opens_meanwhile_is_shown_the_question(daemon):
    question = (await _type(daemon, "Delete the report"))["question"]
    daemon.test_broadcasts.clear()
    daemon._on_window_connected()
    for _ in range(3):
        await asyncio.sleep(0)
    assert [q["id"] for q in _sent(daemon, "question_asked")] == [question["id"]]
    assert (await _type(daemon, "the first"))["status"] == "success"


async def test_switched_off_the_planners_plan_goes_on_as_before(daemon, reports):
    daemon.config.conversation.ask_when_unsure = False
    await _type(daemon, "Delete the report")
    assert _deleted(daemon) == [reports[0]] and _sent(daemon, "question_asked") == []


async def test_the_conversation_before_it_settles_it(daemon, reports):
    context = HandoverContext(lines=(("person", "The March report is out of date."),))
    await _type(daemon, "Delete the report", _conversation_context=context)
    assert _deleted(daemon) == [reports[0]] and _sent(daemon, "question_asked") == []


async def test_a_read_shows_every_candidate_without_asking(daemon, reports):
    daemon._planner.answer = _plan(_step(ActionType.FILE_READ, reports[0]))
    reply = await _type(daemon, "Show me the report")
    assert _deleted(daemon) == list(reports) and _sent(daemon, "question_asked") == []
    assert "report-march.docx in Documents:" in reply["message"]
    assert "report-april.docx in Documents:" in reply["message"]
    assert reply["spoken"] == "Two files fit that, so I put all of them on the screen."
    assert ear_faults(reply["spoken"]) == []


async def test_a_plan_that_cannot_take_the_pick_is_made_again_with_the_full_path(daemon, reports):
    daemon._planner.answer = _plan(explanation="Which report should I delete?")
    await _type(daemon, "Delete the report")
    daemon._planner.answer = _delete(reports[1])
    await _type(daemon, "the April one")
    assert reports[1] in daemon._planner.requests[1] and daemon._planner.requests[1].startswith("Delete the report")
    assert _deleted(daemon) == [reports[1]]
    assert daemon._question_counts().read()["asked"] == 1  # one question per request


async def test_a_request_from_another_program_ends_with_what_was_unclear(daemon):
    reply = await _type(daemon, "Delete the report", source="mcp")
    assert reply["message"] == (
        'Two files fit "report" and it does not say which one is meant, so nothing was changed.'
    )
    assert _deleted(daemon) == [] and daemon._open_question.current is None


async def test_a_client_cannot_hand_in_a_choice_of_its_own(daemon, reports):
    await _type(daemon, "Delete the report", _question_choice={"picked": [reports[1]]})
    assert not isinstance({"picked": []}, Choice) and _deleted(daemon) == []


# ── by voice ──


@pytest.fixture
def spoken(daemon):
    daemon._voice_listener = None
    daemon._spawn_interaction_speech = MagicMock()
    return daemon


def _said(server) -> list[str]:
    return [call.args[0] for call in server._speak_voice_response.await_args_list]


async def _ask_aloud(server) -> None:
    await server._run_spoken_request("Delete the report", "Delete the report", server._voice_turns.begin({}))
    assert _said(server) == ["Which report do you mean, report march or report april?"]


async def test_a_spoken_answer_picks_and_the_result_is_said(spoken, reports):
    await _ask_aloud(spoken)
    await spoken._voice_command_dispatch("The April one.")
    assert _deleted(spoken) == [reports[1]]
    assert len(_said(spoken)) == 2 and "\\" not in _said(spoken)[1]


async def test_a_question_asked_aloud_may_be_answered_by_a_click_with_the_spoken_authority(spoken, reports):
    await _ask_aloud(spoken)
    seen = []
    scope = spoken._request_scope
    spoken._request_scope = lambda params, name: seen.append(name) or scope(params, name)
    question = spoken._open_question.current
    await _type(spoken, "report-april.docx", question_id=question.id, choice=1)
    assert _deleted(spoken) == [reports[1]] and set(seen) == {"voice"}


@pytest.mark.parametrize("words", ["Forget it.", "No.", "Stop."])
async def test_dropping_it_aloud_is_confirmed_aloud(spoken, words):
    await _ask_aloud(spoken)
    await spoken._voice_command_dispatch(words)
    assert _said(spoken)[-1] == "Okay, I've left it. Nothing was done."
    assert _deleted(spoken) == [] and spoken._open_question.current is None


async def test_a_doubtful_turn_and_thinking_aloud_leave_it_waiting(spoken):
    from pilot.system.voice import voice_turn_addressed

    await _ask_aloud(spoken)
    spoken._control_reply = AsyncMock(return_value="Handled elsewhere.")
    token = voice_turn_addressed.set("doubtful_follow_up")
    try:
        await spoken._voice_command_dispatch("the April one")
    finally:
        voice_turn_addressed.reset(token)
    assert spoken._open_question.current is not None and _deleted(spoken) == []
    await spoken._voice_command_dispatch("Hold on.")
    assert spoken._open_question.current is not None


async def test_an_answer_while_another_task_runs_is_kept_for_later(spoken):
    await _ask_aloud(spoken)
    spoken._interactive_request_active = True
    await spoken._voice_command_dispatch("the April one")
    spoken._interactive_request_active = False
    assert _said(spoken)[-1] == "I'm still on another task. Tell me which one when it's done."
    assert spoken._open_question.current is not None and _deleted(spoken) == []


# ── with nobody present ──


async def test_a_background_job_ends_with_the_notice_and_runs_nothing(daemon, reports):
    from pilot.agents.autonomous import AutonomousExecutor
    from pilot.agents.decomposer import TaskDecomposition

    executor = SimpleNamespace(execute=AsyncMock())
    jobs = AutonomousExecutor(
        planner=SimpleNamespace(plan=AsyncMock(return_value=_delete(reports[0]))),
        executor=executor,
        verifier=MagicMock(),
        decomposer=SimpleNamespace(decompose=AsyncMock(return_value=TaskDecomposition(goal="x"))),
    )
    jobs.set_unclear(daemon._job_is_unclear)
    spoken = AsyncMock()
    jobs.set_speech(spoken)
    job = await jobs.submit("Delete the report", source="scheduled")
    await jobs._active_tasks[job.job_id]
    notice = 'Two files fit "report" and it does not say which one is meant, so nothing was changed.'
    assert job.result_summary == notice and job.status.value == "failed"
    assert spoken.await_args.args[0] == f"Task failed. {notice}" and len(spoken.await_args.args[0].split()) <= 25
    executor.execute.assert_not_awaited()
    assert daemon._open_question.current is None and _sent(daemon, "question_asked") == []


def test_a_read_of_every_candidate_keeps_the_steps_own_settings(clarifier, reports):
    plan = _plan(_step(ActionType.FILE_READ, reports[0], tail_lines=5))
    made = read_all(plan, clarifier.find("Show the last 5 lines of the report", plan))
    assert [a.parameters.path for a in made.actions] == list(reports)
    assert {a.parameters.tail_lines for a in made.actions} == {5}
