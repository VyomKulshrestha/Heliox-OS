"""What the fast model is told besides the person's words, within a small budget.

Sources, in the order they are dropped when the budget is tight (last first):

1. the last few turns of this conversation (kept here, cleared by "new conversation");
2. what Heliox is doing or has just done (a running task, a pending approval, the last result);
3. the time and day;
4. the person's profile lines (name, preferences, things they asked to be remembered);
5. what is in front of them: by default only the focused app's display name. The text of the focused field is
   added only when ``conversation.share_screen_text`` is on, and only through Heliox Live's own gates (never a
   password field, Heliox's own window, a password manager or an app excluded from the timeline), and never when
   it looks like it holds a key or password.

Only addressed turns are kept: speech Heliox overheard never reaches this module.
"""

from __future__ import annotations

import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

MAX_TURNS = 6
TURN_CHARS = 320
CONTEXT_CHARS = 1400  # about 350 tokens of context on top of the system prompt and the turns
PROFILE_LINES = 8
SCREEN_CHARS = 400
CONVERSATION_IDLE_SECONDS = 600.0  # after ten quiet minutes, earlier turns no longer frame a new question


@dataclass(slots=True)
class Turn:
    role: str  # "user" or "assistant"
    text: str
    at: float
    cut_off: bool = False  # Heliox was talked over: ``text`` is what was heard, and no more
    source: str = ""  # "live": Heliox Live spoke up on its own about something the person wrote or said
    wrong: bool = False  # the person said this reply was wrong: it is never given as the answer again


class ConversationMemory:
    """The short-term conversation, held only in memory."""

    def __init__(self, *, max_turns: int = MAX_TURNS, clock: Callable[[], float] = time.monotonic) -> None:
        self._turns: deque[Turn] = deque(maxlen=max_turns * 2)
        self._max_turns = max_turns
        self._clock = clock
        # Secrets said in this conversation (pilot.conversation.withheld): held here only to take them out of anything
        # added later. Never in a turn, never sent, gone with clear().
        self._withheld: set[str] = set()
        # The to-do and reminder line given on an earlier turn of this conversation (pilot.conversation.due): it
        # holds for the turns after it that name nothing of it ("it'll be fine"). Gone with clear().
        self.last_due = ""

    def kept_form(self, text: str) -> str:
        """``text`` as this conversation may keep it and a model may read it: every secret taken out."""
        from pilot.conversation.withheld import withhold, without_values

        found = withhold(text)
        if found is not None:
            self._withheld.update(found.values)
            text = found.text
        return without_values(text, self._withheld) if self._withheld else text

    def add_user(self, text: str) -> None:
        self._add(Turn("user", " ".join(self.kept_form(text).split())[:TURN_CHARS], self._clock()))

    def add_heliox(self, text: str, *, cut_off: bool = False, source: str = "") -> None:
        """Something Heliox said. ``source="live"`` for a remark Heliox Live made on its own."""
        clean = " ".join(self.kept_form(text).split())[:TURN_CHARS]
        if clean:
            self._add(Turn("assistant", clean, self._clock(), cut_off=cut_off, source=source))

    def _add(self, turn: Turn) -> None:
        if self._turns and self._clock() - self._turns[-1].at > CONVERSATION_IDLE_SECONDS:
            self._turns.clear()
        self._turns.append(turn)

    def clear(self) -> None:
        self._turns.clear()
        self.last_due = ""
        self._withheld.clear()

    def snapshot(self) -> tuple[Turn, ...]:
        """The conversation now, to go back to if what follows is withdrawn."""
        return tuple(self._turns)

    def restore(self, snapshot: tuple[Turn, ...]) -> int:
        """Back to ``snapshot``: the turns added since are dropped (a first half replaced by the whole sentence).
        Returns how many were dropped."""
        kept = [turn for turn in self._turns if any(turn is old for old in snapshot)]
        dropped = len(self._turns) - len(kept)
        self._turns.clear()
        self._turns.extend(kept)
        return dropped

    @property
    def open(self) -> bool:
        return bool(self._turns) and self._clock() - self._turns[-1].at <= CONVERSATION_IDLE_SECONDS

    def recent(self) -> list[Turn]:
        if not self.open:
            return []
        return list(self._turns)[-self._max_turns * 2 :]

    def mark_last_wrong(self) -> bool:
        """The person said Heliox's last reply was wrong: it stays in the conversation, marked so."""
        for turn in reversed(self._turns):
            if turn.role == "assistant":
                turn.wrong = True
                return True
        return False

    def last_heliox(self) -> str:
        for turn in reversed(self._turns):
            if turn.role == "assistant":
                return turn.text
        return ""


