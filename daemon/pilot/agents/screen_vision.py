"""Screen Vision Agent — a paced computer-vision loop for screen awareness.

Once the person has chosen which apps Heliox may read (AppAccess), takes
periodic screenshots, detects the active application, and maintains a
context buffer so the planner knows what the user is currently looking at.
Before that, and after "None for now", the loop looks at nothing.  When the user says "summarize this" or
"close that", the agent already knows the target.

Architecture:
  1. CaptureLoop:   Takes a screenshot every N seconds (default: 3) while the person is active, less often once
                    nothing changes, and none while the screen is locked or off (pilot.system.screen_pace)
  2. AppDetector:    Identifies the active window/app via OS APIs
  3. DiffEngine:     Compares consecutive screenshots to detect changes
  4. ContextBuffer:  Maintains a rolling buffer of recent screen states
  5. Description:    Optional active-window metadata summary (not image understanding)

Platform support:
  - Windows: win32gui + PIL (mss for screenshot)
  - macOS:   Quartz + screencapture
  - Linux:   xdotool + scrot / gnome-screenshot
"""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import logging
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pilot.config import SCREENSHOTS_DIR
from pilot.live.focused_text_policy import AppAccess, identified, is_heliox_name
from pilot.system import screen_guard, window_picture
from pilot.timeouts import bounded

if TYPE_CHECKING:
    from pilot.models.router import ModelRouter
    from pilot.system.screen_pace import LoopPace, ScreenPace

logger = logging.getLogger("pilot.agents.screen_vision")

MIN_CAPTURE_INTERVAL_SECONDS = 0.5
MAX_CAPTURE_INTERVAL_SECONDS = 60.0
ACTIVE_TASK_OCR_TIMEOUT_SECONDS = 12.0
ACTIVE_TASK_OCR_MAX_CHARS = 1600
REQUEST_LOOK_TIMEOUT_SECONDS = 1.0


# A request that means what is in front without naming it: "close this window", "what is this page", "summarise this".
_THING = (
    r"(?:window|page|tab|app|application|program|document|doc|file|screen|site|website|article|email|message|video|"
    r"folder|photo|picture|image|error|dialog|form)"
)
_POINTS_AT_FRONT = re.compile(
    rf"\b(?:this|that|the (?:current|active|open|front)|my (?:current|active)|current|active) {_THING}\b"
    r"|\b(?:in front(?: of me)?|on (?:my|the) screen|(?:i m|am i) (?:looking at|reading|viewing|watching))\b"
    r"|\b(?:what|which) (?:app|application|program|window|page|tab) (?:am i (?:in|on|using)\b|(?:is|s) (?:this|that)$)"
    r"|^(?:please )?(?:close|minimi[sz]e|maximi[sz]e|summari[sz]e|explain|translate|read|describe|save|print) "
    r"(?:this|that|it)$"
    r"|^what (?:is|s) (?:this|that)$"
)


# "What app am I in?": answered in code from one look, with the app's name.
_WHICH_APP = re.compile(
    r"^(?:(?:hey|ok|okay|heliox|please|so|and|now|can you|could you|do you know|tell me|say) )*"
    r"(?:(?:what|which) (?:app|application|program) "
    r"(?:am i (?:in|on|using|working in|looking at)|i m (?:in|on|using|working in|looking at)|(?:is|s) (?:this|that)|"
    r"(?:is|s) (?:in front(?: of me)?|in focus|focused|active)|do i have in front(?: of me)?)"
    r"|what (?:is|s) (?:this|the (?:current|active|front)) (?:app|application|program))"
    r"(?: (?:right now|now|at the moment|currently|please))*$"
)
NOT_LOOKED = "I couldn't look at which app is in front, so I can't tell you."


