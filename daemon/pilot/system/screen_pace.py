"""How often Heliox looks at the screen by itself: one rule for every loop that does.

A loop that captures the screen or reads the focused field on a timer asks a ``LoopPace`` whether a look is due.
While the person is active the answer is the loop's own interval, unchanged. Once ``QUIET_SECONDS`` have passed with no
input, no change of the window in front, no request and nothing new in what the loop sees, each unchanged look
doubles the interval, up to a ceiling that is a multiple of the loop's interval:

- ``CEILING_TIMES`` normally, ``BATTERY_CEILING_TIMES`` on battery, ``NO_SIGN_CEILING_TIMES`` where the system does not
  say when the last input was; and never more than ``CEILING_SECONDS``.

Live's read of the focused field (``needs_sign``) does not slow down at all where there is no idle time: it is cheap next
to a picture, and a pause in typing must not make Live late.

While a loop has slowed down, the signs of activity are checked every ``SIGN_SECONDS`` (or every interval, if that is
shorter), and the first one makes the next look due at once. Nothing is due while the session is locked or the
display is off. The signs say when something happened and never what: no key, no text, no title.

What each system says (``signs_for_this_system``):

- Windows: ``GetLastInputInfo``, the handle of the window in front, the session's lock flag, and the session's display
  state, which Windows reports when it changes.
- macOS (pyobjc): the seconds since the last input event, the number of the window in front, the console session's
  lock key, and whether the main display is asleep. None of these needs a permission.
- Linux, X11: the MIT-SCREEN-SAVER idle time and _NET_ACTIVE_WINDOW (python-xlib).
- Linux, Wayland: GNOME's idle monitor over D-Bus. Other desktops give no idle time to an ordinary program, and none
  says which window is in front.
- Linux, both: logind's LockedHint and the desktop's screensaver over D-Bus (jeepney), and the connectors' power state
  in /sys/class/drm.

A sign that cannot be read is None. An unknown lock or display state never stops a loop.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from collections import Counter
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pilot.live.focused_text_policy import AppAccess

logger = logging.getLogger("pilot.system.screen_pace")

QUIET_SECONDS = 60.0  # this long with no sign and no change before a loop slows down
STEP = 2.0  # each unchanged look after that multiplies the interval by this
CEILING_TIMES = 10.0
BATTERY_CEILING_TIMES = 20.0
NO_SIGN_CEILING_TIMES = 4.0  # nothing tells Heliox the person is back, so the longest wait is shorter
CEILING_SECONDS = 60.0  # the activity timeline ends a span after a gap of 120 s, so a ceiling stays well under it
SIGN_SECONDS = 1.0  # how often a loop that has slowed down checks for a sign
STOPPED_SECONDS = 2.0  # how often a stopped loop checks whether the screen is back
LOCK_KNOWN_SECONDS = 120.0  # a lock seen this recently still counts when the system stops saying
BATTERY_SECONDS = 30.0  # the battery is asked about at most this often
READ_TIMEOUT_SECONDS = 1.0
CHANGED_WORDS = 4  # more words than this differ between two reads of the screen: more than its clock moved on

TIMER_SLACK_SECONDS = 0.05  # a timer that fires a moment early still counts, so an active loop never skips a beat

LOCKED = "locked"
DISPLAY_OFF = "display_off"


class Signs:
    """What the system says, each answer read now and None when it cannot be told. This base knows nothing."""

    def idle_seconds(self) -> float | None:
        return None

    def front(self) -> Hashable | None:
        """Something that names the window in front and changes with it; never its title."""
        return None

    def locked(self) -> bool | None:
        return None

    def display_off(self) -> bool | None:
        return None

    def on_battery(self) -> bool | None:
        import psutil

        battery = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
        return None if battery is None or battery.power_plugged is None else not battery.power_plugged


@dataclass(frozen=True)
class Reading:
    idle: float | None = None
    front: Hashable | None = None
    locked: bool | None = None
    display_off: bool | None = None


def _front_window() -> tuple[str, str]:
    from pilot.agents.screen_vision import _get_active_window

    return _get_active_window()


class ScreenPace:
    """The signs, read once for every loop that looks at the screen."""

    def __init__(
        self,
        signs: Signs | None = None,
        *,
        access: Callable[[], AppAccess] = AppAccess,
        front_window: Callable[[], tuple[str, str]] = _front_window,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._signs = signs if signs is not None else signs_for_this_system()
        self._access = access  # the person's choice of apps, read on every check
        self._front_window = front_window
        self.clock = clock
        self.reading = Reading()
        self.battery = False
        self.stopped = ""  # LOCKED, DISPLAY_OFF or "": why no loop looks now
        self.last_activity = clock()
        self._last_input = float("-inf")
        self._display_off_since: float | None = None
        self._locked_at = float("-inf")
        self._read_at = float("-inf")
        self._battery_at = float("-inf")
        self._lock = asyncio.Lock()
        self._pending: asyncio.Future[Any] | None = None
        self._refused: tuple[Hashable, float, bool] | None = None

    def loop(self, *, needs_sign: bool = False) -> LoopPace:
        """A loop's own pace. ``needs_sign``: it slows down only where the system says when the last input was."""
        return LoopPace(self, needs_sign=needs_sign)

    def note_activity(self) -> None:
        """The person asked for something, typed where Heliox reads, or Heliox is acting: every loop is fast again."""
        self.last_activity = self.clock()

    def refuses(self, app: str, title: str) -> bool:
        """Whether the window in front is one Heliox may not read by itself (``AppAccess.refuses``), so no picture is taken
        while it is there. Heliox's own window counts only in "only these apps"."""
        return self._access().refuses(app, title)

    def never(self, app: str, title: str) -> bool:
        """Whether the window is off limits to a step the person asked for too (``AppAccess.never``)."""
        return self._access().never(app, title)

    def may_look(self) -> bool:
        """Whether a loop may look at all (``AppAccess.may_look``): not before the person has chosen which apps Heliox
        may read. Asked before the name of the window in front is."""
        return self._access().may_look

    async def front_refused(self) -> bool:
        """``refuses`` for the window in front now. The answer is kept for up to a second while the system says the
        same window is in front."""
        if not self.may_look():
            return True
        front = self.reading.front
        now = self.clock()
        if front is not None and self._refused is not None:
            known, at, answer = self._refused
            if known == front and now - at < SIGN_SECONDS:
                return answer
        answer = self.refuses(*await asyncio.to_thread(self._front_window))
        self._refused = (front, now, answer)
        return answer

    async def refused_now(self) -> bool:
        """``refuses`` for the window in front at this moment, for a loop that has just looked."""
        return not self.may_look() or self.refuses(*await asyncio.to_thread(self._front_window))

    def _read(self, battery: bool) -> tuple[Reading, bool | None]:
        def ask(name: str) -> Any:
            try:
                return getattr(self._signs, name)()
            except Exception:
                logger.debug("Screen pace: %s could not be read", name, exc_info=True)
                return None

        # Which window is in front (its number alone) is asked only once the person's choice of apps allows a look.
        front = ask("front") if self._access().may_look else None
        found = Reading(ask("idle_seconds"), front, ask("locked"), ask("display_off"))
        return found, ask("on_battery") if battery else None

    async def read(self, max_age: float) -> None:
        """Bring the signs up to date unless they were read in the last ``max_age`` seconds."""
        async with self._lock:
            now = self.clock()
            if now - self._read_at < max_age:
                return
            self._read_at = now
            ask_battery = now - self._battery_at >= BATTERY_SECONDS
            if self._pending is None:
                self._pending = asyncio.ensure_future(asyncio.to_thread(self._read, ask_battery))
            done, _ = await asyncio.wait({self._pending}, timeout=READ_TIMEOUT_SECONDS)
            if not done:
                # The system did not answer. Its thread is left to finish and no second one is started meanwhile.
                self._take(Reading())
                return
            pending, self._pending = self._pending, None
            reading, battery = pending.result()
            if ask_battery:
                self._battery_at = now
                self.battery = bool(battery)
            self._take(reading)

    def _take(self, reading: Reading) -> None:
        now = self.clock()
        before, self.reading = self.reading, reading
        if reading.idle is not None:
            self._last_input = max(self._last_input, now - max(0.0, reading.idle))
            self.last_activity = max(self.last_activity, self._last_input)
        if reading.front is not None and before.front is not None and reading.front != before.front:
            self.last_activity = now
        if not reading.display_off:
            self._display_off_since = None
        elif self._display_off_since is None:
            self._display_off_since = now
        if reading.locked:
            self._locked_at = now
        elif reading.locked is not None:
            self._locked_at = float("-inf")
        was, self.stopped = self.stopped, ""
        if now - self._locked_at < LOCK_KNOWN_SECONDS:
            self.stopped = LOCKED
        elif self._display_off_since is not None and self._last_input <= self._display_off_since:
            # Input since the display went off means someone is here, whatever the display says (a remote session).
            self.stopped = DISPLAY_OFF
        if was and not self.stopped:
            self.last_activity = now


