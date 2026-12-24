"""Whether this Heliox ran before it asked which apps it may read, decided once, at the daemon's first start.

From 0.18.0 Heliox reads nothing by itself until the person has chosen which apps it may read
(``focused_text_policy.AppAccess``). Earlier versions read every app except a list and never asked. So a profile whose
settings hold no ``[live] app_mode`` is one of two things, and ``settle`` tells them apart before anything else opens
the data folder:

- **ran before**: it keeps "every app except these", written into its settings, and the record of what Heliox may read
  gets an entry that says the choice was carried over. Any one of these says so: the first-run screen was finished
  (``first_run_complete``), Live was on, the last version seen (``last_version.txt``) is older than 0.18.0, or the data
  folder holds ``pilot.db``, which every version makes at its first start;
- **new**: nothing is chosen, nothing is read, and the first-run screen asks.

A file in the data folder (``MARKER``) says that this was settled, so what a new install writes on its first day is
never taken for an earlier version's on the second. With it there, settings without the choice (deleted, or put back
from an older copy) mean "ask", and so does a last version of 0.18.0 or newer: when it is not certain that an earlier
version ran, nothing is read. Heliox's own backups hold neither the settings nor this file, so restoring one changes
nothing here.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from pilot.live.focused_text_policy import EVERY_APP_EXCEPT

logger = logging.getLogger("pilot.live.first_choice")

ASKS_FROM = (0, 18, 0)
MARKER = "app_choice_settled.json"
EARLIER_STORE = "pilot.db"

CHOSEN = "chosen"  # the settings hold the setting, whatever its value
CARRIED = "carried over"
NEW = "new"
ASK = "ask"  # settled before, and the choice is gone since: nothing is read until the person chooses again
UNREADABLE = "unreadable"  # the settings file cannot be read: nothing is read, and nothing is written


def _release(version: str | None) -> tuple[int, ...] | None:
    found = re.match(r"\s*v?(\d+)\.(\d+)(?:\.(\d+))?", version or "")
    return tuple(int(part or 0) for part in found.groups()) if found else None


def ran_before(config: Any, data_dir: Path, last_version: str | None) -> bool:
    """Whether a version that did not ask yet ran with this profile. Only for settings without the choice in them."""
    if last_version:
        release = _release(last_version)
        if release is None or release >= ASKS_FROM:
            return False  # a version that asks, or one that cannot be told: nothing is carried over
        return True
    return bool(
        getattr(config, "first_run_complete", False)
        or getattr(getattr(config, "live", None), "enabled", False)
        or (data_dir / EARLIER_STORE).is_file()
    )


def settle(config: Any, data_dir: Path, last_version: str | None) -> str:
    """Decide it for ``config`` as loaded from disk, and write the answer down. Returns what was found. A config that
    was made in memory (a test, a tool) has nothing to settle and is returned as CHOSEN."""
    if getattr(config, "load_errors", None):
        return UNREADABLE
    marker = Path(data_dir) / MARKER
    if getattr(config, "_app_mode_missing", None) is not True:
        return CHOSEN
    if marker.exists():
        return ASK
    if not ran_before(config, Path(data_dir), last_version):
        _mark(marker, NEW)
        return NEW
    config.live.app_mode = EVERY_APP_EXCEPT
    config._live_carried_over = True
    try:
        config.save()
    except Exception:
        # It holds for this run. If the settings still cannot be saved by then, the next start asks instead.
        logger.warning("The carried-over choice of apps could not be saved", exc_info=True)
    else:
        config._app_mode_missing = False
        _mark(marker, CARRIED)
    return CARRIED


def _mark(marker: Path, found: str) -> None:
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"which apps Heliox may read": found}) + "\n", encoding="utf-8")
    except OSError:
        logger.warning("The first start could not be written down", exc_info=True)


__all__ = ["ASK", "CARRIED", "CHOSEN", "MARKER", "NEW", "UNREADABLE", "ran_before", "settle"]
