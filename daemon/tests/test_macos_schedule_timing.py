"""schedule_create on macOS with a crontab timing an earlier version stored: launchd timing keys, or a refusal.

Runs on every system: the platform, the plist path and the command runner are fakes, so nothing is
written to a real LaunchAgents folder and launchctl never runs.
"""

import plistlib
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from pilot.system import scheduler
from pilot.system.platform_detect import Platform


async def _launchctl(args, **_kwargs):
    return (113, "", "Could not find service") if args[1] == "list" else (0, "", "")


@pytest.fixture
def macos(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    target = tmp_path / "com.pilot.controlled-task.plist"
    run = AsyncMock(side_effect=_launchctl)
    monkeypatch.setattr(scheduler, "CURRENT_PLATFORM", Platform.MACOS)
    monkeypatch.setattr(scheduler.os.path, "expanduser", lambda path: str(target))
    monkeypatch.setattr(scheduler, "run_command", run)
    return target, run


@pytest.mark.parametrize(
    ("schedule", "timing"),
    [
        ("*/15 * * * *", {"StartInterval": 900}),
        ("*/1 * * * *", {"StartInterval": 60}),
        ("0 * * * *", {"StartInterval": 3600}),
        ("0 9 * * *", {"StartCalendarInterval": {"Minute": 0, "Hour": 9}}),
        ("5 18 * * 1", {"StartCalendarInterval": {"Minute": 5, "Hour": 18, "Weekday": 1}}),
        ("5 18 * * 0", {"StartCalendarInterval": {"Minute": 5, "Hour": 18, "Weekday": 0}}),
        ("5 18 * * 7", {"StartCalendarInterval": {"Minute": 5, "Hour": 18, "Weekday": 0}}),
        ("0 6 15 * *", {"StartCalendarInterval": {"Minute": 0, "Hour": 6, "Day": 15}}),
    ],
)
async def test_cron_forms_become_launchd_timing(macos, schedule: str, timing: dict) -> None:
    target, run = macos

    await scheduler.schedule_create("controlled-task", "echo hi", schedule)

    written = plistlib.loads(target.read_bytes())
    assert {key: value for key, value in written.items() if key.startswith("Start")} == timing
    assert written["ProgramArguments"] == ["echo", "hi"]
    assert [call.args[0] for call in run.await_args_list] == [
        ["launchctl", "list", "com.pilot.controlled-task"],  # the name is free
        ["launchctl", "load", str(target)],
    ]


@pytest.mark.parametrize(
    "schedule",
    [
        "",
        "@reboot",
        "30 * * * *",
        "*/45 * * * *",
        "0 9 * *",
        "0 9 * 1 *",
        "0 9 1 * 1",
        "0 9-17 * * *",
        "0,30 9 * * *",
        "*/0 * * * *",
        "*/90 * * * *",
        "*/5 9 * * *",
        "60 9 * * *",
        "0 24 * * *",
        "0 9 * * 8",
        "0 9 32 * *",
        "0 * 1 * *",
        "DAILY",
        "ONCE /SD 01/02/2027 /ST 09:00",
    ],
)
async def test_other_schedules_are_refused_and_nothing_is_written(macos, schedule: str) -> None:
    target, run = macos

    with pytest.raises(ValueError, match=r"^I can't schedule .* on this Mac\. I can do once at a date and time, every"):
        await scheduler.schedule_create("controlled-task", "echo hi", schedule)

    assert not target.exists()
    run.assert_not_awaited()
