"""Plan steps written in the exact form Heliox's own actions take, decided in code while a plan is read.

A model writes a git step's files the way git does, by their place in the repository ("README.md"), while every step
that runs names full paths. ``repository_files`` turns such a name into the full path before anything else reads the
plan, so the approval card, the validator, git and the receipt all have the same path.

Nothing here allows anything: a name that does not stay inside the repository is left as it was written, and the
validator refuses it (``pilot.security.sanitizer.Sanitizer.validate_path``).
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import PurePosixPath, PureWindowsPath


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
    if not os.path.isabs(repo or ""):
        return list(files)
    return [_repository_file(repo, name) if isinstance(name, str) else name for name in files]


__all__ = ["repository_files"]
