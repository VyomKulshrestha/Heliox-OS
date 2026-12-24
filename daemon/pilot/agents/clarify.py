"""One short question when a request fits two to four things equally well, instead of a guess.

"Delete the report" with report-march.docx and report-april.docx in the person's folders is a request nobody can plan
for certain. The planner picks one; this module checks that pick against what is on the computer and, when the
person's own words fit another file, folder or trigger just as well, makes the question that settles it: "Which report
do you mean, report-march.docx or report-april.docx?"

Everything here is decided in code from evidence, never from a model saying it is unsure:

- the words of the request that name the thing, held against the names of real files and folders (``find``): a
  candidate is another file whose name, folder and kind match exactly the same words;
- the person's folders, listed for about a second at most; nothing is opened, except that two candidates of the same
  size are compared so that identical copies are not asked about when either would do;
- the stored triggers, for a request to delete, pause or turn on one.

No question is made when the words already choose ("all", "the newest", a full path, "the one from March"), when the
conversation, the window in front or the person's profile names the planner's pick and no other candidate, when the
plan covers several of the candidates, or when more than four fit. A plan that only reads one file reads every
candidate instead (``read_all``).

The answer is matched in code too (``read_answer``): a name, a folder, a date or an order picks a candidate; anything
else is not an answer. Nothing here runs, approves or changes anything.
"""

from __future__ import annotations

import filecmp
import json
import ntpath
import os
import re
import time
import unicodedata
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pilot.actions import READ_ONLY_ACTIONS, ActionPlan, ActionType
from pilot.agents import trigger_requests
from pilot.agents.request_match import _OPEN_VERBS, _VERBS, _inside, _norm, named_in
from pilot.reply_rules import ear_faults, for_ear
from pilot.workflows.file_finder import KIND_WORDS, KINDS, MAX_DEPTH, PARTIAL_SUFFIXES, SKIP_DIRS

if TYPE_CHECKING:
    from pilot.agents.unplanned import NotFound, Settled

FEWEST, MOST = 2, 4  # how many candidates a question may name
SEARCH_SECONDS = 1.0
SEARCH_ENTRIES = 40_000
COMPARE_BYTES = 20_000_000  # two candidates larger than this are not compared; they count as different

DELETE, MOVE, WRITE, COPY, READ = "delete", "move", "write", "copy", "read"
_TRIGGER_USES = {kind: verb for verb, kind in trigger_requests.ACTIONS.items()}  # delete, pause or resume
# How much a wrong pick costs, worst first. The first three change the thing picked.
_WEIGHT = {DELETE: 0, MOVE: 1, WRITE: 2, COPY: 3, READ: 4}
_CHANGES_IT = frozenset({DELETE, MOVE, WRITE})
_FILE_USES: dict[ActionType, str] = {
    ActionType.FILE_DELETE: DELETE,
    ActionType.FILE_MOVE: MOVE,
    ActionType.FILE_WRITE: WRITE,
    ActionType.FILE_COPY: COPY,
    ActionType.FILE_READ: READ,
    ActionType.FILE_PARSE: READ,
}


def _list(words: str) -> tuple[str, ...]:
    return tuple(words.split())


_STOP = frozenset(
    _list(
        "a an the this that these those it its my your our their his her me i we you us of in on at to into onto from for "
        "with and or but as by is are was were be been please can could would will should want need like have has had do "
        "does did hey heliox pilot now then so just only file files folder folders directory called named name there here "
        "up out off over under about after before if when who what which where how not no yes ok okay let lets get go "
        "one may s t m re ve ll d"
    )
)
# Words that already choose, or that mean more than one thing: nothing is asked.
_CHOOSES = re.compile(
    r"\b(?:all|every|each|both|any|everything|either|whichever|newest|latest|most recent|oldest|earliest|biggest|"
    r"largest|smallest|last(?! \d))\b",
    re.IGNORECASE,
)
_MONTHS = _list("january february march april may june july august september october november december")
_WEEKDAYS = _list("monday tuesday wednesday thursday friday saturday sunday")
_COUNTS = {2: "two", 3: "three", 4: "four"}
_ORDINALS = {
    "first": 0, "1st": 0, "former": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "fourth": 3, "4th": 3,
}  # fmt: skip
_NUMBER_WORDS = {"two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8",
                 "nine": "9", "ten": "10", "eleven": "11", "twelve": "12"}  # fmt: skip
_TOKEN = re.compile(r"\d+|[^\W\d_]+")
_WEB = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+|\S+@\S+", re.IGNORECASE)


