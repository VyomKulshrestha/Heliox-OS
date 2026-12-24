"""A picture of the window in front and nothing else on the screen, which windows are on it, and the app behind
Heliox's own window.

Reading a picture of the whole screen would read every other window on it, one the person keeps Heliox out of among
them. So the readers that read the screen by themselves (Live's, supervision's) go through ``read_by_itself``: the
front window's own picture, which the system draws of that one window, so a window beside it or floating over it is not
in it. The window is named and checked against the person's choice from the same handle the picture is then taken of,
so switching apps in between cannot change what is read.

Windows draws it with ``PrintWindow``, macOS with ``screencapture -l``. Linux has no way to picture one window that
holds on X11 and Wayland alike. There the screen is read only while every window on it is known and may be read, which
X11 can tell and Wayland cannot. Every failure reads nothing.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import sys
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger("pilot.system.window_picture")

MAX_SIDE = 16384  # a window larger than this in either direction is not a real one
Refuses = Callable[[str, str], bool]


def available() -> bool:
    """Whether this system can picture one window."""
    if sys.platform == "win32":
        return True
    if sys.platform == "darwin":
        from importlib.util import find_spec

        return find_spec("Quartz") is not None
    return False


def front_window_picture(refuses: Refuses) -> bytes | None:
    """The window in front as a PNG, or None: ``refuses(app, title)`` said no, or there is no picture to be had."""
    try:
        if sys.platform == "win32":
            return _windows_picture(refuses)
        if sys.platform == "darwin":
            return _macos_picture(refuses)
    except Exception:
        logger.debug("The front window could not be pictured", exc_info=True)
    return None


def knows_windows() -> bool:
    """Whether this system says which windows are on the screen."""
    if sys.platform.startswith("linux"):
        from pilot.system.portal import wayland_session

        return not wayland_session()  # XWayland knows only the X windows in it
    return available()


def visible_windows() -> list[tuple[str, str]] | None:
    """(app, title) of the windows on the screen, minimised ones left out, or None when that cannot be told. A window
    that another one covers is in the list. On X11 a window has one row for each name it goes by."""
    try:
        if sys.platform == "win32":
            return _windows_front_to_back(untitled=True) or None
        if sys.platform == "darwin":
            from pilot.live.focused_text_macos import window_list

            return _macos_on_screen(window_list()) or None
        if sys.platform.startswith("linux") and knows_windows():
            return _x11_windows()
    except Exception:
        logger.debug("The windows on the screen could not be listed", exc_info=True)
    return None


def nothing_refused_in_sight(refuses: Refuses) -> bool:
    """Whether every window on the screen is known and none is refused. False when it cannot be told."""
    rows = visible_windows()
    return rows is not None and not any(refuses(app, title) for app, title in rows)


async def still_allowed(refuses: Refuses, read_from: tuple[str, str], front: Callable[[], tuple[str, str]]) -> bool:
    """Asked after every read and before anything keeps, shows, says or passes on what it gave: whether the window it
    came from and the window in front now may both be read. The person may have moved to another app meanwhile, and then
    what came back can be that app's."""
    return not refuses(*read_from) and not refuses(*await asyncio.to_thread(front))


async def read_by_itself(
    refuses: Refuses,
    read: Callable[[bytes | None], Awaitable[str | None]],
    *,
    whole_screen: bool,
    picture: Callable[[Refuses], bytes | None] | None = None,
) -> str | None:
    """What ``read`` finds in a picture that holds no window ``refuses`` refuses, "" when there is no such picture.

    ``read`` gets the front window's own picture, or None for the whole screen. The whole screen is read only where one
    window cannot be pictured, ``whole_screen`` allows it, and nothing refused is on it before and after the read."""
    take = picture or (front_window_picture if available() else None)
    if take is not None:
        found = await asyncio.to_thread(take, refuses)
        return await read(found) if found else ""
    if not whole_screen or not await asyncio.to_thread(nothing_refused_in_sight, refuses):
        return ""
    text = await read(None)
    return text if await asyncio.to_thread(nothing_refused_in_sight, refuses) else ""


def app_behind_heliox() -> str:
    """The app whose window is first behind Heliox's, by name, as the readers name it; "" where that cannot be told
    (Linux). Asked only when the person presses "Add the app in front"."""
    try:
        if sys.platform == "win32":
            return first_other_app(_windows_front_to_back())
        if sys.platform == "darwin":
            from pilot.live.focused_text_macos import window_list

            return first_other_app(macos_rows(window_list()))
    except Exception:
        logger.debug("The app behind Heliox could not be told", exc_info=True)
    return ""


def first_other_app(rows: list[tuple[str, str]]) -> str:
    """The first app in ``rows`` ((app, title), front to back) that is not Heliox or the desktop itself. Pure."""
    from pilot.live.focused_text_policy import is_heliox_name
    from pilot.workflows.manual_workflow_hook import _is_heliox_window_title

    for app, title in rows:
        if app and not is_heliox_name(app) and not _is_heliox_window_title(title) and title != "Program Manager":
            return app
    return ""


# ── macOS ──


