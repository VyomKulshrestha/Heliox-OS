"""What one task costs in model charges: measured while it runs, estimated only from earlier tasks, capped by the person.

``RequestCost`` is one request's running total: planning, reviews, steps, repairs and what Heliox learns afterwards.
The request that is running is in ``current_request``; ``BudgetTracker.record_usage`` adds every call to it, so every
model call made on the request's behalf counts, whoever makes it.

What a person is told (``cost_view``) is one of these, never a guess:

- what the request has spent so far, measured;
- what running the plan cost in earlier tasks on this computer, from the 10th to the 90th percentile, when at least
  ``MIN_RECORDS`` finished tasks used the same models and had the same number of steps that call a model. Each record
  keeps the total when the plan was ready and when it started, so the range covers exactly what is still to come;
- that the model runs on this computer, that a subscription's own limits apply, or that the price is not known.

The cap: when a request's spend reaches ``cap_usd``, no further model call goes out for it (``BudgetTracker.
hold_at_cap``). Only ``RequestCost.set_cap`` changes the cap, and only the window's handlers call it.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
from collections.abc import Iterator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

MIN_RECORDS = 5  # fewer earlier tasks than this give no range
MAX_RECORDS = 200  # the most recent ones only
MAX_CAP_USD = 1000.0

CAP_QUESTION_PREFIX = "cost-"  # the plan_id of the question a reached cap asks
PAUSE_OPENING = "This task reached its limit of "


@dataclass
class RequestCost:
    """One request's model spend. Shared by every task the request starts (context variables copy the reference)."""

    task_id: str
    models: str = ""  # which planner and talk models it uses; records are compared only within the same ones
    background: bool = False
    cap_usd: float = 0.0  # 0: no cap
    cap_by_person: bool = False  # set for this task at the window, not taken from the setting
    usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    estimated: bool = False  # a call ended without the provider's own usage, so part of ``usd`` is estimated
    unpriced: set[str] = field(default_factory=set)
    planned: bool = False
    model_steps: int = 0
    plans: int = 0
    stopped: bool = False
    pauses: list[dict[str, Any]] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def go_on_from(self, asked: RequestCost) -> None:
        """This request carries out the answer to a question ``asked`` ended with: what planning cost there is part of
        the same task, on its cards, against its cap and in its receipt."""
        self.usd, self.calls, self.estimated = asked.usd, asked.calls, asked.estimated
        self.input_tokens, self.output_tokens = asked.input_tokens, asked.output_tokens
        self.unpriced = set(asked.unpriced)

    @property
    def at_cap(self) -> bool:
        return self.cap_usd > 0 and self.usd >= self.cap_usd

    def set_cap(self, usd: float | None) -> str:
        """The person's cap for this task (None or 0: no cap). Returns why it was refused, or ""."""
        if usd is None or usd == 0:
            self.cap_usd, self.cap_by_person = 0.0, True
            return ""
        if isinstance(usd, bool) or not isinstance(usd, int | float) or not math.isfinite(usd) or usd < 0:
            return "The limit must be an amount in dollars."
        if usd > MAX_CAP_USD:
            return f"The limit can be at most {usd_text(MAX_CAP_USD)}."
        if usd <= self.usd:
            return f"This task has already used {usd_text(self.usd)}, so the limit must be higher."
        self.cap_usd, self.cap_by_person = float(usd), True
        return ""


current_request: ContextVar[RequestCost | None] = ContextVar("heliox_request_cost", default=None)
# True where nobody can be asked: work with a time limit of its own, or work after the reply. A call that would pass
# the cap there is not made.
_refuse_at_cap: ContextVar[bool] = ContextVar("heliox_refuse_at_cap", default=False)


@contextlib.contextmanager
def request_cost_scope(request: RequestCost) -> Iterator[RequestCost]:
    token = current_request.set(request)
    try:
        yield request
    finally:
        current_request.reset(token)


@contextlib.contextmanager
def refused_at_cap() -> Iterator[None]:
    """Model calls made, and tasks started, inside this block never open the question: at the cap they are refused."""
    token = _refuse_at_cap.set(True)
    try:
        yield
    finally:
        _refuse_at_cap.reset(token)


def refuses_at_cap() -> bool:
    return _refuse_at_cap.get()


# ---------------------------------------------------------------------- which models, and whether they have a price


def price_known(provider: str, model: str) -> bool:
    from pilot.models import prices

    if provider.startswith("subscription"):
        return False
    if provider == "claude":
        from pilot.models.budget_tracker import claude_price_for

        return claude_price_for(model)[1]
    return prices.price_for(provider, model)[1]


def _planner(model: Any) -> tuple[str, str]:
    """(provider as the budget books it, model name)."""
    provider = str(getattr(model, "provider", "") or "")
    if provider == "cloud":
        from pilot.models.cloud import DEFAULT_MODELS

        cloud = str(getattr(model, "cloud_provider", "") or "")
        return cloud, str(getattr(model, "cloud_model", "") or DEFAULT_MODELS.get(cloud, ""))
    if provider == "subscription":
        return f"subscription:{model.subscription_provider}", str(model.subscription_model or "cli-default")
    return provider, str(getattr(model, "ollama_model", "") or "")


