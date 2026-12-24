"""How a learned step or suggestion is described and scored: the part of the online learner that needs no model
library, so what it learned can be read before that library is loaded (``pilot.intelligence.early_learner``)."""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone

MODEL_VERSION = "verified-online-v2"
MINIMUM_PROMOTION_LABELS = 6


def parse_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        parsed = datetime.now(timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def safe_bucket(value: object, *, fallback: str = "unknown") -> str:
    normalized = re.sub(r"[^a-z0-9._-]+", "_", str(value).strip().lower()).strip("_")
    return normalized[:64] or fallback


def time_features(occurred_at: str) -> dict[str, float]:
    moment = parse_time(occurred_at)
    hour_angle = 2.0 * math.pi * moment.hour / 24.0
    day_angle = 2.0 * math.pi * moment.weekday() / 7.0
    return {
        "hour_sin": math.sin(hour_angle),
        "hour_cos": math.cos(hour_angle),
        "day_sin": math.sin(day_angle),
        "day_cos": math.cos(day_angle),
    }


def step_features(*, action_type: str, source: str, occurred_at: str) -> dict[str, float]:
    features = time_features(occurred_at)
    features[f"action={safe_bucket(action_type)}"] = 1.0
    features[f"source={safe_bucket(source)}"] = 1.0
    return features


def bounded_score(probability: float, labels: int) -> tuple[float, str]:
    """(probability, state) as it may be used: pulled towards even with few labels, and "promoted" only when it says
    something."""
    if labels < MINIMUM_PROMOTION_LABELS:
        return 0.5, "candidate"
    bounded = 0.5 + (probability - 0.5) * min(1.0, labels / 10.0)
    state = "promoted" if abs(bounded - 0.5) >= 0.08 else "candidate"
    return max(0.05, min(0.95, bounded)), state


__all__ = [
    "MINIMUM_PROMOTION_LABELS", "MODEL_VERSION", "bounded_score", "parse_time", "safe_bucket", "step_features",
    "time_features",
]  # fmt: skip
