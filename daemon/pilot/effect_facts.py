"""What an approval card's step sentences may state as a number, measured on this computer just before the card.

A step that deletes, copies or moves a file or folder is measured: whether its target is there, and for a folder how
many files it holds and their size. A step that writes a file or downloads into one is looked up: whether that file is
there and its size. Nothing is read from inside a file and nothing is changed.

The whole card shares one budget (``CARD_MEASURE_SECONDS``). Each folder gets an equal share of what is left when its
turn comes, so one huge folder cannot leave the others unmeasured. A folder whose walk runs out of its share is
"many files" (``Facts.many``) and never a count; a walk that met a link or an unreadable entry gives no number at all.
A sentence (pilot.result_sentences.effect_said) states a number only when it is in ``Facts``.

The walk is the world model's own (pilot.security.risk_observation.measure_tree_size): it follows no link or
junction and reads only metadata. A network path, a relative path and an empty one are not measured.
"""

from __future__ import annotations

import logging
import os
import stat as stat_module
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from pilot.actions import ActionType

logger = logging.getLogger(__name__)

CARD_MEASURE_SECONDS = 1.0

# Steps whose target is walked when it is a folder (its files counted and summed), and steps whose file is only
# looked up (there or not, and its size).
_WALKED = {ActionType.FILE_DELETE, ActionType.FILE_COPY, ActionType.FILE_MOVE}
_LOOKED_UP = {ActionType.FILE_WRITE: "path", ActionType.DOWNLOAD_FILE: "output_path"}


@dataclass(frozen=True)
class Facts:
    """What was measured about one step's target. ``exists`` is None when nothing was looked at."""

    exists: bool | None = None
    is_dir: bool = False
    files: int | None = None  # every file under the folder, only when the walk finished
    size: int | None = None  # bytes: the file's size, or the folder's total when the walk finished
    many: bool = False  # the folder's walk ran out of its share of the budget


NOTHING = Facts()


def _target(action: Any) -> str:
    kind = getattr(action, "action_type", None)
    params = getattr(action, "parameters", None)
    if kind in _LOOKED_UP:
        return str(getattr(params, _LOOKED_UP[kind], "") or "").strip()
    if kind in _WALKED:
        return str(getattr(params, "path", "") or getattr(action, "target", "") or "").strip()
    return ""


def _usable(path: str) -> str:
    """The path to measure, or "" for one that is not measured (empty, relative, or on a network share)."""
    from pilot.security.risk_observation import _is_network_path

    if not path:
        return ""
    full = os.path.expanduser(path)
    if not os.path.isabs(full) or _is_network_path(full):
        return ""
    return full


def look_up(
    actions: Sequence[Any], *, lstat: Callable[[str], os.stat_result] = os.lstat
) -> tuple[list[Facts], list[tuple[int, str]]]:
    """The quick part, one metadata lookup per step: ``Facts`` for each step whose target is a file or is missing,
    and the (step, path) of each folder still to be walked. Never raises."""
    facts: list[Facts] = [NOTHING] * len(actions)
    folders: list[tuple[int, str]] = []
    for index, action in enumerate(actions):
        try:
            path = _usable(_target(action))
        except Exception:  # noqa: BLE001 - a step that cannot be looked at gets no facts
            continue
        if not path:
            continue
        try:
            found = lstat(path)
        except FileNotFoundError:
            facts[index] = Facts(exists=False)
            continue
        except (OSError, ValueError):
            continue
        if stat_module.S_ISDIR(found.st_mode):
            if getattr(action, "action_type", None) in _WALKED:
                folders.append((index, path))
            else:
                facts[index] = Facts(exists=True, is_dir=True)
            continue
        facts[index] = Facts(exists=True, size=int(found.st_size))
    return facts, folders


def walk_folders(
    facts: list[Facts],
    folders: Sequence[tuple[int, str]],
    *,
    budget: float = CARD_MEASURE_SECONDS,
    clock: Callable[[], float] = time.perf_counter,
    measure: Callable[..., Any] | None = None,
) -> list[Facts]:
    """The slow part: each folder walked within its share of ``budget`` (what is left, split over the folders still
    to walk). Returns ``facts`` with the folders' entries filled in. Never raises."""
    from pilot.security.risk_observation import measure_tree_size

    walk = measure or measure_tree_size
    facts = list(facts)
    end = clock() + budget
    for turn, (index, path) in enumerate(folders):
        share = (end - clock()) / (len(folders) - turn)
        if share <= 0:
            facts[index] = Facts(exists=True, is_dir=True, many=True)
            continue
        try:
            tree = walk(path, deadline=clock() + share, clock=clock)
        except Exception:  # noqa: BLE001 - a step that cannot be measured is said without a number
            logger.debug("Could not measure %s for the approval card", path, exc_info=True)
            tree = None
        if tree is None:
            facts[index] = Facts(exists=True, is_dir=True)
        elif tree.complete:
            facts[index] = Facts(exists=True, is_dir=True, files=int(tree.files), size=int(tree.bytes))
        else:
            facts[index] = Facts(exists=True, is_dir=True, many=bool(tree.stopped_early))
    return facts


def measure_card(
    actions: Sequence[Any],
    *,
    budget: float = CARD_MEASURE_SECONDS,
    clock: Callable[[], float] = time.perf_counter,
    measure: Callable[..., Any] | None = None,
    lstat: Callable[[str], os.stat_result] = os.lstat,
) -> list[Facts]:
    """One ``Facts`` per step, in order (``look_up`` then ``walk_folders``). Never raises."""
    facts, folders = look_up(actions, lstat=lstat)
    return walk_folders(facts, folders, budget=budget, clock=clock, measure=measure)