def models_key(config: Any) -> str:
    """The planner's and the talk model's names: a change of either starts a new set of records, because every call is
    costed at its own model's price."""
    from pilot.models.catalog import fast_model_name

    provider, name = _planner(config.model)
    talk = "" if provider.startswith("subscription") else fast_model_name(config, provider)
    return f"{provider}|{name}|{talk}"


def billing(config: Any) -> str:
    """How the person's model is paid for: "local", "subscription", "priced" or "unpriced"."""
    provider, name = _planner(config.model)
    if provider.startswith("subscription"):
        return "subscription"
    if provider in ("ollama", "local"):
        from pilot.models.model_place import model_on_this_computer

        return "local" if model_on_this_computer(config.model) else "unpriced"
    return "priced" if price_known(provider, name) else "unpriced"


def can_cap(config: Any) -> bool:
    """A dollar limit means something only where calls are booked in dollars: a cloud provider."""
    return str(getattr(config.model, "provider", "") or "") == "cloud"


def model_steps(actions: Sequence[Any]) -> int:
    """How many steps call a model when they run as planned (a failed step's repair is not a step of the plan)."""
    count = 0
    for action in actions:
        kind = getattr(getattr(action, "action_type", ""), "value", "")
        if kind == "code_generate_and_run" or getattr(getattr(action, "parameters", None), "llm_contextual", False):
            count += 1
    return count


# ---------------------------------------------------------------------- the range


def percentile(values: Sequence[float], share: float) -> float:
    """The value ``share`` of the way through the sorted values, between two of them in proportion."""
    ordered = sorted(values)
    place = (len(ordered) - 1) * share
    low = math.floor(place)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (place - low)


def cost_range(earlier: Sequence[float]) -> tuple[float, float] | None:
    if len(earlier) < MIN_RECORDS:
        return None
    return percentile(earlier, 0.1), percentile(earlier, 0.9)


# ---------------------------------------------------------------------- the words


SMALLEST_SHOWN = 0.0001


def usd_text(value: float) -> str:
    """Every amount this feature shows or says: "$0.50", "$0.035", "$1.25". Two or three decimals from a cent up, and
    a fourth below a cent, so a small charge does not read as nothing (``usdText`` in the window does the same)."""
    if 0 < value < SMALLEST_SHOWN:
        return "less than $0.0001"
    whole, _, cents = f"{value:.{3 if value >= 0.01 else 4}f}".partition(".")
    return f"${whole}.{cents.rstrip('0').ljust(2, '0')}"


def _range_text(low: float, high: float) -> str:
    """A range of amounts, never with an end that reads as nothing: "$0.024 to $0.056", "about $0.024", "up to
    $0.0003"."""
    if high < SMALLEST_SHOWN:
        return f"less than {usd_text(SMALLEST_SHOWN)}"
    if low < SMALLEST_SHOWN:
        return f"up to {usd_text(high)}"
    low_text, high_text = usd_text(low), usd_text(high)
    return f"about {high_text}" if low_text == high_text else f"{low_text} to {high_text}"


def tokens_text(request: RequestCost) -> str:
    return f"{request.input_tokens:,} tokens in and {request.output_tokens:,} out"


def _spent(request: RequestCost) -> str:
    if not request.calls:
        return "No model calls so far."
    if request.estimated:
        return f"Spent so far: about {usd_text(request.usd)}."
    return f"Spent so far: {usd_text(request.usd)}."


