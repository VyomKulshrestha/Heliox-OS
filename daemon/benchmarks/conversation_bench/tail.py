"""The slow end of a set of turn times: the 90th percentile, and the fewest turns it is given for (pure).

p90 is the nearest-rank one: with the times in order, the one that 90 % of the turns were no slower than, so it is
always a time that was measured. Under P90_MIN_TURNS turns it is not given. With 10 turns only one lies beyond it, so
one odd turn (a cold cache, a slow answer from the provider) would set the figure it is meant to stand beside; with 20
turns two lie beyond it, and no single turn can.
"""

from __future__ import annotations

import math

P90_MIN_TURNS = 20


def p90(values: list[float]) -> float | None:
    """The 90th percentile of ``values``, or None for fewer than P90_MIN_TURNS of them."""
    if len(values) < P90_MIN_TURNS:
        return None
    return sorted(values)[math.ceil(0.9 * len(values)) - 1]


def p90_text(value: float | None, turns: int, unit: str = "s") -> str:
    """How a table shows it: the time, "never" for turns that made no sound, or why there is none."""
    if value is None:
        return f"- ({turns} of {P90_MIN_TURNS} turns)"
    return "never" if value == float("inf") else f"{value:.2f} {unit}".strip()
