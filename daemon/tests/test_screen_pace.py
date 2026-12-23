"""When Heliox looks at the screen by itself (pilot.system.screen_pace). Fake signs, a counted clock and made-up
frames: nothing here reads the real screen, the real input or the real session."""

from __future__ import annotations

import asyncio
import re
import sys
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pilot.agents import screen_vision, user_supervision
from pilot.agents.screen_vision import ScreenVisionAgent
from pilot.config import PilotConfig
from pilot.live.engine import PERCEIVE_EVERY_SECONDS, TICK_SECONDS, LiveCompanion, Observation
from pilot.live.focused_text_policy import AppAccess
from pilot.system import screen_pace
from pilot.system.screen_pace import DISPLAY_OFF, LOCKED, LinuxSigns, MacSigns, ScreenPace, Signs, WordChange

HOUR = 3600.0
VISION, LIVE, LIVE_OCR, SUPERVISION, RECORDING = 3.0, PERCEIVE_EVERY_SECONDS, 5.0, 8.0, 0.2


@pytest.fixture(autouse=True)
def signs_read_in_place(monkeypatch):
    """The fake signs answer at once, so they are read without a thread and hours of counted time pass quickly."""

    async def here(function, *args):
        return function(*args)

    monkeypatch.setattr(screen_pace, "asyncio", with_(to_thread=here))


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeSigns(Signs):
    """A computer whose last input was at ``input_at`` (None: it does not say)."""

    def __init__(self, clock: Clock, *, input_at: float | None = 1000.0, battery: bool | None = False) -> None:
        self.clock, self.input_at, self.battery = clock, input_at, battery
        self.window: object | None = 1
        self.lock: bool | None = False
        self.off: bool | None = False

    def idle_seconds(self):
        return None if self.input_at is None else self.clock() - self.input_at

    def front(self):
        return self.window

    def locked(self):
        return self.lock

    def display_off(self):
        return self.off

    def on_battery(self):
        return self.battery


def rig(**kwargs):
    clock = Clock()
    signs = FakeSigns(clock, **kwargs)
    return clock, signs, ScreenPace(signs, clock=clock, front_window=lambda: ("Editor", "Notes"))


async def looks(pace, clock, base, seconds, *, most=None, changed=lambda: False, each=None) -> list[float]:
    """Run one loop over ``seconds`` of counted time and return when it looked (from the start)."""
    start, found = clock(), []
    while clock() - start < seconds:
        if each is not None:
            each(clock() - start)
        if await pace.due(base, most):
            found.append(round(clock() - start, 3))
            pace.looked(changed())
        clock.now += min(pace.nap(base, most), seconds)
    return found


def gaps(times):
    return [round(b - a, 3) for a, b in zip(times, times[1:], strict=False)]


# ── slowing down ──


@pytest.mark.asyncio
async def test_unchanged_looks_grow_in_steps_to_the_ceiling():
    clock, _signs, shared = rig()
    found = gaps(await looks(shared.loop(), clock, VISION, 300))
    assert found[:20] == [3.0] * 20  # the first minute without input is as it was
    assert found[20:26] == [6.0, 12.0, 24.0, 30.0, 30.0, 30.0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base", "kwargs", "ceiling"),
    [
        (VISION, {}, 30.0),
        (VISION, {"battery": True}, 60.0),
        (VISION, {"battery": None}, 30.0),
        (VISION, {"input_at": None}, 12.0),
        (VISION, {"input_at": None, "battery": True}, 12.0),
        (LIVE_OCR, {}, 50.0),
        (LIVE_OCR, {"battery": True}, 60.0),
        (LIVE_OCR, {"input_at": None}, 20.0),
        (SUPERVISION, {}, 60.0),
        (SUPERVISION, {"battery": True}, 60.0),
        (SUPERVISION, {"input_at": None}, 32.0),
        (60.0, {}, 60.0),  # a person who set a minute gets a minute, never more
    ],
)
async def test_the_ceiling(base, kwargs, ceiling):
    clock, _signs, shared = rig(**kwargs)
    found = gaps(await looks(shared.loop(), clock, base, HOUR))
    assert max(found) == found[-1] == ceiling