class LoopPace:
    """One loop's place in the rule. ``due`` before each look, ``looked`` after it."""

    def __init__(self, shared: ScreenPace, *, needs_sign: bool = False) -> None:
        self.shared = shared
        self._needs_sign = needs_sign
        self.reset()

    def reset(self) -> None:
        """The loop starts again: its first look is due at once."""
        self._last = float("-inf")
        self._last_change = self.shared.clock()
        self._steps = 0

    @property
    def stopped(self) -> str:
        return self.shared.stopped

    @property
    def slowed(self) -> bool:
        return self._steps > 0

    def interval(self, base: float, most: float | None = None) -> float:
        """The seconds between looks now, for a loop whose own interval is ``base``. ``most`` lowers the ceiling."""
        if not self._steps or (self._needs_sign and self.shared.reading.idle is None):
            return base
        times = CEILING_TIMES
        if self.shared.reading.idle is None:
            times = NO_SIGN_CEILING_TIMES
        elif self.shared.battery:
            times = BATTERY_CEILING_TIMES
        ceiling = min(base * times, CEILING_SECONDS)
        if most is not None:
            ceiling = min(ceiling, most)
        return max(base, min(base * STEP**self._steps, ceiling))

    def _quiet(self) -> bool:
        return self.shared.clock() - max(self.shared.last_activity, self._last_change) >= QUIET_SECONDS

    async def due(self, base: float, most: float | None = None) -> bool:
        """Whether to look now. True counts as the look."""
        waited = self.shared.clock() - self._last
        slack = min(base * 0.05, TIMER_SLACK_SECONDS)
        if waited < base - slack:
            return False
        ready = waited >= self.interval(base, most) - slack
        if self.stopped:
            max_age = STOPPED_SECONDS
        else:
            max_age = 0.0 if ready else min(base, SIGN_SECONDS)
        await self.shared.read(max_age)
        if self.stopped:
            return False
        if self._steps and not self._quiet():
            self._steps = 0
        now = self.shared.clock()
        if now - self._last < self.interval(base, most) - slack:
            return False
        self._last = now
        return True

    def looked(self, changed: bool, *, wait_from_now: bool = False) -> None:
        """What the look found. ``wait_from_now``: the next interval runs from the end of this look."""
        now = self.shared.clock()
        if changed:
            self._last_change = now
            self._steps = 0
        elif self._quiet():
            self._steps = min(self._steps + 1, 16)
        if wait_from_now:
            self._last = now

    def nap(self, base: float, most: float | None = None) -> float:
        """How long a loop that sleeps between looks may sleep before it asks ``due`` again."""
        if self.stopped:
            return STOPPED_SECONDS
        left = max(self.interval(base, most) - (self.shared.clock() - self._last), 0.01)
        return min(left, base, SIGN_SECONDS) if self._steps else left