def cost_view(
    config: Any,
    request: RequestCost,
    earlier: Sequence[float] = (),
    *,
    starting: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """What the plan card (``starting`` False) and the approval card (True) show. ``earlier``: what comparable tasks
    spent from this same point to their end."""
    kind = billing(config)
    if kind == "priced" and request.unpriced:
        kind = "unpriced"
    view: dict[str, Any] = {
        "task_id": request.task_id,
        "kind": kind,
        "spent_usd": round(request.usd, 6),
        "input_tokens": request.input_tokens,
        "output_tokens": request.output_tokens,
        "can_cap": can_cap(config) and not request.background and not dry_run,
        "cap_usd": request.cap_usd or None,
        "earlier_tasks": len(earlier),
    }
    details: list[str] = []
    if kind == "local":
        line = "No model charge: the model runs on this computer."
    elif kind == "subscription":
        line = "This counts against your subscription's own limits. Heliox has no price for it."
    elif kind == "unpriced":
        used = f"This request has used {tokens_text(request)}." if request.calls else "No model calls so far."
        line = f"The price of this model is not known to Heliox. {used}"
        if view["can_cap"]:
            details.append(
                "For a limit, Heliox counts a model without a known price at its provider's highest known "
                "price, so the limit is reached early rather than late."
            )
    else:
        found = None if request.background or request.plans > 1 else cost_range(earlier)
        line = _spent(request)
        details.append(
            f"Spent so far covers {request.calls} model {'call' if request.calls == 1 else 'calls'} "
            f"({tokens_text(request)}), at the provider's price for each model."
        )
        if request.estimated:
            details.append(
                "Part of it is estimated: a call ended before the provider reported its use, so Heliox counted that "
                "one itself."
            )
        if dry_run:
            line += " Running this makes no further model calls."
        elif request.background:
            pass
        else:
            if not request.model_steps:
                details.append("No step of this plan calls a model, but Heliox's own checks may.")
            if request.plans > 1:
                line += " No estimate for a second plan of the same task."
            elif found is None:
                line += " No estimate yet."
                details.append(
                    f"An estimate needs {MIN_RECORDS} earlier tasks like this one; there "
                    f"{'is' if len(earlier) == 1 else 'are'} {len(earlier)} so far."
                )
            else:
                low, high = found
                view["low_usd"], view["high_usd"] = round(low, 6), round(high, 6)
                line += f" Earlier tasks like this cost {_range_text(low, high)} to run."
                steps = request.model_steps
                details.append(
                    f"The range rests on {len(earlier)} earlier tasks on this computer that used the same models and "
                    f"had {steps or 'no'} {'step' if steps == 1 else 'steps'} that "
                    f"{'calls' if steps == 1 else 'call'} a model. One in ten cost less, one in ten cost more."
                )
                details.append(
                    f"It covers what comes after {'approval' if starting else 'the plan'}: "
                    f"{'' if starting else 'reviews, '}steps, repairs, and what Heliox learns from the result."
                )
    if request.background and request.cap_usd:
        details.append(f"This job stops when its model calls reach {usd_text(request.cap_usd)}.")
    view["line"] = line
    view["details"] = details
    return view


def finished_line(config: Any, request: RequestCost) -> str:
    """The measured cost beside the receipt, or "" when there is no charge to state."""
    kind = billing(config)
    if not request.calls or kind in ("local", "subscription"):
        return ""
    if kind == "unpriced" or request.unpriced:
        return f"Model use: {tokens_text(request)}, price not known"
    return f"Model cost: {'about ' if request.estimated else ''}{usd_text(request.usd)}"


def pause_sentence(request: RequestCost) -> str:
    """Said and shown when the cap is reached; short enough for the spoken limit."""
    if request.unpriced:
        return (
            f"{PAUSE_OPENING}{usd_text(request.cap_usd)}, counted at the highest known price. "
            "Set a new limit in the window, or stop."
        )
    return f"{PAUSE_OPENING}{usd_text(request.cap_usd)} for model calls. Set a new limit in the window, or stop."


def suggested_cap(request: RequestCost) -> float:
    """The limit the question offers: what is spent, and on top of it as much again as the limit just reached, or as
    one more call like this task's own when that is more, so that going on gets somewhere. Rounded up to the last digit
    ``usd_text`` shows for it (whole cents from ten cents up), so a limit of $0.0002 is not followed by one of $0.01."""
    one_call = request.usd / request.calls if request.calls else 0.0
    offered = request.usd + max(request.cap_usd, one_call)
    parts = 100 if offered >= 0.1 else 1_000 if offered >= 0.01 else 10_000
    return math.ceil(offered * parts - 1e-9) / parts


def stopped_sentence(request: RequestCost) -> str:
    what = "The job" if request.background else "I"
    return f"{what} stopped at the limit of {usd_text(request.cap_usd)} for model calls. Steps already done stay done."


_WILL = re.compile(
    r"^(?:and )?(?:what|how much) (?:will|would|is|does) (?P<what>that|this|it|(?:this|the) (?:task|plan))"
    r"(?: going to)? cost(?: me)?$"
)
_DID = re.compile(
    r"^(?:and )?(?:what|how much) (?:did|has) (?P<what>that|this|it|(?:that|this|the)(?: last)? task)"
    r" cost(?: me)?(?: so far)?$"
)


def cost_question(text: str) -> tuple[str, bool] | None:
    """("will" or "did", whether it names the task) for "what will that cost" and "what did that cost"."""
    words = " ".join(re.sub(r"[^\w\s']", " ", str(text or "").casefold()).split())
    for tense, pattern in (("will", _WILL), ("did", _DID)):
        found = pattern.match(words)
        if found:
            return tense, "task" in found["what"] or "plan" in found["what"]
    return None


def cost_answer(config: Any, request: RequestCost, view: dict[str, Any] | None, *, ahead: bool) -> str:
    """The same figures as the cards, as an answer."""
    if ahead and view is not None:
        return str(view["line"])
    kind = billing(config)
    if kind in ("local", "subscription"):
        return str(cost_view(config, request)["line"])
    if not request.calls:
        return "That made no model calls, so it cost nothing."
    if kind == "unpriced" or request.unpriced:
        return f"I don't know this model's price. That used {tokens_text(request)}."
    return f"That cost {'about ' if request.estimated else ''}{usd_text(request.usd)} in model calls."
