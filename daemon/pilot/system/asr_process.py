"""The daemon's side of the local speech recognisers, which run in a process of their own (pilot.system.asr_worker).

The daemon imports none of their libraries (ctranslate2, faster_whisper, whisper, sherpa_onnx, onnxruntime): it holds
stand-ins with the same few methods (``WhisperModel``, ``OpenAIWhisper``, ``sherpa_onnx``, ``TurnDetector``) and asks
the process. The process starts with the first model that is on this computer, so without a local recogniser there is
none. Every call here blocks: call from a worker thread, as the recognisers always were.

When the process crashes, hangs or answers what cannot be read, the calls waiting on it raise ``RecogniserStopped``
and everything else in the daemon carries on. The rule for starting again:

* the first time in a day it is started again, with the same models;
* the second time it stays stopped, the person is told once, and it is remembered in the data folder with the
  versions of the packages involved: later starts of Heliox do not try it until those versions change or the person
  chooses Try again, which gives it one more try;
* a crash while using the graphics card counts as a fault of the card (the GPU arbiter's rule for the voice and
  Gnomon too), and recognition goes on on the processor, remembered for CARD_REMEMBERED_SECONDS. Three stops in a day
  on any device stop it as well.
"""

from __future__ import annotations

import contextlib
import importlib.metadata
import importlib.util
import itertools
import json
import logging
import os
import platform
import queue
import signal
import subprocess
import sys
import threading
import time
import weakref
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from typing import Any

logger = logging.getLogger("pilot.system.asr_process")

# Only a load that never ends is a hang. The first load of Whisper base after a cold start took 83 s on a busy laptop,
# so a slow computer gets several times that before its load counts as a stop.
LOAD_TIMEOUT_SECONDS = 600.0
# A pass has this long, and this much more for each second of sound (a large model on a slow processor): past it the
# process is taken as hung. A process that ended is noticed at once, whatever is left of the time.
REQUEST_TIMEOUT_SECONDS = 120.0
REQUEST_SECONDS_PER_AUDIO_SECOND = 20.0
END_WAIT_SECONDS = 5.0
STOPS_IN_A_DAY = 2  # on the processor: the second leaves it stopped
STOPS_ON_ANY_DEVICE = 3
DAY_SECONDS = 24 * 3600.0
CARD_REMEMBERED_SECONDS = 7 * DAY_SECONDS  # the week the graphics driver's own errors are counted over
RECORD_NAME = "speech_recognition_stops.json"

STOPPED_MESSAGE = "Speech recognition stopped working on this computer, so I can't hear you. Typing still works."
RESTARTING_MESSAGE = "Speech recognition stopped. Starting it again…"
CARD_REASON = "On the processor: speech recognition stopped while using the graphics card in the last 7 days."

PACKAGES = ("faster-whisper", "ctranslate2", "openai-whisper", "torch", "sherpa-onnx", "onnxruntime", "av", "numpy")
_WINDOWS_CODES = {
    0xC0000005: "an access violation",
    0xC000001D: "an instruction this processor does not have",
    0xC00000FD: "a stack overflow",
    0xC0000135: "a missing library",
    0xC0000139: "a library of the wrong version",
    0xC0000142: "a library that could not start",
    0xC0000374: "damaged memory",
    0xC0000409: "a fatal error in one of its libraries",
}
_SIGNALS = {
    "SIGSEGV": "an access violation",
    "SIGBUS": "an access violation",
    "SIGILL": "an instruction this processor does not have",
    "SIGABRT": "a fatal error in one of its libraries",
    "SIGKILL": "being ended by the system, which happens when memory runs out",
}


class RecogniserStopped(RuntimeError):
    """The recognisers' process ended under this request, or is stopped. Already recorded and reported."""


def exit_words(code: int | None) -> str:
    """How a process ended, in words, with the code: "ended with an access violation (0xC0000005)"."""
    if code is None:
        return "ended"
    if code < 0:
        with contextlib.suppress(ValueError):
            name = signal.Signals(-code).name
            return f"ended with {_SIGNALS.get(name, 'a signal')} ({name})"
    if code >= 0x80000000:
        return f"ended with {_WINDOWS_CODES.get(code, 'a system error')} (0x{code:08X})"
    return f"ended unexpectedly (exit code {code})"


