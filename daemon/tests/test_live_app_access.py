"""Which apps Heliox may read by itself (``[live] app_mode``), in every passive reader, and the record of each choice.

"Every app except these" is ``[timeline] excluded_apps`` as before; "only these apps" is ``[live] only_apps``. The
fixed rules hold in both, a choice that cannot be read means nothing is read, and each change is written down."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import pilot.server as server_module
from pilot import config as config_module
from pilot.config import PilotConfig
from pilot.live import consent_record as record_module
from pilot.live import focused_text_policy as policy
from pilot.live.consent_record import ConsentRecord, Reading, changes, only_narrows
from pilot.live.focused_text_policy import AppAccess, access_of, for_asked_step, may_touch, set_excluded_apps
from pilot.security.guard_changes import section_widenings
from pilot.server import PilotServer
from pilot.turn_changes import turn_changes


class Reader:
    """A focused field that always holds text, counting how often it is read."""

    available = True

    def __init__(self) -> None:
        self.reads = 0
        self.while_reading = lambda: None

    async def read(self):
        self.reads += 1
        self.while_reading()
        return policy.FocusedText(
            text="Meet on Friday 3 March", control_type="Edit", pid=4321, password=False, editable=True,
            kind=policy.FIELD, field="field-1",
        )  # fmt: skip

    def status(self):
        return policy.ReaderStatus("ready")


class Dialog:
    """The daemon's approval dialog as the person answers it."""

    def __init__(self) -> None:
        self.answer = True
        self.asked: list[list[dict]] = []

    async def __call__(self, plan_id, plan, ws, **kwargs):
        self.asked.append(kwargs["shown"])
        every = set(range(len(plan.actions)))
        return self.answer, (every if self.answer else set()), every

    @property
    def says(self) -> list[str]:
        return [line["target"] for line in self.asked[-1]] if self.asked else []


@pytest.fixture
def server(monkeypatch, tmp_path):
    from pilot.agents import screen_vision

    front = {"app": "Notepad", "title": "notes.txt - Notepad"}
    monkeypatch.setattr(screen_vision, "_get_active_window", lambda: (front["app"], front["title"]))
    monkeypatch.setattr(server_module, "DATA_DIR", tmp_path)
    server = PilotServer(PilotConfig())
    monkeypatch.setattr(server.config, "save", lambda *args, **kwargs: None)  # nothing reaches a real file
    server.config.timeline.excluded_apps = ["Slack"]
    server.config.live.enabled = True
    server._live_reader = Reader()
    server._live = SimpleNamespace(
        note_foreground=lambda *args, **kwargs: "", status=lambda: {"status": "ok", "enabled": True}
    )
    server._broadcast_notification = AsyncMock()
    server.dialog = Dialog()
    server._wait_for_confirmation = server.dialog
    server._task_receipts = None
    server.front = front
    monkeypatch.setattr(policy, "_excluded_source", policy._excluded_none)
    set_excluded_apps(server._app_access)  # as the daemon does at start
    return server


def only(server, *names):
    server.config.live.app_mode, server.config.live.only_apps = "only", list(names)


async def save(server, section="live", **values):
    return await server._handle_update_config({"section": section, "values": values}, MagicMock())


def entries(server):
    return server._live_record().list()


# ── the rule ──


@pytest.mark.parametrize(
    ("app", "title", "names", "read"),
    [
        ("Notepad", "notes", ["notepad.exe"], True),  # the same name rules as the "never" list
        ("notepad", "notes", ["  NOTEPAD "], True),
        ("Notepad++", "x", ["Notepad"], True),  # a listed name covers every app name that contains it
        ("Slack", "general", ["Notepad"], False),
        ("chrome", "Notepad tips - Google Chrome", ["Notepad"], False),  # a page's title cannot put it on the list
        ("Unknown", "Unknown", ["Unknown"], False),  # an app that cannot be named is not on the list
        ("", "", [""], False),
        ("ApplicationFrameHost", "Calculator", ["ApplicationFrameHost"], False),  # one name for many Store apps
        ("Notepad", "notes", [], False),
        ("Notepad", "notes", ["", "  "], False),
        ("Bitwarden", "My vault", ["Bitwarden"], False),  # the fixed rules hold whatever the list says
        ("Keychain Access", "", ["Keychain Access"], False),
        ("heliox-os", "", ["heliox-os"], False),
    ],
)
def test_only_these_apps(app, title, names, read):
    assert AppAccess(mode="only", only=tuple(names)).refuses(app, title) is not read


