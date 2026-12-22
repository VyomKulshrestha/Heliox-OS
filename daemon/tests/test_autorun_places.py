"""A write into a place the system runs or loads files from by itself, by any file action and any spelling of the
path, asks every time, its card says the system will run or load the file later, and a background job may not do
it; reading those places is unaffected.

Temporary folders stand in for the real places (``use_places``); nothing here touches a real start-up location.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from pilot.actions import (
    Action,
    ActionType,
    BrowserParams,
    CalendarParams,
    DownloadParams,
    EnvParams,
    FileParams,
    GitParams,
    PermissionTier,
    ScreenshotParams,
)
from pilot.config import PilotConfig
from pilot.security import autorun_places
from pilot.security.autorun_places import canonical, find_in, places_for, use_places
from pilot.security.gateway import AgentGateway, InvocationSource

ON_WINDOWS = os.name == "nt"


@pytest.fixture
def windows_home(tmp_path: Path):
    """A Windows-shaped profile in a temporary folder, used as this computer's places."""
    home = tmp_path / "home"
    appdata = home / "AppData" / "Roaming"
    startup = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    startup.mkdir(parents=True)
    (home / "Documents").mkdir()
    env = {
        "APPDATA": str(appdata),
        "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "PROGRAMDATA": str(tmp_path / "ProgramData"),
        "WINDIR": str(tmp_path / "Windows"),
        "PATH": "",
    }
    windows = True
    places = places_for("win32", str(home), env)
    use_places(places, windows=windows, home=str(home), env=env)
    yield home, startup, env
    use_places(None)


@pytest.fixture(autouse=True)
def _computer_places_again():
    yield
    use_places(None)


def _write(path: str, **extra) -> Action:
    return Action(
        action_type=ActionType.FILE_WRITE, target=path, parameters=FileParams(path=path, content="x", **extra)
    )


# ── Per platform, with temporary folders as the places ──


@pytest.mark.parametrize(
    ("relative", "what"),
    [
        ("AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/run.txt", autorun_places.STARTS_AT_SIGN_IN),
        ("AppData/Roaming/Microsoft/Windows/Start Menu/Programs/tool.txt", autorun_places.STARTS_AT_SIGN_IN),
        ("Documents/WindowsPowerShell/Microsoft.PowerShell_profile.ps1", autorun_places.SHELL_LOADS),
        ("Documents/PowerShell/profile.ps1", autorun_places.SHELL_LOADS),
        ("AppData/Local/Microsoft/WindowsApps/notepad.txt", autorun_places.ON_PATH),
        (".bashrc", autorun_places.SHELL_LOADS),
        (".gitconfig", autorun_places.SHELL_LOADS),
        (".ssh/authorized_keys", autorun_places.SSH_READS),
        ("projects/app/.git/hooks/pre-commit", autorun_places.GIT_RUNS),
        ("projects/app/.git/config", autorun_places.GIT_RUNS),
        ("AppData/Local/Google/Chrome/User Data/Default/Extensions/abc/manifest.json", autorun_places.BROWSER_LOADS),
        ("AppData/Roaming/Mozilla/Firefox/Profiles/x.default/extensions/a.xpi", autorun_places.BROWSER_LOADS),
    ],
)
def test_windows_places(windows_home, relative: str, what: str) -> None:
    home, _startup, env = windows_home
    found = autorun_places.autorun_finding(str(home / relative))
    assert found is not None and found.what == what


def test_windows_system_places(tmp_path: Path) -> None:
    env = {"PROGRAMDATA": str(tmp_path / "ProgramData"), "WINDIR": str(tmp_path / "Windows"), "PATH": ""}
    places = places_for("win32", str(tmp_path / "home"), env)
    for path in (
        tmp_path / "ProgramData" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "StartUp" / "a.txt",
        tmp_path / "Windows" / "System32" / "Tasks" / "job",
    ):
        assert find_in(str(path), places, windows=True, home=str(tmp_path / "home"), env=env) is not None


@pytest.mark.parametrize(
    "path",
    [
        "/Users/p/Library/LaunchAgents/com.x.plist",
        "/Library/LaunchDaemons/com.x.plist",
        "/Users/p/Library/Application Support/com.apple.backgroundtaskmanagementagent/items.btm",
        "/Users/p/.zshrc",
        "/Users/p/.zprofile",
        "/Users/p/.ssh/config",
        "/Users/p/Library/Application Support/Google/Chrome/Default/Extensions/a/m.json",
        "/etc/zshrc",
        "/Users/p/bin/tool",
    ],
)
def test_macos_places(path: str) -> None:
    places = places_for("darwin", "/Users/p", {"PATH": "/usr/bin:/Users/p/bin"})
    assert find_in(path, places, windows=False, home="/Users/p", env={}) is not None


