"""A shortcut (a plan or an answer made in code, without the planner's model) answers a request only when it covers
all of it (pilot.agents.whole_request). With a second job or a second thing in it, the planner gets the request whole."""

from __future__ import annotations

import pytest

from pilot.agents.planner import Planner
from pilot.agents.trigger_requests import asked, described
from pilot.agents.whole_request import asks_for_more, first_job, later_verbs, only_reports
from pilot.conversation.handover import HandoverIntent
from tests.test_command_guide import server  # noqa: F401 - a fixture

SECOND_JOBS = [
    " and then delete C:\\work\\old.txt",
    " and write a summary of it to C:\\work\\out.txt",
    ", then open notepad",
    ". Email it to Priya",
    " and save the answer to /home/sam/out.txt",
]

# Every match of Planner._try_fast_path, one request each.
FAST = [
    "Read C:\\work\\essay.txt",
    "show the contents of /home/sam/essay.txt",
    "Run this:\n```python\nprint('a, then write b')\n```",
    "Navigate to https://example.com, click the link called More, then report the page title and first paragraph",
    "Show me a live map of the current world situation",
    "click on Launch",
    "show system info",
    "check my computer health and report the cpu, memory and disk",
    "check the system logs for anomalies",
    "open https://example.com",
    "take a screenshot",
    "what's my cpu usage",
    "open spotify",
]


@pytest.mark.parametrize("request_text", FAST)
def test_a_fast_plan_answers_its_whole_request_and_no_longer_one(request_text):
    assert Planner._try_fast_path(request_text) is not None
    for more in SECOND_JOBS:
        assert Planner._try_fast_path(request_text + more) is None, more


@pytest.mark.parametrize(
    "request_text",
    [
        "Read C:\\work\\a.txt and C:\\work\\b.txt",
        "Read C:\\work\\a.txt, C:\\work\\b.txt",
        "Read C:\\work\\a.txt and tell me how many lines it has",
        "Open C:\\work\\a.txt in Notepad",
        "Read C:\\work\\a.txt. Translate it to French.",
        "check the log C:\\work\\app.log for anomalies",  # that file, not the system's own logs
        "delete the system information",
        "open notepad type hello",
        "Navigate to https://example.com, click the link called More, then report the title and paragraph and buy it "
        "and download the file",
    ],
)
def test_a_second_thing_goes_to_the_model_too(request_text):
    assert Planner._try_fast_path(request_text) is None


@pytest.mark.parametrize(
    "rest",
    [
        "",
        " and tell me what it says",
        " and show me the contents, please.",
        " and report the exact error without creating or modifying anything.",
        " but don't change anything",
        ". Do not modify the file.",
        " then read it back to me",
    ],
)
def test_showing_what_was_read_is_nothing_more(rest):
    assert only_reports(rest)
    assert Planner._try_fast_path(f"Read C:\\work\\a.txt{rest}").actions[0].parameters.path == "C:\\work\\a.txt"


def test_what_stands_in_quotes_or_a_path_is_no_second_job():
    assert not asks_for_more("Write 'wash up, then call mum' to notes.txt")
    assert not asks_for_more("Read C:\\and then\\run.txt")
    assert not asks_for_more("open notepad and do not delete anything")
    assert not asks_for_more("during focus, tell me if I open YouTube")
    assert not asks_for_more("search for rock and roll")
    assert later_verbs("open notepad, type hello and then save it") == ["type", "save"]
    assert first_job("Read C:\\a.txt and write it to C:\\b.txt") == ("Read C:\\a.txt", " and write it to C:\\b.txt")


def test_a_trigger_request_with_another_job_is_not_planned_as_the_trigger_alone():
    assert asked("Pause the trigger that watches notes.txt") == ("pause", "the trigger that watches notes.txt")
    for more in SECOND_JOBS:
        assert asked(f"Pause the trigger that watches notes.txt{more}") is None
        assert described(f"What does the trigger that watches notes.txt do{more}") is None