def test_heliox_own_window_is_refused_on_either_list():
    for access in (AppAccess(mode="only", only=("Notepad",)), AppAccess()):
        assert access.refuses("Notepad", "Heliox-OS", is_heliox=True)


@pytest.mark.parametrize("mode", ["", "none"])
def test_before_a_choice_and_after_none_for_now_every_app_is_refused(mode):
    access = AppAccess(mode=mode, only=("Notepad",), excluded=("Slack",))
    assert access.refuses("Notepad") and access.refuses("Slack")
    assert access.reads_nothing and not access.may_look and not access.problem
    assert access.never("Slack") and not access.never("Notepad")  # a step the person asked for keeps its own rule


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda c: setattr(c.live, "app_mode", "sometimes"), "unknown_mode"),
        (lambda c: setattr(c.timeline, "excluded_apps", [f"a{n}" for n in range(51)]), "list_too_long"),
        (lambda c: setattr(c.timeline, "excluded_apps", ["x" * 81]), "list_too_long"),
        (lambda c: setattr(c.timeline, "excluded_apps", ["Slack", 3]), "list_unreadable"),
        (lambda c: setattr(c.timeline, "excluded_apps", "Slack"), "list_unreadable"),
        (lambda c: setattr(c, "_load_errors", ["config.toml could not be read (x)."]), "settings_unreadable"),
    ],
)
def test_a_choice_that_cannot_be_read_reads_nothing_and_says_why(change, problem):
    config = PilotConfig()
    config.live.app_mode = "except"
    assert not access_of(config).refuses("Notepad")
    change(config)
    access = access_of(config)
    assert access.problem == problem and access.refuses("Notepad") and not access.may_look


def test_only_the_list_in_force_has_to_be_readable():
    config = PilotConfig()
    config.live.app_mode, config.live.only_apps = "only", ["Notepad"]
    config.timeline.excluded_apps = ["x" * 81]
    assert access_of(config).problem == ""
    config.live.only_apps = [f"a{n}" for n in range(51)]
    assert access_of(config).problem == "list_too_long"


def test_a_broken_restrictions_file_does_not_stop_live():
    config = PilotConfig()
    config.live.app_mode = "except"
    config._load_errors = ["restrictions.toml could not be read (x)."]
    assert access_of(config).problem == ""


# ── the settings file ──


