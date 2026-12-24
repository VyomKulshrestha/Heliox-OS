"""The spoken turn: route it, answer it in a streamed voice, or hand it over and keep the person company.

States of one turn::

    routed --(conversation / unclear)--> answering --> speaking 1..n --> done
       |                                     |  \\--(ACT line)--> handed_over
       |                                     \\--(model unavailable)--> fallback sentence --> done
       |--(action)--> handed_over --> (planner runs, the layer speaks ack, progress, approval) --> finished
       \\--(control word that no server handler took)--> "Okay." --> done
    any state --(the person talks, or a new utterance arrives)--> cut

Cut means: generation stops (the stream is closed, usage up to that point is recorded), queued sentences are
dropped, and the conversation remembers only the sentences that were spoken, the interrupted one marked as cut.

The layer serves typed chat later through the same ``take`` with a sink that sends sentences to the chat view
instead of the speaker; nothing in it is voice-specific except the channel names it passes to the sink.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import dataclasses
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from pilot import reply_rules
from pilot.conversation import debate as dbt
from pilot.conversation import provisional as prov
from pilot.conversation import trace, work_claims
from pilot.conversation.acknowledge import (
    ACK_AFTER_SECONDS,
    hum_allowed,
    next_acknowledgement,
    wants_acknowledgement,
)
from pilot.conversation.action_talk import needs_approval_first, result_sentence, said_again
from pilot.conversation.context import (
    MARK_START,
    SAVE_OR_CHANGE,
    ContextSources,
    ConversationMemory,
    build_messages,
)
from pilot.conversation.due import WHICH_DAY, invented_day, invented_duration
from pilot.conversation.fast_model import FastModel, FastModelUnavailable, stream_with_retry
from pilot.conversation.handover import (
    HandoverIntent,
    HandoverTarget,
    acknowledgement,
    choose_target,
    intent_from_route,
    keep_company,
)
from pilot.conversation.planner_context import HandoverContext, build_context
from pilot.conversation.promises import act_start_held, declined, hedges, late_act_at, promised_action
from pilot.conversation.quick import (
    QuickPlan,
    from_model,
    from_words,
    quick_acknowledgement,
    quick_result_sentence,
    valid_search_url,
)
from pilot.conversation.router import (
    READ_REASON,
    Route,
    TurnKind,
    asks_for_work,
    misheard_command,
    normalize,
    route,
)
from pilot.conversation.style import (
    SYSTEM_PROMPT,
    TYPED_SYSTEM_PROMPT,
    SentenceSplitter,
    TextChunker,
    claims_an_action,
    clean_for_speech,
    drop_action_claims,
    hedge_only,
    looks_like_act,
    parse_act,
    without_hedge_tail,
)
from pilot.conversation.withheld import SECRET_NOT_USED as SECRET_NOT_USED
from pilot.conversation.withheld import asks_to_use, for_log, secret_not_used
from pilot.timeouts import bounded

logger = logging.getLogger("pilot.conversation")

# A sink says one sentence and reports what happened: "spoken", "interrupted" (talked over), "cancelled",
# "superseded", "duplicate", "suppressed" (in a call, focus) or "error".
Sink = Callable[[str, str, str], Awaitable[str]]
HEARD = frozenset({"spoken"})
STOPPED = frozenset({"interrupted", "cancelled", "superseded"})
MAX_SENTENCES = 5

SETUP_HINT = "You can add a local model or a cloud key in Settings, under Model."
FALLBACK = {
    "offline": "I can't reach the language model right now, so I can only do what I handle myself, like "
    "reminders, to-dos, timers and undo.",
    "no_key": "There's no working key for the language model, so I can only do what I handle myself. You can "
    "add one in Settings, under Model.",
    "budget": "This month's model budget is used up, so I can only do what I handle myself until you raise it "
    "in Settings.",
    "task_cap": "This task reached its limit for model calls, so I can only do what I handle myself for it.",
    "busy": "The language model is busy right now. Try me again in a moment.",
    "credit": "Your {provider} account is out of credit. Add credit there, or choose another model in Settings, "
    "under Model.",
    "slow": "The language model is slow right now, so I stopped waiting. Ask me again.",
    "refused": "I can't help with that one.",
    "unknown_model": "Your {provider} account doesn't offer the model named in Settings. Pick another under Model, or "
    "leave it blank for the default.",
    # The provider refused the model Heliox talks with by default: "leave it blank" would name the same one.
    "unknown_default": "{provider} no longer offers the model Heliox talks with by default. Choose one in Settings, under "
    "Model.",
    "error": "Something went wrong reaching the language model. I can still do what I handle myself.",
    "not_api": "I'm getting a web page instead of the language model. The network may want you to sign in first.",
    "empty": "The language model sent back nothing that time. Ask me again?",
    "none": "That needs a language model, and none is set up. " + SETUP_HINT,  # under 25 words, said once
    "local_down": "Talking things through needs a language model, and the local one isn't running. "
    "Start Ollama, or choose another model in Settings, under Model.",
    "local_missing": "The local model named in Settings isn't installed. Pull it in Ollama, or choose another "
    "one in Settings, under Model.",
}
# Said instead once the reason has been explained in this session: no lecture on every turn.
FALLBACK_AGAIN = {
    "offline": "Still offline, so I can't answer that one.",
    "busy": "The model is still busy. Try again in a moment.",
    "credit": "The model account is still out of credit.",
    "unknown_model": "The model named in Settings still isn't available to your account.",
    "unknown_default": "The default model still isn't available to your account.",
    "slow": "The language model is still slow. Ask me again in a moment.",
    "refused": "I can't help with that one.",
    "empty": "Nothing came back that time either. Ask me again?",
}
FALLBACK_AGAIN_DEFAULT = "I can't answer that without a language model."
AGAIN_ALTERNATE = "Not without the language model, sorry."
# A model that is only slow is there: its second plain line does not say it is missing.
AGAIN_ALTERNATES = {
    "slow": "Still slow, sorry. Try again in a few seconds.",
    "empty": "The language model sent back nothing again. Try once more?",
}
UNCLEAR_OFFLINE = "Sorry, I didn't catch that. Could you say it again?"
# A request to do something with a PIN, password or code said aloud (pilot.conversation.withheld): nothing runs.
# What a reply says when a secret was left out and the model wrote that it was noted or kept.
SECRET_LEFT_OUT = "I've left that out; I don't keep those."
_SOUNDS_KEPT = re.compile(r"\b(?:noted|saved|stored|kept|remembered|got it|i'?ll remember|made a note)\b", re.I)
# Said when the talk model's whole reply claimed work that does not exist (work_claims) and the words were not a
# request: the truth instead, in a few words.
NOTHING_RUNNING_SAID = "Nothing is running for that right now."
NOTHING_RUNNING_ASK = "Nothing is running for that yet. What would you like me to do?"
# Said when the whole reply was that nothing had been done, and the last task was (its own sentence).
LAST_DONE = "The last thing I did: {done}"
# Asked after Heliox pushed back on a costly step the person asked for and the reply asked nothing (debate).
STILL_GO_AHEAD = "Do you still want me to go ahead?"
# Said on a turn that gives way when every sentence the model wrote still pushed back (debate.pushes_back).
GIVE_WAY = "Okay, your call."
# Said for a statement of fact when every sentence the model wrote argued with it (debate.states_a_fact).
GOT_IT = "Okay."  # the same audio as the layer's other "Okay.": no new piece to make ahead
# The screen read for a spoken turn starts at the wake phrase (prewarm). At the turn it is waited for this long at
# most, and the request goes without it when it is not there: on the first turn after start-up it took 0.55 to 0.75
# s, and every later one 0.00 (the bench, 13 November). A read started more than SCREEN_FRESH_SECONDS before the turn
# is not used: the person may have moved to another window.
SCREEN_WAIT_SECONDS = 0.15
SCREEN_FRESH_SECONDS = 8.0
HOLD_AFTER_SECONDS = 2.0  # no first sentence yet: a short holding phrase, so the wait is not silent
HOLD_PHRASES = ("One moment.", "Let me think.", "Give me a second.", "Just a second.")
# When the holding phrase is said (_may_hold). With the speech store its audio is ready-made, so it costs no synthesis,
# but a filler before every answer is worse than silence. So it is said only when the model has sent no text at all
# HOLD_NO_TEXT_SECONDS after the request (on 13 November, 2 of 12 model turns: the slowest), or no sentence is ready
# HOLD_AFTER_SECONDS after it (text came, but no sentence yet). Never twice in a row, never within HOLD_GAP_SECONDS
# of the last one, and never once the answer's first sentence is ready (it would only delay it).
HOLD_NO_TEXT_SECONDS = 1.2
HOLD_GAP_SECONDS = 60.0
# In the companion acceptance run (24 November) 11 of 11 holding phrases heard were cut by the answer 0 to 0.6 s after
# they began: HOLD_NO_TEXT_SECONDS is about the median wait for the model's first text. A holding phrase now starts only
# once the wait is this much longer than the median of the last HOLD_HISTORY spoken turns' waits for a first sentence.
HOLD_LATE_SECONDS = 1.0
HOLD_HISTORY = 8
LOCAL_LOADING = "Loading the local model, one moment."
SPOKEN_WORD_CAP = (
    25  # about 10 seconds of speech: a sentence that would go past it is not started (the prompt asks for 20)
)
# The spoken cap when the person set an answer length (the context tells the model the same).
PERSONAL_WORD_CAPS = {"short": 15, "detailed": 60}
OFFER_SECONDS = 60.0  # how long "Do you want me to ...?" waits for a yes
YES = frozenset(
    {
        "yes", "yeah", "yep", "sure", "ok", "okay", "please", "yes please", "please do", "do it", "go ahead",
        "yes do it", "yes go ahead", "sure go ahead", "go for it", "yes thanks", "yeah please", "sure please",
    }
)  # fmt: skip
_QUESTION_WORDS = re.compile(r"^(?:how|what|why|when|where|which|who|whats|what's|hows|how's)\b")
_ASKS_TO_ACT = re.compile(r"^(?:can|could|would|will) you\b|^please\b")
DOUBTFUL = "doubtful_follow_up"
# Whether Heliox kept or changed something is never the model's to say (three paid runs: it claimed saves that
# did not happen and denied one that did). A request to keep something or behave differently that no handler
# took gets one fixed, true sentence, by kind; "did you get that?" right after is answered from the record.
NOT_KEPT = (
    (
        re.compile(r"\b(?:call me|my name is|my name's|i'm called)\b", re.I),
        'I didn\'t change your name. Say "call me" and then the name.',
    ),
    (
        re.compile(r"\b(?:quiet|interrupt|interrupting|speak up|suggest|suggesting|offers?)\b", re.I),
        'I didn\'t change when I speak up. Say "stay quiet unless I ask", or "you can speak up again".',
    ),
    (
        re.compile(r"\b(?:short|shorter|brief|detail|detailed|longer)\b", re.I),
        'I didn\'t change how long my answers are. Say "keep it short" or "be detailed".',
    ),
    (
        re.compile(r"\b(?:remember|keep in mind|note|forget)\b", re.I),
        'I didn\'t keep that. Say "remember that" and then the fact.',
    ),
)
NOT_CHANGED = 'I didn\'t change anything. Say "remember that" and the fact to keep it, or use Settings.'
# "Remember that ..." that no handler kept (the fact had no verb or was too short to keep, or the profile was not
# ready): the instruction above would ask for what they just said.
ALREADY_ASKED_TO_KEEP = re.compile(
    r"^(?:(?:no|ok|okay|and|oh|so|hey heliox|please)\s+)*(?:remember|note|keep in mind|bear in mind)(?: that)?\s+\S"
)
NOT_KEPT_AS_SAID = (
    'I didn\'t keep that. Tell me the whole fact in one sentence, like "remember that the stand-up is at ten".'
)
DID_YOU = re.compile(
    r"^(?:so |and |ok |okay |wait |hey heliox,? )?(?:did you (?:get|save|keep|store|catch|change|do|note) "
    r"(?:that|it|this|my name)(?: right| down)?|what did you (?:just )?do|did that work|is that (?:saved|done|kept)"
    r"|have you (?:saved|got|kept) (?:that|it))$"
)
DONE_SECONDS = 60.0  # how long "did you get that?" is about the turn before
# Words that start a stop, a denial or an undo (the listener's own rule): never answered early.
_CONTROL_START = re.compile(
    r"^(?:stop|wait|hold on|no|nope|cancel|never ?mind|undo|skip|don'?t|do not|not (?:that|now)|actually|instead|"
    r"go ahead|continue|that'?s (?:it|enough|all)|enough)\b"
)
# "Thanks" on its own (after normalize): the whole sentence, so "thanks, now open Notepad" is never taken here.
THANKS = re.compile(
    r"^(?:(?:ok(?:ay)?|great|perfect|cool|nice|lovely|brilliant|awesome) )?"
    r"(?:thanks|thank you|thank you so much|thanks a lot|thanks so much|many thanks|cheers|ta)"
    r"(?: (?:heliox|very much|again|mate))?$"
)


def hold_due(limit: float, usual: float) -> float:
    """Seconds into the wait at which the holding phrase may start: its own limit, or HOLD_LATE_SECONDS past the
    usual wait for a first sentence (``usual``, 0 when there is no history yet), whichever is later."""
    return max(limit, usual + HOLD_LATE_SECONDS) if usual > 0 else limit


def ends_with_question(sentence: str) -> bool:
    return sentence.rstrip().rstrip("\"')]").endswith("?")


# The rest of a reply the person talked over, asked for: said from what was written, for two minutes.
WHAT_WERE_YOU_SAYING = re.compile(
    r"^(?:sorry,? )?(?:what were you saying|you were saying|go on|carry on|keep going|continue|"
    r"finish what you were saying|what were you going to say|sorry,? go on|go ahead,? finish)$"
)
UNSAID_SECONDS = 120.0
_RESUME_LEAD = re.compile(
    r"^(?:as i was saying|like i was saying|as i said|to pick up where i left off|going back to what i was saying)"
    r"\s*[,:]?\s*",
    re.IGNORECASE,
)


# An offer tucked into a question after "or" ("Do you have a backup, or should I look for space elsewhere first?"):
# the offer rules only see a sentence that starts with one. The question is kept, the offer is not.
_EMBEDDED_OFFER = re.compile(
    r",?\s+or\s+(?:should i|shall i|do you want me to|want me to|would you like me to|i can|i could)\b[^?]*\?\s*$",
    re.IGNORECASE,
)


def _without_embedded_offer(sentence: str) -> str:
    if not sentence.rstrip().endswith("?"):
        return sentence
    kept = _EMBEDDED_OFFER.sub("?", sentence)
    return kept if len(kept.split()) >= 2 else sentence


def _without_resume_lead(sentence: str) -> str:
    rest = _RESUME_LEAD.sub("", sentence, count=1)
    if rest == sentence or not rest:
        return sentence
    return rest[:1].upper() + rest[1:]


# "Are you there?": the person checks Heliox is listening.
ARE_YOU_THERE = re.compile(
    r"^(?:are you (?:still )?there|you there|are you (?:still )?listening|can you hear me|are you awake|"
    r"hello,? are you there|you still there)$"
)
HERE = "I'm here."
# The person says Heliox's last reply was wrong.
CORRECTED = re.compile(
    r"^(?:no,? )?(?:that'?s|that is|you'?re|you are) (?:wrong|not right|incorrect|not true|not it)\b"
    r"|^(?:no,? )?(?:wrong|that'?s wrong|not quite)\b|^no,? it'?s not\b|^no,? it isn'?t\b"
)


def _reach_limited() -> bool:
    try:
        from pilot.server import REACH_LIMITED
    except Exception:
        return False
    return bool(REACH_LIMITED.get())


def _waiting(queue: asyncio.Queue[str | None]) -> list[str]:
    """The sentences already written and not yet said when the person talked over the reply."""
    waiting: list[str] = []
    while not queue.empty():
        item = queue.get_nowait()
        if item:
            waiting.append(item.strip())
    return waiting


# "Okay." on its own: the person acknowledges. YES (an offer's yes) is checked before this, with an offer open.
BARE_ACK = re.compile(
    r"^(?:ok(?:ay)?|okay then|alright|all right|right|got it|gotcha|cool|fine|good|great|nice|perfect|"
    r"i see|makes sense|fair enough|understood|noted|mm+|hmm+|mhm|uh huh)$"
)
# After a statement that asks for nothing: Heliox talking about what it can't check ("I can't confirm it's still
# open, though."), and a sentence offering to do something.
HEDGE = re.compile(
    r"^(?:but |though )?i (?:can't|cannot|can not|couldn't|haven't|have not|don't|do not) "
    r"(?:confirm|check|tell|see|verify|know|be sure)\b"
)
OFFER = re.compile(
    r"^(?:want me to|do you want me to|would you like me to|should i|shall i|i can|i could|if you want i can|"
    r"if you like i can)(?!'t|n't| not)\b"
)
# What a statement hears when every sentence the model wrote was dropped (an offer the rules did not allow): a sign
# it was heard, never silence after the wake phrase.
HEARD_YOU = "Right."
_OFFER_LEAD = re.compile(
    r"^(?:want me to|do you want me to|would you like me to|should i|shall i|i can|i could|if you want,? i can|"
    r"if you like,? i can)\s+",
    re.IGNORECASE,
)


def offered_request(sentence: str) -> str:
    """ "Want me to list the biggest folders?" -> "List the biggest folders": what a yes would ask for."""
    rest = _OFFER_LEAD.sub("", sentence.strip()).rstrip(" ?.!")
    return rest[:1].upper() + rest[1:]


_POLITE_LEAD = frozenset({"please", "can", "could", "would", "will", "you", "kindly", "just", "go", "ahead", "and"})
_TO_THEIRS = {"my": "your", "me": "you", "mine": "yours", "myself": "yourself", "i": "you", "i'm": "you're"}
_SAY_LEAD = re.compile(r"^(?:okay,?\s+|sure,?\s+)?(?:i'?ll|i will|let me)\s+(?P<rest>.+?)[.!]?$", re.IGNORECASE)


def _imperative(text: str, *, theirs: bool) -> str:
    """ "Check my disk space." -> "check your disk space": what would be done, as an imperative Heliox can offer; ""
    when the words are a question or do not start with a verb Heliox acts on (then nothing is spliced in)."""
    from pilot.conversation import catalog_words
    from pilot.conversation.router import ACTION_VERBS

    words = " ".join(str(text or "").split()).rstrip(".!?").split()
    while words and words[0].casefold().strip(",") in _POLITE_LEAD:
        words = words[1:]
    if not words or words[0].casefold() not in ACTION_VERBS.keys() | catalog_words.VERBS:
        return ""
    if theirs:
        words = [_TO_THEIRS.get(word.casefold(), word) for word in words]
    return " ".join([words[0].casefold(), *words[1:]])


def offer_sentence(intent: HandoverIntent, *, still: bool = False) -> str:
    """ "Do you want me to check your disk space?": built from an imperative form of what would be done (the request,
    or the model's own "I'll ..." sentence), never by splicing a question in ("Do you want me to how do I ...?"). When
    neither is one, the neutral "Do you want me to do that?"."""
    ask = "Do you still want me to" if still else "Do you want me to"
    said = _SAY_LEAD.match(" ".join((intent.say or "").split()))
    action = _imperative(intent.request, theirs=True) or (_imperative(said.group("rest"), theirs=False) if said else "")
    return f"{ask} {action}?" if action else f"{ask} do that?"


RECENT_REPLIES = 3  # a sentence Heliox said in its last three replies is not said again unprompted
SENTENCE = re.compile(r"(?<=[.!?])\s+")


THANKS_REPLIES = ("You're welcome.", "Any time.", "Sure.", "Glad to help.")


def _safe_call(source: Any, default: Any) -> Any:
    try:
        return source() if source is not None else default
    except Exception:
        return default


CARRY_SECONDS = 10.0  # a joined sentence does not repeat a company line its first half said this recently
ASK_WHAT = "Which ones do you mean?"
ASK_MORE = "Could you tell me a bit more?"
SORRY = "Sorry?"
LOST_MID_REPLY = "I lost the connection there."
# No text from a cloud model by then: it is treated as not answering. A local model may be loading into memory.
FIRST_TEXT_DEADLINE = 4.5  # the holding phrase at 2 s, then at most 2.5 s more of quiet
LOCAL_FIRST_TEXT_DEADLINE = 90.0
PROVIDER_NAMES = {
    "claude": "Anthropic",
    "openai": "OpenAI",
    "openrouter": "OpenRouter",
    "gemini": "Google",
    "meta": "Meta",
}


@dataclass
class TurnResult:
    """What the server needs back from ``take``."""

    done: bool  # the layer answered; nothing goes to the planner
    planner_input: str = ""
    intent: HandoverIntent | None = None
    target: HandoverTarget = HandoverTarget.FULL_PLANNER
    source: str = "voice"  # "voice" or "typed"
    understood: bool = True  # False: the turn was not understood and opens nothing (the listener is told)
    withdrawn: bool = False  # replaced by the joined sentence: nothing more is said for this turn
    # The conversation before a hand-over, for the planner (and the person's own lines for the reviewers).
    context: HandoverContext | None = None
    _before: list[Any] = field(default_factory=list)
    _sink: Any = None  # the sink for this turn when it is not the layer's own (typed chat)
    quick: QuickPlan | None = None  # the one-action plan for the quick road, when there is one
    route: Route | None = None
    # Heliox's reason against a small step it does anyway, said after the acknowledgement (pilot.conversation.debate).
    concern: str = ""
    own_plan: bool = False  # the person stated their own plan and asked Heliox for nothing (debate.own_plan)
    withheld: bool = False  # the words held a secret, taken out before anything else saw them (withheld)
    # The reason against a costly step asked for directly, being asked of the model beside the planner (debate):
    # said by the company before the approval sentence. None for every other hand-over.
    _concern: asyncio.Future[str] | None = None
    timings: dict[str, float] = field(default_factory=dict)
    trace: list[tuple[str, float]] = field(default_factory=list)  # (name, monotonic) stamps (pilot.conversation.trace)
    spoken: list[str] = field(default_factory=list)
    _layer: Any = None
    _company: asyncio.Task[None] | None = None
    _look: str | None = None  # the one look this request was given, for the planner if it is handed over

    def keep_company(self, *, acknowledge: bool = True) -> asyncio.Task[None]:
        """Start the acknowledgement and progress speech; the server cancels it when the planner returns.

        ``acknowledge=False``: the acknowledgement was already said for this request (the first half of a sentence
        split at a pause); progress and the approval pointer are said as usual."""
        assert self._layer is not None and self.intent is not None
        self._company = self._layer._start_company(self, acknowledge=acknowledge)
        return self._company

    def execute_params(self) -> dict[str, Any]:
        """What the server adds to the planner call, each only as an object (never text a client could send): the
        quick plan, used once, and the conversation before the request."""
        params: dict[str, Any] = {}
        if self.quick is not None:
            params["_quick_plan"] = self.quick.plan
        if self.context is not None:
            params["_conversation_context"] = self.context
        return params

    def spoken_result(self, result: str, status: str = "success") -> str:
        """The result in a sentence ("" leaves the server's own wording): on the quick road a state read in words, a
        done action briefly, a failure with what failed; on the planner's, from its end state (action_talk)."""
        if self.quick is None:
            return result_sentence(status, result)
        return quick_result_sentence(self.quick, result, status)

    def finish(self, status: str, result: str, said: str = "") -> None:
        """The planner's outcome, for the conversation: the next question can refer to it. ``said``: the words the
        person heard for it, which are what the conversation keeps (the raw result is the task's own record)."""
        if self._layer is not None:
            self._layer._finished(self, status, result, said)


def _hum_stamp(turn: str, path: str, hum: str, reason: str) -> None:
    """The hum's decision on the speech trace (pilot.system.speech_trace), for the end-to-end measurement."""
    from pilot.system import speech_trace

    speech_trace.emit("hum decided", turn=turn, at=time.monotonic(), path=path, hum=hum, reason=reason)


@dataclass
class _EarlyHum:
    """A hum decided when the listener's turn ended (ConversationLayer.hum_at_turn_end), before the turn reached the
    layer; the turn's own answer takes it over (_answer_from) instead of deciding again."""

    turn_id: str
    phrase: str
    acked: asyncio.Event = field(default_factory=asyncio.Event)
    content_handed: list[bool] = field(default_factory=lambda: [False])
    queue: asyncio.Queue[Any] | None = None
    task: asyncio.Future[Any] | None = None
    playing: bool = False


class ConversationLayer:
    def __init__(
        self,
        *,
        sink: Sink,
        model: Callable[[], FastModel | None],
        sources: ContextSources | None = None,
        enabled: Callable[[], bool] = lambda: True,
        user_speaking: Callable[[], bool] = lambda: False,
        task_status: Callable[[], dict[str, Any]] = dict,
        clock: Callable[[], float] = time.monotonic,
        context_chars: int = 1400,
        hold_after: float = HOLD_AFTER_SECONDS,
        first_text_deadline: float = FIRST_TEXT_DEADLINE,
        prepare: Callable[[str], None] | None = None,
        addressed: Callable[[], str] = lambda: "",
        not_understood: Callable[[], None] = lambda: None,
        search_url: Callable[[], str] = lambda: "",
        turn_ended: Callable[[], float | None] = lambda: None,
        screen_text_ok: Callable[[], bool] = lambda: False,
        provisional_setting: Callable[[], str] = lambda: "off",
        provisional_drops_per_day: Callable[[], int] = lambda: prov.DROPS_PER_DAY,
        acknowledge: Callable[[], bool] = lambda: False,
        disagree: Callable[[], str] = lambda: "off",
        ready_made: Callable[[str], bool] = lambda _text: True,
        ack_draw: Callable[[], float] = random.random,
    ) -> None:
        self._sink = sink
        self._model = model
        self.sources = sources or ContextSources()
        self._enabled = enabled
        self._user_speaking = user_speaking
        self._task_status = task_status
        self._clock = clock
        self._context_chars = context_chars
        self.memory = ConversationMemory(clock=clock)
        self._active: asyncio.Task[Any] | None = None
        self._explained: set[str] = set()
        self._offer: tuple[float, HandoverIntent, Any] | None = None  # (when, what, its quick plan) awaiting a yes
        self._last_fallback = ""
        self._background: set[asyncio.Task[Any]] = set()
        self._last_hold = ""
        self._hold_after = hold_after
        self._hold_no_text = min(HOLD_NO_TEXT_SECONDS, hold_after)
        self._held_last_turn = False  # the turn before had a holding phrase: this one does not
        self._last_hold_at = float("-inf")
        # How long the last spoken turns waited for their first sentence (seconds, the layer's clock): the holding
        # phrase waits past the usual wait (_usual_first_sentence), so the answer does not cut it a moment later.
        self._first_sentence_waits: collections.deque[float] = collections.deque(maxlen=HOLD_HISTORY)
        self._screen_read: tuple[float, Any] | None = None  # (started, task) of the screen read under way
        self._first_text_deadline = first_text_deadline
        self._said_loading = False
        # Synthesise the next sentence while this one plays (one ahead only), and when the person's last word ended.
        self._prepare = prepare
        # How the turn reached Heliox ("wake", "button", "follow_up", "doubtful_follow_up"; "" unknown), and how to
        # tell the listener a turn was not understood so its follow-up window is not extended.
        self._addressed = addressed
        self._not_understood = not_understood
        self._sorry_said = False
        self._said_local_slow = False  # "the model on this computer is slow the first time" said once
        self._company_said: tuple[str, float] | None = None  # the last company line said, and when
        self._last_thanks = ""  # the last reply to a plain thanks: the next one is different
        self._unsaid: tuple[str, float] | None = None  # the rest of a reply the person talked over, and when
        self._cut_heard: list[str] = []  # what was heard of that reply, sentence by sentence (normalized)
        self._thanks_said = 0
        self._search_url = search_url
        # Whether the planner's model may be given screen text (conversation.share_screen_text), and whether the
        # fast model was shown some in this conversation (then Heliox's lines may repeat it).
        self._screen_text_ok = screen_text_ok
        self._saw_screen_text = False
        self._turn_ended = turn_ended
        self._last_ack = ""
        # The last turn Heliox answered in code: (its answer, what it changed, when). None: the last turn was not.
        self._last_done: tuple[str, tuple[str, ...], float] | None = None
        self.last_result = ""
        self.turns: list[TurnResult] = []  # recent turns, for measurement and the debug log
        # Answers started on the listener's words before the turn was confirmed (pilot.conversation.provisional).
        self._provisional_setting = provisional_setting
        self._acknowledge = acknowledge  # conversation.acknowledge (pilot.conversation.acknowledge)
        # Whether the voice has the audio of a sentence made ahead: an acknowledgement is said only from that audio.
        self._ready_made = ready_made
        self._ack_draw = ack_draw  # a number in [0, 1) for acknowledge.hum_allowed
        self._model_turns = 0  # spoken and typed turns that went to the model
        self._ack_turn: int | None = None  # the model turn that last had an acknowledgement heard
        self._hum_run = 0  # spoken model turns in a row, up to the last one, that had a hum heard
        # Hums decided when the listener's turn ended, before the turn reached this layer: turn id -> its record.
        self._early_hums: dict[str, _EarlyHum] = {}
        self._last_hum = ""  # the last acknowledgement said (an action's own words in _last_ack do not count)
        self._last_ack = ""
        self.provisional = prov.ProvisionalAnswers(clock=clock, drops_per_day=provisional_drops_per_day)
        # Disagreeing with a decision, then giving way (conversation.disagree, pilot.conversation.debate).
        self.debate = dbt.Debate(disagree)
        # A costly step Heliox pushed back on while the reply asked its own question: "do it anyway" hands it over.
        self._pending_step: tuple[float, HandoverIntent] | None = None
        self._provisional_lines: dict[str, str] = {}  # turn id -> the disagreement line its provisional answer had
        self._debate_offer = False  # the waiting offer came from a disagreement: "do it anyway" is a yes to it
        self._own_plan_open = False  # the person stated their own plan and has asked Heliox for nothing since
        self._debate_words = ("", "")  # (this turn's words, the words the debate reads for it)

    # ── the server's hooks ──

    def interrupt(self) -> bool:
        """A new utterance arrived or the person talked over Heliox: stop generating and speaking now."""
        task = self._active
        if task is not None and not task.done():
            task.cancel()
            return True
        return False

    def prewarm(self) -> None:
        """The person started talking to Heliox: have the fast model ready (built, its SDK imported) before the turn
        ends. Cheap after the first call."""
        if not self._enabled():
            return
        try:
            model = self._model()
        except Exception:
            logger.debug("Could not prepare the fast model", exc_info=True)
            return
        warm = getattr(model, "warm", None)
        if callable(warm):
            try:
                task = asyncio.get_running_loop().create_task(warm())
            except RuntimeError:
                return
            self._background.add(task)
            task.add_done_callback(self._background.discard)
        self._prefetch_screen(model)

    def _prefetch_screen(self, model: Any) -> None:
        """Start reading the screen while the person is still talking, so the turn finds it ready. At most one read
        at a time; the turn decides whether the result is fresh enough to use (_screen_for_turn)."""
        if self.sources.screen_async is None:
            return
        running = self._screen_read
        if running is not None and not running[1].done():
            return
        try:
            task = asyncio.get_running_loop().create_task(
                self.sources.screen_async(bool(getattr(model, "local", False)))
            )
        except RuntimeError:
            return
        self._screen_read = (self._clock(), task)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _screen_for_turn(self, model: Any) -> Any:
        """The screen for this turn's context: the read started at the wake phrase when it is fresh, else a new one,
        waited for SCREEN_WAIT_SECONDS at most. None when it is not there in time: the request never waits longer."""
        if self.sources.screen_async is None:
            return self.sources.screen()
        started = self._screen_read
        self._screen_read = None
        if started is None or self._clock() - started[0] > SCREEN_FRESH_SECONDS:
            self._prefetch_screen(model)
            started, self._screen_read = self._screen_read, None
            if started is None:
                return None
        task = started[1]
        try:
            async with asyncio.timeout(SCREEN_WAIT_SECONDS):  # not wait_for: it can lose a cancellation before 3.12
                return await asyncio.shield(task)
        except Exception:
            return None  # not available here, or too slow to wait for: the read goes on, unused

    def _wants_a_look(self, text: str) -> bool:
        """Whether this question means the window in front while nothing is known of it, and may be given a look: not
        from a follow-up in a room that is not quiet."""
        if self.sources.asked_look is None or _reach_limited():
            return False
        try:
            return bool(self.sources.look_wanted(text))
        except Exception:
            return False

    async def _asked_look(self, text: str, result: TurnResult) -> Any:
        """The app in front for a question that means it, from one look; None for any other question, and when it could
        not be told. The look stays with the request, so a hand-over takes no second one."""
        if not self._wants_a_look(text):
            return None
        try:
            result._look = ""
            screen, result._look = await self.sources.asked_look()
            return screen
        except Exception:
            logger.debug("No look for the question", exc_info=True)
            return None

    # ── provisional answers (conv_interfaces.md, section c) ──

    def provisional_on(self, model: Any) -> bool:
        """The setting: "on" for every model; "auto" for a cloud model only when the measured adoption rate earns
        it (a model on this computer would share the cores the accurate recognition pass needs); "off" never."""
        try:
            setting = str(self._provisional_setting() or "auto").strip().casefold()
        except Exception:
            setting = "off"
        if setting == "on":
            return True
        if setting != "auto" or getattr(model, "local", False):
            return False
        rate = prov.MEASURED_ADOPTION_RATE
        return rate is not None and rate >= prov.AUTO_ADOPTION_RATE

    def begin_provisional(self, turn_id: str, words: str, addressed: str) -> bool:
        """Start the fast model on the words the listener has now, holding everything it says until the final words
        for ``turn_id`` arrive. True if it started. Only for an utterance known to be addressed to Heliox before its
        end, and only when the words would be answered by the fast model in speech."""
        if addressed not in prov.ADDRESSED or not turn_id or not self._enabled():
            return False
        if len(prov.normalise(words).split()) < prov.MIN_WORDS:
            return False
        if self.memory.kept_form(words) != words:
            return False  # a secret said aloud: the turn itself takes it out before any model sees the words
        fixed = misheard_command(words, addressed=addressed)
        text = fixed if fixed is not None else words
        if self._wants_a_look(text):
            return False  # the one look a question is given is taken for its final words, not for a guess at them
        decided = route(text, conversation_open=self.memory.open)
        if decided.kind in (TurnKind.ACTION, TurnKind.CONTROL, TurnKind.UNCLEAR) or _CONTROL_START.match(
            normalize(text)
        ):
            return False  # a request to act, a control word or unclear words: those roads never start early
        offer = self._offer
        if offer is not None and normalize(text) in YES:
            return False
        try:
            model = self._model()
        except Exception:
            return False
        if model is None or not getattr(model, "streams", False) or not self.provisional_on(model):
            return False
        refused = self.provisional.refusal(model)
        if refused:
            logger.info("No provisional answer for %s (%s)", turn_id, refused)
            return False
        held = prov.Provisional(
            turn_id=turn_id,
            words=words,
            addressed=addressed,
            started=self._clock(),
            model=model,
            before=self.memory.recent(),
        )

        stance = self.debate.context_line(normalize(text))
        self._provisional_lines[turn_id] = stance

        async def build() -> tuple[list[dict[str, str]], Any]:
            screen = await self._screen_for_early(model)
            messages = build_messages(
                text, self.sources, self.memory, budget=self._context_chars, screen=screen, stance=stance
            )
            return messages, screen

        self.provisional.add(held)
        held.task = asyncio.ensure_future(prov.pump(held, self._talk_prompt(model, typed=False), build))
        self._background.add(held.task)
        held.task.add_done_callback(self._background.discard)
        try:
            asyncio.get_running_loop().call_later(prov.FINAL_WITHIN_SECONDS, self.provisional.expire, held)
        except RuntimeError:
            pass
        logger.info("Provisional answer started for %s", turn_id)
        return True

    def cancel_provisional(self, turn_id: str, reason: str) -> None:
        """The listener: the person carried on, the addressing rule did not take the utterance, or it was dropped."""
        self.provisional.drop(turn_id, reason or "dropped")
        self._provisional_lines.pop(turn_id, None)
        if reason != "words_changed":
            self._drop_early_hum(turn_id)  # not for Heliox after all, or the person went on: no hum

    # ── the hum, decided when the turn ends (pilot.conversation.acknowledge) ──

    def hum_at_turn_end(self, turn_id: str, words: str, ended: float) -> bool:
        """The listener's turn has just ended on words already known to be addressed (the wake phrase or the button):
        decide the hum now, by the same rules as at the hand-over, instead of when the turn reaches this layer. Said
        ACK_AFTER_SECONDS after the last word at the earliest, and never once the answer's first text is there. True
        if one is due."""
        if not turn_id or turn_id in self._early_hums or not self._enabled():
            return False
        if not isinstance(ended, float) or not bool(_safe_call(self._acknowledge, False)):
            return False
        decided = route(words, conversation_open=self.memory.open)
        if decided.kind in (TurnKind.ACTION, TurnKind.CONTROL, TurnKind.UNCLEAR):
            return False  # an action's own acknowledgement, a stop, or words nobody can answer: not this road
        held = self.provisional.get(turn_id)
        if held is not None and held.first_text_at is not None:
            _hum_stamp(turn_id, "turn end", "", "answer ready")
            return False  # the answer's first text is already there: it goes first
        hum = next_acknowledgement(
            self._last_hum, ready=lambda h: _safe_call(lambda: self._ready_made(h), False) is True
        )
        if not (
            wants_acknowledgement(
                words, typed=False, ended=ended, statement=decided.reason == "statement", enabled=True
            )
            and bool(hum)
            and hum_allowed(self._hum_run, self._ack_draw)
        ):
            _hum_stamp(turn_id, "turn end", "", "rules")
            return False
        _hum_stamp(turn_id, "turn end", hum, "")
        record = _EarlyHum(turn_id=turn_id, phrase=hum)
        self._early_hums = {turn_id: record}  # one at a time: an older one that never reached a turn is gone
        record.task = asyncio.ensure_future(self._hum_when_due(record, ended))
        self._background.add(record.task)
        record.task.add_done_callback(self._background.discard)
        return True

    def hum_playing(self, turn_id: str) -> bool:
        """This turn's own hum is being said: the dispatch of the same turn does not stop it."""
        record = self._early_hums.get(turn_id)
        return bool(record is not None and record.playing)

    def _drop_early_hum(self, turn_id: str) -> None:
        record = self._early_hums.pop(turn_id, None)
        if record is not None and record.task is not None and not record.task.done() and not record.playing:
            record.task.cancel()

    async def _hum_when_due(self, record: _EarlyHum, ended: float) -> None:
        due = ended + ACK_AFTER_SECONDS - self._clock()
        if due > 0:
            await asyncio.sleep(due)
        held = self.provisional.get(record.turn_id)
        if (
            record.content_handed[0]
            or (record.queue is not None and not record.queue.empty())
            or (held is not None and held.first_text_at is not None)
        ):
            return  # the answer is ready: it goes first, and nothing is said before it
        self._last_ack = self._last_hum = record.phrase
        from pilot.system import speech_trace

        speech_trace.emit("hum to the voice", turn=record.turn_id, at=time.monotonic())
        record.playing = True
        try:
            outcome = await self._sink(record.phrase, "task_narration", f"conv-ack:{record.turn_id}")
        finally:
            record.playing = False
        if outcome in HEARD:
            self._ack_turn = self._model_turns + 1
            record.acked.set()

    def provisional_dispatch(self, turn_id: str) -> None:
        """A voice dispatch starts: every provisional answer for another turn is dropped (a stop, a new request), and
        this one waits for the layer's turn to adopt it."""
        self.provisional.drop_others(turn_id)
        prov.dispatch_turn.set(turn_id)

    def provisional_done(self, turn_id: str) -> None:
        """The voice dispatch for ``turn_id`` has ended: a provisional answer it did not adopt is dropped."""
        self.provisional.finish(turn_id)
        self._provisional_lines.pop(turn_id, None)
        self._drop_early_hum(turn_id)  # the turn never reached the model's road: a hum not yet said never is

    async def _screen_for_early(self, model: Any) -> Any:
        """The screen for an answer started before the turn settled: the read started at the wake phrase when it is
        fresh (left in place for the turn itself, if it asks the model afresh), else a new read."""
        started = self._screen_read
        if self.sources.screen_async is not None and started is not None:
            if self._clock() - started[0] <= SCREEN_FRESH_SECONDS:
                try:
                    async with asyncio.timeout(SCREEN_WAIT_SECONDS):
                        return await asyncio.shield(started[1])
                except Exception:
                    return None
        return await self._read_screen(model)

    async def _read_screen(self, model: Any) -> Any:
        """What the screen shows, for the fast model's context, as _answer reads it."""
        if self.sources.screen_async is not None:
            try:
                async with asyncio.timeout(0.5):
                    return await self.sources.screen_async(bool(getattr(model, "local", False)))
            except Exception:
                return None
        return self.sources.screen()

    def _adoptable(self, text: str, decided: Route, source: str) -> prov.Provisional | None:
        """The provisional answer this turn can take over: the same turn, the same words, the conversation as it was,
        and the spoken fast-model road. Anything else drops it, and the turn asks the model itself."""
        turn_id = prov.dispatch_turn.get() if source == "voice" else ""
        held = self.provisional.claim(turn_id) if turn_id else None
        if held is None:
            return None
        if held.dropped:
            return None
        if not prov.same_words(held.words, text):
            self.provisional.not_adopted(held, "other_words")
            return None
        if decided.kind in (TurnKind.ACTION, TurnKind.CONTROL) or held.messages is None and held.finished:
            self.provisional.not_adopted(held, "other_road")
            return None
        if [(t.role, t.text, t.at) for t in self.memory.recent()] != [(t.role, t.text, t.at) for t in held.before]:
            self.provisional.not_adopted(held, "conversation_moved")
            return None
        if self._provisional_lines.pop(held.turn_id, "") != self.debate.context_line(self._debate_view(text)):
            # The disagreement moved on since the answer started (this turn gives way): the model is asked afresh.
            self.provisional.not_adopted(held, "conversation_moved")
            return None
        return held

    def _debate_view(self, text: str) -> str:
        """The words the debate reads for this turn: the person's, or HOLDS_COURSE for their plain \"yes\" that
        holds their own plan (set in _take)."""
        words = normalize(text)
        said, read = self._debate_words
        return read if said == words else words

    def clear(self) -> None:
        """The "new conversation" call: earlier turns no longer frame the next question."""
        self.interrupt()
        self.memory.clear()
        from pilot.conversation.withheld import forget_recent

        forget_recent()  # values taken out where the words began are no longer looked for either
        self.debate.reset()
        self._pending_step = None
        self._sorry_said = False
        self._saw_screen_text = False
        self.last_result = ""

    async def take(self, text: str, *, source: str = "voice", sink: Sink | None = None) -> TurnResult | None:
        """Handle one addressed utterance that no control or local handler took. None: the layer is off."""
        result = await self._take(text, source=source, sink=sink)
        if result is not None and result.withheld and not result.done:
            # Asked to do something with a secret, said aloud or typed: nothing is handed over (the planner would get
            # the words, and may run in the cloud, and a request whose point was the secret cannot be done without
            # it). One sentence says so, worded for how it arrived and saying what to do instead.
            logger.info("A request holding a secret was not handed over")
            result.intent, result.quick, result.context = None, None, None
            sentence = secret_not_used(result.planner_input or text, typed=result.source == "typed")
            await self._say_one(result, sentence, self._clock())
            result.done = True
        return result

    async def _take(self, text: str, *, source: str = "voice", sink: Sink | None = None) -> TurnResult | None:
        if not self._enabled():
            return None
        started = self._clock()
        if source == "voice":
            fixed = misheard_command(text, addressed=self._how_addressed())
            if fixed is not None:
                logger.info(
                    "Read %r, said right after the wake phrase, as the command %r", for_log(text), for_log(fixed)
                )
                text = fixed
        # A secret said aloud (a PIN, a password, a card number): from here on the turn holds it only as
        # "[left out: a PIN]". No model, store or planner gets it (pilot.conversation.withheld).
        kept = self.memory.kept_form(text)
        withheld = kept != text or MARK_START in kept  # also when the listener took it out where the words began
        text = kept
        decided = route(text, conversation_open=self.memory.open)
        result = TurnResult(done=False, planner_input=text, route=decided, _layer=self, source=source, _sink=sink)
        result.withheld = withheld
        if not self.memory.open:
            self._saw_screen_text = False
            self.debate.reset()  # a disagreement belongs to its conversation
        result._before = self.memory.recent()  # the turns before this one, for the planner's context
        result.timings["routed_ms"] = (self._clock() - started) * 1000
        result.trace = trace.current() or []
        trace.mark("route decided", route=decided.kind.value)
        try:
            ended = self._turn_ended()
        except Exception:
            ended = None
        if ended is not None:
            # On the same monotonic clock: how long recognition and dispatch took before this layer was asked.
            result.timings["last_word_to_take_ms"] = max(0.0, (started - ended) * 1000)
        self.turns = [*self.turns[-19:], result]
        logger.info("Conversation turn routed as %s (%s)", decided.kind.value, decided.reason)

        offer, self._offer = self._offer, None
        debate_offer, self._debate_offer = self._debate_offer, False
        words = normalize(text)
        stance = self.debate.stance
        # After Heliox said its concern about a costly step and asked once, "do it anyway" is a yes too; never while
        # an approval waits on the screen (voice does not approve, and the person may mean that dialog).
        kept_decision = (
            (debate_offer or (stance is not None and stance.offered))
            and dbt.go_ahead(words)
            and not self._approval_waiting()
        )
        if offer is not None and (words in YES or kept_decision) and self._clock() - offer[0] <= OFFER_SECONDS:
            # The person's yes to "Do you want me to ...?": their request, taken through the normal road with all
            # its reviews and approvals. It is never an approval of a pending plan: with one pending, the server
            # refuses a spoken yes before this layer is asked.
            if stance is not None and stance.offered:
                self.debate.close(settle=True)  # Heliox gives way: the step is done, and not argued again
            self.memory.add_user(text)
            result._before = self.memory.recent()  # with Heliox's offer and this yes; the request is the person's own
            return self._hand_over(result, offer[1], quick=offer[2])
        if decided.kind is not TurnKind.CONTROL and source == "voice" and self._how_addressed() == DOUBTFUL:
            # A follow-up the listener doubted was meant for Heliox: probably speech that was not addressed to it.
            # It is never sent to a model (overheard speech never reaches one), never acted on, not kept as
            # conversation, opens nothing, and at most one short "Sorry?" is said per conversation.
            result.understood = False
            result.done = True
            if not self._sorry_said:
                self._sorry_said = True
                outcome = await self._sink(SORRY, "final_answer", f"conv-sorry:{id(result)}")
                if outcome in HEARD:
                    result.spoken.append(SORRY)
            try:
                self._not_understood()
            except Exception:
                logger.debug("Could not tell the listener the turn was not understood", exc_info=True)
            return result
        step, self._pending_step = self._pending_step, None
        if (
            step is not None
            and dbt.go_ahead(words)
            and not self._approval_waiting()
            and self._clock() - step[0] <= OFFER_SECONDS
        ):
            # "Do it anyway" after Heliox pushed back on a costly step and asked a question of its own: the step is
            # handed over through the usual road, with every review and approval.
            self.debate.close(settle=True)
            self.memory.add_user(text)
            result._before = self.memory.recent()
            return self._hand_over(result, step[1])
        if (
            self.debate.stance is not None
            and decided.kind is TurnKind.ACTION
            and decided.verb in ("go", "do", "carry", "proceed")
            and dbt.go_ahead(words)
            and not self._approval_waiting()
        ):
            # "Go ahead anyway" after a disagreement reads as a request to "go": it is the person keeping their
            # decision, answered by the model, which gives way and hands over what was asked.
            decided = Route(TurnKind.CONVERSATION, "kept their decision after a disagreement")
            result.route = decided
        done, self._last_done = self._last_done, None
        settled = self._kept_or_changed(text, done)
        if settled is not None:
            # Answered in code, true by construction: the model is not asked whether anything was kept.
            self.memory.add_user(text)
            await self._say_one(result, settled, started)  # remembered there, as said
            if done is None:
                self._last_done = (settled, (), self._clock())  # "did you get that?" next: no
            result.done = True
            return result
        if ARE_YOU_THERE.match(normalize(text)):
            # A check-in, often after a long quiet: one short line from code, and nothing about the old topic.
            self.memory.add_user(text)
            await self._say_one(result, HERE, started)
            result.done = True
            return result
        if CORRECTED.match(normalize(text)) and self.memory.last_heliox():
            # "No, that's wrong": the last reply is marked wrong for the model (it gives the right answer, and the
            # wrong one is not given again later); the turn itself goes on to the model.
            self.memory.mark_last_wrong()
        rest = self._the_rest(text)
        if rest:
            # The rest of the reply the person talked over, said now that they asked for it; no model call.
            self.memory.add_user(text)
            for sentence in SENTENCE.split(rest):
                outcome = await self._say_one(result, clean_for_speech(sentence), started)
                if outcome in STOPPED:
                    break
            result.done = True
            return result
        thanked = self._thanks_reply(text, offer)
        if thanked:
            # A plain thanks with nothing pending: a short reply from code, with no model call and no wait.
            self.memory.add_user(text)
            await self._say_one(result, thanked, started)  # remembered there, as said
            result.done = True
            return result
        if self._nothing_open(offer) and BARE_ACK.match(normalize(text)):
            # "Okay." with nothing open: the person heard the answer and is done. Nothing is said, and the model is
            # not asked: given the conversation, it would answer the last question again.
            self.memory.add_user(text)
            result.done = True
            return result
        if decided.kind is TurnKind.ACTION:
            concern = self._direct_concern(text, decided, result)  # asked before this turn joins the conversation
            self.memory.add_user(text)
            self.debate.close(settle=True)  # a direct request: done as asked, nothing argued before it starts
            handed = self._hand_over(result, intent_from_route(decided, text))
            handed._concern = concern
            return handed
        # LOCAL here means the server's own handlers had no answer ("why did you say that?" with no card to
        # explain): it is talk, and the fast model answers from the conversation, as for any question.
        if decided.kind is TurnKind.CONTROL:
            self.memory.add_user(text)
            self.debate.close(settle=True)  # a stop or a no ends any disagreement; nothing waits for it
            await self._say_one(result, "Okay.", started)
            result.done = True
            return result

        if withheld and asks_to_use(text):
            # "Use my API key ... to send a request" reads as talk, and a model would answer it in words of its own.
            # It is a request that needs the secret: not done, and said by ``take`` like any other.
            self.memory.add_user(text)
            return result

        # The person's own plan ("I'm going to delete my only copy"): Heliox offers nothing for it, on this turn
        # and on the short replies that follow. A plain "yes" after Heliox questioned it holds their course.
        if dbt.own_plan(words):
            self._own_plan_open = True
        elif not (words in YES or dbt.insists(words) or dbt.go_ahead(words)):
            self._own_plan_open = False
        result.own_plan = self._own_plan_open
        holds = (
            self._own_plan_open
            and words in YES
            and offer is None
            and self.debate.stance is not None
            and not self.debate.stance.offered
        )
        self._debate_words = (words, dbt.HOLDS_COURSE if holds else words)
        self.debate.start_turn(self._debate_words[1])

        held = self._adoptable(text, decided, source)
        if held is not None:
            task = asyncio.ensure_future(self._adopt(held, text, decided, result, started))
        else:
            task = asyncio.ensure_future(self._answer(text, decided, result, started))
        self._active = task
        try:
            return await task
        except asyncio.CancelledError:
            if task.cancelled() and not _current_task_cancelling():
                # Cut off by the next utterance: the turn is over, nothing goes to the planner.
                result.done = True
                return result
            raise
        finally:
            if self._active is task:
                self._active = None
            if result.trace:
                logger.debug("Turn trace: %s", trace.summary(result.trace))

    # ── answering in words ──

    async def _answer(self, text: str, decided: Route, result: TurnResult, started: float) -> TurnResult:
        typed = result.source == "typed"
        sink = result._sink or self._sink
        model = None
        try:
            model = self._model()
        except Exception:
            logger.warning("The fast model could not be built", exc_info=True)
        if model is None:
            self.memory.add_user(text)
            await self._fallback(result, "none", decided, started)
            return result
        reading = self._clock()
        screen = await self._screen_for_turn(model) or await self._asked_look(text, result)
        if screen is not None and getattr(screen, "excerpt", ""):
            self._saw_screen_text = True
        sources = self.sources
        if _reach_limited():
            # A follow-up in a room that is not quiet: no profile, people or personal lines go with it.
            sources = dataclasses.replace(
                sources, profile_lines=list, extra=[], people=dict, things_due=lambda _text: ""
            )
        messages = build_messages(
            text,
            sources,
            self.memory,
            budget=self._context_chars,
            screen=screen,
            stance=self.debate.context_line(self._debate_view(text)),
        )
        trace.mark("context ready", screen_ms=round((self._clock() - reading) * 1000, 1))
        self.memory.add_user(text)
        return await self._answer_from(text, decided, result, started, model, messages)

    async def _adopt(
        self, held: prov.Provisional, text: str, decided: Route, result: TurnResult, started: float
    ) -> TurnResult:
        """The final words are the provisional ones: the running answer becomes this turn's own, said and kept
        exactly as if this turn had asked for it."""
        self.provisional.note_adopted(held)
        result.timings["provisional_ms"] = max(0.0, (started - held.started) * 1000)
        logger.info("Adopted the provisional answer for %s", held.turn_id)
        while held.messages is None and not held.finished:
            held._changed.clear()
            await held._changed.wait()
        if held.screen is not None and getattr(held.screen, "excerpt", ""):
            self._saw_screen_text = True
        self.memory.add_user(text)
        return await self._answer_from(text, decided, result, started, held.model, held.messages or [], held)

    async def _answer_from(
        self,
        text: str,
        decided: Route,
        result: TurnResult,
        started: float,
        model: Any,
        messages: list[dict[str, str]],
        adopted: prov.Provisional | None = None,
    ) -> TurnResult:
        """Speak the model's answer as it streams (``adopted``: a provisional answer taken over, already running)."""
        typed = result.source == "typed"
        sink = result._sink or self._sink
        # The grounds hold a to-do with a time and no day: a day it never carried, and the person never said, is not
        # said (due.invented_day: the sentence goes whole). What the person said in this conversation counts as said.
        sent_context = str(messages[-1].get("content", "")) if messages else ""
        no_day_item = "day not said" in sent_context
        # A to-do or reminder line went with the request: a duration the reply states must be the one counted in code.
        due_grounds = "On their to-do list and reminders" in sent_context
        today_name = _safe_call(lambda: self.sources.now().strftime("%A"), "")
        asked_which_day = False  # WHICH_DAY said in place of a sentence, once per reply
        said_before = " ".join([text, *(t.text for t in self.memory.recent() if t.role == "user")])
        # A question asking for a plain fact: a hedge at the end of a short answer is not said (style.without_hedge_tail).
        asked_a_fact = decided.kind is TurnKind.CONVERSATION and (
            ends_with_question(text) or bool(_QUESTION_WORDS.match(normalize(text)))
        )
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        act_text: list[str] = []
        failure: list[str] = []
        promised: list[str] = []
        late_act: list[
            bool
        ] = []  # an ACT line came after words: never spoken, and it hands over only if nothing held back
        stance_line = dbt.StanceFilter()  # the reply's last line when it disagrees: read, never spoken
        held_back: list[str] = []  # sentences not said because this turn gives way and they still pushed back
        written: list[str] = []  # every sentence the reply wrote, said or not: the second signal reads them
        stance_topics: list[str] = []  # the same line written in another case, as a sentence of its own
        false_claims: list[str] = []  # sentences claiming work that does not exist: never said (work_claims)
        denied_work = False  # a sentence said that finished work was not done: never said either
        truth = _safe_call(self.sources.task_state, {})  # what Heliox is really doing, as the model was told

        async def put(sentence: str) -> None:
            trace.mark_once("first sentence complete")
            written.append(str(sentence))
            await queue.put(sentence)

        async def produce() -> None:
            splitter: Any = TextChunker() if typed else SentenceSplitter()
            mode: bool | None = None  # True: an ACT line, False: words to speak, None: too early to tell
            head = ""
            tail = ""  # the end of the words when it could start an ACT line ("AC"), held until the next piece
            count = 0
            warm = getattr(model, "connection_warm", None)
            trace.mark("request sent", warm=bool(warm()) if callable(warm) and adopted is None else None)
            stream = (
                adopted.replay()
                if adopted is not None
                else stream_with_retry(model, self._talk_prompt(model, typed=typed), messages)
            )
            # A cloud model that has said nothing by the deadline is not answering; a local one may be loading.
            deadline = LOCAL_FIRST_TEXT_DEADLINE if getattr(model, "local", False) else self._first_text_deadline
            limit_sentences = 10_000 if typed else MAX_SENTENCES
            try:
                async with asyncio.timeout(deadline) as limit:
                    async for fragment in stream:
                        if limit.when() is not None:
                            limit.reschedule(None)  # text arrived: no deadline for the rest of the reply
                        if "first_token_ms" not in result.timings:
                            trace.mark("model first text")
                            result.timings["first_token_ms"] = (self._clock() - started) * 1000
                            answered = getattr(model, "note_answered", None)
                            if callable(answered):
                                answered()
                        fragment = stance_line.feed(fragment)
                        if not fragment:
                            continue
                        if mode is None:
                            head += fragment
                            mode = looks_like_act(head)
                            if mode is None:
                                continue
                            fragment, head = head, ""
                        if mode:
                            act_text.append(fragment)
                            continue
                        tail += fragment
                        at = late_act_at(tail)
                        if at >= 0:
                            fragment, mode = tail[:at], True
                            act_text.append(tail[at:])
                            late_act.append(True)
                            tail = ""
                        else:
                            held = act_start_held(tail)
                            fragment, tail = (tail[:-held], tail[-held:]) if held else (tail, "")
                        for sentence in splitter.feed(fragment):
                            count += 1
                            await put(sentence)
                        if count >= limit_sentences:
                            break
                rest = stance_line.finish()  # held as a possible STANCE line, and it was words
                if rest:
                    if mode is None:
                        head += rest
                    elif mode:
                        act_text.append(rest)
                    else:
                        tail += rest
                if mode is None and head:
                    if looks_like_act(head + " "):
                        act_text.append(head)
                        mode = True
                    else:
                        for sentence in splitter.feed(head):
                            await put(sentence)
                if not mode:
                    for sentence in [*splitter.feed(tail), *splitter.flush()]:
                        await put(sentence)
            except FastModelUnavailable as error:
                failure.append(error.reason)
            except TimeoutError:
                failure.append("slow")
                note_slow = getattr(model, "note_slow", None)
                if callable(note_slow):
                    note_slow()  # one late answer costs this turn; only late answers in a row rest the provider
            finally:
                # Closing the stream ends the request now (a cut-off reply stops costing tokens) and records usage.
                with contextlib.suppress(Exception):
                    await stream.aclose()
                await queue.put(None)

        producer = asyncio.ensure_future(produce())
        hold_allowed = self._may_hold()
        self._held_last_turn = False
        statement = decided.reason == "statement"
        # A disagreement open as this turn starts: a reply that gives way ends there ("Okay, your call."), with no
        # "but" after it.
        stance_open = self.debate.stance is not None or self.debate.giving
        # Their plain "yes" to their own plan after Heliox questioned it (debate.HOLDS_COURSE): give way only.
        holding_course = self._debate_view(text) == dbt.HOLDS_COURSE
        # A statement of fact with no disagreement open (debate.states_a_fact): acknowledged, never argued.
        fact = (
            self.debate.on
            and self.debate.stance is None
            and dbt.states_a_fact(normalize(text), asked=ends_with_question(text))
        )
        # "I heard you, I'm thinking" while the answer is on its way (pilot.conversation.acknowledge).
        self._model_turns += 1
        early_hum = self._early_hums.pop(prov.dispatch_turn.get(), None) if not typed else None
        ack_task: asyncio.Future[Any] | None = None
        if early_hum is not None:
            # Decided when the turn ended (hum_at_turn_end): said or still due, it is this turn's, and not decided again.
            content_handed, acked, ack_task = early_hum.content_handed, early_hum.acked, early_hum.task
            early_hum.queue = queue
            if adopted is not None and adopted.first_text_at is not None and not early_hum.playing:
                content_handed[0] = True  # the early request's text is here: the answer goes first
        else:
            content_handed = [False]
            acked = asyncio.Event()
            ended = _safe_call(self._turn_ended, None)
            hum = next_acknowledgement(
                self._last_hum, ready=lambda h: _safe_call(lambda: self._ready_made(h), False) is True
            )
            answer_ready = adopted is not None and adopted.first_text_at is not None
            if (
                not answer_ready
                and wants_acknowledgement(
                    text,
                    typed=typed,
                    ended=ended if isinstance(ended, float) else None,
                    statement=statement,
                    enabled=bool(_safe_call(self._acknowledge, False)),
                )
                and bool(hum)
                and hum_allowed(self._hum_run, self._ack_draw)
            ):
                # Only from audio made ahead: with the system voice, or before the local voice made it, nothing is
                # said.
                ack_task = asyncio.ensure_future(
                    self._acknowledge_when_due(result, float(ended), queue, content_handed, acked, hum)
                )
            if not typed:
                _hum_stamp(prov.dispatch_turn.get(), "hand-over", hum if ack_task is not None else "", "")
        repeat_asked = self._asked_again(text)
        dropped = False
        said: list[str] = []
        current = ""
        skipping = False  # a piece was not said: the rest of its sentence is not said either
        waited_from = self._clock()
        try:
            first = True
            capped = False
            held = False
            while True:
                if first and not held and not typed:
                    # No text at all by HOLD_NO_TEXT_SECONDS, or text but no sentence by HOLD_AFTER_SECONDS: the
                    # holding phrase (when _may_hold allowed it for this turn), said alongside the wait.
                    no_text = "first_token_ms" not in result.timings
                    limit = self._hold_no_text if no_text else self._hold_after
                    # Not a holding phrase the answer would cut a moment later: only once the answer is
                    # HOLD_LATE_SECONDS later than this model's usual first sentence.
                    if not getattr(model, "local", False):  # a local model's wait is its loading, not a habit
                        limit = hold_due(limit, self._usual_first_sentence())
                    try:
                        # asyncio.timeout, not wait_for: before Python 3.12 an interrupt arriving as the first
                        # sentence is dequeued could be lost, and Heliox would go on talking after being stopped.
                        async with asyncio.timeout(max(0.0, limit - (self._clock() - waited_from))):
                            sentence = await queue.get()
                    except TimeoutError:
                        if no_text and "first_token_ms" in result.timings and self._hold_after > limit:
                            continue  # text arrived meanwhile: wait for its sentence up to HOLD_AFTER_SECONDS
                        held = True
                        local = bool(getattr(model, "local", False))
                        if (hold_allowed and not acked.is_set()) or (local and not self._said_loading):
                            # Said alongside the wait: when the answer is ready it follows (and outranks) it.
                            hold = asyncio.ensure_future(self._hold(result, started, local=local))
                            self._background.add(hold)
                            hold.add_done_callback(self._background.discard)
                        continue
                else:
                    sentence = await queue.get()
                if sentence is None:
                    break
                found = dbt.stance_sentence(str(sentence))
                if found is not None:
                    stance_topics.append(found)  # "Stance: ..." in another case: read like the line, never said
                    continue
                continues = bool(getattr(sentence, "continues", False))
                if skipping and continues:
                    skipping = not getattr(sentence, "ends", True)
                    continue
                skipping = not getattr(sentence, "ends", True)  # cleared below once this piece is said
                # Spoken text is cleaned for the ear; typed text keeps its markdown for the chat view.
                clean = drop_action_claims(sentence) if typed else clean_for_speech(sentence, first=first)
                clean = _without_embedded_offer(clean)  # "Do you have a backup, or should I look ...?"
                if (
                    not typed
                    and due_grounds
                    and (
                        (no_day_item and invented_day(clean, said_before, today_name))
                        or invented_duration(clean, "" if no_day_item else sent_context, said_before)
                    )
                ):
                    # A day or a "how long is left" the grounds do not hold (due.invented_day, invented_duration):
                    # the whole sentence goes, never words out of it. With the day not known, the question about the
                    # day is asked in its place, once.
                    logger.info("Dropped a sentence with a day or a duration the grounds do not hold: %r", clean)
                    # With the day not known, the question about the day is asked in its place, once, unless the
                    # reply already asked it.
                    if not no_day_item or asked_which_day or "which day" in " ".join(said).casefold():
                        dropped = True
                        continue
                    clean, asked_which_day = WHICH_DAY, True
                if not typed and asked_a_fact and len(said) < 2 and continues and hedge_only(clean, text):
                    continue  # the sentence's hedge, cut off at its comma: not said
                if not typed and asked_a_fact and len(said) < 2:
                    clean = without_hedge_tail(clean, text)  # "..., as of recent estimates."
                if not typed and result.own_plan and dbt.proposes_heliox_act(clean):
                    # Their own plan: they asked Heliox to do nothing ("Could we free up space another way?").
                    logger.info("Dropped a proposal for Heliox to act on the person's own plan: %r", clean)
                    dropped = True
                    continue
                if not typed and not stance_open and self.debate.on and dbt.pushes_back(" ".join(written)):
                    clean = dbt.without_giving_way(clean)  # "it's your call" only after they push back
                    if not clean:
                        continue
                if not typed and result.withheld and _SOUNDS_KEPT.search(clean):
                    clean = SECRET_LEFT_OUT  # "Got it, noted." after a PIN would say it was kept
                if not typed and not self._was_cut_lately():
                    # "As I was saying" when nothing was cut off: there was nothing to pick up.
                    clean = _without_resume_lead(clean)
                verb = promised_action(clean)
                if verb:
                    # "I'll open Notepad" with no ACT line would leave a promise and no action: not said here;
                    # the request is handed over below.
                    promised.append(verb)
                    continue
                if not clean or claims_an_action(clean):
                    if clean:
                        logger.info("Dropped a sentence claiming an action the fast model cannot take: %r", clean)
                    continue
                # Work said to be under way, queued, coming or done, when no such task exists (work_claims): never
                # said or shown. What happens instead is decided once the reply has ended (false_claims below).
                clean, gone = work_claims.without_unbacked(clean, truth)
                if gone:
                    logger.info("Dropped a sentence claiming work that does not exist: %r", gone)
                    denials = [part for part in gone if work_claims.claim(part) == "not_done"]
                    denied_work = denied_work or bool(denials)
                    false_claims.extend(part for part in gone if part not in denials)
                if not clean.strip():
                    continue
                if ((self.debate.giving or fact) and dbt.pushes_back(clean)) or (
                    holding_course and self.debate.giving and not dbt.gives_way(clean)
                ):
                    # This turn gives way (the third exchange, or "do it anyway"): a sentence still arguing the
                    # point is not said, whatever the model wrote. After their "yes" to their own plan, only the
                    # few words that give way are said ("Okay, your call."), never "Yes to deleting it?".
                    logger.info("Held back a sentence that still pushed back on a turn that gives way: %r", clean)
                    held_back.append(clean)
                    continue
                if not typed and statement and said and not continues and not ends_with_question(clean):
                    # A statement that asks for nothing gets one sentence, and at most one question after it. The
                    # rest is read (a promise to act still hands the request over) but not said.
                    continue
                if not typed and not self._allowed_in_reply(
                    clean, statement=statement, said=said, repeat_asked=repeat_asked, heard=text
                ):
                    dropped = True
                    continue
                if not typed and reply_rules.hole(clean):
                    # The marks of words taken out ("and it's now, so"): whatever left them, the sentence is not said.
                    logger.warning("Dropped a sentence with a hole (%s): %r", reply_rules.hole(clean), clean)
                    dropped = True
                    continue
                words_so_far = sum(len(part.split()) for part in said)
                if not typed and said and not continues and words_so_far + len(clean.split()) > self._word_cap():
                    # Long enough to listen to: the reply ends at the last whole sentence (never after a clause
                    # cut at a comma: those are joined to their sentence before this point). What was already
                    # written is kept for "go on", as after a cut, and never said unasked.
                    self._unsaid = (" ".join([clean, *_waiting(queue)]), self._clock())
                    self._cut_heard = []
                    capped = True
                    break
                if not typed and self._user_speaking():
                    # The person started talking while the next sentence was being written: stop before it.
                    self._remember_said(said, None)
                    result.done = True
                    return result
                if first:
                    result.timings["first_sentence_ms"] = (self._clock() - started) * 1000
                    if not typed:
                        self._first_sentence_waits.append(self._clock() - waited_from)
                    trace.mark("sentence to voice", hold=False, kind="content")
                    content_handed[0] = True  # an acknowledgement not yet started is never said now
                first = False
                current = clean
                if not typed:
                    self._prepare_next(queue)
                outcome = await sink(clean, "final_answer", f"conv:{id(result)}:{len(said)}")
                current = ""
                skipping = False
                if outcome in STOPPED:
                    self._remember_said(said, clean, _waiting(queue))
                    result.done = True
                    return result
                if outcome in HEARD or outcome == "duplicate":
                    said.append(clean)
                    result.spoken.append(clean)
                if not typed and stance_open and dbt.gives_way(clean):
                    # Gave way: nothing more on this turn, or the next sentence argues the point again.
                    capped = True
                    break
                if not typed and ends_with_question(clean):
                    # One question per turn, and it ends the reply: the person answers it, not a second one.
                    capped = True
                    break
            if not capped:
                await producer  # (when capped, the finally below closes the stream, so it stops costing tokens)
            elif self.debate.on and not producer.done():
                # Cut at a question or the word cap: a disagreement's STANCE line comes at the end of the stream, and
                # by the time the last sentence has been said the stream has usually ended. Nothing more is said; a
                # new utterance or a stop cancels this wait like any other.
                with contextlib.suppress(TimeoutError):
                    await bounded(producer, dbt.STANCE_WAIT_SECONDS)
        except asyncio.CancelledError:
            # A new utterance arrived: what was heard is remembered, the sentence being spoken as cut off.
            self._remember_said(said, current or None, _waiting(queue))
            result.done = True
            raise
        finally:
            if not producer.done():
                producer.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await producer
            if ack_task is not None and not ack_task.done():
                ack_task.cancel()  # the turn is over: an acknowledgement not yet said never is
            if not typed:
                self._hum_run = self._hum_run + 1 if acked.is_set() else 0
        if said:
            self.memory.add_heliox(" ".join(said))
        # The reply's STANCE line: it disagreed, on this topic (pilot.conversation.debate). Read even when the reply
        # was capped at a question, since the stream has usually ended by the time that question has been said.
        topic = stance_line.topic or next((found for found in stance_topics if found), "")
        written_text = " ".join(written)
        if topic and dbt.false_mark(written_text or " ".join(said)):
            logger.info("A STANCE line on a reply that agrees is not counted: %r", topic)
            topic = ""
        # A reply whose words push back without the line (debate.pushes_back): the second signal.
        pushed = topic or self.debate.unmarked_topic(" ".join(said), written=written_text, words=normalize(text))
        if fact:
            pushed = ""  # a fact opens no disagreement, whatever the reply was marked
        if (held_back or (holding_course and dropped)) and not said and not act_text and not promised and not failure:
            # Every sentence still argued on a turn that gives way: Heliox gives way in a few words instead.
            line = GOT_IT if fact else GIVE_WAY
            if await self._say_one(result, line, started) in HEARD:
                said.append(line)

        own_step = False  # an ACT line for a costly step the person described as their own: never Heliox's
        if act_text:
            act = parse_act("".join(act_text))
            if (
                act is not None
                and (act.concern or dbt.costly(act.verb, act.risk))
                and (dbt.own_plan(normalize(text)) or result.own_plan)
                and not self._only_asked(text)
            ):
                # "I'm going to delete my only copy of the thesis": the person's own plan, and the model wrote a step
                # for Heliox with a concern. The concern is said once (not when the reply's words gave it already);
                # the step is neither handed over nor offered, since nobody asked Heliox to do it.
                logger.info("An ACT line for the person's own plan: not handed over or offered (%r)", act.request)
                about = act.object or act.request
                if (
                    act.concern
                    and not dbt.said_already(act.concern, " ".join(said))
                    and self.debate.concern_allowed(about)
                    and await self._say_one(result, act.concern, started) in HEARD
                ):
                    said.append(act.concern)
                own_step = True
                act = None
            if act is not None and pushed and declined(said):
                # The reply said its disagreement in words ("I'd hold off, that's your only copy") and wrote the ACT
                # line too. Disagreeing never refuses: the words were the concern, and the step is asked about once;
                # when it was asked about already, or the turn gives way, it is done.
                intent = HandoverIntent(
                    verb=act.verb, object=act.object, words=text, request=act.request, source="model", say=act.say
                )
                quick = from_model(act.action, words=text) if act.action is not None else None
                if self.debate.concern_allowed(act.object or act.request):
                    self.debate.note_concern(act.object or act.request, " ".join(said), offered=True)
                    await self._offer_to(result, intent, quick, started, still=True)
                    return result
                self.debate.close(settle=True)
                return self._hand_over(result, intent, quick=quick)
            if act is not None and declined(said, say=act.say):
                # The reply held back ("I can't tell which ones you mean") and wrote an ACT line anyway: the decline
                # wins and nothing is handed over. What it said stands; if it said nothing, its own sentence or a
                # short question is said.
                logger.info("The reply declined and also wrote an ACT line: nothing handed over (%r)", act.request)
                if not said:
                    await self._say_one(result, act.say if hedges(act.say) else ASK_WHAT, started)
                result.done = True
                return result
            if act is not None:
                intent = HandoverIntent(
                    verb=act.verb, object=act.object, words=text, request=act.request, source="model", say=act.say
                )
                quick = from_model(act.action, words=text) if act.action is not None else None
                about = act.object or act.request
                if act.concern and self.debate.concern_allowed(about):
                    if dbt.costly(act.verb, act.risk):
                        # Cannot be undone, costs money or reaches other people: the concern first, once, and the
                        # step waits for a yes or "do it anyway", which hands it over through the usual road. When the
                        # reply's words gave the concern already it is not said again, and when the reply asked its
                        # own question ("Are you sure you want to proceed?") the yes answers that one: one question.
                        asked = any(ends_with_question(sentence) for sentence in said)
                        if dbt.said_already(act.concern, " ".join(said)):
                            outcome = "spoken"
                        else:
                            outcome = await self._say_one(result, act.concern, started)
                        if outcome in STOPPED or asked:
                            # Talked over (nothing more is said, as for any reply cut off) or asked already: the step
                            # waits for a yes or "do it anyway" in the next minute; never left neither done nor asked.
                            self.debate.note_concern(about, act.concern, offered=True)
                            self.debate.remember_request(text)
                            self._offer = (self._clock(), intent, quick)
                            self._debate_offer = True
                            result.done = True
                            return result
                        self.debate.note_concern(about, act.concern, offered=True)
                        self.debate.remember_request(text)
                        await self._offer_to(result, intent, quick, started, still=True)
                        return result
                    # A small step that can be undone: done, and the concern said after the acknowledgement.
                    result.concern = act.concern
                    self.debate.note_concern(about, act.concern, offered=False)
                if self._only_asked(text):
                    # "How do I open the registry editor?" asks how, not for it to be done: offer first.
                    await self._offer_to(result, intent, quick, started)
                    return result
                self.debate.close(settle=True)  # what was asked is being done: the topic is not argued again
                return self._hand_over(result, intent, quick=quick)
            if not own_step:
                failure.append("unparsed_act")
        elif promised and not failure and declined(said):
            # "I can't tell which files you mean, so I won't delete anything yet" with a promise elsewhere in the
            # reply: holding back wins; what was said stands and nothing is handed over.
            logger.info("The reply promised and also held back: nothing handed over")
            if said and said[-1].rstrip()[-1:] not in (".", "?", "!"):
                # The promise that was not said followed a clause cut at a comma: end on a whole question instead
                # of trailing off ("I'm not sure which app you use or when the review starts,").
                await self._say_one(result, ASK_MORE, started)
        elif promised and not failure:
            # The model said in words that it would act but wrote no ACT line. The person is not left with a
            # promise and nothing done: what they said goes to the full planner, which reviews it as always.
            intent = HandoverIntent(verb=promised[0], object="", words=text, request=text, source="model")
            if decided.kind is TurnKind.UNCLEAR or self._only_asked(text):
                await self._offer_to(result, intent, None, started)
                return result
            if said:
                self.memory.add_heliox(" ".join(said))
            self.debate.close(settle=True)
            return self._hand_over(result, intent)
        elif false_claims and not failure:
            # The reply said work was under way, queued, coming or done, and no such task exists: those sentences
            # were not said. The model took the words for a request; when they start with a verb Heliox acts on (or
            # the router read one), the planner gets them, through the usual road with every review and approval.
            # Otherwise (a question about something that is not running) one plain sentence says so.
            if decided.kind is not TurnKind.UNCLEAR and not result.own_plan and asks_for_work(text, decided):
                logger.info("A reply claimed work that does not exist; the request goes to the planner")
                intent = HandoverIntent(verb="do", object="", words=text, request=text, source="model")
                self.debate.close(settle=True)
                return self._hand_over(result, intent)
            if not said:
                line = NOTHING_RUNNING_ASK if decided.kind is TurnKind.UNCLEAR else NOTHING_RUNNING_SAID
                await self._say_one(result, line, started)
            result.done = True
            return result
        if denied_work and not (failure or said or act_text or promised or held_back):
            await self._say_one(result, LAST_DONE.format(done=work_claims.last_done(truth)), started)
            result.done = True
            return result
        if not (failure or said or dropped or act_text or promised or held_back):
            # Nothing to say came back (only spaces, only a STANCE line, or nothing left once cleaned for the ear):
            # said as an empty reply, never silence. A reply held back on a turn that gives way had words: its
            # "Okay, your call." was said or talked over above.
            failure.append("empty")
        if said and not failure:
            before = self.debate.stance
            pending = before.request if before is not None else ""
            giving = self.debate.giving
            asked_already = any(ends_with_question(sentence) for sentence in said)
            costly_words = dbt.asks_for_costly_step(normalize(text))
            if fact:
                self.debate.close(settle=False, keep_thread=True)  # a fact: no stance, and nothing settled either
            else:
                self.debate.after_reply(pushed, " ".join(said), written=written_text, words=normalize(text))
            plain = normalize(text)
            gave_way = giving or dbt.gives_way(" ".join(said))
            if gave_way and pending and not self._approval_waiting() and not dbt.withdraws(plain):
                # The reply gave way in words ("Okay, your call.", "Fair, that changes it.") and wrote no ACT line.
                intent = HandoverIntent(
                    verb=dbt.asks_for_costly_step(normalize(pending)) or "do",
                    object="",
                    words=pending,
                    request=pending,
                    source="model",
                )
                if dbt.insists(plain) or dbt.go_ahead(plain):
                    # The person held to it: what they asked for is done, through the usual road.
                    self.debate.close(settle=True)
                    return self._hand_over(result, intent)
                # Anything else (a new reason, a remark): asked once, never done on a guess.
                await self._say_one(result, STILL_GO_AHEAD, started)
                self._offer = (self._clock(), intent, None)
                self._debate_offer = True
                self.debate.close(settle=True)
                result.done = True
                return result
            stance = self.debate.stance
            if pushed and costly_words and stance is not None and not self._approval_waiting():
                # The reply pushed back on a step the person asked for that cannot be undone, costs money or affects
                # others, and wrote no ACT line. The step is never left neither done nor asked about: with no question
                # in the reply, Heliox asks once, and a yes or "do it anyway" hands the person's own words to the
                # planner through the usual road; after the reply's own question ("restore it first?") a plain yes
                # answers that question, and "do it anyway" hands the step over.
                stance.request = text
                intent = HandoverIntent(verb=costly_words, object="", words=text, request=text, source="model")
                if asked_already:
                    self._pending_step = (self._clock(), intent)
                else:
                    await self._say_one(result, STILL_GO_AHEAD, started)
                    stance.offered = True
                    self._offer = (self._clock(), intent, None)
                    self._debate_offer = True
        if failure and not said:
            reason = failure[0]
            if reason == "unknown_model" and getattr(model, "chosen", True) is False:
                reason = "unknown_default"
            await self._fallback(result, reason, decided, started, provider=getattr(model, "provider", ""))
            return result
        if failure and said:
            # The reply stopped part-way: say so rather than trailing off.
            await self._say_one(result, LOST_MID_REPLY, started)
        if not failure and not said and dropped and not typed:
            # Every sentence was held back (an offer the rules did not allow now): a sign it was heard, not silence.
            # With a to-do whose day is not known in the grounds, the question about the day says more.
            await self._say_one(result, WHICH_DAY if no_day_item else HEARD_YOU, started)
        result.done = True
        result.timings["done_ms"] = (self._clock() - started) * 1000
        return result

    def _people(self) -> dict[str, str]:
        try:
            return dict(self.sources.people() or {})
        except Exception:
            return {}

    def _thanks_reply(self, text: str, offer: Any) -> str:
        """ "Thanks" said on its own, with nothing pending: a short reply, not the same as the last one. "" when the
        thanks may be part of something open (an approval waiting, a task running, a question or offer of Heliox's
        not yet answered) or the sentence asks for more ("thanks, now open Notepad"): the turn goes on as usual."""
        if not THANKS.match(normalize(text)) or not self._nothing_open(offer):
            return ""
        options = [reply for reply in THANKS_REPLIES if reply != self._last_thanks]
        reply = options[self._thanks_said % len(options)]
        self._thanks_said += 1
        self._last_thanks = reply
        return reply

    def _was_cut_lately(self) -> bool:
        """A reply of Heliox's was talked over in the last few turns (its words are in the conversation, marked)."""
        replies = [turn for turn in self.memory.recent() if turn.role == "assistant"][-RECENT_REPLIES:]
        return any(turn.cut_off for turn in replies)

    @property
    def cut_reply_at(self) -> float | None:
        """When a reply was cut off with words still unsaid (this layer's clock, time.monotonic by default), or None
        once the rest was said, two minutes passed, or a new reply replaced it. The listener reads it to take "what
        were you saying?" as a follow-up (pilot.system.addressing)."""
        if self._unsaid is None or self._clock() - self._unsaid[1] > UNSAID_SECONDS:
            return None
        return self._unsaid[1]

    def _the_rest(self, text: str) -> str:
        """ "What were you saying?" right after the person talked over a reply: the rest of it, as it was written.
        "" when there is no cut-off reply from the last two minutes (the turn then goes on as usual)."""
        if self._unsaid is None or not WHAT_WERE_YOU_SAYING.match(normalize(text)):
            return ""
        rest, at = self._unsaid
        if self._clock() - at > UNSAID_SECONDS:
            return ""
        self._unsaid = None
        return rest

    def _talk_prompt(self, model: Any, *, typed: bool) -> str:
        """The talk prompt with the disagreement rules of conversation.disagree (none when it is off)."""
        base = TYPED_SYSTEM_PROMPT if typed else SYSTEM_PROMPT
        return dbt.system_prompt(
            base, self.debate.setting(), local=bool(getattr(model, "local", False)), spoken=not typed
        )

    def _approval_waiting(self) -> bool:
        state = _safe_call(self.sources.task_state, {})
        return isinstance(state, dict) and bool(state.get("approval_waiting"))

    def _nothing_open(self, offer: Any) -> bool:
        """No offer of Heliox's, approval, running task or question of Heliox's waiting for the person."""
        if offer is not None:
            return False
        state = _safe_call(self.sources.task_state, {})
        if isinstance(state, dict) and (state.get("approval_waiting") or state.get("running")):
            return False
        return not ends_with_question(self.memory.last_heliox())

    def _allowed_in_reply(
        self, sentence: str, *, statement: bool, said: list[str], repeat_asked: bool, heard: str = ""
    ) -> bool:
        """What code decides about a model's sentence before it is said. Never a sentence Heliox said in its last
        few replies, unless the person asked the same thing again. After a statement that asks for nothing: no
        hedge about what Heliox can't check, and an offer only when the offers' own rules allow one now
        (pilot.personal.wiring.offer_in_reply: on, not the first week, not quiet, in a call or over a cap, not
        declined or silenced); an offer made is then an offer like any other ("yes", "why?", "not today")."""
        words = normalize(sentence)
        if not repeat_asked and self._was_cut_lately() and any(words.startswith(heard) for heard in self._cut_heard):
            logger.info("Dropped a sentence that starts the cut reply over: %r", sentence)
            return False
        if not repeat_asked and words and words in self._recent_heliox_sentences():
            logger.info("Dropped a sentence Heliox said a moment ago: %r", sentence)
            return False
        if statement and HEDGE.match(words):
            logger.info("Dropped a hedge after a statement: %r", sentence)
            return False
        if OFFER.match(words) and " or " not in words:
            # Any reply's offer, not only a statement's: "stop suggesting things" holds for every road. "Do you want
            # me to open a folder, or find something?" asks what the person meant: a question, not an offer.
            request = offered_request(sentence)
            why = f'You said "{" ".join(heard.split())[:120]}".' if heard else ""
            try:
                allowed = bool(self.sources.offer_in_reply(sentence, request, why))
            except Exception:
                logger.warning("The offer check failed; the offer is not made", exc_info=True)
                allowed = False
            if not allowed:
                logger.info("Dropped an offer after a statement (the offers' rules say not now): %r", sentence)
                return False
        return True

    def _recent_heliox_sentences(self) -> set[str]:
        replies = [turn.text for turn in self.memory.recent() if turn.role == "assistant"][-RECENT_REPLIES:]
        return {normalize(part) for reply in replies for part in SENTENCE.split(reply) if normalize(part)}

    def _asked_again(self, text: str) -> bool:
        words = normalize(text)
        earlier = self.memory.recent()
        if earlier and earlier[-1].role == "user" and normalize(earlier[-1].text) == words:
            earlier = earlier[:-1]  # this turn itself, already in the conversation
        return any(turn.role == "user" and normalize(turn.text) == words for turn in earlier)

    def note_code_answer(self, answer: str, changed: tuple[str, ...] | list[str]) -> None:
        """The server answered this turn in code (a handler took the words): what it said, and what it changed."""
        self._last_done = (str(answer or ""), tuple(changed or ()), self._clock())

    def _kept_or_changed(self, text: str, done: tuple[str, tuple[str, ...], float] | None) -> str | None:
        """The fixed sentence for words about keeping or changing something, or None to go on as usual.

        "Did you get that?" right after a turn Heliox answered in code: from what that turn changed. A request to keep
        something or behave differently that reached this layer: no handler took it, so nothing was kept or changed."""
        words = normalize(text)
        if done is not None and self._clock() - done[2] <= DONE_SECONDS and DID_YOU.match(words):
            answer, changed, _at = done
            if changed:
                said = re.sub(r"^(?:okay|ok|done)[,.]\s+", "", answer.strip(), flags=re.IGNORECASE)
                said = said[:1].upper() + said[1:]  # "Yes, I remembered that. You're a founder.", not "Okay, ..."
                return f"Yes, I {' and '.join(changed[:2])}. {said}".strip()
            if answer.startswith("I didn't"):
                return "No, nothing was saved or changed."
            # A turn answered in code that changed nothing ("what time is it?"): the question is not about a save.
        if not SAVE_OR_CHANGE.search(text.strip()):
            return None
        if MARK_START in text:
            # A secret asked to be kept ("note that my door code is ..."): it was left out, and asking for the whole
            # fact again would ask them to say it again.
            return SECRET_LEFT_OUT
        if ALREADY_ASKED_TO_KEEP.match(words):
            # They said "remember that ..." already: telling them to say it is no help.
            return NOT_KEPT_AS_SAID
        return next((sentence for pattern, sentence in NOT_KEPT if pattern.search(words)), NOT_CHANGED)

    def _word_cap(self) -> int:
        """How long a spoken reply may run: the person's own answer style when they set one ("keep it short",
        "I like detail"), else SPOKEN_WORD_CAP."""
        try:
            length = str(self.sources.answer_length() or "")
        except Exception:
            length = ""
        return PERSONAL_WORD_CAPS.get(length, SPOKEN_WORD_CAP)

    def _prepare_next(self, queue: asyncio.Queue[str | None]) -> None:
        """Hand the sentence after this one to the speech engine to synthesise while this one plays."""
        if self._prepare is None:
            return
        waiting = getattr(queue, "_queue", None)  # asyncio.Queue's own deque; read only
        nxt = waiting[0] if waiting else None
        if not nxt:
            return
        clean = clean_for_speech(nxt)
        if clean and not claims_an_action(clean):
            try:
                self._prepare(clean)
            except Exception:
                logger.debug("Preparing the next sentence failed", exc_info=True)

    def _how_addressed(self) -> str:
        try:
            return str(self._addressed() or "")
        except Exception:
            return ""

    @staticmethod
    def _only_asked(text: str) -> bool:
        """A how/what/why question, not a request phrased as one ("could you open ...?")."""
        words = normalize(text)
        return bool(_QUESTION_WORDS.match(words)) and not _ASKS_TO_ACT.match(words)

    async def _offer_to(
        self, result: TurnResult, intent: HandoverIntent, quick: Any, started: float, *, still: bool = False
    ) -> None:
        """Ask "Do you want me to ...?" and keep the request for a yes in the next minute. ``still``: after Heliox
        said why it would not ("Do you still want me to ...?")."""
        await self._say_one(result, clean_for_speech(offer_sentence(intent, still=still)), started)
        self._offer = (self._clock(), intent, quick)
        self._debate_offer = still
        result.done = True

    def _remember_said(self, said: list[str], cut: str | None, unsaid: list[str] | None = None) -> None:
        """The reply up to where the person talked over it: the sentences said, and of the one being spoken only
        what they heard (the voice's report). The rest is kept a while, for "what were you saying?", and never said
        unasked."""
        heard = ""
        if cut:
            heard = str(_safe_call(lambda: self.sources.heard_of(cut), cut) or "").strip()
            if not cut.startswith(heard):
                heard = cut  # an answer that is not a prefix of the sentence is not trusted
        rest = [cut] if cut and len(heard) < len(cut) else []  # resumed from the start of the cut sentence
        rest += [part for part in (unsaid or []) if part]
        self._unsaid = (" ".join(part for part in rest if part), self._clock()) if any(rest) else None
        # What the person did hear of the cut reply: a later reply that starts it over unasked is not said.
        self._cut_heard = [normalize(part) for part in [*said, heard] if len(normalize(part).split()) >= 3]
        if said or heard:
            self.memory.add_heliox(" ".join([*said, heard] if heard else said), cut_off=True)

    async def _say_one(
        self, result: TurnResult, sentence: str, started: float, *, channel: str = "final_answer"
    ) -> str:
        result.timings.setdefault("first_sentence_ms", (self._clock() - started) * 1000)
        outcome = await (result._sink or self._sink)(sentence, channel, f"conv-one:{id(result)}")
        if outcome in STOPPED:
            self._remember_said([], sentence)  # what was heard of it; the rest kept for "what were you saying?"
            result.spoken.append(sentence)
        elif outcome in HEARD:
            self.memory.add_heliox(sentence)
            result.spoken.append(sentence)
        return outcome

    async def _fallback(
        self, result: TurnResult, reason: str, decided: Route, started: float, *, provider: str = ""
    ) -> None:
        """No model: say why in one sentence, once per session; later turns get a short line."""
        logger.info("Fast model unavailable (%s); answering from local rules", reason)
        if self._user_speaking():
            # The person is still talking (the turn was cut at a pause): nothing is said over them, and the reason
            # is kept for the turn they finish.
            result.done = True
            return
        if reason == "unparsed_act" or (decided.kind is TurnKind.UNCLEAR and reason in self._explained):
            sentence = UNCLEAR_OFFLINE
        elif reason in self._explained:
            sentence = FALLBACK_AGAIN.get(reason, FALLBACK_AGAIN_DEFAULT)
            if sentence == self._last_fallback:
                # Never the same line twice running: the short form, then the plain one, in turn.
                other = AGAIN_ALTERNATES.get(reason, AGAIN_ALTERNATE)
                sentence = other if sentence != other else FALLBACK_AGAIN.get(reason, FALLBACK_AGAIN_DEFAULT)
        else:
            sentence = FALLBACK.get(reason, FALLBACK["error"]).replace(
                "{provider}", PROVIDER_NAMES.get(provider, "model provider's")
            )
            if reason not in ("busy", "refused", "error"):
                self._explained.add(reason)
        self._last_fallback = sentence
        await self._say_one(result, sentence, started)
        result.done = True

    async def _hold(self, result: TurnResult, started: float, *, local: bool = False) -> None:
        if local and not self._said_loading:
            # A local model loads into memory on its first call after a while: say what the wait is, once.
            self._said_loading = True
            result.timings.setdefault("hold_ms", (self._clock() - started) * 1000)
            await self._sink(LOCAL_LOADING, "task_narration", f"conv-hold:{id(result)}")
            return
        await self._hold_phrase(result, started)

    async def _acknowledge_when_due(
        self,
        result: TurnResult,
        ended: float,
        queue: asyncio.Queue[Any],
        content_handed: list[bool],
        acked: asyncio.Event,
        phrase: str,
    ) -> None:
        """At ACK_AFTER_SECONDS after the person's last word, ``phrase``, unless the answer is ready by then. Said on
        the task-narration channel, below the answer's: an answer that comes while it plays cuts it."""
        turn = self._model_turns  # this turn's number, read before any wait
        due = ended + ACK_AFTER_SECONDS - self._clock()
        if due > 0:
            await asyncio.sleep(due)
        if content_handed[0] or not queue.empty():
            return  # the answer is ready: it goes first, and nothing is said before it
        self._last_ack = self._last_hum = phrase
        trace.mark("sentence to voice", hold=False, kind="acknowledgement")
        result.timings.setdefault("acknowledged_ms", (self._clock() - ended) * 1000)
        outcome = await self._sink(phrase, "task_narration", f"conv-ack:{id(result)}")
        if outcome in HEARD:
            self._ack_turn = turn
            acked.set()

    def _usual_first_sentence(self) -> float:
        """The median wait for a first sentence over the last HOLD_HISTORY spoken turns, or 0 before any."""
        waits = sorted(self._first_sentence_waits)
        return waits[len(waits) // 2] if waits else 0.0

    def _may_hold(self) -> bool:
        """Whether this turn may have a holding phrase at all: not when the turn before had one, nor within
        HOLD_GAP_SECONDS of the last one. Decided when the request goes out."""
        return not self._held_last_turn and self._clock() - self._last_hold_at >= HOLD_GAP_SECONDS

    async def _hold_phrase(self, result: TurnResult, started: float) -> None:
        index = (HOLD_PHRASES.index(self._last_hold) + 1) % len(HOLD_PHRASES) if self._last_hold in HOLD_PHRASES else 0
        if HOLD_PHRASES[index] == self._last_ack:  # never the words an acknowledgement just said, if they ever match
            index = (index + 1) % len(HOLD_PHRASES)
        phrase = HOLD_PHRASES[index]
        self._last_hold = phrase
        self._held_last_turn = True
        self._last_hold_at = self._clock()
        result.timings.setdefault("hold_ms", (self._clock() - started) * 1000)
        trace.mark("sentence to voice", hold=True, kind="holding")
        await self._sink(phrase, "task_narration", f"conv-hold:{id(result)}")

    # ── handing over ──

    def _direct_concern(self, text: str, decided: Route, result: TurnResult) -> asyncio.Future[str] | None:
        """For a spoken direct request whose step is costly ("delete my only copy of the thesis for me"): one call to
        the talk model, started now and run beside the planner, for the reason against it (debate.CONCERN_PROMPT).
        None for anything else: a harmless request, a typed one, a secret said aloud, the setting off, a follow-up in
        a room that is not quiet, or a model on this computer (it would share the cores the planner needs)."""
        if (
            result.source != "voice"
            or result.withheld
            or not self.debate.on
            or not dbt.wants_direct_concern(decided.verb)
            or _reach_limited()
        ):
            return None
        try:
            model = self._model()
        except Exception:
            return None
        if model is None or getattr(model, "local", False):
            return None
        about = decided.target or text
        if not self.debate.concern_allowed(about):
            return None
        messages = build_messages(text, self.sources, self.memory, budget=self._context_chars, screen=None)

        async def ask() -> str:
            written: list[str] = []
            stream = stream_with_retry(model, dbt.CONCERN_PROMPT, messages)

            async def read() -> None:
                async for fragment in stream:
                    written.append(fragment)

            try:
                await bounded(read(), dbt.CONCERN_SECONDS)
            except (TimeoutError, FastModelUnavailable):
                return ""
            except Exception:
                logger.debug("The concern call failed", exc_info=True)
                return ""
            finally:
                with contextlib.suppress(Exception):
                    await stream.aclose()
            concern = clean_for_speech(dbt.concern_from_reply("".join(written)))
            if concern and self.debate.concern_allowed(about):
                self.debate.note_concern(about, concern, offered=False)  # said once; not argued again after
                return concern
            return ""

        task = asyncio.ensure_future(ask())
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    def _hand_over(self, result: TurnResult, intent: HandoverIntent, *, quick: QuickPlan | None = None) -> TurnResult:
        from pilot.agents.whole_request import asks_for_more

        if asks_for_more(intent.words):
            quick = None  # one step built in code would do the first half and forget the rest: the planner gets it all
        elif quick is None and intent.source == "router" and intent.verb:
            try:
                quick = from_words(
                    normalize(intent.words),
                    intent.verb,
                    intent.object,
                    search_url=valid_search_url(self._search_url()),
                )
            except Exception:
                logger.debug("No quick plan for %r", intent.words, exc_info=True)
                quick = None
        result.intent = intent
        result.quick = quick
        result.target = choose_target(intent, quick=quick is not None)
        # The planner's request is always the person's own words; the model's reading of them, and the turns before,
        # travel separately as context (never what the reviewers judge the plan against).
        result.planner_input = intent.words or intent.request
        try:
            result.context = build_context(
                result._before,
                words=result.planner_input,
                understood_as=intent.request if intent.source == "model" else "",
                screen_text_ok=bool(self._screen_text_ok()),
                heliox_saw_screen_text=self._saw_screen_text,
                people=self._people(),
            )
            if result._look is not None:
                result.context = dataclasses.replace(result.context, look=result._look)
        except Exception:
            logger.debug("No conversation context for the planner", exc_info=True)
            result.context = None
        result.done = False
        logger.info(
            "Handing over to the %s: verb=%r object=%r (%s)",
            result.target.value,
            intent.verb,
            intent.object,
            intent.source,
        )
        return result

    def acknowledgement_for(self, result: TurnResult) -> str:
        """What the person hears first for a hand-over (the same sentence keep_company says)."""
        if result.intent is None:
            return ""
        return self._first_sentence(result)

    def _first_sentence(self, result: TurnResult) -> str:
        """The quick road's sentence as its one action starts (running), else the asked-for state's: what Heliox
        will do, or "" when the plan will need an approval first (pilot.conversation.action_talk)."""
        assert result.intent is not None
        if result.quick is not None:
            return _with_concern(quick_acknowledgement(result.quick, result.intent.words), result.concern)
        if not self._has_model():
            return ""  # no model to plan with: promising "I'll ..." would be followed by why it can't
        ack = acknowledgement(result.intent, last=self._last_ack) if result.intent.verb or result.intent.say else ""
        if not ack and needs_approval_first(result.intent.verb):
            return result.concern  # the approval sentence follows; the reason is said before it
        return _with_concern(ack or "Working on it.", result.concern)

    def _has_model(self) -> bool:
        try:
            return self._model() is not None
        except Exception:
            return False

    def _start_company(self, result: TurnResult, *, acknowledge: bool = True) -> asyncio.Task[None]:
        assert result.intent is not None
        if not acknowledge:
            # The joined half of a split sentence: the first half's acknowledgement and progress line stand.
            return asyncio.ensure_future(
                keep_company(
                    acknowledgement_text="",
                    speak=self._company_speaker(result),
                    status=self._task_status,
                    clock=self._clock,
                    user_speaking=self._user_speaking,
                    local_slow_once=self._local_slow_once,
                    carried=self._recent_company_line(),
                )
            )
        ack = self._first_sentence(result)
        if ack == self._last_ack and ack:
            ack = said_again(ack)
        if ack:
            self._last_ack = ack

        def said(sentence: str) -> None:
            result.spoken.append(sentence)

        return asyncio.ensure_future(
            keep_company(
                acknowledgement_text=ack,
                speak=self._company_speaker(result),
                status=self._task_status,
                clock=self._clock,
                on_said=said,
                user_speaking=self._user_speaking,
                local_slow_once=self._local_slow_once,
                concern=result._concern,
            )
        )

    def _company_speaker(self, result: TurnResult) -> Sink:
        """Speech for a hand-over's company: nothing once the turn is withdrawn, and each line remembered so a joined
        sentence does not repeat it."""

        async def speak(text: str, channel: str, key: str) -> str:
            if result.withdrawn:
                return "cancelled"
            outcome = await self._sink(text, channel, key)
            if outcome in HEARD and channel in ("task_narration", "approval_risk"):
                self._company_said = (text, self._clock())
            return outcome

        return speak

    def _recent_company_line(self) -> tuple[str, float] | None:
        """The last acknowledgement or progress line, when it was said a moment ago (CARRY_SECONDS)."""
        said = self._company_said
        if said is None or self._clock() - said[1] > CARRY_SECONDS:
            return None
        return said

    def _local_slow_once(self) -> bool:
        """True the first time in a session a plan from a model on this computer runs long."""
        if self._said_local_slow:
            return False
        try:
            local = bool(getattr(self._model(), "local", False))
        except Exception:
            local = False
        self._said_local_slow = local
        return local

    def answered(self, words: str = "") -> TurnResult:
        """The person answered "which one do you mean?" (``words``, "" for a pressed button): the turn to ``finish``
        with how the request ended."""
        if words:
            self.memory.add_user(words)
        return TurnResult(done=False, _layer=self)

    def _finished(self, result: TurnResult, status: str, text: str, said: str = "") -> None:
        spoken = " ".join(result.spoken)
        summary = " ".join(str(text).split())[:240]
        self.last_result = f"{status}: {summary}" if summary else status
        self.memory.add_heliox(f"{spoken} {said or summary}".strip())


def _with_concern(ack: str, concern: str) -> str:
    """The acknowledgement, then the reason Heliox would not have done it ("I'll mute it. Your call starts in two
    minutes, though.")."""
    if not concern:
        return ack
    if not ack:
        return concern
    return f"{ack.rstrip()} {concern.strip()}"


def _current_task_cancelling() -> bool:
    """Whether the caller itself is being cancelled (as opposed to the inner answer task)."""
    task = asyncio.current_task()
    if task is None:
        return False
    cancelling = getattr(task, "cancelling", None)  # 3.11+
    return bool(cancelling()) if callable(cancelling) else False
