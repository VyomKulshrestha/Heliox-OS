"""A reply made in code that has a shorter way of being said.

The window shows the whole reply. The voice says it whole when it is within the spoken word cap, and otherwise the
first of its shorter forms that is. A ``Reply`` is a plain string everywhere else, so a handler that returns one needs
nothing from its callers.
"""

from __future__ import annotations

from datetime import date


class Reply(str):
    """The reply as shown; ``shorter`` holds ways to say it, longest first."""

    shorter: tuple[str, ...]

    def __new__(cls, shown: str, *shorter: str) -> Reply:
        reply = super().__new__(cls, shown)
        reply.shorter = shorter
        return reply


def shorter_forms(text: str) -> tuple[str, ...]:
    return tuple(getattr(text, "shorter", ()))


def words_said(text: str, today: date | None = None) -> int:
    """How many words the voice says for ``text``, with its dates, times and amounts in words."""
    from pilot.conversation.style import speakable_numbers

    return len(speakable_numbers(text, today).split())


def spoken_form(text: str, cap: int, today: date | None = None) -> str:
    """``text`` when it has no shorter form or is within ``cap`` words said aloud; else the first shorter form that
    is, or the shortest."""
    forms = (str(text), *shorter_forms(text))
    return next((form for form in forms if words_said(form, today) <= cap), forms[-1])


__all__ = ["Reply", "shorter_forms", "spoken_form", "words_said"]
