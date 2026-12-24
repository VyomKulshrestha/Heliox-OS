"""Keeps tools that run outside the test suite out of the person's real Heliox folders.

Anything that starts a Heliox server or opens Heliox's stores outside the daemon itself (the conversation bench, the
session eval, measuring scripts, replay tools that build a real listener) calls ``refuse_real_folders(purpose)``
first. It returns where the folders are and raises ``RealFoldersRefused`` unless one of these holds:

- the folders are a test root (``use_scratch_folders(root)``, the same marked folder the test suite uses: every
  Heliox folder, including ``~/.cache/heliox`` and setup's ``~/.config/heliox-os``, moves under it);
- every Heliox folder is under a fake home, a home folder that is not this account's own (HOME and USERPROFILE
  pointed at an empty folder, and on Linux XDG_RUNTIME_DIR inside it too);
- the caller passed ``allow_real=True``, which a tool sets only from an explicit ``--real-folders`` on its command
  line. The daemon's own entry point is the one caller that sets it without a flag.

The settings are covered too: PilotConfig.save refuses outside the daemon on the real folders, paid run or not.

A paid run, under a scratch root, reads the person's provider settings with ``apply_owner_model_settings(config)``
(copied onto its own config, whose save writes its own folder) and records what it spent with
``async with real_budget_tracker(config.model) as budget:``, the one intended write to the real folders; the block
closes the store when the run ends, so the spend lands in pilot.db. Its close leaves a one-line note (in the run's
own folder, PAID_RUN_NOTES) and remembers the stamp it left on the store, so a check
that lists the person's data folder before and after the run (``who_changed``, ``describe_changes``) can say
"changed by this approved paid run" for those files and "changed by something this run cannot name" for any other.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

REAL_FOLDERS_FLAG = "--real-folders"

_daemon_entry = False


class RealFoldersRefused(RuntimeError):
    """A tool outside the daemon was about to use the person's real Heliox folders."""


def enter_as_daemon() -> None:
    """Called by the daemon's own entry point (pilot.server.main): its folders are the real ones."""
    global _daemon_entry
    _daemon_entry = True


def is_daemon() -> bool:
    return _daemon_entry


def wants_real_folders(argv: list[str] | None = None) -> bool:
    """True when the command line carries the explicit --real-folders flag."""
    return REAL_FOLDERS_FLAG in (sys.argv[1:] if argv is None else argv)


def require_real_folders_flag(tool: str, argv: list[str] | None = None) -> None:
    """For the owner's own tools that read or write their real Heliox data on purpose: without --real-folders on
    the command line they stop here and say why (OWNER_TOOLS in tests/test_real_folders.py lists them)."""
    if not wants_real_folders(argv):
        raise SystemExit(
            f"{tool} reads or writes your real Heliox data. Run it again with {REAL_FOLDERS_FLAG} if that is what "
            "you want."
        )


def use_scratch_folders(
    root: Path | None = None, *, real_credentials: tuple[str, ...] = (), allow_screen: bool = False
) -> Path:
    """Lay every Heliox folder out under ``root`` for this process and the processes it starts.

    Two lines at the top of a script, before anything imports pilot.config (the folders are fixed when it loads):

        from pilot.real_folders import use_scratch_folders
        use_scratch_folders()

    Without ``root``, a new temporary folder that is removed when the process ends. With one (a bench that keeps
    its downloaded models between runs), that folder, kept. Writes the marker pilot.config looks for, so a stray
    HELIOX_TEST_ROOT without it is still ignored. Under a test root already (a tool imported by the test suite, or
    started by a tool that set one up), that root stays and is returned.

    The credential store goes with the folders: secrets are kept in the root's own store, and this computer's store
    (Credential Manager, the keychain, the Secret Service) is refused (pilot.security.credential_store).
    ``real_credentials`` names the model provider keys a trial run may read from this computer's store, read only,
    such as ``("claude",)``; nothing else is read from it, and the processes this one starts get none (they name
    their own). The default is none. Under the test suite there is no store at all, and nothing is read.

    The screen goes with them too: a daemon under a scratch root has a new profile, in which no choice of apps was made,
    so nothing in it reads the screen, the windows or the clipboard by itself, and any read of the real ones is refused
    and counted (pilot.system.screen_guard). ``allow_screen=True`` is the only way to lift that, for this process alone;
    under the test suite it changes nothing.
    """
    from pilot.security import credential_store

    credential_store.check_readable(real_credentials)
    from_config = sys.modules.get("pilot.config")
    active = getattr(from_config, "_TEST_ROOT", None) if from_config is not None else _marked_root()
    if active is not None:
        credential_store.isolate(active)
        credential_store.allow_real_reads(real_credentials)
        _keep_off_the_screen(allow_screen)
        return active
    if from_config is not None:
        raise RuntimeError("use_scratch_folders() must run before pilot.config is imported")
    if root is None:
        import atexit
        import shutil
        import tempfile

        root = Path(tempfile.mkdtemp(prefix="heliox-scratch-"))
        atexit.register(shutil.rmtree, root, True)
    root = Path(root).resolve()
    for layout in (".config", ".local/share", ".local/state", "runtime"):
        (root / layout / "heliox-os").mkdir(parents=True, exist_ok=True)
    (root / ".heliox-test-root").write_text("A scratch root for a Heliox tool; see pilot/real_folders.py", "utf-8")
    os.environ["HELIOX_TEST_ROOT"] = str(root)
    credential_store.isolate(root)
    credential_store.allow_real_reads(real_credentials)
    _keep_off_the_screen(allow_screen)
    return root


