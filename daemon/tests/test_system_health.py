"""Health check answers: computed from one reading, never closing anything."""

from __future__ import annotations

import contextlib
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pilot.config import PilotConfig
from pilot.workflows.system_health import (
    SystemHealth,
    describe_cpu,
    describe_disks,
    describe_health,
    describe_memory,
    read_snapshot,
)

GB = 1024**3


def snapshot(cpu=12.0, memory_percent=50.0, free_gb=200.0, battery=None):
    return {
        "at": 0.0,
        "cpu": cpu,
        "memory": {"total": 16 * GB, "used": 16 * GB * memory_percent / 100, "percent": memory_percent},
        "disks": [
            {"drive": "C:\\", "total": 500 * GB, "free": free_gb * GB},
            {"drive": "/", "total": 100 * GB, "free": 60 * GB},
        ],
        "battery": battery,
        "apps": [
            {"app": "Chrome", "cpu": 40.0, "memory": 3 * GB, "processes": 13},
            {"app": "Code", "cpu": 2.0, "memory": 1.2 * GB, "processes": 2},
            {"app": "Teams", "cpu": 0.5, "memory": 0.8 * GB, "processes": 1},
        ],
    }


def test_healthy_computer():
    assert describe_health(snapshot()) == (
        "Nothing looks overloaded: the processor is at 12% and memory at 50%. "
        "The biggest apps are Chrome 3.0 GB across 13 processes, Code 1.2 GB, Teams 0.8 GB."
    )


def test_full_memory_and_busy_processor_name_the_culprit():
    text = describe_health(snapshot(cpu=92.0, memory_percent=91.0))
    assert text.startswith("Memory is nearly full (91%, 15 GB of 16 GB), which is the most likely reason")
    assert "the processor is busy at 92%, mostly Chrome (40%)" in text
    assert text.endswith('say "close Chrome" and I\'ll ask before closing it.')


def test_low_disk_and_battery_are_mentioned():
    text = describe_health(snapshot(free_gb=10.0, battery={"percent": 12.0, "plugged": False}))
    assert text.startswith("C: is almost full (10 GB free); the battery is at 12% and may be saving power.")


def test_memory_cpu_and_disk_answers():
    assert describe_memory(snapshot()) == (
        "Memory is 50% used (8.0 GB of 16 GB). Most of it: Chrome 3.0 GB across 13 processes, Code 1.2 GB, Teams 0.8 GB."
    )
    assert describe_cpu(snapshot(cpu=55.0)) == "The processor is at 55%. Busiest: Chrome 40%, Code 2%."
    quiet = snapshot(cpu=3.0)
    for app in quiet["apps"]:
        app["cpu"] = 0.2
    assert describe_cpu(quiet) == "The processor is at 3%, and no app is using much of it."
    assert describe_disks(snapshot(free_gb=20.0)) == (
        "C: has 20 GB free of 500 GB (4%); / has 60 GB free of 100 GB (60%). "
        "That is getting full; clearing Downloads or old installers would help."
    )


@pytest.mark.asyncio
async def test_questions_are_answered_and_others_left_alone():
    health = SystemHealth(read=snapshot)
    assert (await health.answer_async("Why is my computer so slow?")).startswith("Nothing looks overloaded")
    assert (await health.answer_async("what's slowing down my laptop")).startswith("Nothing looks overloaded")
    assert (await health.answer_async("What's using all my RAM?")).startswith("Memory is 50% used")
    assert (await health.answer_async("what's using my CPU")).startswith("The processor is at 12%")
    assert (await health.answer_async("how much disk space do I have left")).startswith("C: has 200 GB free")
    assert (await health.answer_async("is my drive full")).startswith("C: has")
    for text in ("why is the internet slow", "what's using port 8080", "open task manager", "close chrome"):
        assert await health.answer_async(text) is None, text


@pytest.mark.asyncio
async def test_read_failure_is_reported():
    def broken():
        raise OSError("access denied")

    assert await SystemHealth(read=broken).answer_async("why is my pc slow") == (
        "I couldn't read how this computer is doing: access denied"
    )


