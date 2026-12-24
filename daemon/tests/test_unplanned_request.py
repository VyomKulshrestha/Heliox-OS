"""A request the planner made no plan for (pilot.agents.unplanned): Heliox looks for what it names itself, in code.

The planner is a fake that answers with a question, with a sentence that ends in a full stop, or with nothing; the
files are in a scratch folder. No model, no real folder.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from pilot.actions import ActionPlan, ActionType
from pilot.agents.clarify import READ, Clarifier, Unclear
from pilot.agents.unplanned import NotFound, Settled
from pilot.conversation.planner_context import HandoverContext
from pilot.reply_rules import ear_faults
from tests.test_clarify import (
    NOW,
    _delete,
    _deleted,
    _file,
    _plan,
    _Planner,
    _sent,
    _step,
    _type,
    daemon,  # noqa: F401 - fixtures
    docs,  # noqa: F401
    reports,  # noqa: F401
)

FULL_STOP = "I can't tell which report you mean. Please give me the full path and I'll do it."
QUESTION = "Which report do you mean?"
REPLIES = [FULL_STOP, QUESTION, ""]
CHANGES = ["Delete the report", "Move the report to the Archive folder", "Copy the report to the Archive folder"]


@pytest.fixture
def look(tmp_path):
    clarifier = Clarifier(roots=lambda: [tmp_path / "home" / "Documents"], now=lambda: NOW)

    def find(request: str, reply: str = FULL_STOP, **more):
        return clarifier.find(request, _plan(explanation=reply), **more)

    return find


# ── what the words name ──


@pytest.mark.parametrize("reply", REPLIES)
@pytest.mark.parametrize("request_text", CHANGES)
def test_two_that_fit_make_the_question_however_the_planner_answered(look, reports, request_text, reply):  # noqa: F811
    unclear = look(request_text, reply)
    assert isinstance(unclear, Unclear) and not unclear.reads_all
    assert unclear.shown == "Which report do you mean, report-april.docx or report-march.docx?"


@pytest.mark.parametrize("reply", REPLIES)
@pytest.mark.parametrize("request_text", ["Show me the report", "Open the report and show me what it says"])
def test_a_plain_read_shows_all_and_a_read_for_something_else_asks(look, reports, request_text, reply):  # noqa: F811
    assert look(request_text, reply).reads_all
    more = look("Read the report and write a summary of it to summary.txt", reply)
    assert isinstance(more, Unclear) and more.use == READ and not more.reads_all


@pytest.mark.parametrize("reply", REPLIES)
@pytest.mark.parametrize("request_text", [*CHANGES, "Show me the report"])
def test_one_that_fits_is_the_one_meant(look, docs, request_text, reply):  # noqa: F811
    path = _file(docs, "report-april.docx")
    _file(docs, "budget.xlsx")
    found = look(request_text, reply)
    assert isinstance(found, Settled) and found.candidate.value == path and found.whole
    assert found.planner_input(request_text) == f'{request_text}\nThey mean exactly this one: "{path}"'


def test_the_folder_the_request_gives_is_the_only_one_looked_through(look, docs, reports, tmp_path):  # noqa: F811
    elsewhere = tmp_path / "elsewhere"
    path = _file(elsewhere, "report-june.docx")
    assert look(f"Delete the report in {elsewhere}").candidate.value == path
    _file(docs.parent / "Downloads", "report-july.docx")
    clarifier = Clarifier(roots=lambda: [docs, docs.parent / "Downloads"], now=lambda: NOW)
    unclear = clarifier.find("Delete the report in my Documents folder", _plan(explanation=FULL_STOP))
    assert {c.label for c in unclear.candidates} == {"report-april.docx", "report-march.docx"}
    home = Clarifier(roots=lambda: [docs.parent], now=lambda: NOW)  # Documents one level down
    assert len(home.find("Delete the report in my Documents folder", _plan(explanation=FULL_STOP)).candidates) == 2


def test_the_folder_just_talked_about_is_looked_through_too(look, docs, tmp_path):  # noqa: F811
    work = tmp_path / "work"
    path = _file(work, "report-june.docx")
    docs.mkdir(parents=True)
    assert isinstance(look("Delete the report"), NotFound)
    assert look("Delete the report", near=(f"List the files in {work}",)).candidate.value == path
    assert look("Delete the report", near=(f'Wrote "{path}" for you.',)).candidate.value == path
    for month in ("may", "june", "july", "august", "may-2"):
        _file(docs, f"report-{month}.txt")
    second = _file(work, "report-july.docx")
    near = look("Delete the report", near=(f"List the files in {work}",))
    assert {c.value for c in near.candidates} == {path, second}  # more than four in all: the nearest folder's


@pytest.mark.parametrize("cut", ["034…", "034...", "034"])
def test_a_path_cut_short_in_the_conversation_opens_no_folder_above_it(look, reports, tmp_path, cut):  # noqa: F811
    """A line of the conversation is kept up to a length: "…\\work\\034…" is not a reason to look through all of work."""
    for number in range(4):
        _file(tmp_path / "work" / "other", f"report-{number}.txt")
    unclear = look("Delete the report", near=(f"Wrote a note to {tmp_path / 'work' / cut}",))
    assert {c.value for c in unclear.candidates} == set(reports)
    gone = look("Delete the report", near=(f"I deleted {tmp_path / 'work' / 'other' / 'old.txt'}.",))
    assert {Path(c.value).parent.name for c in gone.candidates} == {"other"}  # a file that is gone names its folder


def test_the_conversation_or_a_month_points_at_one(look, reports):  # noqa: F811
    assert look("Delete the report", settled_by=("The March report is out of date.",)).candidate.value == reports[0]


def test_none_and_too_many_get_one_sentence_that_says_what_and_where(look, docs):  # noqa: F811
    docs.mkdir(parents=True)
    none = look("Delete the report")
    assert none.sentence == (
        'I found no file with "report" in its name in your Documents folder, so nothing was deleted. '
        "Which folder is it in?"
    )
    for number in range(5):
        _file(docs, f"report-{number}.txt")
    many = look("Move the report to the Archive folder")
    assert many.sentence == (
        'More than four files fit "report" in your Documents folder, so nothing was moved. Tell me more of its name.'
    )
    for said in (none, many):
        assert ear_faults(said.spoken) == [] and len(said.spoken.split()) <= 25


def test_a_protected_folder_and_helioxs_own_are_not_opened(tmp_path, docs, monkeypatch):  # noqa: F811
    """The look obeys the folders the person protected and those no step may read, and opens no file."""
    import builtins

    from pilot.security import validator

    private = docs / "Private"
    _file(private, "report-secret.txt")
    _file(docs / "own", "report-token.txt")
    monkeypatch.setattr(validator, "heliox_private_dirs", lambda: (docs / "own",))
    opened: list[str] = []
    real_scan, real_open = os.scandir, builtins.open
    monkeypatch.setattr(os, "scandir", lambda folder: opened.append(Path(folder).name) or real_scan(folder))
    protected = [str(private)]
    finder = Clarifier(roots=lambda: [docs], now=lambda: NOW, protected=lambda: protected)

    def look(request: str, **more):
        return finder.find(request, _plan(explanation=FULL_STOP), **more)

    none = look("Delete the report", near=(f"I looked at {private}{os.sep}report-secret.txt.",))
    assert none.sentence == (
        'I found no file with "report" in its name in your Documents folder, so nothing was deleted. '
        "Which folder is it in? I don't look in protected folders."
    )
    assert opened == ["Documents"] and "secret" not in none.sentence + none.kept
    named = look(f"Read the report in {private}")
    assert named.sentence == "I don't look in your Private folder, because it is protected, so nothing was opened."
    assert opened == ["Documents"]
    report = _file(docs, "report-april.docx")

    def no_file(path, *args, **kwargs):
        assert "report" not in str(path), "a file was opened"
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", no_file)
    assert look("Delete the report").candidate.value == report
    protected.clear()  # taken off the list: found again
    assert len(look("Delete the report").candidates) == 2


def test_a_near_match_is_named_and_never_taken(look, docs):  # noqa: F811
    _file(docs, "report-april.docx")
    near = look("Delete the quarterly report")
    assert near.sentence == (
        'I found no file for "quarterly report"; the closest is report-april.docx in Documents. Nothing was deleted. '
        "Say its name if you mean that one."
    )
    assert "april" not in near.kept


@pytest.mark.parametrize(
    ("request_text", "reply"),
    [
        ("What does the report have to do with me", "Nothing, as far as I know."),
        ("Show me the capital of France", "Paris is the capital of France."),
        ("Delete it", FULL_STOP),
        ("Delete the newest report", FULL_STOP),
        ("Delete the report and the budget", FULL_STOP),
        ("Delete the reminder", "I can't tell which reminder you mean."),
        ("Delete the trigger that watches report-april.docx", "No trigger matches that, so nothing was deleted."),
        ("How are you?", "Fine."),
        ("Lösche den Bericht", "Welchen Bericht meinst du?"),
    ],
)
def test_the_planners_words_stay_when_the_request_names_no_file_this_way(look, docs, reports, request_text, reply):  # noqa: F811
    _file(docs, "capital.txt")
    _file(docs, "budget-may.txt")
    _file(docs, "reminder.txt")
    assert look(request_text, reply) is None


def test_one_found_before_time_ran_out_is_named_and_not_changed(docs):  # noqa: F811
    _file(docs, "report-april.docx")
    (docs / "more" / "deeper").mkdir(parents=True)
    ticks = iter([0.0, 0.5, *[2.0] * 50])  # the first folder is read, then the second is over
    clarifier = Clarifier(roots=lambda: [docs], now=lambda: NOW, clock=lambda: next(ticks))
    said = clarifier.find("Move the report to the Archive folder", _plan(explanation=FULL_STOP))
    assert said.sentence.startswith("I found report-april.docx in Documents, but ran out of time")
    ticks = iter([0.0, 0.5, *[2.0] * 50])
    assert isinstance(clarifier.find("Read the report", _plan(explanation=FULL_STOP)), Settled)


# ── through the daemon ──


class _NoPlanFirst(_Planner):
    """Answers the first request without a plan, and a request that gives the full path with the plan."""

    def __init__(self, reply: str, *, failed: bool = False) -> None:
        empty = ActionPlan(actions=[], explanation=reply)
        super().__init__(ActionPlan(error="Auto-healing failed. Last error: EMPTY RESPONSE: x") if failed else empty)

    async def plan(self, user_input, *args, **kwargs):
        first = await super().plan(user_input, *args, **kwargs)
        path = user_input.rpartition('exactly this one: "')[2].rstrip('"') if "exactly this one" in user_input else ""
        return _delete(path) if path else first


@pytest.mark.parametrize("answer", ["the April one", "the first", None])
@pytest.mark.parametrize("reply", [*REPLIES, None])
async def test_the_question_its_answer_and_one_step(daemon, reports, reply, answer):  # noqa: F811
    daemon._planner = _NoPlanFirst(reply or "", failed=reply is None)
    asked = await _type(daemon, "Delete the report")
    assert asked["message"] == "Which report do you mean, report-april.docx or report-march.docx?"
    assert [c["label"] for c in asked["question"]["candidates"]] == ["report-april.docx", "report-march.docx"]
    assert _deleted(daemon) == []
    more = {"question_id": asked["question"]["id"], "choice": 0} if answer is None else {}
    await _type(daemon, answer or "report-april.docx", **more)
    assert _deleted(daemon) == [reports[1]] and len(_sent(daemon, "question_asked")) == 1


async def test_forget_it_and_something_else_end_it(daemon):  # noqa: F811
    daemon._planner = _NoPlanFirst(FULL_STOP)
    await _type(daemon, "Delete the report")
    assert (await _type(daemon, "never mind"))["message"] == "Okay, I've left it. Nothing was done."
    await _type(daemon, "Delete the report")
    daemon._planner.answer = _plan(explanation="It is noon.")
    assert (await _type(daemon, "What time is it?"))["message"] == "It is noon."
    assert daemon._open_question.current is None and _deleted(daemon) == []


async def test_a_read_nothing_was_planned_for_shows_every_match(daemon, reports):  # noqa: F811
    daemon._planner = _NoPlanFirst(FULL_STOP)
    shown = await _type(daemon, "Show me the report")
    assert set(_deleted(daemon)) == set(reports) and _sent(daemon, "question_asked") == []
    assert "report-april.docx in Documents:" in shown["message"]
    assert shown["spoken"] == "Two files fit that, so I put all of them on the screen."
    assert len(daemon._planner.requests) == 1


async def test_the_one_match_is_planned_without_a_question(daemon, reports):  # noqa: F811
    os.remove(reports[0])
    daemon._planner = _NoPlanFirst(FULL_STOP)
    reply = await _type(daemon, "Delete the report")
    assert reply["status"] == "success" and _deleted(daemon) == [reports[1]]
    assert _sent(daemon, "question_asked") == [] and len(daemon._planner.requests) == 2


async def test_the_one_match_of_a_read_is_read(daemon, reports):  # noqa: F811
    os.remove(reports[0])
    text = _file(Path(reports[1]).parent, "letter.txt")
    daemon._planner = _NoPlanFirst(FULL_STOP)
    await _type(daemon, "Read the letter")
    await _type(daemon, "Read the report")
    kinds = [(a.action_type, a.parameters.path) for plan in daemon._executor.ran for a in plan.actions]
    assert kinds == [(ActionType.FILE_READ, text), (ActionType.FILE_PARSE, reports[1])]


async def test_nothing_found_is_said_and_nothing_runs(daemon):  # noqa: F811
    daemon._planner = _NoPlanFirst("I can't tell which contract file you mean.")
    reply = await _type(daemon, "Delete the contract")
    assert reply["message"].startswith('I found no file with "contract" in its name in ')
    assert reply["message"].endswith("so nothing was deleted. Which folder is it in?")
    assert _deleted(daemon) == [] and reply["results"] == []


async def test_an_empty_reply_that_names_no_file_is_planned_again(daemon):  # noqa: F811
    daemon._planner = _NoPlanFirst("", failed=True)
    reply = await _type(daemon, "Make me happy")
    assert reply["status"] == "error" and len(daemon._planner.requests) == 3


async def test_the_folder_of_the_conversation_is_used(daemon, tmp_path):  # noqa: F811
    path = _file(tmp_path / "work", "contract.txt")
    daemon._planner = _NoPlanFirst(FULL_STOP)
    context = HandoverContext(lines=(("person", f"What is in {tmp_path / 'work'}?"),))
    await _type(daemon, "Delete the contract", _conversation_context=context)
    assert _deleted(daemon) == [path]


async def test_another_program_is_told_what_was_unclear(daemon):  # noqa: F811
    daemon._planner = _NoPlanFirst(FULL_STOP)
    reply = await _type(daemon, "Delete the report", source="mcp")
    assert reply["status"] == "cancelled" and _deleted(daemon) == []
    assert reply["message"].startswith('Two files fit "report"')


def test_a_step_that_was_planned_is_checked_as_before(look, reports, docs):  # noqa: F811
    clarifier = Clarifier(roots=lambda: [docs], now=lambda: NOW)
    assert clarifier.find("Show me the report", _plan(_step(ActionType.FILE_READ, reports[0]))).picked == reports[0]