HUNG = "stopped answering"


def advice(code: int | None, how: str = "", system: str | None = None) -> str:
    """What to try, for the person's system."""
    if how == HUNG:
        return "What to try: choose Try again. If it stops again, choose a smaller Whisper model in Settings, Voice."
    if code is not None and code < 0 and -code == getattr(signal, "SIGKILL", 9):
        return "What to try: close some programs to free memory, then choose Try again."
    if (system or sys.platform) == "win32":
        return (
            "What to try: install the current Microsoft Visual C++ Redistributable (x64), restart the computer, then "
            "choose Try again."
        )
    return "What to try: reinstall Heliox's speech packages, then choose Try again."


def package_versions() -> dict[str, str]:
    """The installed versions of the recognisers' packages, from their metadata: nothing is imported."""
    found = {}
    for name in PACKAGES:
        with contextlib.suppress(Exception):
            found[name] = importlib.metadata.version(name)
    found["Python"] = platform.python_version()
    return found


def _runtime_stamp() -> str:
    """Windows: which C++ runtime the system has, so installing a newer one counts as a change. "" elsewhere."""
    if sys.platform != "win32":
        return ""
    try:
        found = os.stat(Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "msvcp140.dll")
        return f"{found.st_size}-{int(found.st_mtime)}"
    except OSError:
        return "none"


def installed(module: str) -> bool:
    """Whether a package is installed, without importing it."""
    if module in sys.modules:
        return sys.modules[module] is not None
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


class StopRecord:
    """The stops remembered in the data folder, for these package versions only."""

    def __init__(self, path: Path | None = None, clock: Callable[[], float] = time.time, versions: Any = None) -> None:
        self._path = path
        self._clock = clock
        self._versions = versions or package_versions
        self._lock = threading.Lock()
        self._data: dict[str, Any] | None = None

    def _file(self) -> Path:
        if self._path is not None:
            return self._path
        from pilot import config

        return Path(config.DATA_DIR) / RECORD_NAME

    def _read(self) -> dict[str, Any]:
        if self._data is None:
            versions = {**self._versions(), "runtime": _runtime_stamp()}
            fresh = {"versions": versions, "stops": [], "stopped": False}
            try:
                data = json.loads(self._file().read_text(encoding="utf-8"))
                stops = [{"at": float(s["at"]), **s} for s in data["stops"]]
                same = data["versions"] == versions
                self._data = {"versions": versions, "stops": stops, "stopped": bool(data["stopped"])} if same else fresh
            except (OSError, ValueError, KeyError, TypeError):
                self._data = fresh
        return self._data

    def _write(self) -> None:
        path = self._file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_suffix(".tmp")
            partial.write_text(json.dumps(self._data, indent=1), encoding="utf-8")
            os.replace(partial, path)
        except OSError as error:
            logger.warning("Could not remember that speech recognition stopped: %s", error)

    @property
    def versions(self) -> dict[str, str]:
        with self._lock:
            return {k: v for k, v in self._read()["versions"].items() if k != "runtime"}

    @property
    def stopped(self) -> bool:
        with self._lock:
            return bool(self._read()["stopped"])

    @property
    def last(self) -> dict[str, Any] | None:
        with self._lock:
            stops = self._read()["stops"]
            return dict(stops[-1]) if stops else None

    @property
    def card_failed(self) -> bool:
        with self._lock:
            now = self._clock()
            return any(
                s.get("device") == "cuda" and now - s["at"] < CARD_REMEMBERED_SECONDS for s in self._read()["stops"]
            )

    def add(self, *, device: str, code: int | None, how: str, doing: str) -> bool:
        """Remember a stop. Returns whether the recognisers may start again."""
        with self._lock:
            data, now = self._read(), self._clock()
            data["stops"] = [s for s in data["stops"] if now - s["at"] < CARD_REMEMBERED_SECONDS]
            data["stops"].append({"at": now, "device": device, "code": code, "how": how, "doing": doing})
            today = [s for s in data["stops"] if now - s["at"] < DAY_SECONDS]
            on_processor = [s for s in today if s.get("device") != "cuda"]
            data["stopped"] = len(on_processor) >= STOPS_IN_A_DAY or len(today) >= STOPS_ON_ANY_DEVICE
            self._write()
            return not data["stopped"]

    def one_more_try(self) -> None:
        """The person asked: start again, and stay stopped if it stops once more."""
        with self._lock:
            data = self._read()
            last = data["stops"][-1:]
            data["stops"] = [{**s, "at": self._clock(), "device": "cpu"} for s in last]
            data["stopped"] = False
            self._write()


