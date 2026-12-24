"""A request the planner made no plan for, and the thing the person named by a part of its name.

"Delete the report" gives a model nothing to plan with: it answers "please give me the full path", with a question mark
or without. Heliox can look itself. ``look`` reads the request in code (what is to be done, the words that name the
thing, the folder it is said to be in), looks through the folders the request and the conversation make likely, and
answers with one of:

- ``Settled``: one thing fits every word, or the words or the conversation point at one. The request is planned again
  with its full path;
- ``Unclear`` (pilot.agents.clarify): two to four fit equally well. A change asks which one, a plain read shows all;
- ``NotFound``: none, more than four, or only a near match: one sentence that says what was looked for and where;
- None: the request names no file this way, or says more than was understood. The planner's own words stay.

Names, dates and folders decide, never a model. The look follows from the request: it reads names and dates of files, no
window, no title and no clipboard, and it does not open a folder the person protected or one of Heliox's own. No file is
opened, with one exception: when two to four files fit a request to read or copy one, and all are of one size, their
bytes are compared on this computer, since any of them will do when they are the same.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pilot.actions import Action, ActionPlan, ActionType, FileIntelParams, FileParams
from pilot.agents import clarify
from pilot.agents.clarify import COPY, DELETE, FEWEST, MOST, MOVE, READ, Candidate, Unclear
from pilot.agents.request_folders import KNOWN_FOLDERS
from pilot.agents.request_match import named_in, places_in
from pilot.agents.whole_request import first_job, only_reports
from pilot.workflows.file_finder import KINDS, MAX_DEPTH

if TYPE_CHECKING:
    from pilot.agents.clarify import Clarifier

MOST_WORDS = 4  # a thing named with more words than this was not understood
_TO = re.compile(r"\b(?:to|into|onto)\b", re.IGNORECASE)
_READ_VERBS = "read|open|show|display|view|print|see|pull up|bring up|look at"
_ASKS_TO_READ = re.compile(
    r"^\W*(?:(?:hey|ok|okay|and|now|so|heliox|please|just|can you|could you|would you|will you|i want to|i want you to|"
    rf"i'd like to|let me|let's),? )*(?:{_READ_VERBS}|what does|what do|what's in|what is in)\b",
    re.IGNORECASE,
)
_READ_WORDS = frozenset(
    clarify._list(
        "read open show display view print see pull bring look says say tell contain contains contents content text whole "
        "full inside write written"
    )
)
_FOLDER_NAMES = {**KNOWN_FOLDERS, "movies": "Videos"}  # what macOS calls it
_IN_KNOWN = re.compile(
    r"\b(?:(?:in|from|on|inside|under|out of|off) )(?:my |the |our )?(?P<name>" + "|".join(_FOLDER_NAMES) + r")"
    r"(?: folder| directory)?\b",
    re.IGNORECASE,
)
_HOME = re.compile(r"\b(?:in|from|on|under) (?:my |the )?home(?: folder| directory)?\b", re.IGNORECASE)
_ABOUT_FILES = re.compile(r"\b(?:files?|folders?|director(?:y|ies)|paths?|documents?|saved|stored)\b", re.IGNORECASE)
_DOES_NOT_KNOW = re.compile(
    r"\?|\bwhich\b|\bcan(?:'|no)?t (?:tell|find|see|work out)\b|\bnot sure\b|\bdon't know\b|\bneed (?:the|its|to know)\b",
    re.IGNORECASE,
)
_DONE = {DELETE: "deleted", MOVE: "moved", COPY: "copied", READ: "opened"}
# Things that are no files. The planner's reply says which is meant when a file has such a name.
_NOT_A_FILE = frozenset(
    clarify._list(
        "trigger triggers reminder reminders event meeting appointment alarm timer email emails mail message messages "
        "playlist tab tabs window windows app application program process account contact branch commit"
    )
)
# Files whose text Heliox's parser takes out; any other file is read as it is.
_PARSED = frozenset({".doc", ".docx", ".xls", ".xlsx"}).union(
    *(KINDS[kind] for kind in ("pdf", "photo", "video", "song", "archive"))
)


@dataclass(frozen=True)
class Settled:
    """The one thing the request means. ``whole``: the request asks for nothing beside this one use of it."""

    candidate: Candidate
    use: str
    whole: bool

    def planner_input(self, words: str) -> str:
        """The request for a second planning, with the thing by its full path (as after an answered question)."""
        return f'{words}\nThey mean exactly this one: "{self.candidate.value}"'


@dataclass(frozen=True)
class NotFound:
    """``kept``: the sentence as the conversation keeps it, which a model elsewhere may read: no name that was found
    on this computer."""

    sentence: str
    spoken: str
    kept: str


@dataclass(frozen=True)
class _Asked:
    use: str
    words: frozenset[str]
    said: tuple[str, ...]  # the same words in the order they were said
    exact: str  # a file name given in full
    dirs: bool
    whole: bool
    places: tuple[Path, ...]  # the folders the request says it is in
    known: tuple[str, ...]  # of the person's own folders: "Documents"


def _use(request: str) -> str:
    kinds = named_in(request).kinds
    use = next((use for use in (DELETE, MOVE, COPY) if use in kinds), "")
    if use:
        return use
    return READ if _ASKS_TO_READ.match(request) else ""


def _asked(request: str) -> _Asked | None:
    text = " ".join(str(request or "").replace("’", "'").split())
    first, rest = first_job(text)
    use = _use(first)
    if not use:
        return None
    # Where a thing goes says nothing about which one it is.
    source = _TO.split(first, maxsplit=1)[0] if use in (MOVE, COPY) else first
    named = named_in(source)
    places: list[Path] = []
    for written in places_in(source):
        path = Path(os.path.expanduser(written))
        if not path.is_dir():
            return None  # the request gives a path of its own
        places.append(path)
        source = source.replace(written, " ")
    known = tuple(_FOLDER_NAMES[found["name"].casefold()] for found in _IN_KNOWN.finditer(source))
    source = _HOME.sub(" ", _IN_KNOWN.sub(" ", source))
    if named.relative:
        return None
    exact = named.names[0] if named.names else ""
    said_tokens = clarify.tokens(source)
    words = clarify.Clarifier._request_words(source, set(), set()) - {"thanks", "thank"}
    words -= _READ_WORDS if use == READ else frozenset()
    said = tuple(dict.fromkeys(word for word in said_tokens if word in words))
    if not said or len(said) > MOST_WORDS:
        return None
    return _Asked(
        use=use,
        words=frozenset(words),
        said=said,
        exact=exact,
        dirs=not exact and bool({"folder", "directory"} & set(said_tokens)),
        whole=not rest or (use == READ and only_reports(rest)),
        places=tuple(places),
        known=known,
    )


def _closed_to(protected: Sequence[str]) -> Callable[[str], bool]:
    """Whether a folder is one the person protected, or one of Heliox's own that no step may read, or inside one."""
    from pilot.security.path_rules import path_within, resolved
    from pilot.security.validator import heliox_private_dirs

    # Resolved once: this is asked for every folder of a search that has one second.
    folders = [resolved(str(folder)) for folder in (*protected, *heliox_private_dirs()) if str(folder).strip()]

    def closed(folder: str) -> bool:
        real = resolved(folder)
        return any(path_within(real, base) for base in folders)

    return closed