def tokens(text: str) -> list[str]:
    """The words and numbers of a text or a file name, in order: "report-march_2.docx" is report, march, 2, docx."""
    return _TOKEN.findall(unicodedata.normalize("NFC", str(text or "")).casefold())


# ── what there is to choose from ─────────────────────────────────────


@dataclass(frozen=True)
class Candidate:
    """One thing the request may mean. ``label`` and ``detail`` are shown, ``spoken`` is said, ``value`` is the path
    or the trigger's id, ``keys`` are the words of an answer that point at it."""

    label: str
    detail: str
    spoken: str
    value: str
    keys: frozenset[str] = frozenset()
    names: frozenset[str] = frozenset()  # of those, the words of its name and of the folder it is in

    def named(self) -> str:
        """How the choice is written down: "report.docx in Documents"."""
        place = self.detail.split(", changed", 1)[0] if self.detail.startswith("in ") else ""
        return f"{self.label} {place}".strip() if place and place not in self.label else self.label


@dataclass(frozen=True)
class Unclear:
    """What the request leaves open: ``picked`` is the planner's own pick ("" when it picked nothing)."""

    kind: str  # "file" | "folder" | "trigger"
    use: str  # what the plan would do with it (delete, move, write, copy, read; pause or resume for a trigger)
    thing: str  # the person's own words for it: "report"
    candidates: tuple[Candidate, ...]
    picked: str = ""
    reads_all: bool = False  # nothing was planned and the request only reads: every candidate is shown, none asked

    @property
    def kept(self) -> str:
        """The question as the conversation keeps it, which a model elsewhere may read: the person's own words, and
        no name found on this computer."""
        return f"Which {_ear(self.thing)} do you mean?"

    @property
    def shown(self) -> str:
        noun = {"folder": f"{self.thing} folder", "trigger": "trigger"}.get(self.kind, self.thing)
        if len({_name(c.value) for c in self.candidates}) == 1 and self.kind != "trigger":
            names = [f"the one {c.label.removeprefix(_name(c.value)).strip()}" for c in self.candidates]
        else:
            names = [c.label for c in self.candidates]
        return f"Which {_once(noun)} do you mean, {_either(names)}?"

    def spoken(self, cap: int) -> str:
        """The question as it is said: within ``cap`` words, no path, every candidate still told apart. When the
        names are too long for that, it says how many there are and that they are on the screen."""
        noun = _ear({"folder": f"{self.thing} folder", "trigger": "trigger"}.get(self.kind, self.thing))
        names = [c.spoken for c in self.candidates]
        said = for_ear(f"Which {_once(noun)} do you mean, {_either(names)}?")
        kept = {for_ear(name) for name in names}
        if (
            len(said.split()) <= cap
            and said.endswith("?")
            and not ear_faults(said)
            and len(kept) == len(names)
            and all(name.rstrip(".").casefold() in said.casefold() for name in kept)
        ):
            return said
        plural = {"folder": "folders", "trigger": "triggers"}.get(self.kind, "files")
        count = _COUNTS[len(self.candidates)].capitalize()
        return f"{count} {plural} fit that, and they are on the screen. Which one do you mean?"


@dataclass(frozen=True)
class TwoUnclear:
    """Two things are open and a guess at the second would change something: nothing is asked, nothing is done."""

    first: Unclear
    second: Unclear

    @property
    def sentence(self) -> str:
        return (
            f"Two things in that are unclear: which {_ear(self.first.thing)}, and which {_ear(self.second.thing)}. "
            "Nothing was done. Say it again with the full names."
        )


def nobody_to_ask(unclear: Unclear) -> str:
    """What a job with nobody present ends with: short enough to be said, and no path in it."""
    count = _COUNTS[len(unclear.candidates)].capitalize()
    plural = {"folder": "folders", "trigger": "triggers"}.get(unclear.kind, "files")
    what = "the request" if unclear.thing in ("one", "trigger") else f'"{_ear(unclear.thing)}"'
    return f"{count} {plural} fit {what} and it does not say which one is meant, so nothing was changed."


def _either(names: Sequence[str]) -> str:
    return f"{', '.join(names[:-1])} or {names[-1]}"


def _once(noun: str) -> str:
    """ "launch folder folder" is said once."""
    return re.sub(r"\b(\w+) \1$", r"\1", noun, flags=re.IGNORECASE)


def _ear(text: str) -> str:
    return " ".join(re.sub(r"[_-]+", " ", str(text)).split())


def _name(path: str) -> str:
    return ntpath.basename(str(path).replace("/", "\\").rstrip("\\"))


def _stem(name: str) -> str:
    return name.rpartition(".")[0] or name