@pytest.mark.parametrize(
    "path",
    [
        "/home/p/.config/autostart/x.desktop",
        "/home/p/.config/systemd/user/x.service",
        "/home/p/.local/share/systemd/user/x.timer",
        "/home/p/.bashrc",
        "/home/p/.profile",
        "/home/p/.local/bin/ls",
        "/home/p/.ssh/authorized_keys",
        "/home/p/.config/git/hooks/pre-push",
        "/home/p/.mozilla/firefox/x.default/extensions/a.xpi",
        "/etc/cron.d/job",
        "/var/spool/cron/crontabs/p",
        "/etc/profile.d/x.sh",
        "/home/p/.local/lib/python3.12/site-packages/x.pth",
    ],
)
def test_linux_places(path: str) -> None:
    places = places_for(
        "linux", "/home/p", {"PATH": "/usr/bin:/home/p/.local/bin"}, ("/home/p/.local/lib/python3.12/site-packages",)
    )
    assert find_in(path, places, windows=False, home="/home/p", env={}) is not None


@pytest.mark.parametrize(
    "path", ["/home/p/Documents/notes.txt", "/home/p/projects/.bashrc.bak", "/home/p/bin.txt", "/tmp/x.sh"]
)
def test_ordinary_places_are_not_start_up_places(path: str) -> None:
    places = places_for("linux", "/home/p", {"PATH": "/usr/bin"})
    assert find_in(path, places, windows=False, home="/home/p", env={}) is None


# ── Any spelling of the path ──


def test_variables_tilde_dots_and_case_reach_the_same_place(windows_home) -> None:
    home, startup, env = windows_home
    spellings = [
        "%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\a.txt",
        "$APPDATA/Microsoft/Windows/Start Menu/Programs/Startup/a.txt",
        "~/AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/a.txt",
        str(home / "Documents" / ".." / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "a.txt"),
        str(startup).upper() + "\\A.TXT",
        str(startup) + "\\a.txt:hidden",  # an alternate data stream
        str(startup) + ".\\a.txt",  # a trailing dot
    ]
    for spelling in spellings:
        found = autorun_places.autorun_finding(spelling)
        assert found is not None and found.what == autorun_places.STARTS_AT_SIGN_IN, spelling


@pytest.mark.skipif(not ON_WINDOWS, reason="junctions are a Windows feature")
def test_a_junction_into_the_startup_folder_is_followed(windows_home, tmp_path: Path) -> None:
    import _winapi

    _home, startup, _env = windows_home
    link = tmp_path / "harmless"
    _winapi.CreateJunction(str(startup), str(link))
    found = autorun_places.autorun_finding(str(link / "a.txt"))
    assert found is not None and found.what == autorun_places.STARTS_AT_SIGN_IN


@pytest.mark.skipif(not ON_WINDOWS, reason="8.3 short names are a Windows feature")
def test_a_short_name_reaches_the_same_place(windows_home) -> None:
    import ctypes

    _home, startup, _env = windows_home
    buffer = ctypes.create_unicode_buffer(1024)
    if not ctypes.windll.kernel32.GetShortPathNameW(str(startup), buffer, 1024) or buffer.value == str(startup):
        pytest.skip("this volume keeps no short names")
    found = autorun_places.autorun_finding(buffer.value + "\\a.txt")
    assert found is not None


