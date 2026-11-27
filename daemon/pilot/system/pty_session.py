"""Persistent PTY session management for the Terminal Agent.

Wraps ptyprocess to maintain a live bash shell across multiple commands,
preserving environment variables, working directory, and shell state.
"""

from __future__ import annotations

import logging
import os
import select
import sys
import threading
import time
from typing import ClassVar

from pilot.timeouts import bounded

logger = logging.getLogger("pilot.system.pty_session")

_SENTINEL = "PILOT_PTY_DONE"
_INIT_MARKER = "PILOT_INIT_READY"

# One compound command so only ONE line is echoed by the terminal before
# stty -echo takes effect.  Both the sentinel and the init marker are
# assembled at runtime from two shell variables so neither string appears
# as a contiguous literal in the echoed command line — preventing false-
# positive matches inside _read_until before the actual output arrives.
#
# Echoed line will contain:  _P1=PILOT_; _P2=PTY_DONE  and  _A=PILOT_IN; _B=IT_READY
# — neither "PILOT_PTY_DONE" nor "PILOT_INIT_READY" appears there.
_INIT_CMD = (
    "stty -echo; "
    '_P1=PILOT_; _P2=PTY_DONE; export PS1="${_P1}${_P2} "; '
    "export VIRTUAL_ENV_DISABLE_PROMPT=1; "
    '_A=PILOT_IN; _B=IT_READY; echo "${_A}${_B}"\n'
)


class PtySession:
    """A single persistent bash PTY session."""

    def __init__(self) -> None:
        import asyncio

        self._proc: object = None  # ptyprocess.PtyProcess
        self._lock = asyncio.Lock()
        self._alive = False
        self._interrupt_event = threading.Event()

    # ------------------------------------------------------------------
    # Blocking helpers — run in a thread via run_in_executor
    # ------------------------------------------------------------------

    def _read_until(self, marker: str, timeout: float) -> tuple[str, bool]:
        """Read PTY output until marker appears or timeout expires.

        Uses select() so reads never block longer than 0.1 s at a time,
        making the overall deadline reliable without busy-looping.

        Returns (accumulated_output, found_marker).
        """
        buf = b""
        marker_b = marker.encode()
        deadline = time.monotonic() + timeout
        fd = self._proc.fd  # type: ignore[attr-defined]

        while time.monotonic() < deadline:
            if self._interrupt_event.is_set():
                # Real mid-flight cancellation (see interrupt()) -- return
                # early exactly as if we'd timed out, so _run_command's
                # existing not-found branch sends Ctrl+C and recovers,
                # without any duplicated interrupt-sending logic here.
                self._interrupt_event.clear()
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            rlist, _, _ = select.select([fd], [], [], min(remaining, 0.1))
            if not rlist:
                continue
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                self._alive = False
                break
            if chunk:
                buf += chunk
                if marker_b in buf:
                    return buf.decode("utf-8", errors="replace"), True

        return buf.decode("utf-8", errors="replace"), False

    def _spawn(self) -> None:
        import ptyprocess  # type: ignore[import-untyped]

        from pilot.security.child_env import child_environment

        env = {
            **child_environment(),
            "TERM": "dumb",  # no ANSI escape sequences
            "BASH_ENV": "/dev/null",  # no ENV file
            "VIRTUAL_ENV_DISABLE_PROMPT": "1",  # venv must not prepend to PS1
        }

        self._proc = ptyprocess.PtyProcess.spawn(
            ["bash", "--norc", "--noprofile"],
            env=env,
        )
        self._alive = True

        self._proc.write(_INIT_CMD.encode())  # type: ignore[attr-defined]

        # _INIT_MARKER appears in the actual echo output but NOT in the echoed
        # command line (it's hidden behind $_M), so this won't match too early.
        raw, found = self._read_until(_INIT_MARKER, timeout=10)
        if not found:
            raise RuntimeError("PTY session init timed out")

        # Drain the sentinel prompt that follows PILOT_INIT_READY
        if _SENTINEL not in raw:
            self._read_until(_SENTINEL, timeout=5)

    def _run_command(self, command: str, timeout: float) -> str:
        self._proc.write((command + "\n").encode())  # type: ignore[attr-defined]
        raw, found = self._read_until(_SENTINEL, timeout=timeout)

        if not found:
            # Interrupt and attempt to recover the session
            try:
                self._proc.write(b"\x03\n")  # Ctrl+C
                self._read_until(_SENTINEL, timeout=3)
            except Exception:
                self._alive = False
            return f"ERROR: command timed out after {timeout:.0f}s"

        idx = raw.rfind(_SENTINEL)
        output = raw[:idx].rstrip() if idx != -1 else raw.rstrip()
        return output or "(no output)"

    # ------------------------------------------------------------------
    # Public async API
    # ------------------------------------------------------------------

    async def exec(self, command: str, timeout: int = 30) -> str:
        """Send a command to the shell and return its output."""
        import asyncio

        loop = asyncio.get_event_loop()

        async with self._lock:
            if not self._alive or self._proc is None or not self._proc.isalive():  # type: ignore[attr-defined]
                await loop.run_in_executor(None, self._spawn)

            def _run() -> str:
                return self._run_command(command, float(timeout))

            # run_in_executor timeout is generous — _run_command self-limits via select
            return await bounded(
                loop.run_in_executor(None, _run),
                timeout=timeout + 10,
            )

    def close(self) -> None:
        if self._proc is not None:
            try:
                self._proc.write(b"exit\n")  # type: ignore[attr-defined]
            except Exception:
                pass
            try:
                self._proc.terminate(force=True)  # type: ignore[attr-defined]
            except Exception:
                pass
            self._proc = None
            self._alive = False

    def is_alive(self) -> bool:
        return (
            self._alive and self._proc is not None and self._proc.isalive()  # type: ignore[attr-defined]
        )

    def interrupt(self) -> None:
        """Requests the current blocking read (see _read_until) to return
        early -- within ~100ms, not the full per-command timeout -- real
        mid-flight cancellation of an in-progress exec() call. Thread-safe
        (threading.Event); the actual read loop runs in a different thread
        via run_in_executor.

        If no command is currently running, this is a narrow no-op that
        gets consumed (cleared) by whichever _read_until call happens next
        -- callers should only invoke this while a command is genuinely
        known to be in flight."""
        self._interrupt_event.set()


