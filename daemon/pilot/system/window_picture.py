"""A picture of the window in front and nothing else on the screen, and the app behind Heliox's own window.

With "only these apps" chosen, reading a picture of the whole screen would read every other window on it. So the
passive screen readers (Live's, supervision's) ask here for the front window's own picture: the system draws that one
window, so a window beside it or floating over it is not in it. The window is named and checked against the person's
choice from the same handle the picture is then taken of, so switching apps in between cannot change what is read.

Windows draws it with ``PrintWindow``, macOS with ``screencapture -l``. Linux has no way to picture one window that
holds on X11 and Wayland alike, so there is no picture there and nothing is read. Every failure gives None.
"""

from __future__ import annotations

import logging
import shutil
import sys
import tempfile
from collections.abc import Callable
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


def _windows_front_to_back() -> list[tuple[str, str]]:
    import ctypes
    from ctypes import wintypes

    user32 = _user32()
    dwmapi = ctypes.WinDLL("dwmapi")  # type: ignore[attr-defined]
    rows: list[tuple[str, str]] = []

    def visit(handle: Any, _param: Any) -> bool:
        if not user32.IsWindowVisible(handle) or user32.IsIconic(handle) or not user32.GetWindowTextLengthW(handle):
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

__all__ = ["app_behind_heliox", "available", "first_other_app", "front_window_picture", "macos_rows"]
