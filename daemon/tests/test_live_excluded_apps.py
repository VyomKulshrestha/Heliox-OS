"""Apps Heliox never reads (``[timeline] excluded_apps``), as Settings edits them: a saved change reaches every
check at once, without a restart, and the list is matched the same way the window's hint says."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pilot.config import PilotConfig, TimelineConfig
from pilot.live import focused_text_policy as policy
from pilot.live.focused_text_policy import excluded_name, may_touch, never_read, set_excluded_apps


class FakeReader:
    """A focused field that always holds text, counting how often it is read."""

    available = True

    def __init__(self) -> None:
        self.reads = 0

    async def read(self):
        self.reads += 1
        return policy.FocusedText(
            text="Meet on Friday 3 March", control_type="Edit", pid=4321, password=False, editable=True,
            kind=policy.FIELD, field="field-1",
        )  # fmt: skip

    def status(self):
        return policy.ReaderStatus("ready")


@pytest.fixture
def server(monkeypatch):
    from pilot.agents import screen_vision
    from pilot.server import PilotServer

    front = {"app": "Slack", "title": "general - Team"}
    monkeypatch.setattr(screen_vision, "_get_active_window", lambda: (front["app"], front["title"]))
    server = PilotServer(PilotConfig())
    server.config.timeline.excluded_apps = []
    server.config.live.enabled = True
    server.config.live.app_mode = "except"
    server.config.live.read_focused_text = True
    server.config.live.ocr_fallback = False
    monkeypatch.setattr(server.config, "save", lambda *args, **kwargs: None)  # nothing reaches a real file
    server._live_reader = FakeReader()
    server._live = SimpleNamespace(note_foreground=lambda *args, **kwargs: "")
    server.front = front
    monkeypatch.setattr(policy, "_excluded_source", policy._excluded_none)
    set_excluded_apps(lambda: server.config.timeline.excluded_apps)  # as the daemon does at start
    return server


async def save_list(server, names):
    return await server._handle_update_config({"section": "timeline", "values": {"excluded_apps": names}}, MagicMock())


def window_dialog(server, monkeypatch, answer: list[bool]) -> list[list[str]]:
    """The daemon's approval dialog as the window answers it (answer[0]); each question's settings are recorded."""
    asked: list[list[str]] = []

    async def dialog(plan_id, plan, ws, **kwargs):
        asked.append([row["setting"] for row in kwargs["shown"]])
        return answer[0], ({0} if answer[0] else set()), {0}

    monkeypatch.setattr(server, "_wait_for_confirmation", dialog)
    return asked


@pytest.mark.asyncio
async def test_adding_an_app_never_asks(server, monkeypatch):
    asked = window_dialog(server, monkeypatch, [False])
    assert (await save_list(server, ["Slack"]))["status"] == "ok"
    assert (await save_list(server, ["Slack", "Notes"]))["status"] == "ok"
    assert asked == [] and server.config.timeline.excluded_apps == ["Slack", "Notes"]


@pytest.mark.asyncio
async def test_taking_an_app_off_or_emptying_the_list_is_confirmed_once_in_the_window(server, monkeypatch):
    server.config.timeline.excluded_apps = ["Slack", "Notes"]
    answer = [False]
    asked = window_dialog(server, monkeypatch, answer)
    result = await save_list(server, ["Notes"])
    assert result["status"] == "cancelled" and asked == [["timeline.excluded_apps"]]
    assert server.config.timeline.excluded_apps == ["Slack", "Notes"]  # declined: nothing changed
    assert (await save_list(server, ["slack.exe", "notes"]))["status"] == "ok" and len(asked) == 1  # the same apps
    answer[0] = True
    assert (await save_list(server, []))["status"] == "ok" and len(asked) == 2
    assert server.config.timeline.excluded_apps == []


@pytest.mark.asyncio
async def test_an_app_added_in_settings_is_not_read_at_the_very_next_check(server, monkeypatch):
    window_dialog(server, monkeypatch, [True])  # emptying the list again is approved in the window
    first = await server._live_observe()
    assert first is not None and first.text and server._live_reader.reads == 1

    assert (await save_list(server, ["slack"]))["status"] == "ok"

    assert await server._live_observe() is None
    assert server._live_reader.reads == 1  # the field was not read at all
    assert not may_touch("Slack", "general - Team")

    assert (await save_list(server, []))["status"] == "ok"

    again = await server._live_observe()
    assert again is not None and again.text and server._live_reader.reads == 2
    assert may_touch("Slack", "general - Team")


@pytest.mark.asyncio
async def test_the_timeline_follows_the_same_saved_list(server, tmp_path, monkeypatch):
    window_dialog(server, monkeypatch, [True])  # emptying the list again is approved in the window
    from pilot.workflows.activity_timeline import ActivityTimeline

    server.config.timeline.enabled = True
    timeline = ActivityTimeline(tmp_path / "t.db", config=lambda: server.config.timeline)
    assert not timeline.excludes("Slack", "general - Team")
    assert (await save_list(server, ["Slack.exe"]))["status"] == "ok"
    assert timeline.excludes("slack", "general - Team")
    # Password managers stay out of the timeline even when the person empties the list.
    assert (await save_list(server, []))["status"] == "ok"
    assert timeline.excludes("Bitwarden", "My Vault")


@pytest.mark.asyncio
async def test_the_app_in_front_before_heliox_is_offered_only_while_live_is_on(server):
    server._live = SimpleNamespace(
        note_foreground=lambda *args, **kwargs: "", status=lambda: {"status": "ok", "enabled": True}
    )
    await server._live_observe()
    server.front.update(app="heliox-os", title="Heliox-OS")
    assert await server._live_observe() is None
    status = await server._handle_live_status({}, MagicMock())
    assert status["last_app"] == "Slack"  # Heliox's own window never replaces it

    server.config.live.enabled = False
    assert (await server._handle_live_status({}, MagicMock()))["last_app"] == ""


# ── the limits, as the window's hint describes them ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "names",
    [
        [f"app{number}" for number in range(51)],  # more than 50
        [""],  # empty
        ["   "],  # blank
        ["x" * 81],  # longer than 80 characters
        "slack",  # not a list
        [3],  # not a name
    ],
)
async def test_a_list_past_the_limits_is_refused_and_nothing_changes(server, names):
    before = list(server.config.timeline.excluded_apps)
    result = await save_list(server, names)
    assert result["status"] == "error" and "up to 50 names" in result["message"]
    assert server.config.timeline.excluded_apps == before


@pytest.mark.asyncio
async def test_fifty_names_and_a_duplicate_are_accepted_and_match_as_one(server, monkeypatch):
    window_dialog(server, monkeypatch, [True])  # going back to two names takes 48 off: the window approves it
    fifty = [f"app{number}" for number in range(49)] + ["Slack"]
    assert (await save_list(server, fifty))["status"] == "ok"
    assert len(server.config.timeline.excluded_apps) == 50
    assert (await save_list(server, ["Slack", "slack.exe"]))["status"] == "ok"
    assert never_read("Slack", "general", server.config.timeline.excluded_apps)


@pytest.mark.parametrize(
    ("entry", "app", "title", "matched"),
    [
        ("SLACK", "slack", "general", True),  # any letter case
        ("slack.exe", "slack", "general", True),  # Windows: the ".exe" suffix is optional
        ("Slack.EXE", "Slack", "general", True),
        ("chrome", "chrome", "Inbox", True),  # Windows reports the process name without ".exe"
        ("  Notes  ", "Notes", "Shopping list", True),  # macOS app name, spaces around ignored
        ("Notes", "TextEdit", "Notes for Monday.rtf", True),  # a title that contains the name is left out too
        ("gnome-text-editor", "gnome-text-editor", "todo.txt", True),  # Linux process name
        ("Slack", "Discord", "general", False),
        ("", "Slack", "general", False),  # a blank entry matches nothing
        (".exe", "Slack", "general", False),
    ],
)
def test_how_a_listed_name_is_matched(entry, app, title, matched):
    assert never_read(app, title, [entry]) is matched


def test_excluded_name_is_what_the_window_compares():
    assert excluded_name("  Slack.exe ") == "slack"
    assert excluded_name("Keychain Access") == "keychain access"
    assert excluded_name("   ") == ""


@pytest.mark.parametrize(
    ("app", "title"),
    [
        ("1Password", "Vault"),
        ("NordPass", "Items"),
        ("Keychain Access", ""),
        ("kwalletmanager5", "Wallet"),
    ],
)
def test_password_managers_are_never_read_whatever_the_list_holds(app, title):
    assert never_read(app, title, [])


def test_heliox_itself_is_never_read_whatever_the_list_holds(monkeypatch):
    monkeypatch.setattr(policy, "_excluded_source", lambda: [])
    assert never_read("Notepad", "notes.txt", [], is_heliox=True)
    assert not may_touch("Heliox OS", "")
    assert not may_touch("Safari", policy.HELIOX_BUNDLE_ID)


def test_the_default_list_is_the_same_in_the_daemon_and_the_timeline():
    from pilot.workflows.activity_timeline import DEFAULT_EXCLUDED_APPS

    assert TimelineConfig().excluded_apps == DEFAULT_EXCLUDED_APPS