# ── looking through the person's folders ─────────────────────────────


def _listed(
    folders: Iterable[tuple[Path, int]],
    *,
    dirs: bool,
    wanted: Callable[[str], bool],
    clock: Callable[[], float],
    cut: list[bool] | None = None,
    closed: Callable[[str], bool] | None = None,
) -> list[Path]:
    """The files (or folders) under ``folders`` whose name ``wanted`` accepts, nearest first. Each folder comes with
    how deep to look. Hidden, build and cache folders are passed over, as in the file finder. ``cut`` gets an entry
    when the look ended before every folder was seen. A folder that is ``closed`` is not opened."""
    deadline = clock() + SEARCH_SECONDS
    queue: deque[tuple[Path, int]] = deque(folders)
    found: list[Path] = []
    visited: set[str] = set()
    seen = 0
    while queue and clock() <= deadline:
        folder, depth = queue.popleft()
        key = os.path.normcase(str(folder))
        if key in visited:
            continue
        visited.add(key)
        if closed is not None and closed(str(folder)):
            continue
        try:
            entries = sorted(os.scandir(folder), key=lambda entry: entry.name.casefold())
        except OSError:
            continue
        in_repo = any(entry.name == ".git" for entry in entries)
        for entry in entries:
            seen += 1
            if seen > SEARCH_ENTRIES:
                if cut is not None:
                    cut.append(True)
                return found
            name = entry.name
            if name.startswith((".", "~$")) or name.casefold() in SKIP_DIRS:
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir and depth > 0 and not in_repo:
                queue.append((Path(entry.path), depth - 1))
            if is_dir != dirs or (not is_dir and name.casefold().endswith(PARTIAL_SUFFIXES)):
                continue
            if wanted(name):
                found.append(Path(entry.path))
    if queue and cut is not None:
        cut.append(True)
    return found


def _identical(paths: Sequence[str]) -> bool:
    """Every one of these files holds the same bytes: whichever is read or copied, the result is the same."""
    try:
        sizes = {os.path.getsize(path) for path in paths}
        if len(sizes) != 1 or sizes.pop() > COMPARE_BYTES:
            return False
        return all(filecmp.cmp(paths[0], other, shallow=False) for other in paths[1:])
    except OSError:
        return False