def _load(monkeypatch, tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_FILE", path)
    monkeypatch.setattr(config_module, "RESTRICTIONS_FILE", tmp_path / "none.toml")
    return PilotConfig.load()


def test_loading_settings_never_makes_the_choice(monkeypatch, tmp_path):
    for text in ("[live]\nenabled = true\n", "[live]\nenabled = false\n", "first_run_complete = true\n"):
        before = _load(monkeypatch, tmp_path, text)  # the daemon's first start decides (test_first_choice.py)
        assert before.live.app_mode == "" and before._app_mode_missing and access_of(before).reads_nothing
    saved = _load(monkeypatch, tmp_path, '[live]\nenabled = true\napp_mode = ""\n')
    assert saved.live.app_mode == "" and access_of(saved).reads_nothing


def test_a_long_list_and_an_unknown_mode_are_kept_as_written_and_refused(monkeypatch, tmp_path):
    names = ", ".join(f'"a{n}"' for n in range(60))
    config = _load(monkeypatch, tmp_path, f'[timeline]\nexcluded_apps = [{names}]\n[live]\napp_mode = "except"\n')
    assert len(config.timeline.excluded_apps) == 60 and access_of(config).problem == "list_too_long"
    config = _load(monkeypatch, tmp_path, '[live]\nenabled = true\napp_mode = "both"\n')
    assert config.live.app_mode == "both" and access_of(config).problem == "unknown_mode"
    config = _load(monkeypatch, tmp_path, "[live]\nenabled = true\napp_mode = 3\n")
    assert access_of(config).problem == "settings_unreadable"


# ── every passive reader ──


@pytest.mark.asyncio
async def test_the_focused_text_reader_follows_the_mode(server):
    only(server, "Notepad")
    assert (await server._live_observe()).text and server._live_reader.reads == 1
    server.front.update(app="Slack", title="general")
    assert await server._live_observe() is None
    server.front.update(app="Unknown", title="Unknown")
    assert await server._live_observe() is None
    only(server)  # an empty list
    server.front.update(app="Notepad", title="notes")
    assert await server._live_observe() is None
    server.config.live.app_mode = ""  # not chosen yet
    assert await server._live_observe() is None
    assert server._live_reader.reads == 1  # the field itself was never asked again
    server.config.live.app_mode = "except"
    assert (await server._live_observe()).text


@pytest.mark.asyncio
async def test_text_read_while_the_person_moved_to_another_app_is_dropped(server):
    only(server, "Notepad")
    server._live_reader.while_reading = lambda: server.front.update(app="Slack", title="general")
    assert await server._live_observe() is None


@pytest.mark.asyncio
async def test_the_ocr_reader_reads_only_the_front_window_in_both_modes(server, monkeypatch):
    from pilot.system import vision, window_picture

    seen = []

    async def ocr(*args, picture=None, **kwargs):
        seen.append(picture)
        return "Error: port in use"

    monkeypatch.setattr(vision, "screen_ocr", ocr)
    asked = []

    def picture(refuses):
        asked.append((refuses("Notepad", "notes"), refuses("Slack", "general")))
        return b"png"

    monkeypatch.setattr(window_picture, "front_window_picture", picture)
    monkeypatch.setattr(window_picture, "available", lambda: True)
    server.config.live.read_focused_text = False
    server.config.live.ocr_fallback = True

    only(server, "Notepad")
    assert (await server._live_observe()).source == "screen_ocr"
    assert seen == [b"png"] and asked == [(False, True)]

    server._live_last_ocr = float("-inf")
    monkeypatch.setattr(window_picture, "front_window_picture", lambda refuses: None)  # a refused window
    assert await server._live_observe() is None and seen == [b"png"]

    server.front.update(app="Slack", title="general")
    server._live_last_ocr = float("-inf")
    assert await server._live_observe() is None and seen == [b"png"]

    server.config.live.app_mode = "except"
    monkeypatch.setattr(window_picture, "front_window_picture", picture)
    server.front.update(app="Notepad", title="notes")
    assert (await server._live_observe()).source == "screen_ocr"
    assert seen == [b"png", b"png"] and asked[-1] == (False, True)  # never the whole screen


def test_a_shell_line_counts_only_from_the_terminal_in_front(server):
    from pilot.personal.wiring import same_terminal, shell_observation

    line = SimpleNamespace(line="git push", term="iTerm.app", shell="zsh")
    server._shell_lines_server = SimpleNamespace(listening=True, lines=SimpleNamespace(latest=lambda: ("zsh:1", line)))
    assert shell_observation(server, "iTerm2", "zsh", only_these=True).text == "git push"
    assert shell_observation(server, "Notepad", "notes", only_these=True) is None
    assert shell_observation(server, "Notepad", "notes").text == "git push"  # as before in the other mode
    assert same_terminal("Apple_Terminal", "Terminal") and same_terminal("vscode", "Code")
    assert not same_terminal("", "Terminal")


def test_the_timeline_and_the_clipboard_history_follow_the_mode(server, tmp_path):
    from pilot.workflows.activity_timeline import ActivityTimeline
    from pilot.workflows.clipboard_history import ClipboardHistory

    server.config.timeline.enabled = True
    timeline = ActivityTimeline(tmp_path / "t.db", config=lambda: server.config.timeline, access=server._app_access)
    clipboard = ClipboardHistory(enabled=lambda: True, excluded=timeline.excludes)
    only(server, "Notepad")
    timeline.observe("Slack", "general", 100.0)
    timeline.observe("Notepad", "notes.txt", 101.0)
    timeline.observe("Notepad", "InPrivate - notes", 102.0)  # private windows stay out in either mode
    assert [span["app"] for span in timeline.spans(0, 1000)] == ["Notepad"]
    assert clipboard.remember("one", "Notepad", "notes") and not clipboard.remember("two", "Slack", "general")
    server.config.live.app_mode = ""
    assert timeline.excludes("Slack", "general") and timeline.excludes("Code", "x")  # not chosen: nothing is read
    timeline.close()


def test_what_the_model_is_told_about_the_app_in_front_follows_the_mode(server):
    from pilot.conversation.adapters import Focus, screen_for_model

    def told(app):
        focus = Focus(app, "x", "some text", True, "focused_field")
        access = access_of(server.config)
        return screen_for_model(focus, setting="on", model_local=True, excluded_apps=access, label=lambda name: name)

    only(server, "Notepad")
    assert told("Notepad").excerpt == "some text" and told("Code") is None
    server.config.live.app_mode = "except"
    assert told("Code") is not None and told("Slack") is None


@pytest.mark.asyncio
async def test_screen_awareness_keeps_nothing_of_a_refused_window_but_an_asked_look_does(server, monkeypatch):
    from pilot.agents.screen_vision import ScreenVisionAgent

    agent = ScreenVisionAgent()
    pictures = AsyncMock(return_value="hash")
    monkeypatch.setattr(agent, "_capture_screenshot_hash", pictures)
    only(server, "Notepad")
    gate = server._app_access().refuses
    server.front.update(app="Slack", title="general")
    state = await agent._capture_state(gate=gate)
    assert (state.active_app, state.active_window_title, state.screen_hash) == ("", "", "")
    pictures.assert_not_awaited()
    agent.get_context().add(state)
    assert "Slack" not in agent.get_context().summary()
    asked = await agent.observe_now()  # a step the person asked for
    assert (asked.active_app, asked.active_window_title) == ("Slack", "general")


@pytest.mark.asyncio
async def test_supervision_reads_no_screen_and_no_keys_outside_the_choice(server, monkeypatch):
    from pilot.agents import user_supervision
    from pilot.agents.user_supervision import UserSupervisionEngine
    from pilot.system.input_hook import InputActivitySnapshot

    read, hook = [], MagicMock()
    hook.snapshot.return_value = InputActivitySnapshot(1.0, 1.0, "rm_rf_root", True)

    async def ocr(allow_slow_fallback=True, picture=None):
        read.append(picture)
        return "rm -rf /"

    monkeypatch.setattr(user_supervision, "screen_ocr", ocr)
    config = server.config
    config.supervision.enabled = config.supervision.keyboard_mouse_hook_enabled = True
    config.supervision.cognitive_coaching_enabled = False
    pictures = [b"png", None, b"png"]
    engine = UserSupervisionEngine(
        config, MagicMock(), MagicMock(), hook,
        access=server._app_access, front=lambda: (server.front["app"], server.front["title"]),
        picture=lambda refuses: pictures.pop(0),
    )  # fmt: skip

    only(server, "Notepad")
    server.front.update(app="Slack", title="general")
    assert not (await engine.tick())["triggered"] and read == []
    server.front.update(app="Notepad", title="notes")
    assert {signal["source"] for signal in (await engine.tick())["signals"]} <= {"ocr"}
    assert read == [b"png"]  # the front window's own picture, never the screen
    engine._last_ocr_check = 0.0
    await engine.tick()
    assert read == [b"png"]  # no picture to be had: nothing read
    hook.snapshot.assert_not_called()
    assert hook.discard.call_count == 3

    config.live.app_mode = "except"
    engine._last_ocr_check = 0.0
    server.front.update(app="Slack", title="general")
    assert not (await engine.tick())["signals"] and read == [b"png"]  # the "never" list holds here too
    server.front.update(app="Notepad", title="notes")
    assert {"keystroke"} <= {signal["source"] for signal in (await engine.tick())["signals"]} and read == [b"png"] * 2


def test_the_hook_throws_keys_away_unread():
    from pilot.system.input_hook import InputSupervisionHook

    hook = InputSupervisionHook()
    for char in "rm -rf /":
        hook._on_key_press(SimpleNamespace(char=char))
    hook.discard()
    seen = hook.snapshot()
    assert seen.matched_pattern is None and seen.keystroke_rate_per_min == 0


def test_a_step_the_person_asked_for_is_held_to_the_never_list_only(server):
    only(server, "Notepad")
    assert may_touch("Notepad") and not may_touch("Code") and not may_touch("Slack")
    with for_asked_step():
        assert may_touch("Code") and not may_touch("Slack") and not may_touch("Bitwarden")
    assert not may_touch("Code")


# ── what may be read is widened only by the person's approval in the window ──


def widened(now, excluded=("Slack",), **values):
    base = {"enabled": True, "read_focused_text": True, "ocr_fallback": False, "listen_to_speech": True}
    found = section_widenings("live", {**base, **now}, values, excluded_apps=list(excluded))
    return [w.says for w in found]


@pytest.mark.parametrize(
    ("now", "values", "asks"),
    [
        ({"app_mode": "except"}, {"app_mode": "only", "only_apps": ["Notepad"]}, []),  # fewer apps
        ({"app_mode": "except"}, {"app_mode": "only", "only_apps": ["Slack"]}, ["Let Heliox read Slack"]),
        ({"app_mode": "only", "only_apps": ["A"]}, {"only_apps": ["A", "B"]}, ["Let Heliox read B"]),
        ({"app_mode": "only", "only_apps": ["A", "B"]}, {"only_apps": ["A"]}, []),
        ({"app_mode": "only", "only_apps": ["note"]}, {"only_apps": ["note", "Notepad"]}, []),  # covered already
        ({"app_mode": "only", "only_apps": ["A"]}, {"app_mode": "except"}, ["Let Heliox read every app except Slack"]),
        ({"app_mode": ""}, {"app_mode": "except"}, ["Let Heliox read every app except Slack"]),
        ({"app_mode": ""}, {"app_mode": "only", "only_apps": ["A"]}, ["Let Heliox read A"]),
        ({"app_mode": "??"}, {"app_mode": "only", "only_apps": ["A"]}, ["Let Heliox read A"]),
        ({"app_mode": "except"}, {"only_apps": ["Anything"]}, []),  # the list that is not in force
        ({"app_mode": "only"}, {"app_mode": "nonsense"}, []),  # refused by the handler
    ],
)
def test_what_asks_first(now, values, asks):
    assert widened(now, **values) == asks


def test_turning_live_on_says_which_apps_in_the_same_question():
    def stops(**values):
        base = {"enabled": False, "read_focused_text": True, "app_mode": "", "only_apps": []}
        found = section_widenings("live", base, {"enabled": True, **values}, excluded_apps=["Slack"])
        assert [w.key for w in found] == ["live.read_focused_text"]
        return found[0].stops

    assert stops(app_mode="only", only_apps=["Notepad", "Code"]).endswith("Only in Notepad, Code.")
    assert "In every app except Slack." in stops(app_mode="except")
    assert "Nothing is read until you choose" in stops()


@pytest.mark.asyncio
async def test_no_approval_no_change_and_nothing_written(server):
    only(server, "Notepad")
    server.dialog.answer = False
    assert (await save(server, only_apps=["Notepad", "Code"]))["status"] == "cancelled"
    assert (await save(server, app_mode="except"))["status"] == "cancelled"
    assert server.config.live.only_apps == ["Notepad"] and server.config.live.app_mode == "only"
    assert entries(server) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "values",
    [{"app_mode": ""}, {"app_mode": "all"}, {"app_mode": 3}, {"only_apps": "Notepad"}, {"only_apps": [""]},
     {"only_apps": ["x" * 81]}, {"only_apps": [f"a{n}" for n in range(51)]}],
)  # fmt: skip
async def test_a_setting_that_makes_no_sense_is_refused(server, values):
    only(server, "Notepad")
    assert (await save(server, **values))["status"] == "error"
    assert (server.config.live.app_mode, server.config.live.only_apps) == ("only", ["Notepad"]) and not entries(server)