class WordChange:
    """Whether a text read from the screen differs from the one before by more than a clock would. Keeps only counts of
    the words' hashes, in memory."""

    def __init__(self) -> None:
        self._words: Counter[int] | None = None

    def moved(self, text: str) -> bool:
        words = Counter(hash(word) for word in text.split())
        before, self._words = self._words, words
        if before is None:
            return True
        return sum((words - before).values()) + sum((before - words).values()) > CHANGED_WORDS


# ── what each system says ──


class WindowsSigns(Signs):
    def __init__(self) -> None:
        self._display: Any = None
        self._display_tried = False

    def idle_seconds(self) -> float | None:
        import ctypes
        from ctypes import wintypes

        class LastInput(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        info = LastInput(ctypes.sizeof(LastInput), 0)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):  # type: ignore[attr-defined]
            return None
        return idle_from_ticks(ctypes.windll.kernel32.GetTickCount(), info.dwTime)  # type: ignore[attr-defined]

    def front(self) -> Hashable | None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
        user32.GetForegroundWindow.restype = wintypes.HWND
        return user32.GetForegroundWindow() or None

    def locked(self) -> bool | None:
        from pilot.system.power import _windows_session_info, parse_wts_session_flags

        return parse_wts_session_flags(_windows_session_info())

    def display_off(self) -> bool | None:
        if not self._display_tried:
            self._display_tried = True
            self._display = WindowsDisplayState()
        return self._display.off if self._display is not None else None