@dataclass
class Clarifier:
    """Finds what a plan guessed at. ``roots``: the person's folders; ``triggers``: the stored triggers a request
    names, as (id, the words it is said with, the words it is shown with); ``protected``: the folders the person
    protected (Settings), which a search of Heliox's own does not open; ``named``: the person's folders by the name a
    request gives them, whatever they are called on disk. All are given, so nothing here knows where
    anything is kept."""

    roots: Callable[[], list[Path]]
    triggers: Callable[[str], list[tuple[str, str, str]]] = lambda request: []
    now: Callable[[], datetime] = datetime.now
    clock: Callable[[], float] = time.monotonic
    protected: Callable[[], Sequence[str]] = list
    named: Callable[[], Mapping[str, Sequence[Path]]] = dict

    def find(
        self, request: str, plan: ActionPlan, *, settled_by: Sequence[str] = (), near: Sequence[str] = ()
    ) -> Unclear | TwoUnclear | Settled | NotFound | None:
        """What ``plan`` guessed at, or None. ``settled_by``: the conversation before the request, the window in
        front and the person's profile, each as one text. ``near``: the conversation alone. For a request nothing was
        planned for, what its words name (``pilot.agents.unplanned``)."""
        if _CHOOSES.search(request):
            return None
        trigger = self._trigger(request, plan)
        if trigger is not None:
            return trigger
        if not plan.actions:
            from pilot.agents.unplanned import look

            return look(self, request, plan.explanation, settled_by=settled_by, near=near)
        found: list[Unclear] = []
        planned = {_norm(path) for path, _use in _subjects(plan)}
        for path, use in _subjects(plan):
            unclear = self._file(request, plan, path, use, settled_by)
            if unclear is None or any(
                {c.value for c in unclear.candidates} == {c.value for c in other.candidates} for other in found
            ):
                continue
            if len(planned & {_norm(c.value) for c in unclear.candidates}) > 1:
                continue  # the plan covers several of them: it did not choose one
            found.append(unclear)
        if not found:
            return None
        found.sort(key=lambda item: _WEIGHT[item.use])
        second = next((item for item in found[1:] if item.use in _CHANGES_IT), None)
        return TwoUnclear(found[0], second) if second is not None else found[0]

    # ── triggers ──

    def _trigger(self, request: str, plan: ActionPlan) -> Unclear | None:
        """Which of several triggers a delete, a pause or a turn on is about: the person's own words for it, held
        against the stored ones. ``plan`` has that one step, or none (made in code when several fit, or a question)."""
        from pilot.system.triggers import names_every_trigger

        steps = [a for a in plan.actions if a.action_type in _TRIGGER_USES]
        if len(steps) != len(plan.actions) or len(steps) > 1:
            return None
        said = set(tokens(request))
        named = str(getattr(steps[0].parameters, "trigger_id", "") or steps[0].parameters.name or "") if steps else ""
        asked = trigger_requests.asked(request)
        if asked is not None:
            use, words = asked
        elif steps:
            use, words = _TRIGGER_USES[steps[0].action_type], request
            if use != DELETE and names_every_trigger(named):
                return None  # all of them: "pause my triggers"
        elif said & {"trigger", "watcher", "watching", "watch"} and said & {
            "delete", "remove", "stop", "cancel", "drop", "rid",
        }:  # fmt: skip
            use, words = DELETE, request
        else:
            return None
        matches = self.triggers(words)
        if not matches and named:
            matches = self.triggers(named)  # a request in another language: the step has its words for the trigger
        if not FEWEST <= len(matches) <= MOST:
            return None
        candidates = tuple(
            Candidate(label=shown, detail="", spoken=_ear(said_as), value=id_, keys=_trigger_keys(shown))
            for id_, said_as, shown in matches
        )
        return Unclear("trigger", use, "trigger", candidates)

    # ── files and folders ──

    def _file(self, request: str, plan: ActionPlan, path: str, use: str, settled_by: Sequence[str]) -> Unclear | None:
        named = named_in(request)
        target = _norm(path) if path else ""
        exists = bool(path) and os.path.exists(path)
        if use == WRITE and not os.path.isfile(path):
            return None  # a new file: there is nothing to mistake it for
        within = [folder for folder in named.absolute if target and _inside(target, folder)]
        if target in within:
            return None  # the request gives the path itself
        dirs = os.path.isdir(path) if exists else bool({"folder", "directory"} & set(tokens(request)))
        destinations = [_norm(str(getattr(a.parameters, "destination", "") or "")) for a in plan.actions]
        destinations = [d for d in destinations if d]
        own = set(tokens(_name(path))) if path else set()
        # Where the thing goes says nothing about which one it is, unless the word was said before "to" as well.
        before = set(tokens(re.split(r"\b(?:to|into|onto)\b", request, maxsplit=1, flags=re.IGNORECASE)[0]))
        where = {word for destination in destinations for word in tokens(destination)} - before
        words = self._request_words(request, own, where)
        # A file name the request gives in full: only files of that name are candidates.
        exact = _norm(_name(path)) if _norm(_name(path)) in named.names else ""
        if not words:
            return None

        def wanted(name: str) -> bool:
            if exact:
                return _norm(name) == exact
            return bool(words & set(tokens(name if dirs else _stem(name))))

        if within:
            search = [(Path(folder), MAX_DEPTH) for folder in _paths_as_written(within, path)]
        else:
            search = [(root, MAX_DEPTH) for root in self.roots()]
            if exists:
                search.insert(0, (Path(path).parent, 0))
        paths = _distinct(_listed(search, dirs=dirs, wanted=wanted, clock=self.clock))
        if exists and wanted(_name(path)) and _real(path) not in {_real(p) for p in paths}:
            paths.insert(0, path)
        paths = [p for p in paths if not any(_inside(_norm(p), d) for d in destinations) and _allowed(p)]
        paths = _fitting(paths, words, path if exists else "", dirs=dirs)
        paths.sort(key=lambda p: not path or _real(p) != _real(path))  # the planner's own pick is named first
        if not FEWEST <= len(paths) <= MOST:
            return None
        if use in (COPY, READ) and not dirs and _identical(paths):
            return None
        candidates = self._describe(paths, dirs=dirs)
        chosen = next((c for c in candidates if path and _real(c.value) == _real(path)), None)
        thing = " ".join(dict.fromkeys(w for w in tokens(request) if w in words and _hits(w, paths, dirs)))
        meant = _dated(set(tokens(request)) - {"may"} - where, candidates) or _told(settled_by, thing, candidates)
        if meant is not None and meant is chosen:
            return None  # when they point at another one than the plan does, it is worth asking
        if exact:
            thing = _name(paths[0])
        return Unclear("folder" if dirs else "file", use, thing or "one", tuple(candidates), path if exists else "")

    @staticmethod
    def _request_words(request: str, own: set[str], where: set[str]) -> set[str]:
        """The request's words that may name the thing: not its verbs, not where it goes, not the small words. A
        word the planner's pick is named with always counts ("the backup")."""
        said = set(tokens(_WEB.sub(" ", request)))
        verbs = {word for verbs in _VERBS.values() for verb in verbs for word in tokens(verb)}
        verbs |= {word for verb in _OPEN_VERBS for word in tokens(verb)}
        return {word for word in said if len(word) > 1 or word.isdigit()} - _STOP - where - (verbs - own)

    def _describe(self, paths: Sequence[str], *, dirs: bool) -> list[Candidate]:
        names = [_name(path) for path in paths]
        changed = [_changed(path) for path in paths]
        today = self.now().date()
        days = [_day(stamp, today) if stamp and not dirs else "" for stamp in changed]
        stems = [_stem(name).casefold() for name in names]
        stamps = [stamp for stamp in changed if stamp]
        top = _common_folder(paths)
        out = []
        for index, path in enumerate(paths):
            twins = [p for p in paths if _name(p).casefold() == names[index].casefold()]
            place = _place(path, twins)
            label = f"{names[index]} {place}" if len(twins) > 1 else names[index]
            detail = ", ".join(
                part
                for part in ("" if len(twins) > 1 else place, f"changed {days[index]}" if days[index] else "")
                if part
            )
            if len(twins) > 1:
                spoken = f"the one {_ear(place)}"
            elif stems.count(stems[index]) > 1 or dirs:
                spoken = names[index]  # the same name as a PDF and as a document: the ending tells them apart
            else:
                spoken = _ear(_stem(names[index]))
            keys = set(tokens(names[index])) | set(tokens(place)) | _kinds_of(names[index])
            folder = os.path.dirname(path)  # the folders that tell them apart
            keys |= set(tokens(os.path.relpath(folder, top) if top else folder))
            if changed[index]:
                keys |= _day_words(changed[index], today)
                if len(set(stamps)) == len(paths):
                    if changed[index] == max(stamps):
                        keys |= {"newest", "latest", "newer", "recent"}
                    if changed[index] == min(stamps):
                        keys |= {"oldest", "older", "earliest"}
            names_only = set(tokens(names[index] if dirs else _stem(names[index]))) | set(tokens(place))
            out.append(Candidate(label, detail, spoken, path, frozenset(keys), frozenset(names_only - _STOP)))
        return out


