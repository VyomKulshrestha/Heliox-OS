"""One answer to "may Heliox read this app now?", and what holds because of it: the pixels, the text and the window
title of an app Heliox never reads reach no reader and no model, on Windows, macOS and Linux. Made-up windows only."""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pilot.agents import screen_vision
from pilot.agents.screen_vision import ScreenState, ScreenVisionAgent
from pilot.config import PilotConfig
from pilot.live.focused_text_policy import AppAccess
from pilot.system import vision, window_picture
from pilot.system.screen_pace import ScreenPace, Signs

# The functions themselves: under tests a made-up window stands in for them (conftest._no_real_windows).
VISIBLE_WINDOWS, FRONT_PICTURE = window_picture.visible_windows, window_picture.front_window_picture

VAULT = ("KeePassXC", "Jordan's vault - KeePassXC")
SECRET = "Jordan"


@pytest.fixture
def screen(monkeypatch):
    """The windows on a made-up screen, front to back, and which way this system can picture them."""
    windows = [("Editor", "Notes")]
    monkeypatch.setattr(screen_vision, "_get_active_window", lambda: windows[0])
    monkeypatch.setattr(window_picture, "visible_windows", lambda: list(windows))
    return windows


@pytest.fixture
def ocr(monkeypatch):
    """What was read: a window's own picture, or None for the whole screen."""
    seen: list[bytes | None] = []

    async def read(*_args, picture=None, **_kwargs):
        seen.append(picture)
        return "error: port in use"

    monkeypatch.setattr(vision, "screen_ocr", read)
    return seen


def linux(monkeypatch, *, x11: bool = True) -> None:
    monkeypatch.setattr(window_picture, "available", lambda: False)
    monkeypatch.setattr(window_picture, "knows_windows", lambda: x11)
    if not x11:
        monkeypatch.setattr(window_picture, "visible_windows", lambda: None)


def agent_for(access: AppAccess) -> ScreenVisionAgent:
    pace = ScreenPace(Signs(), access=lambda: access)
    agent = ScreenVisionAgent(pace=pace)
    agent._running = True
    return agent


def with_feature(agent: ScreenVisionAgent) -> AsyncMock:
    async def capture():
        agent._current_world_embedding, agent._current_screen_bounds = [0.5] * 256, (0, 0, 800, 600)
        return "picture"

    agent._capture_screenshot_hash = AsyncMock(side_effect=capture)
    return agent._capture_screenshot_hash


# ── one answer for every reader ──


@pytest.mark.parametrize("app", ["Unknown", "", "ApplicationFrameHost"])
def test_an_app_that_cannot_be_named_is_refused_in_both_modes(app):
    for access in (AppAccess(), AppAccess(mode="only", only=(app,)), AppAccess(mode="", excluded=("Slack",))):
        assert access.refuses(app, "Something") and access.refuses(app, "")


def test_the_daemon_gives_every_reader_the_same_answer():
    from pilot.server import PilotServer

    source = inspect.getsource(PilotServer)
    assert "ScreenPace(access=self._app_access)" in source
    # Supervision, the timeline, the focus heads-up and app reminders take the same function; nothing else in the
    # daemon applies the list by itself.
    assert source.count("access=self._app_access") == 5 and "never_read(" not in source


def test_the_pace_follows_the_mode_and_both_lists():
    chosen = [AppAccess(excluded=("Slack",))]
    pace = ScreenPace(Signs(), access=lambda: chosen[0])
    assert pace.refuses("Slack", "general") and not pace.refuses("Editor", "Notes")
    chosen[0] = AppAccess(mode="only", only=("Editor",), excluded=("Slack",))
    assert pace.refuses("Browser", "News") and not pace.refuses("Editor", "Notes")
    assert (
        pace.refuses(*VAULT) and pace.never(*VAULT) and pace.never("Slack", "x") and not pace.never("Browser", "News")
    )
    chosen[0] = AppAccess(mode="only")
    assert pace.refuses("Editor", "Notes")


@pytest.mark.asyncio
async def test_with_nothing_readable_in_front_no_picture_is_taken(screen):
    agent = agent_for(AppAccess(mode="only", only=("Spreadsheet",)))
    taken = with_feature(agent)
    state = await agent._capture_state(agent._refuses)
    assert (state.active_app, state.active_window_title, state.world_embedding) == ("", "", [])
    taken.assert_not_awaited()


