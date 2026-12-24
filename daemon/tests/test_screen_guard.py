"""A daemon or a script under a scratch root never reads this computer's screen, windows or clipboard
(pilot.system.screen_guard). The reads tried here are refused before the system is asked."""

from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pilot.system import screen_guard
from pilot.system.screen_guard import ScreenReadRefused, reading_command

DAEMON = Path(__file__).resolve().parents[1]


def encoded(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


@pytest.mark.parametrize(
    ("args", "reads"),
    [
        (["pbpaste"], True),
        (["/usr/sbin/screencapture", "-x", "a.png"], True),
        (["defaults", "read", "com.apple.screencapture", "location"], False),
        (["pbcopy"], False),
        (["xclip", "-selection", "clipboard", "-o"], True),
        (["xclip", "-selection", "clipboard"], False),
        (["xsel", "--clipboard", "--output"], True),
        (["xsel", "--clipboard", "--input"], False),
        (["xdotool", "getactivewindow"], True),
        (["xdotool", "mousemove", "1", "2"], False),
        (["wmctrl", "-lp"], True),
        (["wmctrl", "-a", "Notes"], False),
        (["xprop", "-root", "_NET_ACTIVE_WINDOW"], True),
        (["osascript", "-e", "first process whose frontmost is true"], True),
        (["osascript", "-e", "beep"], False),
        ("powershell -NoProfile -Command Get-Clipboard", True),
        ('"C:\\Windows\\powershell.exe" -Command "$graphics.CopyFromScreen(1)"', True),
        (["powershell", "-EncodedCommand", encoded("[AutomationElement]::FocusedElement")], True),
        (["powershell", "-EncodedCommand", encoded("Get-Date")], False),
        (["powershell", "-Command", "Set-Clipboard x"], False),
        ([sys.executable, "-c", "print('scrot')"], False),
        ([], False),
    ],
)
def test_the_programs_that_read_are_told_from_the_ones_that_do_not(args, reads):
    assert bool(reading_command(args)) is reads


def test_a_reading_program_is_refused_and_counted_and_a_fake_is_not(monkeypatch):
    before = screen_guard.counts()
    with pytest.raises(ScreenReadRefused):
        subprocess.run(["pbpaste"], capture_output=True, check=False)
    assert screen_guard.counts() == (before[0] + 1, before[1])
    monkeypatch.setattr(subprocess, "run", MagicMock())
    subprocess.run(["pbpaste"])
    screen_guard.check("the clipboard", MagicMock())
    screen_guard.check("the clipboard", lambda: "made up")
    screen_guard.check("the list of windows", ModuleType("Quartz"))
    screen_guard.check("the list of windows", SimpleNamespace())
    assert screen_guard.counts() == (before[0] + 1, before[1])
    with pytest.raises(ScreenReadRefused):
        screen_guard.check("the list of windows", re)  # a real module


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own functions")
@pytest.mark.parametrize("name", ["GetForegroundWindow", "GetClipboardData", "EnumWindows"])
def test_windows_own_functions_are_refused_however_they_are_reached(name):
    import ctypes

    for library in (ctypes.windll.user32, ctypes.WinDLL("user32"), ctypes.WinDLL("user32.dll")):
        function = getattr(library, name)
        function.restype = ctypes.c_void_p
        assert function.restype is ctypes.c_void_p
        with pytest.raises(ScreenReadRefused):
            function(0)
    assert ctypes.windll.user32.GetSystemMetrics(0) >= 0  # everything else is untouched


SCRIPT = """
import subprocess, sys
from pilot.real_folders import use_scratch_folders
use_scratch_folders({argument})
import pilot.config
from pilot.config import PilotConfig
from pilot.live.focused_text_policy import access_of
from pilot.system import screen_guard
print("guarded", screen_guard.guarded(), "may_look", access_of(PilotConfig.load()).may_look)
try:
    subprocess.run(["no-such-folder/pbpaste"])
except screen_guard.ScreenReadRefused:
    print("refused")
except OSError:
    print("asked the system")
CHILD = "from pilot import config; from pilot.system import screen_guard as g; print('child', g.guarded(), g._installed)"
print(subprocess.run([sys.executable, "-c", CHILD], capture_output=True, text=True).stdout)
"""


def run_script(argument: str) -> tuple[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HELIOX_", "PYTEST_"))}
    env["PYTHONPATH"] = str(DAEMON)
    done = subprocess.run(
        [sys.executable, "-c", SCRIPT.format(argument=argument)],
        capture_output=True, text=True, timeout=120, env=env, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout, done.stderr


def test_a_scratch_script_and_what_it_starts_read_nothing_and_it_says_what_was_refused():
    out, err = run_script("")
    assert "guarded True may_look False" in out and "refused" in out and "child True True" in out
    assert (
        "SCREEN-GUARD 1 attempts to read the real screen, a window or the clipboard were refused; 0 real reads" in err
    )


def test_only_the_named_argument_lifts_it_and_only_for_that_process():
    out, err = run_script("allow_screen=True")  # the program named does not exist, so nothing is read here either
    assert "guarded False" in out and "asked the system" in out and "child True True" in out
    assert "0 attempts" not in err


def test_nothing_in_the_repository_passes_allow_screen():
    root = DAEMON.parent
    passing = [
        str(path.relative_to(root))
        for folder in ("daemon/benchmarks", "daemon/scripts", "daemon/pilot", "daemon/tests", "scripts", ".github")
        for path in (root / folder).rglob("*")
        if path.suffix in (".py", ".yml", ".sh", ".ps1") and "allow_screen=True" in path.read_text("utf-8", "replace")
    ]
    allowed = {
        "daemon/pilot/real_folders.py",
        "daemon/pilot/system/screen_guard.py",
        "daemon/tests/test_screen_guard.py",
    }
    assert {name.replace("\\", "/") for name in passing} == allowed  # the text that explains it, and this test


def test_every_tool_that_starts_a_daemon_runs_under_scratch_folders_or_a_made_up_home():
    """The benches and scripts that build a server: each goes through use_scratch_folders, itself or through the file
    that starts it, so none of them can read this computer's screen."""
    starters = {
        str(path.relative_to(DAEMON)).replace("\\", "/"): path.read_text("utf-8")
        for folder in ("benchmarks", "scripts")
        for path in (DAEMON / folder).rglob("*.py")
        if re.search(r"\bPilotServer\(|\bLiveCompanion\(|\bScreenVisionAgent\(", path.read_text("utf-8"))
    }
    started_by_another = {
        "benchmarks/conversation_bench/driver.py": "benchmarks/conversation_bench/bench_root.py",
        "benchmarks/local_commands_suite.py": "benchmarks/react_latency.py",
    }
    for name, text in starters.items():
        if name in started_by_another:
            other = DAEMON / started_by_another[name]
            assert other.stem in text and "use_scratch_folders(" in other.read_text("utf-8")
        else:
            assert "use_scratch_folders(" in text, name