@pytest.mark.asyncio
async def test_a_list_the_file_made_too_long_can_be_shortened_one_app_at_a_time(server):
    names = [f"app{n}" for n in range(52)]
    only(server, *names)
    assert access_of(server.config).problem == "list_too_long"
    assert (await save(server, only_apps=[*names[1:], "new"]))["status"] == "error"  # not only taking off
    for left in (51, 50):
        assert (await save(server, only_apps=names[:left]))["status"] == "ok"
    assert access_of(server.config).problem == ""


@pytest.mark.asyncio
async def test_each_mode_keeps_its_own_list(server):
    only(server, "Notepad")
    await save(server, app_mode="except")
    await save(server, app_mode="only")
    assert server.config.live.only_apps == ["Notepad"] and server.config.timeline.excluded_apps == ["Slack"]


# ── the record ──


@pytest.mark.asyncio
async def test_one_entry_for_each_change_newest_first_with_the_mode_and_the_list(server):
    server.config.live.enabled = False
    await save(server, enabled=True, app_mode="only", only_apps=["Notepad"])
    assert len(server.dialog.asked) == 1  # one question for the choice and for turning it on
    await save(server, only_apps=["Notepad", "Code"])
    await save(server, ocr_fallback=True)
    await save(server, level="quiet")  # nothing a person agreed to: no entry
    await save(server, "timeline", excluded_apps=["Slack", "Notes"])
    await save(server, enabled=False)
    found = entries(server)
    assert [[item["what"] for item in entry["changed"]] for entry in found] == [
        ["live turned off"],
        ["app added"],
        ["screen reading turned on"],
        ["app added"],
        ["live turned on", "mode changed", "app added"],
    ]
    first = found[-1]
    assert first["may read"] == "only these apps" and first["only these apps"] == ["Notepad"]
    assert first["live"] == "on" and first["how"] == "a click in the window"
    assert found[1]["changed"] == [{"what": "app added", "list": "every app except these", "app": "Notes"}]
    listed = await server._handle_live_consent_record({}, MagicMock())
    assert listed == {"status": "ok", "entries": found, "total": 5}