# ── the text on the screen ──


def reader(access: AppAccess, only: bool = False):
    async def read(picture):
        return await vision.screen_ocr(picture=picture)

    return window_picture.read_by_itself(access.refuses, read, whole_screen=not only)


@pytest.mark.asyncio
async def test_windows_and_macos_read_the_front_window_alone_in_both_modes(screen, ocr, monkeypatch):
    monkeypatch.setattr(window_picture, "available", lambda: True)
    monkeypatch.setattr(
        window_picture, "front_window_picture", lambda refuses: None if refuses(*screen[0]) else b"the front window"
    )
    screen.append(VAULT)  # beside the window in front
    assert await reader(AppAccess()) and await reader(AppAccess(mode="only", only=("Editor",)), only=True)
    assert ocr == [b"the front window"] * 2
    screen.reverse()
    assert await reader(AppAccess()) == "" and len(ocr) == 2


@pytest.mark.asyncio
async def test_x11_reads_the_screen_only_while_nothing_refused_is_on_it(screen, ocr, monkeypatch):
    linux(monkeypatch)
    access = AppAccess(excluded=("Slack",))
    assert await reader(access) and ocr == [None]
    for beside in (VAULT, ("Slack", "general"), ("", "no name")):
        screen[1:] = [beside]
        assert await reader(access) == "" and ocr == [None]
    screen[1:] = []
    assert await reader(AppAccess(mode="only", only=("Editor",)), only=True) == "" and ocr == [None]


@pytest.mark.asyncio
async def test_x11_drops_what_was_read_while_a_refused_window_opened(screen, monkeypatch):
    linux(monkeypatch)

    async def read(_picture):
        screen.append(VAULT)
        return "a password"

    assert await window_picture.read_by_itself(AppAccess().refuses, read, whole_screen=True) == ""


@pytest.mark.asyncio
async def test_wayland_reads_no_screen_by_itself(ocr, monkeypatch):
    linux(monkeypatch, x11=False)
    assert await reader(AppAccess()) == "" and ocr == []


@pytest.mark.asyncio
@pytest.mark.parametrize("system", ["one window", "x11", "wayland"])
async def test_live_and_supervision_never_read_a_never_read_window_beside_the_front_one(
    system, screen, ocr, monkeypatch
):
    from pilot.agents import user_supervision
    from pilot.agents.user_supervision import UserSupervisionEngine
    from pilot.server import PilotServer

    if system == "one window":
        monkeypatch.setattr(window_picture, "available", lambda: True)
    else:
        linux(monkeypatch, x11=system == "x11")
    screen.append(VAULT)
    config = PilotConfig()
    config.live.enabled = config.live.ocr_fallback = True
    config.live.read_focused_text = False
    config.live.app_mode = "except"
    config.supervision.enabled = True
    config.supervision.keyboard_mouse_hook_enabled = config.supervision.cognitive_coaching_enabled = False
    server = PilotServer(config)
    await server._live_observe()
    monkeypatch.setattr(user_supervision, "screen_ocr", vision.screen_ocr)
    engine = UserSupervisionEngine(
        config, MagicMock(), MagicMock(), MagicMock(), access=server._app_access, front=lambda: screen[0]
    )
    await engine.tick()
    assert ocr == ([b"one window"] * 2 if system == "one window" else [])


@pytest.mark.asyncio
async def test_a_task_reads_the_front_window_alone_while_a_never_read_app_is_on_the_screen(screen, ocr, monkeypatch):
    agent = agent_for(AppAccess(mode="only", only=("Spreadsheet",)))
    monkeypatch.setattr(window_picture, "knows_windows", lambda: True)
    assert await agent.read_visible_text_now() and ocr == [None]  # a step is held to the "never" list, not the mode
    screen.append(VAULT)
    assert await agent.read_visible_text_now() and ocr == [None, b"one window"]
    monkeypatch.setattr(window_picture, "front_window_picture", lambda _refuses: None)
    assert await agent.read_visible_text_now() == "" and len(ocr) == 2


