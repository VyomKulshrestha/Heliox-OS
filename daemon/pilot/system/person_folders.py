"""Where the person's own folders are, as each system names them: Desktop, Documents, Downloads, Pictures, Music, Videos.

- Windows: the known folders (SHGetKnownFolderPath), which follow a folder that was moved or that OneDrive keeps;
- macOS: the folders in the home folder. They have these names on disk in every language (Finder only shows translated
  ones), and films are in "Movies";
- Linux and the like: the XDG user directories in ``user-dirs.dirs``, which holds translated names ("Dokumente").

The folder of the plain name in the home folder counts too when it exists: files stay behind there after a move. Under a
home folder that is not this account's own (HOME and USERPROFILE pointed elsewhere, as in tests and CI) Windows' answer
would be the real account's folder, so only the folders under that home are used.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

# The name used here and in a request -> (Windows' FOLDERID, the XDG name, the name on macOS)
_NAMES = {
    "Desktop": ("B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "DESKTOP", "Desktop"),
    "Documents": ("FDD39AD0-238F-46AF-ADB4-6C85480369C7", "DOCUMENTS", "Documents"),
    "Downloads": ("374DE290-123F-4565-9164-39C4925E467B", "DOWNLOAD", "Downloads"),
    "Pictures": ("33E28130-4E1E-4676-835A-98395C3BC3BB", "PICTURES", "Pictures"),
    "Music": ("4BD8D571-6D19-48D3-BE97-422220080E43", "MUSIC", "Music"),
    "Videos": ("18989B1D-99B5-455B-841C-AB7C74E4DDFC", "VIDEOS", "Movies"),
}


def is_account_home(home: Path) -> bool:
    """Whether ``home`` is this account's own home folder, not one that HOME or USERPROFILE was pointed at."""
    from pilot.real_folders import account_home

    real = account_home()
    try:
        return real is not None and os.path.samefile(home, real)
    except OSError:
        return False


def windows_known_folder(name: str) -> Path | None:
    """The known folder of that name, or None when Windows does not say."""
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(_NAMES[name][0]).bytes_le)
        found = ctypes.c_wchar_p()
        shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
        if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, wintypes.HANDLE(0), ctypes.byref(found)) != 0:
            return None
        try:
            return Path(found.value) if found.value else None
        finally:
            ctypes.windll.ole32.CoTaskMemFree(found)  # type: ignore[attr-defined]
    except (OSError, AttributeError, ValueError):
        return None


def xdg_folder(xdg_name: str, home: Path, config_home: str | None = None) -> Path | None:
    """XDG_<name>_DIR from user-dirs.dirs ("$HOME/Bilder"), when it is set to a folder other than the home folder
    itself (the spec's way of turning it off). Read as text, as xdg-user-dir does; no shell is run."""
    base = Path(config_home) if config_home and os.path.isabs(config_home) else home / ".config"
    try:
        text = (base / "user-dirs.dirs").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith(f"XDG_{xdg_name}_DIR="):
            continue
        value = line.split("=", 1)[1].strip().strip('"')
        if value.startswith("$HOME"):
            value = str(home) + value[len("$HOME") :]
        elif not value.startswith("/"):
            return None  # the spec allows only $HOME/... or an absolute path
        folder = Path(value)
        return None if folder == home else folder
    return None


def person_folders(
    platform: str | None = None,
    home: Path | None = None,
    *,
    own_home: bool | None = None,
    known: Callable[[str], Path | None] = windows_known_folder,
    config_home: str | None = None,
) -> dict[str, list[Path]]:
    """The folders that exist for each name, the system's own place for it first."""
    platform = platform or sys.platform
    if home is None:
        home, config_home = Path.home(), config_home or os.environ.get("XDG_CONFIG_HOME")
    if platform == "win32" and own_home is None:
        own_home = is_account_home(home)
    found: dict[str, list[Path]] = {}
    for name, (_folder_id, xdg_name, mac_name) in _NAMES.items():
        if platform == "win32":
            place = known(name) if own_home else None
        elif platform == "darwin":
            place = home / mac_name
        else:
            place = xdg_folder(xdg_name, home, config_home)
        folders = [folder for folder in dict.fromkeys((place, home / name)) if folder is not None]
        found[name] = [folder for folder in folders if folder.is_dir()]
    return found


def person_roots(platform: str | None = None, home: Path | None = None, **system: object) -> list[Path]:
    """Every folder of ``person_folders``, then what OneDrive keeps in the home folder, each once."""
    folders = [folder for found in person_folders(platform, home, **system).values() for folder in found]  # type: ignore[arg-type]
    folders += sorted(path for path in (home or Path.home()).glob("OneDrive*") if path.is_dir())
    return list(dict.fromkeys(folders))


__all__ = ["is_account_home", "person_folders", "person_roots", "windows_known_folder", "xdg_folder"]