@pytest.mark.asyncio
async def test_lives_field_read_slows_down_only_where_the_system_gives_an_idle_time():
    for kwargs, ceiling in (({}, 6.0), ({"battery": True}, 12.0), ({"input_at": None}, 0.6)):
        clock, _signs, shared = rig(**kwargs)
        assert max(gaps(await looks(shared.loop(needs_sign=True), clock, LIVE, HOUR))) == ceiling


@pytest.mark.asyncio
async def test_an_active_person_gets_todays_interval_look_for_look():
    for base in (VISION, LIVE, LIVE_OCR, SUPERVISION, RECORDING):
        clock, signs, shared = rig()

        def typing(_at, signs=signs, clock=clock):
            if clock() - signs.input_at >= 20:  # something typed or moved every twenty seconds
                signs.input_at = clock()

        found = await looks(shared.loop(needs_sign=base == LIVE), clock, base, 600, each=typing)
        assert set(gaps(found)) == {base}


@pytest.mark.asyncio
async def test_a_screen_that_keeps_changing_keeps_the_fast_interval():
    clock, _signs, shared = rig()
    assert set(gaps(await looks(shared.loop(), clock, VISION, 600, changed=lambda: True))) == {VISION}


# ── coming back ──


@pytest.mark.asyncio
@pytest.mark.parametrize("sign", ["input", "window", "request"])
async def test_each_sign_brings_the_next_look_forward(sign):
    clock, signs, shared = rig()
    pace = shared.loop()
    await looks(pace, clock, VISION, 400)
    assert pace.interval(VISION) == 30.0
    # Straight after a look, with half a minute to go, something happens five seconds in.
    while not await pace.due(VISION):
        clock.now += pace.nap(VISION)
    pace.looked(False)

    def happen(at):
        if at == 5.0:
            if sign == "input":
                signs.input_at = clock()
            elif sign == "window":
                signs.window = 2
            else:
                shared.note_activity()

    found = await looks(pace, clock, VISION, 40, each=happen)
    assert found[0] <= 5.0 + screen_pace.SIGN_SECONDS  # before the look that was planned, not after it
    assert set(gaps(found)) == {VISION}


@pytest.mark.asyncio
async def test_typing_seen_by_live_brings_every_loop_back_where_no_idle_time_is_given():
    clock, _signs, shared = rig(input_at=None)
    vision, live = shared.loop(), shared.loop(needs_sign=True)
    await looks(vision, clock, VISION, 300)
    assert vision.slowed
    companion, _seen = live_companion(live, clock, texts := ["Dear Sam"])
    await run_live(companion, clock, 2)
    texts[0] = "Dear Sam, thank you"
    await run_live(companion, clock, 1)
    clock.now += VISION
    assert await vision.due(VISION) and not vision.slowed


# ── nothing to see ──


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "why"), [("lock", LOCKED), ("off", DISPLAY_OFF)])
async def test_no_look_while_locked_or_off_and_the_first_one_soon_after(name, why):
    clock, signs, shared = rig()
    pace = shared.loop()

    def each(at):
        setattr(signs, name, 10 <= at < 500)

    found = await looks(pace, clock, VISION, 520, each=each)
    during = [at for at in found if 10 <= at < 500]
    assert during == []
    assert 500 <= found[len([at for at in found if at < 10])] <= 500 + screen_pace.STOPPED_SECONDS
    assert set(gaps([at for at in found if at >= 500])) == {VISION}  # back at the fast interval
    signs.lock = signs.off = False
    setattr(signs, name, True)
    clock.now += VISION
    assert await pace.due(VISION) is False and pace.stopped == why