def _talked_about(texts: Sequence[str], closed: Callable[[str], bool]) -> list[Path]:
    """The folders the conversation names: a folder's own path, or the folder of a file it names, latest first. A path
    that was cut short with its line ("C:\\Users\\me\\Docu…") names no folder: the one above it was never talked about."""
    found: dict[str, Path] = {}
    for text in texts:
        for written in places_in(text):
            path = Path(os.path.expanduser(written))
            try:
                if written.endswith(("…", "...")) or not (path.suffix or path.exists()):
                    continue
                folder = path if path.is_dir() else path.parent
                if folder.is_dir() and folder.parent != folder and not closed(str(folder)):
                    found.setdefault(os.path.normcase(str(folder)), folder)
            except OSError:
                continue
    return list(found.values())[:4]


def _search_in(
    asked: _Asked,
    roots: Sequence[Path],
    near: Sequence[str],
    closed: Callable[[str], bool],
    named: Mapping[str, Sequence[Path]],
) -> tuple[list[Path], list[Path]]:
    """(the folders the conversation is about, the person's own folders) to look through; the folders the request
    gives take the place of both."""
    if asked.places:
        return [], list(asked.places)
    if asked.known:
        chosen = [folder for name in asked.known for folder in named.get(name, ())]
        chosen += [root for root in roots if root.name in asked.known and root not in chosen]
        for root in roots:  # a folder of that name one level down: OneDrive's Documents, or the home folder's
            chosen += [root / name for name in asked.known if (root / name).is_dir()]
        return [], chosen
    return _talked_about(near, closed), list(roots)