def _macos_windows(windows: list[dict]) -> list[dict]:
    """The app windows in Quartz's front-to-back list: layer 0, not transparent, with an owner. Pure."""
    return [
        info
        for info in windows
        if int(info.get("kCGWindowLayer", 1) or 0) == 0
        and float(info.get("kCGWindowAlpha", 1.0) or 0.0) > 0.0
        and info.get("kCGWindowOwnerName")
    ]


# Quartz layers below this are app windows, panels and dialogs; at and above it are the icons in the menu bar, where a
# password manager that is running always has one.
_MACOS_STATUS_LAYER = 25


def _macos_on_screen(windows: list[dict]) -> list[tuple[str, str]]:
    """Every window on the screen below the menu bar's icons, floating panels too. Pure."""
    return [
        (str(info.get("kCGWindowOwnerName") or ""), str(info.get("kCGWindowName") or ""))
        for info in windows
        if 0 <= int(info.get("kCGWindowLayer", 0) or 0) < _MACOS_STATUS_LAYER
        and float(info.get("kCGWindowAlpha", 1.0) or 0.0) > 0.0
    ]


def macos_rows(windows: list[dict]) -> list[tuple[str, str]]:
    return [(str(w["kCGWindowOwnerName"]), str(w.get("kCGWindowName") or "")) for w in _macos_windows(windows)]


def _macos_picture(refuses: Refuses) -> bytes | None:
    import subprocess

    from pilot.live.focused_text_macos import window_list

    front = next(iter(_macos_windows(window_list())), None)
    if front is None or not front.get("kCGWindowNumber"):
        return None
    if refuses(str(front["kCGWindowOwnerName"]), str(front.get("kCGWindowName") or "")):
        return None
    folder = Path(tempfile.mkdtemp(prefix="pilot_window_"))
    try:
        target = folder / "window.png"
        subprocess.run(
            ["/usr/sbin/screencapture", "-x", "-o", f"-l{int(front['kCGWindowNumber'])}", str(target)],
            capture_output=True,
            timeout=5.0,
            check=False,
        )
        return target.read_bytes() if target.is_file() else None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ── Windows ──


def _user32() -> Any:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]  # its own copy: these types stay in this module
    user32.GetForegroundWindow.restype = wintypes.HWND
    for name in ("GetWindowTextLengthW", "IsIconic", "IsHungAppWindow", "IsWindowVisible"):
        getattr(user32, name).argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetDC.argtypes, user32.GetDC.restype = [wintypes.HWND], wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    return user32


def _windows_name(user32: Any, handle: Any) -> tuple[str, str]:
    """(process name without ".exe", title) of a window, as ``screen_vision._get_active_window`` gives them."""
    import ctypes
    from ctypes import wintypes

    from pilot.system.desktop_observe import process_name

    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
    buffer = ctypes.create_unicode_buffer(int(user32.GetWindowTextLengthW(handle)) + 1)
    user32.GetWindowTextW(handle, buffer, len(buffer))
    name = process_name(int(pid.value))
    return (name[:-4] if name.lower().endswith(".exe") else name), buffer.value


def _windows_front_to_back(*, untitled: bool = False) -> list[tuple[str, str]]:
    """The windows on the screen. ``untitled``: those with a size but no title too."""
    import ctypes
    from ctypes import wintypes

    user32 = _user32()
    dwmapi = ctypes.WinDLL("dwmapi")  # type: ignore[attr-defined]
    rows: list[tuple[str, str]] = []

    def visit(handle: Any, _param: Any) -> bool:
        if not user32.IsWindowVisible(handle) or user32.IsIconic(handle):
            return True
        if not user32.GetWindowTextLengthW(handle):
            rect = wintypes.RECT()
            if not untitled or not user32.GetWindowRect(handle, ctypes.byref(rect)):
                return True
            if rect.right <= rect.left or rect.bottom <= rect.top:
                return True
        cloaked = wintypes.DWORD()  # a Store app that was suspended, or a window on another desktop: not on screen
        dwmapi.DwmGetWindowAttribute(wintypes.HWND(handle), 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        if not cloaked.value:
            rows.append(_windows_name(user32, handle))
        return True

    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(visit)  # type: ignore[attr-defined]
    user32.EnumWindows(callback, 0)
    return rows


def _windows_picture(refuses: Refuses) -> bytes | None:
    user32 = _user32()
    handle = user32.GetForegroundWindow()
    if not handle or user32.IsIconic(handle) or user32.IsHungAppWindow(handle):
        return None
    if refuses(*_windows_name(user32, handle)):
        return None
    return windows_picture_of(handle)


def windows_picture_of(handle: Any) -> bytes | None:
    """One window drawn by itself, whatever covers it, as a PNG."""
    import ctypes
    from ctypes import wintypes
    from io import BytesIO

    from PIL import Image

    user32, gdi32 = _user32(), ctypes.WinDLL("gdi32")  # type: ignore[attr-defined]
    gdi32.CreateCompatibleDC.argtypes, gdi32.CreateCompatibleDC.restype = [wintypes.HDC], wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes, gdi32.SelectObject.restype = [wintypes.HDC, wintypes.HGDIOBJ], wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes, gdi32.DeleteDC.argtypes = [wintypes.HGDIOBJ], [wintypes.HDC]
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
    ]  # fmt: skip

    aware = getattr(user32, "SetThreadDpiAwarenessContext", None)  # Windows 10 1607 and later
    before = None
    if aware is not None:
        aware.argtypes, aware.restype = [ctypes.c_void_p], ctypes.c_void_p
        before = aware(ctypes.c_void_p(-4))  # per monitor: sizes in real pixels
    screen = memory = bitmap = None
    try:
        rect = wintypes.RECT()
        if not user32.GetWindowRect(handle, ctypes.byref(rect)):
            return None
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE):
            return None
        screen = user32.GetDC(None)
        memory = gdi32.CreateCompatibleDC(screen)
        bitmap = gdi32.CreateCompatibleBitmap(screen, width, height)
        if not (screen and memory and bitmap):
            return None
        held = gdi32.SelectObject(memory, bitmap)
        drawn = user32.PrintWindow(handle, memory, 2)  # PW_RENDERFULLCONTENT: what browsers and Store apps draw too
        gdi32.SelectObject(memory, held)
        if not drawn:
            return None
        header = _BitmapInfoHeader(40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)  # top row first, 32 bits, plain
        pixels = ctypes.create_string_buffer(width * height * 4)
        if gdi32.GetDIBits(memory, bitmap, 0, height, pixels, ctypes.byref(header), 0) != height:
            return None
        out = BytesIO()
        Image.frombuffer("RGB", (width, height), pixels, "raw", "BGRX", 0, 1).save(out, format="PNG")
        return out.getvalue()
    finally:
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if memory:
            gdi32.DeleteDC(memory)
        if screen:
            user32.ReleaseDC(None, screen)
        if before:
            aware(ctypes.c_void_p(before))