@dataclass(slots=True)
class Screen:
    app: str = ""  # display name only ("VS Code"); never the window title
    excerpt: str = ""  # only with share_screen_text on, already gated


@dataclass(slots=True)
class ContextSources:
    """Callables the layer reads at the start of each turn. Each may fail; a failing source is left out."""

    # The person's profile lines; a source may take the words being answered and give only what bears on them.
    profile_lines: Callable[..., list[str]] = list
    task_state: Callable[[], dict[str, Any]] = dict
    screen: Callable[[], Screen | None] = lambda: None
    # Asked once per turn with whether the model runs on this machine; it decides what may be shared.
    screen_async: Callable[[bool], Awaitable[Screen | None]] | None = None
    # For a question that means the window in front ("what is this page?") when nothing is known of it: whether it is
    # worth a look, and the one look, taken for that question alone: what the talk model may be told, and the line a
    # planner reads if the question is handed over.
    look_wanted: Callable[[str], bool] = lambda _text: False
    asked_look: Callable[[], Awaitable[tuple[Screen | None, str]]] | None = None
    now: Callable[[], datetime] = datetime.now
    # Further context lines (personal memory, Live). Each takes no argument or the words being answered.
    extra: list[Callable[..., str]] = field(default_factory=list)
    # How long the person asked answers to be: "short", "detailed" or "" (the profile's answer style).
    answer_length: Callable[[], str] = lambda: ""
    # The people the person named, relation -> name ("manager" -> "Priya"), for a hand-over that says "my manager".
    people: Callable[[], dict[str, str]] = dict
    # Whether a reply to a statement may offer this (text, request, why): the offers' own rules decide, and an
    # offer made counts as one (pilot.conversation.adapters._offer_in_reply). Off by default: no offers.
    offer_in_reply: Callable[[str, str, str], Any] = lambda _text, _request, _why: ""
    # Of a sentence the person talked over, the part they heard (the voice's own report of how far it got); the
    # whole sentence when nothing is known.
    heard_of: Callable[[str], str] = lambda text: text
    # Whether anything about the person may go with this turn (pilot.conversation.adapters.personal_in_prompt).
    personal: Callable[[], bool] = lambda: True
    # What is due soon on their to-do list and reminders and bears on the words (pilot.conversation.due), one line or
    # "". Given the words being answered; it decides itself what a cloud model may see of each item.
    things_due: Callable[[str], str] = lambda _text: ""


def _safe(call: Callable[[], Any], default: Any) -> Any:
    try:
        value = call()
    except Exception:
        return default
    return default if value is None else value


def _holds_the_thread(text: str) -> bool:
    """A reply that goes on with what was being talked about rather than opening a subject: the person holding to
    their decision ("it'll be fine", "do it anyway"), or a few words ("yes", "why?", "not really")."""
    from pilot.conversation import debate as dbt
    from pilot.conversation.router import normalize

    words = normalize(text)
    return bool(words) and (dbt.insists(words) or dbt.go_ahead(words) or len(words.split()) <= 3)


def clock_words(moment: Any) -> str:
    """A time the way a person says it and no reader can take for another: the twelve-hour clock with the part of
    the day in words ("5:40 in the afternoon", "11:21 in the morning", "12:30 at night", "noon", "midnight"). A model
    given "17:40" said "seventeen-forty" aloud; given "11:21" alone it took a morning for a night."""
    hour, minute = moment.hour, moment.minute
    if (hour, minute) == (0, 0):
        return "midnight"
    if (hour, minute) == (12, 0):
        return "noon"
    if 5 <= hour < 12:
        part = "in the morning"
    elif 12 <= hour < 18:
        part = "in the afternoon"
    elif 18 <= hour < 21:
        part = "in the evening"
    else:
        part = "at night"
    return f"{hour % 12 or 12}:{minute:02d} {part}"


# Said to the talk model when the task state is known and empty: the truth it must not contradict, since its reply is
# all that happens unless it writes the ACT line (pilot.conversation.work_claims checks the reply too).
NOTHING_RUNNING = (
    "Heliox has no task running or queued: nothing is being done about these words unless your reply is the ACT line."
)


def describe_task(state: dict[str, Any]) -> list[str]:
    lines = []
    if state.get("approval_waiting"):
        lines.append(
            "An approval is waiting on the screen"
            + (f" for: {state['approval_waiting']}" if isinstance(state["approval_waiting"], str) else "")
            + ". Voice cannot approve; the person presses Approve there."
        )
    if state.get("running"):
        lines.append(
            f"Heliox is working on: {state['running']}" + (f" ({state['phase']})" if state.get("phase") else "")
        )
    queued = [str(item) for item in state.get("queued") or [] if str(item).strip()]
    if queued:
        lines.append("Waiting in Heliox's queue: " + "; ".join(queued))
    if state.get("known") and not state.get("running") and not queued:
        lines.append(NOTHING_RUNNING)
    if state.get("last_result"):
        lines.append(f"Heliox's last task result: {state['last_result']}")
    return lines