def supported() -> bool:
    """PTY sessions need a POSIX terminal: macOS and Linux."""
    return sys.platform != "win32"


class PtySessionManager:
    """Registry of PTY sessions, each owned by the task and the source that opened it.

    A session is keyed by (task, source, name): a step reaches only sessions its own task and source opened. A step
    that names a session another task or source opened is refused (``PtySessionRefused``), so a background job can
    never write to or read from a session a person's request opened. A task's sessions close when the task ends
    (``close_task``), and any session unused for ``IDLE_SECONDS`` closes the next time a session is asked for."""

    IDLE_SECONDS: ClassVar[float] = 600.0
    DEFAULT: ClassVar[str] = "default"
    _sessions: ClassVar[dict[tuple[str, str, str], PtySession]] = {}
    _last_used: ClassVar[dict[tuple[str, str, str], float]] = {}

    @classmethod
    def get_session(
        cls,
        session_id: str = "default",
        *,
        task: str = "",
        source: str = "",
        now: float | None = None,
    ) -> PtySession:
        if not supported():
            raise RuntimeError("PTY sessions are not supported on Windows; use SHELL_COMMAND instead")
        name = (session_id or cls.DEFAULT).strip() or cls.DEFAULT
        moment = time.monotonic() if now is None else now
        cls.close_idle(moment)
        key = (task, source, name)
        if name != cls.DEFAULT and any(k[2] == name and k != key for k in cls._sessions):
            raise PtySessionRefused(
                f"The terminal session {name!r} belongs to another request, so this step may not use it."
            )
        if key not in cls._sessions or not cls._sessions[key].is_alive():
            logger.info("Creating new PTY session: %s", name)
            cls._sessions[key] = PtySession()
        cls._last_used[key] = moment
        return cls._sessions[key]

    @classmethod
    def close_task(cls, task: str) -> None:
        """Close every session the task ``task`` opened (its work is over)."""
        for key in [key for key in cls._sessions if key[0] == task]:
            cls._close(key)

    @classmethod
    def close_idle(cls, now: float) -> None:
        for key, used in list(cls._last_used.items()):
            if now - used >= cls.IDLE_SECONDS:
                cls._close(key)

    @classmethod
    def _close(cls, key: tuple[str, str, str]) -> None:
        session = cls._sessions.pop(key, None)
        cls._last_used.pop(key, None)
        if session:
            session.close()
            logger.info("Closed PTY session: %s", key[2])

    @classmethod
    def interrupt_session(cls, session_id: str) -> bool:
        """Requests real mid-flight cancellation of whatever command is
        currently running in the named sessions (see PtySession.interrupt).
        Returns False if no such session exists -- nothing to interrupt."""
        found = [session for key, session in cls._sessions.items() if key[2] == session_id]
        for session in found:
            session.interrupt()
        return bool(found)

    @classmethod
    def interrupt_all(cls) -> None:
        """Interrupts every currently-tracked session -- used by the
        interactive abort path, which is session-scoped/singular ("stop
        the current execution") rather than needing to correlate a
        specific PTY session_id with the specific in-flight action."""
        for session in cls._sessions.values():
            session.interrupt()

    @classmethod
    def close_session(cls, session_id: str) -> None:
        for key in [key for key in cls._sessions if key[2] == session_id]:
            cls._close(key)

    @classmethod
    def close_all(cls) -> None:
        for key in list(cls._sessions):
            cls._close(key)


class PtySessionRefused(PermissionError):
    """A step named a terminal session another task or source opened."""