@pytest.mark.asyncio
async def test_input_after_the_display_went_off_means_someone_is_here_but_never_beats_a_lock():
    clock, signs, shared = rig()
    pace = shared.loop()
    signs.off = True
    assert not await pace.due(VISION)
    shared.note_activity()  # a spoken request does not turn a display on
    clock.now += 5
    assert not await pace.due(VISION)
    signs.input_at = clock()
    clock.now += 5
    assert await pace.due(VISION)
    signs.lock = True
    signs.input_at = clock.now = clock.now + 5
    assert not await pace.due(VISION)


@pytest.mark.asyncio
async def test_unknown_states_do_not_stop_a_loop_and_a_lock_outlives_one_missing_answer():
    clock, signs, shared = rig()
    signs.lock = signs.off = None
    pace = shared.loop()
    assert await pace.due(VISION)
    signs.lock = True
    clock.now += 5
    assert not await pace.due(VISION)
    signs.lock = None
    clock.now += 5
    assert not await pace.due(VISION)
    clock.now += screen_pace.LOCK_KNOWN_SECONDS
    assert await pace.due(VISION)


@pytest.mark.asyncio
async def test_a_system_that_does_not_answer_is_not_asked_again_meanwhile(monkeypatch):
    monkeypatch.setattr(screen_pace, "READ_TIMEOUT_SECONDS", 0.0)
    clock, _signs, shared = rig()
    never = asyncio.get_running_loop().create_future()
    asked = []

    def to_thread(*_args):
        asked.append(1)
        return never

    monkeypatch.setattr(screen_pace, "asyncio", with_(to_thread=to_thread))
    pace = shared.loop()
    for _ in range(3):
        assert await pace.due(VISION)
        clock.now += VISION
    assert asked == [1]
    never.cancel()


def with_(**replaced):
    """asyncio with some names replaced, for one module."""

    class Proxy:
        def __getattr__(self, name):
            return replaced[name] if name in replaced else getattr(asyncio, name)

    return Proxy()


# ── the loops themselves ──


def sleeping(clock, until):
    async def sleep(seconds):
        clock.now += seconds
        if clock.now >= until:
            raise asyncio.CancelledError
        await asyncio.sleep(0)

    return sleep


async def run_vision(monkeypatch, shared, clock, seconds, *, window=lambda: ("Editor", "Notes"), observer=None):
    """The real capture loop with a counted grabber."""
    agent = ScreenVisionAgent(pace=shared)
    grabbed: list[float] = []
    start = clock()

    async def grab():
        grabbed.append(round(clock() - start, 3))
        return "same"

    agent._capture_screenshot_hash = grab
    agent.set_state_observer(observer)
    agent._running = True
    monkeypatch.setattr(screen_vision, "_get_active_window", window)
    monkeypatch.setattr(screen_vision, "asyncio", with_(sleep=sleeping(clock, start + seconds)))
    try:
        await agent._capture_loop()
    except asyncio.CancelledError:
        pass
    monkeypatch.setattr(screen_vision, "asyncio", asyncio)
    return agent, grabbed


@pytest.mark.asyncio
async def test_the_vision_loop_takes_no_picture_of_an_app_heliox_never_reads(monkeypatch):
    clock, signs, shared = rig()
    shared._access = lambda: AppAccess(excluded=("Ledger",))
    front = ["Ledger", "Accounts"]
    _agent, grabbed = await run_vision(monkeypatch, shared, clock, 60, window=lambda: tuple(front))
    assert grabbed == []
    front[:] = ["Editor", "Notes"]
    signs.window = 2
    _agent, grabbed = await run_vision(monkeypatch, shared, clock, 60, window=lambda: tuple(front))
    assert len(grabbed) == 20