def _keep_off_the_screen(allow_screen: bool) -> None:
    """This process refuses reads of the real screen, or, only when its script asked by name, counts them. A script
    that tried says so in one line on stderr when it ends."""
    from pilot.system import screen_guard

    screen_guard.install()
    if allow_screen and "pytest" not in sys.modules:
        screen_guard.allow()
    screen_guard.report_at_exit()


def _marked_root() -> Path | None:
    """The test root HELIOX_TEST_ROOT names, when it carries the marker (pilot.config's own rule)."""
    named = os.environ.get("HELIOX_TEST_ROOT", "").strip()
    return Path(named) if named and (Path(named) / ".heliox-test-root").is_file() else None


def account_home() -> Path | None:
    """This account's own home folder, whatever HOME and USERPROFILE say; None when the system cannot tell."""
    if sys.platform == "win32":
        try:
            import ctypes
            import uuid
            from ctypes import wintypes

            folder_id = uuid.UUID("5E6C858F-0E22-4760-9AFE-EA3317B67173")  # FOLDERID_Profile
            guid = (ctypes.c_byte * 16).from_buffer_copy(folder_id.bytes_le)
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
    try:
        import pwd

        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError, OSError):
        return None


def heliox_folders() -> dict[str, Path]:
    """Every folder Heliox reads or writes, as pilot.config resolved them for this process."""
    from pilot import config

    return {
        "config": config.CONFIG_DIR,
        "data": config.DATA_DIR,
        "state": config.STATE_DIR,
        "runtime": config.RUNTIME_DIR,
        "cache": config.CACHE_DIR,
        "setup": config.SETUP_DIR,
    }


def _key(path: Path) -> str:
    text = os.path.normpath(os.path.abspath(os.path.realpath(path)))
    return text.casefold() if sys.platform in ("win32", "darwin") else text


def _under(path: Path, root: Path) -> bool:
    inner, outer = _key(path), _key(root)
    return inner == outer or inner.startswith(outer.rstrip(os.sep) + os.sep)


def where_folders_are() -> tuple[str, list[str]]:
    """("test root" | "fake home" | "real", the folders outside the fake home when that is what made it real)."""
    from pilot import config

    if config._TEST_ROOT is not None:
        return "test root", []
    return classify(Path.home(), account_home(), heliox_folders())


def classify(home: Path, own: Path | None, folders: dict[str, Path]) -> tuple[str, list[str]]:
    """ "fake home" when ``home`` is not the account's own and every folder is under it; "real" otherwise, with the
    folders that are outside the fake home (on Linux the runtime folder, on Windows LOCALAPPDATA's, an XDG one)."""
    if own is None or _key(home) == _key(own):
        return "real", []
    outside = [f"{name} {path}" for name, path in folders.items() if not _under(path, home)]
    return ("fake home", []) if not outside else ("real", outside)


def refuse_real_folders(purpose: str, *, allow_real: bool = False, honour_flag: bool = True) -> str:
    """Raise RealFoldersRefused unless Heliox's folders are a test root, a fake home, or real ones explicitly allowed.

    ``honour_flag=False``: --real-folders does not allow it either; only the daemon does (the wake-word calibration,
    which a replay tool reading the person's settings on purpose must still not change).
    Returns "test root", "fake home" or "real" (the last only when allowed)."""
    kind, outside = where_folders_are()
    if kind != "real" or allow_real or _daemon_entry or (honour_flag and wants_real_folders()):
        return kind
    detail = f" ({'; '.join(outside)} would still be the real ones)" if outside else ""
    raise RealFoldersRefused(
        f"{purpose} would use this person's real Heliox folders{detail}. Run it under a scratch root "
        "(pilot.real_folders.use_scratch_folders, before importing pilot.config) or a fake home, or pass "
        f"{REAL_FOLDERS_FLAG} to use the real ones on purpose."
    )


