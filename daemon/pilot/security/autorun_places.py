"""Places the system runs or loads files from by itself, and file types that start a program when opened.

A step that writes a file into one of these places (by any file action: a write or an append, a copy, a move or
rename, a download, a picture saved, a calendar file, a branch checked out in a repository there) needs the person's
approval every time, and a background job may not do it (``Action.asks_every_time_reason``, the gateway's
``counts_as``). Reading them is unaffected.

The list is data, per platform (``places_for``), built from the home folder and the environment it is given, so tests
use temporary folders in their place:

- Windows: both Start Menu trees (the Startup folders and the program folders), the task scheduler's folders, the
  PowerShell profile folders (``Documents\\WindowsPowerShell`` and ``Documents\\PowerShell``, wherever Documents is),
  ``%LOCALAPPDATA%\\Microsoft\\WindowsApps``, and the shell files Git Bash loads in the home folder.
- macOS: LaunchAgents and LaunchDaemons (the person's and the system's), StartupItems, the login items' folder, the
  Folder Action scripts, and the shell profile files.
- Linux: ``~/.config/autostart`` and ``/etc/xdg/autostart``, systemd user and system units, ``environment.d``, cron
  folders, ``/etc/profile.d`` and the shell profile and rc files.
- All three: every folder on the default PATH inside the home folder (``~/.local/bin``, ``~/bin``), the person's
  git hooks and global git config, ``~/.ssh`` (``authorized_keys``, ``config``, ``rc``), browser extension folders,
  Python's user site-packages (its ``.pth`` files run at every start), and Heliox's own program and config folders.

Any path spelling reaches the same answer (``canonical``): ``~`` and environment variables (``%APPDATA%``, ``$HOME``)
are expanded, ``..`` collapsed, symbolic links and junctions followed for the part that exists, an alternate data
stream (``file.txt:stream``) and Windows' trailing dots and spaces dropped, and names compared without case.

Launcher types (``LAUNCHER_SUFFIXES``) are the file types that run a program when the file is opened or its name is
typed: Windows' executables, batch files, shortcuts, script host files, HTML applications, installers and registry
files, Linux's ``.desktop`` entries, macOS' ``.command`` and ``.terminal`` files. A step that writes one anywhere asks
every time. Scripts an editor opens by default (``.py``, ``.sh``, ``.ps1``, ``.js``) are not in it: writing one is
the everyday "write me a script" request, it does nothing until something runs it, and running it is a step of its
own that asks.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

# What the approval card says about each kind of place.
STARTS_AT_SIGN_IN = "a folder whose programs start when you sign in"
SCHEDULED_TASKS = "the task scheduler's folder"
SHELL_LOADS = "a file your command shell loads each time it starts"
ON_PATH = "a folder on your command path, so a program there runs when its name is typed"
GIT_RUNS = "git's settings or hooks, which git runs by itself"
SSH_READS = "your SSH folder, which decides who can sign in and how"
BROWSER_LOADS = "a browser's extension folder, which the browser loads"
PYTHON_LOADS = "Python's user packages, which Python loads at every start"
HELIOX_LOADS = "Heliox's own program or settings folder"
SYSTEM_LOADS = "a folder the system loads services or settings from"


@dataclass(frozen=True)
class Place:
    """A folder (everything inside it counts) or a single file the system runs or loads by itself."""

    path: str  # canonical, compared without case
    what: str  # STARTS_AT_SIGN_IN and the others: what the card says
    single_file: bool = False


@dataclass(frozen=True)
class Finding:
    path: str
    what: str
    launcher: str = ""  # the suffix when the file type itself starts a program


LAUNCHER_SUFFIXES = frozenset(
    {
        # Windows: run on a double click, or by name through PATHEXT.
        ".exe", ".com", ".scr", ".pif", ".bat", ".cmd", ".lnk", ".url", ".hta", ".vbs", ".vbe", ".jse", ".wsf",
        ".wsh", ".msi", ".msp", ".msc", ".cpl", ".reg", ".appref-ms", ".library-ms", ".settingcontent-ms",
        # Linux desktop entries; macOS Terminal files.
        ".desktop", ".command", ".terminal",
    }
)  # fmt: skip

_SHELL_FILES = (
    ".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".profile", ".zshrc", ".zprofile", ".zshenv",
    ".zlogin", ".zlogout", ".kshrc", ".mkshrc", ".cshrc", ".tcshrc", ".xprofile", ".xinitrc", ".xsession",
    ".xsessionrc", ".pam_environment", ".gitconfig", ".npmrc", ".pythonrc", ".pythonstartup",
)  # fmt: skip

# The folder names of browsers that keep an "Extensions" folder somewhere below them.
_BROWSER_FOLDERS = frozenset(
    {
        "chrome", "chromium", "google-chrome", "google-chrome-beta", "edge", "microsoft-edge", "brave-browser",
        "vivaldi", "opera", "opera software", "firefox", ".mozilla", "mozilla", "librewolf",
    }
)  # fmt: skip


def _expand(path: str, home: str, env: dict[str, str]) -> str:
    def var(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2) or match.group(3)
        for key, value in env.items():
            if key.upper() == name.upper():
                return value
        return match.group(0)

    text = re.sub(r"%([A-Za-z_][A-Za-z0-9_]*)%|\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", var, path)
    if text == "~" or text.startswith(("~/", "~\\")):
        text = home + text[1:]
    return text


def canonical(path: str, *, windows: bool, home: str, env: dict[str, str], cwd: str | None = None) -> str:
    """``path`` as one spelling: expanded, absolute, links followed where it exists on this computer, without an
    alternate data stream or trailing dots, in forward slashes and lower case."""
    text = _expand(str(path or "").strip().strip('"'), home, env)
    if not text:
        return ""
    pure = PureWindowsPath if windows else PurePosixPath
    candidate = pure(text)
    if not candidate.is_absolute():
        candidate = pure(cwd or home) / candidate
    parts = list(candidate.parts)
    if windows:
        cleaned = [parts[0]]
        for part in parts[1:]:
            part = part.split(":", 1)[0]  # an alternate data stream is the same file
            part = part.rstrip(" .") or part  # "Startup." is "Startup"
            cleaned.append(part)
        candidate = pure(*cleaned)
    text = str(candidate)
    native = (os.name == "nt") == windows
    if native:
        try:
            text = os.path.realpath(text)  # symbolic links, junctions, short names, "..", for the part that exists
        except (OSError, ValueError):
            text = os.path.normpath(text)
    else:
        text = str(pure(text))
    text = text.replace("\\", "/")
    while "/../" in text:
        text = re.sub(r"/[^/]+/\.\./", "/", text, count=1)
    return text.rstrip("/").casefold() if len(text) > 1 else text.casefold()


def places_for(platform: str, home: str, env: dict[str, str], extra: tuple[str, ...] = ()) -> tuple[Place, ...]:
    """The places of ``platform`` ("win32", "darwin" or "linux") for a person whose home folder is ``home``, with
    ``env`` the environment (APPDATA, LOCALAPPDATA, PROGRAMDATA, WINDIR, PATH, ...). ``extra`` are folders of Heliox's
    own (its program and config folders and Python's user site-packages)."""
    windows = platform == "win32"

    def get(name: str, default: str) -> str:
        for key, value in env.items():
            if key.upper() == name.upper() and value:
                return value
        return default

    def place(path: str, what: str, single_file: bool = False) -> Place:
        return Place(canonical(path, windows=windows, home=home, env=env), what, single_file)

    found: list[Place] = [place(os.path.join(home, name), SHELL_LOADS, True) for name in _SHELL_FILES]
    found += [
        place(os.path.join(home, ".ssh"), SSH_READS),
        place(os.path.join(home, ".config", "git"), GIT_RUNS),
        place(os.path.join(home, ".local", "bin"), ON_PATH),
        place(os.path.join(home, "bin"), ON_PATH),
    ]
    if windows:
        appdata = get("APPDATA", os.path.join(home, "AppData", "Roaming"))
        local = get("LOCALAPPDATA", os.path.join(home, "AppData", "Local"))
        programdata = get("PROGRAMDATA", "C:\\ProgramData")
        windir = get("WINDIR", get("SYSTEMROOT", "C:\\Windows"))
        found += [
            place(os.path.join(appdata, "Microsoft", "Windows", "Start Menu"), STARTS_AT_SIGN_IN),
            place(os.path.join(programdata, "Microsoft", "Windows", "Start Menu"), STARTS_AT_SIGN_IN),
            place(os.path.join(windir, "System32", "Tasks"), SCHEDULED_TASKS),
            place(os.path.join(windir, "Tasks"), SCHEDULED_TASKS),
            place(os.path.join(windir, "System32", "WindowsPowerShell"), SHELL_LOADS),
            place(os.path.join(local, "Microsoft", "WindowsApps"), ON_PATH),
        ]
    elif platform == "darwin":
        library = os.path.join(home, "Library")
        found += [
            place(os.path.join(library, "LaunchAgents"), STARTS_AT_SIGN_IN),
            place("/Library/LaunchAgents", STARTS_AT_SIGN_IN),
            place("/Library/LaunchDaemons", SYSTEM_LOADS),
            place("/Library/StartupItems", SYSTEM_LOADS),
            place(
                os.path.join(library, "Application Support", "com.apple.backgroundtaskmanagementagent"),
                STARTS_AT_SIGN_IN,
            ),
            place(os.path.join(library, "Scripts", "Folder Action Scripts"), STARTS_AT_SIGN_IN),
            place(os.path.join(library, "Workflows", "Applications", "Folder Actions"), STARTS_AT_SIGN_IN),
            place("/etc/zshrc", SHELL_LOADS, True),
            place("/etc/zprofile", SHELL_LOADS, True),
            place("/etc/profile", SHELL_LOADS, True),
            place("/etc/bashrc", SHELL_LOADS, True),
            place("/etc/paths.d", ON_PATH),
            place("/private/etc/zshrc", SHELL_LOADS, True),
        ]
    else:
        config = get("XDG_CONFIG_HOME", os.path.join(home, ".config"))
        found += [
            place(os.path.join(config, "autostart"), STARTS_AT_SIGN_IN),
            place(os.path.join(config, "systemd"), STARTS_AT_SIGN_IN),
            place(os.path.join(config, "environment.d"), SHELL_LOADS),
            place(os.path.join(config, "fish"), SHELL_LOADS),
            place(os.path.join(config, "plasma-workspace", "env"), STARTS_AT_SIGN_IN),
            place(os.path.join(home, ".local", "share", "systemd"), STARTS_AT_SIGN_IN),
            place(os.path.join(home, ".kde", "Autostart"), STARTS_AT_SIGN_IN),
            place("/etc/xdg/autostart", STARTS_AT_SIGN_IN),
            place("/etc/systemd", SYSTEM_LOADS),
            place("/usr/lib/systemd", SYSTEM_LOADS),
            place("/lib/systemd", SYSTEM_LOADS),
            place("/etc/init.d", SYSTEM_LOADS),
            place("/etc/rc.local", SYSTEM_LOADS, True),
            place("/etc/profile", SHELL_LOADS, True),
            place("/etc/profile.d", SHELL_LOADS),
            place("/etc/bash.bashrc", SHELL_LOADS, True),
            place("/etc/environment", SHELL_LOADS, True),
            place("/etc/zsh", SHELL_LOADS),
            place("/etc/crontab", SCHEDULED_TASKS, True),
            place("/etc/cron.d", SCHEDULED_TASKS),
            place("/etc/cron.hourly", SCHEDULED_TASKS),
            place("/etc/cron.daily", SCHEDULED_TASKS),
            place("/etc/cron.weekly", SCHEDULED_TASKS),
            place("/etc/cron.monthly", SCHEDULED_TASKS),
            place("/var/spool/cron", SCHEDULED_TASKS),
            place("/etc/ld.so.preload", SYSTEM_LOADS, True),
        ]
    # Every folder on the command path inside the home folder: a user can write there.
    home_key = canonical(home, windows=windows, home=home, env=env)
    for entry in get("PATH", "").split(";" if windows else ":"):
        if entry.strip():
            spot = place(entry.strip(), ON_PATH)
            if spot.path.startswith(home_key + "/"):
                found.append(spot)
    found += [place(path, PYTHON_LOADS if "site-packages" in path else HELIOX_LOADS) for path in extra if path]
    return tuple(spot for spot in found if spot.path)


def _component_place(path: str) -> str:
    """What the card says for a place recognised by its folder names wherever it is; "" when none."""
    parts = path.split("/")
    for index, part in enumerate(parts):
        before = parts[:index]
        if part == "hooks" and before and before[-1] == ".git":
            return GIT_RUNS
        if part == "config" and before and before[-1] == ".git" and index == len(parts) - 1:
            return GIT_RUNS
        if part in {"windowspowershell", "powershell"} and before and before[-1] in {"documents", "my documents"}:
            return SHELL_LOADS
        if part == "start menu" and before[-2:] == ["microsoft", "windows"]:
            return STARTS_AT_SIGN_IN
        if part in {"launchagents", "launchdaemons"} and before and before[-1] == "library":
            return STARTS_AT_SIGN_IN
        if part == "autostart" and before and before[-1] == ".config":
            return STARTS_AT_SIGN_IN
        if part == "extensions" and any(folder in _BROWSER_FOLDERS for folder in before):
            return BROWSER_LOADS
    return ""


def find_in(path: str, places: tuple[Place, ...], *, windows: bool, home: str, env: dict[str, str]) -> Finding | None:
    """Where ``path`` lands among ``places`` (or a place recognised by its folder names, or a launcher type), or
    None when nowhere of the kind. Relative paths are judged against the home folder and the working folder."""
    if not str(path or "").strip():
        return None
    spellings = {canonical(path, windows=windows, home=home, env=env)}
    pure = PureWindowsPath if windows else PurePosixPath
    if not pure(_expand(str(path).strip(), home, env)).is_absolute():
        spellings.add(canonical(path, windows=windows, home=home, env=env, cwd=os.getcwd()))
    for spelled in spellings:
        if not spelled:
            continue
        for spot in places:
            if spelled == spot.path or (not spot.single_file and spelled.startswith(spot.path + "/")):
                return Finding(spelled, spot.what)
        what = _component_place(spelled)
        if what:
            return Finding(spelled, what)
        suffix = os.path.splitext(spelled.rsplit("/", 1)[-1])[1]
        if suffix in LAUNCHER_SUFFIXES:
            return Finding(spelled, "", launcher=suffix)
    return None


# ── This computer's places ──

_override: tuple[tuple[Place, ...], bool, str, dict[str, str]] | None = None


def use_places(places: tuple[Place, ...] | None, *, windows: bool = False, home: str = "", env: dict | None = None):
    """Tests: judge paths against ``places`` (temporary folders standing in for the real ones), or back to this
    computer's own with None."""
    global _override
    _override = None if places is None else (places, windows, home, dict(env or {}))
    _computer_places.cache_clear()
    _cached_finding.cache_clear()


@lru_cache(maxsize=1)
def _computer_places() -> tuple[tuple[Place, ...], bool, str, dict[str, str]]:
    home = os.path.expanduser("~")
    env = dict(os.environ)
    extra: list[str] = []
    try:
        import site

        extra.append(site.getusersitepackages())
    except Exception:
        pass
    try:
        from pathlib import Path

        import pilot

        extra.append(str(Path(pilot.__file__).resolve().parent))  # Heliox's own code
        from pilot.config import CONFIG_DIR

        extra.append(str(CONFIG_DIR))
    except Exception:
        pass
    extra.append(sys.prefix)  # the Python environment Heliox runs in
    windows = os.name == "nt"
    return places_for(sys.platform, home, env, tuple(extra)), windows, home, env


def autorun_finding(path: str) -> Finding | None:
    """Where ``path`` lands among this computer's places (or the test's, ``use_places``). Kept for a short while per
    spelling: a step's tier is read many times while its plan is checked, shown and run."""
    return _cached_finding(str(path or ""), os.getcwd())


def forget_findings() -> None:
    """Judge every path afresh (the executor calls it before a plan runs, so a link made since is followed)."""
    _cached_finding.cache_clear()


@lru_cache(maxsize=256)
def _cached_finding(path: str, _cwd: str) -> Finding | None:
    places, windows, home, env = _override or _computer_places()
    try:
        return find_in(path, places, windows=windows, home=home, env=env)
    except (OSError, ValueError):
        return Finding(path, "a place Heliox could not check")


# ── The file-writing actions and where each one writes ──


def _file_targets(action: Any) -> list[str]:
    params = action.parameters
    return [str(getattr(params, "path", "") or action.target or "")]


def _destination(action: Any) -> list[str]:
    params = action.parameters
    return [str(getattr(params, "destination", "") or "")]


def _output_path(action: Any) -> list[str]:
    return [str(getattr(action.parameters, "output_path", "") or "")]


def _calendar_file(action: Any) -> list[str]:
    return [str(getattr(action.parameters, "file_path", "") or "")]


def _repo(action: Any) -> list[str]:
    params = action.parameters
    return [str(getattr(params, "repo_path", "") or ""), *[str(item) for item in getattr(params, "files", []) or []]]


def write_targets(action: Any) -> list[str]:
    """The paths ``action`` writes a file at, for the action types in WRITES_FILES; [] for every other."""
    from pilot.actions import ActionType

    pick = WRITES_FILES.get(ActionType(action.action_type))
    if pick is None:
        return []
    return [path for path in pick(action) if path and path.strip()]


def _build_writers() -> dict[Any, Any]:
    from pilot.actions import ActionType as A

    return {
        A.FILE_WRITE: _file_targets,  # a write or an append
        A.FILE_COPY: _destination,
        A.FILE_MOVE: _destination,  # a move or a rename
        A.FILE_PERMISSIONS: _file_targets,  # making a file there runnable
        A.GIT_RESOLVE: _file_targets,
        A.GIT_BRANCH: _repo,  # checking out a branch rewrites the working tree
        A.GIT_STAGE: _repo,
        A.GIT_COMMIT: _repo,
        A.DOWNLOAD_FILE: _output_path,
        A.SCREENSHOT: _output_path,
        A.BROWSER_SCREENSHOT: _output_path,
        A.CALENDAR_CREATE_EVENT: _calendar_file,
        A.CALENDAR_SYNC: _calendar_file,
    }


WRITES_FILES: dict[Any, Any] = _build_writers()


__all__ = [
    "LAUNCHER_SUFFIXES",
    "WRITES_FILES",
    "Finding",
    "Place",
    "autorun_finding",
    "canonical",
    "find_in",
    "forget_findings",
    "places_for",
    "use_places",
    "write_targets",
]