def test_a_reading_has_every_field_and_counts_every_core_together(monkeypatch):
    """From a made-up psutil: no test reads what runs on the computer it runs on."""

    class Gone(Exception):
        pass

    def process(pid, name, cpu):
        return SimpleNamespace(
            info={"pid": pid, "name": name}, cpu_percent=lambda _interval=None: cpu, oneshot=contextlib.nullcontext,
            memory_info=lambda: SimpleNamespace(rss=GB),
        )  # fmt: skip

    made_up = SimpleNamespace(
        NoSuchProcess=Gone, AccessDenied=Gone, cpu_count=lambda: 8,
        process_iter=lambda _wanted: [process(10, "render.exe", 400.0), process(11, "render.exe", 80.0)],
        cpu_percent=lambda interval: 61.0,
        disk_partitions=lambda all: [SimpleNamespace(opts="rw", fstype="ntfs", mountpoint="C:\\")],
        disk_usage=lambda _mount: SimpleNamespace(total=500 * GB, free=200 * GB),
        virtual_memory=lambda: SimpleNamespace(total=16 * GB, available=8 * GB, percent=50.0),
        sensors_battery=lambda: None,
    )  # fmt: skip
    monkeypatch.setitem(sys.modules, "psutil", made_up)
    reading = read_snapshot(sample_seconds=0.05)
    assert set(reading) == {"at", "cpu", "memory", "disks", "battery", "apps"}
    (render,) = reading["apps"]
    assert (render["cpu"], render["memory"], render["processes"]) == (60.0, 2 * GB, 2)
    assert (reading["cpu"], reading["memory"]["used"], reading["battery"]) == (61.0, 8 * GB, None)


@pytest.mark.asyncio
async def test_system_health_rpc():
    from pilot.server import PilotServer

    config = PilotConfig()
    config.save = MagicMock()
    server = PilotServer(config)
    server._broadcast_notification = AsyncMock()
    server._system_health = SystemHealth(read=snapshot)

    result = await server._handle_system_health({}, MagicMock())
    assert result["status"] == "ok" and result["cpu"] == 12.0
    assert result["summary"].startswith("Nothing looks overloaded")
    assert (await server._control_reply("how is my computer doing")).startswith("Nothing looks overloaded")


@pytest.mark.parametrize(
    "question",
    [
        "Which program is using the most processor time?",
        "Which program is using the most CPU?",
        "what app uses the most processor right now",
        "What's using the most of my CPU?",
        "tell me which process is taking up the most cpu time",
        "Most CPU?",
    ],
)
async def test_the_busiest_program_is_answered_from_a_reading_made_for_the_question(question):
    from pilot.conversation.layer import SPOKEN_WORD_CAP

    said = await SystemHealth(read=snapshot).answer_async(question)
    assert said == "Chrome is using the most processor time, 40% of the whole processor; then Code."
    assert len(said.split()) <= SPOKEN_WORD_CAP


async def test_the_busiest_and_the_biggest_with_little_to_tell():
    quiet = snapshot(cpu=3.0)
    for app in quiet["apps"]:
        app["cpu"] = 0.2
    busiest = await SystemHealth(read=lambda: quiet).answer_async("which program is using the most cpu")
    assert busiest == "No program is using much of the processor; it is at 3% in all."
    biggest = await SystemHealth(read=snapshot).answer_async("Which program is using the most memory?")
    assert biggest == "Chrome is using the most memory, 3.0 GB or 19% of it; then Code and Teams."


def test_a_busy_program_with_little_memory_is_in_the_reading():
    from pilot.workflows.system_health import _biggest_and_busiest

    apps = [{"app": f"a{n}", "cpu": 0.0, "memory": 100 - n, "processes": 1} for n in range(40)]
    apps.append({"app": "compiler", "cpu": 17.0, "memory": 1, "processes": 1})
    kept = _biggest_and_busiest(apps)
    assert [app["app"] for app in kept[:30]] == [f"a{n}" for n in range(30)] and kept[30:] == [apps[-1]]
