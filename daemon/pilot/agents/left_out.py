"""A step of a plan that fails validation, and what that means for the rest of the plan. One rule for every action type:

- A plan that shows an approval card names on the card each step that cannot be done and why, and leaves it out with
  every later step that needs it. What the person approves is the rest, and only that runs. The result counts the
  steps left out, so the plan is never reported as wholly done, and no repair round tries them again.
- Any other plan with such a step does not start: nobody has been told, so none of its steps run (``not_started``).

A later step needs an earlier one when it uses an earlier step's output, names the same file, folder or thing (a file
inside a folder counts both ways), or acts in the browser or on the desktop where the earlier step was to leave it.
When in doubt the later step is left out too: it is named on the card, and the person can ask for it alone.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any

from pilot.actions import Action, ActionResult, ActionType
from pilot.security.sanitizer import SanitizationError
from pilot.security.validator import ActionValidator, ValidationError

VALIDATION_FAILED = "validation_failed"  # the step itself cannot be done; the plan did not start
NOT_STARTED = "not_started"  # another step of the plan cannot be done, so this one was not started
LEFT_OUT = "left_out"  # named on the approval card and left out of what ran

_PREFIX = re.compile(r"^(?:Validation failed: )?Action \[\d+\]: ")
_OUTPUT_WORDS = re.compile(r"PREV(?:IOUS)?_OUTPUT|LAST_OUTPUT|EXTRACTED_TEXT|FIRST_3_|\{\{?OUTPUT\}\}?|\bPARAGRAPHS\b")
_DESKTOP = ("mouse_", "keyboard_", "screen_", "window_")
_OPENS = ("open_application", "open_url")


@dataclass(frozen=True)
class LeftOut:
    """Why a step cannot run: its own ``reason``, or ``needs``, the index of an earlier step that cannot run."""

    reason: str = ""
    needs: int | None = None


def plain_reason(error: str) -> str:
    """A validation error without the marks that say which step it is about."""
    return _PREFIX.sub("", str(error or "")).strip()


def _texts(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, dict):
        return [text for item in value.values() for text in _texts(item)]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in _texts(item)]
    return []


def _path_key(text: str) -> str:
    return re.sub(r"[\\/]+", "/", text.strip().strip("'\"")).rstrip("/").casefold()


def _paths(texts: Sequence[str]) -> list[str]:
    """The values of a step that are a path written on their own (not an address, and not a sentence)."""
    found = []
    for text in texts:
        if "\n" in text or "://" in text or len(text) > 400 or not re.search(r"[\\/]", text):
            continue
        key = _path_key(text)
        if len(key) > 3:
            found.append(key)
    return found


def _names(action: Action) -> set[str]:
    if action.action_type.value.startswith(("shell_", "code_", "ssh_", "pty_")):
        return set()  # the program two commands share is not a thing one leaves for the other
    named = {str(action.target or ""), *(str(getattr(action.parameters, key, "") or "") for key in ("name", "title"))}
    return {name.strip().casefold() for name in named if name.strip()} - {"system"}


def _needs(later: Action, earlier: Action) -> bool:
    kind, before = later.action_type.value, earlier.action_type.value
    later_texts = [str(later.target or ""), *_texts(later.parameters.model_dump(mode="json"))]
    if later.use_previous_output or any(_OUTPUT_WORDS.search(text) for text in later_texts):
        return True
    if kind.startswith("browser_") and before.startswith("browser_"):
        return True
    if kind.startswith(_DESKTOP) and before.startswith((*_DESKTOP, *_OPENS)):
        return True
    if _names(later) & _names(earlier):
        return True
    touched = _paths([str(earlier.target or ""), *_texts(earlier.parameters.model_dump(mode="json"))])
    if not touched:
        return False
    written = re.sub(r"[\\/]+", "/", "\n".join(later_texts)).casefold()
    own = _paths(later_texts)
    for path in touched:
        name = path.rsplit("/", 1)[-1]
        looked_for = [path, *([name] if "." in name.strip(".") else [])]
        if any(re.search(rf"{re.escape(text)}(?![\w-]|\.\w)", written) for text in looked_for):
            return True
        if any(path.startswith(f"{folder}/") for folder in own):
            return True
    return False


def self_checked_types(orchestrator: Any) -> frozenset[ActionType]:
    """The action types carried by a specialist that works with a protocol or library directly (calendar, mail, SSH):
    it checks its own steps, and the executor's validator never sees them."""
    registry = getattr(orchestrator, "_action_registry", None)
    agents = getattr(orchestrator, "_agents", None)
    if not isinstance(registry, dict) or not isinstance(agents, dict):
        return frozenset()
    return frozenset(
        kind
        for kind, role in registry.items()
        if (agent := agents.get(role)) is not None and not hasattr(agent, "_executor")
    )


