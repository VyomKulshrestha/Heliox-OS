"""Cross-platform detection and helpers.

Provides OS-aware constants and subprocess helpers used by all system modules.
"""

from __future__ import annotations

import asyncio
import logging
import platform
import sys
from collections.abc import Mapping
from enum import StrEnum

from pilot.timeouts import bounded

logger = logging.getLogger("pilot.system.platform")


class Platform(StrEnum):
    WINDOWS = "windows"
    LINUX = "linux"
    MACOS = "macos"
    UNKNOWN = "unknown"


def detect_platform() -> Platform:
    if sys.platform == "win32":
        return Platform.WINDOWS
    elif sys.platform == "darwin":
        return Platform.MACOS
    elif sys.platform.startswith("linux"):
        return Platform.LINUX
    return Platform.UNKNOWN


CURRENT_PLATFORM = detect_platform()


def get_platform_info() -> dict[str, str]:
    """Return detailed platform information."""
    return {
        "platform": CURRENT_PLATFORM.value,
        "system": platform.system(),
        "release": platform.release(),
        "version": platform.version(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "python_version": platform.python_version(),
        "hostname": platform.node(),
    }


async def run_command(
    args: list[str],
    *,
    root: bool = False,
    timeout: int = 30,
    cwd: str | None = None,
    input_data: bytes | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    """Run a subprocess command cross-platform. ``env`` replaces the environment when given; without it the
    process gets the person's ordinary environment and nothing Heliox holds (``pilot.security.child_env``).

    On Linux, root commands use pkexec.
    On Windows, elevated commands use runas conceptually (but we just run them).
    """
    if root and CURRENT_PLATFORM == Platform.LINUX:
        args = ["pkexec"] + args

    from pilot.system.system_guard import check_command

    check_command(args)  # under the test suite, a command that changes the computer is refused here
    if env is None:
        from pilot.security.child_env import child_environment

        env = child_environment()
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            stdin=asyncio.subprocess.PIPE if input_data else None,
            env=env,
        )
        stdout, stderr = await bounded(proc.communicate(input_data), timeout=timeout)
        return (
            proc.returncode or 0,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
        )
    except TimeoutError:
        if proc:
            proc.kill()
        return (-1, "", "Command timed out")
    except FileNotFoundError:
        return (-1, "", f"Command not found: {args[0]}")
    except asyncio.CancelledError:
        # If the coroutine awaiting this command is cancelled (e.g. TTS
        # barge-in interrupting a speak() call built on run_powershell()),
        # kill the subprocess rather than leaving it running in the
        # background after Python's own await appears to have stopped.
        if proc:
            proc.kill()
        raise
    except Exception as e:
        return (-1, "", f"Command error: {e}")


LAUNCH_SETTLE_SECONDS = 3.0


def _settle_launch(args: list[str], settle: float) -> tuple[int | None, str]:
    import subprocess
    import threading

    try:
        from pilot.security.child_env import child_environment

        proc = subprocess.Popen(
            args,
            env=child_environment(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=sys.platform != "win32",
        )
    except FileNotFoundError:
        return 127, f"Command not found: {args[0]}"
    except OSError as error:
        return 126, str(error)
    try:
        _out, err = proc.communicate(timeout=settle)
    except subprocess.TimeoutExpired:
        # Still running: it started, and some launchers stay until the program they started exits. Its output is
        # drained and its exit collected by a thread of its own, so it never blocks or lingers as a zombie.
        threading.Thread(target=proc.communicate, name="launcher-reaper", daemon=True).start()
        return None, ""
    return proc.returncode, (err or b"").decode("utf-8", errors="replace")


async def launch_and_settle(args: list[str], *, settle: float = LAUNCH_SETTLE_SECONDS) -> tuple[int | None, str]:
    """Start a launcher (xdg-open) and wait at most ``settle`` seconds: (its exit code, its error text) when it ended
    by then, (None, "") when it is still running. A launcher still running has started what it launches; on some
    Linux desktops xdg-open waits until the browser it started is closed, so waiting for it would hold the reply and
    then call a working launch a failure."""
    from pilot.system.system_guard import check_command

    check_command(args)
    return await asyncio.to_thread(_settle_launch, list(args), settle)


async def run_powershell(
    script: str,
    *,
    timeout: int = 30,
    cwd: str | None = None,
    values: Mapping[str, object] | None = None,
) -> tuple[int, str, str]:
    """Run a PowerShell script (Windows). ``script`` is constant code; anything that comes from a plan, the screen,
    a file name or a message goes in ``values`` and is read as ``$HelioxArgs['name']`` (``script_values``), never
    pasted into ``script``."""
    if not values:
        return await run_command(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=timeout, cwd=cwd
        )
    from pilot.system.script_values import powershell_values

    with powershell_values(script, values) as (args, env):
        return await run_command(args, timeout=timeout, cwd=cwd, env=env)


async def run_shell_script(
    script: str,
    *,
    interpreter: str | None = None,
    timeout: int = 60,
    cwd: str | None = None,
    elevated: bool = False,
) -> tuple[int, str, str]:
    """Run a multi-line script with the appropriate interpreter."""
    if interpreter is None:
        if CURRENT_PLATFORM == Platform.WINDOWS:
            interpreter = "powershell"
        else:
            interpreter = "bash"

    if interpreter in ("powershell", "pwsh"):
        args = [interpreter, "-NoProfile", "-NonInteractive", "-Command", script]
    elif interpreter in ("bash", "sh", "zsh"):
        args = [interpreter, "-c", script]
    elif interpreter == "python":
        args = [sys.executable, "-c", script]
    elif interpreter == "cmd":
        args = ["cmd", "/c", script]
    else:
        args = [interpreter, "-c", script]

    return await run_command(args, root=elevated, timeout=timeout, cwd=cwd)
