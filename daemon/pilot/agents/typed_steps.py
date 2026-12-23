"""Plan steps written in the exact form Heliox's own actions take, decided in code while a plan is read.

A model writes a git step's files the way git does, by their place in the repository ("README.md"), while every step
that runs names full paths. ``repository_files`` turns such a name into the full path before anything else reads the
plan, so the approval card, the validator, git and the receipt all have the same path.

A model also writes a shell command or code for a job one of Heliox's own actions does, and a shell or code step always
stops for approval. ``as_typed`` takes the few such steps that are exactly one of those actions:

- a plain ``mkdir`` of a folder that a later file step of the plan puts something into: file_write, file_copy and
  file_move make the folder they write to, so the step goes;
- a plain ``move`` or ``copy`` of one full path to another: file_move or file_copy, which can be undone. What is plain
  depends on the shell that would run the step (``_command``): "/y" is a switch to cmd and a path to bash, and
  PowerShell's move refuses to replace a file where cmd's and bash's replace it, as file_move does;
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
import posixpath
import re
from collections.abc import Sequence
from pathlib import PurePosixPath, PureWindowsPath
from types import ModuleType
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
    if not full_path(repo):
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
# cmd also splits a line at , and = and joins two files at +; PowerShell makes a list at , and reads curly quotes as
# quotes.
_WINDOWS_MEANING = re.compile("[,=+\u2018\u2019\u201a\u201b\u201c\u201d\u201e]")
_FILE_STEPS = frozenset({ActionType.FILE_WRITE, ActionType.FILE_COPY, ActionType.FILE_MOVE})
_CMD, _POWERSHELL, _POSIX = "cmd", "powershell", "posix"
_MOVES = {"mv": ActionType.FILE_MOVE, "cp": ActionType.FILE_COPY}
_WINDOWS_MOVES = {**_MOVES, "move": ActionType.FILE_MOVE, "copy": ActionType.FILE_COPY}
_INTERPRETERS = {
    "powershell": _POWERSHELL, "pwsh": _POWERSHELL, "cmd": _CMD, "bash": _POSIX, "sh": _POSIX, "zsh": _POSIX,
}  # fmt: skip
# One word of a line, whole: quoted from end to end, or with no quote in it. 'a"b c"' and '"a""b"' are neither.
_WORD = re.compile(r"""[ \t]*(?:"([^"]*)"|'([^']*)'|([^\s"']+))(?=[ \t]|$)""")


def _paths(windows: bool) -> ModuleType:
    return ntpath if windows else posixpath


def full_path(text: str, windows: bool | None = None) -> bool:
    """Whether ``text`` is a full path on Windows, or on Linux and macOS (None: on this computer). "C:/a.txt" is a
    relative name on Linux, "/a.txt" has no drive on Windows, and "~/a.txt" is full on neither."""
    if windows is None:
        windows = os.name == "nt"
    return (PureWindowsPath if windows else PurePosixPath)(text or "").is_absolute()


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


def _words(line: str, quotes: str) -> list[str]:
    """The words of one line, when each is whole and no quote but those in ``quotes`` is used; else []."""
    line = line.strip(" \t")
    if any(mark in line and mark not in quotes for mark in "\"'"):
        return []
    words, at = [], 0
    while at < len(line):
        found = _WORD.match(line, at)
        if found is None:
            return []
        words.append(next(group for group in found.groups() if group is not None))
        at = found.end()
    return words


def _command(action: Action, windows: bool) -> tuple[str, list[str]]:
    """The shell that would run a step and the words it would read, for a step that is one plain command, as
    pilot.system.command_line and platform_detect.run_shell_script run it; ("", []) for any other step."""
    if not _plain(action):
        return "", []
    params = action.parameters
    if action.action_type == ActionType.SHELL_COMMAND:
        command, args = str(getattr(params, "command", "") or ""), list(map(str, getattr(params, "args", None) or []))
        shell = _CMD if windows else _POSIX
        if args or not windows:
            return shell, [command, *args]  # each argument is one word as it is: a quote in it is part of the name
        return shell, _words(command, '"')  # a whole line as the command is taken apart on Windows only
    if action.action_type != ActionType.SHELL_SCRIPT:
        return "", []
    named = str(getattr(params, "interpreter", None) or ("powershell" if windows else "bash"))
    shell = _INTERPRETERS.get(named, "")
    if not shell or (shell == _POSIX) is windows:
        return "", []  # bash on Windows and PowerShell on Linux have paths and commands of their own
    # A quoted name in a cmd script is changed on its way to cmd.
    line = str(getattr(params, "script", "") or "").strip()
    return shell, _words(line, "" if shell == _CMD else "\"'")


def _is_place(text: str, shell: str) -> bool:
    """One full path, as ``shell`` reads it, with nothing in it the shell reads as more than a name."""
    windows = shell != _POSIX
    if not full_path(text, windows) or _SHELL_MEANING.search(text):
        return False
    if not windows:
        return "\\" not in text
    return not _WINDOWS_MEANING.search(text) and not (shell == _CMD and "/" in text)