@pytest.mark.parametrize("more", SECOND_JOBS)
@pytest.mark.parametrize(
    "request_text",
    [
        "what did you do today",
        "where is my budget spreadsheet",
        "what's 15% of 80",
        "forget my activity from the last hour",
        "log a workout",
        "stop watching Chrome",
        "save that as my signature",
        "call yourself Nova",
        "I finished the podcast goal",
    ],
)
async def test_an_answer_in_code_leaves_a_longer_request_to_the_planner(server, request_text, more):  # noqa: F811
    assert await server._control_reply(request_text + more) is None
    assert await server._control_reply(request_text) is not None


@pytest.mark.parametrize(
    "request_text",
    [
        "remind me in 20 minutes to stretch and then call mum",
        "note that the plumber comes Tuesday and to buy milk, then close the valve",
        "when I say start work, open VS Code and then play music",
        "add call the bank and send the form to my list",
    ],
)
async def test_words_that_are_kept_as_said_are_no_second_job(server, request_text):  # noqa: F811
    assert await server._control_reply(request_text) is not None


@pytest.mark.parametrize("more", SECOND_JOBS)
def test_the_quick_road_takes_no_part_of_a_longer_request(more):
    from pilot.conversation.layer import ConversationLayer, TurnResult

    def quick(words: str):
        layer = ConversationLayer.__new__(ConversationLayer)
        layer._search_url = lambda: ""
        layer._people = dict
        layer._screen_text_ok = lambda: False
        layer._saw_screen_text = False
        result = TurnResult(done=False, source="typed")
        result._before = []
        intent = HandoverIntent(request=words, words=words, verb="search", object=words[7:], source="router")
        return layer._hand_over(result, intent).quick

    assert quick("search the best laptops") is not None
    assert quick(f"search the best laptops{more}") is None


@pytest.mark.parametrize(
    ("request_text", "undone"),
    [
        ("Read C:\\w\\a.txt and write a summary of it to C:\\w\\b.txt", "write a summary of it to b.txt"),
        ("Read /w/a.txt, then delete it.", "delete it"),
        ("Read /w/a.txt and email it to Priya", "email it to Priya"),
        ("Read /w/a.txt and tell me what it says", ""),
        ("Read /w/a.txt and make me a short summary", ""),
        ("Read /w/a.txt and write a short summary", ""),  # the answer itself
        ("Read /w/a.txt", ""),
    ],
)
def test_the_part_a_plan_of_reads_leaves_out_is_known(request_text, undone):
    from pilot.actions import Action, ActionType, FileParams
    from pilot.agents.request_match import not_planned

    read = Action(action_type=ActionType.FILE_READ, target="a", parameters=FileParams(path="/w/a.txt"))
    write = Action(action_type=ActionType.FILE_WRITE, target="b", parameters=FileParams(path="/w/b.txt", content="x"))
    assert not_planned(request_text, [read]) == undone
    assert not_planned(request_text, [read, write]) == ""


async def test_the_reply_says_that_only_the_first_part_was_done(tmp_path):
    from pilot.actions import Action, ActionPlan, ActionType, FileParams
    from tests.test_clarify import _Executor, _Verifier
    from tests.test_execute_tracked import _FakeWs, _server_ready_for_handle_execute

    read = Action(action_type=ActionType.FILE_READ, target="a.txt", parameters=FileParams(path=str(tmp_path / "a.txt")))
    daemon = _server_ready_for_handle_execute(_Executor(), ActionPlan(actions=[read], explanation="Read it first."))
    daemon._verifier = _Verifier()
    words = f"Read {tmp_path / 'a.txt'} and write a summary of it to {tmp_path / 'b.txt'}"
    reply = await daemon._handle_execute({"input": words}, _FakeWs())
    assert reply["status"] == "partial_failure"
    assert reply["message"].startswith('I did only the first part. Not done: "write a summary of it to b.txt".')
    assert "text of a.txt" in reply["message"] and reply["spoken"].startswith("I did only the first part; the rest is")