@pytest.mark.asyncio
async def test_a_locked_screen_ends_the_timeline_span_once_and_the_agent_says_why(monkeypatch):
    clock, signs, shared = rig()
    signs.lock = True
    seen = []
    agent, grabbed = await run_vision(monkeypatch, shared, clock, 600, observer=lambda *w: seen.append(w))
    assert grabbed == [] and seen == [("", "")]
    assert agent.is_paused() and agent.get_stats()["not_looking"] == LOCKED


@pytest.mark.asyncio
async def test_a_request_gets_one_fresh_look_only_when_the_loop_had_slowed(monkeypatch):
    clock, signs, shared = rig()
    agent, grabbed = await run_vision(monkeypatch, shared, clock, 300)
    assert agent.get_stats()["current_interval_seconds"] == 30.0
    count = len(grabbed)
    await agent.ready_for_request()
    assert len(grabbed) == count + 1
    clock.now += VISION
    assert await agent._pace.due(VISION)
    await agent.ready_for_request()
    assert len(grabbed) == count + 1  # already fast
    clock.now += 100
    signs.lock = True
    agent._pace._steps = 3
    assert not await agent._pace.due(VISION)
    await agent.ready_for_request()
    assert len(grabbed) == count + 1  # nothing to see


def live_companion(pace, clock, texts, source="focused_field"):
    looked: list[float] = []

    async def observe():
        looked.append(clock())
        return Observation(text=texts[0], app="notepad.exe", title="Notes", source=source)

    settings = SimpleNamespace(enabled=True, level="balanced", muted_kinds=[], personal_timing=False)
    companion = LiveCompanion(
        settings=lambda: settings,
        observe=observe,
        emit=AsyncMock(),
        speak=AsyncMock(),
        clock=clock,
        window_exists=lambda _handle: True,
        pace=pace,
    )
    return companion, looked


async def run_live(companion, clock, seconds):
    for _ in range(round(seconds / TICK_SECONDS)):
        await companion.tick()
        clock.now += TICK_SECONDS + 1e-9  # so that three ticks are 0.6 s and not a rounding error less


@pytest.mark.asyncio
async def test_live_looks_as_often_as_before_while_someone_is_active_and_slower_when_not():
    counts = {}
    for name in ("before", "active", "idle", "no sign", "locked"):
        clock, signs, shared = rig(input_at=None if name == "no sign" else 1000.0)
        signs.lock = name == "locked"
        pace = None if name == "before" else shared.loop(needs_sign=True)
        companion, looked = live_companion(pace, clock, ["Hello"])
        for _ in range(10):
            if name == "active":
                signs.input_at = clock()
            await run_live(companion, clock, 30)
        counts[name] = len(looked)
    assert counts["active"] == counts["no sign"] == counts["before"]
    assert counts["idle"] < counts["before"] / 2
    assert counts["locked"] == 0


@pytest.mark.asyncio
async def test_supervision_reads_less_often_and_never_an_app_on_the_list(monkeypatch):
    clock, _signs, shared = rig()
    front = ["Editor", "Notes"]
    shared._front_window = lambda: tuple(front)
    config = PilotConfig()
    config.supervision.enabled = True
    config.supervision.keyboard_mouse_hook_enabled = False
    config.supervision.cognitive_coaching_enabled = False
    reads = []

    async def ocr(**_kwargs):
        reads.append(clock())
        return "the same words 10:41"

    monkeypatch.setattr(user_supervision, "screen_ocr", ocr)
    monkeypatch.setattr(user_supervision, "time", SimpleNamespace(time=clock))
    vision = MagicMock()
    vision.get_context.return_value.current.return_value = None
    engine_ = user_supervision.UserSupervisionEngine(config, MagicMock(), vision, MagicMock(), pace=shared)

    async def run(seconds):
        for _ in range(round(seconds / 1.5)):
            await engine_.tick()
            clock.now += 1.5

    await run(600)
    assert 10 < len(reads) < 25  # 67 at a fixed nine seconds (eight, met at the next tick)
    count = len(reads)
    front[:] = ["KeePass", "vault"]
    clock.now += 2
    await run(600)
    assert len(reads) == count


