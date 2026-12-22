"""The logs at their real size limits, not the small ones test_log_bounds.py uses: pilot.log rolls at 10 MB and keeps
three old files (40 MB in all), the Gnomon worker's log at 5 MB with one old file (10 MB), and a rollover is renames
and one new file, never a copy, so the line being logged never waits on 40 MB moving. On Windows, a pilot.log another
process holds open cannot be renamed: logging goes on, into the same file."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import time

import pytest

from pilot import server as server_module
from pilot.intelligence.gnomon_worker import WORKER_LOG_MAX_BYTES, rotate_worker_log

LINE = "x" * 200  # about the length of a long daemon log line


def _logger(handler: logging.Handler, name: str) -> logging.Logger:
    log = logging.getLogger(name)
    log.propagate = False
    log.setLevel(logging.INFO)
    log.addHandler(handler)
    return log


def test_the_daemon_log_at_its_real_size_holds_40_mb_and_a_rollover_is_renames_and_a_new_file(tmp_path, monkeypatch):
    limit, backups = server_module.LOG_MAX_BYTES, server_module.LOG_BACKUPS
    assert (limit, backups) == (10 * 1024 * 1024, 3)  # what RELIABILITY.md states
    handler = server_module._bounded_log_handler(tmp_path / "pilot.log")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(name)s] %(levelname)s: %(message)s"))

    # Every file-system call a rollover makes is counted, so the test proves what a line waits on during one (renames,
    # removals of the oldest file, one new file) without timing a shared runner's disk.
    rollovers: list[dict[str, list]] = []  # one entry per rollover, filled while it runs
    in_rollover = False
    opens_outside_rollover = 0

    def counted(kind: str, real):
        def call(*args, **kwargs):
            if in_rollover:
                rollovers[-1][kind].append(args)
            return real(*args, **kwargs)

        return call

    for kind, owner, name in (
        ("renames", os, "rename"),
        ("renames", os, "replace"),
        ("removes", os, "remove"),
        ("removes", os, "unlink"),
        ("copies", shutil, "copyfile"),
        ("copies", shutil, "copyfileobj"),
        ("copies", shutil, "copy"),
        ("copies", shutil, "copy2"),
    ):
        monkeypatch.setattr(owner, name, counted(kind, getattr(owner, name)))

    real_open, real_rollover = handler._open, handler.doRollover

    def open_new_file():
        nonlocal opens_outside_rollover
        if in_rollover:
            rollovers[-1]["opens"].append(())
        else:
            opens_outside_rollover += 1
        return real_open()

    def rollover():
        nonlocal in_rollover
        rollovers.append({"renames": [], "removes": [], "copies": [], "opens": []})
        in_rollover = True
        try:
            real_rollover()
        finally:
            in_rollover = False

    handler._open = open_new_file
    handler.doRollover = rollover
    log = _logger(handler, "test.log_bounds_real")
    written = 0
    try:
        while written < limit * (backups + 1.5):  # past the whole bound: the oldest file must go
            log.info("line %08d %s", written, LINE)
            written += len(LINE) + 60
    finally:
        log.removeHandler(handler)
        handler.close()
    files = sorted(tmp_path.iterdir())
    assert [path.name for path in files] == ["pilot.log", "pilot.log.1", "pilot.log.2", "pilot.log.3"]
    assert all(path.stat().st_size <= limit for path in files)
    assert sum(path.stat().st_size for path in files) <= limit * (backups + 1)

    assert len(rollovers) == 4  # 45 MB of lines in 10 MB files
    for number, made in enumerate(rollovers, start=1):
        assert made["copies"] == []  # no line ever waits on copying a file
        assert len(made["opens"]) == 1  # one new, empty pilot.log
        assert 1 <= len(made["renames"]) <= backups  # pilot.log.2 to .3, .1 to .2, pilot.log to .1
        assert len(made["removes"]) == max(number - backups, 0)  # only the oldest file, once all three exist
        source, dest = (str(part) for part in made["renames"][-1][:2])
        assert (source, dest) == (handler.baseFilename, handler.baseFilename + ".1")
    assert opens_outside_rollover == 0  # the file is opened once at the start, never again per line


def test_the_worker_log_at_its_real_size_keeps_one_old_file(tmp_path):
    log = tmp_path / "gnomon_worker.log"
    log.write_bytes(b"x" * (WORKER_LOG_MAX_BYTES + 1))
    rotate_worker_log(log)
    assert not log.exists() and (tmp_path / "gnomon_worker.log.1").stat().st_size == WORKER_LOG_MAX_BYTES + 1
    log.write_bytes(b"y" * WORKER_LOG_MAX_BYTES)  # at the limit, not past it: kept
    rotate_worker_log(log)
    assert log.stat().st_size == WORKER_LOG_MAX_BYTES
    log.write_bytes(b"z" * (WORKER_LOG_MAX_BYTES + 1))
    rotate_worker_log(log)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["gnomon_worker.log.1"]  # never a growing pile


@pytest.mark.skipif(sys.platform != "win32", reason="Windows refuses to rename a file another process holds open")
def test_on_windows_a_log_another_process_holds_open_keeps_being_written(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(server_module, "LOG_MAX_BYTES", 100_000)
    path = tmp_path / "pilot.log"
    path.write_text("", encoding="utf-8")
    holder = subprocess.Popen(
        [sys.executable, "-c", f"import time; handle = open({str(path)!r}, 'rb'); time.sleep(60)"],
    )
    try:
        time.sleep(1.0)  # the other process has it open
        handler = server_module._bounded_log_handler(path)
        log = _logger(handler, "test.log_bounds_held")
        try:
            for index in range(2000):
                log.info("line %05d %s", index, LINE)
        finally:
            log.removeHandler(handler)
            handler.close()
    finally:
        holder.kill()
        holder.wait(timeout=10)
    text = path.read_text(encoding="utf-8")
    assert all(f"line {index:05d}" in text for index in range(2000))  # no line lost, all in the same file
    assert path.stat().st_size > 100_000  # past the limit: the rollover could not happen while it was held
    assert capsys.readouterr().err.count("could not start a new log file") == 1  # said once, not per line

    # Once nobody holds it, the next try rolls over as usual.
    handler = server_module._bounded_log_handler(path)
    log = _logger(handler, "test.log_bounds_released")
    try:
        for index in range(100):
            log.info("after %05d %s", index, LINE)
    finally:
        log.removeHandler(handler)
        handler.close()
    assert (tmp_path / "pilot.log.1").exists()
