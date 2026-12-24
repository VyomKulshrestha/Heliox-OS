"""Process management — list, kill, and inspect running processes.

Cross-platform implementation using psutil when available,
with fallback to OS-specific commands.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal as signal_module
from dataclasses import dataclass
from typing import Any

from pilot.system.app_names import program_name
from pilot.system.platform_detect import CURRENT_PLATFORM, Platform, run_command, run_powershell

logger = logging.getLogger("pilot.system.processes")


PROCESS_LIST_LIMIT = 100
PROGRAMS_LISTED = 20  # with a list cut short: the biggest programs over every process, and the busiest few
BUSIEST_LISTED = 5

# The processes the last list asked for their processor time. psutil counts it from one reading to the next and answers
# 0.0 to the first, which measures nothing: a figure is given only for a process that was read before.
_read_before: dict[int, Any] = {}


@dataclass
class _Row:
    pid: int
    name: str
    cpu: float | None  # of the whole processor, every core together; None: not measured yet
    memory: float | None  # None: the system does not say
    status: str = ""

    def line(self) -> str:
        status = f"STATUS={self.status:<12}  " if self.status else ""
        return f"PID={self.pid:>6}{_figures(self.cpu, self.memory)}  {status}{self.name}"


def _figures(cpu: float | None, memory: float | None) -> str:
    return ("" if cpu is None else f"  CPU={cpu:>5.1f}%") + ("" if memory is None else f"  MEM={memory:>5.1f}%")


def _process_rows(psutil: Any, filter_name: str | None) -> list[_Row]:
    """Every process that matches, from one pass over them, the biggest in memory first."""
    # On Windows a status costs a snapshot of every process and thread for each process (about two thirds of the whole
    # list's time) and only tells a suspended one from the rest; it is read where it is one of the process's own facts.
    with_status = CURRENT_PLATFORM != Platform.WINDOWS
    wanted = ["pid", "name", "cpu_percent", "memory_percent", *(["status"] if with_status else [])]
    rows, read = [], {}
    cores = psutil.cpu_count() or 1  # psutil counts one busy core as 100%
    for proc in psutil.process_iter(wanted):
        try:
            info = proc.info
            pid, name = info["pid"], info["name"] or ""
            read[pid] = proc
            if filter_name and filter_name.lower() not in name.lower():
                continue
            cpu = (info["cpu_percent"] or 0.0) / cores if _read_before.get(pid) is proc else None
            rows.append(_Row(pid, name, cpu, info["memory_percent"], str(info.get("status") or "")))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    _read_before.clear()
    _read_before.update(read)
    return sorted(rows, key=lambda row: row.memory or 0.0, reverse=True)


def _program_lines(rows: list[_Row]) -> list[str]:
    """How many programs all of ``rows`` are, and the biggest and busiest of them with what their processes use
    together: a program of many small processes is one of the biggest though none of its processes is."""
    programs: dict[str, list[_Row]] = {}
    for row in rows:
        if name := program_name(row.name):
            programs.setdefault(name, []).append(row)

    def total(name: str, figure: str) -> float | None:
        known = [value for row in programs[name] if (value := getattr(row, figure)) is not None]
        return sum(known) if known else None

    biggest = sorted(programs, key=lambda name: total(name, "memory") or 0.0, reverse=True)[:PROGRAMS_LISTED]
    busiest = sorted(programs, key=lambda name: total(name, "cpu") or 0.0, reverse=True)[:BUSIEST_LISTED]
    return [f"RUNNING: {len(rows)} processes of {len(programs)} programs"] + [
        f"PROGRAM  PROCESSES={len(programs[name]):>4}{_figures(total(name, 'cpu'), total(name, 'memory'))}  {name}"
        for name in dict.fromkeys(biggest + busiest)
    ]


async def process_list(filter_name: str | None = None) -> str:
    """List running processes with PID, name, CPU% (of the whole processor), memory% (and, but for Windows, their status), the biggest in
    memory first. Of more than ``PROCESS_LIST_LIMIT`` the rest is left out, after lines that count every one."""
    try:
        import psutil

        # Off the event loop: some hundred processes are asked one by one.
        rows = await asyncio.to_thread(_process_rows, psutil, filter_name)
        if not rows:
            return "No matching processes found"
        from pilot.system.read_limits import with_cut

        lines = [row.line() for row in rows[:PROCESS_LIST_LIMIT]]
        if len(rows) > PROCESS_LIST_LIMIT:
            lines = _program_lines(rows) + lines
        return with_cut("\n".join(lines), min(len(rows), PROCESS_LIST_LIMIT), len(rows), "processes")
    except ImportError:
        pass

    # Fallback to OS commands
    if CURRENT_PLATFORM == Platform.WINDOWS:
        code, out, err = await run_powershell(
            "Get-Process | Select-Object Id, ProcessName, CPU, WorkingSet64 "
            "| Format-Table -AutoSize | Out-String -Width 200"
        )
    elif CURRENT_PLATFORM == Platform.MACOS:
        code, out, err = await run_command(["ps", "aux"])
    else:
        code, out, err = await run_command(["ps", "aux", "--sort=-%mem"])

    if code != 0:
        raise RuntimeError(f"Process list failed: {err.strip()}")

    from pilot.system.read_limits import with_cut

    lines = out.strip().split("\n")
    header = lines[0] if lines else ""
    rows = [l for l in lines[1:] if filter_name.lower() in l.lower()] if filter_name else lines[1:]
    shown = rows[:PROCESS_LIST_LIMIT]
    return with_cut(header + "\n" + "\n".join(shown), len(shown), len(rows), "processes")


async def process_kill(pid: int | None = None, name: str | None = None, sig: str = "SIGTERM") -> str:
    """Kill a process by PID or by name."""
    if pid is not None:
        return await _kill_by_pid(pid, sig)
    elif name is not None:
        return await _kill_by_name(name, sig)
    else:
        raise ValueError("Either pid or name must be provided")


async def process_exists(pid: int | None = None, name: str | None = None) -> bool:
    """Observe whether the exact process target still exists."""
    if pid is None and not name:
        raise ValueError("Either pid or name must be provided")

    try:
        import psutil

        if pid is not None:
            try:
                process = psutil.Process(pid)
                return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
            except psutil.NoSuchProcess:
                return False

        expected = str(name).casefold()
        for process in psutil.process_iter(["name"]):
            try:
                if str(process.info.get("name") or "").casefold() == expected:
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return False
    except ImportError:
        pass

    if CURRENT_PLATFORM == Platform.WINDOWS:
        if pid is not None:
            code, out, err = await run_powershell(
                f"if (Get-Process -Id {int(pid)} -ErrorAction SilentlyContinue) {{ 'present' }}"
            )
        else:
            code, out, err = await run_powershell(
                "if (Get-Process -Name $HelioxArgs['name'] -ErrorAction SilentlyContinue) { 'present' }",
                values={"name": str(name)},
            )
        if code != 0:
            raise RuntimeError(f"Process observation failed: {err.strip()}")
        return out.strip() == "present"

    args = ["kill", "-0", str(pid)] if pid is not None else ["pgrep", "-x", str(name)]
    code, out, err = await run_command(args)
    if code not in {0, 1}:
        raise RuntimeError(f"Process observation failed: {err.strip()}")
    return code == 0


async def _kill_by_pid(pid: int, sig: str) -> str:
    try:
        import psutil

        proc = psutil.Process(pid)
        proc_name = proc.name()
        if sig == "SIGKILL" or sig == "9":
            proc.kill()
        else:
            proc.terminate()
        return f"Sent {sig} to process {proc_name} (PID {pid})"
    except ImportError:
        pass

    if CURRENT_PLATFORM == Platform.WINDOWS:
        code, out, err = await run_command(["taskkill", "/PID", str(pid), "/F"])
    else:
        sig_num = getattr(signal_module, sig, signal_module.SIGTERM)
        os.kill(pid, sig_num)
        return f"Sent {sig} to PID {pid}"

    if code != 0:
        raise RuntimeError(f"Kill failed: {err.strip()}")
    return f"Killed PID {pid}"


async def _kill_by_name(name: str, sig: str) -> str:
    if CURRENT_PLATFORM == Platform.WINDOWS:
        code, out, err = await run_command(["taskkill", "/IM", name, "/F"])
    else:
        code, out, err = await run_command(["pkill", f"-{sig}", name])

    if code != 0:
        raise RuntimeError(f"Kill by name failed: {err.strip()}")
    return f"Killed processes matching '{name}'"


async def process_info(pid: int) -> str:
    """Get detailed info about a process."""
    try:
        import psutil

        proc = psutil.Process(pid)
        info = proc.as_dict(
            attrs=[
                "pid",
                "name",
                "exe",
                "cmdline",
                "status",
                "cpu_percent",
                "memory_percent",
                "memory_info",
                "create_time",
                "num_threads",
                "username",
            ]
        )
        lines = [f"Process info for PID {pid}:"]
        for k, v in info.items():
            lines.append(f"  {k}: {v}")
        return "\n".join(lines)
    except ImportError:
        pass

    if CURRENT_PLATFORM == Platform.WINDOWS:
        code, out, err = await run_powershell(f"Get-Process -Id {pid} | Format-List *")
    else:
        code, out, err = await run_command(
            ["ps", "-p", str(pid), "-o", "pid,user,%cpu,%mem,vsz,rss,tty,stat,start,time,command"]
        )

    if code != 0:
        raise RuntimeError(f"Process info failed: {err.strip()}")
    return out.strip()