@pytest.mark.asyncio
async def test_a_spoken_and_a_typed_request_are_named_and_cannot_widen_by_themselves(server):
    server.config.live.app_mode = "only"
    server._clients.add(object())
    server._handlers = {"update_config": server._handle_update_config}  # filled when the daemon starts
    assert "Live is off" in await server._settings_request("turn off live")
    assert entries(server)[0]["how"] == "a typed request"

    server.config.live.enabled = True
    token = turn_changes.set([])
    try:
        await server._settings_request("stop watching me")
        assert entries(server)[0]["how"] == "a spoken request"
        server.dialog.answer = False
        assert "approval" in await server._settings_request("be my live companion")
        for task in list(server._spoken_widening_tasks):
            await task
        assert server.config.live.enabled is False and len(entries(server)) == 2  # not approved: still off
        server.dialog.answer = True
        await server._settings_request("be my live companion")
        for task in list(server._spoken_widening_tasks):
            await task
    finally:
        turn_changes.reset(token)
    assert server.config.live.enabled is True
    assert entries(server)[0]["how"] == "a spoken request, approved in the window"
    assert server.config.live.app_mode == "only" and server.config.live.only_apps == []


@pytest.mark.asyncio
async def test_the_spoken_answer_says_when_live_is_on_and_reads_nothing(server):
    from pilot.personal import spoken_settings as table

    server.config.live.app_mode = ""
    assert await server._settings_request("be my live companion") == table.LIVE_NOT_CHOSEN
    server.config.live.app_mode = "only"
    assert await server._settings_request("be my live companion") == table.LIVE_LIST_EMPTY
    server.config.live.app_mode = "??"
    assert await server._settings_request("be my live companion") == table.LIVE_SETTING_BROKEN
    server.config.live.app_mode = "except"
    assert await server._settings_request("be my live companion") == table.LIVE_ON
    for said in (table.LIVE_NOT_CHOSEN, table.LIVE_LIST_EMPTY, table.LIVE_SETTING_BROKEN):
        assert len(said.split()) <= 25


