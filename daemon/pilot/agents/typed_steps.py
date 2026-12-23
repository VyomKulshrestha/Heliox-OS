"""Plan steps written in the exact form Heliox's own actions take, decided in code while a plan is read.

A model writes a git step's files the way git does, by their place in the repository ("README.md"), while every step
that runs names full paths. ``repository_files`` turns such a name into the full path before anything else reads the
plan, so the approval card, the validator, git and the receipt all have the same path.

A model also writes a shell command or code for a job one of Heliox's own actions does, and a shell or code step always
stops for approval. ``as_typed`` takes the few such steps that are exactly one of those actions:

- a plain ``mkdir`` of a folder that a later file step of the plan puts something into: file_write, file_copy and
  file_move make the folder they write to, so the step goes;
- a plain ``move`` or ``copy`` of one full path to another: file_move or file_copy, which can be undone;
- code after a page fetch that prints the page's title: the fetch's own answer names it, so the step goes; code that
  prints the page's text: api_scrape, which returns it.

Anything more (a flag, a pattern, a variable, a second command, one more thing the code reads or prints, a step that
uses the code's output) stays the shell or code step it is, with its approval, and so does every such step when the
request itself asks for a command or code. The steps put in their place are checked, reviewed and approved like any
other step of a plan.

Nothing here allows anything: a name that does not stay inside the repository is left as it was written, and the
validator refuses it (``pilot.security.sanitizer.Sanitizer.validate_path``).
"""

from __future__ import annotations

import ast
import logging
import ntpath
import os
import re
from collections.abc import Sequence
from pathlib import PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

from pilot.actions import Action, ActionType, ApiRequestParams, FileParams

logger = logging.getLogger("pilot.agents.typed_steps")


def _inside(path: str, folder: str) -> bool:
    path, folder = os.path.normcase(path), os.path.normcase(folder)
    try:
        return os.path.commonpath([path, folder]) == folder
    except ValueError:  # two drives, or a relative path
        return False


def _repository_file(repo: str, name: str) -> str:
    written = name.strip()
    # Only a plain relative name is resolved: no drive ("C:notes.txt"), no root ("\\notes.txt"), no home folder, and
    # none of git's own patterns (":(top)", "*.py"), which are not one place in the repository.
    if (
        not written
        or PureWindowsPath(written).anchor
        or PurePosixPath(written).is_absolute()
        or written.startswith(("~", ":"))
        or any(mark in written for mark in "*?")
    ):
        return name
    full = os.path.normpath(os.path.join(repo, written))
    if not _inside(full, os.path.normpath(repo)):
        return name
    # The same through links: a folder in the repository that points elsewhere is not a way out of it.
    return full if _inside(os.path.realpath(full), os.path.realpath(repo)) else name


def repository_files(repo: str, files: Sequence[str]) -> list[str]:
    """``files`` of a git step in the repository ``repo``, each relative name as its full path when that stays inside
    ``repo`` ("." is ``repo`` itself, every change). A name that leaves it, and every name when ``repo`` is not a full
    path, stays as written, for the validator to refuse."""
    if not (PureWindowsPath if os.name == "nt" else PurePosixPath)(repo or "").is_absolute():
        return list(files)
    return [_repository_file(repo, name) if isinstance(name, str) else name for name in files]


# ── shell steps that are one of Heliox's own file actions ────────────────────────────────────────────────────────

# The person asked for a command or code itself ("run mkdir ...", "with Python"): their words are the step.
_ASKS_FOR_CODE = re.compile(
    r"\b(?:commands?|shell|terminal|powershell|cmd|bash|scripts?|(?<!status )code|python|javascript|mkdir|regex)\b",
    re.IGNORECASE,
)
# Anything a shell would expand, join or redirect: such a line is more than its one path.
_SHELL_MEANING = re.compile(r"[*?%$`~|&;<>(){}\[\]!^\n\r\"']")
_FILE_STEPS = frozenset({ActionType.FILE_WRITE, ActionType.FILE_COPY, ActionType.FILE_MOVE})
_MOVES = {
    "move": ActionType.FILE_MOVE,
    "mv": ActionType.FILE_MOVE,
    "copy": ActionType.FILE_COPY,
    "cp": ActionType.FILE_COPY,
}


def _plain(action: Action) -> bool:
    """A step with nothing beside its own command: no administrator rights, folder, input or rollback."""
    params = action.parameters
    return not (
        action.requires_root
        or action.use_previous_output
        or action.rollback_action is not None
        or getattr(params, "elevated", False)
        or getattr(params, "working_directory", None)
    )