@pytest.mark.asyncio
async def test_the_reduced_picture_is_passed_on_only_without_a_refused_window_on_the_screen(screen):
    agent = agent_for(AppAccess())
    with_feature(agent)
    agent.get_context().add(await agent._capture_state(agent._refuses))
    assert agent.get_world_observation()["latent_embedding"] == [0.5] * 256
    screen.append(VAULT)
    for state in (await agent._capture_state(agent._refuses), await agent.observe_now()):
        assert state.screen_hash == "picture" and state.world_embedding == [] and state.screen_bounds is None
    assert agent.get_world_observation() is None
    agent._sync_world_feature = MagicMock(return_value={"embedding": [0.5]})
    assert await agent.capture_world_feature_now() is None
    agent._sync_world_feature.assert_not_called()
    screen.pop()
    assert await agent.capture_world_feature_now() == {"embedding": [0.5]}


# ── the title ──


@pytest.mark.asyncio
async def test_a_password_managers_title_reaches_no_planner_context(screen):
    agent = agent_for(AppAccess())
    taken = with_feature(agent)
    screen[:] = [VAULT]
    agent.get_context().add(await agent._capture_state(agent._refuses))
    assert SECRET not in agent.get_context_for_planner() + agent.get_recent_text_context()
    state = await agent.observe_now()  # a task looks at the app it acts in: the name and nothing else
    assert (state.active_app, state.active_window_title) == ("KeePassXC", "")
    taken.assert_not_awaited()
    assert SECRET not in agent.get_context_for_planner() + agent.get_recent_text_context()


def test_a_title_seen_before_its_app_was_listed_is_left_out_afterwards():
    chosen = [AppAccess()]
    agent = ScreenVisionAgent(pace=ScreenPace(Signs(), access=lambda: chosen[0]))
    agent.get_context().add(ScreenState(active_app="Ledger", active_window_title="Jordan 2026", description="Jordan"))
    assert SECRET in agent.get_context_for_planner()
    chosen[0] = AppAccess(excluded=("ledger.exe",))
    assert SECRET not in agent.get_context_for_planner() and "Ledger" not in agent.get_context_for_planner()


@pytest.mark.asyncio
async def test_a_password_managers_title_reaches_neither_the_task_loop_nor_the_talk_model(
    screen, monkeypatch, tmp_path
):
    from pilot.agents.autonomous import AutonomousExecutor
    from pilot.conversation import adapters
    from pilot.workflows.activity_timeline import ActivityTimeline

    screen[:] = [VAULT]
    agent = agent_for(AppAccess())
    with_feature(agent)
    loop = SimpleNamespace(_screen_vision=agent, _accessibility_observer=None)
    assert SECRET not in " ".join(await AutonomousExecutor._observe_screen_context(loop))

    config = PilotConfig()
    config.live.app_mode = "except"
    monkeypatch.setattr(adapters, "_active_window", lambda: screen[0])
    focus = await adapters.FocusSource(SimpleNamespace(_live=None, config=config)).focus()
    assert focus.title == VAULT[1]  # what the system says; the gate below is what the model gets
    for chosen in (AppAccess(), AppAccess(mode="only", only=("KeePassXC",))):
        told = adapters.screen_for_model(
            focus, setting="on", model_local=True, excluded_apps=chosen, label=lambda name: name
        )
        assert told is None

    config.timeline.enabled = True
    timeline = ActivityTimeline(tmp_path / "t.db", config=lambda: config.timeline, access=AppAccess)
    timeline.observe(*VAULT, 100.0)
    timeline.observe("Editor", "Notes", 130.0)
    timeline.observe("Editor", "Notes", 140.0)
    assert [span["app"] for span in timeline.spans(0, 1000)] == ["Editor"]
    assert SECRET not in str(timeline.summarize(0, 1000))
    timeline.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("window", [VAULT, ("Ledger", "Jordan 2026"), ("chrome", "Bitwarden - Jordan")])
