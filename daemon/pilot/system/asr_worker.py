"""The process the local speech recognisers run in, so a crash inside one of their libraries costs a sentence and
never the daemon.

Whisper (CTranslate2 or PyTorch), Parakeet and the live captions (sherpa-onnx) and the end-of-turn model (ONNX
Runtime) are native code. An access violation in any of them ends the process it happens in, and Python cannot catch
it. So the daemon never imports those libraries: it starts ``python -m pilot.system.asr_worker --serve`` the first
time a recogniser is needed and asks it for everything (``pilot.system.asr_process`` is the daemon's side).

One request is a JSON line, followed by the raw samples it announces ("bytes", "format": "f4" or "i2", 16 kHz mono).
One answer is a JSON line with the request's id. Requests run on threads of their own, as they did in the daemon, so
the wake check still runs beside Parakeet. What decides anything (which device, which model, what the words mean)
stays in the daemon; this process loads what it is told to and returns what the library said.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

SAMPLE_RATE = 16000
# The wake check, Parakeet, the opening read, a dropped pass that is still running, captions and the turn check.
REQUEST_THREADS = 8
STREAMS_KEPT = 4  # caption streams that were never finished (the person was cut off): the oldest go first


class Host:
    """Loads models and runs them, one request at a time per call. The daemon's tests run it in line."""

    def __init__(self) -> None:
        self._models: dict[int, Any] = {}
        self._streams: dict[tuple[int, int], Any] = {}

    def handle(self, request: dict[str, Any], audio: Any = None) -> dict[str, Any]:
        """The answer to one request; an exception becomes {"error": its type, "message": its text}."""
        try:
            return getattr(self, f"_op_{request['op']}")(request, audio)
        except Exception as error:
            kind = next(
                (t.__name__ for t in (ImportError, MemoryError, OSError, ValueError) if isinstance(error, t)),
                "RuntimeError",
            )
            name = type(error).__name__
            text = str(error) if name in {kind, "ModuleNotFoundError"} else f"{name}: {error}"
            return {"error": kind, "message": text}

    def _op_cards(self, _request: dict[str, Any], _audio: Any) -> dict[str, Any]:
        """The NVIDIA cards Whisper's runtime sees, and the CUDA libraries it needs that do not load here."""
        try:
            import ctranslate2

            cards = int(ctranslate2.get_cuda_device_count())
        except (ImportError, RuntimeError, OSError):
            cards = 0
        if cards <= 0:
            return {"cards": 0, "missing": []}
        from pilot.system import gpu_paths

        return {"cards": cards, "missing": list(gpu_paths.whisper_gpu_missing())}

    def _op_load(self, request: dict[str, Any], _audio: Any) -> dict[str, Any]:
        options = dict(request["options"])
        self._models[int(request["model"])] = getattr(self, f"_open_{request['kind']}")(options)
        return {}

    def _op_unload(self, request: dict[str, Any], _audio: Any) -> dict[str, Any]:
        number = int(request["model"])
        self._models.pop(number, None)
        for key in [k for k in self._streams if k[0] == number]:
            self._streams.pop(key, None)
        return {}

    @staticmethod
    def _open_faster_whisper(options: dict[str, Any]) -> Any:
        from faster_whisper import WhisperModel

        return WhisperModel(options.pop("source"), **options)

    @staticmethod
    def _open_openai_whisper(options: dict[str, Any]) -> Any:
        import whisper

        return whisper.load_model(options["source"])

    @staticmethod
    def _open_sherpa_offline(options: dict[str, Any]) -> Any:
        import sherpa_onnx

        return sherpa_onnx.OfflineRecognizer.from_transducer(**options)

    @staticmethod
    def _open_sherpa_online(options: dict[str, Any]) -> Any:
        import sherpa_onnx

        return sherpa_onnx.OnlineRecognizer.from_transducer(**options)

    @staticmethod
    def _open_smart_turn(options: dict[str, Any]) -> Any:
        from pilot.system.turn_detector import SmartTurnDetector

        detector = SmartTurnDetector(model_path=options["path"])
        if not detector.load():
            raise RuntimeError(detector.error)
        return detector

    def _op_transcribe(self, request: dict[str, Any], audio: Any) -> dict[str, Any]:
        """Faster-Whisper: the segments' text with how likely each is not speech, and the language it heard."""
        segments, info = self._models[int(request["model"])].transcribe(
            audio if audio is not None else request["path"], **request["options"]
        )
        return {
            "segments": [[s.text, float(getattr(s, "no_speech_prob", 0.0) or 0.0)] for s in segments],
            "language": getattr(info, "language", None),
        }

    def _op_transcribe_whole(self, request: dict[str, Any], audio: Any) -> dict[str, Any]:
        """OpenAI Whisper: one text."""
        result = self._models[int(request["model"])].transcribe(
            audio if audio is not None else request["path"], **request["options"]
        )
        return {"text": result["text"], "language": result.get("language")}

    def _op_decode(self, request: dict[str, Any], audio: Any) -> dict[str, Any]:
        """Parakeet: one utterance."""
        recognizer = self._models[int(request["model"])]
        stream = recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE, audio)
        recognizer.decode_stream(stream)
        return {"text": str(stream.result.text)}

    def _op_stream(self, request: dict[str, Any], audio: Any) -> dict[str, Any]:
        """Live captions: more sound for a stream, everything decodable decoded, and the words so far."""
        recognizer = self._models[int(request["model"])]
        key = (int(request["model"]), int(request["stream"]))
        stream = self._streams.get(key)
        if stream is None:
            stream = self._streams[key] = recognizer.create_stream()
            for old in [k for k in self._streams if k[0] == key[0]][:-STREAMS_KEPT]:
                self._streams.pop(old, None)
        if audio is not None:
            stream.accept_waveform(SAMPLE_RATE, audio)
        if request.get("finished"):
            stream.input_finished()
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
        result = recognizer.get_result(stream)
        if request.get("finished"):
            self._streams.pop(key, None)
        return {"text": result if isinstance(result, str) else str(getattr(result, "text", ""))}

    def _op_turn(self, request: dict[str, Any], audio: Any) -> dict[str, Any]:
        """The end-of-turn model: how likely the person is done."""
        return {"probability": self._models[int(request["model"])].probability(audio)}


