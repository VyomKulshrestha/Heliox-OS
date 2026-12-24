"""NVIDIA Parakeet TDT 0.6b v2 (int8, through sherpa-onnx) as the accurate final pass, on the CPU.

Measured on the owner's voice through a Bluetooth headset in hands-free mode (narrowband, quiet): it kept
"Monday, the twelfth of November at ten" where Whisper base heard "mildly" or "by me", in 0.6 to 0.7 s for a
six-second sentence. It never hears the made-up name "Heliox", so the wake phrase still comes from Whisper, run
alongside it (see merge_wake).

The model is about 640 MB once unpacked and is not shipped: put the folder
``sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8`` (encoder.int8.onnx, decoder.int8.onnx, joiner.int8.onnx,
tokens.txt; from the sherpa-onnx GitHub releases, tag asr-models) in ``<Heliox data>/models/``, or point
``voice.parakeet_model_dir`` at it, and set ``voice.final_pass = "parakeet"``. Without it Whisper stays the final
pass. sherpa-onnx runs in the recognisers' own process (pilot.system.asr_process), never in the daemon.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger("pilot.system.parakeet_asr")

MODEL_NAME = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
FILES = ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")
# What it says for a breath or a click between sentences, measured on the rehearsal's noise.
FILLERS = frozenset({"mm hmm", "mm", "hmm", "uh", "um", "kay", "uh huh", "so", "q"})


def model_dir(configured: str, data_dir: Path) -> Path:
    """Where the model is looked for: the configured folder, or ``<data_dir>/models/<MODEL_NAME>``."""
    return Path(configured).expanduser() if configured.strip() else data_dir / "models" / MODEL_NAME


def missing_files(folder: Path) -> list[str]:
    return [name for name in FILES if not (folder / name).is_file()]


def is_filler(text: str) -> bool:
    words = " ".join(re.findall(r"[a-z]+", text.casefold().replace("-", " ")))
    return not words or words in FILLERS


def merge_wake(whisper_text: str, parakeet_text: str, wake_prefix: Any) -> str:
    """Parakeet's words, with the wake phrase taken from Whisper.

    Whisper (with Heliox's vocabulary prompt) finds "Heliox" where Parakeet writes "Dear works" or "Here it was",
    while Parakeet gets the rest right ("Monday, the twelfth of November at ten"). When Whisper heard the wake
    phrase, Parakeet's words before the first word of Whisper's command are its mishearing of that phrase and are
    replaced by it. If the two cannot be lined up, the wake phrase is put in front of Parakeet's words.
    """
    parakeet_text = parakeet_text.strip()
    if not whisper_text.strip() and len(parakeet_text.split()) <= 2:
        # Whisper, which drops what it rates as not speech, heard nothing: a lone "Okay." or "Wait." from Parakeet
        # on the noise between sentences is not the person (measured on the rehearsal).
        return ""
    heard = wake_prefix(whisper_text)
    if not heard:
        return parakeet_text or whisper_text.strip()
    command = _without_wake(whisper_text[len(heard) :], wake_prefix)
    first = re.findall(r"[a-z']+", command.casefold())[:1]
    words = _without_wake(parakeet_text, wake_prefix).split()

    def stem(word: str) -> str:
        return re.sub(r"[^a-z']", "", word.casefold()).split("'")[0]  # "what's" lines up with "what"

    plain = [stem(word) for word in words]
    if first and stem(first[0]) in plain[:5]:
        rest = " ".join(words[plain.index(stem(first[0])) :])
        return f"{heard}, {rest}"
    if not command:
        return heard
    if words and plain[0] in _LEADS:
        words = words[1:]  # Parakeet kept the "Hey" of the wake phrase and lost the name: it is in ``heard`` already
    # The two cannot be lined up: keep Parakeet's words, which carry the dates and numbers, after the wake phrase.
    return f"{heard}, {' '.join(words)}" if words else whisper_text.strip()


_LEADS = frozenset({"hey", "hi", "okay", "ok", "hello"})


def _without_wake(text: str, wake_prefix: Any) -> str:
    """``text`` without a wake phrase (or a recogniser's spelling of one) at its start, so the merged sentence holds
    it once: "Hey Heliox, Hey Heliocs, undo that" sent an undo to the planner with the phrase twice."""
    text = text.lstrip(" \t,.:;!?-").rstrip()
    for _ in range(2):
        prefix = wake_prefix(text)
        if not prefix:
            break
        text = text[len(prefix) :].lstrip(" \t,.:;!?-")
    return text


def parakeet_threads(cores: int | None = None) -> int:
    """Half the cores the system reports, at most 4, at least 1. Measured 12 November on this laptop (24 logical
    cores, the machine 60 to 98 % busy with other work, so the times are relative): a pass on 2 s of speech took 0.62 s
    with 2 threads, 0.47 s with 4 and 0.60 s with 8, so more than 4 buys nothing; and while it ran, a Kokoro head took
    3.0 s with Parakeet on 2 threads, 8.0 s on 4 and 49 s on 8 (its threads spin while they wait and starve the voice),
    so the other half stays free for the turn detector and the voice. On a 4-core machine: 2."""
    cores = cores if cores is not None else (os.cpu_count() or 2)
    return max(1, min(4, cores // 2))


PARAKEET_GPU_BYTES = 1200 * 1024 * 1024  # the int8 0.6B transducer and a sentence's activations, on the card


def choose_provider(check: Any = None) -> tuple[str, str]:
    """("cuda" | "cpu", why) for Parakeet, before it loads. The card only when the GPU arbiter offers it and the
    installed sherpa-onnx is its CUDA build (PyPI's is CPU-only: then it is "not installed", never a fault)."""
    from pilot.system import gpu_paths

    if check is None:
        from pilot.system.gpu_arbiter import Needs, arbiter

        def check() -> Any:
            # Without the CUDA build of sherpa-onnx Parakeet never runs on the card: finding it held by the voice is
            # then no reason for the voice to give it up (a live run on 24 November released the idle voice so).
            return arbiter().check(
                "parakeet",
                Needs(gpu_bytes=PARAKEET_GPU_BYTES, default_device_only=True),
                would_use=gpu_paths.sherpa_onnx_cuda(),
            )

    decision = check()
    if getattr(decision, "kind", "") != "nvidia":
        return "cpu", "On the processor: no NVIDIA graphics card."
    if not gpu_paths.sherpa_onnx_cuda():
        gpu_paths.note_not_installed("parakeet", "the CUDA build of sherpa-onnx")
        return "cpu", gpu_paths.on_processor_because_missing("the CUDA build of sherpa-onnx")
    if not decision.use_gpu:
        return "cpu", f"On the processor: {decision.reason or 'the graphics card is not available.'}"
    return "cuda", "On the graphics card."


class ParakeetTranscriber:
    """Loads the model on first use (about 4 s) and keeps it; safe to call from worker threads."""

    def __init__(self, folder: Path, threads: int | None = None, provider: str = "cpu", reason: str = "") -> None:
        self.folder = folder
        self.threads = threads or parakeet_threads()
        # Where it runs ("cpu" or "cuda") and why, for the model health status (choose_provider).
        self.provider = provider
        self.device_reason = reason
        self.on_gpu_fault: Any = None  # callable(component, message): the GPU arbiter's record_fault
        self._recognizer: Any = None
        self._lock = threading.Lock()
        self.error = ""

    @property
    def available(self) -> bool:
        return not missing_files(self.folder)

    def load(self) -> bool:
        from pilot.system import asr_process

        with self._lock:
            if self.provider != "cpu" and asr_process.recognisers().card_failed:
                self._recognizer, self.provider, self.device_reason = None, "cpu", asr_process.CARD_REASON
            if self._recognizer is not None:
                return True
            missing = missing_files(self.folder)
            if missing:
                self.error = f"Parakeet model files missing in {self.folder}: {', '.join(missing)}"
                return False
            try:
                self._recognizer = self._open(asr_process.sherpa_onnx)
                self.error = ""
                # One decode of silence: the first real sentence otherwise pays for the runtime's first-run setup.
                import numpy as np

                warm = self._recognizer.create_stream()
                warm.accept_waveform(16000, np.zeros(16000, dtype=np.float32))
                self._recognizer.decode_stream(warm)
                logger.info("Parakeet final pass ready (%s)", self.folder)
                return True
            except Exception as error:
                self.error = f"{type(error).__name__}: {error}"[:200]
                logger.warning("Parakeet final pass unavailable: %s", self.error)
                return False

    def _open(self, sherpa_onnx: Any) -> Any:
        def build(provider: str) -> Any:
            return sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=str(self.folder / "encoder.int8.onnx"),
                decoder=str(self.folder / "decoder.int8.onnx"),
                joiner=str(self.folder / "joiner.int8.onnx"),
                tokens=str(self.folder / "tokens.txt"),
                model_type="nemo_transducer",
                num_threads=self.threads,
                provider=provider,
            )

        if self.provider == "cpu":
            return build("cpu")
        try:
            return build(self.provider)
        except Exception as error:
            from pilot.system import gpu_paths

            missing = gpu_paths.missing_library(str(error))
            if missing:
                gpu_paths.note_not_installed("parakeet", missing)
                self.device_reason = gpu_paths.on_processor_because_missing(missing)
            else:
                if self.on_gpu_fault is not None:
                    with contextlib.suppress(Exception):
                        self.on_gpu_fault("parakeet", f"Parakeet: {str(error)[:200]}")
                self.device_reason = "On the processor: the graphics card failed for Parakeet this session."
            self.provider = "cpu"
            return build("cpu")

    def transcribe(self, samples: Any) -> str:
        """Text for one utterance (16 kHz mono float32); "" for a filler or when the model cannot load."""
        if not self.load():
            return ""
        import numpy as np

        stream = self._recognizer.create_stream()
        stream.accept_waveform(16000, np.asarray(samples, dtype=np.float32))
        self._recognizer.decode_stream(stream)
        text = str(stream.result.text).strip()
        return "" if is_filler(text) else text
