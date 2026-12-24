"""Requests about one trigger, understood in code: delete it, pause it, turn it on again, or say what it does.

A person makes a trigger by saying what it watches and does, and later names it the same way: "delete the trigger that
watches notes.txt". A model planning that request does not have the stored triggers in front of it: it asked for the
trigger's name, or listed the triggers and stopped. The words are held against each stored trigger's own facts instead
(``pilot.system.triggers.TriggerEngine.resolve``): exactly one that fits is planned, with the checks and the approval
every trigger step has; two to four are the choices of one question (``pilot.agents.clarify``), or, where that is
turned off, of the plan's own sentence, and the next reply picks one (``pilot.system.triggers.pick_request``); more than
that, or none: the sentence says which there are.

A request this does not read (another language, two jobs in one sentence, "all my triggers") goes to the planner's
model, whose step carries the person's words for the trigger and is resolved the same way when it runs.
"""

from __future__ import annotations

import re

from pilot.actions import Action, ActionPlan, ActionType, TriggerParams
from pilot.agents.whole_request import asks_for_more

_POLITE = (
    r"^\s*(?:(?:hey|ok|okay|and|now|so),? )?(?:heliox,? )?(?:(?:please|just|now|then|can you|could you|would you|"
    r"will you|i want you to|i(?:'d| would) like you to|i want to|i(?:'d| would) like to),? )*"
)
_VERBS = {
    "delete": r"delete|remove|get rid of|cancel|drop|erase",
    "pause": r"pause|disable|deactivate|suspend|stop|turn off|switch off",
    "resume": r"resume|unpause|enable|reactivate|activate|restart|start|turn (?:back )?on|switch (?:back )?on",
}
# "the trigger ...", "my cpu trigger", "the notes.txt trigger that ...": at most three words before "trigger", then
# nothing or words that say which.
_THE_TRIGGER = (
    r"(?P<what>(?:(?:the|my|that|this|your|a) )?(?:(?!(?:file|line|word|note|folder|rule|in|from|about|of|all|every|"
    r"each|any|both)\b)[^\s,;]+ ){0,3}trigger(?: (?:that|which|for|on|about|watching|called|named|i|you|we|from|to|"
    r"set|made|when|whenever|with|of)\b.*?)?)"
)
_REQUESTS = tuple(
    (verb, re.compile(rf"{_POLITE}(?:{words}) {_THE_TRIGGER}$", re.IGNORECASE)) for verb, words in _VERBS.items()
) + tuple(
    (verb, re.compile(rf"{_POLITE}(?:turn|switch) {_THE_TRIGGER} {off}$", re.IGNORECASE))
    for verb, off in (("pause", "off"), ("resume", "(?:back )?on(?: again)?"))
)
_ABOUT = re.compile(
    rf"{_POLITE}(?:what does {_THE_TRIGGER} do|(?:describe|explain|tell me about|tell me what|show me) "
    rf"{_THE_TRIGGER.replace('?P<what>', '?P<which>')}(?: does)?)$",
    re.IGNORECASE,
)
# A second job in the same sentence, or a pause with an end: more than this module does.
_MORE = re.compile(
    r"(?:[;.!?]\s|,|\band\b|\bthen\b)\s*(?:and |then |also |please )*(?:delete|remove|cancel|create|make|set up|pause|"
    r"resume|start|stop|replace|turn|switch|tell|show|open|run|write|add|copy|move|send|let|give)\b"
    r"|\b(?:until|till|for (?:an?|the|\d+|one|two|three|a few|half an) (?:minutes?|hours?|days?|weeks?|night|rest))\b"
    r"|\btriggers\b",
    re.IGNORECASE,
)
ACTIONS = {
    "delete": ActionType.TRIGGER_DELETE,
    "pause": ActionType.TRIGGER_STOP,
    "resume": ActionType.TRIGGER_START,
}
_EXPLAINED = {"delete": "Delete", "pause": "Pause", "resume": "Turn on again"}


def _tidy(request: str) -> str:
    text = " ".join(str(request or "").replace("’", "'").split()).rstrip(" .!?")
    return re.sub(r",? (?:please|thanks|thank you)$", "", text, flags=re.IGNORECASE)


def asked(request: str) -> tuple[str, str] | None:
    """(delete, pause or resume; the person's words for the trigger) of a request about one trigger, else None."""
    text = _tidy(request)
    if "trigger" not in text.casefold() or _MORE.search(text) or asks_for_more(text):
        return None
    for verb, pattern in _REQUESTS:
        found = pattern.match(text)
        if found:
            what = re.sub(r" (?:again|please|now|for now)$", "", found["what"], flags=re.IGNORECASE)
            return verb, what
    return None


def _steps(verb: str, ids: list[str]) -> list[Action]:
    return [
        Action(action_type=ACTIONS[verb], target=trigger_id, parameters=TriggerParams(trigger_id=trigger_id))
        for trigger_id in ids
    ]


def picked_plan(verb: str, ids: list[str], request: str) -> ActionPlan:
    """The plan for the triggers the person picked."""
    return ActionPlan(
        actions=_steps(verb, ids),
        explanation=f"{_EXPLAINED[verb]} the {'trigger' if len(ids) == 1 else 'triggers'} you picked.",
        raw_input=request,
    )


def plan_for(request: str) -> ActionPlan | None:
    """The plan of a request to delete, pause or resume a trigger, made in code; None for any other request. With
    several that fit, or none, the plan has no steps and says so."""
    from pilot.system import triggers

    picked = triggers.picked_by_id(request)
    if picked is not None:
        return picked_plan(*picked, request)
    found = asked(request)
    if found is None:
        return None
    verb, what = found
    matches = triggers.get_engine().resolve(what)
    if len(matches) != 1:
        said = triggers.several_fit(matches, verb) if matches else triggers.none_fits(verb)
        return ActionPlan(actions=[], explanation=said, raw_input=request)
    from pilot.result_sentences import trigger_named

    return ActionPlan(
        actions=_steps(verb, [matches[0].id]),
        explanation=f"{_EXPLAINED[verb]}: {trigger_named(matches[0])}.",
        raw_input=request,
    )


def described(request: str) -> str | None:
    """The answer to "what does the trigger that watches notes.txt do?", from the stored trigger; None for any other
    words."""
    from pilot.result_sentences import trigger_described
    from pilot.system import triggers

    text = _tidy(request)
    found = _ABOUT.match(text) if "trigger" in text.casefold() else None
    if found is None or _MORE.search(text) or asks_for_more(text):
        return None
    what = re.sub(r" does$", "", found["what"] or found["which"])
    matches = triggers.get_engine().resolve(what)
    if not matches:
        return triggers.none_fits("")
    return "\n".join(trigger_described(trigger) for trigger in matches[:5])


__all__ = ["ACTIONS", "asked", "described", "picked_plan", "plan_for"]