def _command(action: Action) -> list[str]:
    """The words of a shell step that is one plain command, quotes read; [] for any other step."""
    if not _plain(action):
        return []
    params = action.parameters
    if action.action_type == ActionType.SHELL_COMMAND:
        words = [str(getattr(params, "command", "") or ""), *map(str, getattr(params, "args", None) or [])]
        if not any('"' in word or "'" in word for word in words):
            return words
        line = " ".join(words)
    elif action.action_type == ActionType.SHELL_SCRIPT:
        line = str(getattr(params, "script", "") or "").strip()
    else:
        return []
    if "\n" in line:
        return []
    found = re.findall(r"\"([^\"]*)\"|'([^']*)'|(\S+)", line)
    return [double or single or bare for double, single, bare in found]


def _full_path(text: str) -> bool:
    """One full path, by this computer's rules, with nothing in it a shell reads ("/y" on Windows is a switch)."""
    if not text or _SHELL_MEANING.search(text):
        return False
    return PureWindowsPath(text).is_absolute() if os.name == "nt" else text.startswith("/") and "\\" not in text


def _folder_made(action: Action) -> str:
    """The one folder a plain mkdir step makes; "" for any other step."""
    words = _command(action)
    if len(words) < 2 or words[0].casefold() not in {"mkdir", "md"}:
        return ""
    rest = [word for word in words[1:] if word not in {"-p", "--parents"}]
    return os.path.normpath(rest[0]) if len(rest) == 1 and _full_path(rest[0]) else ""


def _same(one: str, other: str) -> bool:
    return os.path.normcase(os.path.normpath(one)) == os.path.normcase(os.path.normpath(other))


def _written_path(action: Action) -> str:
    params = action.parameters
    return str((params.path if action.action_type == ActionType.FILE_WRITE else params.destination) or "")


def _without_folder_steps(actions: list[Action]) -> list[Action]:
    kept = list(actions)
    for index in range(len(kept) - 1, -1, -1):
        folder = _folder_made(kept[index])
        if not folder:
            continue
        users: list[int] = []
        for later in range(index + 1, len(kept)):
            step = kept[later]
            if _folder_made(step):
                continue
            if step.action_type not in _FILE_STEPS:
                break  # a step that may need the folder to be there: nothing after it counts
            if _full_path_inside(_written_path(step), folder):
                users.append(later)
        if not users:
            continue
        into = [later for later in users if _same(_written_path(kept[later]), folder)]
        if any(kept[later].action_type == ActionType.FILE_WRITE or kept[later].parameters.recursive for later in into):
            continue
        for later in into:
            # "move a.txt to archive" meant into the folder just made: without that step it would name the file.
            step = kept[later]
            inside = os.path.join(folder, ntpath.basename(step.parameters.path.rstrip("\\/").replace("/", "\\")))
            kept[later] = step.model_copy(
                update={"parameters": step.parameters.model_copy(update={"destination": inside})}
            )
        logger.info("Plan: a mkdir step is left out; the file step after it makes the folder")
        del kept[index]
    return kept


def _full_path_inside(path: str, folder: str) -> bool:
    return os.path.isabs(path) and _inside(os.path.normpath(path), folder)


def _typed_move(action: Action) -> Action:
    words = _command(action)
    kind = _MOVES.get(words[0].casefold()) if len(words) == 3 else None
    if kind is None or action.expect is not None or not (_full_path(words[1]) and _full_path(words[2])):
        return action
    logger.info("Plan: a plain %s command is the %s action", words[0], kind.value)
    return Action(action_type=kind, target=words[1], parameters=FileParams(path=words[1], destination=words[2]))


# ── code that only reads a fetched page's title or text ──────────────────────────────────────────────────────────

_PAGE_MODULES = frozenset({"re", "html", "json", "bs4"})
_SEARCHES = frozenset({"search", "findall", "match", "find", "select_one"})
_HELPERS = frozenset({"group", "strip", "lstrip", "rstrip", "unescape", "get_text", "loads", "get", "join", "split"})
_NOT_ONE_READ = (
    ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.While, ast.For, ast.With, ast.Raise, ast.Global,
    ast.Delete, ast.AugAssign, ast.Await, ast.Yield, ast.YieldFrom, ast.NamedExpr, ast.Starred,
)  # fmt: skip
_TITLE_PATTERN = re.compile(r"^(?:\(\?\w+\))?<title\b|^title$", re.IGNORECASE)
_TAG_PATTERN = re.compile(r"^(?:<\[\^>\]\+>|<\[\^<\]\+\?>|<\.\*\?>|\\s\+|\\n\+|\\s\*\\n\\s\*|\\n\\s\*\\n)$")