def clocked(tmp_path):
    return ConsentRecord(tmp_path / "r.jsonl", now=lambda: datetime(2026, 12, 24, 14, 2, tzinfo=timezone.utc))


def test_carried_over_once_then_edits_made_while_off(tmp_path):
    record = clocked(tmp_path)
    assert record.start(Reading()) is None  # Live is off and nothing is chosen: nothing to write down
    on = Reading(live=True, mode="except", excluded=("Slack",))
    first = record.start(on, carried_over=True)
    assert first["how"] == "carried over from before this version" and first["at"] == "2026-12-24T14:02:00+00:00"
    assert record.start(on, carried_over=True) is None and record.count() == 1  # the next start adds nothing
    edited = record.start(Reading(live=True, mode="only", only=("Code",), excluded=("Slack",)))
    assert edited["how"] == "an edit of the settings file, found at start"
    assert [item["what"] for item in edited["changed"]] == ["mode changed", "app added"]


def test_after_a_clear_live_that_is_on_is_not_called_carried_over(tmp_path):
    entry = clocked(tmp_path).start(Reading(live=True, mode="only", only=("Code",)))
    assert entry["how"] == "already set when this record began"


def test_a_line_cut_short_is_passed_over_and_the_next_one_is_whole(tmp_path):
    record = clocked(tmp_path)
    record.add(Reading(), Reading(live=True), record_module.BY_CLICK)
    with open(record.path, "ab") as file:
        file.write(b'{"at": "2026')
    record.add(Reading(live=True), Reading(), record_module.BY_CLICK)
    assert [entry["live"] for entry in record.list()] == ["off", "on"]
    assert json.loads(record.path.read_text(encoding="utf-8").splitlines()[0])["changed"] == [
        {"what": "live turned on"}
    ]