def _owner_folder(variable: str, fallback: str) -> Path:
    """One of the person's real Heliox folders, from this account's home and the XDG variable (pilot.config's rule
    without a test root)."""
    home = account_home() or Path.home()
    value = os.environ.get(variable, "").strip()
    return (Path(value) if value and Path(value).is_absolute() else home / fallback) / "heliox-os"


def real_budget_db() -> Path:
    """The person's real budget tracker store, for a paid run that must count what it spent where the daemon does."""
    return _owner_folder("XDG_DATA_HOME", ".local/share") / "pilot.db"


# Where a paid run notes each write it made to the person's folders: a file in the run's own state folder.
PAID_RUN_NOTES = "paid-run-writes.txt"
PAID_RUN = "changed by this approved paid run (what it spent, through the budget tracker)"
UNKNOWN = "changed by something this run cannot name"

# (size, modified ns) each file of the person's budget store had just after this run's own last write to it.
_paid_stamps: dict[str, tuple[int, int]] = {}


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        info = os.stat(path)
    except OSError:
        return None
    return info.st_size, info.st_mtime_ns


def _note_paid_write(db: Path, purpose: str, step: str) -> None:
    """After the budget tracker closed the person's store: remember the stamps the store and SQLite's own journal
    files beside it have now (a file that is gone is forgotten), and add one line to the run's notes. Never raises:
    the note is for the check."""
    for file in (
        db,
        db.with_name(db.name + "-wal"),
        db.with_name(db.name + "-shm"),
        db.with_name(db.name + "-journal"),
    ):
        stamp = _stamp(file)
        if stamp is None:
            _paid_stamps.pop(_key(file), None)
        else:
            _paid_stamps[_key(file)] = stamp
    try:
        from datetime import datetime

        from pilot.config import STATE_DIR

        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with open(STATE_DIR / PAID_RUN_NOTES, "a", encoding="utf-8") as notes:
            notes.write(f"{datetime.now().isoformat(timespec='seconds')} {purpose}: {step} {db}\n")
    except OSError:
        pass


def who_changed(path: str | Path, stamp: tuple[int, int] | None) -> str:
    """Why a file of the person's folders has ``stamp`` (size, modified ns; None when it is gone) after this run:
    PAID_RUN when this run's own budget tracker left exactly that stamp, UNKNOWN otherwise."""
    return PAID_RUN if stamp is not None and _paid_stamps.get(_key(Path(path))) == stamp else UNKNOWN


def describe_changes(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> list[tuple[str, str]]:
    """The files that changed between two listings of the person's folders (name -> (size, modified ns)), each with
    who changed it: [(path, PAID_RUN or UNKNOWN)], sorted by path."""
    changed = {path for path in set(before) | set(after) if before.get(path) != after.get(path)}
    return [(path, who_changed(path, after.get(path))) for path in sorted(changed)]


class PaidRunBudget:
    """What ``real_budget_tracker`` hands out: a block, never a bare tracker.

        async with real_budget_tracker(config.model, "the session eval") as budget:
            ...  # budget is the BudgetTracker; its spend goes to the person's pilot.db

    On entry the tracker opens the person's store; on exit, also when the block raises, it closes it, so what the run
    spent is checkpointed into pilot.db (not left in pilot.db-wal) and its SQLite worker threads end with it. The
    note for ``who_changed`` is taken after that close, so it describes the store as the run left it. Used without
    ``async with``, any use fails at once: a tracker nobody closes leaves the spend half-landed and the process
    unable to exit."""

    def __init__(self, model_config: Any, purpose: str) -> None:
        self._model_config = model_config
        self._purpose = purpose
        self._tracker: Any = None
        self._entered = False

    async def __aenter__(self) -> Any:
        if self._entered:
            raise RuntimeError("a paid run's budget block can be entered once")
        from pilot.models.budget_tracker import BudgetTracker

        self._entered = True
        tracker = BudgetTracker(self._model_config, str(real_budget_db()))
        try:
            await tracker.initialize()
        except BaseException:
            await tracker.close()
            _note_paid_write(real_budget_db(), self._purpose, "could not open, and closed")
            raise
        self._tracker = tracker
        return tracker

    async def __aexit__(self, *exc_info: Any) -> None:
        tracker, self._tracker = self._tracker, None
        if tracker is None:
            return
        try:
            await tracker.close()
        finally:
            _note_paid_write(real_budget_db(), self._purpose, "recorded its spend and closed")

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError(
            f"real_budget_tracker(...).{name}: use it as `async with real_budget_tracker(config.model) as budget:` so "
            "the person's store is closed when the run ends, also when it fails"
        )


def real_budget_tracker(model_config: Any, purpose: str = "a paid run") -> PaidRunBudget:
    """The one write a paid run makes to the real folders: its spend, through the budget tracker, into the person's
    own store, as an ``async with`` block (PaidRunBudget). Nothing else of the real data folder is opened; the run's
    server and stores stay in its own folder."""
    return PaidRunBudget(model_config, purpose)


# The sections a run outside the daemon may copy from the person's settings: the provider and model ([model]), how
# the voice hears and speaks ([voice]) and the conversation's models and reply length ([conversation]).
OWNER_SECTIONS = ("model", "voice", "conversation")
# Never copied: this computer's devices. A bench feeds recorded files and chooses its own device.
NOT_COPIED = {"voice": frozenset({"input_device", "headset_input_choices", "tts_device"})}


def owner_settings(section: str) -> dict[str, Any]:
    """One section of the person's settings, read only and returned as a copy; {} when missing or unreadable.

    A run outside the daemon (a paid eval, the bench) needs the provider, the model and the voice the person chose.
    It reads them here and applies them to a config of its own folder, so it never holds a config object whose save
    would write the person's file. The file is found from the account's home as the system names it, not from HOME.
    """
    import tomllib

    if section not in OWNER_SECTIONS:
        raise ValueError(f"not a section a run may copy: {section!r} (one of {', '.join(OWNER_SECTIONS)})")
    path = _owner_folder("XDG_CONFIG_HOME", ".config") / "config.toml"
    try:
        found = tomllib.loads(path.read_text(encoding="utf-8")).get(section, {})
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}
    return dict(found) if isinstance(found, dict) else {}


