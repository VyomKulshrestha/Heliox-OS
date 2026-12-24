"""What the learner knows about steps, ready before the learner is.

The learner (``pilot.intelligence.online_learning``) is built on river, whose import brings in scipy, pandas and
scikit-learn: 5 to 9 seconds of processor time on a busy computer, before one learned event is read. Until it had
loaded, the risk gate asked for approval before every step, a plain write included. What the gate needs from it is
small, though: how often an earlier step of that kind did not turn out as asked. So the learner's saved state carries,
in its signed header, the few numbers that answer (``summary``), and ``load`` reads them without river:

- a saved state that is signed by this installation's key, for this learner version and reset point, with no checked
  plan after it in the ledger: ``EarlyLearner`` scores a step exactly as the learner saved there would;
- no saved state, and fewer checked plans in the ledger than the learner needs before it says anything at all (a first
  day): there is nothing learned that could count;
- anything else (another key, an older saved state, plans checked since it): None, and the gate asks as before.

It decides nothing else, learns nothing, and the learner takes its place once it is loaded.
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pilot.intelligence.experience import ExperienceEventType, ExperienceLedger
from pilot.intelligence.learned_score import MINIMUM_PROMOTION_LABELS, bounded_score, safe_bucket, step_features
from pilot.intelligence.learner_snapshot import SnapshotRefused, header_of

LOOK_BACK = 200  # the latest events of the ledger that are read for a checked plan


def summary(transitions: Any) -> dict[str, Any]:
    """The step model of a learner as plain numbers: its weights, and how many plans stand behind each kind of step
    from each source."""
    support: dict[str, set[str]] = {}
    for sample in transitions.samples:
        action = next((name for name in sample.features if name.startswith("action=")), "")
        source = next((name for name in sample.features if name.startswith("source=")), "")
        support.setdefault(f"{action}|{source}", set()).add(sample.group_id)
    return {
        "labels": transitions.labels,
        "weights": {str(name): float(weight) for name, weight in transitions.model.weights.items()},
        "intercept": float(transitions.model.intercept),
        "support": {pair: len(groups) for pair, groups in support.items()},
    }


@dataclass(frozen=True)
class EarlyLearner:
    """Stands in for the learner in the risk gate. Nothing learned when built with no values."""

    labels: int = 0
    weights: Mapping[str, float] = field(default_factory=dict)
    intercept: float = 0.0
    support: Mapping[str, int] = field(default_factory=dict)

    is_ready = True

    def status(self) -> dict[str, Any]:
        return {"enabled": True, "loading": True, "suggestions": None, "transitions": None}

    def score_transition(self, *, action_type: str, source: str = "interactive", occurred_at: str = "") -> Any:
        plans = int(self.support.get(f"action={safe_bucket(action_type)}|source={safe_bucket(source)}", 0))
        if plans < MINIMUM_PROMOTION_LABELS:
            return SimpleNamespace(probability=0.5, labels=plans, state="candidate")
        features = step_features(action_type=action_type, source=source, occurred_at=occurred_at)
        value = sum(self.weights.get(name, 0.0) * amount for name, amount in features.items()) + self.intercept
        probability, state = bounded_score(1.0 / (1.0 + math.exp(-max(-60.0, min(60.0, value)))), self.labels)
        return SimpleNamespace(probability=probability, labels=plans, state=state)


def _saved(snapshot: Path, key: bytes, model_version: str, reset_before: int) -> tuple[int, EarlyLearner] | None:
    try:
        header = header_of(snapshot, key)
        early = header["early"]
        if header["model_version"] != model_version or header["reset_before_sequence"] != reset_before:
            return None
        learner = EarlyLearner(
            labels=int(early["labels"]),
            weights={str(name): float(weight) for name, weight in early["weights"].items()},
            intercept=float(early["intercept"]),
            support={str(pair): int(count) for pair, count in early["support"].items()},
        )
        return int(header["sequence"]), learner
    except (SnapshotRefused, KeyError, TypeError, ValueError, AttributeError):
        return None


def _reset_before(state_path: Path) -> int:
    try:
        return max(0, int(json.loads(state_path.read_text(encoding="utf-8")).get("reset_before_sequence", 0)))
    except (OSError, TypeError, ValueError, AttributeError):
        return 0


async def load(
    ledger: ExperienceLedger, *, state_path: Path, snapshot: Path, key: bytes | None, model_version: str
) -> EarlyLearner | None:
    """What can be known now, or None when only the learner itself can tell (see the module's text)."""
    reset_before = await asyncio.to_thread(_reset_before, state_path)
    saved = await asyncio.to_thread(_saved, snapshot, key, model_version, reset_before) if key is not None else None
    after, learner = saved if saved is not None else (reset_before, EarlyLearner())
    events = await ledger.list_events(
        event_type=ExperienceEventType.OUTCOME_VERIFIED, after_sequence=after, limit=LOOK_BACK
    )
    checked = sum(event.source == "verifier" for event in events)
    allowed = 0 if saved is not None else MINIMUM_PROMOTION_LABELS - 1
    return learner if checked <= allowed and len(events) < LOOK_BACK else None


__all__ = ["EarlyLearner", "load", "summary"]
