"""The local voice's PyTorch bound: PyTorch 2.16 has no torch.jit.script, which curated-transformers applies when
spaCy imports it as Kokoro loads, so the voice extra keeps PyTorch below 2.16 (daemon/pyproject.toml). Every place
that installs PyTorch for the voice keeps the same bound, and a voice that still meets an incompatible PyTorch says
so in plain words, once, while the system voice speaks.

Files are read as text; the pipeline is a stand-in, so nothing here imports PyTorch, Kokoro or spaCy.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pilot.system import kokoro_tts, speech_budget
from pilot.system.local_tts_worker import LocalTTSUnavailable
from tests.test_local_voice_lifecycle import FakeClock, FakeWorker, Spawner, _manager

DAEMON = Path(__file__).resolve().parents[1]
ROOT = DAEMON.parent
WORKFLOWS = ROOT / ".github" / "workflows"
INCOMPATIBLE = AttributeError("module 'torch.jit' has no attribute 'script'")


def _extras() -> dict[str, list[str]]:
    with open(DAEMON / "pyproject.toml", "rb") as handle:
        return tomllib.load(handle)["project"]["optional-dependencies"]


def _torch_bound() -> str:
    found = [r for r in _extras()["voice"] if re.match(r"torch\b", r)]
    assert len(found) == 1, found
    return found[0]


def test_the_voice_extra_keeps_pytorch_below_2_16_without_pinning_a_build():
    assert _torch_bound() == "torch<2.16"  # an upper bound only: each system still gets its own build
    assert "pilot-daemon[voice]" in _extras()["voice-gpu"]  # Voice on the graphics card inherits it


def test_every_workflow_that_installs_pytorch_for_the_voice_uses_the_same_bound():
    bound = _torch_bound()
    checked = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        lines = path.read_text(encoding="utf-8").splitlines()
        if not any(re.search(r"pip install .*\.\[[^\]]*voice", line) for line in lines):
            continue
        torch_lines = [line for line in lines if re.search(r"pip install .*\btorch\b", line)]
        for line in torch_lines:
            assert f'"{bound}"' in line, f"{path.name}: {line.strip()}"
        checked.append(path.name)
    assert {"voice-memory.yml", "conversation-timing.yml", "hearing-soak.yml", "voice-languages.yml"} <= set(checked)


def test_the_linux_processor_build_first_run_installs_is_inside_the_bound():
    data = json.loads((ROOT / "tauri-app" / "src-tauri" / "setup" / "python-versions.json").read_text("utf-8"))
    version = tuple(int(part) for part in data["linux_torch_cpu"]["version"].split(".")[:2])
    assert version < (2, 16)


def test_the_sentence_for_an_incompatible_pytorch_names_the_repair():
    reason = f"{type(INCOMPATIBLE).__name__}: {INCOMPATIBLE}"
    assert speech_budget.unavailable_sentence(reason) == speech_budget.TORCH_MISMATCH
    assert "Install or repair next to Voice" in speech_budget.TORCH_MISMATCH
    assert speech_budget.unavailable_sentence("RuntimeError: voice weights are damaged") == speech_budget.VOICE_FAILED


@pytest.mark.asyncio
async def test_a_pipeline_that_meets_an_incompatible_pytorch_says_so_once_and_the_system_voice_speaks(monkeypatch):
    module = ModuleType("kokoro")
    module.KPipeline = MagicMock(side_effect=INCOMPATIBLE)  # what Kokoro's pipeline raised with PyTorch 2.16
    monkeypatch.setattr(kokoro_tts, "_device", "auto")
    kokoro_tts._pipeline_cache.clear()
    with patch.dict(sys.modules, {"kokoro": module}), pytest.raises(AttributeError) as raised:
        kokoro_tts._get_pipeline()
    kokoro_tts._pipeline_cache.clear()
    # The worker answers a failed load with the error's type and text (local_tts_worker._serve).
    reply = {"status": "error", "error": f"{type(raised.value).__name__}: {raised.value}"}
    clock = FakeClock()
    spawner = Spawner(FakeWorker(load_reply=(json.dumps(reply) + "\n").encode()))
    manager = _manager(spawner, clock)
    said: list[tuple[str, dict]] = []

    async def on_status(status: str, data: dict) -> None:
        said.append((status, data))

    manager.on_status = on_status
    monkeypatch.setattr("pilot.system.local_tts_worker.LOAD_GRACE_SECONDS", 60.0)
    for _ in range(3):  # three sentences: each goes to the system voice at once
        with pytest.raises(LocalTTSUnavailable):
            await manager.speak("kokoro_tts", "Hello.", "af_heart", None, AsyncMock())

    assert len(spawner.calls) == 1  # the failed load is not tried again for every sentence
    assert [d["message"] for s, d in said if s == "voice_unavailable"] == [speech_budget.TORCH_MISMATCH]
    await manager.shutdown()