def _owner_heliox_folders() -> list[Path]:
    home = account_home() or Path.home()
    return [
        _owner_folder("XDG_CONFIG_HOME", ".config"),
        _owner_folder("XDG_DATA_HOME", ".local/share"),
        _owner_folder("XDG_STATE_HOME", ".local/state"),
        home / ".config" / "heliox-os",
        home / ".cache" / "heliox",
        home / "AppData" / "Local" / "heliox-os",
        home / "Library" / "Caches" / "heliox-os",
    ]


def _points_into_owner_folders(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        path = Path(value).expanduser()
    except (TypeError, ValueError):
        return False
    return path.is_absolute() and any(_under(path, folder) for folder in _owner_heliox_folders())


def apply_owner_settings(
    config: Any,
    sections: tuple[str, ...] = ("model",),
    *,
    only: tuple[str, ...] = (),
    skip: tuple[str, ...] = (),
) -> list[str]:
    """Copy fields of the person's settings onto ``config`` (one whose files are in the run's own folder).

    ``only`` names the fields to copy as "section.name". For [voice] and [conversation] it must name at least one: a
    setting added to those sections later is then not copied into a run by default (ValueError otherwise). [model]
    with no field named copies every field this version knows. ``skip`` leaves out "section.name" fields or whole
    sections. Returns "section.name" for each field copied.

    Never copied, even when named: a field this version does not know, the device fields (NOT_COPIED), and a text value
    that is a path inside the person's Heliox folders (a model folder in their data folder, say): through it the run
    would read or write their folder again."""
    copied = []
    for section in sections:
        if section in skip:
            continue
        named = {entry.split(".", 1)[1] for entry in only if entry.startswith(f"{section}.")}
        if not named and section != "model":
            raise ValueError(f"name the [{section}] fields to copy with only=, as 'section.name'")
        target = getattr(config, section)
        for name, value in owner_settings(section).items():
            if (named and name not in named) or f"{section}.{name}" in skip or name in NOT_COPIED.get(section, ()):
                continue
            if not hasattr(target, name) or _points_into_owner_folders(value):
                continue
            setattr(target, name, value)
            copied.append(f"{section}.{name}")
    return copied


def owner_model_settings() -> dict[str, Any]:
    """The [model] section of the person's settings, read and copied (see owner_settings)."""
    return owner_settings("model")


def apply_owner_model_settings(config: Any) -> list[str]:
    """The person's [model] settings copied onto ``config``; returns the bare names (see apply_owner_settings)."""
    return [name.split(".", 1)[1] for name in apply_owner_settings(config, ("model",))]


def allow_owner_model_key(config: Any) -> tuple[str, ...]:
    """For a paid run under scratch folders that learns its provider from the settings: the key of
    ``config.model.cloud_provider`` (and its backup keys) may be read, read only, from this computer's credential
    store (pilot.security.credential_store.allow_real_reads). Returns the names; () for a local model, under the test
    suite, where nothing is read, and outside scratch folders, where the store is this computer's anyway."""
    from pilot.security import credential_store

    provider = str(getattr(getattr(config, "model", None), "cloud_provider", "") or "")
    if credential_store.isolated() is None or provider not in credential_store.MODEL_PROVIDERS:
        return ()
    return credential_store.allow_real_reads([provider, *(f"{provider}_backup_{n}" for n in range(1, 6))])