def _trigger_keys(shown: str) -> frozenset[str]:
    """The words of a trigger's description, "add" also as "adds": "the one that adds to fired.log" picks it."""
    words = set(tokens(shown))
    return frozenset(words | {f"{word}s" for word in words if word.isalpha() and len(word) > 2})


def _subjects(plan: ActionPlan) -> list[tuple[str, str]]:
    """(path, use) of each thing a plan acts on, the worst use of each path. A plain read counts only in a plan that
    also does something with what it read, or when it is the whole plan."""
    changes = any(action.action_type not in READ_ONLY_ACTIONS for action in plan.actions)
    worst: dict[str, tuple[str, str]] = {}
    for action in plan.actions:
        use = _FILE_USES.get(action.action_type)
        path = str(getattr(action.parameters, "path", "") or action.target or "") if use else ""
        if not use or not path or (use == READ and not changes and len(plan.actions) > 1):
            continue
        path = os.path.expanduser(path)
        known = worst.get(_norm(path))
        if known is None or _WEIGHT[use] < _WEIGHT[known[1]]:
            worst[_norm(path)] = (path, use)
    return list(worst.values())


def _fitting(paths: list[str], words: set[str], picked: str, *, dirs: bool) -> list[str]:
    """The paths the request's words fit equally well. With a pick: those matching the very words it matches, and
    none when some other path matches more (the words tell them apart). Without one: those that match the most.
    A name said in full beats a longer name that only holds it ("the report" is report.docx, not report-old.docx)."""
    cover = {path: _cover(path, words) for path in paths}

    def full(path: str) -> bool:
        return set(tokens(_name(path) if dirs else _stem(_name(path)))) <= words

    if picked:
        mine = next((path for path in paths if _real(path) == _real(picked)), "")
        if not mine or any(cover[path] > cover[mine] for path in paths):
            return []
        fits = [path for path in paths if cover[path] == cover[mine]]
        return [path for path in fits if full(path)] if full(mine) else fits
    most = max((len(found) for found in cover.values()), default=0)
    fits = [path for path in paths if len(cover[path]) == most]
    if len({frozenset(cover[path]) for path in fits}) != 1:
        return []
    return [path for path in fits if full(path)] or fits