@pytest.mark.parametrize("mode", ["except", "only"])
async def test_the_answer_without_image_analysis_names_the_app_and_not_its_title(window, mode, screen, monkeypatch):
    from pilot.live import focused_text_policy

    access = AppAccess(mode=mode, only=("Editor",), excluded=("Ledger",))
    monkeypatch.setattr(focused_text_policy, "_excluded_source", lambda: access)

    class NoKeys:
        def __init__(self, *_args):
            raise RuntimeError("no key store here")

    monkeypatch.setattr("pilot.security.vault.KeyVault", NoKeys)
    monkeypatch.setattr(vision.PilotConfig, "load", classmethod(lambda cls: PilotConfig()))
    monkeypatch.setattr(vision, "_capture_screenshot_bytes", AsyncMock(return_value=b"png"))
    monkeypatch.setattr(vision, "_bounded_local_vision", AsyncMock(return_value=None))
    monkeypatch.setattr(vision, "screen_ocr", AsyncMock(return_value="[OCR unavailable: none]"))
    screen[0] = window
    answer = await vision.screen_analyze()
    assert f"Verified foreground application: {window[0]}." in answer and SECRET not in answer
    screen[0] = ("Browser", "Weather")
    assert "Browser — Weather" in await vision.screen_analyze()

    def gone():
        raise RuntimeError("the choice cannot be had")

    monkeypatch.setattr(focused_text_policy, "_excluded_source", gone)
    assert "Weather" not in await vision.screen_analyze()


@pytest.mark.asyncio
@pytest.mark.parametrize("system", ["windows", "macos", "macos without pyobjc", "linux"])
async def test_the_list_of_windows_names_a_never_read_app_without_its_title(system, monkeypatch):
    import json

    from pilot.system import desktop_observe, macos_windows, window_mgr
    from pilot.system.platform_detect import Platform

    rows = [(11, "Editor", "Notes"), (12, *VAULT), (13, "", "Jordan - Bitwarden")]
    kind = {"windows": Platform.WINDOWS, "linux": Platform.LINUX}.get(system, Platform.MACOS)
    monkeypatch.setattr(window_mgr, "CURRENT_PLATFORM", kind)
    quartz = SimpleNamespace(list=lambda: [(app, title) for _pid, app, title in rows])
    monkeypatch.setattr(macos_windows, "available", lambda: None if "without" in system else quartz)
    monkeypatch.setattr(desktop_observe, "process_name", {pid: app for pid, app, _ in rows}.get)

    async def powershell(_script, **_kwargs):
        shown = [{"Id": pid, "ProcessName": app, "MainWindowTitle": title} for pid, app, title in rows]
        return 0, json.dumps(shown), ""

    async def command(args, **_kwargs):
        if args[0] == "osascript":
            assert "every window" not in args[-1]  # titles without an app cannot be checked
            return 0, "Editor, KeePassXC", ""
        assert args == ["wmctrl", "-lp"]
        return 0, "\n".join(f"0x0000000{pid - 10}  0 {pid} host {title}" for pid, _app, title in rows), ""

    monkeypatch.setattr(window_mgr, "run_powershell", powershell)
    monkeypatch.setattr(window_mgr, "run_command", command)
    listed = await window_mgr.window_list()
    assert "Editor" in listed and "KeePassXC" in listed and SECRET not in listed
    if "without" not in system:
        assert "Editor - Notes" in listed and len(listed.splitlines()) == 3


# ── a terminal the system cannot name ──


@pytest.mark.asyncio
async def test_a_terminal_named_by_its_own_shell_is_read_where_the_system_cannot_name_it(screen):
    from pilot.personal.wiring import named_terminal_line

    def line(term):
        latest = lambda: ("zsh:1", SimpleNamespace(line="git push", term=term, shell="zsh"))  # noqa: E731
        return SimpleNamespace(
            _shell_lines_server=SimpleNamespace(listening=True, lines=SimpleNamespace(latest=latest))
        )

    access = AppAccess(excluded=("foot",))
    assert named_terminal_line(line("xterm-kitty"), "Unknown", access).text == "git push"
    for term, app, chosen in (
        ("foot", "Unknown", access),
        ("xterm-256color", "Unknown", access),  # many terminals say this
        ("xterm-kitty", "KeePassXC", access),  # an app with a name was refused for itself
        ("xterm-kitty", "Unknown", AppAccess(mode="only", only=("kitty",))),
    ):
        assert named_terminal_line(line(term), app, chosen) is None