def idle_from_ticks(now: int, last: int) -> float:
    """Seconds between two GetTickCount values, across the counter's wrap every 49.7 days."""
    milliseconds = (int(now) - int(last)) & 0xFFFFFFFF
    # An input that arrived between the two reads is newer than "now": not 49 days old.
    return 0.0 if milliseconds > 0xFFFF0000 else milliseconds / 1000.0


class WindowsDisplayState:
    """Whether this session's display is off, as Windows reports it when it changes (PowerSettingRegisterNotification
    with a callback). Windows calls once at registration with the state as it is; there is nothing to poll."""

    GUID_SESSION_DISPLAY_STATUS = "2b84c20e-ad23-4ddf-93db-05ffbd7efca5"
    DEVICE_NOTIFY_CALLBACK = 2
    PBT_POWERSETTINGCHANGE = 0x8013

    def __init__(self) -> None:
        import atexit
        import ctypes
        import uuid
        from ctypes import wintypes

        self.off: bool | None = None
        guid = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(self.GUID_SESSION_DISPLAY_STATUS).bytes_le)

        class Setting(ctypes.Structure):
            _fields_ = [("guid", ctypes.c_ubyte * 16), ("length", wintypes.DWORD), ("data", wintypes.DWORD)]

        def changed(_context: int | None, kind: int, setting: int | None) -> int:
            if kind == self.PBT_POWERSETTINGCHANGE and setting:
                found = ctypes.cast(setting, ctypes.POINTER(Setting)).contents
                if bytes(found.guid) == bytes(guid) and found.length == 4:
                    self.off = found.data == 0  # 0 off, 1 on, 2 dimmed
            return 0

        callback_type = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p)

        class Subscription(ctypes.Structure):
            _fields_ = [("callback", callback_type), ("context", ctypes.c_void_p)]

        self._callback = callback_type(changed)  # kept: Windows calls it for as long as it is registered
        self._subscription = Subscription(self._callback, None)
        self._handle = ctypes.c_void_p()
        self._powrprof = ctypes.WinDLL("powrprof")  # type: ignore[attr-defined]
        self._powrprof.PowerSettingRegisterNotification.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self._powrprof.PowerSettingUnregisterNotification.argtypes = [ctypes.c_void_p]
        error = self._powrprof.PowerSettingRegisterNotification(
            ctypes.byref(guid),
            self.DEVICE_NOTIFY_CALLBACK,
            ctypes.byref(self._subscription),
            ctypes.byref(self._handle),
        )
        if error:
            raise OSError(error, "PowerSettingRegisterNotification failed")
        atexit.register(self.close)

    def close(self) -> None:
        handle, self._handle = self._handle, None
        if handle:
            self._powrprof.PowerSettingUnregisterNotification(handle)