def _cover(path: str, words: set[str]) -> set[str]:
    home = _norm(os.path.expanduser("~"))
    folded = _norm(path)
    inside = folded[len(home) :] if _inside(folded, home) else folded
    return words & (set(tokens(inside)) | _kinds_of(_name(path)))


def _hits(word: str, paths: Sequence[str], dirs: bool) -> bool:
    return all(word in tokens(_name(path) if dirs else _stem(_name(path))) for path in paths)


def _kinds_of(name: str) -> set[str]:
    """The words a person has for this kind of file: "spreadsheet" and "excel" for .xlsx."""
    suffix = os.path.splitext(name)[1].casefold()
    return {word for word, kind in KIND_WORDS.items() if suffix and suffix in KINDS[kind]}


def _dated(said: set[str], candidates: Sequence[Candidate]) -> Candidate | None:
    """The one candidate the request's own words point at beside its name: "the report from March", when one of them
    was last changed in March."""
    shared = set.intersection(*(set(c.keys) for c in candidates))
    pointed = [c for c in candidates if (said & c.keys) - shared]
    return pointed[0] if len(pointed) == 1 else None


def _told(texts: Sequence[str], thing: str, candidates: Sequence[Candidate]) -> Candidate | None:
    """The one candidate the conversation, the window in front or the profile names, the latest text first. A text
    counts when it holds a word of the thing asked about and every word that tells one candidate from the others; a
    text that names two of them settles nothing, and neither does anything before it."""
    shared = set.intersection(*(set(c.names) for c in candidates))
    for text in texts:
        said = set(tokens(text))
        if not said & set(tokens(thing)):
            continue
        named = [c for c in candidates if c.names - shared and c.names - shared <= said]
        if named:
            return named[0] if len(named) == 1 else None
    return None


def _paths_as_written(folders: Sequence[str], path: str) -> list[str]:
    """The folders the request gives (compared without case) as they are spelled in the planner's path."""
    parents = [str(parent) for parent in Path(path).parents]
    return [parent for parent in parents if _norm(parent) in folders][:1]