def _folder_made(action: Action, windows: bool) -> str:
    """The one folder a plain mkdir step makes; "" for any other step."""
    shell, words = _command(action, windows)
    if len(words) < 2:
        return ""
    name = words[0].casefold() if windows else words[0]
    if name != "mkdir" and not (windows and name == "md"):
        return ""
    # To cmd "-p" is a second folder.
    also = {_POSIX: {"-p", "--parents"}, _POWERSHELL: {"-p"}}.get(shell, set())
    rest = [word for word in words[1:] if word not in also]
    return _paths(windows).normpath(rest[0]) if len(rest) == 1 and _is_place(rest[0], shell) else ""


def _same(one: str, other: str, windows: bool) -> bool:
    paths = _paths(windows)
    return paths.normcase(paths.normpath(one)) == paths.normcase(paths.normpath(other))


def _written_path(action: Action) -> str:
    params = action.parameters
    return str((params.path if action.action_type == ActionType.FILE_WRITE else params.destination) or "")


def _without_folder_steps(actions: list[Action], windows: bool) -> list[Action]:
    paths = _paths(windows)
    kept = list(actions)
    for index in range(len(kept) - 1, -1, -1):
        folder = _folder_made(kept[index], windows)
        if not folder:
            continue
        users: list[int] = []
        for later in range(index + 1, len(kept)):
            step = kept[later]
            if _folder_made(step, windows):
                continue
            if step.action_type not in _FILE_STEPS:
                break  # a step that may need the folder to be there: nothing after it counts
            if _full_path_inside(_written_path(step), folder, windows):
                users.append(later)
        if not users:
            continue
        into = [later for later in users if _same(_written_path(kept[later]), folder, windows)]
        if any(kept[later].action_type == ActionType.FILE_WRITE or kept[later].parameters.recursive for later in into):
            continue
        for later in into:
            # "move a.txt to archive" meant into the folder just made: without that step it would name the file.
            step = kept[later]
            inside = paths.join(folder, paths.basename(paths.normpath(step.parameters.path)))
            kept[later] = step.model_copy(
                update={"parameters": step.parameters.model_copy(update={"destination": inside})}
            )
        logger.info("Plan: a mkdir step is left out; the file step after it makes the folder")
        del kept[index]
    return kept


def _full_path_inside(path: str, folder: str, windows: bool) -> bool:
    paths = _paths(windows)
    if not full_path(path, windows):
        return False
    path, folder = paths.normcase(paths.normpath(path)), paths.normcase(folder)
    try:
        return paths.commonpath([path, folder]) == folder
    except ValueError:  # two drives
        return False


def _typed_move(action: Action, earlier: Sequence[Action], windows: bool) -> Action:
    shell, words = _command(action, windows)
    if len(words) != 3 or action.expect is not None:
        return action
    kind = _WINDOWS_MOVES.get(words[0].casefold()) if windows else _MOVES.get(words[0])
    source, destination = words[1:]
    if kind is None or not (_is_place(source, shell) and _is_place(destination, shell)):
        return action
    if source.endswith(("/", "\\")) or destination.endswith(("/", "\\")):
        return action  # "into that folder, which has to be there": the file action would make a file of that name
    if kind is ActionType.FILE_COPY:
        if os.path.isdir(source):
            return action  # each shell does something else with a folder, and file_copy refuses it
    elif os.path.lexists(os.path.join(destination, _paths(windows).basename(source))):
        return action  # moved into a folder that holds that name: a shell replaces it, file_move does not
    if shell == _POWERSHELL and kind is ActionType.FILE_MOVE:
        # It refuses to replace a file, which file_move does. Nothing before it in the plan may put one there either.
        if os.path.isfile(destination) or not all(_folder_made(step, windows) for step in earlier):
            return action
    logger.info("Plan: a plain %s command is the %s action", words[0], kind.value)
    return Action(action_type=kind, target=source, parameters=FileParams(path=source, destination=destination))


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


def as_typed(actions: Sequence[Action], request: str, *, windows: bool | None = None) -> tuple[list[Action], str]:
    """``actions`` with each shell or code step that is exactly one of Heliox's own actions replaced by it (see the
    module's text), and the plan's new explanation when the old one described a step that is gone, else "". ``windows``:
    the system whose shells would run the steps (None: this computer's)."""
    windows = os.name == "nt" if windows is None else windows
    steps = list(actions)
    if _ASKS_FOR_CODE.search(_without_paths(request)):
        return steps, ""
    steps = [_typed_move(step, steps[:index], windows) for index, step in enumerate(steps)]
    steps = _without_folder_steps(steps, windows)
    return _read_page_steps(steps)


def _without_paths(request: str) -> str:
    """The request's words without its paths, file names and addresses: a folder called "scripts" asks for none."""
    return " ".join(word for word in str(request or "").split() if not re.search(r"[\\/]|\w\.\w", word))


__all__ = ["as_typed", "page_part", "repository_files"]