class MacSigns(Signs):
    """Through Quartz (pyobjc, the ``macos`` extra). Without it nothing is known."""

    def __init__(self, quartz: Any = None) -> None:
        if quartz is None:
            import Quartz as quartz  # noqa: N813
        self._quartz = quartz

    def idle_seconds(self) -> float | None:
        q = self._quartz
        any_input = getattr(q, "kCGAnyInputEventType", 0xFFFFFFFF)
        return float(
            q.CGEventSourceSecondsSinceLastEventType(q.kCGEventSourceStateCombinedSessionState, any_input),
        )

    def front(self) -> Hashable | None:
        q = self._quartz
        options = q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
        for window in q.CGWindowListCopyWindowInfo(options, q.kCGNullWindowID) or []:
            if window.get("kCGWindowLayer") == 0:
                return (int(window.get("kCGWindowOwnerPID", 0)), int(window.get("kCGWindowNumber", 0)))
        return None

    def locked(self) -> bool | None:
        session = self._quartz.CGSessionCopyCurrentDictionary()
        if session is None:
            return None
        # Another user's session on the screen (fast user switching) leaves nothing of this one to see either.
        return bool(session.get("CGSSessionScreenIsLocked", False)) or not session.get("kCGSSessionOnConsoleKey", True)

    def display_off(self) -> bool | None:
        return bool(self._quartz.CGDisplayIsAsleep(self._quartz.CGMainDisplayID()))


class XSigns:
    """The X server's idle time and active window, through one python-xlib connection."""

    def __init__(self) -> None:
        from Xlib import X, display
        from Xlib.ext import screensaver  # noqa: F401  (adds screensaver_query_info to windows)

        self._any = X.AnyPropertyType
        self._display = display.Display()
        self._root = self._display.screen().root
        self._active = self._display.intern_atom("_NET_ACTIVE_WINDOW")
        self._has_idle = bool(self._display.has_extension("MIT-SCREEN-SAVER"))

    def idle_seconds(self) -> float | None:
        return self._root.screensaver_query_info().idle / 1000.0 if self._has_idle else None

    def front(self) -> Hashable | None:
        found = self._root.get_full_property(self._active, self._any)
        return int(found.value[0]) if found is not None and len(found.value) else None


class Bus:
    """Single questions to the session and system buses through jeepney. No service is started to answer one."""

    def __init__(self) -> None:
        self._connections: dict[str, Any] = {}

    def ask(self, bus: str, name: str, path: str, interface: str, method: str, *args: str) -> Any:
        from jeepney import DBusAddress, MessageFlag, new_method_call
        from jeepney.io.blocking import open_dbus_connection
        from jeepney.wrappers import unwrap_msg

        connection = self._connections.get(bus)
        if connection is None:
            from pilot.live.focused_text_linux import _session_bus

            connection = open_dbus_connection(_session_bus() if bus == "SESSION" else bus)
            self._connections[bus] = connection
        message = new_method_call(DBusAddress(path, bus_name=name, interface=interface), method, "s" * len(args), args)
        message.header.flags |= MessageFlag.no_auto_start
        try:
            body = unwrap_msg(connection.send_and_get_reply(message, timeout=0.3))
        except (ConnectionError, EOFError):
            self._connections.pop(bus, None)
            raise
        return body[0] if body else None


