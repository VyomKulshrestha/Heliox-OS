"""Every step of what the person asked for, after a repair: done, done another way, or not done and why.

When a plan fails, Heliox plans again with the error, and the second plan may leave a step out: a write into a
protected folder cannot be repaired, so the model plans only the read that came with it. Judged by itself that second
plan went well. The reply, the status and the receipt are about the plan the person asked for, so its steps are held
against everything that ran since (``account``): a step that no later step did is still not done and is named with its
reason, and the rest is reported as done.

What counts as doing a step is decided in code, and in doubt it was not done: the same step again; a step of the same
sort (a read, a change) on the same file, address or repository; the same kind of action, for one that names no such
place or the same file name.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from pilot.actions import READ_ONLY_ACTIONS, Action, ActionResult
from pilot.agents.left_out import NOT_STARTED, VALIDATION_FAILED, step_words
from pilot.result_sentences import Said

_PLACES = ("path", "url", "repo_path", "webhook_url", "host", "to")


@dataclass(frozen=True)
class Accounted:
    """``steps``: the result of each step asked for, in order: the later one where a later step did it. ``missing``:
    the ones nothing did. ``another_way``: the ones a different step did. ``extra``: later steps nobody had asked for
    in the first plan."""

    steps: tuple[ActionResult, ...]
    missing: tuple[int, ...] = ()
    another_way: tuple[int, ...] = ()
    extra: tuple[ActionResult, ...] = ()
    helped: bool = False  # a later step did one of the steps asked for

    @property
    def done(self) -> list[ActionResult]:
        found = [result for index, result in enumerate(self.steps) if index not in self.missing] + list(self.extra)
        return list({id(result): result for result in found}.values())


def _place(action: Action) -> str:
    from pilot.reply_rules import undoubled

    for name in _PLACES:
        value = getattr(action.parameters, name, None)
        if isinstance(value, str) and value.strip():
            return undoubled(value).replace("\\", "/").rstrip("/").casefold()
    return ""


def _same(one: Action, other: Action) -> bool:
    if one.action_type != other.action_type:
        return False
    if _place(one) or _place(other):
        return _place(one) == _place(other)
    return one.target.casefold() == other.target.casefold() and one.parameters == other.parameters


def _does_it(asked: Action, later: Action) -> bool:
    """A different step that does what ``asked`` was for."""
    place, other = _place(asked), _place(later)
    if (asked.action_type in READ_ONLY_ACTIONS) != (later.action_type in READ_ONLY_ACTIONS):
        return False
    if place and place == other:
        return True
    if asked.action_type != later.action_type:
        return False
    return not place or place.rsplit("/", 1)[-1] == other.rsplit("/", 1)[-1]


def account(
    asked: Sequence[ActionResult],
    failed_by_check: Collection[int],
    later: Sequence[ActionResult],
    request: str = "",
) -> Accounted:
    """``asked``: the results of the plan the person asked for; ``failed_by_check``: its steps that ran and did not
    turn out as asked; ``later``: the steps that went well since, in the order they ran. ``request``: the person's
    words: a file they never named was the planner's guess ("copy my notes": notes.txt), so the same kind of step on
    the right one (notes.md) is the step they asked for."""
    said = " ".join(request.split()).casefold()

    def right_one(one: Action, other: Action) -> bool:
        name = _place(one).rsplit("/", 1)[-1]
        return bool(said and name) and one.action_type == other.action_type and name not in said

    steps = list(asked)
    open_ = [i for i, result in enumerate(asked) if not result.success or i in failed_by_check]
    known = [result.action for i, result in enumerate(asked) if i not in open_]
    pool = [result for result in later if result.success and all(result is not one for one in asked)]
    another: list[int] = []
    for fits in (_same, right_one, _does_it):
        for index in list(open_):
            if fits is right_one and not asked[index].executed:
                continue  # it was refused, not aimed wrong
            found = next((result for result in pool if fits(asked[index].action, result.action)), None)
            if found is None:
                continue
            pool.remove(found)
            steps[index] = found
            open_.remove(index)
            if fits is _does_it:
                another.append(index)
    if any(asked[index].action.action_type in READ_ONLY_ACTIONS for index in another):
        # A page opened and then read, fetched in one step instead: the second read has nothing of its own to name.
        for index in list(open_):
            action = asked[index].action
            if action.action_type in READ_ONLY_ACTIONS and not _place(action):
                open_.remove(index)
                steps[index] = steps[next(i for i in another if asked[i].action.action_type in READ_ONLY_ACTIONS)]
                another.append(index)
    extra = [result for result in pool if not any(_same(result.action, action) for action in known)]
    helped = any(now is not first for now, first in zip(steps, asked, strict=True))
    return Accounted(tuple(steps), tuple(open_), tuple(sorted(another)), tuple(extra), helped)


def reason_of(result: ActionResult) -> tuple[str, str]:
    """(shown, spoken) for a step that could not be done: "I couldn't write notes.txt in Private: that folder is
    protected. ..."."""
    from pilot.agents.left_out import plain_reason
    from pilot.failure_sentences import failure_sentence
    from pilot.reply_rules import for_ear

    if result.success:
        text = f"I couldn't confirm step {step_words(result.action)}: the check found it did not turn out as asked."
        return text, for_ear(text)
    why = plain_reason(str(result.error or ""))
    if result.skip_reason == VALIDATION_FAILED and why.startswith("I "):
        return why, for_ear(why)
    return failure_sentence(result.action, why)


