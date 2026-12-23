"""Process management — list, kill, and inspect running processes.

Cross-platform implementation using psutil when available,
with fallback to OS-specific commands.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal as signal_module
from typing import Any

from pilot.system.platform_detect import CURRENT_PLATFORM, Platform, run_command, run_powershell

logger = logging.getLogger("pilot.system.processes")


PROCESS_LIST_LIMIT = 100


def _process_lines(psutil: Any, filter_name: str | None) -> list[str]:
    """One line per process, from one pass over them."""
    # On Windows a status costs a snapshot of every process and thread for each process (about two thirds of the whole
    # list's time) and only tells a suspended one from the rest; it is read where it is one of the process's own facts.
    with_status = CURRENT_PLATFORM != Platform.WINDOWS
    wanted = ["pid", "name", "cpu_percent", "memory_percent", *(["status"] if with_status else [])]
    lines = []
    for proc in psutil.process_iter(wanted):
        try:
            info = proc.info
            if filter_name and filter_name.lower() not in info["name"].lower():
                continue
            status = f"STATUS={info['status']:<12}  " if with_status else ""
            lines.append(
                f"PID={info['pid']:>6}  CPU={info['cpu_percent']:>5.1f}%  "
                f"MEM={info['memory_percent']:>5.1f}%  {status}{info['name']}"
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return lines


async def process_list(filter_name: str | None = None) -> str:
    """List running processes with PID, name, CPU%, memory% (and, but for Windows, their status)."""
    try:
        import psutil

        # Off the event loop: some hundred processes are asked one by one.
        procs = await asyncio.to_thread(_process_lines, psutil, filter_name)
        if not procs:
            return "No matching processes found"
        from pilot.system.read_limits import with_cut

        return with_cut(
            "\n".join(procs[:PROCESS_LIST_LIMIT]), min(len(procs), PROCESS_LIST_LIMIT), len(procs), "processes"
        )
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
