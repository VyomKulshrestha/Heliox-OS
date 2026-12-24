"""What one test's daemon learned never pauses a plan of the next test (tests/conftest.py uses this around both)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from pilot.security import risk_gate
from tests.gate_learner import gate_learner_restored


@pytest.fixture(autouse=True)
def _a_gate_of_its_own(monkeypatch):
    monkeypatch.setattr(risk_gate, "_gate", None)


def test_a_learner_attached_inside_is_gone_afterwards():
    with gate_learner_restored():  # the gate itself is made inside, as by the first daemon of a run
        risk_gate.get_risk_gate().set_online_learner(SimpleNamespace(name="a test's daemon"))
    assert risk_gate.get_risk_gate()._online_learner is None


def test_the_learner_of_a_daemon_the_file_shares_stays_for_the_file():
    shared = SimpleNamespace(name="shared")
    risk_gate.get_risk_gate().set_online_learner(shared)
    with pytest.raises(RuntimeError), gate_learner_restored():
        risk_gate.get_risk_gate().set_online_learner(SimpleNamespace(name="one test's own"))
        raise RuntimeError("the test failed")
    assert risk_gate.get_risk_gate()._online_learner is shared