_UNSET: Any = object()


# Never sent to a model as a fact about the person, even when something stored it: health, money, someone else's
# private details, and anything that names or looks like a secret (pilot.personal.passing, pilot.workflows.user_profile).
def never_sent(line: str) -> bool:
    try:
        from pilot.personal import passing
        from pilot.workflows.clipboard_history import looks_secret
        from pilot.workflows.user_profile import NAMES_A_SECRET
    except Exception:
        return False
    for name in ("_HEALTH", "_MONEY", "_PRIVATE_OF_OTHERS"):
        pattern = getattr(passing, name, None)
        if pattern is not None and pattern.search(line):
            return True
    return bool(NAMES_A_SECRET.search(line) or looks_secret(line))


# Words asking Heliox to keep something or behave differently. Heliox's own code takes these before the model is
# asked; when they reach the model, nothing was saved or changed, and the model is told so in the turn itself (a rule
# in the system prompt alone did not stop "Got it, I'll call you Sam" on the real model).
SAVE_OR_CHANGE = re.compile(
    r"^(?:(?:no|nope|actually|ok|okay|and|oh|wait)[,.! ]+)*(?:please |hey heliox,? )?"
    r"(?:call me (?!(?:later|back|tomorrow|when|if|at|in|on)\b)|my name is|my name's|i'm called|remember(?! (?:to|when|where|how|what|who|if|whether|me|us)\b)|keep in mind|note that|don't forget(?! to\b)|"
    r"(?:stay|be|keep) quiet|don't (?:interrupt|disturb)|stop (?:interrupting|suggesting|offering)|speak up|"
    r"(?:be|keep it|keep your answers|give me) (?:short|brief|shorter|detailed|more detail))\b"
    r"|\bfrom now on\b",
    re.IGNORECASE,
)
NOTHING_SAVED = (
    "Heliox saved and changed nothing for these words. If they ask you to keep something or behave differently, "
    'say plainly you couldn\'t, and that they can say "remember that ..." or "call me ..." on its own, or use Settings.'
)

MARK_START = "[left out: "  # pilot.conversation.withheld.MARK_START
LEFT_OUT = (
    "Where their words show [left out: ...], they said a secret (a PIN, a password, a code or a number like that). "
    "Heliox kept it on this computer and does not keep or use secrets said aloud. Never ask for it or guess it, "
    "and don't tell them how to handle it. If they only told you it, say in a few words that you left it out "
    "(\"I've left that out; I don't keep those.\"), never that it was noted or saved."
)

LENGTH_LINES = {
    "short": "They asked for short answers: at most about 12 words.",
    "detailed": "They asked for more detail: up to about 50 words is fine, still spoken, no lists.",
}


def _personal_extra(extra: Callable[..., Any]) -> bool:
    """The personal context line (pilot.personal.context.PersonalContext.extra), as opposed to Live's or the screen's."""
    owner = getattr(extra, "__self__", None)
    try:
        from pilot.personal.context import PersonalContext
    except Exception:
        return False
    return isinstance(owner, PersonalContext)


def _call_extra(extra: Callable[..., Any], text: str) -> Any:
    """An extra source may take the words being answered (one argument) or nothing."""
    import inspect

    try:
        takes_text = len(inspect.signature(extra).parameters) >= 1
    except (TypeError, ValueError):
        takes_text = False
    return _safe((lambda: extra(text)) if takes_text else extra, "")