def _plain(words: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", str(words).casefold()).split())


def front_line(app: str, title: str) -> str:
    """The line about the window in front that a planner's model reads; "" when it could not be told. Pure."""
    if not app:
        return ""
    return f'Currently viewing: {app} — "{title}"' if title else f"Currently viewing: {app}"


def asks_which_app(words: str) -> bool:
    """Whether the whole request asks for the name of the app in front. Pure."""
    return bool(_WHICH_APP.match(_plain(words)))


def points_at_front(words: str) -> bool:
    """Whether a request means the window in front without saying which one it is. Pure."""
    return bool(_POINTS_AT_FRONT.search(_plain(words)))


def _world_embedding_from_frame(frame: Any) -> list[float]:
    """Pool the actual 64x64 grayscale capture into a bounded visual feature."""
    import numpy as np

    array = np.asarray(frame, dtype=np.float32)
    if array.shape != (64, 64) or not np.all(np.isfinite(array)):
        return []
    pooled = array.reshape(16, 4, 16, 4).mean(axis=(1, 3)) / 255.0
    return np.clip(pooled, 0.0, 1.0).reshape(-1).tolist()


@dataclass
class ScreenState:
    """Snapshot of the current screen state."""

    timestamp: str = ""
    active_app: str = ""
    active_window_title: str = ""
    screen_hash: str = ""
    changed_from_last: bool = False
    description: str = ""
    screenshot_path: str = ""
    brain_load: float = 0.0
    neural_saliency: list[float] = field(default_factory=list)
    # In-memory only. A 16x16 frame can still reveal screen content, so it is
    # never included in to_dict(), logs, planner context, or persisted state.
    world_embedding: list[float] = field(default_factory=list, repr=False)
    screen_bounds: tuple[int, int, int, int] | None = field(default=None, repr=False)
    # A look a task took at a window Heliox may not read by itself: it belongs to that task and is kept nowhere.
    asked_only: bool = field(default=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "active_app": self.active_app,
            "active_window_title": self.active_window_title,
            "changed": self.changed_from_last,
            "description": self.description,
            "brain_load": self.brain_load,
            "neural_saliency": self.neural_saliency,
        }


@dataclass
class ScreenContext:
    """Rolling buffer of recent screen states."""

    states: list[ScreenState] = field(default_factory=list)
    max_size: int = 30

    def add(self, state: ScreenState) -> None:
        self.states.append(state)
        if len(self.states) > self.max_size:
            self.states = list(self.states)[len(self.states) - self.max_size :]

    def current(self) -> ScreenState | None:
        return self.states[-1] if self.states else None

    def summary(self) -> str:
        """Generate a human-readable summary of recent screen context."""
        if not self.states:
            return "No screen context available."

        current = self.states[-1]
        viewing = f'{current.active_app} — "{current.active_window_title}"' if current.active_app else "not known"
        lines = [f"Currently viewing: {viewing}"]
        if current.description:
            lines.append(f"Content: {current.description}")

        # Recent app history (last 5 unique apps)
        recent_apps: list[str] = []
        for s in reversed(self.states):
            if s.active_app and s.active_app not in recent_apps:
                recent_apps.append(s.active_app)
            if len(recent_apps) >= 5:
                break
        if len(recent_apps) > 1:
            lines.append(f"Recent apps: {', '.join(recent_apps)}")

        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        current = self.current()
        return {
            "current": current.to_dict() if current else None,
            "buffer_size": len(self.states),
            "recent_apps": self._recent_apps(),
        }

    def _recent_apps(self) -> list[str]:
        seen: list[str] = []
        for s in reversed(self.states):
            if s.active_app and s.active_app not in seen:
                seen.append(s.active_app)
            if len(seen) >= 10:
                break
        return seen


DISPLAY_OFF_TIMEOUT_DEFAULT = 10.0
MAX_CONSECUTIVE_TIMEOUTS_DEFAULT = 3
AUTO_RESUME_AFTER_SECONDS_DEFAULT = 30.0
PAUSED_POLL_INTERVAL = 30.0


class ScreenVisionAgent:
    """Monitors the screen and maintains awareness of what the user sees."""

    def __init__(
        self,
        model_router: ModelRouter | None = None,
        *,
        capture_timeout_seconds: float = DISPLAY_OFF_TIMEOUT_DEFAULT,
        max_consecutive_timeouts: int = MAX_CONSECUTIVE_TIMEOUTS_DEFAULT,
        auto_resume_after_seconds: float = AUTO_RESUME_AFTER_SECONDS_DEFAULT,
        pace: ScreenPace | None = None,
    ) -> None:
        self._model = model_router
        self._context = ScreenContext()
        self._task: asyncio.Task[None] | None = None
        self._capture_lock = asyncio.Lock()
        self._running = False
        self._interval_seconds: float = 3.0
        self._state_observer: Any = None
        # Which windows the loop must not look at, and which a step the person asked for must not either: the person's
        # choice of apps, or without one the fixed rules (focused_text_policy.AppAccess).
        self._refuses: Any = pace.refuses if pace is not None else AppAccess().refuses
        self._never: Any = pace.never if pace is not None else AppAccess().never
        self._may_look: Any = pace.may_look if pace is not None else (lambda: True)
        # When the loop looks (pilot.system.screen_pace). None: every interval, whatever happens on the screen.
        self._pace: LoopPace | None = pace.loop() if pace is not None else None
        self._last_window: tuple[str, str] | None = None
        self._told_stopped = False
        self._told_blind = False
        self._last_hash: str = ""
        self._screenshot_dir = SCREENSHOTS_DIR
        self._enable_llm_describe = False
        # Timeout / display-off handling
        self._capture_timeout = capture_timeout_seconds
        self._max_consecutive_timeouts = max_consecutive_timeouts
        self._auto_resume_after = auto_resume_after_seconds
        self._consecutive_timeouts: int = 0
        self._paused: bool = False
        self._last_active_timestamp: float = 0.0
        # Delta-Frame Throttler State
        self._visual_delta_threshold: float = 100.0  # Raised to ignore minor UI noise
        self._last_frame_array = None
        self._current_world_embedding: list[float] = []
        self._current_screen_bounds: tuple[int, int, int, int] | None = None

    def set_state_observer(self, observer: Any) -> None:
        """Hand each observed (app, window title) to ``observer``, e.g. the activity timeline."""
        self._state_observer = observer

    def set_interval(self, interval_seconds: float) -> None:
        """Update the capture cadence while keeping it inside safe bounds."""
        self._interval_seconds = max(
            MIN_CAPTURE_INTERVAL_SECONDS,
            min(float(interval_seconds), MAX_CAPTURE_INTERVAL_SECONDS),
        )

    async def start(self, interval_seconds: float = 3.0, enable_describe: bool = False) -> None:
        """Start the screen monitoring loop."""
        self.set_interval(interval_seconds)
        self._enable_llm_describe = enable_describe
        if self._task and not self._task.done():
            await self.stop()
        self._running = True
        self._consecutive_timeouts = 0
        self._paused = False
        self._last_active_timestamp = time.time()
        if self._pace is not None:
            self._pace.reset()
        self._screenshot_dir.mkdir(parents=True, exist_ok=True)
        self._task = asyncio.create_task(self._capture_loop())
        logger.info("Screen vision started (every %.1fs, describe=%s)", self._interval_seconds, enable_describe)

    def remove_leftover_picture(self) -> None:
        """Earlier versions left their last picture of the screen in the screenshots folder when ``mss`` was missing."""
        try:
            (self._screenshot_dir / "_latest.png").unlink(missing_ok=True)
        except OSError:
            logger.warning("An old picture of the screen could not be removed", exc_info=True)

    async def stop(self) -> None:
        """Stop the monitoring loop."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("Screen vision stopped")

    @property
    def is_running(self) -> bool:
        """Whether periodic screen monitoring is enabled."""
        return self._running

    def is_paused(self) -> bool:
        """Whether the agent is not looking: capture timed out repeatedly, or the screen is locked or off."""
        return self._paused or bool(self._not_looking())

    def pause(self) -> None:
        """Gracefully pause the capture loop."""
        if not self._paused:
            self._paused = True
            logger.info("Screen vision paused by request")

    def resume(self) -> None:
        """Resume the capture loop after a pause."""
        self._consecutive_timeouts = 0
        self._last_active_timestamp = time.time()
        if self._paused:
            self._paused = False
            logger.info("Screen vision resumed")

    def _not_looking(self) -> str:
        """Why the loop takes no pictures now ("locked", "display_off"), or ""."""
        return self._pace.stopped if self._pace is not None else ""

    async def _tell_nothing_in_front(self) -> None:
        """The observer hears that no window is seen, so what it was timing ends."""
        if self._state_observer is not None:
            try:
                await asyncio.to_thread(self._state_observer, "", "")
            except Exception:
                logger.debug("Screen state observer failed", exc_info=True)

    def _forget(self) -> None:
        """What was seen while Heliox might look goes when it may not: the names, the titles and the last picture."""
        self._context.states = []
        self._last_window = None
        self._last_hash, self._last_frame_array = "", None
        self._current_world_embedding, self._current_screen_bounds = [], None

    async def _until_due(self, pace: LoopPace) -> None:
        while True:
            if not self._may_look():
                # No choice of apps yet, or "None for now": nothing is asked of the system, not even which window is
                # in front. The setting is read again every few seconds, so a choice applies at once.
                if not self._told_blind:
                    self._told_blind = True
                    self._forget()
                    await self._tell_nothing_in_front()
                await asyncio.sleep(max(self._interval_seconds, MIN_CAPTURE_INTERVAL_SECONDS))
                continue
            self._told_blind = False
            # Paused after timeouts: the poll keeps its own interval and does not grow.
            base = max(self._interval_seconds, PAUSED_POLL_INTERVAL) if self._paused else self._interval_seconds
            most = base if self._paused else None
            if await pace.due(base, most):
                self._told_stopped = False
                return
            if pace.stopped and not self._told_stopped:
                self._told_stopped = True
                await self._tell_nothing_in_front()
            await asyncio.sleep(pace.nap(base, most))

    def _changed_since_last_look(self, state: ScreenState) -> bool:
        window = (state.active_app, state.active_window_title)
        before, self._last_window = self._last_window, window
        return state.changed_from_last or window != before

    async def _capture_loop(self) -> None:
        """Main capture loop with timeout and display-off handling."""
        while self._running:
            changed = False
            if self._pace is not None:
                await self._until_due(self._pace)
            try:
                state = await bounded(
                    self._capture_state(self._refuses),
                    timeout=self._capture_timeout,
                )
                self._context.add(state)
                changed = self._changed_since_last_look(state)
                if self._state_observer is not None:
                    try:
                        await asyncio.to_thread(self._state_observer, state.active_app, state.active_window_title)
                    except Exception:
                        logger.debug("Screen state observer failed", exc_info=True)
                self._consecutive_timeouts = 0
                self._last_active_timestamp = time.time()
                if self._paused:
                    self._paused = False
                    logger.info("Screen vision auto-resumed — display back online")
            except asyncio.TimeoutError:
                self._consecutive_timeouts += 1
                logger.debug(
                    "Screen capture timed out (%d/%d consecutive)",
                    self._consecutive_timeouts,
                    self._max_consecutive_timeouts,
                )
                if self._consecutive_timeouts >= self._max_consecutive_timeouts:
                    if not self._paused:
                        self._paused = True
                        logger.warning(
                            "Screen vision paused — display appears to be off (%d consecutive timeouts)",
                            self._consecutive_timeouts,
                        )
            except asyncio.CancelledError:
                break
            except Exception:
                logger.debug("Screen capture error", exc_info=True)

            if self._pace is not None:
                self._pace.looked(changed, wait_from_now=True)
                continue
            if self._paused:
                cap_sleep = max(self._interval_seconds, PAUSED_POLL_INTERVAL)
            else:
                cap_sleep = self._interval_seconds
            await asyncio.sleep(cap_sleep)

    async def _capture_state(self, gate: Any = None) -> ScreenState:
        """Capture current screen state. For a window ``gate`` refuses, an empty state: no name, title or picture.

        Without ``gate`` a step the person asked for is looking. It learns which app is in front, and for an app Heliox
        never reads that is all: no title, which would go to the planner, and no picture.

        The picture of the screen is compared with the one before and thrown away. Its 16 by 16 reduction is passed on
        (``get_world_observation``) only when no refused window was on the screen before or after it was taken."""
        # Run blocking OS calls in a thread to avoid starving the event loop
        app, title = await asyncio.to_thread(_get_active_window)
        if gate is not None and gate(app, title):
            return ScreenState(timestamp=datetime.now(UTC).isoformat())
        if gate is None and self._never(app, title):
            return ScreenState(timestamp=datetime.now(UTC).isoformat(), active_app=app)
        off_limits = gate or self._never
        clear = await asyncio.to_thread(window_picture.nothing_refused_in_sight, off_limits)
        async with self._capture_lock:
            previous_hash, previous_frame = self._last_hash, self._last_frame_array
            self._current_world_embedding = []
            self._current_screen_bounds = None
            now, kept = ("", ""), False
            try:
                screen_hash = await self._capture_screenshot_hash()
                now = await asyncio.to_thread(_get_active_window)
                kept = not off_limits(app, title) and not off_limits(*now)
            finally:
                if not kept:
                    # An app Heliox may not read came to the front meanwhile (or the look failed): nothing of this
                    # picture stays, not even for the next comparison.
                    self._last_hash, self._last_frame_array = previous_hash, previous_frame
                    self._current_world_embedding, self._current_screen_bounds = [], None
            if not kept:
                name = now[0] if gate is None else ""  # a step the person asked for learns the app in front now
                return ScreenState(timestamp=datetime.now(UTC).isoformat(), active_app=name)

            # The screenshot helper updates _last_hash while computing frame deltas.
            # Compare against the fingerprint from before capture, not that new value.
            changed = bool(screen_hash) and screen_hash != previous_hash
            self._last_hash = screen_hash
            embedding, bounds = list(self._current_world_embedding), self._current_screen_bounds
        if embedding and not (clear and await asyncio.to_thread(window_picture.nothing_refused_in_sight, off_limits)):
            embedding, bounds = [], None

        state = ScreenState(
            timestamp=datetime.now(UTC).isoformat(),
            active_app=app,
            active_window_title=title,
            screen_hash=screen_hash,
            changed_from_last=changed,
            world_embedding=embedding,
            screen_bounds=bounds,
        )

        # Optional metadata-only description; raw pixels are not sent to a model.
        if self._enable_llm_describe and changed and self._model:
            state.description = await self._describe_screen(state)

        # ── Cognitive Load + Saliency Overlay ──
        cognitive_engine = getattr(self, "_cognitive_engine", None)
        if cognitive_engine and cognitive_engine.is_loaded:
            stimulus = f"Visual focus on {app}: {title}"
            if state.description:
                stimulus += f" - {state.description}"
            # Fetch load and saliency map
            cog_state = await cognitive_engine.predict_cognitive_state(stimulus)
            state.brain_load = cog_state.cognitive_load
            # Generate a 2D uniform saliency heatmap representing ventral stream activation
            # (Mocked to a simple distribution for UI arc reactor integration)
            if hasattr(cog_state, "raw_activations"):
                mean_act = cog_state.raw_activations.get("mean", 0.5)
                state.neural_saliency = [mean_act] * 16

        return state

    async def _capture_screenshot_hash(self) -> str:
        """Take a screenshot and return its hash for change detection."""
        try:
            return await asyncio.to_thread(self._sync_screenshot_hash)
        except ImportError:
            # Fallback: use OS screencapture and hash the file
            return await asyncio.to_thread(self._sync_fallback_screenshot_hash)

    def _sync_screenshot_hash(self) -> str:
        """Synchronous screenshot hash — runs in a thread using MSE delta."""
        import uuid

        import numpy as np
        from PIL import Image

        if sys.platform == "win32":
            from mss.windows import MSS
        elif sys.platform == "darwin":
            from mss.darwin import MSS
        else:
            from mss.linux import MSS

        screen_guard.check("a picture of the screen", MSS)
        with MSS() as sct:
            monitor = sct.monitors[1]  # Primary monitor
            img = sct.grab(monitor)

            # Convert to PIL Image, resize to 64x64, and convert to grayscale
            pil_img = Image.frombytes("RGB", img.size, img.bgra, "raw", "BGRX")
            pil_img = pil_img.resize((64, 64)).convert("L")
            current_frame = np.array(pil_img, dtype=np.float32)
            self._current_world_embedding = _world_embedding_from_frame(current_frame)
            self._current_screen_bounds = (monitor["left"], monitor["top"], monitor["width"], monitor["height"])

            if getattr(self, "_last_frame_array", None) is None:
                self._last_frame_array = current_frame
                self._last_hash = str(uuid.uuid4())
                return self._last_hash

            # Calculate Mean Squared Error (MSE)
            mse = np.mean((current_frame - self._last_frame_array) ** 2)

            # If the change is significant, update the array and generate a new hash
            if mse > self._visual_delta_threshold:
                self._last_frame_array = current_frame
                self._last_hash = str(uuid.uuid4())

            # If mse is low, this returns the old hash, telling the agent nothing changed
            return self._last_hash

    def _sync_fallback_screenshot_hash(self) -> str:
        """Synchronous fallback screenshot hash using MSE delta. The system's own tool needs a file to write to: it is in
        a folder made for this one picture and removed with it, whatever happens."""
        import shutil
        import subprocess
        import tempfile
        import uuid

        import numpy as np
        from PIL import Image

        os_name = sys.platform
        folder = Path(tempfile.mkdtemp(prefix="pilot_screen_"))
        tmp_path = folder / "screen.png"
        try:
            if os_name == "win32":
                ps_cmd = f"""
                Add-Type -AssemblyName System.Windows.Forms
                $screen = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
                $bitmap = New-Object System.Drawing.Bitmap($screen.Width, $screen.Height)
                $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
                $graphics.CopyFromScreen($screen.Location, [System.Drawing.Point]::Empty, $screen.Size)
                $bitmap.Save('{str(tmp_path)}')
                """
                subprocess.run(["powershell", "-Command", ps_cmd], capture_output=True, timeout=5)
            elif os_name == "darwin":
                subprocess.run(["screencapture", "-x", str(tmp_path)], capture_output=True, timeout=5)
            else:
                subprocess.run(["scrot", str(tmp_path)], capture_output=True, timeout=5)

            if tmp_path.exists():
                with Image.open(tmp_path) as picture:
                    pil_img = picture.resize((64, 64)).convert("L")
                current_frame = np.array(pil_img, dtype=np.float32)
                self._current_world_embedding = _world_embedding_from_frame(current_frame)

                if getattr(self, "_last_frame_array", None) is None:
                    self._last_frame_array = current_frame
                    self._last_hash = str(uuid.uuid4())
                    return self._last_hash

                mse = np.mean((current_frame - self._last_frame_array) ** 2)

                if mse > self._visual_delta_threshold:
                    self._last_frame_array = current_frame
                    self._last_hash = str(uuid.uuid4())

                return self._last_hash

        except Exception:
            logger.debug("Fallback screenshot failed", exc_info=True)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        return ""

    async def _describe_screen(self, state: ScreenState) -> str:
        """Describe active-window metadata, not the screenshot's contents."""
        return f"User is viewing {state.active_app}: {state.active_window_title}"

    # ── Public API ──

    def get_context(self) -> ScreenContext:
        """Get the current screen context buffer."""
        return self._context

    def get_current_app(self) -> str:
        """Get the name of the currently active application."""
        current = self._context.current()
        return current.active_app if current else ""

    def _for_a_model(self) -> str:
        """The summary, without any window the person's choice of apps refuses now, such as one seen before the list
        was narrowed."""
        states = [
            replace(state, active_app="", active_window_title="", description="")
            if self._refuses(state.active_app, state.active_window_title)
            else state
            for state in self._context.states
        ]
        return ScreenContext(states=states).summary()

    def get_context_for_planner(self) -> str:
        """Return screen context formatted for planner injection."""
        return self._for_a_model()

    def get_recent_text_context(self, *, max_age_seconds: float = 5.0) -> str:
        """Return only a fresh, running screen summary for secondary review."""
        current = self._context.current()
        if not self._running or self._paused or current is None:
            return ""
        try:
            age = (datetime.now(UTC) - datetime.fromisoformat(current.timestamp)).total_seconds()
        except (TypeError, ValueError):
            return ""
        return self._for_a_model() if 0 <= age <= max_age_seconds else ""

    def get_world_observation(self, *, max_age_seconds: float = 5.0) -> dict[str, Any] | None:
        """Return only a fresh in-memory visual feature for shadow prediction."""
        self._note_activity()  # asked for just before an action: the loop follows what Heliox does at its fast interval
        current = self._context.current()
        if not self._running or self._paused or current is None or not current.world_embedding:
            return None
        try:
            age = (datetime.now(UTC) - datetime.fromisoformat(current.timestamp)).total_seconds()
        except ValueError:
            return None
        if not 0 <= age <= max_age_seconds:
            return None
        observation = {
            "latent_embedding": list(current.world_embedding),
            "screen_observed_at": current.timestamp,
        }
        if current.screen_bounds is not None:
            observation["screen_bounds"] = current.screen_bounds
        return observation

    async def capture_world_feature_now(self) -> dict[str, Any] | None:
        """Capture a fresh feature in memory for an explicitly enabled recorder.

        This path deliberately has no screenshot-file fallback. It is never
        called by the periodic monitor or by ordinary execution.
        """
        if not self._running or self._paused:
            return None
        return await bounded(asyncio.to_thread(self._feature_without_never_read_apps), timeout=self._capture_timeout)

    def _feature_without_never_read_apps(self) -> dict[str, Any] | None:
        """The feature, or None while an app Heliox never reads has a window on the screen."""
        if not window_picture.nothing_refused_in_sight(self._never):
            return None
        feature = self._sync_world_feature()
        return feature if window_picture.nothing_refused_in_sight(self._never) else None

    @staticmethod
    def _sync_world_feature() -> dict[str, Any] | None:
        from mss import mss
        from PIL import Image

        screen_guard.check("a picture of the screen", mss)
        with mss() as capture:
            monitor = capture.monitors[1]
            frame = capture.grab(monitor)
            image = Image.frombytes("RGB", frame.size, frame.bgra, "raw", "BGRX")
            feature = _world_embedding_from_frame(image.resize((64, 64)).convert("L"))
            if not feature:
                return None
            return {
                "embedding": feature,
                "left": monitor["left"],
                "top": monitor["top"],
                "width": monitor["width"],
                "height": monitor["height"],
            }

    def _note_activity(self) -> None:
        if self._pace is not None:
            self._pace.shared.note_activity()

    async def ready_for_request(self) -> None:
        """The person asked for something: the loop goes back to its fast interval, and when it had slowed down one
        look is taken now, so what the planner reads is no older than it would have been."""
        if self._pace is None or not self._running or self._paused or not self._may_look():
            return
        slowed = self._pace.slowed
        self._note_activity()
        if not slowed or self._pace.stopped:
            return
        try:
            self._context.add(await bounded(self._capture_state(self._refuses), timeout=REQUEST_LOOK_TIMEOUT_SECONDS))
        except Exception:
            logger.debug("No fresh look for the request", exc_info=True)

    async def look_for_request(self) -> str:
        """``front_for_request`` as the line a planner's model reads, "" when it cannot be told."""
        return front_line(*await self.front_for_request())

    async def front_for_request(self) -> tuple[str, str]:
        """The app in front and its window's title, looked up now, for one request that means that window
        (``points_at_front``): two empty texts when it cannot be told. This is a look the person asked for, so their
        choice of apps does not apply to it; the apps Heliox never reads still give no title. Nothing is pictured, and
        the answer goes to this request alone: it is not kept in the buffer."""
        if not self._running or self._paused:
            return "", ""
        try:
            app, title = await bounded(asyncio.to_thread(_get_active_window), timeout=REQUEST_LOOK_TIMEOUT_SECONDS)
            if is_heliox_name(app):  # typed in Heliox's own window: the app behind it is the one that is meant
                app = await bounded(
                    asyncio.to_thread(window_picture.app_behind_heliox), timeout=REQUEST_LOOK_TIMEOUT_SECONDS
                )
                title = ""
        except Exception:
            logger.debug("The window in front could not be looked up for a request", exc_info=True)
            return "", ""
        if not identified(app):
            return "", ""
        return app, "" if not title or self._never(app, title) else title

    async def observe_now(self) -> ScreenState:
        """Capture fresh foreground state for an active reasoning loop.

        The periodic monitor is deliberately low-frequency. Autonomous app
        control cannot wait for that cadence after opening a window or clicking
        a control, so task loops request one bounded observation explicitly.

        The task that asked gets what was seen. A window Heliox may not read by itself is not kept in the buffer, so
        it reaches no later request, no suggestion and no record.
        """
        self._note_activity()
        state = await bounded(self._capture_state(), timeout=self._capture_timeout)
        state.asked_only = bool(self._refuses(state.active_app, state.active_window_title))
        if not state.asked_only:
            self._context.add(state)
        self._consecutive_timeouts = 0
        self._last_active_timestamp = time.time()
        return state

    async def read_visible_text_now(self) -> str:
        """Read bounded local OCR only when an active task explicitly requests it.

        The periodic monitor never calls this method. OCR text is returned to
        the active planner, not stored in the rolling screen context. While an app
        Heliox never reads has a window on the screen, only the window in front is
        read, and nothing where one window cannot be pictured. Where the system does
        not say which windows are there (Wayland), the whole screen is read.
        """
        if not self._running or self._paused:
            return ""

        try:
            text = await bounded(self._text_for_a_task(), timeout=ACTIVE_TASK_OCR_TIMEOUT_SECONDS)
        except Exception:
            logger.debug("Active-task OCR unavailable", exc_info=True)
            return ""
        if text.startswith("[OCR unavailable"):
            return ""
        return text.strip()[:ACTIVE_TASK_OCR_MAX_CHARS]

    async def _text_for_a_task(self) -> str:
        from pilot.system.vision import screen_ocr

        picture = None
        if window_picture.knows_windows() and not await asyncio.to_thread(
            window_picture.nothing_refused_in_sight, self._never
        ):
            picture = await asyncio.to_thread(window_picture.front_window_picture, self._never)
            if not picture:
                return ""
        text = await (screen_ocr(picture=picture) if picture else screen_ocr())
        return "" if self._never(*await asyncio.to_thread(_get_active_window)) else text

    def get_stats(self) -> dict[str, Any]:
        """Return vision agent statistics."""
        return {
            "running": self._running,
            "paused": self._paused,
            "interval_seconds": self._interval_seconds,
            # The interval now, longer than the setting while nothing changes, and why no picture is taken, if so.
            "current_interval_seconds": (
                self._pace.interval(self._interval_seconds) if self._pace is not None else self._interval_seconds
            ),
            "not_looking": self._not_looking(),
            "buffer_size": len(self._context.states),
            "llm_describe_enabled": self._enable_llm_describe,
            "current": self._context.current().to_dict() if self._context.current() else None,
            "recent_apps": self._context._recent_apps(),
            "consecutive_timeouts": self._consecutive_timeouts,
            "max_consecutive_timeouts": self._max_consecutive_timeouts,
            "capture_timeout_seconds": self._capture_timeout,
        }

    async def detect_actionable_elements(
        self,
        description: str = "",
        region: str | None = None,
        max_elements: int = 20,
        action_filter: str = "",
    ) -> str:
        """Detect interactive UI elements via zero-shot VLM inference.

        Calls ``screen_detect_elements()`` from ``vision.py`` and caches
        the result in the latest ``ScreenState`` for downstream use.

        Parameters
        ----------
        description:
            Optional natural-language filter, e.g. ``"the submit button"``.
        region:
            ``"x,y,w,h"`` crop string, or ``None`` for full screen.
        max_elements:
            Maximum number of elements to return.
        action_filter:
            ``"click"``, ``"type"``, or ``""`` (all).

        Returns
        -------
        str
            JSON string — same schema as ``screen_detect_elements()``.
        """
        from pilot.system.vision import screen_detect_elements

        parsed_region = _parse_region(region)
        result = await screen_detect_elements(
            description=description,
            region=parsed_region,
            max_elements=max_elements,
            action_filter=action_filter,
        )

        # Cache in the current ScreenState so the planner can reference it
        current = self._context.current()
        if current is not None:
            current.description = f"[element_detection] {result}"

        return result

    def get_click_target(self, description: str) -> dict[str, Any] | None:
        """Find the best-matching cached element for a natural-language description.

        Searches the most recent element detection result stored in the
        ``ScreenState`` description field.  Uses simple substring matching
        on element labels — no LLM call required.

        Parameters
        ----------
        description:
            Natural-language description, e.g. ``"login button"``.

        Returns
        -------
        dict or None
            The best-matching element dict with ``label``, ``type``,
            ``action``, ``bbox``, and ``confidence``, or ``None`` if no
            match is found.
        """
        import json as _json

        current = self._context.current()
        if current is None or not current.description.startswith("[element_detection]"):
            return None

        raw = current.description[len("[element_detection]") :].strip()
        # The cached value is truncated — we can only search what's stored
        try:
            data = _json.loads(raw)
            elements = data.get("elements", [])
        except Exception:
            return None

        desc_lower = description.lower()
        best: dict[str, Any] | None = None
        best_score = -1

        for el in elements:
            label = el.get("label", "").lower()
            # Score: number of description words found in the label
            score = sum(1 for word in desc_lower.split() if word in label)
            if score > best_score:
                best_score = score
                best = el

        return best if best_score > 0 else None


# ── Platform-Specific Window Detection ──


def _get_active_window() -> tuple[str, str]:
    """Get the active window's application name and title."""
    os_name = sys.platform

    try:
        if os_name == "win32":
            return _get_active_window_windows()
        elif os_name == "darwin":
            return _get_active_window_macos()
        else:
            return _get_active_window_linux()
    except Exception:
        return ("Unknown", "Unknown")


def _get_active_window_windows() -> tuple[str, str]:
    """Windows: Get active window via win32gui or ctypes."""
    try:
        import psutil
        import win32gui
        import win32process

        screen_guard.check("the window in front", win32gui.GetForegroundWindow)
        hwnd = win32gui.GetForegroundWindow()
        title = win32gui.GetWindowText(hwnd)
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        process = psutil.Process(pid)
        app_name = process.name().replace(".exe", "")
        return (app_name, title)
    except ImportError:
        # Fallback using ctypes. The app is named by its process, never from the title, which a page or a document sets.
        from ctypes import wintypes

        from pilot.system.desktop_observe import process_name

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = user32.GetForegroundWindow()
        length = user32.GetWindowTextLengthW(hwnd) + 1
        buf = ctypes.create_unicode_buffer(length)
        user32.GetWindowTextW(hwnd, buf, length)
        title = buf.value
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        app = process_name(int(pid.value))
        return (app[:-4] if app.lower().endswith(".exe") else app or "Unknown", title)


def _get_active_window_macos() -> tuple[str, str]:
    """macOS: the Accessibility API and the Quartz window list (pyobjc, the ``macos`` extra), no AppleScript.

    Only when pyobjc is not installed does this fall back to AppleScript through System Events, which needs the
    Automation permission as well as Accessibility.
    """
    from pilot.live import focused_text_macos

    found = focused_text_macos.foreground_window()
    if found is not None:
        return found
    if focused_text_macos.shared() is not None:
        return ("Unknown", "Unknown")
    return _get_active_window_applescript()


def _get_active_window_applescript() -> tuple[str, str]:
    script = """
    tell application "System Events"
        set frontApp to name of first application process whose frontmost is true
        set frontTitle to ""
        try
            tell process frontApp
                set frontTitle to name of front window
            end tell
        end try
        return frontApp & "|" & frontTitle
    end tell
    """
    result = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        timeout=5,
    )
    if result.returncode == 0:
        parts = result.stdout.strip().split("|", 1)
        return (parts[0], parts[1] if len(parts) > 1 else "")
    return ("Unknown", "Unknown")