# ── no picture left on disk ──


@pytest.mark.parametrize("system", ["win32", "darwin", "linux"])
def test_without_mss_the_picture_is_gone_after_each_look_and_an_old_one_is_removed(monkeypatch, tmp_path, system):
    import re
    import subprocess
    import tempfile
    from pathlib import Path

    from PIL import Image

    shots, scratch = tmp_path / "screenshots", tmp_path / "scratch"
    shots.mkdir(), scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    monkeypatch.setattr(screen_vision, "sys", SimpleNamespace(platform=system))
    agent = ScreenVisionAgent()
    agent._screenshot_dir = shots
    (shots / "_latest.png").write_bytes(b"left by an earlier version")
    agent.remove_leftover_picture()
    written = []

    def tool(command, **_kwargs):
        assert command[0] == {"win32": "powershell", "darwin": "screencapture", "linux": "scrot"}[system]
        target = re.search(r"Save\('(.+)'\)", command[-1])[1] if system == "win32" else command[-1]
        written.append(Path(target))
        if len(written) == 2:
            raise subprocess.TimeoutExpired(command[0], 5)
        Image.new("RGB", (80, 60), "white").save(target)

    monkeypatch.setattr(subprocess, "run", tool)
    first = agent._sync_fallback_screenshot_hash()
    assert first and agent._sync_fallback_screenshot_hash() == ""
    assert agent._sync_fallback_screenshot_hash() == first
    assert len(written) == 3 and list(shots.iterdir()) == [] and list(scratch.iterdir()) == []


# ── which windows are on the screen ──


@pytest.mark.parametrize(
    ("system", "pictures", "knows", "rows"),
    [
        ("windows", True, True, [("Editor", "")]),
        ("macos", True, True, [("Notes", "")]),
        ("macos without pyobjc", False, False, None),
        ("x11", False, True, [("gedit", "a")]),
        ("wayland", False, False, None),
    ],
)
def test_what_each_system_can_tell(monkeypatch, system, pictures, knows, rows):
    import importlib.util

    from pilot.live import focused_text_macos

    name = {"windows": "win32", "macos": "darwin"}.get(system.split()[0], "linux")
    monkeypatch.setattr(window_picture, "sys", SimpleNamespace(platform=name))
    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: None if "without" in system else object())
    monkeypatch.setattr("pilot.system.portal.wayland_session", lambda *_: system == "wayland")
    quartz = [] if "without" in system else [{"kCGWindowLayer": 0, "kCGWindowOwnerName": "Notes"}]
    monkeypatch.setattr(focused_text_macos, "window_list", lambda: quartz)
    monkeypatch.setattr(window_picture, "_windows_front_to_back", lambda *, untitled: [("Editor", "")])
    monkeypatch.setattr(window_picture, "_x11_windows", lambda: [("gedit", "a")])
    monkeypatch.setattr(window_picture, "_windows_picture", lambda refuses: b"windows")
    monkeypatch.setattr(window_picture, "_macos_picture", lambda refuses: b"macos")
    assert (window_picture.available(), window_picture.knows_windows()) == (pictures, knows)
    assert VISIBLE_WINDOWS() == rows
    picture = FRONT_PICTURE(lambda _app, _title: False)
    assert picture == ({"win32": b"windows", "darwin": b"macos"}.get(name))


@pytest.mark.parametrize(
    "app",
    ["KeePassXC", "keepassxc", "1Password.exe", "1password", "Bitwarden", "Keychain Access", "Passwords",
     "org.gnome.seahorse.Application", "kwalletmanager5"],
)  # fmt: skip
def test_password_stores_by_the_names_each_system_gives_them(app):
    for access in (AppAccess(), AppAccess(mode="only", only=(app,))):
        assert access.refuses(app, "") and access.never(app, "")


def test_quartz_windows_with_panels_and_without_the_menu_bars_icons():
    windows = [
        {"kCGWindowLayer": 25, "kCGWindowOwnerName": "1Password"},  # its icon in the menu bar
        {"kCGWindowLayer": 3, "kCGWindowOwnerName": "Bitwarden", "kCGWindowName": "Fill"},
        {"kCGWindowLayer": 0, "kCGWindowAlpha": 0.0, "kCGWindowOwnerName": "Ghost"},
        {"kCGWindowLayer": 0, "kCGWindowOwnerName": "Notes"},
        {"kCGWindowLayer": -2147483623, "kCGWindowOwnerName": "Finder"},
    ]
    assert window_picture._macos_on_screen(windows) == [("Bitwarden", "Fill"), ("Notes", "")]