def assemble(
    sources: ContextSources,
    memory: ConversationMemory,
    *,
    budget: int = CONTEXT_CHARS,
    screen: Any = _UNSET,
    text: str = "",
    stance: str = "",
) -> tuple[str, list[dict[str, str]]]:
    """The context block and the earlier turns as Messages API turns (alternating, starting with the person).
    ``stance``: the disagreement held in this conversation (pilot.conversation.debate), kept even when the block is
    tight."""
    now = _safe(sources.now, datetime.now())
    sections: list[str] = [f"Now: {now.strftime('%A %d %B %Y')}, {clock_words(now)}."]
    task = _safe(sources.task_state, {})
    sections += describe_task(task) if isinstance(task, dict) else []
    personal = bool(_safe(sources.personal, True))
    due = str(_safe(lambda: sources.things_due(text), "") or "") if personal else ""
    if personal and not due and memory.open and memory.last_due and _holds_the_thread(text):
        # What was due on an earlier turn still holds for a reply in the same thread ("it'll be fine", "yes"): turn
        # two of the spoken bench lost "the day is not known" and counted from a guessed day. A new subject ("what's
        # the capital of Australia?") gets only what bears on it.
        due = memory.last_due
    elif due:
        memory.last_due = due
    if due and not never_sent(due):
        sections.append(memory.kept_form(due))  # grounds for a disagreement: before the screen and the profile
    if screen is _UNSET:
        screen = _safe(sources.screen, None)
    if isinstance(screen, Screen) and screen.app:
        sections.append(
            f"The app in front of them: {screen.app} (mention it only if they ask or it bears on what they say)."
        )
        if screen.excerpt:
            sections.append(f"End of the text they are writing there: {screen.excerpt!r}")
    last = memory.last_heliox()
    opening = " ".join(last.split()[:2]) if last else ""
    if opening and memory.open and not last.startswith("(answered on this computer"):  # a withheld line, not words
        sections.append(f"Your last reply began {opening!r}; begin this one differently.")
    chosen = (
        (_call_extra(sources.profile_lines, text) if text else _safe(sources.profile_lines, [])) if personal else []
    )
    profile = [str(line) for line in (chosen or []) if not never_sent(str(line))][:PROFILE_LINES]
    if profile:
        sections.append("About the person: " + " ".join(profile))
    if text and SAVE_OR_CHANGE.search(text.strip()):
        sections.insert(1, NOTHING_SAVED)  # kept even when the block is tight: it goes right after the time
    if MARK_START in text or any(MARK_START in turn.text for turn in memory.recent()):
        sections.insert(1, LEFT_OUT)
    if stance:
        sections.insert(1, stance)  # a disagreement's state: kept even when the block is tight
    length = LENGTH_LINES.get(str(_safe(sources.answer_length, ""))) if personal else None
    if length:
        sections.append(length)
    for extra in sources.extra:
        if not personal and _personal_extra(extra):
            continue  # goals, habits and profile lines matched to the words: about the person
        line = _without(_call_extra(extra, text), profile)
        if line:
            sections.append(memory.kept_form(str(line)))  # a Live card quoting a secret said aloud: taken out too
    block = ""
    for section in sections:
        if len(block) + len(section) + 1 > budget:
            break  # later sections (profile, screen) give way first
        block += section + "\n"

    messages: list[dict[str, str]] = []
    for turn in memory.recent():
        said = turn.text + (" [the person talked over Heliox here; the rest was not said]" if turn.cut_off else "")
        if turn.wrong:
            said += " [the person said this was wrong]"
        if turn.source == "live":
            said = f"[Heliox Live spoke up on its own about something the person wrote or said:] {said}"
        if messages and messages[-1]["role"] == turn.role:
            messages[-1]["content"] += " " + said
        else:
            messages.append({"role": turn.role, "content": said})
    # The Messages API starts with the person. Something Heliox said first (a Live remark) goes in the context.
    opening = []
    while messages and messages[0]["role"] != "user":
        opening.append(messages.pop(0)["content"])
    if opening:
        block = f"Heliox said before this: {' '.join(opening)[:TURN_CHARS]}\n" + block
    return block.strip(), messages


def _without(line: str, sent: list[str]) -> str:
    """An extra line ("Also relevant about the person: A. B.") without what the profile lines already said and
    without anything never sent; "" when nothing is left."""
    if not isinstance(line, str) or not line:
        return ""
    head, colon, body = line.partition(": ")
    if not colon or not head.startswith("Also relevant"):
        return "" if never_sent(line) else line
    already = {piece.rstrip(".").casefold() for piece in sent}
    pieces = [piece.strip().rstrip(".") for piece in body.split(". ") if piece.strip()]
    kept = [piece for piece in pieces if piece.casefold() not in already and not never_sent(piece)]
    return f"{head}: " + ". ".join(kept) + "." if kept else ""


def build_messages(
    text: str,
    sources: ContextSources,
    memory: ConversationMemory,
    *,
    budget: int = CONTEXT_CHARS,
    screen: Any = _UNSET,
    stance: str = "",
) -> list[dict[str, str]]:
    """Messages for one fast-model call: earlier turns, then the context and the new words as the last user turn.
    A secret in the words never goes: the model gets them with it taken out (pilot.conversation.withheld)."""
    text = memory.kept_form(text)
    block, history = assemble(sources, memory, budget=budget, screen=screen, text=text, stance=stance)
    final = f"[Context, not said by the person]\n{block}\n\n[The person said]\n{text.strip()}"
    if history and history[-1]["role"] == "user":
        history[-1]["content"] += "\n\n" + final
    else:
        history.append({"role": "user", "content": final})
    return history
