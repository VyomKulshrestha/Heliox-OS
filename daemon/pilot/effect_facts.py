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

From the event loop (``measure_card_async``) every lookup and the walk run on threads within the same budget, so a
network mount that stops answering (one the path test cannot tell from a local disk) delays no card past it.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import os
import stat as stat_module
import threading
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


@dataclass(frozen=True)
class _Found:
    """One target looked up: the path measured ("" when it is not measured), and its metadata or that it is missing."""

    path: str = ""
    stat: Any = None
    missing: bool = False


def _find(target: str, lstat: Callable[[str], os.stat_result]) -> _Found:
    """The metadata lookup for one target. It may block (a network mount that does not answer). Never raises."""
    try:
        path = _usable(target)
    except Exception:  # noqa: BLE001 - a step that cannot be looked at gets no facts
        return _Found()
    if not path:
        return _Found()
    try:
        return _Found(path=path, stat=lstat(path))
    except FileNotFoundError:
        return _Found(path=path, missing=True)
    except (OSError, ValueError):
        return _Found()


def _place(action: Any, found: _Found, index: int, facts: list[Facts], folders: list[tuple[int, str]]) -> None:
    """Put what ``_find`` found for step ``index`` into ``facts``, or its folder into ``folders`` for the walk."""
    if not found.path:
        return
    if found.missing:
        facts[index] = Facts(exists=False)
        return
    if found.stat is None:
        return
    if stat_module.S_ISDIR(found.stat.st_mode):
        if getattr(action, "action_type", None) in _WALKED:
            folders.append((index, found.path))
        else:
            facts[index] = Facts(exists=True, is_dir=True)
        return
    facts[index] = Facts(exists=True, size=int(found.stat.st_size))


def look_up(
    actions: Sequence[Any], *, lstat: Callable[[str], os.stat_result] = os.lstat
) -> tuple[list[Facts], list[tuple[int, str]]]:
    """The quick part, one metadata lookup per step: ``Facts`` for each step whose target is a file or is missing,
    and the (step, path) of each folder still to be walked. Runs on the caller's thread (``measure_card_async``
    is the one for the event loop). Never raises."""
    facts: list[Facts] = [NOTHING] * len(actions)
    folders: list[tuple[int, str]] = []
    for index, action in enumerate(actions):
        try:
            target = _target(action)
        except Exception:  # noqa: BLE001 - a step that cannot be looked at gets no facts
            continue
        _place(action, _find(target, lstat), index, facts, folders)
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


# ── from the event loop ──────────────────────────────────────────────
#
# A lookup or a walk on a network mount that stopped answering blocks its thread until the mount times out, which
# can take minutes. So each runs on its own daemon thread (a daemon's exit never waits for one), the card waits for
# it only within its budget, and a target whose lookup is still blocked from an earlier card is not looked up again:
# the new card waits on the same lookup, so a dead mount holds at most one thread per target.

# Time the walk may take past the card's budget to hand back what it measured: the walk stops itself at the budget
# (walk_folders), and this only covers the return from its thread.
WALK_GRACE_SECONDS = 0.25

_running_lock = threading.Lock()
_lookups: dict[str, concurrent.futures.Future[_Found]] = {}  # target -> its lookup, while it runs
_walking: set[str] = set()  # folders whose walk is still running


def _on_thread(work: Callable[[], Any], name: str, done: Callable[[], None]) -> concurrent.futures.Future[Any]:
    """Run ``work`` on a new daemon thread; ``done`` runs when it ends. Cancelling the future returned does nothing:
    the thread runs on, and the future keeps its result for whoever still waits on it."""
    future: concurrent.futures.Future[Any] = concurrent.futures.Future()
    future.set_running_or_notify_cancel()

    def run() -> None:
        try:
            future.set_result(work())
        except BaseException as error:  # noqa: BLE001 - handed to whoever waits on the future
            future.set_exception(error)
        finally:
            done()

    threading.Thread(target=run, name=name, daemon=True).start()
    return future


def _lookup_for(target: str, lstat: Callable[[str], os.stat_result]) -> concurrent.futures.Future[_Found]:
    """The running lookup of ``target``, or a new one when none is running."""
    with _running_lock:
        running = _lookups.get(target)
        if running is not None:
            return running

        def forget() -> None:
            with _running_lock:
                if _lookups.get(target) is future:
                    del _lookups[target]

        future = _on_thread(lambda: _find(target, lstat), "card-lookup", forget)
        _lookups[target] = future
        return future


async def _answer(work: concurrent.futures.Future[Any], timeout: float) -> Any:
    """What ``work`` gave, waiting at most ``timeout`` seconds (TimeoutError when it has not answered by then)."""
    from pilot.timeouts import bounded

    if work.done():  # answered already, even when no time is left
        return work.result()
    return await bounded(asyncio.wrap_future(work), timeout=timeout)


async def measure_card_async(
    actions: Sequence[Any],
    *,
    budget: float = CARD_MEASURE_SECONDS,
    clock: Callable[[], float] = time.perf_counter,
    measure: Callable[..., Any] | None = None,
    lstat: Callable[[str], os.stat_result] = os.lstat,
) -> list[Facts]:
    """``measure_card`` for the event loop: every lookup and the walk run off it, all within ``budget``. A step
    whose lookup or walk has not answered when the budget is spent has no measured fact, as a step that is not
    measured. Never raises."""
    end = clock() + budget
    facts: list[Facts] = [NOTHING] * len(actions)
    folders: list[tuple[int, str]] = []
    pending: list[tuple[int, Any, concurrent.futures.Future[_Found]]] = []
    for index, action in enumerate(actions):
        try:
            target = _target(action)
        except Exception:  # noqa: BLE001 - a step that cannot be looked at gets no facts
            continue
        if target:
            pending.append((index, action, _lookup_for(target, lstat)))
    for index, action, lookup in pending:
        try:
            found = await _answer(lookup, end - clock())
        except TimeoutError:
            logger.debug("A lookup for the approval card did not answer within its budget")
            continue
        except Exception:  # noqa: BLE001 - a step that cannot be looked at gets no facts
            continue
        _place(action, found, index, facts, folders)

    with _running_lock:
        busy = [(index, path) for index, path in folders if path in _walking]
        walk = [(index, path) for index, path in folders if path not in _walking]
        _walking.update(path for _index, path in walk)
    for index, _path in busy:
        facts[index] = Facts(exists=True, is_dir=True)  # still being walked for an earlier card: no number
    if not walk:
        return facts
    for index, _path in walk:
        facts[index] = Facts(exists=True, is_dir=True)  # what the card says if the walk does not answer in time

    def walked() -> None:
        with _running_lock:
            _walking.difference_update(path for _index, path in walk)

    left = max(0.0, end - clock())
    work = _on_thread(
        lambda: walk_folders(list(facts), walk, budget=left, clock=clock, measure=measure), "card-walk", walked
    )
    try:
        return await _answer(work, end - clock() + WALK_GRACE_SECONDS)
    except TimeoutError:
        logger.debug("The approval card's folder walk did not answer within its budget")
    except Exception:  # noqa: BLE001 - the card is shown without the walk's numbers
        logger.debug("Could not walk the card's folders", exc_info=True)
    return facts
