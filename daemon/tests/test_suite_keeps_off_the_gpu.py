"""The suite neither needs nor disturbs the graphics card of the person running it, and loads no model from their
Hugging Face cache (tests/conftest.py)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from pilot.system.local_tts_worker import cuda_hidden


@pytest.mark.skipif(os.environ.get("HELIOX_TEST_GPU") == "1", reason="the card was asked for on purpose")
def test_every_card_is_hidden_here_and_in_every_process_a_test_starts():
    assert os.environ["CUDA_VISIBLE_DEVICES"] == "-1" and cuda_hidden()
    child = subprocess.run(
        [sys.executable, "-c", "import os; print(repr(os.environ.get('CUDA_VISIBLE_DEVICES')))"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert child.stdout.strip() == "'-1'"


@pytest.mark.skipif(os.environ.get("HELIOX_REAL_VOICE_MODELS") == "1", reason="the real models were asked for")
def test_the_hugging_face_cache_is_the_session_folder_and_offline():
    session = Path(os.environ["HELIOX_TEST_ROOT"]).resolve()
    assert session in Path(os.environ["HF_HOME"]).resolve().parents
    assert os.environ["HF_HUB_OFFLINE"] == "1"
    for name in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "TRANSFORMERS_CACHE", "SENTENCE_TRANSFORMERS_HOME"):
        assert name not in os.environ


@pytest.mark.skipif(os.environ.get("HELIOX_TEST_GPU") == "1", reason="the card was asked for on purpose")
def test_the_shared_gpu_arbiter_reads_a_machine_without_an_nvidia_driver():
    """nvidia-smi reads the card whatever CUDA_VISIBLE_DEVICES says: the arbiter the tests share never runs it, so on
    a machine with an NVIDIA card it reads no card at all."""
    from pilot.system import gpu_arbiter

    reading = gpu_arbiter.arbiter().reading(fresh=True)
    assert reading.kind in ("cpu", "apple") and reading.gpus == ()


def test_the_local_voice_worker_is_refused_counted_and_fails_the_test_that_starts_it(request):
    from pilot.system import local_tts_worker

    guard = next(m for m in list(sys.modules.values()) if hasattr(m, "_voice_refused") and hasattr(m, "_voice_test"))
    with pytest.raises(OSError, match="VOICE-GUARD"):
        local_tts_worker.manager()._spawn("kokoro_tts", "cpu")
    assert guard._voice_refused.pop(request.node.nodeid) == ["kokoro_tts on cpu"]  # counted; taken back here only


@pytest.mark.skipif(os.environ.get("HELIOX_REAL_VOICE_MODELS") == "1", reason="the real models were asked for")
def test_no_speech_model_library_can_be_imported():
    for name in ("faster_whisper", "whisper", "kokoro", "pocket_tts", "sherpa_onnx"):
        with pytest.raises(ImportError):
            __import__(name)