def look(
    clarifier: Clarifier, request: str, reply: str, *, settled_by: Sequence[str] = (), near: Sequence[str] = ()
) -> Settled | Unclear | NotFound | None:
    """What the words of ``request`` name, after the planner answered ``reply`` and planned nothing. ``near``: the
    conversation, whose folders are looked through too; ``settled_by`` as in ``Clarifier.find``."""
    asked = _asked(request)
    if asked is None or re.search(r"\b(?:triggers?|watchers?)\b", request, re.IGNORECASE):
        return None  # a trigger is found among the stored ones, and the plan's own sentence says so
    reply = str(reply or "").replace("’", "'")
    about_files = bool(_ABOUT_FILES.search(reply) or _ABOUT_FILES.search(request) or asked.exact)
    if asked.words & _NOT_A_FILE and not _ABOUT_FILES.search(reply):
        return None
    if asked.use == READ and reply.strip() and not (about_files or _DOES_NOT_KNOW.search(reply)):
        return None  # "show me ..." that was answered in words
    shut = _closed_to(clarifier.protected())
    talked, own = _search_in(asked, clarifier.roots(), near, shut, clarifier.named())
    done = _DONE[asked.use]
    if (asked.places or asked.known) and own and all(shut(str(folder)) for folder in own):
        said = f"I don't look in your {own[0].name} folder, because it is protected, so nothing was {done}."
        return NotFound(said, "", said)
    own = [folder for folder in own if not shut(str(folder))]
    if not talked and not own:
        return None  # nowhere to look

    def wanted(name: str) -> bool:
        if asked.exact:
            return clarify._norm(name) == asked.exact
        return bool(asked.words & set(clarify.tokens(name if asked.dirs else clarify._stem(name))))

    cut: list[bool] = []
    passed: list[bool] = []

    def closed(folder: str) -> bool:
        if shut(folder):
            passed.append(True)
            return True
        return False

    paths = clarify._distinct(
        clarify._listed(
            [(folder, MAX_DEPTH) for folder in (*talked, *own)], dirs=asked.dirs, wanted=wanted, clock=clarifier.clock,
            cut=cut, closed=closed,
        )
    )  # fmt: skip
    paths = [path for path in paths if clarify._allowed(path)]
    fits = paths if asked.exact else clarify._fitting(paths, set(asked.words), "", dirs=asked.dirs)
    if len(fits) > MOST:
        # The folder the conversation is about comes before every other place.
        nearer = [path for path in fits if any(_below(path, folder) for folder in talked)]
        fits = nearer if FEWEST <= len(nearer) <= MOST else fits
    where = _where([] if asked.places or asked.known else talked, own)
    thing = asked.exact or " ".join(asked.said)
    noun = "folder" if asked.dirs else "file"
    if not paths:
        if not about_files or not where:
            return None
        none = f"{'I ran out of time looking for' if cut else 'I found no'} {f'a {noun}' if cut else noun}"
        shown = f'{none} with "{thing}" in its name in {where}, so nothing was {done}. Which folder is it in?'
        shown += " I don't look in protected folders." if passed else ""
        spoken = f"{none} called {clarify._ear(thing)}, so nothing was {done}. Which folder is it in?"
        return NotFound(shown, spoken, shown)
    if not fits:
        return None  # the words fit different things: more was said than one name
    if len(fits) > MOST:
        shown = f'More than four {noun}s fit "{thing}" in {where}, so nothing was {done}. Tell me more of its name.'
        spoken = f"More than four {noun}s fit {clarify._ear(thing)}, so nothing was {done}. Tell me more of its name."
        return NotFound(shown, spoken, shown)
    candidates = clarifier._describe(fits, dirs=asked.dirs)
    covered = asked.exact or all(asked.words <= clarify._cover(path, set(asked.words)) for path in fits)
    if len(fits) == 1:
        if covered and (asked.use == READ or not cut):
            return Settled(candidates[0], asked.use, asked.whole)
        if covered:  # there may be another one in the folders not reached: a change is not planned on that
            shown = (
                f"I found {candidates[0].named()}, but ran out of time before I had looked through every folder. "
                f"Nothing was {done}. Say its name if you mean that one."
            )
            return NotFound(shown, "", f"I did not get through every folder. Nothing was {done}.")
        if not about_files:
            return None
        none = f'I found no {noun} for "{thing}"'
        shown = (
            f"{none}; the closest is {candidates[0].named()}. Nothing was {done}. Say its name if you mean that one."
        )
        return NotFound(shown, "", f"{none}. Nothing was {done}.")
    name = " ".join(word for word in asked.said if clarify._hits(word, fits, asked.dirs))
    pointed = clarify._dated(set(clarify.tokens(request)) - {"may"}, candidates)
    pointed = pointed or clarify._told(settled_by, name, candidates)
    if pointed is not None:
        return Settled(pointed, asked.use, asked.whole)
    if asked.use in (COPY, READ) and not asked.dirs and clarify._identical(fits):
        return Settled(candidates[0], asked.use, asked.whole)
    shown = clarify._name(fits[0]) if asked.exact else name
    return Unclear(
        "folder" if asked.dirs else "file", asked.use, shown or "one", tuple(candidates),
        reads_all=asked.use == READ and asked.whole and not asked.dirs,
    )  # fmt: skip


