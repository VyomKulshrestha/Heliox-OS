"""What was learned about steps is known before the learner's model library is loaded (pilot.intelligence.early_learner):
the same scores as the learner's own, only from a saved state this installation signed, and never when plans were
checked since. Otherwise the risk gate asks, as before."""

from __future__ import annotations

import subprocess
import sys

import pytest

from pilot.intelligence import early_learner, learner_snapshot
from pilot.intelligence.experience import ExperienceEventType
from pilot.intelligence.learned_score import MINIMUM_PROMOTION_LABELS, MODEL_VERSION
from pilot.intelligence.online_learning import VerifiedOnlineLearner
from tests.test_learner_snapshot import ACTIONS, KEY, _event, _ledger_events

WHEN = "2026-05-20T10:00:00+00:00"


class _Ledger:
    def __init__(self, events) -> None:
        self.events = events

    async def list_events(self, *, event_type=None, after_sequence=0, limit=200, **_filters):
        wanted = [e for e in self.events if e.sequence > after_sequence and event_type in (None, e.event_type)]
        return wanted[:limit]


def _checked(sequence: int, source: str = "verifier"):
    return _event(sequence, ExperienceEventType.OUTCOME_VERIFIED, plan_id=f"q{sequence}", source=source, at=WHEN)


@pytest.fixture
async def saved(tmp_path):
    """A learner that has learned from 3,000 events, saved, with its ledger."""
    events = _ledger_events(3000)
    learner = VerifiedOnlineLearner(tmp_path / "state.json")
    for event in events:
        await learner.consume(event)
    await learner.save_snapshot(tmp_path / "snapshot.bin", KEY)
    return learner, events


async def _load(tmp_path, events, *, key=KEY, model_version=MODEL_VERSION):
    return await early_learner.load(
        _Ledger(events),
        state_path=tmp_path / "state.json",
        snapshot=tmp_path / "snapshot.bin",
        key=key,
        model_version=model_version,
    )


async def test_it_scores_every_step_as_the_learner_does(saved, tmp_path):
    learner, events = saved
    early = await _load(tmp_path, events)
    assert early.is_ready
    states = set()
    for action in (*ACTIONS, "file_delete"):
        for source in ("interactive", "scheduled"):
            for hour in (0, 9, 17):
                asked = {"action_type": action, "source": source, "occurred_at": f"2026-05-20T{hour:02d}:00:00+00:00"}
                its, theirs = early.score_transition(**asked), learner.score_transition(**asked)
                assert its.probability == pytest.approx(theirs.probability, abs=1e-9)
                assert (its.labels, its.state) == (theirs.labels, theirs.state)
                states.add(its.state)
    assert states == {"promoted", "candidate"}  # the comparison covered both


async def test_the_saved_state_still_loads_into_the_learner(saved, tmp_path):
    learner, _events = saved
    sequence, state = learner_snapshot.read(tmp_path / "snapshot.bin", KEY, model_version=MODEL_VERSION, reset_before=0)
    assert sequence == learner._cursor and state["_transitions"].labels == learner._transitions.labels


async def test_a_plan_checked_since_a_wrong_key_another_version_or_a_reset_leave_it_to_the_learner(saved, tmp_path):
    _learner, events = saved
    last = events[-1].sequence
    assert await _load(tmp_path, [*events, _checked(last + 1)]) is None
    assert await _load(tmp_path, [*events, _checked(last + 1, source="interactive")]) is not None  # no plan's check
    assert await _load(tmp_path, events, key=b"x" * 64) is None
    assert await _load(tmp_path, events, key=None) is None
    assert await _load(tmp_path, events, model_version="another") is None
    (tmp_path / "state.json").write_text('{"reset_before_sequence": 10}', encoding="utf-8")
    assert await _load(tmp_path, events) is None


async def test_a_changed_file_is_not_trusted(saved, tmp_path):
    _learner, events = saved
    path = tmp_path / "snapshot.bin"
    raw = path.read_bytes()
    path.write_bytes(raw.replace(b'"labels": ', b'"labels": 9', 1))
    assert path.read_bytes() != raw and await _load(tmp_path, events) is None


async def test_a_first_day_has_nothing_learned_that_could_count(tmp_path):
    few = [_checked(n) for n in range(1, MINIMUM_PROMOTION_LABELS)]
    early = await _load(tmp_path, few)
    score = early.score_transition(action_type="file_write", source="interactive")
    assert (score.probability, score.state) == (0.5, "candidate")
    assert await _load(tmp_path, [*few, _checked(MINIMUM_PROMOTION_LABELS)]) is None  # from here it could count


async def test_the_gate_does_not_ask_about_a_write_once_it_is_attached(tmp_path, monkeypatch):
    from pilot.config import PilotConfig
    from pilot.security.risk_gate import RiskGate
    from pilot.security.risk_observation import OsSnapshot
    from tests.test_learner_wait import _plan

    monkeypatch.setattr(
        "pilot.security.risk_gate.capture_os_snapshot",
        lambda: OsSnapshot(proc_count=100, disk_usage_fraction=0.5, memory_usage_fraction=0.5, disk_path="/"),
    )
    gate = RiskGate(weights_path="/nonexistent.npz")
    gate.set_online_learner(await _load(tmp_path, []))
    _risk, reasons = gate.evaluate_plan(_plan(), PilotConfig(), source="interactive")
    assert not any("still loading" in reason for reason in reasons)
    assert gate.status(enabled=True)["verified_online_transition"] is None


@pytest.mark.parametrize("fails", [False, True])
async def test_the_server_attaches_it_first_and_takes_it_back_if_the_learner_never_comes(tmp_path, monkeypatch, fails):
    from pilot import server as server_module
    from pilot.security.risk_gate import get_risk_gate
    from pilot.system.late_start import LearnerLoading
    from tests.test_late_start import _ready_server_with_nothing_started

    monkeypatch.setattr(server_module, "DATA_DIR", tmp_path)
    server, _called = _ready_server_with_nothing_started()
    placeholder = server._online_learning = LearnerLoading()
    ledger = server._experience_ledger = _Ledger([])
    ledger.subscribe = lambda _callback: None
    attached: list[object] = []
    gate = get_risk_gate()
    monkeypatch.setattr(gate, "_online_learner", placeholder)

    async def import_library(_name):
        attached.append(gate._online_learner)
        if fails:
            raise ImportError("no library")

    class _Stop(Exception):
        pass

    async def stop_here(*_args):
        raise _Stop

    monkeypatch.setattr(server_module, "import_off_loop", import_library)
    monkeypatch.setattr(server._late_parts(), "run", stop_here)
    with pytest.raises(_Stop):
        await server._after_ready()
    assert isinstance(attached[0], early_learner.EarlyLearner)
    assert isinstance(gate._online_learner, LearnerLoading if fails else VerifiedOnlineLearner)


def test_it_needs_no_model_library():
    heavy = "[name for name in ('river', 'scipy', 'pandas', 'sklearn') if name in sys.modules]"
    code = f"import sys, pilot.intelligence.early_learner; print({heavy})"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, env=None)
    assert done.stdout.strip() == "[]", done.stderr