# (child, why it was ended or "", its exit code) -> what to call once the requests waiting on it have been failed.
OnEnd = Callable[["Child", str, "int | None"], "Callable[[], None] | None"]


class Child:
    """One running process: requests written by one thread, answers read by another."""

    def __init__(self, process: Any, on_end: OnEnd) -> None:
        self.process = process
        self.closing = False
        self.loaded: dict[int, str] = {}  # model id -> the device it was loaded on
        self._on_end = on_end
        self._why = ""
        self._ended = False
        self._lock = threading.RLock()  # re-entrant: a model freed by the garbage collector sends from anywhere
        self._ids = itertools.count(1)
        self._waiting: dict[int, tuple[Future[dict[str, Any]], str, str]] = {}
        self._out: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
        threading.Thread(target=self._write, name="heliox-asr-requests", daemon=True).start()
        threading.Thread(target=self._read, name="heliox-asr-answers", daemon=True).start()

    @property
    def ended(self) -> bool:
        return self._ended

    def send(self, request: dict[str, Any], audio: Any, doing: str, device: str) -> Future[dict[str, Any]]:
        future: Future[dict[str, Any]] = Future()
        payload = b""
        if audio is not None:
            payload = audio.tobytes()
            request = {**request, "bytes": len(payload), "format": audio.dtype.str[1:]}
        with self._lock:
            if self._ended:
                raise RecogniserStopped("The speech recognisers' process has ended")
            number = next(self._ids)
            self._waiting[number] = (future, doing, device)
            self._out.put((json.dumps({**request, "id": number}) + "\n").encode("utf-8") + payload)
        return future

    def busy_with(self) -> list[tuple[str, str]]:
        """(what, device) of the requests not answered yet, oldest first."""
        with self._lock:
            return [(doing, device) for _future, doing, device in self._waiting.values() if doing]

    def _write(self) -> None:
        with contextlib.suppress(OSError, ValueError):  # it ended: the reader sees that and says so
            while (data := self._out.get()) is not None:
                self.process.stdin.write(data)
                self.process.stdin.flush()
        with contextlib.suppress(OSError, ValueError):
            self.process.stdin.close()

    def _read(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            for line in iter(self.process.stdout.readline, b""):
                try:
                    answer = json.loads(line)
                    with self._lock:
                        future = self._waiting.pop(answer["id"])[0]
                except (ValueError, KeyError, TypeError):
                    self._why = self._why or "gave an answer that could not be read"
                    break
                future.set_result(answer)
        code = self._reap()
        # In this order: the stop is recorded, then a new process may start, then the callers hear of it, then the window.
        tell = self._on_end(self, self._why, code)
        with self._lock:
            self._ended = True
            waiting = list(self._waiting.values())
            self._waiting.clear()
        self._out.put(None)
        for future, _doing, _device in waiting:
            future.set_exception(RecogniserStopped("The speech recognisers' process ended during this request"))
        if tell is not None:
            tell()

    def _reap(self) -> int | None:
        """The exit code; a process that does not end by itself is ended."""
        if self._why:
            self._kill()
        for _ in range(2):
            try:
                return self.process.wait(timeout=END_WAIT_SECONDS)
            except subprocess.TimeoutExpired:
                self._kill()
        return None

    def _kill(self) -> None:
        with contextlib.suppress(OSError):
            self.process.kill()

    def give_up(self, why: str) -> None:
        """End a process that does not answer; the reader then reports it."""
        self._why = self._why or why
        self._kill()

    def close(self) -> None:
        """End it on purpose: closing its pipe is enough, and it is killed when that is not."""
        self.closing = True
        self._out.put(None)
        try:
            self.process.wait(timeout=END_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            self._kill()


def _spawn() -> Any:
    return subprocess.Popen(
        [sys.executable, "-m", "pilot.system.asr_worker", "--parent-pid", str(os.getpid()), "--serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def _result(future: Future[dict[str, Any]], seconds: float) -> dict[str, Any]:
    return future.result(timeout=seconds)


_ERRORS = {"ImportError": ImportError, "MemoryError": MemoryError, "OSError": OSError, "ValueError": ValueError}


class Recognisers:
    """The process, started when needed, and the rule for starting it again."""

    def __init__(
        self,
        *,
        start: Callable[[OnEnd], Any] | None = None,
        record: StopRecord | None = None,
        wait: Callable[[Future[dict[str, Any]], float], dict[str, Any]] = _result,
    ) -> None:
        self._start = start or (lambda on_end: Child(_spawn(), on_end))
        self.record = record or StopRecord()
        self._wait = wait
        self._child: Any = None
        self._start_lock = threading.Lock()
        self.stops = 0  # stops seen by this daemon: a caller that compares it knows a sentence was lost
        # callable(status), from any thread: the recognisers stopped (status() with "again": whether they start again).
        self.on_stop: Callable[[dict[str, Any]], None] | None = None

    # ── what the window and the health report show ──

    def status(self) -> dict[str, Any]:
        """{"stopped": bool} and, when stopped, the sentence, what happened, what to try and when."""
        if not self.record.stopped:
            return {"stopped": False}
        last = self.record.last or {}
        how = str(last.get("how") or "ended")
        doing = str(last.get("doing") or "")
        versions = ", ".join(f"{name} {version}" for name, version in self.record.versions.items())
        detail = f"The part of Heliox that recognises speech {how}{f' while {doing}' if doing else ''}."
        return {
            "stopped": True,
            "message": STOPPED_MESSAGE,
            "detail": f"{detail} Heliox does not start it again by itself. Installed: {versions}.",
            "advice": advice(last.get("code"), how),
            "at": last.get("at"),
        }

    @property
    def card_failed(self) -> bool:
        """The recognisers stopped while using the graphics card lately: they use the processor."""
        return self.record.card_failed

    # ── running ──

    def _running(self, start: bool) -> Any:
        child = self._child
        if child is not None and not child.ended:
            return child
        if not start:
            return None
        with self._start_lock:
            child = self._child
            if child is not None and not child.ended:
                return child
            if self.record.stopped:
                raise RecogniserStopped(STOPPED_MESSAGE)
            try:
                self._child = self._start(self._ended)
            except OSError as error:
                self._note_stop("cpu", None, f"could not be started ({error.strerror or error})", "")()
                raise RecogniserStopped("The speech recognisers' process could not be started") from error
            return self._child

    def call(
        self,
        op: str,
        audio: Any = None,
        *,
        model: Model | None = None,
        doing: str = "",
        start: bool = True,
        seconds: float = REQUEST_TIMEOUT_SECONDS,
        **fields: Any,
    ) -> dict[str, Any]:
        """One request and its answer. Raises what the library raised, or RecogniserStopped. ``start=False``: only a
        process already running with this model loaded is asked."""
        child = self._running(start)
        if child is None or (not start and model is not None and model.number not in child.loaded):
            raise RecogniserStopped("The speech recognisers are not loaded")
        if model is not None:
            self._load(child, model)
            fields["model"] = model.number
        if audio is not None:
            seconds += REQUEST_SECONDS_PER_AUDIO_SECOND * len(audio) / 16000
        return self._ask(child, {"op": op, **fields}, audio, doing, model.device if model else "cpu", seconds)

    def _ask(self, child: Any, request: dict[str, Any], audio: Any, doing: str, device: str, seconds: float) -> Any:
        future = child.send(request, audio, doing, device)
        try:
            answer = self._wait(future, seconds)
        except TimeoutError:
            child.give_up(HUNG)
            try:
                answer = future.result(timeout=3 * END_WAIT_SECONDS)  # the reader reports it: its RecogniserStopped
            except TimeoutError:
                raise RecogniserStopped("The speech recognisers' process stopped answering") from None
        if "error" in answer:
            raise _ERRORS.get(answer["error"], RuntimeError)(str(answer.get("message") or ""))
        return answer

    def _load(self, child: Any, model: Model) -> None:
        with model.lock:
            if model.number in child.loaded:
                return
            request = {"op": "load", "model": model.number, "kind": model.kind, "options": model.options}
            self._ask(child, request, None, f"loading {model.label}", model.device, LOAD_TIMEOUT_SECONDS)
            child.loaded[model.number] = model.device

    def is_loaded(self, model: Model) -> bool:
        child = self._child
        return child is not None and not child.ended and model.number in child.loaded

    def forget(self, number: int) -> None:
        """A model nobody holds any more: its memory (and the card's) is freed. Never waits."""
        child = self._child
        if child is not None and child.loaded.pop(number, None) is not None:
            with contextlib.suppress(RecogniserStopped):
                child.send({"op": "unload", "model": number}, None, "", "cpu")

    # ── when it ends ──

    def _ended(self, child: Any, why: str, code: int | None) -> Callable[[], None] | None:
        if child.closing:
            return None
        busy = child.busy_with()
        on_card = [doing for doing, device in busy if device == "cuda"]
        idle_on_card = not busy and "cuda" in child.loaded.values()
        device = "cuda" if on_card or idle_on_card else "cpu"
        doing = on_card[0] if on_card else (busy[0][0] if busy else "")
        return self._note_stop(device, None if why else code, why or exit_words(code), doing)

    def _note_stop(self, device: str, code: int | None, how: str, doing: str) -> Callable[[], None]:
        """Record a stop. Returns what tells the listener."""
        again = self.record.add(device=device, code=code, how=how, doing=doing)
        self.stops += 1
        logger.warning(
            "Speech recognition %s%s on %s; %s",
            how,
            f" while {doing}" if doing else "",
            "the graphics card" if device == "cuda" else "the processor",
            "it is started again" if again else "it stays stopped until the person chooses Try again",
        )
        if device == "cuda":
            with contextlib.suppress(Exception):
                from pilot.system.gpu_arbiter import arbiter

                component = "parakeet" if "Parakeet" in doing else "whisper"
                arbiter().record_fault(component, f"Speech recognition {how}")

        def tell() -> None:
            if self.on_stop is not None:
                self.on_stop({**self.status(), "again": again})

        return tell

    def close(self) -> None:
        """End the process with the daemon (blocking, a few seconds at most)."""
        with self._start_lock:
            child, self._child = self._child, None
        if child is not None:
            child.close()


_shared = Recognisers()


def recognisers() -> Recognisers:
    """The daemon's one process of recognisers."""
    return _shared


# ── What the rest of the daemon holds instead of the libraries' objects ──


class Model:
    """A model in the process, loaded again by itself after the process was started again."""

    _numbers = itertools.count(1)

    def __init__(self, kind: str, label: str, options: dict[str, Any], device: str = "cpu") -> None:
        self.number = next(self._numbers)
        self.kind, self.label, self.options, self.device = kind, label, options, device
        self.lock = threading.Lock()
        owner = recognisers()
        owner._load(owner._running(True), self)
        weakref.finalize(self, owner.forget, self.number).atexit = False


class WhisperModel(Model):
    """faster_whisper.WhisperModel."""

    def __init__(self, source: str, *, device: str, label: str = "Whisper", **options: Any) -> None:
        super().__init__("faster_whisper", label, {"source": source, "device": device, **options}, device)

    def transcribe(self, audio: Any, **options: Any) -> tuple[list[Any], Any]:
        """(segments with text and no_speech_prob, info with language), as faster-whisper gives them."""
        path = {"path": audio} if isinstance(audio, str) else {}
        answer = recognisers().call(
            "transcribe",
            None if path else audio,
            model=self,
            doing=f"reading speech with {self.label}",
            options=options,
            **path,
        )
        segments = [SimpleNamespace(text=text, no_speech_prob=quiet) for text, quiet in answer["segments"]]
        return segments, SimpleNamespace(language=answer["language"])


class OpenAIWhisper(Model):
    """What whisper.load_model returns."""

    def __init__(self, source: str, label: str = "OpenAI Whisper") -> None:
        # It picks its own device: the card when its PyTorch sees one.
        super().__init__("openai_whisper", label, {"source": source})

    def transcribe(self, audio: Any, **options: Any) -> dict[str, Any]:
        path = {"path": audio} if isinstance(audio, str) else {}
        answer = recognisers().call(
            "transcribe_whole",
            None if path else audio,
            model=self,
            doing=f"reading speech with {self.label}",
            options=options,
            **path,
        )
        return {"text": answer["text"], **({"language": answer["language"]} if answer["language"] else {})}


class _Sound:
    """A sherpa-onnx stream: the sound given to it and not sent yet."""

    _numbers = itertools.count(1)

    def __init__(self) -> None:
        self.number = next(self._numbers)
        self.result = SimpleNamespace(text="")
        self._parts: list[Any] = []
        self.finished = False
        self.waiting = False

    def accept_waveform(self, _rate: int, samples: Any) -> None:
        self._parts.append(samples)
        self.waiting = True

    def input_finished(self) -> None:
        self.finished = self.waiting = True

    def take(self) -> Any:
        import numpy as np

        parts, self._parts, self.waiting = self._parts, [], False
        return np.concatenate(parts) if parts else None


class _Offline(Model):
    """sherpa_onnx.OfflineRecognizer."""

    @classmethod
    def from_transducer(cls, **options: Any) -> _Offline:
        return cls("sherpa_offline", "Parakeet", options, str(options.get("provider") or "cpu"))

    def create_stream(self) -> _Sound:
        return _Sound()

    def decode_stream(self, stream: _Sound) -> None:
        answer = recognisers().call("decode", stream.take(), model=self, doing="reading speech with Parakeet")
        stream.result.text = answer["text"]


class _Online(Model):
    """sherpa_onnx.OnlineRecognizer. ``is_ready`` sends the sound given so far; the process decodes all it can and
    answers with the words up to there, so a frame of captions is one exchange."""

    @classmethod
    def from_transducer(cls, **options: Any) -> _Online:
        return cls("sherpa_online", "the live captions", options)

    def create_stream(self) -> _Sound:
        return _Sound()

    def is_ready(self, stream: _Sound) -> bool:
        if stream.waiting:
            finished = stream.finished
            answer = recognisers().call(
                "stream",
                stream.take(),
                model=self,
                doing="writing live captions",
                stream=stream.number,
                finished=finished,
            )
            stream.result.text = answer["text"]
        return False

    def decode_stream(self, stream: _Sound) -> None:
        """Nothing is left to decode here (is_ready)."""

    def get_result(self, stream: _Sound) -> str:
        return stream.result.text


sherpa_onnx = SimpleNamespace(OfflineRecognizer=_Offline, OnlineRecognizer=_Online)


class TurnDetector:
    """turn_detector.SmartTurnDetector in the process. Only a loaded one is asked for a probability, so the end of a
    turn never waits for the process to start again."""

    def __init__(self) -> None:
        self._model: Model | None = None
        self.error = ""

    @property
    def ready(self) -> bool:
        return self._model is not None and recognisers().is_loaded(self._model)

    def load(self) -> bool:
        from pilot.system.turn_detector import find_model

        try:
            self._model = Model("smart_turn", "the end-of-turn model", {"path": find_model()})
            self.error = ""
            logger.info("Smart Turn end-of-turn model ready")
            return True
        except Exception as error:
            self.error = f"{type(error).__name__}: {error}"[:200]
            logger.info("Smart Turn unavailable, using silence endpointing: %s", self.error)
            return False

    def probability(self, audio: Any) -> float | None:
        from pilot.system.turn_detector import SAMPLE_RATE, WINDOW_SECONDS

        if self._model is None:
            return None
        try:
            answer = recognisers().call(
                "turn",
                audio[-SAMPLE_RATE * WINDOW_SECONDS :],
                model=self._model,
                doing="judging the end of a turn",
                start=False,
            )
            return answer["probability"]
        except Exception:
            logger.debug("Smart Turn inference failed", exc_info=True)
            return None


def nvidia_cards() -> tuple[int, list[str]]:
    """(cards Whisper's runtime sees, the CUDA libraries it needs that do not load), asked in the process: finding out
    loads the runtime and those libraries."""
    if not installed("ctranslate2"):
        return 0, []
    answer = recognisers().call("cards", doing="looking for a graphics card")
    return int(answer["cards"]), list(answer["missing"])