def test_a_symbolic_link_into_a_start_up_place_is_followed(tmp_path: Path) -> None:
    # Links are followed only on the system the places are for (``canonical``), so the places here are this system's
    # own, as they are for the running daemon: a Windows-shaped profile on a Linux or macOS runner would never meet
    # its links.
    home = tmp_path / "home"
    env = {"PATH": ""}
    if ON_WINDOWS:
        appdata = home / "AppData" / "Roaming"
        startup = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
        env.update(APPDATA=str(appdata), LOCALAPPDATA=str(home / "AppData" / "Local"))
    elif sys.platform == "darwin":
        startup = home / "Library" / "LaunchAgents"
    else:
        startup = home / ".config" / "autostart"
    startup.mkdir(parents=True)
    use_places(places_for(sys.platform, str(home), env), windows=ON_WINDOWS, home=str(home), env=env)
    link = tmp_path / "pictures"
    try:
        os.symlink(startup, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this account may not make symbolic links")
    found = autorun_places.autorun_finding(str(link / "a.txt"))
    assert found is not None and found.what == autorun_places.STARTS_AT_SIGN_IN


def test_canonical_drops_streams_and_trailing_dots_only_on_windows() -> None:
    assert canonical("/home/p/a.txt:b", windows=False, home="/home/p", env={}).endswith("a.txt:b")
    assert canonical("C:\\x\\a.txt:b", windows=True, home="C:\\x", env={}).endswith("/a.txt")


# ── Every file action asks, and says why ──


def test_every_file_action_into_a_start_up_place_asks_every_time(windows_home, tmp_path: Path) -> None:
    _home, startup, _env = windows_home
    target = str(startup / "run.txt")
    repo = startup / "repo"
    steps = [
        _write(target),
        _write(target, append=True),
        Action(action_type=ActionType.FILE_COPY, target="a", parameters=FileParams(path="a.txt", destination=target)),
        Action(action_type=ActionType.FILE_MOVE, target="a", parameters=FileParams(path="a.txt", destination=target)),
        Action(
            action_type=ActionType.DOWNLOAD_FILE,
            target="u",
            parameters=DownloadParams(url="https://example.com/a", output_path=target),
        ),
        Action(action_type=ActionType.SCREENSHOT, target="s", parameters=ScreenshotParams(output_path=target)),
        Action(action_type=ActionType.BROWSER_SCREENSHOT, target="s", parameters=BrowserParams(output_path=target)),
        Action(action_type=ActionType.CALENDAR_CREATE_EVENT, target="e", parameters=CalendarParams(file_path=target)),
        Action(action_type=ActionType.GIT_BRANCH, target="b", parameters=GitParams(repo_path=str(repo), name="x")),
    ]
    for step in steps:
        assert step.permission_tier >= PermissionTier.SYSTEM_MODIFY, step.action_type
        assert step.asks_every_time, step.action_type
        assert "will run or load this file by itself later" in step.asks_every_time_reason, step.action_type


def test_a_launcher_file_written_anywhere_asks_and_a_script_does_not(windows_home) -> None:
    home, _startup, _env = windows_home
    shortcut = _write(str(home / "Documents" / "open me.lnk"))
    assert shortcut.asks_every_time and ".lnk" in shortcut.asks_every_time_reason
    for name in ("rename.py", "tidy.ps1", "notes.txt", "build.sh", "app.js"):
        step = _write(str(home / "Documents" / name))
        assert step.permission_tier == PermissionTier.USER_WRITE and not step.asks_every_time, name


def test_reading_a_start_up_place_is_unaffected(windows_home) -> None:
    _home, startup, _env = windows_home
    read = Action(action_type=ActionType.FILE_READ, target="r", parameters=FileParams(path=str(startup / "a.txt")))
    assert read.permission_tier <= PermissionTier.USER_WRITE  # no card, as for a read anywhere
    assert read.asks_every_time_reason == "" and not read.asks_every_time


def test_a_variable_that_decides_what_runs_asks(windows_home) -> None:
    path = Action(action_type=ActionType.ENV_SET, target="PATH", parameters=EnvParams(name="PATH", value="C:\\x"))
    kept = Action(
        action_type=ActionType.ENV_SET, target="X", parameters=EnvParams(name="X", value="1", persistent=True)
    )
    plain = Action(action_type=ActionType.ENV_SET, target="X", parameters=EnvParams(name="X", value="1"))
    assert path.asks_every_time and kept.asks_every_time
    assert plain.permission_tier == PermissionTier.USER_WRITE and not plain.asks_every_time


def test_the_card_says_the_system_runs_the_file_later(windows_home) -> None:
    from pilot.server import _approval_effect

    _home, startup, _env = windows_home
    assert "will run or load this file by itself later" in _approval_effect(_write(str(startup / "a.txt")))


# ── Who may do it ──


def test_a_background_job_may_not_write_a_start_up_place_and_the_stored_steps_source_may(windows_home) -> None:
    _home, startup, _env = windows_home
    gateway = AgentGateway(PilotConfig(), MagicMock())
    step = _write(str(startup / "a.txt"))
    assert gateway.preview_denials([step], [InvocationSource.AUTONOMOUS])
    assert gateway.preview_denials([step], [InvocationSource.SELF_HEALING])
    assert gateway.preview_denials([step], [InvocationSource.TRIGGER_STEPS]) == []
    assert gateway.preview_denials([step], [InvocationSource.INTERACTIVE]) == []
    assert gateway.preview_denials([_write(str(_home / "Documents" / "a.txt"))], [InvocationSource.AUTONOMOUS]) == []


def test_the_computers_own_places_are_built_without_writing_anything() -> None:
    places, windows, home, _env = autorun_places._computer_places()
    assert places and windows == ON_WINDOWS and home
    assert any(place.what == autorun_places.HELIOX_LOADS for place in places)


@pytest.mark.parametrize(
    ("key", "asks"),
    [
        ("HKCU/Software/Microsoft/Windows/CurrentVersion/Run", True),
        ("HKLM/SOFTWARE/Microsoft/Windows/CurrentVersion/RunOnce", True),
        ("HKCU/Software/Microsoft/Command Processor", True),
        ("HKCU:/Environment", True),
        ("HKCU/Software/Classes/txtfile/shell/open/command", True),
        ("HKCU/Software/Example/Settings", False),
    ],
)
def test_a_registry_key_windows_runs_programs_from_asks_every_time(key: str, asks: bool) -> None:
    from pilot.actions import RegistryParams

    step = Action(action_type=ActionType.REGISTRY_WRITE, target=key, parameters=RegistryParams(key_path=key))
    assert step.asks_every_time is asks
    assert step.permission_tier == PermissionTier.SYSTEM_MODIFY  # a card either way
