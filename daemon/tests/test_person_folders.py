"""The person's standard folders are found where each system keeps them. The system, the home folder and Windows' answer
are given, so every system's rule is checked on any machine."""

from __future__ import annotations

from pathlib import Path

import pytest

from pilot.actions import ActionPlan
from pilot.agents.clarify import Clarifier
from pilot.system.person_folders import person_folders, person_roots
from pilot.workflows import file_finder
from pilot.workflows.file_finder import FileFinder

ENGLISH = ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos")


def make(*folders: Path) -> None:
    for folder in folders:
        folder.mkdir(parents=True)


def test_windows_follows_a_folder_that_onedrive_keeps_and_the_one_left_behind(tmp_path):
    home, moved = tmp_path / "home", tmp_path / "home" / "OneDrive - Work" / "Dokumente"
    make(moved, home / "Documents", home / "Music")
    places = {"Documents": moved, "Music": home / "Music", "Videos": tmp_path / "gone"}
    found = person_folders("win32", home, own_home=True, known=places.get)
    assert found["Documents"] == [moved, home / "Documents"]
    assert found["Music"] == [home / "Music"] and found["Videos"] == [] and found["Desktop"] == []
    roots = person_roots("win32", home, own_home=True, known=places.get)
    assert roots == [moved, home / "Documents", home / "Music", home / "OneDrive - Work"]


def test_windows_is_not_asked_under_a_home_folder_that_is_not_the_accounts(tmp_path):
    make(tmp_path / "Documents")

    def asked(name):
        raise AssertionError("the real account's folder was asked for")

    found = person_folders("win32", tmp_path, own_home=False, known=asked)
    assert found["Documents"] == [tmp_path / "Documents"]


def test_macos_keeps_films_in_movies(tmp_path):
    make(*(tmp_path / name for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Movies")))
    found = person_folders("darwin", tmp_path)
    assert found["Videos"] == [tmp_path / "Movies"]
    assert [folders[0].name for folders in found.values()] == [*ENGLISH[:5], "Movies"]


def test_linux_uses_the_xdg_folders_in_the_persons_language(tmp_path):
    make(tmp_path / ".config", tmp_path / "Dokumente", tmp_path / "Bilder", tmp_path / "Musik", tmp_path / "Videos")
    data = tmp_path / "data" / "filme"
    make(data)
    lines = [
        'XDG_DOCUMENTS_DIR="$HOME/Dokumente"', 'XDG_PICTURES_DIR="$HOME/Bilder"', f'XDG_VIDEOS_DIR="{data.as_posix()}"',
        'XDG_MUSIC_DIR="$HOME/"', 'XDG_DOWNLOAD_DIR="Downloads"',
    ]  # fmt: skip
    (tmp_path / ".config" / "user-dirs.dirs").write_text("\n".join(lines), encoding="utf-8")
    found = person_folders("linux", tmp_path)
    assert found["Documents"] == [tmp_path / "Dokumente"] and found["Pictures"] == [tmp_path / "Bilder"]
    assert found["Music"] == [] and found["Downloads"] == []  # turned off; not a path the spec allows
    if data.as_posix().startswith("/"):  # an absolute path of another system is not one here
        assert found["Videos"][0] == data
    assert found["Videos"][-1] == tmp_path / "Videos"


def test_linux_without_the_file_uses_the_plain_names(tmp_path):
    make(*(tmp_path / name for name in ENGLISH))
    assert person_roots("linux", tmp_path) == [tmp_path / name for name in ENGLISH]


@pytest.mark.parametrize(
    ("system", "asked", "on_disk"),
    [
        ("win32", "my Documents folder", "OneDrive/Dokumente"),
        ("darwin", "my Movies folder", "Movies"),
        ("linux", "my Documents folder", "Dokumente"),
    ],
)
def test_a_folder_the_request_names_is_found_whatever_it_is_called(tmp_path, monkeypatch, system, asked, on_disk):
    folder = tmp_path / on_disk
    make(folder, tmp_path / ".config")
    (folder / "report.txt").write_text("x", encoding="utf-8")
    (tmp_path / ".config" / "user-dirs.dirs").write_text('XDG_DOCUMENTS_DIR="$HOME/Dokumente"', encoding="utf-8")
    known = {"Documents": folder}.get
    how = {"own_home": True, "known": known}
    monkeypatch.setattr(file_finder, "person_folders", lambda: person_folders(system, tmp_path, **how))
    monkeypatch.setattr(file_finder, "person_roots", lambda: person_roots(system, tmp_path, **how))
    finder = FileFinder()
    looker = Clarifier(roots=finder.roots, named=finder.named)
    plan = ActionPlan(actions=[], explanation="Please give me the full path.")
    assert looker.find(f"Delete the report in {asked}", plan).candidate.value == str(folder / "report.txt")
    assert len(finder.search(["report"])[0]) == 1  # a folder inside another is not searched twice
    missing = looker.find(f"Delete the letter in {asked}", plan)
    assert f"in your {folder.name} folder" in missing.sentence


def test_a_finder_with_its_own_folders_never_asks_for_the_persons(tmp_path):
    assert FileFinder(roots=lambda: [tmp_path]).named() == {}