def test_what_only_narrows():
    on = Reading(live=True, mode="only", only=("A", "B"), excluded=("S",))
    assert only_narrows(on, Reading()) and only_narrows(on, Reading(live=True, mode="only", only=("A",)))
    assert not only_narrows(on, Reading(live=True, mode="except", excluded=("S",)))
    assert not only_narrows(Reading(live=True, mode="only", only=("A",)), on)
    assert changes(on, on) == []


@pytest.mark.asyncio
async def test_a_change_that_cannot_be_written_down_is_undone_unless_it_reads_less(server, monkeypatch):
    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(ConsentRecord, "add", full)
    only(server, "Notepad")
    reply = await save(server, only_apps=["Notepad", "Code"])
    assert reply["status"] == "error" and "nothing was changed" in reply["message"]
    assert server.config.live.only_apps == ["Notepad"]
    assert (await save(server, enabled=False))["status"] == "ok" and server.config.live.enabled is False


@pytest.mark.asyncio
async def test_an_edit_of_the_file_while_running_is_written_down(server, monkeypatch):
    def edited():
        server.config.live.app_mode = "only"
        return True

    server.config.live.app_mode = "except"
    monkeypatch.setattr(server.config, "reload_if_edited", edited, raising=False)
    assert server._adopt_edited_config()
    assert entries(server)[0]["how"] == "an edit of the settings file"


def test_a_settings_file_that_cannot_be_read_writes_nothing_at_start(server):
    server.config._load_errors = ["config.toml could not be read (x)."]
    server._begin_live_record()
    assert entries(server) == []


# ── Your data ──


