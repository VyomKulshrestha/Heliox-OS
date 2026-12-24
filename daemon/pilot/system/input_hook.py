"""User Manual Supervision — keyboard/mouse hook, the feature's privacy boundary.

Installs a global (OS-level) keyboard + mouse listener via `pynput` so
`UserSupervisionEngine` can watch the user's own independent activity for
risk-pattern matches and activity-rate signals. This module is where the
privacy contract lives, not just a design note elsewhere:

  - Raw keystrokes are buffered ONLY in-memory, in a small bounded deque,
    purely to be joined into a short-lived local string and pattern-matched
    by `pilot.security.risk_patterns.match_risk_pattern()`. That string is
    NEVER logged, returned, or persisted -- only the matched pattern's NAME
    (or None) ever leaves `snapshot()`.
  - Mouse clicks are counted, never located -- click coordinates are never
    read, buffered, or stored anywhere in this module.
  - `start()`/`stop()` install/remove the OS-level hook; this module never
    calls either on its own -- the caller owns that decision
    (server.py's `_keep_supervision_hook`: supervision and its hook are on,
    and the person's choice of apps lets Heliox read by itself).
  - `stop()` removes the hook and waits up to STOP_SECONDS for the listeners'
    threads to end; from its first line on, a callback that still arrives
    buffers nothing.

The hook on each system, as pynput installs it:

  - Windows: a low-level keyboard and a low-level mouse hook
    (SetWindowsHookEx), each on its listener's thread, which unhooks
    (UnhookWindowsHookEx) as its message loop ends.
  - macOS: listen-only event taps on the listener threads' run loops, which
    need the Input Monitoring or Accessibility permission. Stopping ends the
    run loop, and the tap with it.
  - Linux: X11's RECORD extension; stopping disables and frees the record
    context. Under Wayland it sees only X11 windows (XWayland).

See docs/SECURITY_DESIGN.md's "User Manual Supervision" section for the full privacy
contract and known scope limits (UAC/elevation blind spot, AV/EDR risk,
silent hook death, Windows-only verified).
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass

from pilot.security.risk_patterns import match_risk_pattern

logger = logging.getLogger("pilot.system.input_hook")

STOP_SECONDS = 1.0  # for both listeners' threads to end after stop


@dataclass
class InputActivitySnapshot:
    """A point-in-time read of activity since the last snapshot() call."""

    keystroke_rate_per_min: float
    click_rate_per_min: float
    matched_pattern: str | None
    hook_healthy: bool


class InputSupervisionHook:
    """Wraps pynput's keyboard/mouse listeners behind the privacy boundary
    described in this module's docstring. Safe to construct even when
    `pynput` isn't installed -- the import only happens inside start()."""

    def __init__(self, keystroke_buffer_max_chars: int = 256) -> None:
        self._lock = threading.Lock()
        self._char_buffer: deque[str] = deque(maxlen=keystroke_buffer_max_chars)
        self._keystroke_count = 0
        self._click_count = 0
        self._last_snapshot_time = time.monotonic()

        self._keyboard_listener: object | None = None
        self._mouse_listener: object | None = None
        self._import_failed = False
        self._removed = False  # stopped since it was last installed: a late callback is ignored

    def start(self) -> None:
        """Install the OS-level keyboard + mouse hook. No-op if already
        running. Only ever called when the user has opted into
        `keyboard_mouse_hook_enabled` -- see this module's docstring."""
        if self._keyboard_listener is not None or self._import_failed:
            return

        try:
            from pynput import keyboard, mouse
        except ImportError:
            logger.warning(
                "pynput not installed -- keyboard/mouse hook cannot start. "
                "Install with: pip install pilot-daemon[supervision]"
            )
            self._import_failed = True
            return

        with self._lock:
            self._last_snapshot_time = time.monotonic()
            self._removed = False

        self._keyboard_listener = keyboard.Listener(on_press=self._on_key_press)
        self._mouse_listener = mouse.Listener(on_click=self._on_click)
        self._keyboard_listener.start()
        self._mouse_listener.start()
        logger.info("User Manual Supervision keyboard/mouse hook installed")

    def stop(self) -> None:
        """Uninstall the hook and wait a moment for its threads to end, which is when the system has removed it. Safe
        to call even if never started, or already stopped."""
        with self._lock:
            self._removed = True
            self._char_buffer.clear()
            self._keystroke_count = 0
            self._click_count = 0
        listeners = [found for found in (self._keyboard_listener, self._mouse_listener) if found is not None]
        self._keyboard_listener = self._mouse_listener = None
        if not listeners:
            return
        for listener in listeners:
            listener.stop()
        until = time.monotonic() + STOP_SECONDS
        for listener in listeners:
            join = getattr(listener, "join", None)
            if callable(join):
                with contextlib.suppress(Exception):  # pynput's join raises what the thread died of
                    join(max(0.0, until - time.monotonic()))
        if any(getattr(listener, "is_alive", lambda: False)() for listener in listeners):
            logger.warning("The keyboard/mouse hook was told to stop and its thread has not ended yet")
        else:
            logger.info("User Manual Supervision keyboard/mouse hook removed")

    def _on_key_press(self, key: object) -> None:
        """OS hook callback -- must stay O(1) and fast, or Windows will
        silently remove the hook. Does exactly one thing: buffer a
        character, nothing else."""
        char = getattr(key, "char", None)
        if char is None:
            # Special keys (Key.space/Key.enter/...) -- keep just enough to
            # preserve word boundaries for pattern matching; anything else
            # (arrows, modifiers, function keys) is dropped.
            name = getattr(key, "name", "")
            if name in ("space", "enter", "tab"):
                char = " "
            else:
                return
        with self._lock:
            if self._removed:
                return
            self._char_buffer.append(char)
            self._keystroke_count += 1

    def _on_click(self, x: object, y: object, button: object, pressed: bool) -> None:
        """OS hook callback. Deliberately ignores x/y -- click coordinates
        are never read into this module at all."""
        if not pressed:
            return
        with self._lock:
            if self._removed:
                return
            self._click_count += 1

    def discard(self) -> None:
        """Throw away what was buffered since the last look, unread: nothing is matched and nothing is counted."""
        with self._lock:
            self._char_buffer.clear()
            self._keystroke_count = 0
            self._click_count = 0
            self._last_snapshot_time = time.monotonic()

    def snapshot(self) -> InputActivitySnapshot:
        """Blocking -- call via asyncio.to_thread. Computes rates, matches
        the buffered text against the risk-pattern table, then immediately
        discards the raw text regardless of match result."""
        with self._lock:
            now = time.monotonic()
            elapsed_s = max(now - self._last_snapshot_time, 1e-6)
            keystroke_rate = (self._keystroke_count / elapsed_s) * 60.0
            click_rate = (self._click_count / elapsed_s) * 60.0

            text = "".join(self._char_buffer)
            matched = match_risk_pattern(text)

            self._char_buffer.clear()
            self._keystroke_count = 0
            self._click_count = 0
            self._last_snapshot_time = now

        return InputActivitySnapshot(
            keystroke_rate_per_min=keystroke_rate,
            click_rate_per_min=click_rate,
            matched_pattern=matched,
            hook_healthy=self.is_running(),
        )

    def is_running(self) -> bool:
        """Best-effort liveness check. Windows silently removes a hook whose
        callback is too slow, with no in-process exception -- this can only
        detect that the listener thread itself died, not a silent OS-level
        unhook. See docs/SECURITY_DESIGN.md's Known scope limits."""
        if self._keyboard_listener is None or self._mouse_listener is None:
            return False
        keyboard_alive = getattr(self._keyboard_listener, "is_alive", lambda: False)()
        mouse_alive = getattr(self._mouse_listener, "is_alive", lambda: False)()
        return bool(keyboard_alive and mouse_alive)
