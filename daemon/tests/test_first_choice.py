"""Whether an install is new or was running before Heliox asked which apps it may read (pilot.live.first_choice), and
what the record says of it. Each profile is made in the test's folder; the settings file is a real one."""

from __future__ import annotations

import json

import pytest

from pilot import config as config_module
from pilot.config import PilotConfig
from pilot.live import consent_record as record_module
from pilot.live.consent_record import KEPT_NAMES, ConsentRecord, Reading, only_narrows, reads_less
from pilot.live.first_choice import ASK, CARRIED, CHOSEN, MARKER, NEW, UNREADABLE, settle
from pilot.live.focused_text_policy import access_of
from pilot.workflows.privacy import STORES


@pytest.fixture
def profile(monkeypatch, tmp_path):
    """A config folder and a data folder. ``start`` is a daemon's start: load the settings, settle, and say both."""
    settings, data = tmp_path / "config" / "config.toml", tmp_path / "data"
    settings.parent.mkdir()
    data.mkdir()
    monkeypatch.setattr(config_module, "CONFIG_DIR", settings.parent)
    monkeypatch.setattr(config_module, "CONFIG_FILE", settings)
    monkeypatch.setattr(config_module, "RESTRICTIONS_FILE", settings.parent / "restrictions.toml")

    class Profile:
        file, folder = settings, data

        def write(self, text: str) -> None:
            settings.write_text(text, encoding="utf-8")

        def start(self, last_version: str | None = None) -> tuple[str, PilotConfig]:
            config = PilotConfig.load()
            return settle(config, data, last_version), config

    return Profile()


# What each version leaves behind, and what a start of this one makes of it.
EARLIER = {
    "first run finished": ("first_run_complete = true\n", None, False),
    "live was on": ("[live]\nenabled = true\n", None, False),
    "an older version was seen": ("", "0.17.0", False),
    "older, with a two-part version": ("", "0.9", False),
    "only its database": ("", None, True),
    "settings and data, first run unfinished": ('[model]\nprovider = "ollama"\n', "0.16.0", True),
}


@pytest.mark.parametrize("name", EARLIER)
def test_an_install_from_before_keeps_every_app_except_these_once(profile, name):
    text, version, database = EARLIER[name]
    if text:
        profile.write(text)
    if database:
        (profile.folder / "pilot.db").write_bytes(b"")
    found, config = profile.start(version)
    assert found == CARRIED and config.live.app_mode == "except" and access_of(config).may_look
    record = ConsentRecord(profile.folder / record_module.FILE_NAME)
    entry = record.start(Reading.of(config), carried_over=config._live_carried_over)
    assert entry["how"] == "carried over from before this version"
    assert {"what": "mode kept", "to": "every app except these"} in entry["changed"]
    # The next start finds the choice in the settings, whatever version was seen last, and writes nothing more.
    found, config = profile.start("0.18.0")
    assert found == CHOSEN and config.live.app_mode == "except"
    assert record.start(Reading.of(config), carried_over=getattr(config, "_live_carried_over", False)) is None
    assert record.count() == 1


def test_a_new_install_has_chosen_nothing_on_its_first_day_or_its_second(profile):
    found, config = profile.start()
    assert found == NEW and config.live.app_mode == "" and access_of(config).reads_nothing
    assert not profile.file.exists()  # nothing was saved for the person
    assert (profile.folder / MARKER).is_file()
    record = ConsentRecord(profile.folder / record_module.FILE_NAME)
    assert record.start(Reading.of(config)) is None
    # What a first day leaves: a database, the version seen, and settings saved by a client that knows no choice.
    (profile.folder / "pilot.db").write_bytes(b"")
    for version in ("0.18.0", "0.17.0", None):
        found, config = profile.start(version)
        assert found == ASK and access_of(config).reads_nothing
    config.first_run_complete = True
    config.save()  # the first-run screen was finished without an answer
    found, config = profile.start("0.18.0")
    assert found == CHOSEN and config.live.app_mode == "" and access_of(config).reads_nothing


