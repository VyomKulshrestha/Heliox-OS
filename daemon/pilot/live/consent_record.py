"""The record of what the person agreed Heliox may read by itself, and when.

One line is added to ``live_consent.jsonl`` in the data folder each time Live or its screen reading is turned on or
off, the mode changes ("only these apps", "every app except these" or "none for now"), or an app joins or leaves either
list. A line holds the time, what changed, the mode and both lists as they are after the change, and how it was done.
A change that lets Heliox read less also says what happens to the window names it recorded before (``KEPT_NAMES``). The
words in it come from the settings and from this file: nothing that was read from an app can reach it, because nothing
here takes any such text.

The record never decides what is read (``focused_text_policy.access_of`` does, from the settings). It is on this
computer only, a person can open it in any text editor, and "Your data" shows it, exports it and clears it.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from pilot.live.focused_text_policy import (
    EVERY_APP_EXCEPT,
    NONE_FOR_NOW,
    NOT_CHOSEN,
    ONLY_THESE,
    access_of,
    excluded_name,
)

FILE_NAME = "live_consent.jsonl"
SHOWN = 200  # the newest entries a listing returns; the file keeps every one

# How a change was made, as the file says it.
BY_CLICK = "a click in the window"
BY_VOICE = "a spoken request"
BY_VOICE_APPROVED = "a spoken request, approved in the window"
BY_TYPING = "a typed request"
BY_TYPING_APPROVED = "a typed request, approved in the window"
BY_FILE = "an edit of the settings file"
BY_FILE_AT_START = "an edit of the settings file, found at start"
BY_RESET = "resetting the settings, in the window"
BY_CARRY_OVER = "carried over from before this version"
BY_START = "already set when this record began"

MODE_WORDS = {
    EVERY_APP_EXCEPT: "every app except these",
    ONLY_THESE: "only these apps",
    NONE_FOR_NOW: "none for now",
    NOT_CHOSEN: "not chosen yet",
}
# Reading less deletes nothing. Which clear action removes what was recorded, and where names stay.
KEPT_NAMES = (
    'Window names recorded earlier are kept. Settings, Your data: Clear on "Activity timeline" removes the ones in the '
    "timeline. The experience ledger (experience.db in the data folder), which Heliox never deletes from, keeps its own."
)
UNKNOWN_MODE = "not understood, so nothing is read"


@dataclass(frozen=True)
class Reading:
    """What Heliox may read by itself, as the settings stand at one moment."""

    live: bool = False
    screen: bool = False
    mode: str = NOT_CHOSEN
    only: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()

    @classmethod
    def of(cls, config: Any) -> Reading:
        live = getattr(config, "live", None)
        access = access_of(config)
        return cls(
            live=bool(getattr(live, "enabled", False)),
            screen=bool(getattr(live, "ocr_fallback", False)),
            mode=access.mode,
            only=access.only,
            excluded=access.excluded,
        )


def _gone(before: tuple[str, ...], after: tuple[str, ...]) -> list[str]:
    """The names in ``before`` that ``after`` no longer holds, compared as the readers compare them."""
    kept = {excluded_name(name) for name in after}
    return [name.strip() for name in before if excluded_name(name) and excluded_name(name) not in kept]


def changes(before: Reading, after: Reading) -> list[dict[str, str]]:
    """What differs between two moments, one item per change; [] when nothing a person agreed to changed."""
    found: list[dict[str, str]] = []
    if before.live != after.live:
        found.append({"what": "live turned on" if after.live else "live turned off"})
    if before.screen != after.screen:
        found.append({"what": "screen reading turned on" if after.screen else "screen reading turned off"})
    if before.mode != after.mode:
        found.append({"what": "mode changed", "to": MODE_WORDS.get(after.mode, UNKNOWN_MODE)})
    for mode, old, new in (
        (ONLY_THESE, before.only, after.only),
        (EVERY_APP_EXCEPT, before.excluded, after.excluded),
    ):
        found += [{"what": "app added", "list": MODE_WORDS[mode], "app": name} for name in _gone(new, old)]
        found += [{"what": "app removed", "list": MODE_WORDS[mode], "app": name} for name in _gone(old, new)]
    return found


def _apps_narrow(before: Reading, after: Reading) -> bool:
    """Whether Heliox may read no app after the change that it could not read before."""
    if after.mode not in (EVERY_APP_EXCEPT, ONLY_THESE):
        return True  # nothing is read
    if before.mode != after.mode:
        return False
    if after.mode == ONLY_THESE:
        return not _gone(after.only, before.only)
    return not _gone(before.excluded, after.excluded)


def only_narrows(before: Reading, after: Reading) -> bool:
    """Whether Heliox may read nothing after the change that it could not read before. The apps count with Live off
    too: screen awareness and the timeline follow the same choice."""
    if after.live and (not before.live or (after.screen and not before.screen)):
        return False
    return _apps_narrow(before, after)


def reads_less(before: Reading, after: Reading) -> bool:
    """Whether some app that Heliox could read before is off limits after the change."""
    if before.mode not in (EVERY_APP_EXCEPT, ONLY_THESE):
        return False
    if before.mode != after.mode:
        return after.mode != EVERY_APP_EXCEPT or bool(after.excluded)
    if after.mode == ONLY_THESE:
        return bool(_gone(before.only, after.only))
    return bool(_gone(after.excluded, before.excluded))


class ConsentRecord:
    """The file. ``add`` raises ``OSError`` when the entry cannot be written, so the caller can undo the change."""

    def __init__(self, path: Path, *, now: Callable[[], datetime] = lambda: datetime.now().astimezone()) -> None:
        self.path = Path(path)
        self._now = now
        self._lock = threading.Lock()

    def add(self, before: Reading, after: Reading, how: str) -> dict[str, Any] | None:
        """Write one entry for everything that changed together, or nothing when nothing did."""
        found = changes(before, after)
        return self._write(found, after, how, KEPT_NAMES if reads_less(before, after) else "") if found else None

    def start(self, now: Reading, *, carried_over: bool = False) -> dict[str, Any] | None:
        """At start: a choice carried over from an earlier version is written down once, so is one that was there
        before this record began, and a difference from the last entry is an edit of the settings file made while Heliox
        was not running."""
        entries = self._entries()
        if carried_over and entries and entries[-1].get("how") == BY_CARRY_OVER:
            carried_over = False  # written at an earlier start, which could not save the settings
        if carried_over or not entries:
            found = [{"what": "live was already on"}] if now.live else []
            if now.mode != NOT_CHOSEN:
                found.append({"what": "mode kept", "to": MODE_WORDS.get(now.mode, UNKNOWN_MODE)})
            return self._write(found, now, BY_CARRY_OVER if carried_over else BY_START) if found else None
        return self.add(self._reading_in(entries[-1]), now, BY_FILE_AT_START)

    def list(self, limit: int = SHOWN) -> list[dict[str, Any]]:
        """The newest entries, newest first."""
        return self._entries()[::-1][:limit]

    def count(self) -> int:
        return len(self._entries())

    # ── the file ──

    def _write(self, found: list[dict[str, str]], after: Reading, how: str, kept: str = "") -> dict[str, Any]:
        entry = {
            "at": self._now().isoformat(timespec="seconds"),
            "changed": found,
            "live": "on" if after.live else "off",
            "screen reading": "on" if after.screen else "off",
            "may read": MODE_WORDS.get(after.mode, UNKNOWN_MODE),
            "only these apps": [name.strip() for name in after.only],
            "every app except these": [name.strip() for name in after.excluded],
            "how": how,
            **({"recorded before": kept} if kept else {}),
        }
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fresh = not self.path.exists()
            with open(self.path, "a+b") as file:
                if file.tell():
                    file.seek(-1, os.SEEK_END)
                    if file.read(1) != b"\n":  # a line cut short by a power loss: this one starts on its own
                        line = "\n" + line
                file.write(line.encode("utf-8"))
                file.flush()
                os.fsync(file.fileno())
            if fresh and os.name != "nt":
                os.chmod(self.path, 0o600)
        return entry

    def _entries(self) -> list[dict[str, Any]]:
        """Every entry, oldest first. A line that is not an entry (cut short, or edited by hand) is passed over."""
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        entries = []
        for line in text.splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and isinstance(entry.get("at"), str) and isinstance(entry.get("changed"), list):
                entries.append(entry)
        return entries

    @staticmethod
    def _reading_in(entry: dict[str, Any]) -> Reading:
        def names(key: str) -> tuple[str, ...]:
            found = entry.get(key)
            return tuple(str(name) for name in found) if isinstance(found, list) else ()

        modes = {words: mode for mode, words in MODE_WORDS.items()}
        return Reading(
            live=entry.get("live") == "on",
            screen=entry.get("screen reading") == "on",
            mode=modes.get(str(entry.get("may read")), str(entry.get("may read"))),
            only=names("only these apps"),
            excluded=names("every app except these"),
        )


__all__ = [
    "BY_CARRY_OVER",
    "BY_CLICK",
    "BY_FILE",
    "BY_FILE_AT_START",
    "BY_RESET",
    "BY_START",
    "BY_TYPING",
    "BY_TYPING_APPROVED",
    "BY_VOICE",
    "BY_VOICE_APPROVED",
    "FILE_NAME",
    "KEPT_NAMES",
    "ConsentRecord",
    "Reading",
    "changes",
    "only_narrows",
    "reads_less",
]
