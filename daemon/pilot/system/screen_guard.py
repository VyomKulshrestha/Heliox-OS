"""Refuses reads of this computer's screen, windows and clipboard when Heliox runs under the test suite or a scratch
script.

The test suite (tests/folder_guard.py) and scratch scripts (pilot.real_folders.use_scratch_folders) mark a scratch
root in HELIOX_TEST_ROOT. A daemon started that way is not the person's own, so it must not see what they have on the
screen. Two things hold for it:

- its profile is new, so no choice of apps has been made and every passive reader is off (``AppAccess.may_look``);
- whatever asks the system anyway, a passive reader a script turned on or a step of a plan, is refused here with
  ``ScreenReadRefused`` and counted (``attempts``), before the system answers.

``install`` puts the refusal where the reads leave Python: Windows' own functions as ctypes hands them out, and the
programs started to do the reading (PowerShell's Get-Clipboard, pbpaste, xclip, screencapture, xprop and so on). The
readers that go through a library (pywin32, pyautogui, mss, pyobjc, Xlib, the accessibility bus) call ``check``
themselves. A test's fake stands in for a function, a module or subprocess, so it is never refused.

Only ``use_scratch_folders(allow_screen=True)`` lifts it, for that process alone: a process it starts gets none, and
every read it lets through is counted (``counts``). A daemon a person runs never has the mark, so nothing here changes
what Heliox does for them.
"""

from __future__ import annotations

import atexit
import base64
import contextlib
import os
import re
import sys
import threading
from types import ModuleType, SimpleNamespace
from typing import Any

# Windows' functions that name a window, say what is in it, or give the clipboard's text.
_WINDOWS_CALLS = {
    "GetForegroundWindow": "the window in front",
    "GetWindowTextW": "a window's title",
    "GetWindowTextA": "a window's title",
    "EnumWindows": "the list of windows",
    "PrintWindow": "a picture of a window",
    "GetClipboardData": "the clipboard",
    "BitBlt": "a picture of the screen",
    "StretchBlt": "a picture of the screen",
}
_LIBRARIES = ("user32", "gdi32")

# Programs whose only use here is to read the screen, a window or the clipboard.
_READING_PROGRAMS = {
    "pbpaste": "the clipboard",
    "wl-paste": "the clipboard",
    "scrot": "a picture of the screen",
    "grim": "a picture of the screen",
    "gnome-screenshot": "a picture of the screen",
    "screencapture": "a picture of the screen",
    "xprop": "a window's title",
    "lsappinfo": "the app in front",
}
# Programs that also do other things: refused with these words in what they are asked.
_READING_WORDS = {
    "xclip": (re.compile(r"(?:^|\s)-o(?:ut)?\b"), "the clipboard"),
    "xsel": (re.compile(r"(?:^|\s)(?:-o|--output)\b"), "the clipboard"),
    "xdotool": (re.compile(r"\b(?:getactivewindow|getwindowname|getwindowfocus|search)\b"), "a window"),
    "wmctrl": (re.compile(r"(?:^|\s)-l"), "the list of windows"),
    "osascript": (
        re.compile(r"\bfrontmost\b|\bbackground only\b|name of (?:front )?window|the clipboard", re.I),
        "the window in front",
    ),
}
_READING_SCRIPT = re.compile(
    r"\b(Get-Clipboard|GetForegroundWindow|GetWindowText|EnumWindows|CopyFromScreen|MainWindowTitle|"
    r"AutomationElement|Windows\.Forms\.Clipboard)\b",
    re.IGNORECASE,
)

_lock = threading.Lock()
_attempts: list[tuple[str, str]] = []
_refused = 0
_real_reads = 0
_allowed = False
_installed = False
_reports = False


class ScreenReadRefused(PermissionError):
    """A read of the real screen, a window or the clipboard was refused: this process is a test or a scratch script."""


def guarded() -> bool:
    """True under the test suite or a scratch-folder script, unless that script passed ``allow_screen=True``."""
    from pilot.real_folders import _marked_root

    return not _allowed and _marked_root() is not None


def allow() -> None:
    """For ``use_scratch_folders(allow_screen=True)``: this process may read the real screen."""
    global _allowed
    _allowed = True