def _get_active_window_linux() -> tuple[str, str]:
    """Linux: the AT-SPI focus Live follows (X11 and Wayland, for applications on the accessibility bus), then
    xdotool (X11 only)."""
    from pilot.live import focused_text_linux

    found = focused_text_linux.foreground_window()
    if found is not None:
        return found
    return _get_active_window_xdotool()


def _get_active_window_xdotool() -> tuple[str, str]:
    try:
        wid = subprocess.run(
            ["xdotool", "getactivewindow"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if wid.returncode != 0:
            return ("Unknown", "Unknown")

        window_id = wid.stdout.strip()

        name_result = subprocess.run(
            ["xdotool", "getwindowname", window_id],
            capture_output=True,
            text=True,
            timeout=5,
        )
        title = name_result.stdout.strip() if name_result.returncode == 0 else ""

        # Get PID and process name
        pid_result = subprocess.run(
            ["xdotool", "getwindowpid", window_id],
            capture_output=True,
            text=True,
            timeout=5,
        )
        app = "Unknown"
        if pid_result.returncode == 0:
            pid = pid_result.stdout.strip()
            comm = Path(f"/proc/{pid}/comm")
            if comm.exists():
                app = comm.read_text().strip()

        return (app, title)
    except Exception:
        return ("Unknown", "Unknown")


def _parse_region(region: str | None) -> tuple[int, int, int, int] | None:
    """Parse a ``"x,y,w,h"`` region string into a tuple, or return None."""
    if not region:
        return None
    try:
        parts = [int(v.strip()) for v in region.split(",")]
        if len(parts) == 4:
            return (parts[0], parts[1], parts[2], parts[3])
    except (ValueError, AttributeError):
        pass
    return None