def page_part(code: str) -> str:
    """ "title" or "text" when Python ``code`` does nothing but print that part of the page in PREV_OUTPUT, else ""."""
    try:
        nodes = list(ast.walk(ast.parse(code or "")))
    except (SyntaxError, ValueError):
        return ""
    page = {"PREV_OUTPUT"}  # the names that hold the whole page
    assigned = [node for node in nodes if isinstance(node, ast.Assign)]
    if any(not isinstance(target, ast.Name) or target.id == "PREV_OUTPUT" for a in assigned for target in a.targets):
        return ""
    for node in [*assigned, *assigned]:
        if _is_page(node.value, page):
            page.update(target.id for target in node.targets if isinstance(target, ast.Name))
    parts: set[str] = set()
    printed: list[ast.Call] = []
    for node in nodes:
        if isinstance(node, _NOT_ONE_READ):
            return ""
        if isinstance(node, ast.Import) and any(name.name not in _PAGE_MODULES for name in node.names):
            return ""
        if isinstance(node, ast.ImportFrom) and node.module not in _PAGE_MODULES:
            return ""
        if isinstance(node, ast.Attribute) and node.attr in {"title", "text"} and _is_page(node.value, page):
            parts.add(node.attr)  # soup.title, soup.text
        if not isinstance(node, ast.Call):
            continue
        plain_name = isinstance(node.func, ast.Name)
        called = _called(node)
        first = node.args[0] if node.args else None
        pattern = first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else ""
        if called == "print" and plain_name:
            printed.append(node)
        elif called in _SEARCHES:
            if not _TITLE_PATTERN.match(pattern):
                return ""
            parts.add("title")
        elif called == "sub":
            if not _TAG_PATTERN.match(pattern):
                return ""
            if pattern.startswith("<"):
                parts.add("text")
        elif called == "get_text":
            if _is_page(node.func.value, page):
                parts.add("text")
        elif called not in _HELPERS and not (called in {"BeautifulSoup", "str"} and plain_name):
            return ""
    if len(printed) != 1 or any(_is_page(arg, page) for arg in printed[0].args) or len(parts) != 1:
        return ""
    return parts.pop()


def _called(node: ast.Call) -> str:
    return node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")


def _is_page(node: ast.AST, page: set[str]) -> bool:
    """Whether an expression may still be the whole page or a piece cut from it, not a title or text read out of it."""
    if isinstance(node, ast.Name):
        return node.id in page
    if isinstance(node, ast.Attribute) and node.attr in {"title", "text"}:
        return False
    if isinstance(node, ast.Call) and _called(node) in _SEARCHES | {"sub", "get_text"}:
        return False
    return any(_is_page(child, page) for child in ast.iter_child_nodes(node))


def _read_page_steps(actions: list[Action]) -> tuple[list[Action], str]:
    """A page fetch and the code after it that only reads its title or text, as the fetch alone; and what the plan
    does now ("" when nothing changed)."""
    if len(actions) < 2:
        return actions, ""
    fetch, code = actions[-2:]
    params = fetch.parameters
    if (
        fetch.action_type != ActionType.API_REQUEST
        or not isinstance(params, ApiRequestParams)
        or params.method.strip().upper() != "GET"
        or code.action_type != ActionType.CODE_EXECUTE
        or code.requires_root
        or code.expect is not None
        or str(getattr(code.parameters, "language", "") or "python").casefold() not in {"python", "python3", "py"}
    ):
        return actions, ""
    part = page_part(str(getattr(code.parameters, "code", "") or ""))
    if part == "text":
        if params.headers or params.params or params.body is not None:
            return actions, ""  # api_scrape sends none of these
        fetch = Action(
            action_type=ActionType.API_SCRAPE,
            target=fetch.target,
            parameters=ApiRequestParams(
                url=params.url,
                extract="text",
                allow_private_network=params.allow_private_network,
                local_addresses=params.local_addresses,
            ),
        )
    if not part:
        return actions, ""
    logger.info("Plan: code that only read the page's %s is left out; the fetch gives it", part)
    host = urlsplit(params.url).hostname or params.url
    return [*actions[:-2], fetch], f"Fetch the page at {host} and give its {part}."


def as_typed(actions: Sequence[Action], request: str) -> tuple[list[Action], str]:
    """``actions`` with each shell or code step that is exactly one of Heliox's own actions replaced by it (see the
    module's text), and the plan's new explanation when the old one described a step that is gone, else ""."""
    steps = list(actions)
    if _ASKS_FOR_CODE.search(_without_paths(request)):
        return steps, ""
    steps = _without_folder_steps([_typed_move(step) for step in steps])
    return _read_page_steps(steps)


def _without_paths(request: str) -> str:
    """The request's words without its paths, file names and addresses: a folder called "scripts" asks for none."""
    return " ".join(word for word in str(request or "").split() if not re.search(r"[\\/]|\w\.\w", word))


__all__ = ["as_typed", "page_part", "repository_files"]