def validator_of(executor: Any) -> ActionValidator | None:
    """The validator an executor will judge a plan's steps with, so a step is never judged by other rules before."""
    validator = getattr(executor, "_validator", None)
    return validator if isinstance(validator, ActionValidator) else None


def steps_left_out(
    validator: ActionValidator | None,
    actions: Sequence[Action],
    known: dict[int, str] | None = None,
    unjudged: Collection[ActionType] = (),
) -> dict[int, LeftOut]:
    """The steps that cannot run, by index: the ones that fail validation (``known``: reasons found elsewhere), and
    the later ones that need them. ``unjudged``: types whose specialist checks them itself, never the validator
    (``self_checked_types``). The steps themselves are not changed by the check."""
    found: dict[int, LeftOut] = {}
    for index, action in enumerate(actions):
        reason = (known or {}).get(index, "")
        if not reason and validator is not None and action.action_type not in unjudged:
            try:
                validator.validate_action(action.model_copy(deep=True), index)
            except (ValidationError, SanitizationError) as error:
                reason = plain_reason(str(error))
        if reason:
            found[index] = LeftOut(reason=reason)
            continue
        needed = next((earlier for earlier in found if _needs(action, actions[earlier])), None)
        if needed is not None:
            found[index] = LeftOut(needs=needed)
    return found


def _ended(text: str) -> str:
    return text if text[-1:] in ".!?" else f"{text}."


def step_words(action: Action) -> str:
    """A step by its kind and what it is about, by name: "file write, notes.txt"."""
    from pilot.reply_rules import name_of

    kind = action.action_type.value.replace("_", " ")
    thing = name_of(str(action.target or "") or str(getattr(action.parameters, "name", "") or ""))
    return f"{kind}, {thing}" if thing else kind


def card_line(actions: Sequence[Action], left: dict[int, LeftOut]) -> str:
    """What the approval card says about the steps left out, in the plan's own numbering; "" for none."""
    if not left:
        return ""
    lines = [
        f"Step {index + 1} of {len(actions)} ({step_words(actions[index])}) is left out. {_ended(item.reason)}"
        if item.needs is None
        else f"Step {index + 1} ({step_words(actions[index])}) needs step {item.needs + 1}, so it is left out too."
        for index, item in sorted(left.items())
    ]
    return " ".join([*lines, "Only the steps listed here run when you approve."])


def _error(index: int, item: LeftOut) -> str:
    if item.needs is None:
        return f"Validation failed: Action [{index}]: {item.reason}"
    return f"Left out: it needs step {item.needs + 1}, which can't be done."


def not_started(actions: Sequence[Action], left: dict[int, LeftOut]) -> list[ActionResult]:
    """The results of a plan that did not start because of the steps in ``left``."""
    first = min(left)
    return [
        ActionResult(
            action=action,
            success=False,
            error=_error(index, left[index])
            if index in left
            else f"Not started: step {first + 1} of this plan can't be done.",
            executed=False,
            skip_reason=VALIDATION_FAILED if index in left and left[index].needs is None else NOT_STARTED,
        )
        for index, action in enumerate(actions)
    ]


def with_left_out(
    actions: Sequence[Action], left: dict[int, LeftOut], ran: Sequence[int], results: Sequence[ActionResult]
) -> tuple[list[Action], list[ActionResult]]:
    """The steps and results of an approved plan with the ones left out back in their places. ``ran``: the indices of
    the steps that were handed over to run, in order, which ``results`` belong to."""
    by_index = dict(zip(ran, results, strict=False))
    for index, item in left.items():
        by_index[index] = ActionResult(
            action=actions[index], success=False, error=_error(index, item), executed=False, skip_reason=LEFT_OUT
        )
    order = sorted(by_index)
    return [actions[index] for index in order], [by_index[index] for index in order]