class XWindow:
    def __init__(self, number=0, shown=True, **props):
        self.number, self.props, self.shown, self.children = number, props, shown, []

    def get_full_property(self, atom, _kind):
        return SimpleNamespace(value=self.props[atom]) if atom in self.props else None

    def query_tree(self):
        return self

    def get_attributes(self):
        return SimpleNamespace(map_state=2 if self.shown else 0)


def x_display(root, *windows):
    by_number = {window.number: window for window in windows}
    return SimpleNamespace(
        screen=lambda: SimpleNamespace(root=root),
        intern_atom=lambda name: name,
        create_resource_object=lambda _kind, number: by_number[number],
    )


def test_x11_windows_from_the_window_managers_list_or_the_root():
    vault = XWindow(1, WM_CLASS=b"keepassxc\0KeePassXC\0", _NET_WM_NAME=b"vault", _NET_WM_PID=[7])
    minimised = XWindow(2, WM_CLASS=b"slack\0Slack\0", _NET_WM_STATE=["_NET_WM_STATE_HIDDEN"])
    elsewhere = XWindow(3, WM_CLASS=b"mail\0Mail\0", _NET_WM_DESKTOP=[1])
    everywhere = XWindow(4, WM_NAME=b"no name", _NET_WM_DESKTOP=[0xFFFFFFFF])
    windows = (vault, minimised, elsewhere, everywhere)
    root = XWindow(_NET_CLIENT_LIST=[1, 2, 3, 4], _NET_CURRENT_DESKTOP=[0], _NET_SUPPORTING_WM_CHECK=[9])
    rows = window_picture.x11_rows(x_display(root, *windows), comm=lambda pid: f"proc{pid}")
    assert rows == [("keepassxc", "vault"), ("KeePassXC", "vault"), ("proc7", "vault"), ("", "no name")]
    del root.props["_NET_CLIENT_LIST"]
    assert window_picture.x11_rows(x_display(root, *windows)) is None  # a window manager that keeps no list
    bare = XWindow()
    bare.children = [vault, XWindow(5, shown=False, WM_CLASS=b"a\0b\0")]
    assert [app for app, _ in window_picture.x11_rows(x_display(bare), comm=lambda _pid: "")] == [
        "keepassxc",
        "KeePassXC",
    ]


# ── the app in front changes between the check and the end of the read ──

BEFORE, LISTED = ("Editor", "Notes"), ("Ledger", "Jordan 2026")
MODES = [
    AppAccess(excluded=("Ledger",)),
    AppAccess(mode="only", only=("Editor", "Browser"), excluded=("Ledger",)),
]
MOVES = [(LISTED, False), (("Unknown", ""), False), (VAULT, False), (("Browser", "News"), True), (BEFORE, True)]


def config_for(access: AppAccess) -> PilotConfig:
    config = PilotConfig()
    config.live.enabled = True
    config.live.app_mode, config.live.only_apps = access.mode, list(access.only)
    config.timeline.excluded_apps = list(access.excluded)
    return config