def _is_fake(found: Any) -> bool:
    """Whether ``found`` is a test's stand-in for a function or a module of the system."""
    if type(found).__module__.startswith("unittest.mock") or isinstance(found, SimpleNamespace):
        return True
    if isinstance(found, ModuleType):
        return found.__spec__ is None  # made by a test, not imported
    where = getattr(found, "__module__", None) or type(found).__module__
    return str(where).split(".")[0].startswith(("test_", "tests", "conftest"))


def check(what: str, through: Any = None) -> None:
    """Refuse and count a read of ``what`` when guarded. ``through`` is the library function or module about to be
    asked: a test's fake passes."""
    global _refused, _real_reads
    if through is not None and _is_fake(through):
        return
    if not guarded():
        if _allowed:
            with _lock:
                _real_reads += 1
        return
    with _lock:
        _refused += 1
        if len(_attempts) < 10_000:
            _attempts.append((threading.current_thread().name, what))
    raise ScreenReadRefused(
        f"Refused under a test or a scratch script: this would read {what} of the real computer. Pass a fake instead."
    )


def reading_command(args: Any) -> str | None:
    """What a command line would read from the screen, a window or the clipboard, or None. Pure."""
    line = args if isinstance(args, str) else " ".join(map(_text, args or ()))
    first = line.split(maxsplit=1)[0] if isinstance(args, str) and line.strip() else _text((args or [""])[0])
    program = re.split(r"[\\/]", first.strip('"'))[-1].lower().removesuffix(".exe")
    if program in _READING_PROGRAMS:
        return _READING_PROGRAMS[program]
    if program in ("powershell", "pwsh"):
        encoded = re.search(r"-EncodedCommand\s+\"?([A-Za-z0-9+/=]+)", line, re.IGNORECASE)
        if encoded is not None:
            with contextlib.suppress(ValueError):
                line = base64.b64decode(encoded.group(1)).decode("utf-16-le")
        found = _READING_SCRIPT.search(line)
        return f"the screen, a window or the clipboard ({found.group(1)})" if found else None
    words = _READING_WORDS.get(program)
    return words[1] if words is not None and words[0].search(line) else None


def _text(part: Any) -> str:
    return os.fsdecode(part) if isinstance(part, (str, bytes, os.PathLike)) else str(part)


def _on_event(event: str, args: tuple) -> None:
    if event == "subprocess.Popen" and guarded():
        what = reading_command(args[1])
        if what is not None:
            check(what)


class _CheckedCall:
    """One of Windows' functions, asked about before each call; its ctypes settings are the function's own."""

    def __init__(self, function: Any, what: str) -> None:
        object.__setattr__(self, "_function", function)
        object.__setattr__(self, "_what", what)

    def __call__(self, *args: Any) -> Any:
        check(self._what)
        return self._function(*args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._function, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._function, name, value)


def install() -> None:
    """Refuse the reads that leave this process, once. Called where the scratch root is set up, and by pilot.config in
    a process that inherited one."""
    global _installed
    if _installed:
        return
    _installed = True
    sys.addaudithook(_on_event)
    if sys.platform == "win32":
        import ctypes

        real_item = ctypes.CDLL.__getitem__

        def item(library: Any, name: Any) -> Any:
            function = real_item(library, name)
            what = _WINDOWS_CALLS.get(name) if isinstance(name, str) else None
            dll = os.path.basename(str(getattr(library, "_name", ""))).lower().removesuffix(".dll")
            return _CheckedCall(function, what) if what is not None and dll in _LIBRARIES else function

        ctypes.CDLL.__getitem__ = item  # type: ignore[method-assign]
        for library in (ctypes.windll.user32, ctypes.windll.gdi32):
            for name in _WINDOWS_CALLS:
                library.__dict__.pop(name, None)  # handed out before now: asked for again through ``item``


def attempts() -> list[tuple[str, str]]:
    """(thread, what) of the reads refused so far, the first ten thousand."""
    with _lock:
        return list(_attempts)


def counts() -> tuple[int, int]:
    """(reads refused, reads of the real computer that were allowed) in this process."""
    with _lock:
        return _refused, _real_reads


def report() -> str:
    """The line a run ends with."""
    refused, real = counts()
    return (
        f"SCREEN-GUARD {refused} attempts to read the real screen, a window or the clipboard were refused; "
        f"{real} real reads"
    )


def report_at_exit() -> None:
    """A scratch script that asked for the real screen, or was allowed it, says so in one line on stderr as it ends."""
    global _reports
    if _reports:
        return
    _reports = True

    def say() -> None:
        if any(counts()):
            print(report(), file=sys.stderr)

    atexit.register(say)
