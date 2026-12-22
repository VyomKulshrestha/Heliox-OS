"""A nearly full drive: a guess pauses a plan only when it takes the drive past the safe level, a file Heliox writes
is judged only by its measured size, and a measured addition still pauses."""

from __future__ import annotations

import pytest

from pilot.actions import Action, ActionPlan, ActionType, DownloadParams, FileParams
from pilot.config import PilotConfig
from pilot.security import risk_gate as risk_gate_module
from pilot.security.risk_gate import RiskGate
from pilot.security.risk_observation import OsSnapshot, TreeSize, VolumeUsage
from pilot.security.risk_safety import DISK_USAGE_RISK_WEIGHT

GIB = 1024**3
KIB = 1024


def _gate(monkeypatch, *, fraction: float, total: int, tree: TreeSize | None = None) -> RiskGate:
    snapshot = OsSnapshot(proc_count=100, disk_usage_fraction=fraction, memory_usage_fraction=0.5, disk_path="/sys")
    monkeypatch.setattr(risk_gate_module, "capture_os_snapshot", lambda: snapshot)
    gate = RiskGate(weights_path="/nonexistent.npz")
    volume = VolumeUsage(key="sys", root="C:\\", used=round(fraction * total), total=total)
    gate._volume_of = lambda path: volume
    if tree is not None:
        gate._measure_tree_size = lambda path, deadline: tree
    return gate


def _plan(*actions: Action) -> ActionPlan:
    return ActionPlan(actions=list(actions), raw_input="test")


def _write_from_earlier_output(path: str) -> Action:
    return Action(
        action_type=ActionType.FILE_WRITE,
        target=path,
        parameters=FileParams(path=path, content="{SUMMARY}"),
    )


def _download(url: str, output: str) -> Action:
    return Action(
        action_type=ActionType.DOWNLOAD_FILE,
        target=url,
        parameters=DownloadParams(url=url, output_path=output),
    )


def _disk_reasons(reasons: list[str]) -> list[str]:
    return [reason for reason in reasons if "disk usage" in reason or "past the safe level" in reason]


@pytest.mark.parametrize("fraction", [0.94, 0.96])
def test_saving_an_earlier_steps_output_is_never_paused_on_a_guess(monkeypatch, tmp_path, fraction):
    gate = _gate(monkeypatch, fraction=fraction, total=500 * GIB)
    risk, reasons = gate.evaluate_plan(_plan(_write_from_earlier_output(str(tmp_path / "notes.txt"))), PilotConfig())
    assert risk < DISK_USAGE_RISK_WEIGHT
    assert _disk_reasons(reasons) == []


def test_a_download_of_unknown_size_on_a_drive_already_past_the_line_is_not_paused(monkeypatch, tmp_path):
    gate = _gate(monkeypatch, fraction=0.96, total=500 * GIB)
    plan = _plan(_download("https://example.com/report.pdf", str(tmp_path / "report.pdf")))
    risk, reasons = gate.evaluate_plan(plan, PilotConfig())
    assert risk < DISK_USAGE_RISK_WEIGHT
    assert _disk_reasons(reasons) == []


def test_a_download_of_unknown_size_that_takes_the_drive_past_the_line_still_pauses(monkeypatch, tmp_path):
    gate = _gate(monkeypatch, fraction=0.94, total=500 * GIB)
    plan = _plan(_download("https://example.com/report.pdf", str(tmp_path / "report.pdf")))
    risk, reasons = gate.evaluate_plan(plan, PilotConfig())
    assert risk == pytest.approx(DISK_USAGE_RISK_WEIGHT)
    assert reasons[0] == "predicted disk usage 97% exceeds the safe threshold"


def test_a_measured_copy_larger_than_the_free_space_is_still_paused_with_the_same_words(monkeypatch, tmp_path):
    total = 1000 * GIB
    gate = _gate(
        monkeypatch,
        fraction=(total - 12 * GIB) / total,
        total=total,
        tree=TreeSize(bytes=41 * GIB, entries=900, complete=True, files=900),
    )
    source = tmp_path / "Footage"
    source.mkdir()
    copy = Action(
        action_type=ActionType.FILE_COPY,
        target=str(source),
        parameters=FileParams(path=str(source), destination=str(tmp_path / "backup"), recursive=True),
    )
    risk, reasons = gate.evaluate_plan(_plan(copy), PilotConfig())
    assert risk == pytest.approx(DISK_USAGE_RISK_WEIGHT)
    assert reasons[0] == "copying Footage (about 41 GB) needs more than the 12 GB free on C:"


def test_a_measured_600_kb_write_on_a_drive_at_96_percent_is_still_paused(monkeypatch, tmp_path):
    gate = _gate(monkeypatch, fraction=0.96, total=500 * GIB)
    path = tmp_path / "big.txt"
    write = Action(
        action_type=ActionType.FILE_WRITE,
        target=str(path),
        parameters=FileParams(path=str(path), content="x" * (600 * KIB)),
    )
    risk, reasons = gate.evaluate_plan(_plan(write), PilotConfig())
    assert risk == pytest.approx(DISK_USAGE_RISK_WEIGHT)
    assert reasons[0] == "writing big.txt (about 600 KB) would take C: from 96% to 96%, past the safe level of 95%"
    assert gate.last_evaluation["prediction_sources"] == ["size_estimate"]


def test_a_guessed_write_beside_a_measured_copy_that_does_not_fit_is_paused_for_the_copy(monkeypatch, tmp_path):
    total = 1000 * GIB
    gate = _gate(
        monkeypatch,
        fraction=(total - 12 * GIB) / total,
        total=total,
        tree=TreeSize(bytes=41 * GIB, entries=900, complete=True, files=900),
    )
    source = tmp_path / "Footage"
    source.mkdir()
    copy = Action(
        action_type=ActionType.FILE_COPY,
        target=str(source),
        parameters=FileParams(path=str(source), destination=str(tmp_path / "backup"), recursive=True),
    )
    plan = _plan(_write_from_earlier_output(str(tmp_path / "notes.txt")), copy)
    risk, reasons = gate.evaluate_plan(plan, PilotConfig())
    assert risk == pytest.approx(DISK_USAGE_RISK_WEIGHT)
    assert reasons[0] == "copying Footage (about 41 GB) needs more than the 12 GB free on C:"
    assert gate.last_evaluation["prediction_sources"] == ["size_estimate"]