class LinuxSigns(Signs):
    RETRY_SECONDS = 60.0  # a question that got no answer is not asked again for this long
    LOCK_SECONDS = 2.0  # the lock state is asked for over D-Bus at most this often

    def __init__(
        self,
        *,
        wayland: bool,
        bus: Any = None,
        x_signs: Callable[[], Any] = XSigns,
        drm: Path = Path("/sys/class/drm"),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._wayland = wayland
        self._bus = bus if bus is not None else Bus()
        self._make_x = x_signs
        self._x: Any = None
        self._drm = drm
        self._clock = clock
        self._retry_at: dict[str, float] = {}
        self._lock_read = (float("-inf"), None)

    def _try(self, key: str, question: Callable[[], Any]) -> Any:
        if self._clock() < self._retry_at.get(key, float("-inf")):
            return None
        try:
            return question()
        except Exception:
            logger.debug("Screen pace: no answer from %s", key, exc_info=True)
            self._retry_at[key] = self._clock() + self.RETRY_SECONDS
            return None

    def _ask_x(self, name: str) -> Any:
        if self._wayland:
            return None  # XWayland knows only about the X windows in it

        def question() -> Any:
            if self._x is None:
                self._x = self._make_x()
            try:
                return getattr(self._x, name)()
            except Exception:
                self._x = None
                raise

        return self._try("the X server", question)

    def idle_seconds(self) -> float | None:
        idle = self._ask_x("idle_seconds")
        if idle is not None:
            return idle
        name = "org.gnome.Mutter.IdleMonitor"
        path = "/org/gnome/Mutter/IdleMonitor/Core"
        found = self._try("GNOME's idle monitor", lambda: self._bus.ask("SESSION", name, path, name, "GetIdletime"))
        return None if found is None else int(found) / 1000.0

    def front(self) -> Hashable | None:
        return self._ask_x("front")

    def locked(self) -> bool | None:
        at, answer = self._lock_read
        now = self._clock()
        if now - at >= self.LOCK_SECONDS:
            answer = self._ask_locked()
            self._lock_read = (now, answer)
        return answer

    def _ask_locked(self) -> bool | None:
        from pilot.system.power import _SCREENSAVER_INTERFACES

        def hint() -> bool:
            session = os.environ.get("XDG_SESSION_ID", "")
            path = "/org/freedesktop/login1/session/auto"
            if session:
                manager = "org.freedesktop.login1.Manager"
                path = self._bus.ask("SYSTEM", "org.freedesktop.login1", "/org/freedesktop/login1", manager, "GetSession", session)  # fmt: skip
            found = self._bus.ask("SYSTEM", "org.freedesktop.login1", path, "org.freedesktop.DBus.Properties", "Get", "org.freedesktop.login1.Session", "LockedHint")  # fmt: skip
            return bool(found[1] if isinstance(found, tuple) else found)

        answers = [self._try("logind", hint)]
        for name, path in _SCREENSAVER_INTERFACES:
            # Some lockers do not set logind's hint; the desktop's screensaver answers for them.
            if answers[-1]:
                break
            ask = lambda name=name, path=path: self._bus.ask("SESSION", name, path, name, "GetActive")  # noqa: E731
            answers.append(self._try(name, ask))
        known = [bool(answer) for answer in answers if answer is not None]
        return any(known) if known else None

    def display_off(self) -> bool | None:
        """Every connected display's connector says Off. None when the kernel lists no connected display."""
        states = []
        for folder in self._drm.glob("card*-*"):
            try:
                if (folder / "status").read_text().strip() == "connected":
                    states.append((folder / "dpms").read_text().strip())
            except OSError:
                continue
        return all(state == "Off" for state in states) if states else None


def signs_for_this_system() -> Signs:
    try:
        if sys.platform == "win32":
            return WindowsSigns()
        if sys.platform == "darwin":
            return MacSigns()
        from pilot.system.portal import wayland_session

        return LinuxSigns(wayland=wayland_session())
    except Exception:
        logger.info("This system gives no sign of activity; the screen loops keep to the lower ceiling", exc_info=True)
        return Signs()