@pytest.mark.asyncio
@pytest.mark.parametrize("access", MODES, ids=["except", "only"])
@pytest.mark.parametrize(("after", "kept"), MOVES)
@pytest.mark.parametrize("reader", ["field", "terminal line", "ocr"])
async def test_what_live_read_is_dropped_when_a_refused_app_came_to_the_front(
    reader, after, kept, access, screen, monkeypatch
):
    from pilot.live.focused_text_policy import FIELD, FocusedText
    from pilot.personal import wiring
    from pilot.server import PilotServer
    from pilot.system import desktop_observe
    from pilot.system.screen_pace import WordChange

    monkeypatch.setattr(window_picture, "available", lambda: True)
    monkeypatch.setattr(desktop_observe, "process_name", lambda _pid: "Editor")
    server = PilotServer(config_for(access))
    server._live_ocr_pace, server._live_ocr_words = ScreenPace(Signs()).loop(), WordChange()
    server.config.live.read_focused_text = reader == "field"
    server.config.live.ocr_fallback = reader == "ocr"

    def moves():
        screen[0] = after

    async def field():
        moves()
        return FocusedText("typed", "Edit", 7, False, True, FIELD, "f1")

    async def ocr(picture=None):
        moves()
        return "error: port in use"

    line = SimpleNamespace(line="git push", term="Editor", shell="zsh")
    if reader == "terminal line":

        def latest():
            moves()
            return "zsh:1", line

        server._shell_lines_server = SimpleNamespace(listening=True, lines=SimpleNamespace(latest=latest))
    server._live_reader = SimpleNamespace(read=field)
    noted = MagicMock()
    monkeypatch.setattr(wiring, "live_blind_note", noted)
    monkeypatch.setattr(vision, "screen_ocr", ocr)
    found = await server._live_observe()
    assert (found is not None) is kept
    if reader == "field":
        assert noted.called is kept
    if reader == "ocr":
        assert (server._live_ocr_words._words is not None) is kept  # not even its words' hashes stay


@pytest.mark.asyncio
@pytest.mark.parametrize("access", MODES, ids=["except", "only"])
async def test_a_field_of_a_never_read_app_is_dropped_though_the_person_is_back_already(access, screen, monkeypatch):
    from pilot.live.focused_text_policy import FIELD, FocusedText
    from pilot.server import PilotServer
    from pilot.system import desktop_observe

    server = PilotServer(config_for(access))
    names = {7: "Editor.exe", 8: "KeePassXC.exe", 9: "Ledger"}
    monkeypatch.setattr(desktop_observe, "process_name", names.get)
    for pid in names:
        read = AsyncMock(return_value=FocusedText("typed", "Edit", pid, False, True, FIELD, "f1"))
        server._live_reader = SimpleNamespace(read=read)
        assert (await server._live_observe() is not None) is (pid == 7)


@pytest.mark.asyncio
async def test_a_line_from_a_listed_terminal_is_not_read_while_another_app_is_in_front(screen):
    from pilot.server import PilotServer

    server = PilotServer(config_for(AppAccess(excluded=("kitty",))))
    server.config.live.read_focused_text = False
    line = SimpleNamespace(line="git push", term="xterm-kitty", shell="zsh")
    server._shell_lines_server = SimpleNamespace(listening=True, lines=SimpleNamespace(latest=lambda: ("zsh:1", line)))
    assert await server._live_observe() is None
    server.config.timeline.excluded_apps = []
    assert (await server._live_observe()).text == "git push"


@pytest.mark.asyncio
@pytest.mark.parametrize(("after", "kept"), [(("Unknown", ""), True), (BEFORE, True), (VAULT, False), (LISTED, False)])
async def test_a_line_from_a_terminal_without_a_name_is_dropped_when_a_refused_app_came_to_the_front(
    after, kept, screen
):
    from pilot.server import PilotServer

    screen[0] = ("Unknown", "Unknown")
    server = PilotServer(config_for(MODES[0]))
    line = SimpleNamespace(line="git push", term="xterm-kitty", shell="zsh")

    def latest():
        screen[0] = after
        return "zsh:1", line

    server._shell_lines_server = SimpleNamespace(listening=True, lines=SimpleNamespace(latest=latest))
    assert (await server._live_observe() is not None) is kept


