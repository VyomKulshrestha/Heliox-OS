"""The learner attached to the process-wide risk gate, put back as it was."""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator


def _gate():
    # Never imported here: a test that does not use the gate does not pay for loading it.
    return getattr(sys.modules.get("pilot.security.risk_gate"), "_gate", None)


@contextlib.contextmanager
def gate_learner_restored() -> Iterator[None]:
    """A daemon started in a test attaches its learner to the process's one risk gate. After the block the gate has
    the learner it had before, or none when there was no gate yet."""
    before = getattr(_gate(), "_online_learner", None)
    try:
        yield
    finally:
        gate = _gate()
        if gate is not None:
            gate._online_learner = before