@pytest.mark.asyncio
async def test_recording_samples_stay_fresh_enough_for_a_click(monkeypatch, tmp_path):
    from pilot.workflows import recorded_workflows as recorded

    clock, signs, shared = rig()
    taken = []

    async def feature():
        taken.append(round(clock() - 1000, 3))
        return None

    store = recorded.RecordedWorkflowStore(tmp_path / "r.enc", capture_feature=feature, pace=shared)
    store._active = {"id": "one"}
    monkeypatch.setattr(recorded, "asyncio", with_(sleep=sleeping(clock, 1300)))
    with pytest.raises(asyncio.CancelledError):
        await store._sample_manual_visual("one")
    assert gaps(taken)[0] == RECORDING
    assert max(gaps(taken)) <= recorded.MANUAL_VISUAL_SLOWEST_SECONDS < recorded.MANUAL_PRE_MAX_AGE_SECONDS
    signs.lock = True
    clock.now, count = 2000.0, len(taken)
    monkeypatch.setattr(recorded, "asyncio", with_(sleep=sleeping(clock, 2300)))
    with pytest.raises(asyncio.CancelledError):
        await store._sample_manual_visual("one")
    assert len(taken) == count


@pytest.mark.parametrize(
    ("system", "wayland", "kind"),
    [("win32", False, "WindowsSigns"), ("darwin", False, "MacSigns"), ("linux", False, "LinuxSigns"),
     ("linux", True, "LinuxSigns"), ("darwin without pyobjc", False, "Signs")],
)  # fmt: skip
def test_each_system_is_asked_its_own_way(monkeypatch, system, wayland, kind):
    monkeypatch.setattr(screen_pace, "sys", SimpleNamespace(platform=system.split()[0]))
    monkeypatch.setitem(sys.modules, "Quartz", None if "without" in system else SimpleNamespace())
    monkeypatch.setattr("pilot.system.portal.wayland_session", lambda *_: wayland)
    signs = screen_pace.signs_for_this_system()
    assert type(signs).__name__ == kind and getattr(signs, "_wayland", wayland) is wayland


def test_a_clock_moving_on_is_not_a_changed_screen_and_an_error_is():
    words = WordChange()
    page = "Build running in the terminal window 10:41"
    assert words.moved(page)
    assert not words.moved(page.replace("10:41", "10:42"))
    assert words.moved(page + " error: cannot find module left-pad")


# ── what each system says ──


def test_windows_idle_time_across_the_counters_wrap():
    assert screen_pace.idle_from_ticks(5000, 2000) == 3.0
    assert screen_pace.idle_from_ticks(1000, 0xFFFFFFFF - 999) == 2.0
    assert screen_pace.idle_from_ticks(1000, 1005) == 0.0


def test_mac_signs_through_a_stand_in_for_quartz():
    session = {"kCGSSessionOnConsoleKey": True}
    windows = [
        {"kCGWindowLayer": 25, "kCGWindowOwnerPID": 1, "kCGWindowNumber": 2},
        {"kCGWindowLayer": 0, "kCGWindowOwnerPID": 7, "kCGWindowNumber": 9},
    ]
    quartz = SimpleNamespace(
        kCGEventSourceStateCombinedSessionState=0,
        kCGWindowListOptionOnScreenOnly=1,
        kCGWindowListExcludeDesktopElements=16,
        kCGNullWindowID=0,
        CGEventSourceSecondsSinceLastEventType=lambda state, kind: 12.5,
        CGWindowListCopyWindowInfo=lambda options, window: windows,
        CGSessionCopyCurrentDictionary=lambda: session,
        CGMainDisplayID=lambda: 1,
        CGDisplayIsAsleep=lambda display: 1,
    )
    signs = MacSigns(quartz)
    assert (signs.idle_seconds(), signs.front(), signs.locked(), signs.display_off()) == (12.5, (7, 9), False, True)
    session["CGSSessionScreenIsLocked"] = True
    assert signs.locked() is True
    session.clear()
    session["kCGSSessionOnConsoleKey"] = False  # another user's session is on the screen
    assert signs.locked() is True