def _real(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _distinct(paths: Iterable[Path]) -> list[str]:
    """One entry per real file: a redirected Desktop is reached by two roads."""
    seen: dict[str, str] = {}
    for path in paths:
        seen.setdefault(_real(str(path)), str(path))
    return list(seen.values())


def _allowed(path: str) -> bool:
    from pilot.security.validator import inside_heliox_private_dirs

    return not inside_heliox_private_dirs(path)


def _place(path: str, twins: Sequence[str]) -> str:
    """ "in Documents"; "in reports in Archive" when two twins sit in folders of the same name."""
    parents = [part for part in str(Path(path).parent).replace("\\", "/").split("/") if part]
    others = [
        [part for part in str(Path(twin).parent).replace("\\", "/").split("/") if part]
        for twin in twins
        if twin != path
    ]
    depth = 1
    while depth < len(parents) and any(other[-depth:] == parents[-depth:] for other in others):
        depth += 1
    if depth > 2:  # only the folder that differs, beside the one the file is in
        return f"in {parents[-1]} in {parents[-depth]}"
    where = " in ".join(reversed(parents[-depth:])) or "the top folder"
    return f"in {where}"


def _common_folder(paths: Sequence[str]) -> str:
    try:
        return os.path.commonpath([os.path.dirname(path) for path in paths])
    except ValueError:  # on different drives
        return ""


def _changed(path: str) -> datetime | None:
    try:
        return datetime.fromtimestamp(os.path.getmtime(path))
    except (OSError, ValueError, OverflowError):
        return None


def _day(stamp: datetime, today: date) -> str:
    if stamp.date() == today:
        return "today"
    if stamp.date() == today - timedelta(days=1):
        return "yesterday"
    words = f"{stamp.day} {_MONTHS[stamp.month - 1].capitalize()}"
    return words if stamp.year == today.year else f"{words} {stamp.year}"


def _day_words(stamp: datetime, today: date) -> set[str]:
    month = _MONTHS[stamp.month - 1]
    words = {month, month[:3]}
    if stamp.date() in (today, today - timedelta(days=1)):
        words.add(_day(stamp, today))
    if timedelta(0) <= today - stamp.date() < timedelta(days=7):
        words.add(_WEEKDAYS[stamp.weekday()])
    return words


# ── the answer ───────────────────────────────────────────────────────

DROPPED = "dropped"
_DROP_PHRASES = frozenset(
    {
        "no", "nope", "no thanks", "no thank you", "none", "none of them", "none of these", "none of those", "neither",
        "neither of them", "neither one", "forget it", "forget that", "forget about it", "never mind", "nevermind",
        "never mind that", "leave it", "leave them", "leave that", "drop it", "cancel", "cancel it", "cancel that",
        "stop", "stop it", "don t", "dont", "nothing",
    }
)  # fmt: skip
# Said while still thinking: the question keeps waiting.
_THINKING = frozenset(
    {
        "wait", "wait wait", "hold on", "one second", "one sec", "wait a second", "hang on", "hm", "hmm", "um", "uh",
        "let me see", "let me think", "just a second", "one moment",
    }
)  # fmt: skip
_FILLER = (_STOP - frozenset(_list("not but or and before after over under"))) | frozenset(
    _list("ones mean meant number option choice changed yeah yep sure think probably um uh oh sorry")
)


def is_dropped(text: str) -> bool:
    return " ".join(tokens(text)) in _DROP_PHRASES


def is_thinking(text: str) -> bool:
    return " ".join(tokens(text)) in _THINKING


def read_answer(request: str, candidates: Sequence[Candidate], text: str) -> list[int] | str | None:
    """Which candidates an answer picks (their positions; several for "both"), ``DROPPED`` for "forget it", or None
    when the words are not an answer to the question.

    Every word has to be explained: by the candidates' names, folders and dates, by an order ("the second"), by the
    request itself ("delete the April one"), or by the small words around them. One word that is none of these
    ("delete the April invoice") makes it a new request, and a candidate is never picked on part of a sentence."""
    if is_dropped(text):
        return DROPPED
    flat = _norm(text)
    whole = [i for i, c in enumerate(candidates) if flat in (_norm(c.value), _norm(c.label), _norm(_name(c.value)))]
    if len(whole) == 1:
        return whole
    said = tokens(re.sub(r"\b([1-4])(?:st|nd|rd|th)\b", lambda m: _ordinal_word(m.group(1)), str(text).casefold()))
    keys = [_with_number_words(c.keys) for c in candidates]
    known = set().union(*keys)
    asked = set(tokens(request))
    orders: set[int] = set()
    naming: set[str] = set()
    every = False
    for word in said:
        if word in ("both", "all") and word not in known:
            every = True
        elif word in _ORDINALS and word not in known:
            orders.add(_ORDINALS[word])
        elif word in ("last", "latter") and word not in known:
            orders.add(len(candidates) - 1)
        elif word in known:
            naming.add(word)
        elif _NUMBER_WORDS.get(word, word) in ("1", "2", "3", "4"):
            orders.add(int(_NUMBER_WORDS.get(word, word)) - 1)
        elif word not in _FILLER and word not in asked:
            return None
    if every:
        two_said_as_both = "both" in said and len(candidates) != 2
        return None if naming or two_said_as_both else list(range(len(candidates)))
    telling = {word for word in naming if not all(word in key for key in keys)}
    picks = [i for i, key in enumerate(keys) if telling <= key] if telling else list(range(len(candidates)))
    if orders:
        if len(orders) != 1 or max(orders) >= len(candidates):
            return None
        picks = [i for i in picks if i in orders]
    elif not telling:
        return None
    return picks if len(picks) == 1 else None


def _ordinal_word(digit: str) -> str:
    return {"1": "first", "2": "second", "3": "third", "4": "fourth"}[digit]


def _with_number_words(keys: frozenset[str]) -> set[str]:
    """A file called "report 2" is also said "report two"; "apr" and "april" are the same month."""
    out = set(keys)
    out |= {word for word, digit in _NUMBER_WORDS.items() if digit in keys}
    for month in _MONTHS:
        if month != "may" and (month in keys or month[:3] in keys):
            out |= {month, month[:3]}
    return out


# ── the plan after the answer ────────────────────────────────────────

_PATH_FIELDS = ("path", "destination")


def settled_plan(plan: ActionPlan, unclear: Unclear, picked: Sequence[Candidate]) -> ActionPlan | None:
    """``plan`` with the picked thing in place of the planner's own pick, or None when it has to be planned again
    (the planner had picked nothing, several things were picked, or the old path is inside code, a command or text)."""
    if unclear.kind == "trigger":
        return trigger_requests.picked_plan(unclear.use, [c.value for c in picked], plan.raw_input)
    if len(picked) != 1 or not unclear.picked or not plan.actions:
        return None
    new = picked[0]
    if _real(new.value) == _real(unclear.picked):
        return plan
    old_name, new_name = _name(unclear.picked), _name(new.value)

    def swapped(value: str) -> str:
        folded, old = _norm(value), _norm(unclear.picked)
        if folded == old:
            return new.value
        if _inside(folded, old):
            below = folded.count("\\") - old.count("\\")
            return os.path.join(new.value, *re.split(r"[\\/]+", value.rstrip("\\/"))[-below:])
        # A copy or move that keeps the file's name gets the new file's name.
        if old_name != new_name and _norm(_name(value)) == _norm(old_name):
            return value[: len(value) - len(old_name)] + new_name
        return value

    actions = []
    for action in plan.actions:
        changes = {
            name: swapped(value)
            for name in _PATH_FIELDS
            if isinstance(value := getattr(action.parameters, name, None), str) and value
        }
        update: dict[str, Any] = {"parameters": action.parameters.model_copy(update=changes)}
        if action.target:
            update["target"] = swapped(action.target)
        made = action.model_copy(update=update)
        rest = made.model_dump(mode="json")
        rest.pop("target", None)
        for name in _PATH_FIELDS:
            rest.get("parameters", {}).pop(name, None)
        if _mentions(rest, unclear.picked, old_name if old_name != new_name else ""):
            return None
        actions.append(made)
    return plan.model_copy(update={"actions": actions, "explanation": f"Using {new.named()}, as you chose."})


def _mentions(value: Any, path: str, name: str) -> bool:
    flat = json.dumps(value, ensure_ascii=False).replace("\\\\", "\\").replace("/", "\\").casefold()
    return _norm(path) in flat or bool(name and name.casefold() in flat)


def read_all(plan: ActionPlan, unclear: Unclear) -> ActionPlan:
    """A plan that only reads one file, reading every candidate instead: nothing needs asking when all can be shown."""
    step = plan.actions[0]
    return plan.model_copy(
        update={
            "actions": [
                step.model_copy(
                    update={"target": c.value, "parameters": step.parameters.model_copy(update={"path": c.value})}
                )
                for c in unclear.candidates
            ],
            "explanation": f"{_COUNTS[len(unclear.candidates)].capitalize()} files fit, so all of them are shown.",
        }
    )


def only_reads(plan: ActionPlan) -> bool:
    return len(plan.actions) == 1 and _FILE_USES.get(plan.actions[0].action_type) == READ


@dataclass(frozen=True)
class Choice:
    """What the person picked, handed to the request that carries it out. Made only by the server."""

    unclear: Unclear
    picked: tuple[Candidate, ...]
    plan: ActionPlan | None
    request: Any  # pilot.task_request.TaskRequest: the person's words, with the pick as what they then said
    attachments: str = ""
    context: Any = None  # the conversation before the request (pilot.conversation.planner_context)
    cost: Any = None  # what the request that asked has spent (pilot.models.task_cost.RequestCost)

    def planner_input(self) -> str:
        """For planning again: the person's words, and the picked things by their full paths; picked triggers by their
        ids, the form the planner reads in code."""
        if self.unclear.kind == "trigger":
            from pilot.system.triggers import request_by_id

            return request_by_id(self.unclear.use, [c.value for c in self.picked])
        lines = [str(self.request.words)]
        lines += [f'They mean exactly this one: "{c.value}"' for c in self.picked]
        return "\n".join(lines)


@dataclass
class Question:
    """One question waiting for its answer."""

    id: str
    unclear: Unclear
    text: str
    plan: ActionPlan
    request: Any  # TaskRequest
    source: str = "text"
    attachments: str = ""
    context: Any = None
    cost: Any = None  # RequestCost: the request that carries out the answer goes on from it
    asked_at: float = field(default=0.0)

    def shown(self, seconds_left: int) -> dict[str, Any]:
        """What the window gets: the question and its choices. No path, and nothing it could send back as one."""
        return {
            "id": self.id,
            "text": self.text,
            "request": self.request.display(),
            "candidates": [
                {"index": index, "label": c.label, "detail": c.detail}
                for index, c in enumerate(self.unclear.candidates)
            ],
            "seconds_left": seconds_left,
        }

    def choose(self, indexes: Sequence[int]) -> Choice:
        picked = tuple(self.unclear.candidates[index] for index in indexes)
        said = "I mean " + " and ".join(c.named() for c in picked)
        return Choice(
            unclear=self.unclear,
            picked=picked,
            plan=settled_plan(self.plan, self.unclear, picked),
            request=self.request.with_corrections(said),
            attachments=self.attachments,
            context=self.context,
            cost=self.cost,
        )

    def unanswered(self) -> str:
        return f"I got no answer about which {_ear(self.unclear.thing)} you meant, so nothing was done."