def not_all_done(accounted: Accounted, request: str, *, follow_up: str = "") -> Said:
    """The reply when a step was never done: what could not be done and why, then what was done, with its answer.
    ``follow_up``: a repair round's answer in prose, shown last."""
    from pilot.reply_rules import for_ear
    from pilot.result_sentences import plan_said

    missing = [accounted.steps[index] for index in accounted.missing]
    # The step with a reason of its own before the ones that were not started because of it.
    own = [result for result in missing if result.skip_reason != NOT_STARTED] or missing[:1]
    waiting = [result for result in missing if all(result is not one for one in own)]
    reasons = [reason_of(result) for result in own]
    shown = [reason for reason, _said in reasons]
    first = reasons[0][1]
    if len(missing) > 1:
        first += f" {len(missing) - 1} more {'step was' if len(missing) == 2 else 'steps were'} not done."
    if waiting:
        shown.append(f"Not done either: {'; '.join(step_words(result.action) for result in waiting)}.")
    kept = accounted.done
    if not kept:
        return Said(shown="\n".join(shown), spoken=for_ear(first))
    rest = "The other step is done." if len(kept) == 1 else f"The other {len(kept)} steps are done."
    outcome = plan_said(kept, request)
    lead = shown[0].partition("\n")
    head = f"{lead[0]} {rest}" if len(shown) == 1 else lead[0]
    lines = [head, lead[2], *shown[1:], rest if len(shown) > 1 else "", outcome.shown, " ".join(follow_up.split())]
    spoken = for_ear(f"{first} {rest} {outcome.spoken}") or for_ear(f"{first} {rest}")
    return Said(shown="\n".join(line for line in lines if line), spoken=spoken)


def all_done(accounted: Accounted, last: Sequence[ActionResult], request: str, outcome: Said) -> Said:
    """The reply of a finished repair about every step asked for: ``outcome`` is about ``last``, the steps of the last
    plan, which may hold only what was left to do."""
    from pilot.result_sentences import plan_said

    ran = {id(result) for result in last}
    if all(id(result) in ran for result in accounted.done):
        return outcome
    part, whole = plan_said(last, request), plan_said(accounted.done, request)
    if not outcome.shown.startswith(part.shown):
        return outcome
    return Said(shown=whole.shown + outcome.shown[len(part.shown) :], spoken=whole.spoken)


def another_way_said(accounted: Accounted, asked: Sequence[ActionResult], outcome: Said) -> Said:
    """A finished reply with the sentence that a step was done another way than first tried, and why."""
    from pilot.reply_rules import for_ear

    first = asked[accounted.another_way[0]]
    did = step_words(accounted.steps[accounted.another_way[0]].action)
    why = reason_of(first)[0].partition("\n")[0]
    return Said(
        shown=f"{outcome.shown}\nThe first way did not work ({why.rstrip('.')}), so I did it with another step: {did}.",
        spoken=for_ear(f"{outcome.spoken} The first way did not work, so I did it another way.") or outcome.spoken,
    )


__all__ = ["Accounted", "account", "all_done", "another_way_said", "not_all_done", "reason_of"]