class FakeBus:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def ask(self, bus, name, path, interface, method, *args):
        self.asked.append((name, method))
        answer = self.answers.get((name, method))
        if answer is None:
            raise OSError("no such name")
        return answer


def connector(folder: Path, name: str, status: str, dpms: str) -> None:
    (folder / name).mkdir()
    (folder / name / "status").write_text(status + "\n")
    (folder / name / "dpms").write_text(dpms + "\n")


def test_linux_x11_wayland_gnome_and_wayland_elsewhere(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_SESSION_ID", raising=False)
    clock = Clock()
    x = SimpleNamespace(idle_seconds=lambda: 4.0, front=lambda: 77)
    gnome = FakeBus({("org.gnome.Mutter.IdleMonitor", "GetIdletime"): 9000})
    on_x = LinuxSigns(wayland=False, bus=gnome, x_signs=lambda: x, drm=tmp_path, clock=clock)
    assert (on_x.idle_seconds(), on_x.front()) == (4.0, 77)

    def no_x():
        raise AssertionError("XWayland is never asked")

    on_gnome = LinuxSigns(wayland=True, bus=gnome, x_signs=no_x, drm=tmp_path, clock=clock)
    assert (on_gnome.idle_seconds(), on_gnome.front()) == (9.0, None)

    silent = FakeBus({})
    elsewhere = LinuxSigns(wayland=True, bus=silent, x_signs=no_x, drm=tmp_path, clock=clock)
    assert (elsewhere.idle_seconds(), elsewhere.locked(), elsewhere.display_off()) == (None, None, None)
    asked = len(silent.asked)
    clock.now += 10
    elsewhere.idle_seconds(), elsewhere.locked()
    assert len(silent.asked) == asked  # no answer: not asked again for a minute
    clock.now += LinuxSigns.RETRY_SECONDS
    elsewhere.idle_seconds()
    assert len(silent.asked) == asked + 1


def test_linux_lock_from_logind_or_the_desktops_screensaver(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_SESSION_ID", "3")
    login = "org.freedesktop.login1"
    for hint, saver, expected in ((True, None, True), (False, True, True), (False, False, False)):
        answers = {(login, "GetSession"): "/s/3", (login, "Get"): ("b", hint)}
        if saver is not None:
            answers[("org.freedesktop.ScreenSaver", "GetActive")] = saver
        clock = Clock()
        bus = FakeBus(answers)
        signs = LinuxSigns(wayland=True, bus=bus, drm=tmp_path, clock=clock)
        assert signs.locked() is expected
        asked = len(bus.asked)
        signs.locked()
        assert len(bus.asked) == asked  # kept for two seconds


def test_linux_display_is_off_only_when_every_connected_one_is(tmp_path):
    signs = LinuxSigns(wayland=True, bus=FakeBus({}), drm=tmp_path)
    connector(tmp_path, "card0-DP-1", "disconnected", "Off")
    assert signs.display_off() is None
    connector(tmp_path, "card0-eDP-1", "connected", "Off")
    connector(tmp_path, "card0-HDMI-A-1", "connected", "On")
    assert signs.display_off() is False
    (tmp_path / "card0-HDMI-A-1" / "dpms").write_text("Off\n")
    assert signs.display_off() is True


# ── the figures the documentation gives ──

Row = namedtuple("Row", "before mains battery no_sign")


async def idle_hour(monkeypatch, name: str, *, paced: bool = True, **kwargs) -> int:
    """Looks in an hour that starts with the last input, on a screen where nothing changes."""
    clock, _signs, shared = rig(**kwargs)
    if name == "vision":
        return len((await run_vision(monkeypatch, shared if paced else None, clock, HOUR))[1])
    if name == "live":
        companion, looked = live_companion(shared.loop(needs_sign=True) if paced else None, clock, ["Hello"])
        await run_live(companion, clock, HOUR)
        return len(looked)
    base = {"live ocr": LIVE_OCR, "supervision": SUPERVISION}[name]
    if not paced:
        return round(HOUR / base)
    return len(await looks(shared.loop(), clock, base, HOUR))


async def computed(monkeypatch) -> dict[str, Row]:
    found = {}
    for name in DOC_ROWS.values():
        found[name] = Row(
            await idle_hour(monkeypatch, name, paced=False),
            await idle_hour(monkeypatch, name),
            await idle_hour(monkeypatch, name, battery=True),
            await idle_hour(monkeypatch, name, input_at=None),
        )
    return found


DOC = Path(__file__).resolve().parents[2] / "docs" / "ARCHITECTURE.md"
DOC_ROWS = {
    "Screen awareness": "vision",
    "Live, the field being typed in": "live",
    "Live, reading the screen (OCR)": "live ocr",
    "Supervision, reading the screen (OCR)": "supervision",
}


@pytest.mark.asyncio
async def test_the_documented_idle_hour_is_what_the_rule_computes(monkeypatch):
    found = await computed(monkeypatch)
    print(found)
    text = DOC.read_text(encoding="utf-8")
    for label, name in DOC_ROWS.items():
        [row] = re.findall(rf"^\| {re.escape(label)} \|(.+)\|$", text, re.M)
        cells = [cell.strip().replace(",", "") for cell in row.split("|")]
        assert cells[1:5] == [str(value) for value in found[name]], label
        # The longest wait between two looks, on mains, on battery and with no idle time.
        base = {"vision": VISION, "live": LIVE, "live ocr": LIVE_OCR, "supervision": SUPERVISION}[name]
        waits = []
        for kwargs in ({}, {"battery": True}, {"input_at": None}):
            _clock, _signs, shared = rig(**kwargs)
            await shared.read(0.0)
            pace = shared.loop(needs_sign=name == "live")
            pace._steps = 16
            waits.append(f"{pace.interval(base):g} s")
        assert cells[5:8] == waits, label


# ── in the daemon ──


@pytest.mark.asyncio
@pytest.mark.parametrize("pictures_one_window", [True, False])  # Windows and macOS, or Linux with X11
async def test_the_daemon_reads_the_screen_for_live_by_the_same_rule(monkeypatch, pictures_one_window):
    from pilot.server import PilotServer
    from pilot.system import vision, window_picture

    monkeypatch.setattr(window_picture, "available", lambda: pictures_one_window)
    clock, signs, shared = rig()
    config = PilotConfig()
    config.live.enabled = config.live.ocr_fallback = True
    config.live.app_mode = "except"
    config.live.read_focused_text = False
    server = PilotServer(config)
    server._screen_pace, server._live_ocr_pace, server._live_ocr_words = shared, shared.loop(), WordChange()
    monkeypatch.setattr(screen_vision, "_get_active_window", lambda: ("Editor", "Notes"))
    ocr = AsyncMock(return_value="the same words")
    monkeypatch.setattr(vision, "screen_ocr", ocr)

    async def run(seconds):
        ocr.reset_mock()
        for _ in range(round(seconds / 5)):
            server._live_last_ocr = float("-inf")
            await server._live_observe()
            clock.now += 5
        return ocr.await_count

    assert await run(60) == 12
    assert await run(300) < 12
    await server._screen_ready_for_request()
    assert await run(30) == 6
    monkeypatch.setattr(screen_vision, "_get_active_window", lambda: ("KeePass", "vault"))
    signs.window = 2
    assert await run(30) == 0