@pytest.mark.asyncio
async def test_your_data_counts_exports_and_clears_the_record(server, tmp_path):
    from pilot.workflows import privacy

    await save(server, ocr_fallback=True)
    rows = (await server._handle_privacy_inventory({}, MagicMock()))["stores"]
    row = next(row for row in rows if row["key"] == "live_consent")
    assert row["items"] == 1 and row["bytes"] > 0

    out = tmp_path / "out"
    backup = privacy.create_backup(tmp_path, out)
    import zipfile

    with zipfile.ZipFile(backup) as archive:
        assert b"screen reading turned on" in archive.read("live_consent.jsonl")

    await server._handle_privacy_clear({"key": "live_consent"}, MagicMock())
    asked = server.dialog.asked[-1][0]
    assert asked["target"] == "Delete What Heliox may read, and when you agreed" and "1 item" in asked["description"]
    assert entries(server) == [] and server.config.live.ocr_fallback is True  # the setting itself is not touched

    restored = privacy.restore_backup(tmp_path, out, backup.name)
    assert any("this computer keeps its own record" in line for line in restored) and entries(server) == []


# ── what the window is told ──


@pytest.mark.asyncio
async def test_the_window_learns_the_choice_the_problem_and_whether_apps_can_be_named(server, monkeypatch):
    from pilot.system import window_picture

    monkeypatch.setattr(window_picture, "app_behind_heliox", lambda: "Code")
    monkeypatch.setattr(window_picture, "available", lambda: False)
    monkeypatch.setattr(window_picture, "knows_windows", lambda: True)
    server.config.live.app_mode = "??"
    status = await server._handle_live_status({}, MagicMock())
    assert status["app_access"] == {
        "mode": "??", "problem": "unknown_mode", "reads_nothing": True, "reads_front_window_picture": False,
        "knows_windows": True,
    }  # fmt: skip
    unread = await server._handle_live_status({"check_names": True}, MagicMock())
    assert "names_front_app" not in unread["app_access"]  # nothing may be read, so the window in front is not asked
    server.config.live.app_mode = "except"
    assert (await server._handle_live_status({"check_names": True}, MagicMock()))["app_access"]["names_front_app"]
    server.front.update(app="Unknown", title="Unknown")
    status = await server._handle_live_status({"check_names": True}, MagicMock())
    assert status["app_access"]["names_front_app"] is False and status["last_app"] == ""
    server.config.live.enabled = False
    assert (await server._handle_live_status({"front": True}, MagicMock()))["last_app"] == "Code"
    assert (await server._handle_live_status({}, MagicMock()))["last_app"] == ""  # looked up only when asked


def test_the_app_behind_heliox_and_quartz_windows():
    from pilot.system.window_picture import first_other_app, macos_rows

    rows = [("heliox-os", "Heliox-OS"), ("explorer", "Program Manager"), ("Code", "x.py"), ("Slack", "general")]
    assert first_other_app(rows) == "Code" and first_other_app(rows[:2]) == ""
    windows = [
        {"kCGWindowLayer": 25, "kCGWindowOwnerName": "Control Centre"},
        {"kCGWindowLayer": 0, "kCGWindowAlpha": 0.0, "kCGWindowOwnerName": "Ghost"},
        {"kCGWindowLayer": 0, "kCGWindowOwnerName": "Notes", "kCGWindowName": None},
    ]
    assert macos_rows(windows) == [("Notes", "")]


def test_the_picture_is_not_taken_when_the_window_is_refused(monkeypatch):
    from pilot.live import focused_text_macos
    from pilot.system import window_picture

    windows = [{"kCGWindowLayer": 0, "kCGWindowOwnerName": "Slack", "kCGWindowName": "general", "kCGWindowNumber": 7}]
    monkeypatch.setattr(focused_text_macos, "window_list", lambda: windows)
    asked = []
    assert window_picture._macos_picture(lambda app, title: asked.append((app, title)) or True) is None
    assert asked == [("Slack", "general")]


@pytest.mark.asyncio
async def test_reading_a_picture_does_not_capture_the_screen(monkeypatch):
    from pilot.system import vision

    monkeypatch.setattr(vision, "_capture_screenshot_bytes", AsyncMock(side_effect=AssertionError("captured")))
    monkeypatch.setattr(vision, "CURRENT_PLATFORM", None)
    monkeypatch.setattr(vision, "_ocr_tesseract_cli", AsyncMock(return_value="hello"))
    assert await vision.screen_ocr(picture=b"png") == "hello"