@pytest.mark.asyncio
@pytest.mark.parametrize("access", MODES, ids=["except", "only"])
@pytest.mark.parametrize(("after", "kept"), MOVES)
@pytest.mark.parametrize("reader", ["screen", "keys"])
async def test_what_supervision_read_is_dropped_when_a_refused_app_came_to_the_front(
    reader, after, kept, access, screen, monkeypatch
):
    from pilot.agents import user_supervision
    from pilot.agents.user_supervision import UserSupervisionEngine
    from pilot.system.input_hook import InputActivitySnapshot

    config = config_for(access)
    config.supervision.enabled = True
    config.supervision.keyboard_mouse_hook_enabled = reader == "keys"

    def moves(*_args):
        screen[0] = after

    async def ocr(**_kwargs):
        moves()
        return "rm -rf /"

    monkeypatch.setattr(user_supervision, "screen_ocr", ocr)
    hook, engine = MagicMock(), MagicMock()
    hook.snapshot.side_effect = lambda: moves() or InputActivitySnapshot(1.0, 1.0, "rm_rf_root", True)
    engine.predict_cognitive_state = AsyncMock(
        return_value=SimpleNamespace(stress_level=0.0, cognitive_load=0.0, to_dict=dict)
    )
    vision_agent = MagicMock()
    vision_agent.get_context.return_value.current.return_value = None
    supervision = UserSupervisionEngine(
        config, engine, vision_agent, hook,
        access=lambda: access, front=lambda: screen[0], picture=lambda _refuses: b"one window",
    )  # fmt: skip
    if reader == "keys":
        supervision._last_ocr_check = float("inf")  # the keys alone
        kept = kept and access.mode != "only"  # in that mode no keys are read
    found = (await supervision.tick())["signals"]
    assert bool(found) is kept
    if reader == "keys":
        assert engine.record_input_dynamics.called is kept
    elif not kept:
        engine.predict_cognitive_state.assert_not_awaited()  # nothing reached the model


@pytest.mark.asyncio
@pytest.mark.parametrize("access", MODES, ids=["except", "only"])
@pytest.mark.parametrize(("after", "kept"), MOVES)
async def test_a_picture_taken_while_a_refused_app_came_to_the_front_leaves_nothing(after, kept, access, screen):
    agent = agent_for(access)
    agent._last_hash, agent._last_frame_array = "before", "the frame before"

    async def capture():
        screen[0] = after
        agent._last_hash = agent._last_frame_array = "of this picture"
        agent._current_world_embedding, agent._current_screen_bounds = [0.5] * 256, (0, 0, 8, 6)
        return "of this picture"

    agent._capture_screenshot_hash = capture
    state = await agent._capture_state(agent._refuses)
    assert (state.active_app, state.active_window_title) == (BEFORE if kept else ("", ""))
    assert bool(state.screen_hash) is bool(state.world_embedding) is kept
    assert agent._last_frame_array == ("of this picture" if kept else "the frame before")
    assert agent._last_hash == ("of this picture" if kept else "before")
    assert bool(agent._current_world_embedding) is kept


@pytest.mark.asyncio
@pytest.mark.parametrize("access", MODES, ids=["except", "only"])
async def test_a_tasks_look_and_its_text_are_dropped_when_a_never_read_app_came_to_the_front(
    access, screen, monkeypatch
):
    agent = agent_for(access)

    async def capture():
        screen[0] = VAULT
        return "picture"

    agent._capture_screenshot_hash = capture
    state = await agent.observe_now()
    assert (state.active_app, state.active_window_title, state.screen_hash) == ("KeePassXC", "", "")
    screen[0] = BEFORE

    async def ocr(picture=None):
        screen[0] = VAULT
        return "a password"

    monkeypatch.setattr(vision, "screen_ocr", ocr)
    assert await agent.read_visible_text_now() == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("access", MODES, ids=["except", "only"])
@pytest.mark.parametrize(("after", "kept"), MOVES)
async def test_a_recordings_sample_is_dropped_when_a_refused_app_came_to_the_front(
    after, kept, access, screen, tmp_path
):
    from pilot.workflows.recorded_workflows import RecordedWorkflowStore

    samples = []

    async def feature():
        samples.append(1)
        screen[0] = after
        return {"embedding": [0.5] * 256, "left": 0, "top": 0, "width": 8, "height": 6}

    pace = ScreenPace(Signs(), access=lambda: access, front_window=lambda: screen[0])
    store = RecordedWorkflowStore(tmp_path / "r.enc", capture_feature=feature, pace=pace)
    store._active = {"id": "one"}
    real, seen = pace.refused_now, []

    async def refused_now():
        answer = await real()
        seen.append(answer)
        return answer

    pace.refused_now = refused_now
    task = asyncio.ensure_future(store._sample_manual_visual("one"))
    for _ in range(500):
        if seen:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0)
    with store._session_lock:
        found = store._manual_feature
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert samples and seen[0] is not kept and (found is not None) is kept