def _no_crash_dialog() -> None:
    """Windows: a crash here ends this process at once, without a dialog that would hold it (and the sentence)."""
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            import ctypes

            ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002)  # SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX


def _private_pipes() -> tuple[Any, Any]:
    """(requests, answers) as binary files of this process's own. The standard output goes to the null device, so
    nothing a library prints lands in an answer; the standard input too, because on Windows a thread waiting on that
    pipe blocks a DLL that asks for its type while it loads (local_tts_worker._own_stdin)."""
    from pilot.system.local_tts_worker import _own_stdin

    answers = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, sys.stdout.fileno())
    os.close(null)
    return _own_stdin(sys.stdin).detach(), answers  # the bytes under the text file, which would close them with it


def serve(requests: Any, answers: Any, handle: Callable[[dict[str, Any], Any], dict[str, Any]]) -> None:
    """Answer requests until the daemon closes the pipe. Reading never waits for a recogniser."""
    import numpy as np

    lock = threading.Lock()

    def answer(request: dict[str, Any], audio: Any) -> None:
        reply = {**handle(request, audio), "id": request["id"]}
        data = (json.dumps(reply) + "\n").encode("utf-8")
        with lock, contextlib.suppress(OSError, ValueError):  # the daemon is gone: nobody to answer
            answers.write(data)
            answers.flush()

    pool = ThreadPoolExecutor(REQUEST_THREADS, thread_name_prefix="heliox-asr")
    for line in iter(requests.readline, b""):
        request = json.loads(line)
        audio = None
        size = int(request.pop("bytes", 0) or 0)
        if size:
            payload = requests.read(size)
            if len(payload) < size:
                return
            audio = np.frombuffer(bytearray(payload), dtype=request.pop("format"))  # writable, as the libraries expect
        pool.submit(answer, request, audio)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Heliox's local speech recognisers in a separate process")
    parser.add_argument("--serve", action="store_true", required=True)
    parser.add_argument("--parent-pid", type=int, default=0, help="end when this process (the daemon) is gone")
    args = parser.parse_args(argv)
    _no_crash_dialog()
    if args.parent_pid > 0:
        # The same watch as the voice worker's and Gnomon's: a killed daemon leaves no recogniser behind, even one
        # that is busy loading.
        from pilot.intelligence.gnomon_worker import watch_parent

        watch_parent(args.parent_pid, lambda: os._exit(0))
    requests, answers = _private_pipes()
    serve(requests, answers, Host().handle)
    os._exit(0)  # the daemon closed the pipe: a pass still running has nobody waiting for it


if __name__ == "__main__":  # pragma: no cover - exercised through the parent process
    raise SystemExit(main())
