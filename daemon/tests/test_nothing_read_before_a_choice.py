"""Before the person has chosen which apps Heliox may read, and after "None for now", no reader looks by itself: the
system is not even asked which window is in front. A look the person asked for still works, and is told to that request
alone. Made-up windows that count how often they are looked at; no real screen, no real time."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import pilot.server as server_module
from pilot.agents import screen_vision
from pilot.agents.screen_vision import ScreenState, ScreenVisionAgent, points_at_front
from pilot.config import PilotConfig
from pilot.live import focused_text_policy as policy
from pilot.live.focused_text_policy import AppAccess, access_of, why_unnoticed
from pilot.server import PilotServer
from pilot.system import window_picture
from pilot.system.screen_pace import ScreenPace, Signs

TITLE = "Offer letter - Jordan"
UNCHOSEN = ["", "none"]


class Window:
    """The window in front, and how often anything asked about it."""

    def __init__(self) -> None:
        self.front, self.looks = ("Word", TITLE), 0

    def __call__(self) -> tuple[str, str]:
        self.looks += 1
        return self.front


@pytest.fixture
def window(monkeypatch):
    found = Window()
    monkeypatch.setattr(screen_vision, "_get_active_window", found)
    return found


@pytest.fixture
def server(monkeypatch, tmp_path, window):
    monkeypatch.setattr(server_module, "DATA_DIR", tmp_path)
    server = PilotServer(PilotConfig())
    monkeypatch.setattr(server.config, "save", lambda *args, **kwargs: None)
    server._broadcast_notification = AsyncMock()
    server._task_receipts = None
    policy.set_excluded_apps(server._app_access)
    return server


async def turns(count: int = 40) -> None:
    for _ in range(count):
        await asyncio.sleep(0)


# ── each reader ──


@pytest.mark.parametrize("mode", UNCHOSEN)
async def test_screen_awareness_asks_the_system_nothing_and_starts_with_the_choice(monkeypatch, window, mode):
    chosen = [AppAccess(mode="except")]
    signs = MagicMock(spec=Signs)
    signs.idle_seconds.return_value = 0.0
    signs.front.return_value = 7
    signs.locked.return_value = signs.display_off.return_value = signs.on_battery.return_value = False
    now = [100.0]
    agent = ScreenVisionAgent(pace=ScreenPace(signs, access=lambda: chosen[0], clock=lambda: now[0]))
    agent._capture_screenshot_hash = AsyncMock(return_value="picture")
    told: list[tuple[str, str]] = []
    agent.set_state_observer(lambda app, title: told.append((app, title)))

    real_sleep = asyncio.sleep

    async def sleep(seconds):
        now[0] += seconds
        await real_sleep(0)

    async def inline(function, *args):
        return function(*args)

    monkeypatch.setattr(screen_vision.asyncio, "sleep", sleep)
    monkeypatch.setattr(screen_vision.asyncio, "to_thread", inline)
    agent._context.add(ScreenState(active_app="Word", active_window_title=TITLE))
    chosen[0] = AppAccess(mode=mode)
    await agent.start()
    try:
        for _ in range(60):
            await real_sleep(0)
        assert now[0] > 110.0  # the loop went round, and looked at nothing
        assert window.looks == 0 and not agent._capture_screenshot_hash.await_count and not signs.front.called
        assert told == [("", "")]  # what was being timed ended, once
        assert agent.get_context().states == [] and TITLE not in agent.get_context_for_planner()
        await agent.ready_for_request()
        assert window.looks == 0
        chosen[0] = AppAccess(mode="except")
        for _ in range(200):
            await real_sleep(0)
            if len(told) > 1:
                break
        assert told[-1] == ("Word", TITLE) and TITLE in agent.get_context_for_planner()
    finally:
        await agent.stop()


@pytest.mark.parametrize("mode", UNCHOSEN)
async def test_live_the_talk_model_and_the_settings_panel_do_not_look(server, window, monkeypatch, mode):
    from pilot.conversation import adapters
    from pilot.conversation.adapters import FocusSource

    monkeypatch.setattr(adapters, "_active_window", window)
    server.config.live.app_mode, server.config.live.enabled = mode, True
    server._live_reader = MagicMock(available=True, read=AsyncMock())
    server._live = SimpleNamespace(status=lambda: {"status": "ok"})
    server._live_last_app = "Word"
    assert await server._live_observe() is None and server._live_last_app == ""
    server._live_reader.read.assert_not_awaited()
    assert await FocusSource(SimpleNamespace(_live=None, config=server.config)).focus() is None
    await server._handle_live_status({"check_names": True}, MagicMock())
    assert window.looks == 0
    server.config.live.app_mode = "except"
    assert (await FocusSource(SimpleNamespace(_live=None, config=server.config)).focus()).app == "Word"


@pytest.mark.parametrize("mode", UNCHOSEN)
async def test_the_clipboard_is_not_opened_and_nothing_is_recorded(server, window, tmp_path, mode):
    from pilot.workflows.activity_timeline import ActivityTimeline
    from pilot.workflows.clipboard_history import ClipboardHistory

    server.config.live.app_mode, server.config.timeline.enabled = mode, True
    read = AsyncMock(return_value="copied text")
    changed = MagicMock(return_value=True)
    history = ClipboardHistory(
        enabled=lambda: True, read=read, foreground=window, changed=changed,
        may_look=lambda: server._app_access().may_look,
    )  # fmt: skip
    assert not await history.check()
    read.assert_not_awaited()
    assert window.looks == 0 and not changed.called
    timeline = ActivityTimeline(tmp_path / "t.db", config=lambda: server.config.timeline, access=server._app_access)
    timeline.observe("Word", TITLE, 100.0)
    assert timeline.spans(0, 1000) == []
    server.config.live.app_mode = "except"
    assert await history.check()
    timeline.close()


@pytest.mark.parametrize("mode", UNCHOSEN)
async def test_supervision_throws_the_keys_away_and_reads_no_screen(window, mode):
    from pilot.agents.user_supervision import UserSupervisionEngine

    config = PilotConfig()
    config.supervision.enabled = config.supervision.keyboard_mouse_hook_enabled = True
    config.live.app_mode = mode
    hook, picture = MagicMock(), MagicMock()
    engine = UserSupervisionEngine(
        config, MagicMock(), MagicMock(), hook, access=lambda: access_of(config), front=window, picture=picture
    )
    assert await engine.tick() == {"triggered": False, "signals": []}
    hook.discard.assert_called_once()
    assert not hook.snapshot.called and not picture.called and window.looks == 0


@pytest.mark.parametrize("mode", UNCHOSEN)
async def test_an_app_reminder_and_a_focus_heads_up_wait_for_the_choice_and_say_so(tmp_path, window, mode):
    from pilot.workflows.app_reminders import AppReminders
    from pilot.workflows.focus_guard import FocusGuard

    chosen = [AppAccess(mode=mode)]
    delivered = AsyncMock()
    reminders = AppReminders(tmp_path / "r.json", deliver=delivered, foreground=window, access=lambda: chosen[0])
    said = reminders.answer("remind me to submit my timesheet when I open Outlook")
    assert said.endswith("That starts once you choose which apps Heliox may read, in Settings, under Live companion.")
    guard = FocusGuard(
        tmp_path / "f.json", focus_status=lambda: {"active": True, "started_at": 1.0, "remaining_seconds": 600},
        deliver=delivered, foreground=window, access=lambda: chosen[0],
    )  # fmt: skip
    guard.add("YouTube")
    assert await reminders.check() == 0 and await guard.check() is None and window.looks == 0

    chosen[0] = AppAccess(mode="except", excluded=("Slack",))
    window.front = ("Outlook", "Inbox")
    assert await reminders.check() == 0  # already in front when the choice was made: the next switch counts
    window.front = ("Slack", "YouTube links")
    assert await reminders.check() == 0 and await guard.check() is None  # an app on the "never" list gives nothing
    window.front = ("Outlook", "Inbox")
    assert await reminders.check() == 1
    window.front = ("chrome", "YouTube")
    assert (await guard.check())["word"] == "YouTube"


def test_why_something_that_waits_for_an_app_may_never_see_it():
    assert "only in those" in why_unnoticed(AppAccess(mode="only", only=("Word",)), "Outlook")
    assert "never reads that app" in why_unnoticed(AppAccess(excluded=("Slack",)), "slack")
    assert why_unnoticed(AppAccess(), "Outlook") == why_unnoticed(AppAccess(mode="only", only=("Word",)), "Word") == ""


@pytest.mark.parametrize("mode", UNCHOSEN)
def test_a_call_is_told_without_the_windows_titles_and_the_overload_buffer_leaves_the_clipboard(
    monkeypatch, window, mode
):
    import sys

    from pilot.cognitive import hub
    from pilot.system import call_detection

    titles = MagicMock()
    monkeypatch.setitem(sys.modules, "win32gui", titles)
    monkeypatch.setattr(policy, "_excluded_source", lambda: AppAccess(mode=mode))
    assert call_detection._window_titles() == [] and not titles.EnumWindows.called
    assert not hub._may_read_clipboard() and window.looks == 0
    monkeypatch.setattr(policy, "_excluded_source", lambda: AppAccess(excluded=("Word",)))
    assert not hub._may_read_clipboard() and window.looks == 1
    monkeypatch.setattr(policy, "_excluded_source", lambda: AppAccess())
    assert hub._may_read_clipboard()


async def test_a_recordings_timer_takes_no_picture_and_its_question_says_so():
    pace = ScreenPace(Signs(), access=lambda: AppAccess(mode=""), front_window=MagicMock(side_effect=AssertionError))
    assert await pace.front_refused() and await pace.refused_now()
    pictures = PilotServer._recording_lines("x", True, True, by_itself=False)[-1]["description"]
    assert "around each step" in pictures and "It takes none while you work" in pictures
    assert "several times a second" in PilotServer._recording_lines("x", True, True)[-1]["description"]


# ── a look the person asked for ──


@pytest.mark.parametrize(
    ("words", "means"),
    [
        ("close this window", True),
        ("Close that.", True),
        ("what is this page?", True),
        ("What's this", True),
        ("summarize the current document", True),
        ("translate it", True),
        ("open Spotify", False),
        ("what is this month's budget", False),
        ("close Notepad", False),
        ("remind me about this tomorrow", False),
    ],
)
def test_which_requests_mean_the_window_in_front(words, means):
    assert points_at_front(words) is means


async def look(server, words, source="interactive"):
    return await server._look_at_what_is_meant(words, source)


@pytest.mark.parametrize("mode", UNCHOSEN)
async def test_a_request_about_the_window_gets_one_look_that_nothing_else_is_told(server, window, monkeypatch, mode):
    server.config.live.app_mode = mode
    agent = ScreenVisionAgent(pace=ScreenPace(Signs(), access=server._app_access))
    agent._running = True
    server._screen_vision = agent
    assert await look(server, "open Spotify") == "" and window.looks == 0
    assert await look(server, "close this window") == f'Currently viewing: Word — "{TITLE}"' and window.looks == 1
    assert await look(server, "close this window", "voice") and window.looks == 2
    for source in ("mcp", "trigger", "somewhere"):  # not the person at this computer
        assert await look(server, "close this window", source) == ""
    assert window.looks == 2
    assert TITLE not in agent.get_context_for_planner() + str(agent.get_context().to_dict())

    window.front = ("KeePassXC", "Jordan's vault")
    assert await look(server, "close this window") == "Currently viewing: KeePassXC"  # the name, never the title
    window.front = ("heliox-os", "Heliox-OS")
    monkeypatch.setattr(window_picture, "app_behind_heliox", lambda: "Word")
    assert await look(server, "close this window") == "Currently viewing: Word"
    window.front = ("Unknown", "Unknown")
    assert await look(server, "close this window") == ""


async def test_a_task_that_looks_is_told_and_no_later_request_no_suggestion_and_no_record_is(window):
    from pilot.agents.autonomous import AutonomousExecutor
    from pilot.agents.proactive import ProactiveSuggestionEngine

    chosen = [AppAccess(mode="")]
    agent = ScreenVisionAgent(pace=ScreenPace(Signs(), access=lambda: chosen[0]))
    agent._running = True
    agent._capture_screenshot_hash = AsyncMock(return_value="picture")
    task = SimpleNamespace(_screen_vision=agent, _accessibility_observer=None)
    context, fresh, _content, _done = await AutonomousExecutor._observe_screen_context(task)
    assert TITLE in context and TITLE in fresh
    assert TITLE not in agent.get_context_for_planner() and agent.get_current_app() == ""
    assert ProactiveSuggestionEngine(screen_vision=agent)._current_live_screen_state() is None
    chosen[0] = AppAccess()
    await agent.observe_now()  # an app Heliox may read by itself: kept as before
    assert TITLE in agent.get_context_for_planner()
    chosen[0] = AppAccess(mode="only", only=("Code",))  # narrowed: what was seen before reaches no model
    assert TITLE not in agent.get_context_for_planner() and "Word" not in agent.get_context_for_planner()


# ── choosing ──


async def test_none_for_now_is_a_choice_that_is_saved_and_written_down(server):
    from pilot.personal.spoken_settings import LIVE_NONE, reads_nothing_because

    server._wait_for_confirmation = AsyncMock(side_effect=AssertionError("choosing to read nothing asks nothing"))

    async def choose(value):
        return await server._handle_update_config({"section": "live", "values": {"app_mode": value}}, MagicMock())

    assert (await choose("none"))["status"] == "ok" and server.config.live.app_mode == "none"
    (entry,) = server._live_record().list()
    assert entry["may read"] == "none for now" and entry["how"] == "a click in the window"
    assert reads_nothing_because(server.config) == LIVE_NONE
    assert (await choose("sometimes"))["status"] == "error"


async def test_reading_apps_again_after_none_for_now_is_asked_about_and_the_first_answer_is_not():
    from pilot.security.guard_changes import section_widenings

    def asks(before, **values):
        config = PilotConfig()
        config.live.app_mode = before
        return [w.key for w in section_widenings("live", config.live, values, excluded_apps=["Slack"])]

    assert asks("", app_mode="except") == [] and asks("", app_mode="none") == []
    assert asks("none", app_mode="except") == ["live.app_mode"]
    assert asks("none", app_mode="only", only_apps=["Word"]) == ["live.only_apps"]
    assert asks("except", app_mode="none") == []


async def test_the_daemon_settles_the_choice_before_it_opens_a_store():
    import inspect

    source = inspect.getsource(PilotServer)
    assert source.index("self._settle_app_choice)") < source.index("BudgetTracker(self.config.model, str(DB_FILE))")