def _below(path: str, folder: Path) -> bool:
    return clarify._inside(clarify._norm(path), clarify._norm(str(folder)))


def _where(talked: Sequence[Path], own: Sequence[Path]) -> str:
    names = list(dict.fromkeys(folder.name for folder in (*talked, *own) if folder.name))
    if not names:
        return ""
    if len(names) > 3:
        return f"{', '.join(names[:3])} and {len(names) - 3} more folder{'s' if len(names) > 4 else ''}"
    return " and ".join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else f"your {names[0]} folder"


def read_plan(paths: Sequence[str], request: str) -> ActionPlan:
    """A plan that reads each of ``paths``, made in code: the request asked for nothing else."""
    actions = []
    for path in paths:
        parsed = os.path.splitext(path)[1].casefold() in _PARSED
        actions.append(
            Action(action_type=ActionType.FILE_PARSE, target=path, parameters=FileIntelParams(path=path))
            if parsed
            else Action(action_type=ActionType.FILE_READ, target=path, parameters=FileParams(path=path))
        )
    count = {2: "Two", 3: "Three", 4: "Four"}.get(len(paths), "")
    said = f"{count} files fit, so all of them are shown." if count else f"Read {clarify._name(paths[0])}."
    return ActionPlan(actions=actions, explanation=said, raw_input=request)


__all__ = ["NotFound", "Settled", "look", "read_plan"]