@pytest.mark.parametrize("version", ["0.18.0", "0.18.1", "0.19.0", "1.0", "nightly"])
def test_a_profile_a_newer_version_made_is_never_carried_over(profile, version):
    profile.write("first_run_complete = true\n[live]\nenabled = true\n")
    (profile.folder / "pilot.db").write_bytes(b"")
    found, config = profile.start(version)
    assert found == NEW and access_of(config).reads_nothing


def test_a_newer_versions_own_choice_is_kept_as_written_and_reads_nothing(profile):
    profile.write('first_run_complete = true\n[live]\napp_mode = "ask"\n')
    found, config = profile.start("0.19.0")
    assert found == CHOSEN and config.live.app_mode == "ask" and access_of(config).problem == "unknown_mode"


def test_old_settings_put_back_over_this_versions_profile_ask_again(profile):
    profile.start()
    profile.write("first_run_complete = true\n[live]\nenabled = true\n")
    found, config = profile.start("0.18.0")
    assert found == ASK and access_of(config).reads_nothing


def test_a_heliox_backup_restored_into_a_new_profile_carries_nothing_over(profile, tmp_path):
    from pilot.workflows.privacy import create_backup, restore_backup

    old = tmp_path / "old"
    old.mkdir()
    (old / "notes.json").write_text("[]", encoding="utf-8")
    (old / record_module.FILE_NAME).write_text(json.dumps({"at": "x", "changed": []}) + "\n", encoding="utf-8")
    (old / MARKER).write_text("{}", encoding="utf-8")
    backup = create_backup(old, tmp_path / "Downloads")
    profile.start()
    restore_backup(profile.folder, tmp_path / "Downloads", backup.name)
    assert not (profile.folder / record_module.FILE_NAME).exists()
    found, config = profile.start("0.18.0")
    assert found == ASK and access_of(config).reads_nothing


def test_settings_that_cannot_be_read_settle_nothing(profile):
    profile.write("this is not toml")
    (profile.folder / "pilot.db").write_bytes(b"")
    found, config = profile.start("0.17.0")
    assert found == UNREADABLE and access_of(config).reads_nothing and not (profile.folder / MARKER).exists()


def test_a_carried_choice_that_cannot_be_saved_holds_for_this_run(profile, monkeypatch):
    profile.write("first_run_complete = true\n")

    def full(self):
        raise OSError("disk full")

    monkeypatch.setattr(PilotConfig, "save", full)
    found, config = profile.start("0.17.0")
    assert found == CARRIED and access_of(config).may_look and not (profile.folder / MARKER).exists()


# ── the record ──


EXCEPT = Reading(mode="except", excluded=("Slack",))
ONLY = Reading(mode="only", only=("Code", "Word"), excluded=("Slack",))
NONE = Reading(mode="none", excluded=("Slack",))


@pytest.mark.parametrize(
    ("before", "after", "less"),
    [
        (EXCEPT, NONE, True),
        (ONLY, NONE, True),
        (EXCEPT, ONLY, True),
        (EXCEPT, Reading(mode="except", excluded=("Slack", "Word")), True),
        (ONLY, Reading(mode="only", only=("Code",), excluded=("Slack",)), True),
        (Reading(), EXCEPT, False),
        (Reading(), NONE, False),
        (NONE, EXCEPT, False),
        (EXCEPT, Reading(mode="except"), False),
    ],
)
def test_reading_less_says_what_happens_to_the_names_kept_before(tmp_path, before, after, less):
    assert reads_less(before, after) is less
    entry = ConsentRecord(tmp_path / "r.jsonl").add(before, after, record_module.BY_CLICK)
    assert entry.get("recorded before") == (KEPT_NAMES if less else None)
    assert all(label in KEPT_NAMES for label in ("Activity timeline", STORES["noted_windows"][0]))


def test_the_first_answer_is_written_down_with_live_off_and_only_a_no_may_go_unwritten():
    assert not only_narrows(Reading(), EXCEPT)  # so when it cannot be written, it is not applied
    assert only_narrows(Reading(), NONE) and only_narrows(EXCEPT, NONE)


def test_a_none_choice_says_so_in_the_record(tmp_path):
    entry = ConsentRecord(tmp_path / "r.jsonl").add(Reading(), Reading(mode="none"), record_module.BY_CLICK)
    assert entry["may read"] == "none for now" and entry["changed"] == [{"what": "mode changed", "to": "none for now"}]