def _bitmap_header_type() -> Any:
    import ctypes

    fields = [("size", ctypes.c_uint32), ("width", ctypes.c_int32), ("height", ctypes.c_int32)]
    fields += [("planes", ctypes.c_uint16), ("bits", ctypes.c_uint16), ("compression", ctypes.c_uint32)]
    fields += [("bytes", ctypes.c_uint32), ("dpi_x", ctypes.c_int32), ("dpi_y", ctypes.c_int32)]
    fields += [("used", ctypes.c_uint32), ("important", ctypes.c_uint32)]
    return type("BitmapInfoHeader", (ctypes.Structure,), {"_fields_": fields})


_BitmapInfoHeader = _bitmap_header_type()

# ── Linux, X11 ──


_X_ANY_TYPE, _X_VIEWABLE = 0, 2  # Xlib.X.AnyPropertyType and IsViewable


def _x11_windows() -> list[tuple[str, str]] | None:
    from Xlib import display

    from pilot.system import screen_guard

    screen_guard.check("the list of windows", display)
    screen = display.Display()
    try:
        return x11_rows(screen)
    finally:
        screen.close()


def x11_rows(screen: Any, comm: Callable[[int], str] | None = None) -> list[tuple[str, str]] | None:
    """The rows of ``visible_windows`` from an X connection: the window manager's list of windows, or, with no window
    manager running, the windows on the root itself. None when a window manager keeps no list."""
    root = screen.screen().root

    def prop(window: Any, name: str) -> Any:
        found = window.get_full_property(screen.intern_atom(name), _X_ANY_TYPE)
        return found.value if found is not None and len(found.value) else None

    def text(value: Any) -> str:
        return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value or "")

    listed = root.get_full_property(screen.intern_atom("_NET_CLIENT_LIST"), _X_ANY_TYPE)
    if listed is not None:
        windows = [screen.create_resource_object("window", int(number)) for number in listed.value]
    elif prop(root, "_NET_SUPPORTING_WM_CHECK") is None:
        children = root.query_tree().children
        windows = [child for child in children if child.get_attributes().map_state == _X_VIEWABLE]
    else:
        return None
    desktop = prop(root, "_NET_CURRENT_DESKTOP")
    hidden = screen.intern_atom("_NET_WM_STATE_HIDDEN")
    rows: list[tuple[str, str]] = []
    for window in windows:
        on = prop(window, "_NET_WM_DESKTOP")
        if on is not None and desktop is not None and int(on[0]) not in (int(desktop[0]), 0xFFFFFFFF):
            continue
        if hidden in (prop(window, "_NET_WM_STATE") or ()):
            continue
        title = text(prop(window, "_NET_WM_NAME") or prop(window, "WM_NAME"))
        names = [name for name in text(prop(window, "WM_CLASS")).split("\0") if name]
        pid = prop(window, "_NET_WM_PID")
        if pid is not None:
            names.append((comm or _comm)(int(pid[0])))
        rows += [(name, title) for name in names if name] or [("", title)]
    return rows


def _comm(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/comm").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


__all__ = [
    "app_behind_heliox",
    "available",
    "first_other_app",
    "front_window_picture",
    "knows_windows",
    "macos_rows",
    "nothing_refused_in_sight",
    "read_by_itself",
    "still_allowed",
    "visible_windows",
    "x11_rows",
]
