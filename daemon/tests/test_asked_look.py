"""A request about the window in front, from the words to the reply, typed and said, before the person has chosen which
apps Heliox may read, after "None for now", and with a choice that allows it: one look for a request that needs it, none
for any other, and what the planner's model is told in each case. Made-up windows, planners and models."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pilot.agents import screen_vision
from pilot.agents.planner import Planner
from pilot.agents.screen_vision import NOT_LOOKED, ScreenVisionAgent, asks_which_app, points_at_front
from pilot.config import PilotConfig
from pilot.live import focused_text_policy as policy
from pilot.models.cloud import CACHE_PREFIX
from pilot.system import app_names, screen_guard
from pilot.system.companion_speech import SpeechChannel, SpeechOutcome
from pilot.system.screen_pace import ScreenPace, Signs
from tests.test_conversation_code_answers_private import say, server_with
from tests.test_execute_tracked import _FakeWs, _server_ready_for_handle_execute

APP, TITLE = "winword", "Offer letter - Jordan"
UNCHOSEN = ["", "none"]


class Window:
    """The window in front, and how often anything asked about it."""

    def __init__(self) -> None:
        self.front, self.looks = (APP, TITLE), 0

    def __call__(self) -> tuple[str, str]:
        self.looks += 1
        return self.front


@pytest.fixture
def window(monkeypatch):
    found = Window()
    monkeypatch.setattr(screen_vision, "_get_active_window", found)
    monkeypatch.setattr(app_names, "app_label", lambda process: {"winword": "Word"}.get(process, process))
    return found


def sees(server, mode: str) -> ScreenVisionAgent:
    """Screen awareness as the daemon starts it, with this choice of apps; its loop does not run by itself here."""
    server.config.live.app_mode = mode
    policy.set_excluded_apps(server._app_access)
    agent = ScreenVisionAgent(pace=ScreenPace(Signs(), access=server._app_access))
    agent._running = True
    agent._capture_screenshot_hash = AsyncMock(return_value="picture")
    server._screen_vision = agent
    server._ensure_plan_parts = AsyncMock()
    return agent


@pytest.fixture
def daemon(window):
    """The daemon with the real planner over a model that records what it is sent and plans nothing."""
    server = _server_ready_for_handle_execute(MagicMock())
    server._verifier = MagicMock()
    server.sent = []

    async def generate(messages, *_args, **_kwargs):
        server.sent.append(messages)
        return '{"explanation": "All right.", "actions": []}'

    memory = MagicMock(get_context=AsyncMock(return_value=""), get_history=AsyncMock(return_value=[]))
    server._planner = Planner(SimpleNamespace(generate=generate), memory)
    server._speak_voice_response = AsyncMock(return_value=False)
    server._speech_coordinator.speak = AsyncMock(  # what the conversation says on the way: no system voice in a test
        side_effect=lambda text, channel, *_a, **_k: SpeechOutcome("spoken", SpeechChannel(str(channel)), "")
    )
    server._voice_listener = None
    server._spawn_interaction_speech = MagicMock()
    return server


async def ask(server, words: str, how: str) -> dict:
    if how == "voice":
        return await server._run_spoken_request(words, words, server._voice_turns.begin({}))
    return await server._handle_execute({"input": words, **({} if how == "typed" else {"source": how})}, _FakeWs())


def per_request(messages) -> str:
    return "\n".join(m["content"] for m in messages if not m.get(CACHE_PREFIX))


# ── which words ──


@pytest.mark.parametrize(
    ("words", "app_name", "front"),
    [
        ("what app am I in?", True, True),
        ("Which app am I using right now?", True, True),
        ("hey Heliox, what program is this", True, True),
        ("What's the current app?", True, True),
        ("which application is in front of me", True, True),
        ("what app am I in and close it", False, True),
        ("what page am I on", False, True),
        ("what am I looking at?", False, True),
        ("what app should I use for notes", False, False),
        ("which app is using the most memory", False, False),
        ("which app is this month's most expensive", False, False),
        ("what time is it", False, False),
        ("what is the active directory", False, False),
    ],
)
def test_which_words_ask_for_the_app_and_which_mean_the_window(words, app_name, front):
    assert asks_which_app(words) is app_name
    assert points_at_front(words) is front


# ── the planner road ──


@pytest.mark.parametrize("how", ["typed", "voice"])
@pytest.mark.parametrize("mode", UNCHOSEN)
async def test_close_this_window_is_planned_with_one_look_and_the_next_request_with_none(daemon, window, mode, how):
    sees(daemon, mode)
    await ask(daemon, "close this window", how)
    assert window.looks == 1
    assert f'Currently viewing: {APP} — "{TITLE}"' in per_request(daemon.sent[-1])
    await ask(daemon, "Write a limerick about rain into my notes folder", how)
    assert window.looks == 1 and len(daemon.sent) > 1
    assert APP not in per_request(daemon.sent[-1]) and TITLE not in per_request(daemon.sent[-1])


async def test_a_request_of_two_jobs_goes_whole_to_the_planner_with_the_window_it_means(daemon, window):
    sees(daemon, "")
    words = "Close this window and then write down what I closed in log.txt"
    await ask(daemon, words, "typed")
    assert words in per_request(daemon.sent[0]) and TITLE in per_request(daemon.sent[0]) and window.looks == 1


async def test_what_the_planner_is_told_in_each_state_and_its_fixed_part_never_changes(daemon, window):
    fixed = set()
    for mode, words, told in [
        ("", "Run backup.cmd tomorrow at 9", False),
        ("none", "Run backup.cmd tomorrow at 9", False),
        ("except", "Run backup.cmd tomorrow at 9", True),
        ("", "Close this window", True),
        ("none", "Close this window", True),
    ]:
        agent = sees(daemon, mode)
        if mode == "except":
            await agent.observe_now()  # what its loop does by itself once a choice allows it
        await ask(daemon, words, "typed")
        said = per_request(daemon.sent[-1])
        assert said.count("Now on this computer: ") == 1, (mode, words)
        assert (APP in said, TITLE in said) == (told, told), (mode, words)
        kept = [m["content"] for m in daemon.sent[-1] if m.get(CACHE_PREFIX)]
        assert len(kept) == 1 and "Now on this computer: " not in kept[0] and APP not in kept[0]
        fixed.add(kept[0])
    assert len(fixed) == 1


# ── "what app am I in?" ──


@pytest.mark.parametrize("how", ["typed", "voice"])
@pytest.mark.parametrize("mode", [*UNCHOSEN, "except"])
async def test_what_app_am_i_in_is_answered_in_code_from_one_look(daemon, window, mode, how):
    sees(daemon, mode)
    if how == "voice":
        await daemon._voice_command_dispatch("what app am I in?")
        said = daemon._speak_voice_response.await_args.args[0]
    else:
        said = (await ask(daemon, "what app am I in?", how))["message"]
    assert said == "You're in Word."
    assert window.looks == 1 and daemon.sent == []  # no model was asked
    window.front = ("KeePassXC", "Jordan's vault")
    assert (await ask(daemon, "what app am I in?", "typed"))["message"] == "You're in KeePassXC."


async def test_a_look_that_is_refused_is_said_plainly_and_tried_once(daemon, monkeypatch):
    """Under this test run the real look is refused by the screen guard, and counted."""
    sees(daemon, "")
    tried = []

    def refused():
        tried.append(1)
        raise screen_guard.ScreenReadRefused("refused")

    monkeypatch.setattr(screen_vision, "_get_active_window", refused)
    assert (await ask(daemon, "what app am I in?", "typed"))["message"] == NOT_LOOKED
    assert len(tried) == 1
    assert NOT_LOOKED == "I couldn't look at which app is in front, so I can't tell you."


@pytest.mark.parametrize("words", ["what app am I in?", "close this window"])
async def test_another_program_gets_no_look(daemon, window, words):
    sees(daemon, "")
    await ask(daemon, words, "mcp")
    assert window.looks == 0


async def test_a_question_during_a_task_gets_its_look_too(daemon, window):
    sees(daemon, "")
    daemon._interactive_request_active = True
    reply = await daemon._handle_interject({"input": "what app am I in?", "mode": "ask"}, None)
    assert "You're in Word." in str(reply) and window.looks == 1


# ── a question the talk model answers ──


async def test_what_is_this_page_reaches_the_talk_model_with_the_app_and_other_questions_do_not(window):
    server, sent, _heard = server_with("claude")
    sees(server, "")
    await say(server, "why is the sky blue?")
    assert window.looks == 0 and "in front of them" not in sent[-1]
    await say(server, "what is this page?")
    assert window.looks == 1 and "The app in front of them: Word" in sent[-1]
    assert TITLE not in sent[-1]  # the talk model never gets a title, with a choice made or without
    await say(server, "and why is grass green?")
    assert window.looks == 1 and "in front of them" not in sent[-1]
    window.front = ("KeePassXC", "Jordan's vault")
    await say(server, "what is this page?")
    assert window.looks == 2 and "KeePassXC" not in sent[-1] and "vault" not in sent[-1]


@pytest.mark.parametrize("how", ["typed", "voice"])
@pytest.mark.parametrize("told", [True, False])
async def test_a_question_the_talk_model_hands_over_keeps_its_one_look(daemon, window, how, told):
    """ "What is this page?": the talk model gets the look, asks for the planner, and the planner reads the same look."""
    from pilot.conversation import layer_for

    sees(daemon, "")
    if not told:
        window.front = ("Unknown", "Unknown")
    layer = layer_for(daemon)

    async def hands_over(text, decided, result, started, model, messages):
        from pilot.conversation.handover import HandoverIntent

        assert ("The app in front of them: Word" in str(messages)) is told and TITLE not in str(messages)
        return layer._hand_over(result, HandoverIntent("read", "this page", text, "Say what this page is", "model"))

    layer._answer_from = hands_over
    layer._model = lambda: SimpleNamespace(local=False, name="m", streams=True)
    daemon._model_router = object()
    if how == "voice":
        await say(daemon, "what is this page?")
    else:
        await ask(daemon, "what is this page?", how)
    assert window.looks == 1
    assert daemon.sent[-1][-1]["content"].count(TITLE) == (1 if told else 0)


async def test_no_answer_is_started_early_for_a_question_that_needs_a_look(window):
    from pilot.conversation import layer_for

    server, sent, _heard = server_with("claude")
    sees(server, "")
    server.config.conversation.provisional_answers = "on"
    layer = layer_for(server)
    assert layer.begin_provisional("t1", "what is this page about", "wake") is False
    assert window.looks == 0 and sent == []
    assert layer.begin_provisional("t2", "why is the sky blue today", "wake") is True
    await asyncio.gather(*layer._background, return_exceptions=True)
    assert window.looks == 0


def test_a_fresh_profile_has_no_choice():
    assert PilotConfig().live.app_mode == ""
