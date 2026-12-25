"""Voice Input/Output — talk to Heliox OS like JARVIS.

Speech-to-text via Whisper (local or API), text-to-speech via
system TTS or edge-tts, and optional wake word detection.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import functools
import json
import logging
import os
import re
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import warnings
import wave
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from pilot.config import PilotConfig
from pilot.system import asr_process, voice_words
from pilot.system.platform_detect import CURRENT_PLATFORM, Platform, run_powershell
from pilot.system.vad import AdaptiveEnergyThreshold, EndpointEvent, UtteranceEndpointer, frame_rms
from pilot.system.voice_calibration import WakeWordCalibrator
from pilot.timeouts import bounded

logger = logging.getLogger("pilot.system.voice")

# When the person's last word of the utterance being handled ended (time.monotonic(), from the capture thread's
# clock), set for the whole of each voice dispatch. Latency to Heliox's first sound is measured from here:
#     from pilot.system.voice import voice_turn_ended_at
#     waited = time.monotonic() - (voice_turn_ended_at.get() or time.monotonic())
voice_turn_ended_at: ContextVar[float | None] = ContextVar("voice_turn_ended_at", default=None)
# How the utterance being handled was addressed (pilot.system.addressing), set for the whole of each voice dispatch:
# "wake", "button", "follow_up", "doubtful_follow_up" (the conversation layer says one "Sorry?" at most, calls no
# model and stores nothing), or "" (unknown).
voice_turn_addressed: ContextVar[str] = ContextVar("voice_turn_addressed", default="")
# For a "continuation" turn: the command it continues (dispatched a moment earlier from the first half of the same
# sentence). The conversation layer withdraws that dispatch if nothing irreversible ran, or carries on.
voice_turn_continues: ContextVar[str] = ContextVar("voice_turn_continues", default="")
voice_turn_id: ContextVar[str] = ContextVar("voice_turn_id", default="")  # this dispatch's id ("v1", "v2", ...)
voice_turn_continues_id: ContextVar[str] = ContextVar("voice_turn_continues_id", default="")  # the one it continues
voice_turn_tail: ContextVar[str] = ContextVar("voice_turn_tail", default="")  # a continuation's own words
# Set by a speculative pass for its own run of _transcribe_path: how the words it returns are known to be addressed
# before the turn ends ({"addressed": "wake" | "button", "said": Parakeet's words, "wake_text": the opening reading}).
_pass_proof: ContextVar[dict[str, str] | None] = ContextVar("heliox_pass_proof", default=None)
# The person goes on within CONTINUATION_SECONDS of the end of their own turn (when the listener declared it over),
# while Heliox, if it is talking, began at most JUST_BEGUN_SECONDS before: the turn was ended too early. On the
# bench's pause scenarios (0.6 to 2.0 s pauses inside one sentence) the second half began 1.1 to 2.6 s after the
# first half's turn end, and Heliox had been talking 0.0 to 1.4 s.
CONTINUATION_SECONDS = 3.0
JUST_BEGUN_SECONDS = 2.0
# An addressed turn whose words stop mid-sentence ("remind me to", "...during exams,") is not dispatched at once:
# the listener waits this long, from when its words are ready, for the rest, and dispatches the sentence whole.
# Speech that began while the first half was being recognised counts. On the bench's pause scenarios the rest
# began 1.7 to 3.1 s after the last word, about 1.0 to 2.4 s after the first half's words were ready.
UNFINISHED_WAIT_SECONDS = 2.5

# What Whisper is told before it listens: this English vocabulary in English, the names only in any other
# language (voice_words.transcription_prompt).
_VOICE_TRANSCRIPTION_PROMPT = voice_words.ENGLISH_PROMPT

_AUTONOMOUS_COMMAND_START = re.compile(
    r"^(?:"
    r"open|click|press|choose|select|show|find|search|look|tell|explain|summari[sz]e|"
    r"read|write|create|launch|close|stop|cancel|continue|go|navigate|visit|browse|"
    r"play|pause|send|type|scroll|switch|check|inspect|research|remind|schedule|turn|"
    r"set|run|execute|use|approve|deny|save|download|upload|install|uninstall|"
    r"what|who|where|when|why|how|which|can\s+you|could\s+you|would\s+you|will\s+you|"
    r"do\s+you|is\s+(?:this|that|there|it)|are\s+(?:you|there|these|those)"
    r")\b",
    re.IGNORECASE,
)
_AUTONOMOUS_SHORT_DECISIONS = frozenset(
    {
        "yes",
        "no",
        "do it",
        "go ahead",
        "continue",
        "cancel",
        "stop",
        "approve",
        "deny",
        "not now",
        "sounds good",
    }
)

_HELIOX_PRONUNCIATION = "Hee-lee-ox"


def _prepare_spoken_text(text: str) -> str:
    """Apply product-name pronunciations consistently across every TTS engine."""
    return re.sub(r"\bheliox\b", _HELIOX_PRONUNCIATION, text, flags=re.IGNORECASE)


# What a person says back to Heliox in an open conversation: corrections, decisions and short replies. Anything
# else said while the conversation is open is overheard (Live may check it) but never becomes a command.
_CONVERSATION_TURN_START = re.compile(
    r"^(?:skip|don'?t|do\s+not|wait|hold\s+on|no|nope|not\s+(?:that|now|this|yet)|instead|actually|undo|stop|"
    r"cancel|never\s*mind|what\s+about)\b",
    re.IGNORECASE,
)
# Acknowledgements count only as a whole short reply: "Okay, thanks" is to Heliox, "okay so anyway…" is not.
_SHORT_REPLY_START = re.compile(r"^(?:yes|yeah|yep|sure|okay|ok|thanks|thank\s+you|great|perfect)\b", re.IGNORECASE)
_SHORT_REPLY_WORDS = 3


def looks_like_conversation_turn(text: str) -> bool:
    """A command, or a reply a person gives Heliox mid-conversation ("Skip the backup.", "Wait, stop", "No")."""
    normalized = " ".join(text.casefold().replace(",", " ").strip(" \t.:;!?-").split())
    if not normalized:
        return False
    if (
        _looks_like_autonomous_voice_intent(normalized)
        or _CONVERSATION_TURN_START.match(normalized)
        or normalized in STOP_TALKING_PHRASES
    ):
        return True
    return len(normalized.split()) <= _SHORT_REPLY_WORDS and bool(_SHORT_REPLY_START.match(normalized))


# Words that are safe to act on from the fast, less accurate recogniser: they can only stop Heliox or deny.
_SAFE_FAST_PHRASES = frozenset(
    {"no", "nope", "stop", "stop it", "cancel", "wait", "wait stop", "wait wait", "hold on", "no stop", "never mind"}
)
# Ordinary ways to tell Heliox to stop talking, as whole utterances only ("that's enough for the backup folder,
# now zip it" is a request, not a stop).
STOP_TALKING_PHRASES = frozenset(
    {
        "that's enough",
        "okay that's enough",
        "ok that's enough",
        "enough",
        "got it",
        "okay okay",
        "ok ok",
        "okay got it",
        "stop there",
        "hold on",
        "alright that's enough",
    }
)


def is_stop_talking(text: str) -> bool:
    return " ".join(text.casefold().replace(",", " ").strip(" \t.:;!?-").split()) in STOP_TALKING_PHRASES


def is_safe_fast_phrase(text: str) -> bool:
    """A whole utterance that only stops or denies, so a mishearing costs nothing ("No.", "Wait, stop")."""
    return " ".join(text.casefold().replace(",", " ").strip(" \t.:;!?-").split()) in _SAFE_FAST_PHRASES


# Whisper fills silence and noise with phrases from its training data, or with the vocabulary prompt itself.
_HALLUCINATIONS = frozenset(
    {"thank you", "thanks for watching", "thank you for watching", "you", "bye", "thank you so much"}
)
NO_SPEECH_LIMIT = 0.5  # real speech in the rehearsal scored 0.03 to 0.14; noise read as words scored 0.63 to 0.77


def looks_hallucinated(text: str) -> bool:
    """Text Whisper produces from noise: a stock sign-off, or one word over and over ("Google, Google, Google")."""
    words = re.findall(r"[a-z']+", text.casefold())
    if not words or " ".join(words) in _HALLUCINATIONS:
        return bool(words)
    if any(leak in " ".join(words) for leak in ("command vocabulary", "proper names")):
        return True  # the vocabulary prompt read back
    if {"github", "youtube", "gmail"} <= set(words):
        return True  # the names-only prompt read back
    # The same word or short phrase four times in a row ("Google, Google…", "Good morning. Good morning…").
    for size in (1, 2, 3):
        for start in range(len(words) - 4 * size + 1):
            unit = words[start : start + size]
            if all(words[start + k * size : start + (k + 1) * size] == unit for k in range(1, 4)):
                return True
    return False


REPLY_TO_QUESTION_WORDS = 12  # an answer to "Which file?" is a name or a phrase, not a story


def should_act_on_follow_up(text: str, *, question_open: bool = False) -> bool:
    """Whether a sentence said without the wake word, in an open conversation or over Heliox's voice, is for
    Heliox to act on.

    It is when it stops or denies ("Wait, stop.", "No"), corrects or undoes ("Skip the backup.", "Undo that."), is
    itself a clear request ("Open my mail"), or answers the question Heliox just asked ("Which file?" "The blue
    one."). Anything else ("PowerShell" on its own, "The invoice is due on the thirty-first of November.") is
    overheard: Live may check it, nothing runs, and it never enters the conversation the planner reads.
    """
    if looks_hallucinated(text):  # "Thanks for watching", "Open, open, open, open": noise read as words
        return False
    if looks_like_conversation_turn(text):
        return True
    words = re.findall(r"[A-Za-z0-9']+", text)
    return question_open and 0 < len(words) <= REPLY_TO_QUESTION_WORDS


SHORT_CUT_OFF_SECONDS = 1.6  # "Wait, stop." is about a second of voice; a sentence said over Heliox is longer
# Speech that began at most this long before Heliox fell silent, and went on at least PAST_HELIOX_SECONDS after, is
# the person talking over the end of a reply (_began_as_heliox_stopped). Batch five's spoken run t2gap_b: first word
# 0.05 s before Heliox's reply ended after its first piece, voice on for 1.7 s after; its words were dropped.
STRADDLE_SECONDS = 1.0
PAST_HELIOX_SECONDS = 0.5


def is_cut_off_stop(voiced_seconds: float | None) -> bool:
    """Speech that began while Heliox was talking and holds at most SHORT_CUT_OFF_SECONDS of voice is a cut-off: its
    words are read strictly, and unless they are clearly a question or a request it is "stop".

    Said over Heliox's voice, "Wait, stop." came out as "PowerShell", "Brutes gold", "Bruins go home", "Very
    discovered.", "Good score.", "Visual Studio Code." and "Where we store home" in four rehearsals: those are still
    a stop. "Actually, how tall is it?" (about 1.2 s of voice) is a question, and Heliox answers it
    (addressing._interruption). Heliox has already stopped talking either way; after a stop it acknowledges (with an
    approval waiting, "Stop" denies it, as a spoken "No" would). A longer utterance said over Heliox is heard as what
    it is.
    """
    return voiced_seconds is not None and voiced_seconds <= SHORT_CUT_OFF_SECONDS


def vocative_wake_exact(text: str) -> bool:
    """The wake phrase with the exact name at the start of ``text`` ("Hey Heliox", "Heliox,")."""
    from pilot.system.addressing import vocative_wake

    wake = vocative_wake(text)
    return bool(wake and wake.exact)


def early_wake_agrees(opening_text: str, final_text: str) -> bool:
    """The wake phrase read from the opening counts only when the first word Whisper heard after it is among
    Parakeet's first five words: both recognisers then heard the same sentence start, and the opening is not a
    guess from a fragment. "Hey Heliox, what can" / "Hey Lokes, what can I say?" agrees; "Hey Heliox." alone, or
    a first word Parakeet did not hear, does not, and the whole utterance is checked as before."""
    prefix = loose_wake_prefix(opening_text)
    if not prefix:
        return False
    after = re.findall(r"[a-z']+", opening_text[len(prefix) :].casefold())
    if not after:
        return False

    def stem(word: str) -> str:
        return re.sub(r"[^a-z']", "", word.casefold()).split("'")[0]  # "what's" and "what" are the same start

    return stem(after[0]) in [stem(word) for word in final_text.split()[:5]]


class _Captured(tuple):
    """A captured audio block and the time its last sample arrived (capture clock, time.monotonic()'s base)."""

    __slots__ = ()

    def __new__(cls, block: Any, captured: float) -> _Captured:
        return super().__new__(cls, (block, captured))


def _unwrap(item: Any) -> tuple[Any, float]:
    """(frame, capture time) from a queue item; a bare frame (put there by a test) counts as captured now."""
    if isinstance(item, _Captured):
        return item[0], item[1]
    return item, time.monotonic()


def _portaudio_capture_end(time_info: Any, frames: int, rate: int) -> float | None:
    """The ADC time of the end of this input buffer from PortAudio's callback time info, on time.monotonic()'s
    clock, or None when the host API does not report it (0, as some ALSA and PulseAudio paths do)."""
    try:
        adc = float(time_info.inputBufferAdcTime)
        current = float(time_info.currentTime)
    except Exception:
        return None
    if adc <= 0.0 or current <= 0.0:
        return None
    return time.monotonic() - (current - adc) + frames / float(rate)


def _cancel(task: asyncio.Future[Any] | None) -> None:
    if task is not None and not task.done():
        task.cancel()


def is_short_decision(text: str) -> bool:
    """ "No", "Yes", "Stop": complete answers, however short."""
    return " ".join(text.casefold().strip(" \t,.:;!?-").split()) in _AUTONOMOUS_SHORT_DECISIONS


# Words a request cannot end on: the person paused in the middle ("remind me to | call the bank", "open the | deck").
_UNFINISHED_LAST = frozenset(
    {"a", "an", "the", "to", "and", "or", "but", "nor", "of", "for", "with", "my", "your", "our", "their", "its"}
    | {"at", "from", "into", "onto", "about", "because", "if", "than", "whether"}
)
# "Remind me too": how a recogniser writes "remind me to" when the sentence stops there.
_UNFINISHED_TOO = re.compile(
    r"\b(?:remind|ask|tell|want|wanted|need|have|going|got|try|trying|like|love|used|able|forget|forgot)\s+"
    r"(?:me\s+|him\s+|her\s+|them\s+|us\s+)?too$"
)


_PAUSE_MARKS = " ,;:-.–—…"  # what a recogniser writes where the person paused


def sounds_unfinished(text: str) -> bool:
    """The words stop mid-sentence, so the listener waits for the rest (UNFINISHED_WAIT_SECONDS).

    Never for words that are already a whole thing to act on, whatever mark a recogniser put after them: a control
    word or phrase ("Stop,", "Never mind,", "Cancel that,"), a short decision ("No,", "Yes,") or a safe fast phrase,
    of up to three words; nor for anything of one or two words ending in a pause mark ("Go on,", "Shut up,") unless
    its last word is one no request ends on ("Open the,"). Otherwise: a trailing comma, dash or ellipsis (how the
    recognisers write a pause in the middle of a sentence) after three or more words, or a last word no request ends
    on ("remind me to", "remind me too"). "?" and "!" end a sentence whatever comes before."""
    from pilot.system.addressing import CONTROL

    stripped = text.strip()
    if not stripped or stripped.endswith(("?", "!")):
        return False
    core = stripped.rstrip(_PAUSE_MARKS)
    words = re.findall(r"[a-z0-9']+", core.casefold())  # "at 10." ends on 10, not on "at"
    if not words:
        return False
    if len(words) <= 3 and (CONTROL.match(core.casefold()) or is_short_decision(core) or is_safe_fast_phrase(core)):
        return False
    ends_badly = words[-1] in _UNFINISHED_LAST or bool(_UNFINISHED_TOO.search(" ".join(words)))
    if ends_badly and _stranded_preposition(words):
        return False  # "What am I training for": a whole question that ends on its preposition
    if stripped.endswith((",", ";", ":")) and not ends_badly and _whole_request(words):
        # "suggest a quick lunch idea,": Parakeet ends a finished request on a comma where Whisper wrote a full stop
        # (live measurement of 6ea1149, 24 November: held 2.5 s for a rest that never came). A request or question
        # whose last word can end one is whole; a statement or an opening clause ("when I was at school during
        # exams,") still waits, as does a dash or an ellipsis, where the voice itself trailed off.
        return False
    if stripped.endswith((",", ";", ":", "-", "\u2013", "\u2014", "...", "\u2026")):
        return ends_badly or len(words) > 2
    return len(words) >= 2 and ends_badly


_WH = frozenset({"what", "what's", "who", "who's", "where", "where's", "which", "whom", "whose"})
_STRANDED = frozenset({"for", "about", "at", "from", "with", "in", "on", "of", "to", "into", "by"})
_OBJECT_PRONOUNS = frozenset({"it", "this", "that", "them", "me", "you", "him", "her", "us", "these", "those"})


def _stranded_preposition(words: list[str]) -> bool:
    """A question with a wh-word first that ends on the preposition its wh-word belongs to: "What am I training
    for", "Who is this from", "What are you looking at". The word before the preposition is a verb ("training",
    "looking") or a pronoun ("this", "it"); "What is the capital of" (a noun before it) still trails off."""
    if len(words) < 3 or words[0] not in _WH or words[-1] not in _STRANDED:
        return False
    before = words[-2]
    if before in _OBJECT_PRONOUNS:
        return words[-1] != "to"  # "Who is this for"; "What do you want me to" may go on
    return before.endswith(("ing", "ed")) or before in _ASKING_VERBS


_ASKING_VERBS = frozenset({"look", "wait", "talk", "ask", "think", "go", "come", "pay", "use", "work", "listen",
                           "living", "live", "be", "been", "up"})  # fmt: skip


_SUBORDINATE = frozenset(
    {"if", "because", "while", "after", "before", "since", "although", "though", "once", "until", "unless", "whenever"}
)
_ASKING = frozenset(
    {"is", "are", "was", "were", "do", "does", "did", "can", "could", "will", "would", "should", "shall"}
)


def _whole_request(words: list[str]) -> bool:
    """The words are a request or a question in themselves ("suggest a quick lunch idea", "what time is it"), not
    the opening clause of a longer sentence ("when I was at school", "if it rains")."""
    from pilot.system.addressing import IMPERATIVE_START, QUESTION_START, SOFTENER

    said = SOFTENER.sub("", " ".join(words)).strip()
    if not said:
        return False
    first, _, rest = said.partition(" ")
    if first in _SUBORDINATE:
        return False
    if first == "when":
        return rest.split()[:1] != [] and rest.split()[0] in _ASKING  # "when is ..." asks; "when I was ..." opens
    return bool(IMPERATIVE_START.match(said) or QUESTION_START.match(said) or first in _MORE_REQUEST_VERBS)


# Verbs a spoken request starts with that the addressing rule's list does not hold (it is about who is addressed).
_MORE_REQUEST_VERBS = frozenset(
    {"suggest", "recommend", "plan", "describe", "compare", "calculate", "convert", "define", "name", "list", "find",
     "pick", "choose", "think", "teach", "spell", "count", "estimate"}
)  # fmt: skip


# A reply to something Heliox asked or said is whole whatever it ends on ("No,", "The blue one,"), as is "stop".
_ANSWER_REASONS = frozenset({"live reply", "follow-up: reply", "follow-up: control"})


# How "Hey Heliox" comes out of a recogniser that has never heard the name: "Hay heliog", "Hey helioch's",
# "Heliocs". Matched on sound at the very start of an utterance: a greeting-like word, then a word that starts
# like "heli" and is short. "Hello", "Hillary", "Healy" and "helicopter" do not match.
# "Here Heliox", "Dear Heliox" and "Hello Heliox" are how Whisper wrote the owner's "Hey Heliox" through a headset.
_WAKE_LEAD = (
    frozenset({"hey", "hay", "hi", "hei", "heh", "eh", "ay", "a", "oh", "okay", "ok", "here", "hear", "dear", "hello"})
    | voice_words.GREETING_WORDS
)  # the greetings of other languages before the name ("Oye Heliox")
_WAKE_NAME = re.compile(r"^h[ei]l{1,2}[iy][a-z]{0,5}$")
_WAKE_NAME_ALONE = re.compile(r"^hel{1,2}io[a-z]{0,3}$")
_WORD = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")


def loose_wake_prefix(transcript: str) -> str:
    """The leading words that sound like the wake phrase, as they appear in ``transcript``; "" when none."""
    words = list(_WORD.finditer(transcript[:60]))
    if not words:
        return ""

    def name_like(match: re.Match[str], pattern: re.Pattern[str]) -> bool:
        token = match.group(0).casefold()
        token = token[:-2] if token.endswith("'s") else token
        return bool(pattern.match(token))

    first = words[0]
    if first.group(0).casefold() in _WAKE_LEAD and len(words) > 1 and name_like(words[1], _WAKE_NAME):
        return transcript[: words[1].end()]
    if name_like(first, _WAKE_NAME_ALONE):
        return transcript[: first.end()]
    return ""


def opening_can_confirm(text: str) -> bool:
    """A reading of the opening that could confirm the wake phrase: the phrase, then at least one word after it.
    "Hey Heliox." alone never agrees with the final words (early_wake_agrees), so it confirms nothing."""
    prefix = loose_wake_prefix(text)
    return bool(prefix) and bool(re.search(r"[a-z']", text[len(prefix) :].casefold()))


def opening_cannot_confirm(early: Any) -> bool:
    """The early reading of the opening has finished and cannot confirm the wake phrase: it failed, holds none, or
    holds the phrase with nothing after it."""
    if not early.done():
        return False
    if early.cancelled() or early.exception() is not None:
        return True
    return not opening_can_confirm(str(early.result() or ""))


_ECHO_FREE_OUTPUTS = ("headphone", "headset", "earphone", "earbud", "airpods", "buds", "hands-free", "handsfree")


def echo_free_output(device_name: str) -> bool:
    """Whether Heliox's voice goes to the person's ears only (a headset), so the microphone cannot hear it."""
    name = device_name.casefold()
    return any(word in name for word in _ECHO_FREE_OUTPUTS)


def default_output_name() -> str:
    """The name of the device Heliox's voice plays on, or "" when it cannot be read."""
    try:
        from pilot.system.audio_health import soundcard_module

        sc = soundcard_module()
        speaker = sc.default_speaker()
        return str(speaker.name) if speaker is not None else ""
    except Exception:
        return ""


class BargeInGate:
    """Decides, from the listener's voice-activity state, that the person has started talking over Heliox.

    Pure and clock-driven so it can be tested. With a headset Heliox cannot hear itself, so voice activity that
    lasts ``hold_seconds`` is the person (a cough or a click is shorter). With open speakers the microphone also
    hears Heliox, so it needs voice activity that lasts longer and is clearly louder than what the microphone
    picked up while Heliox was talking before it (``echo_factor`` times that level).
    """

    # Below this level (-50 dBFS) the microphone does not hear Heliox at all (a noise-gated desk microphone gave
    # digital silence while Heliox talked through the speakers): open speakers then need no longer hold than a
    # headset, and the echo comparison still applies.
    INAUDIBLE_ECHO = 0.003

    def __init__(
        self,
        *,
        echo_free: bool,
        hold_seconds: float = 0.25,
        open_hold_seconds: float = 0.4,
        echo_factor: float = 2.5,
        baseline_seconds: float = 0.5,
        adapt_to_echo: bool = True,
    ) -> None:
        self.echo_free = echo_free
        self.hold = hold_seconds if echo_free else open_hold_seconds
        self.headset_hold = hold_seconds
        self.adapt_to_echo = adapt_to_echo
        self.echo_factor = echo_factor
        self.baseline_seconds = baseline_seconds
        self._started: float | None = None
        self._first: float | None = None
        self._samples: list[tuple[float, float]] = []  # (when, microphone level) while Heliox talks

    def seed(self, samples: list[tuple[float, float]]) -> None:
        """Start from what the microphone heard while Heliox spoke the piece before this one of the same reply: how
        loud Heliox is in the microphone is known from the first moment, so speech the person begins in the gap
        between two pieces, or just as the next one starts, is judged at once instead of never (BargeInWatcher)."""
        kept = [(float(when), float(level)) for when, level in samples][-400:]
        if kept:
            self._samples = kept
            self._first = kept[0][0]

    def echo_samples(self) -> list[tuple[float, float]]:
        """The levels heard before the person started talking: Heliox alone, for the next piece's gate."""
        started = self._started
        return [(when, level) for when, level in self._samples if started is None or when < started]

    def push(self, now: float, speaking: bool, level: float) -> bool:
        if self._first is None:
            self._first = now
        self._samples.append((now, level))
        del self._samples[:-400]
        if not speaking:
            self._started = None
            return False
        if self._started is None:
            self._started = now
        held = now - self._started
        if held < min(self.hold, self.headset_hold):
            return False
        if self.echo_free:
            return held >= self.hold
        before = [lvl for when, lvl in self._samples if when < self._started]
        if not before or self._started - self._first < self.baseline_seconds:
            return False  # no idea yet how loud Heliox itself is in the microphone
        echo = sorted(before)[len(before) // 2]
        hold = self.headset_hold if self.adapt_to_echo and echo < self.INAUDIBLE_ECHO else self.hold
        if held < hold:
            return False
        during = sorted(lvl for when, lvl in self._samples if when >= self._started)
        return during[len(during) // 2] >= self.echo_factor * max(echo, 1e-4)


class BargeInWatcher:
    """Stops Heliox when the person talks over it, from the listener's own voice-activity state.

    It reads flags the listener keeps up to date and never takes audio frames, so it cannot race the listener for
    the utterance (which is then heard and transcribed as usual). Shaped like a recorder for speak_interruptible.
    """

    POLL_SECONDS = 0.02
    # The echo heard during the last piece is used for the next one when that one starts within this long: the
    # pieces of one reply follow each other with a gap of a few tenths of a second.
    ECHO_CARRY_SECONDS = 3.0
    # Voice that began this long after the last piece ended, and before this piece's watch began, is the person:
    # Heliox's own echo of the last piece has died away by then, and this piece has not started.
    ECHO_TAIL_SECONDS = 0.15

    def __init__(self, listener: Any, *, echo_free: bool, clock: Any = time.monotonic) -> None:
        self.listener = listener
        self.gate = BargeInGate(echo_free=echo_free)
        self.clock = clock
        self.detected_at: float | None = None
        self.began_at: float | None = None
        self.last_piece_ended: float | None = None
        carried = getattr(listener, "barge_echo", None)
        if isinstance(carried, tuple) and len(carried) == 2 and isinstance(carried[0], float):
            if clock() - carried[0] <= self.ECHO_CARRY_SECONDS:
                self.gate.seed(list(carried[1]))
                self.last_piece_ended = carried[0]

    @property
    def is_active(self) -> bool:
        return bool(self.listener.is_running and self.listener._recorder.is_active)

    def _began_in_the_gap(self, since: Any) -> bool:
        """The person's voice began before this piece's watch began, and after Heliox's last piece (and its echo)
        ended: it cannot be Heliox, so it is judged on the headset's hold from when it began."""
        if not isinstance(since, float) or self.began_at is None or since >= self.began_at:
            return False
        ended = self.last_piece_ended
        if ended is not None and since < ended + self.ECHO_TAIL_SECONDS:
            return False
        return self.clock() - since >= self.gate.headset_hold

    async def wait_for_speech_start(self, timeout: float | None = None) -> bool:
        try:
            return await self._wait_for_speech_start(timeout)
        finally:
            # The next piece of the reply starts from what this one heard of Heliox (BargeInGate.seed).
            with contextlib.suppress(Exception):
                # A piece just cut is still heard until the device has played what it held. One this watch stops is cut
                # right after it, so its fade and the open line's own latency are still to come.
                heard_for = _output_line.still_heard_for()
                if self.detected_at is not None:
                    heard_for = max(heard_for, FADE_SECONDS + _output_line.output_latency())
                self.listener.barge_echo = (self.clock() + heard_for, self.gate.echo_samples())

    async def _wait_for_speech_start(self, timeout: float | None = None) -> bool:
        deadline = None if timeout is None else self.clock() + timeout
        recorder = self.listener._recorder
        self.began_at = self.clock()
        while deadline is None or self.clock() < deadline:
            continuing = getattr(self.listener, "continuation_due", None)
            if (
                self.listener.user_is_speaking
                and callable(continuing)
                and continuing(getattr(recorder, "speech_started_at", None)) is True
            ):
                # The person is finishing the sentence Heliox started answering too soon: Heliox yields at once.
                # Not a stop: nothing is cancelled because of it, and the words are joined to the turn they continue.
                self.detected_at = self.clock()
                self.listener.note_yield()
                logger.info("The person went on with their sentence; Heliox yields")
                return True
            # Voice activity on the capture clock: under a recognition backlog the recorder's own flag lags.
            since = getattr(recorder, "capture_speech_since", "")
            speaking = (
                (since is not None) if since is None or isinstance(since, float) else self.listener.user_is_speaking
            )
            pushed = self.gate.push(self.clock(), bool(speaking), float(recorder.last_frame_rms))
            if pushed or (speaking and self._began_in_the_gap(since)):
                self.detected_at = self.clock()
                self.listener.note_interruption()
                logger.info("The person started talking over Heliox; stopping speech")
                return True
            await asyncio.sleep(self.POLL_SECONDS)
        return False


def _looks_like_autonomous_voice_intent(text: str) -> bool:
    """Reject ambient fragments while preserving natural hands-free intent."""
    normalized = " ".join(text.casefold().strip(" \t,.:;!?-").split())
    return normalized in _AUTONOMOUS_SHORT_DECISIONS or bool(_AUTONOMOUS_COMMAND_START.match(normalized))


# The currently in-flight speak() call, if any -- module-level so that ANY
# two callers anywhere in the daemon (executor.py's cognitive-stress-gate
# phrase, AutonomousExecutor's end-of-job announcement, server.py's voice
# response path, ...) automatically supersede each other, mirroring the
# frontend's tts.ts calling speechSynthesis.cancel() before every speak.
# Keyed by nothing (there's only ever one daemon-side voice output device),
# same pop/cancel idiom VoiceGestureWorkflowEngine._active_tasks uses per
# workflow_id, just with a single slot instead of a dict.
_current_speech_task: asyncio.Task[str] | None = None


# The local voice (Kokoro/Pocket) runs in a worker process whose lifecycle lives in local_tts_worker: it stays
# loaded while a conversation is plausible, starts when the person is heard, and speaks sentence by sentence.
FADE_SECONDS = 0.008  # a cut-off voice ramps down this fast: no click, and nothing left to drain
# A hum (pilot.conversation.acknowledge) cut by the answer fades over this long: 8 ms down from a loud vowel can be
# heard as a click, and the answer waits at most this much longer for it (it is never a barge-in, which keeps 8 ms).
HUM_CUT_FADE_SECONDS = 0.03
# The longest the next piece waits for a cut one's fade to be played (one or two blocks of the line, 10 to 20 ms each,
# plus the fade): a line whose device has stopped asking for audio never holds the next piece longer.
CUT_FADE_WAIT_SECONDS = 0.08


OUTPUT_LINE_IDLE_SECONDS = 300.0  # as long as the local voice stays loaded (tts_keep_loaded_seconds' default)

# How the output line reaches the speakers on Windows (voice.output_interface): "auto" and "wasapi" open the default
# output through WASAPI in shared mode (other programs keep playing), "classic" through MME's Sound Mapper. On one
# laptop's speakers PortAudio reported 25 ms of output latency for WASAPI and 93 ms for MME at 24 kHz. macOS and
# Linux have one interface each and ignore the setting.
OUTPUT_INTERFACES = ("auto", "wasapi", "classic")
WASAPI_HOST_API = "Windows WASAPI"
# WASAPI plays on the device it was opened on, where the Sound Mapper follows the default output by itself: the
# default is read again before a sentence when the last reading is older than this (a reading took 3 to 8 ms).
DEFAULT_OUTPUT_CHECK_SECONDS = 1.0
# While a sentence plays through WASAPI its stream is looked at this often. It has failed when it is no longer
# active, or when it asked for no audio for this long: the shorter limit once it has asked before, the longer one for
# a stream that has just opened (opening took up to 3.2 s, see _OutputLine). A look counts only when it really
# happened, so a daemon that was held up does not take its own pause for the device's.
OUTPUT_WATCH_STEP_SECONDS = 0.05
OUTPUT_STALL_LOOKS = 10
OUTPUT_START_LOOKS = 80


def reported_output_latency(stream: Any) -> float:
    """The seconds from a block handed to ``stream`` to its sound at the speaker, as PortAudio reports them for the
    open stream; 0.0 when it does not say."""
    try:
        return max(0.0, float(getattr(stream, "latency", 0.0) or 0.0))
    except (TypeError, ValueError):
        return 0.0


def _wanted_output_interface() -> str:
    """The person's choice for Windows output (voice.output_interface), from the daemon's settings."""
    config = _daemon_config
    found = str(getattr(getattr(config, "voice", None), "output_interface", "auto") or "auto")
    return found if found in OUTPUT_INTERFACES else "auto"


_com_kept = False


def _keep_com_ready() -> None:
    """Windows: keep COM's multithreaded apartment for the life of the process. The line is opened on whichever worker
    thread speaks, and a WASAPI stream opened on a thread without COM does not start."""
    global _com_kept
    if _com_kept:
        return
    try:
        import ctypes

        cookie = ctypes.c_void_p()
        _com_kept = ctypes.windll.ole32.CoIncrementMTAUsage(ctypes.byref(cookie)) >= 0  # type: ignore[attr-defined]
    except Exception:  # not Windows (a test's stand-in), or a Windows without the call
        logger.debug("COM could not be kept ready for the output line", exc_info=True)


def _wasapi_output_index(sd: Any, name: str) -> int | None:
    """The WASAPI entry of the output called ``name`` (the default output's own name, read live), or None. The same
    device has another index, and on MME a shortened name, under each sound interface, so it is looked up by its full
    name among the WASAPI entries only. Two outputs of one name: WASAPI's own default when it is one of them, else
    None, since a guess could speak on the wrong one. Without a name: WASAPI's own default."""
    apis = list(sd.query_hostapis())
    api = next((position for position, found in enumerate(apis) if found.get("name") == WASAPI_HOST_API), None)
    if api is None:
        return None
    default = int(apis[api].get("default_output_device", -1))
    if not name:
        return default if default >= 0 else None
    wanted = name.strip().casefold()
    matches = [
        int(info.get("index", position))
        for position, info in enumerate(sd.query_devices())
        if info.get("hostapi") == api
        and int(info.get("max_output_channels", 0) or 0) > 0
        and str(info.get("name", "")).strip().casefold() == wanted
    ]
    if len(matches) == 1:
        return matches[0]
    return default if default in matches else None


class _OutputLine:
    """One output stream kept open between Heliox's sentences, playing silence when nothing is being said.

    Opening a stream on the owner's machine took 1.0 to 1.1 s before the first sample reached the device (3.2 s for
    the first open after a while; MME, WASAPI and DirectSound alike, Realtek speakers). Opened per sentence, that
    put a 3 s pause before "Okay, stopped." after the person cut Heliox off, although the words were ready. The line
    opens when listening starts or Heliox is about to speak, stays open while a conversation is plausible, and
    closes after OUTPUT_LINE_IDLE_SECONDS of silence.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()  # opening and closing
        self._current_lock = threading.Lock()
        self.stream: Any = None
        self.rate = 0
        self.channels = 0
        self.current: _Playback | None = None
        self.last_used = time.monotonic()
        self._idle_timer: threading.Timer | None = None
        # The system default output when the line opened ("" when it cannot be read), and whether the next open
        # must refresh PortAudio's device list first (it is read once, so a new default is otherwise not seen).
        self.device_name = ""
        self.device_index: int | None = None  # the PortAudio device the line opened on (None: the host's default)
        self._stale_devices = False
        self.notice = ""
        # A new default output the line could not open while listening (not in PortAudio's device list): said once.
        self._unreachable_default = ""
        # macOS while listening through PortAudio: the microphone's device index, so each open of the line decides
        # pinned and latency from where it really opens (None: no listener on macOS).
        self.microphone_index: int | None = None
        # macOS, with the microphone on the default output's Core Audio device (_same_core_audio_device): the line
        # stays open while the listener runs (no idle close), and after every new open the microphone is reopened
        # (``on_opened``), since opening an output stream in this process stops that device's input stream.
        self.pinned = False
        self.on_opened: Any = None  # callable() -> None, run in its own thread after the line opened a new stream
        # The latency new streams open with: "low" everywhere, MAC_SAME_DEVICE_LATENCY while the microphone shares the
        # line's device on macOS. A line open at another latency is reopened at the next ensure().
        self.wanted_latency: Any = "low"
        self._opened_latency: Any = None
        self._latency_logged: set[str] = set()  # outside the macOS listener, each setting's buffer is logged once
        self.running = threading.Event()  # set by the first callback after an open
        self._just_opened = False
        # Windows (OUTPUT_INTERFACES): "wasapi" while the open stream is a WASAPI one, else "" (PortAudio's default
        # interface); what the line was last opened for (_windows_plan); the outputs WASAPI failed on in this session.
        self.interface = ""
        self._plan: tuple[str, str] | None = None
        self._wasapi_failed: set[str] = set()
        self._default_output: tuple[str, float] | None = None  # (name, when it was read)
        self._classic_next = False  # the next open is for the rest of a sentence WASAPI dropped: MME, whatever the plan
        self.blocks = 0  # how many blocks the open stream has asked for
        self.heard_until = 0.0  # after a cut: when the last sound the device still held has been heard (monotonic)

    def callback(self, outdata: Any, frames: int, time_info: Any, status: Any) -> None:
        self.running.set()  # the device has asked for audio: the stream is really running
        self.blocks += 1
        with self._current_lock:
            current = self.current
        if current is None:
            outdata.fill(0)
            return
        current.callback(outdata, frames, time_info, status)
        if current.fade_left == 0:
            # The cut-off has faded to nothing: silence from the next block.
            with self._current_lock:
                if self.current is current:
                    self.current = None

    def ensure(self, rate: int, channels: int) -> Any:
        """The open stream for this format, opening (or reopening for another format) when needed."""
        stream = self._ensure_locked(rate, channels)
        hook = self.on_opened
        if stream is not None and getattr(self, "_just_opened", False) and hook is not None:
            self._just_opened = False
            threading.Thread(target=hook, name="heliox-input-after-output", daemon=True).start()
        return stream

    def _ensure_locked(self, rate: int, channels: int) -> Any:
        with self._lock:
            self._just_opened = False
            if (
                self.stream is not None
                and self.rate == rate
                and self.channels == channels
                and self._opened_latency == self.wanted_latency
                and self._windows_line_stands_locked()
            ):
                return self.stream
            self._close_locked()
            _raise_if_not_released("speaker")
            import sounddevice as sd

            if self._stale_devices:
                self._stale_devices = False
                _refresh_portaudio_devices(sd)
            if self._open_wasapi_locked(sd, rate, channels):
                return self.stream
            index, name, found = _current_default_output(sd)
            if not found:
                # The new default cannot be opened (not in PortAudio's list): stay where the line was, or on
                # PortAudio's own default, and name that device, never the one it did not reach.
                if self.device_index is not None:
                    index, name = self.device_index, self.device_name
                else:
                    index = _portaudio_default_output_index(sd)
                    name = _portaudio_device_name(sd, index)
            self._decide_pin_locked(sd, index)
            latency = self.wanted_latency
            options: dict[str, Any] = {"device": index} if index is not None else {}
            opening = time.monotonic()
            stream = self._new_stream(sd, rate, channels, latency, options)
            self.running.clear()
            try:
                stream.start()
            except Exception:
                _discard_stream(stream, "speaker")  # opened but not started: do not leave it open
                raise
            _trace_line_open(stream, opening, latency, rate, name or index)
            self.device_name = name
            self.device_index = index
            if found:
                self._unreachable_default = ""
            self.stream, self.rate, self.channels = stream, rate, channels
            self._opened_latency = latency
            self._log_latency(stream, latency)
            self._just_opened = True
            self._touch_locked()
            return stream

    def _new_stream(self, sd: Any, rate: int, channels: int, latency: Any, options: dict[str, Any]) -> Any:
        return sd.OutputStream(
            samplerate=rate, channels=channels, dtype="float32", callback=self.callback, latency=latency, **options
        )

    # ── Windows: WASAPI in shared mode, with MME as the way back ──

    def _windows_plan(self) -> tuple[str, str] | None:
        """How the next open reaches the speakers: ("wasapi", the default output's name) or ("classic", ""). None on
        macOS and Linux. "Automatic" stays with MME when the default output's name cannot be read, since a WASAPI
        stream could then not follow a new default."""
        if CURRENT_PLATFORM != Platform.WINDOWS:
            return None
        choice = _wanted_output_interface()
        if choice == "classic":
            return "classic", ""
        now = time.monotonic()
        if self._default_output is None or now - self._default_output[1] > DEFAULT_OUTPUT_CHECK_SECONDS:
            from pilot.system.audio_health import default_speaker_name

            self._default_output = (default_speaker_name(), now)
        name = self._default_output[0]
        if name in self._wasapi_failed or (not name and choice == "auto"):
            return "classic", ""
        return "wasapi", name

    def _windows_line_stands_locked(self) -> bool:
        """Whether the open line is still the one to speak on: False for a WASAPI stream that has stopped, a new
        default output, or another choice in Settings. Never changed under a piece that is playing."""
        if CURRENT_PLATFORM != Platform.WINDOWS:
            return True
        if self.interface == "wasapi" and getattr(self.stream, "active", True) is False:
            self._stale_devices = True
            return False
        if self.current is not None:
            return True
        plan = self._windows_plan()
        if plan == self._plan:
            return True
        self._stale_devices = True  # perhaps an output that appeared after PortAudio read its device list
        return False

    def _open_wasapi_locked(self, sd: Any, rate: int, channels: int) -> bool:
        """Open the line through WASAPI when that is the plan. Any failure is remembered for that output until Heliox
        restarts, logged in one line, and answered by the caller opening MME for the same sentence."""
        self._plan = plan = self._windows_plan()
        if self._classic_next and plan is not None:
            self._classic_next, self._plan = False, ("classic", "")
            return False
        if plan is None or plan[0] != "wasapi":
            return False
        name = plan[1]
        opening = time.monotonic()
        stream = None
        try:
            index = _wasapi_output_index(sd, name)
            if index is None:
                _refresh_portaudio_devices(sd)  # it may have appeared after the list was read
                index = _wasapi_output_index(sd, name)
            if index is None:
                raise LookupError("not among the WASAPI outputs")
            options: dict[str, Any] = {}
            with contextlib.suppress(AttributeError, TypeError):
                # Shared mode plays the device's own format only; Windows converts the voice's rate and channels. A
                # sounddevice without the conversion opens only a device at the voice's rate, and else MME takes over.
                options["extra_settings"] = sd.WasapiSettings(exclusive=False, auto_convert=True)
            _keep_com_ready()
            stream = self._new_stream(sd, rate, channels, self.wanted_latency, {"device": index, **options})
            self.running.clear()
            self.blocks = 0
            stream.start()
        except Exception as error:
            if stream is not None:
                _discard_stream(stream, "speaker")
            self._wasapi_failed_locked(name, str(error) or type(error).__name__)
            return False
        _trace_line_open(stream, opening, self.wanted_latency, rate, name or index, "wasapi")
        self.interface = "wasapi"
        self.device_name = name or _portaudio_device_name(sd, index)
        self.device_index = index
        self._unreachable_default = ""
        self.stream, self.rate, self.channels = stream, rate, channels
        self._opened_latency = self.wanted_latency
        self._log_latency(stream, self.wanted_latency)
        self._just_opened = True
        self._touch_locked()
        return True

    def _wasapi_failed_locked(self, name: str, reason: str) -> None:
        self._wasapi_failed.add(name)
        self._plan = ("classic", "")
        logger.warning(
            "WASAPI output failed on %s (%s); Classic (MME) speaks there until Heliox restarts",
            name or "the default output",
            " ".join(reason.split()),
        )

    def leave_wasapi(self, reason: str) -> None:
        """The WASAPI stream failed while a piece was playing: remember it for this output and close the stream, so
        the next ensure() opens MME and the piece goes on there."""
        with self._current_lock:
            self.current = None
        with self._lock:
            self._wasapi_failed_locked(self.device_name, reason)
            self._stale_devices = self._classic_next = True
            self._close_locked()

    def forget_wasapi_failures(self) -> None:
        """The person chose an output interface in Settings: WASAPI is tried again on every output."""
        self._wasapi_failed = set()  # replaced, not cleared under the lock: a device may be opening for seconds

    def output_latency(self) -> float:
        """The open stream's reported output latency in seconds (0.0 when nothing is open)."""
        return reported_output_latency(self.stream)

    def note_cut(self, fade_seconds: float) -> None:
        """A piece is being cut now: its fade and what the device already holds are still heard."""
        self.heard_until = time.monotonic() + fade_seconds + self.output_latency()

    def still_heard_for(self) -> float:
        """The seconds until the end of the last cut piece has been heard (0.0 when it has)."""
        return max(0.0, self.heard_until - time.monotonic())

    def _log_latency(self, stream: Any, latency: Any) -> None:
        """Log the output buffer PortAudio reports, which is how late a cut-off is still heard (the fade acts on the
        next block; what the device already holds plays out), and where the line opened. On macOS while a listener
        has given the line its microphone, every open: each one decides pinned and latency, and they are rare (the
        start, a moved default output, a device lost). Elsewhere once per setting: there the line reopens for each
        voice rate, and the figure does not change."""
        every_open = CURRENT_PLATFORM == Platform.MACOS and self.microphone_index is not None
        setting = f"{self.interface} {latency}"
        if not every_open and setting in self._latency_logged:
            return
        self._latency_logged.add(setting)
        try:
            seconds = float(stream.latency)
        except (AttributeError, TypeError, ValueError):
            return
        where = self.device_name or (
            f"device {self.device_index}" if self.device_index is not None else "the default output"
        )
        if self.interface:
            where += " through WASAPI"
        logger.info(
            "Output line opened at latency %r: latency %d ms at %d Hz on %s",
            latency,
            round(seconds * 1000),
            self.rate,
            where,
        )

    def _decide_pin_locked(self, sd: Any, index: int | None) -> None:
        """macOS while listening: pinned and at the default latency when this open lands on the microphone's device,
        unpinned at "low" when it does not (nothing to protect there). Elsewhere nothing changes."""
        if CURRENT_PLATFORM != Platform.MACOS or self.microphone_index is None or self.on_opened is None:
            return
        target = index if index is not None else _portaudio_default_output_index(sd)
        same = target is not None and int(target) == int(self.microphone_index)
        if same != self.pinned:
            logger.info("Output line opens %s the microphone's device", "on" if same else "away from")
        self.pinned = same
        self.wanted_latency = MAC_SAME_DEVICE_LATENCY if same else "low"

    def rate_for(self, rate: int) -> int:
        """The rate a sentence at ``rate`` plays at. While the line is pinned (macOS, the microphone on its device) it
        is the line's own rate, or LOCAL_VOICE_RATE when the line is closed: a reopen for another rate would stop
        the microphone (run 43426052142: a 22050 Hz sentence cost 3.2 s of hearing). Elsewhere, ``rate`` itself:
        the line reopens for it as before."""
        with self._lock:
            if not self.pinned:
                return rate
            return self.rate if self.stream is not None and self.rate else LOCAL_VOICE_RATE

    def channels_for(self, channels: int) -> int:
        with self._lock:
            if not self.pinned:
                return channels
            return self.channels if self.stream is not None and self.channels else 1

    def attach(self, playback: _Playback) -> None:
        """Put ``playback`` on the line. A piece cut a moment ago (an answer cut a hum) still fading is let finish its
        fade first, at most CUT_FADE_WAIT_SECONDS: taking the line from it mid-fade would stop it mid-sample, which
        clicks. The cut returns before the device has asked for the next block, so the next piece can come that fast."""
        with self._current_lock:
            previous = self.current
        if (
            previous is not None
            and previous is not playback
            and previous.fade_left is not None
            and self.running.is_set()
            and not previous.faded.is_set()
        ):
            previous.faded.wait(CUT_FADE_WAIT_SECONDS)
        with self._current_lock:
            self.current = playback

    def detach(self, playback: _Playback) -> None:
        with self._current_lock:
            if self.current is playback:
                self.current = None
        with self._lock:
            self._touch_locked()

    def _touch_locked(self) -> None:
        self.last_used = time.monotonic()
        if self._idle_timer is not None:
            self._idle_timer.cancel()
        self._idle_timer = threading.Timer(OUTPUT_LINE_IDLE_SECONDS, self._close_if_idle)
        self._idle_timer.daemon = True
        self._idle_timer.start()

    def _close_if_idle(self) -> None:
        with self._lock:
            if self.pinned:
                return  # the microphone shares its device: closing and reopening the line would stop it again
            if self.current is None and time.monotonic() - self.last_used >= OUTPUT_LINE_IDLE_SECONDS - 0.5:
                self._close_locked()

    def _close_locked(self) -> None:
        stream, self.stream, self.rate, self.channels = self.stream, None, 0, 0
        self.interface = ""
        if stream is not None:
            _discard_stream(stream, "speaker")

    def close(self) -> None:
        with self._lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
            self._close_locked()

    def device_lost(self, reason: str) -> None:
        """The stream stopped playing (device removed): close it; the next sentence reopens on the current default."""
        logger.warning("Speaker output lost (%s); reopening on the current default device", reason)
        self.notice = f"The speaker output stopped ({reason}); switched to the current default device."
        with self._current_lock:
            self.current = None
        with self._lock:
            self._stale_devices = True
            self._close_locked()

    def check_device(self, default_name: str) -> bool:
        """Follow the system default output (headphones unplugged, another device chosen) while idle. Returns True
        when the line moved (or was reopened after it stopped), with ``notice`` saying where it now speaks; False when
        nothing changed, or when the new default cannot be opened while listening (``notice`` then says so)."""
        with self._lock:
            if self.stream is None or self.current is not None:
                return False
            if CURRENT_PLATFORM == Platform.WINDOWS and default_name:
                self._default_output = (default_name, time.monotonic())
            moved = bool(default_name and self.device_name and default_name != self.device_name)
            stopped = getattr(self.stream, "active", True) is False
            if not (moved or stopped):
                return False
            if moved and not stopped:
                try:
                    import sounddevice as sd
                except ImportError:
                    return False
                _index, _name, found = _current_default_output(sd, default_name)
                if not found and _portaudio_inputs_open:
                    # PortAudio's device list is from before this device appeared, and re-reading it would close the
                    # microphone: keep speaking where the line is, and say so once (not a switch that did not happen).
                    if default_name != self._unreachable_default:
                        self._unreachable_default = default_name
                        self.notice = (
                            f"{default_name} is not in the device list Heliox can open while it listens; still "
                            f"speaking on {self.device_name}."
                        )
                        logger.warning("Output line: %s", self.notice)
                        return True
                    return False
            self._stale_devices = True
            self._close_locked()
            rate = LOCAL_VOICE_RATE if self.pinned else (self.rate or LOCAL_VOICE_RATE)
        try:
            self.ensure(self.rate_for(rate), self.channels_for(1))
        except Exception as error:
            self.notice = f"The speaker output could not be reopened ({error})."
            logger.warning("Output line: %s", self.notice)
            return True
        if moved and self.device_name != default_name:
            self.notice = f"Could not switch to {default_name}; still speaking on {self.device_name}."
        elif moved:
            self.notice = f"Speaking on {self.device_name} now."
        else:
            self.notice = "The speaker output stopped; reopened it."
        logger.info("Output line: %s", self.notice)
        return True


def _refresh_audio_devices() -> None:
    """Re-read PortAudio's device list between streams; the output line is closed first when it is idle."""
    if _output_line.current is not None:
        return
    try:
        import sounddevice as sd
    except Exception:
        return
    _output_line.close()
    _refresh_portaudio_devices(sd)


def _refresh_portaudio_devices(sd: Any) -> None:
    """Re-read the device list, so a new default output is used. Only when no PortAudio input is open: the
    microphone on Windows is captured through WASAPI (soundcard), not PortAudio."""
    if _portaudio_inputs_open:
        return  # re-initialising would close the microphone stream, or end PortAudio under a stream still closing
    try:
        sd._terminate()
        sd._initialize()
    except Exception:
        logger.debug("Could not refresh the audio device list", exc_info=True)


# macOS, microphone on the output's Core Audio device. On a runner (run 43416412651) an input opened straight after
# the output line got PortAudio err -50 and delivered nothing; in round 3 a reopen a few seconds after the line opened
# worked. So the input is opened with retries while the line stays open: each attempt must deliver frames within
# MIC_FRAMES_WITHIN_SECONDS, with these pauses before attempts 2, 3 and 4.
MIC_RETRY_PAUSES = (0.2, 0.5, 1.0)
MIC_FRAMES_WITHIN_SECONDS = 0.5
# An attempt is a working microphone only when frames keep arriving: over MIC_SUSTAIN_SECONDS at least
# MIC_SUSTAIN_SHARE of the blocks the rate promises, and still arriving in its second half. A first burst is not
# enough: on run 43419901063 an input delivered 0.09 s after its open and stalled for good a second later.
MIC_SUSTAIN_SECONDS = 1.0
MIC_SUSTAIN_SHARE = 0.8
# The check can be held up itself: the computer busy, the daemon not scheduled, the interpreter held by another thread.
# The stream's callback is held up with it, so a window the check woke from late counts no frames for a microphone
# that works, and the microphone would be closed and opened again, losing what the person was saying. A window that
# ran more than MIC_CHECK_LATE_SECONDS past its length is measured again, up to MIC_CHECK_REMEASURES times.
MIC_CHECK_LATE_SECONDS = 0.1
MIC_CHECK_REMEASURES = 3


class _MicCheckClock:
    """The clock the microphone check beside the output line reads, sleeps and waits on. Tests replace it with one
    they drive, so a verdict never depends on how far another thread got in real time."""

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def wait(self, event: threading.Event, seconds: float) -> bool:
        return event.wait(seconds)


_mic_clock = _MicCheckClock()
# The output line's latency on macOS while the microphone shares its device: PortAudio's default for an output
# ("high"). Round 4d (run 43422532624): a "low" output stopped a 16 kHz input opened beside it 0.1 to 5 s later (err
# -50, no frames); at the default latency the same input kept delivering.
MAC_SAME_DEVICE_LATENCY = "high"
OUTPUT_RUNNING_WITHIN_SECONDS = 0.5  # how long to wait for the line's first callback before opening the input
# "output_first": the line opens before the microphone at start (variant A). "input_first": today's order at start,
# and the microphone reopened (with retries) only after a later open of the line (variant B).
MAC_SAME_DEVICE_ORDER = "output_first"


def _current_default_output(sd: Any, name: str | None = None) -> tuple[int | None, str, bool]:
    """The system default output as PortAudio can open it: (device index or None, its name, found).

    PortAudio reads its device list and default devices once, when it initialises, and Heliox does not re-read them
    while a PortAudio input is open (re-initialising closes the microphone). On macOS PortAudio's default output is
    then a fixed Core Audio device, the one that was default at the last read, so the line looks the current default
    (read live through soundcard, whose name is the Core Audio name PortAudio shows too) up by name: its index, found.
    Not in the list (plugged in after the last read): None, not found. On Windows and Linux, and when the name cannot
    be read: None and found, so the stream opens on the host's default, which follows the system default by itself
    (MME's Sound Mapper on Windows, ALSA's "default" through PulseAudio or PipeWire on Linux)."""
    if name is None:
        from pilot.system.audio_health import default_speaker_name

        name = default_speaker_name()
    if CURRENT_PLATFORM != Platform.MACOS or not name:
        return None, name, True
    wanted = name.strip().casefold()
    try:
        for position, info in enumerate(sd.query_devices()):
            if int(info.get("max_output_channels", 0) or 0) <= 0:
                continue
            if str(info.get("name", "")).strip().casefold() == wanted:
                return int(info.get("index", position)), name, True
    except Exception:
        logger.debug("Could not read the output device list", exc_info=True)
        return None, name, True
    return None, name, False


def _portaudio_default_output_index(sd: Any) -> int | None:
    """PortAudio's own default output index (as of its last device-list read), or None."""
    try:
        default_out = (list(sd.default.device) + [None, None])[1]
        if default_out is not None and int(default_out) >= 0:
            return int(default_out)
        return int(sd.query_devices(kind="output")["index"])
    except Exception:
        return None


def _portaudio_device_name(sd: Any, index: int | None) -> str:
    try:
        return str(sd.query_devices(index)["name"]) if index is not None else ""
    except Exception:
        return ""


def _line_output_index(sd: Any) -> int | None:
    """Where the output line is, or will open: its own device when open, else the current default by name, else
    PortAudio's default."""
    if _output_line.stream is not None and _output_line.device_index is not None:
        return _output_line.device_index
    index, _name, _found = _current_default_output(sd)
    return index if index is not None else _portaudio_default_output_index(sd)


def _microphone_index(sd: Any, input_device: Any) -> int | None:
    try:
        if input_device is not None:
            return int(input_device)
        default_in = (list(sd.default.device) + [None, None])[0]
        if default_in is not None and int(default_in) >= 0:
            return int(default_in)
        return int(sd.query_devices(kind="input")["index"])
    except Exception:
        return None


def _same_core_audio_device(sd: Any, input_device: Any) -> bool:
    """macOS only: the microphone and the default output are one Core Audio device (a USB headset, an audio
    interface, an aggregate device). Compared by PortAudio device index, which on Core Audio is one index per device
    for its inputs and outputs together; never by name. False on Windows and Linux, and when it cannot be read.

    Why: on a macOS runner (mac-voice round 3, run 43413218552, BlackHole 2ch) opening the output line while the
    microphone's input stream ran on the same device stopped the input (PaMacCore err -10863) for the whole sentence
    and 3.5 s after it, until the watchdog reopened it; an input opened after the output kept running."""
    if CURRENT_PLATFORM != Platform.MACOS:
        return False
    try:
        out_index = _line_output_index(sd)
        in_index = _microphone_index(sd, input_device)
        return out_index is not None and in_index is not None and int(in_index) == int(out_index)
    except Exception:
        return False


_portaudio_inputs_open = 0  # microphone streams opened through PortAudio (the non-Windows path)
_portaudio_inputs_lock = threading.Lock()


def _count_portaudio_inputs(delta: int) -> None:
    """Change the count of open PortAudio inputs; from any thread (attempts are closed in the background)."""
    global _portaudio_inputs_open
    with _portaudio_inputs_lock:
        _portaudio_inputs_open = max(0, _portaudio_inputs_open + delta)


# How long the decision waits for an attempt given up to be aborted and closed before it moves on: PortAudio's close of
# a stalled Core Audio unit can block, and then it finishes in the background (still counted until it has).
MIC_CLOSE_WAIT_SECONDS = 0.3


# The same for a stream that was in use, microphone or speaker. A close normally returns in far less; past this the
# listener or the voice goes on with a new stream and the old one finishes in the background.
STREAM_CLOSE_WAIT_SECONDS = 1.0
# No new stream is opened while this many earlier ones of the same kind are still closing: a driver that never lets go
# is told to the person, and does not collect threads and streams.
STREAMS_CLOSING_MAX = 3
_streams_closing = {"microphone": 0, "speaker": 0}
_close_clock = _MicCheckClock()  # the clock the waits for a close (and for _record_audio's samples) run on


class StreamsNotReleased(RuntimeError):
    """STREAMS_CLOSING_MAX earlier streams of this kind are still closing; the message is for the person."""


def not_released(kind: str) -> str:
    """The sentence for a device whose driver does not let go of Heliox's earlier streams; "" when it does."""
    with _portaudio_inputs_lock:
        closing = _streams_closing[kind]
    if closing < STREAMS_CLOSING_MAX:
        return ""
    return (
        f"The {kind}'s driver is not letting go of it, so Heliox cannot open it again. "
        f"Unplug the {kind} and plug it back in, or restart Heliox."
    )


def _raise_if_not_released(kind: str) -> None:
    message = not_released(kind)
    if message:
        raise StreamsNotReleased(message)


def _close_aside(kind: str, close: Any, limit: float) -> bool:
    """Run ``close`` in a thread of its own and wait for it at most ``limit`` seconds; whether it has returned. Until
    it has, it counts among the streams that keep PortAudio's device list from being read again (which would end
    PortAudio under it) and among those of ``kind`` still closing."""
    _count_portaudio_inputs(+1)
    with _portaudio_inputs_lock:
        _streams_closing[kind] += 1
    closed = threading.Event()

    def run() -> None:
        try:
            close()
        except Exception:
            logger.debug("Closing a %s stream failed", kind, exc_info=True)
        finally:
            with _portaudio_inputs_lock:
                _streams_closing[kind] -= 1
            _count_portaudio_inputs(-1)
            closed.set()

    threading.Thread(target=run, name=f"heliox-{kind}-close", daemon=True).start()
    if _close_clock.wait(closed, limit):
        return True
    logger.info("A %s stream is still closing after %.1f s; it finishes in the background", kind, limit)
    return False


# On Linux abort() cancels PortAudio's own thread, which may be inside Heliox's callback at that moment. So a callback
# whose stream is given up ends the thread itself at its next block (50 ms), and abort() comes after that. A source that
# delivers nothing has no next block: its thread is waiting for the device, and abort() comes after this long.
CALLBACK_END_SECONDS = 0.25


def _given_up(sd: Any) -> None:
    """In the callback of an input that was given up: end its thread on Linux, drop the block elsewhere."""
    if CURRENT_PLATFORM == Platform.LINUX:
        raise sd.CallbackAbort


def _let_callback_end(stream: Any) -> None:
    end = _close_clock.monotonic() + CALLBACK_END_SECONDS
    while getattr(stream, "active", False) is True and _close_clock.monotonic() < end:
        _close_clock.sleep(0.02)


def _discard_stream(stream: Any, kind: str, limit: float | None = None) -> bool:
    """Abort and close a PortAudio stream without waiting for what is still in its buffers. Never stop(): that waits
    for the buffers, and on ALSA for a source that delivers nothing it returned after about 100 s."""

    def close() -> None:
        if kind == "microphone" and CURRENT_PLATFORM == Platform.LINUX:
            _let_callback_end(stream)
        with contextlib.suppress(Exception):
            stream.abort()
        with contextlib.suppress(Exception):
            stream.close()

    return _close_aside(kind, close, STREAM_CLOSE_WAIT_SECONDS if limit is None else limit)


def _close_abandoned_input(stream: Any) -> None:
    """Abort and close a microphone attempt that was given up, off the deciding path."""
    _discard_stream(stream, "microphone", MIC_CLOSE_WAIT_SECONDS)


class _InputAttempt:
    """One microphone open beside the output line, in its own thread: on run 43442841532 a start on a stalled Core
    Audio unit took about 2.6 s before the 0.5 s first-frame test could even begin. The decision reads the attempt
    with a deadline; an attempt given up stops feeding the recorder at once (``live``) and is aborted and closed in
    the background as soon as its open returns."""

    def __init__(self, open_input: Any) -> None:
        self.live = threading.Event()
        self.live.set()
        self.done = threading.Event()
        self.stream: Any = None
        self.error: Exception | None = None
        self._lock = threading.Lock()
        self._abandoned = False
        threading.Thread(target=self._run, args=(open_input,), name="heliox-microphone-attempt", daemon=True).start()

    def _run(self, open_input: Any) -> None:
        stream = None
        try:
            stream = open_input(self.live)
        except Exception as error:  # reported to the deciding thread
            self.error = error
        with self._lock:
            self.stream = stream
            abandoned = self._abandoned
            self.done.set()
        if abandoned and stream is not None:
            _close_abandoned_input(stream)

    def abandon(self) -> None:
        self.live.clear()
        with self._lock:
            self._abandoned = True
            stream = self.stream if self.done.is_set() else None
        if stream is not None:
            _close_abandoned_input(stream)


_output_line = _OutputLine()
LOCAL_VOICE_RATE = 24000  # Kokoro's output; another rate reopens the line


def measure_output_latency(rate: int = LOCAL_VOICE_RATE) -> tuple[float, str]:
    """Open the output line as a reply would, playing silence, and close it: (its reported output latency in seconds,
    "wasapi" or "default"). For the Conversation Bench, whose own playback is silent and opens no device."""
    line = _OutputLine()
    try:
        line.ensure(rate, 1)
        return line.output_latency(), line.interface or "default"
    finally:
        line.close()


def output_interface_chosen() -> None:
    """Settings changed voice.output_interface: WASAPI is tried again where it had failed. The line moves to the chosen
    interface before the next sentence (_windows_line_stands_locked), never under one that is playing."""
    _output_line.forget_wasapi_failures()


def warm_output_line(rate: int = LOCAL_VOICE_RATE) -> None:
    """Open the output line in the background, so Heliox's next words do not wait for the device. Never blocks."""

    def open_line() -> None:
        try:
            _output_line.ensure(_output_line.rate_for(rate), _output_line.channels_for(1))
        except Exception:
            logger.debug("Could not open the output line ahead of speech", exc_info=True)

    threading.Thread(target=open_line, name="heliox-output-line", daemon=True).start()


def _trace_line_open(
    stream: Any, opening: float, latency: Any, rate: int, device: Any, interface: str = "default"
) -> None:
    from pilot.system import speech_trace

    if speech_trace.sink is None:
        return
    try:
        seconds = float(stream.latency)
    except (AttributeError, TypeError, ValueError):
        seconds = None
    speech_trace.emit(
        "output line open",
        started=opening,
        opened=time.monotonic(),
        latency_setting=str(latency),
        latency_s=seconds,
        rate=rate,
        device=str(device if device is not None else ""),
        interface=interface,
    )


def _until_heard(stream: Any, dac_delay: float | None) -> float:
    """The seconds from a piece's first block to its sound at the speaker: PortAudio's own time for that block, or the
    stream's reported output latency where it gives none. A WASAPI stream always takes the reported latency: its first
    block is asked for before the device runs, with a time of 0."""
    if getattr(_output_line, "interface", "") != "wasapi" and dac_delay is not None and dac_delay > 0:
        return dac_delay
    return reported_output_latency(stream)


def _heard_at(playback: Any) -> float | None:
    """When a playback's first sample is expected at the speaker (monotonic), or None before its first block."""
    if playback.first_block_at is None:
        return None
    return playback.first_block_at + _until_heard(playback.stream, playback.first_dac_delay)


class _WasapiWatch:
    """Looks at the line's WASAPI stream while a piece plays on it (OUTPUT_WATCH_STEP_SECONDS)."""

    def __init__(self) -> None:
        self.stream = _output_line.stream
        self.blocks = -1
        self.looks = 0
        self.changed_at = time.monotonic()

    def failure(self) -> str:
        """Why the stream has failed, or "" while it plays."""
        line = _output_line
        if line.interface != "wasapi" or line.stream is not self.stream or self.stream is None:
            return ""
        if getattr(self.stream, "active", True) is False:
            return "the device stopped"
        if line.blocks != self.blocks:
            self.blocks, self.looks, self.changed_at = line.blocks, 0, time.monotonic()
            return ""
        self.looks += 1
        limit = OUTPUT_STALL_LOOKS if line.running.is_set() else OUTPUT_START_LOOKS
        # Both: enough looks, and the time they stand for (a streamed piece looks more often than the step).
        if self.looks >= limit and time.monotonic() - self.changed_at >= (limit - 1) * OUTPUT_WATCH_STEP_SECONDS:
            return "the device stopped asking for audio"
        return ""


def _go_on_through_classic(playback: Any, reason: str) -> None:
    """The WASAPI stream failed under ``playback``: go on through MME from the first sample not yet heard. Nothing was
    heard yet: from the start of the sentence. The blocks the device held when it failed are played again."""
    held = reported_output_latency(playback.stream)
    _output_line.leave_wasapi(reason)
    if playback.fade_left is not None:
        return  # cut off meanwhile: nothing is left to say
    playback.rewind(held)
    playback.stream = _output_line.ensure(playback.sample_rate, playback.channels)
    if playback.fade_left is None:  # the person may have cut it off while the device was opening
        _output_line.attach(playback)


def _wait_until_played(playback: Any, seconds: float) -> bool:
    """Wait for the end of ``playback``, at most ``seconds``; False when the line stopped playing it. A WASAPI stream
    that fails meanwhile is left for MME."""
    if getattr(_output_line, "interface", "") == "wasapi":
        watch = _WasapiWatch()
        # A line that has just opened may take longer to start than a short sentence lasts: the watch decides that.
        until = time.monotonic() + seconds + OUTPUT_START_LOOKS * OUTPUT_WATCH_STEP_SECONDS
        while not playback.finished.wait(OUTPUT_WATCH_STEP_SECONDS):
            failure = watch.failure()
            if failure:
                _go_on_through_classic(playback, failure)
                return playback.finished.wait(seconds)
            if time.monotonic() > until:
                return False
        return True
    return playback.finished.wait(seconds)


class _Playback:
    """Plays one buffer on the shared output line, so a cut-off can fade out at once instead of draining.

    The callback ramps the voice down over FADE_SECONDS; after that the line plays silence, and only what the
    device had already buffered (the line's reported output latency, logged once as "Output line opened at latency") is
    still heard.
    """

    def __init__(self, audio: Any, sample_rate: int) -> None:
        import numpy as np

        self.audio = np.asarray(audio, dtype=np.float32)
        if self.audio.ndim == 1:
            self.audio = self.audio[:, None]
        self.sample_rate = sample_rate
        self.position = 0
        self.fade_left: int | None = None
        self.fade_seconds = FADE_SECONDS  # how long a cut fades (HUM_CUT_FADE_SECONDS for a hum)
        self.finished = threading.Event()
        self.faded = threading.Event()
        self.stream: Any = None
        # For the trace (speech_trace "first sample"): when the first block went to the device, and PortAudio's own
        # estimate of how long it takes from there to the speaker.
        self.first_block_at: float | None = None
        self.first_dac_delay: float | None = None
        # Told when this piece is on the line, with the seconds until its first sample is heard (speech_notices).
        self.on_handed: Any = None
        self.first_block = threading.Event()

    def callback(self, outdata: Any, frames: int, time_info: Any, _status: Any) -> None:
        if self.first_block_at is None:
            self.first_block_at = time.monotonic()
            try:
                self.first_dac_delay = float(time_info.outputBufferDacTime) - float(time_info.currentTime)
            except (AttributeError, TypeError, ValueError):
                self.first_dac_delay = None
            self.first_block.set()
        chunk = self.audio[self.position : self.position + frames]
        self.position += len(chunk)
        outdata[: len(chunk)] = chunk
        outdata[len(chunk) :] = 0
        if self.fade_left is not None:
            outdata[:] = fade_block(outdata, self.fade_left, max(1, int(self.sample_rate * self.fade_seconds)))
            self.fade_left = max(0, self.fade_left - frames)
            if self.fade_left == 0:
                self.faded.set()
        if self.position >= len(self.audio) and not self.finished.is_set():
            self.finished.set()

    def fit_to_line(self) -> None:
        """On a pinned line, bring the sentence to the line's rate and channels (once, before it plays), so the line
        is not reopened under the microphone. Elsewhere nothing changes and the line reopens for the format."""
        rate = _output_line.rate_for(self.sample_rate)
        channels = _output_line.channels_for(self.audio.shape[1])
        audio = self.audio
        if channels != audio.shape[1]:
            audio = audio.mean(axis=1, keepdims=True) if channels == 1 else audio[:, :1].repeat(channels, axis=1)
        if rate != self.sample_rate:
            logger.debug("Sentence at %d Hz resampled to the output line's %d Hz", self.sample_rate, rate)
            audio = resample_for_line(audio, self.sample_rate, rate)
        self.audio, self.sample_rate = audio, rate

    def play(self) -> None:
        from pilot.system import speech_trace

        handed = time.monotonic()
        speech_trace.emit(
            "playback start", at=handed, rate=self.sample_rate, seconds=len(self.audio) / max(1, self.sample_rate)
        )
        try:
            self._play()
        finally:
            speech_trace.emit(
                "first sample",
                handed=handed,
                first_block_at=self.first_block_at,
                dac_delay_s=self.first_dac_delay,
                fitted=self.fitted_at,
                attached=self.attached_at,
                heard_at=_heard_at(self),
            )

    @property
    def channels(self) -> int:
        return int(self.audio.shape[1])

    @property
    def output_latency(self) -> float | None:
        """The seconds between a sample leaving this piece and its sound (None before the line is open)."""
        return None if self.stream is None else reported_output_latency(self.stream)

    def rewind(self, seconds: float) -> None:
        """Go back ``seconds``: what the device was given and never played (_go_on_through_classic)."""
        self.position = max(0, self.position - round(seconds * self.sample_rate))

    fitted_at: float | None = None
    attached_at: float | None = None

    def _play(self) -> None:
        self.fit_to_line()
        self.fitted_at = time.monotonic()
        self.stream = _output_line.ensure(self.sample_rate, self.audio.shape[1])
        _output_line.attach(self)
        self.attached_at = time.monotonic()
        if self.on_handed is not None:
            self._report_handed()
        # The device can disappear mid-sentence (headphones unplugged): its callbacks stop, and without a limit
        # Heliox would wait for the end of a sentence that never plays.
        if not _wait_until_played(self, len(self.audio) / max(1, self.sample_rate) + 2.0):
            _output_line.device_lost("no audio played for longer than the sentence")
            return
        if self.fade_left is not None:
            return  # cut off: the line's callback finishes the fade and then plays silence
        # Let the last block reach the speaker before the next sentence takes the line.
        time.sleep(reported_output_latency(self.stream))
        _output_line.detach(self)

    def _report_handed(self) -> None:
        """Tell on_handed how long until this piece's first sample is heard. On a running line that is the line's
        output latency (the next block holds the piece). On a line that has just opened the device may take a second
        to start, so the answer waits for the first block, on a thread of its own: playback never waits for it."""
        hook = self.on_handed

        def call(lead: float | None) -> None:
            try:
                hook(lead)
            except Exception:
                logger.debug("The piece notice failed", exc_info=True)

        if _output_line.running.is_set():
            call(reported_output_latency(self.stream))
            return

        def after_first_block() -> None:
            if self.first_block.wait(len(self.audio) / max(1, self.sample_rate) + 2.0):
                call(_until_heard(self.stream, self.first_dac_delay))

        threading.Thread(target=after_first_block, name="heliox-piece-notice", daemon=True).start()

    def cut(self) -> None:
        """Fade out over the next block; the line plays silence after it. Returns at once: nothing here waits on
        the audio device, so a slow machine cannot turn the fade into a click."""
        self.fade_left = max(1, int(self.sample_rate * self.fade_seconds))
        self.finished.set()
        _note_cut(self.fade_seconds)


def _note_cut(fade_seconds: float) -> None:
    note = getattr(_output_line, "note_cut", None)
    if note is not None:
        note(fade_seconds)


def resample_for_line(audio: Any, rate: int, line_rate: int) -> Any:
    """``audio`` (frames x channels, float32) at ``line_rate``: a polyphase filter over the whole sentence at once,
    with the ends extended along their own slope (padtype "line") so the first and last samples do not dip to zero
    and click."""
    import math

    import numpy as np
    from scipy.signal import resample_poly

    audio = np.asarray(audio, dtype=np.float32)
    if rate == line_rate or len(audio) == 0:
        return audio
    common = math.gcd(int(rate), int(line_rate))
    out = resample_poly(audio, int(line_rate) // common, int(rate) // common, axis=0, padtype="line")
    return np.clip(out, -1.0, 1.0).astype(np.float32)


def fade_block(block: Any, fade_left: int, fade_total: int) -> Any:
    """``block`` with the remaining ``fade_left`` samples of a linear fade-out applied, silence after it."""
    import numpy as np

    out = np.array(block, dtype=np.float32, copy=True)
    frames = len(out)
    if fade_total <= 0 or fade_left <= 0:
        out[:] = 0
        return out
    start = fade_left / fade_total
    ramp = np.clip(start - np.arange(frames, dtype=np.float32) / fade_total, 0.0, 1.0)
    return out * ramp[:, None] if out.ndim == 2 else out * ramp


def _read_audio_file(path: Path) -> tuple[Any, int]:
    """A WAV as float32 samples and its rate (soundfile, an optional audio package, is imported only here)."""
    import soundfile

    audio, sample_rate = soundfile.read(path, dtype="float32")
    return audio, int(sample_rate)


async def play_on_output_line(audio: Any, sample_rate: int) -> None:
    """Play audio through the shared output line: the one way the daemon puts sound out in its own process, so the
    line's rules hold for it (kept open, faded on a cut, and on a Mac with the microphone on the same device, the
    microphone reopened after any new open). Cancelling cuts it at once."""
    from pilot.system import speech_notices

    with speech_notices.reply():
        playback = _Playback(audio, sample_rate)
        face = speech_notices.face_on()
        mouth = await asyncio.to_thread(speech_notices.mouth_for, None, audio, sample_rate) if face else None
        # The seconds as played, from the samples given: fitting them to the line's rate later keeps the length.
        playback.on_handed = speech_notices.handed(mouth, len(audio) / max(1, sample_rate))
        try:
            await asyncio.to_thread(playback.play)
        except asyncio.CancelledError:
            speech_notices.cut_now()  # the window stops the mouth as the fade starts
            await asyncio.to_thread(playback.cut)
            raise


def _read_piece(path: Path) -> tuple[Any, int, Any]:
    """A piece's samples, rate and, while a face is shown, its mouth data (speech_notices.mouth_for)."""
    from pilot.system import speech_notices

    audio, sample_rate = _read_audio_file(path)
    return audio, sample_rate, speech_notices.mouth_for(path, audio, sample_rate)


async def _play_local_tts_file(piece: Any) -> None:
    """Play one piece of the local voice (a local_tts_worker.Piece, or a WAV's Path) without importing the model
    runtime. Samples made for this reply are played as they are, and the face's mouth data is made after they are on
    the output line; a WAV (a piece from the store) is read first. Cancelling it (barge-in) cuts it at once."""
    from pilot.system import speech_notices, speech_trace
    from pilot.system.local_tts_worker import StreamedPiece

    if isinstance(piece, StreamedPiece):
        await _play_stream(piece)
        return
    asked = time.monotonic()
    audio = getattr(piece, "audio", None)
    in_memory = audio is not None
    mouth: Any = None
    if in_memory:
        sample_rate = int(piece.rate)
        if speech_notices.face_on():
            timing = piece.timing

            def make_mouth() -> Any:
                return speech_notices.mouth_for(None, audio, sample_rate, timing)

            mouth = make_mouth  # made once the samples are on the line (speech_notices.handed)
    else:
        path = piece if isinstance(piece, Path) else piece.path
        audio, sample_rate, mouth = await asyncio.to_thread(_read_piece, path)
    speech_trace.emit("piece read", asked=asked, done=time.monotonic(), in_memory=in_memory)
    with speech_notices.reply():
        playback = _Playback(audio, sample_rate)
        from pilot.system.local_tts_worker import keeps_short_tail

        if keeps_short_tail(str(getattr(piece, "text", "") or "")):
            playback.fade_seconds = HUM_CUT_FADE_SECONDS  # a hum the answer cuts fades out, never chops
        playback.on_handed = speech_notices.handed(mouth, len(playback.audio) / max(1, sample_rate))
        from pilot.system.local_tts_worker import speech_progress

        progress = speech_progress.get()
        if progress is not None:
            progress.playing = playback  # its position says how much of this piece was heard if it is cut
        try:
            await asyncio.to_thread(playback.play)
        except asyncio.CancelledError:
            speech_notices.cut_now()  # the window stops the mouth as the fade starts
            await asyncio.to_thread(playback.cut)
            raise


# A streamed piece is announced to the window in parts of about this length (the first part as soon as the first
# chunk is on the line): each is a voice_piece of its own, with its length, loudness and the time until it is heard.
STREAM_PART_SECONDS = 0.4
STREAM_TAKE_SECONDS = 0.05  # how long the player waits for the next chunk before looking at the line again


class _StreamedPlayback:
    """Plays a streamed piece (local_tts_worker.StreamedPiece) on the shared output line, starting on its first chunk
    and appending each later one as it arrives. Cut as _Playback is (a fade over the next block, then silence). When
    the next chunk is late the line plays silence and the dry spell is counted (``underruns``)."""

    def __init__(self, piece: Any) -> None:
        self.piece = piece
        self.sample_rate = 0
        self.channels = 1
        self.received = 0  # samples (at the line's rate) handed to the line so far
        self.position = 0
        self.complete = False  # every sample of the piece is on the line
        self.fade_left: int | None = None
        self.finished = threading.Event()
        self.faded = threading.Event()
        self.first_block = threading.Event()
        self.first_block_at: float | None = None
        self.first_dac_delay: float | None = None
        self.underruns = 0
        self.stream: Any = None
        self._chunks: list[Any] = []  # every chunk of the piece, kept so that a failed line can go back (rewind)
        self._next = 0  # the chunk being played, and how far into it
        self._offset = 0
        self._lock = threading.Lock()
        self._dry = False

    def callback(self, outdata: Any, frames: int, time_info: Any, _status: Any) -> None:
        if self.first_block_at is None:
            self.first_block_at = time.monotonic()
            try:
                self.first_dac_delay = float(time_info.outputBufferDacTime) - float(time_info.currentTime)
            except (AttributeError, TypeError, ValueError):
                self.first_dac_delay = None
            self.first_block.set()
        written = 0
        with self._lock:
            while written < frames and self._next < len(self._chunks):
                head = self._chunks[self._next]
                take = min(frames - written, len(head) - self._offset)
                outdata[written : written + take] = head[self._offset : self._offset + take]
                written += take
                self._offset += take
                if self._offset >= len(head):
                    self._next += 1
                    self._offset = 0
            complete = self.complete
        outdata[written:] = 0
        self.position += written
        if written < frames and not complete and self.fade_left is None:
            if not self._dry:
                self.underruns += 1  # the next chunk is late: silence until it comes
            self._dry = True
        elif written:
            self._dry = False
        if self.fade_left is not None:
            outdata[:] = fade_block(outdata, self.fade_left, int(self.sample_rate * FADE_SECONDS))
            self.fade_left = max(0, self.fade_left - frames)
            if self.fade_left == 0:
                self.faded.set()
        if complete and self.position >= self.received and not self.finished.is_set():
            self.finished.set()

    def _fit(self, chunk: Any) -> Any:
        """A chunk at the line's rate and channels (frames x channels)."""
        import numpy as np

        audio = np.asarray(chunk, dtype=np.float32).reshape(-1, 1)
        if self.sample_rate != self.piece.rate:
            # Only on a pinned line at another rate (macOS, the microphone on its device): each chunk on its own,
            # which can leave a faint seam between chunks; a line at the voice's own rate (24 kHz) never does this.
            audio = resample_for_line(audio, self.piece.rate, self.sample_rate)
        if self.channels != 1:
            audio = audio.repeat(self.channels, axis=1)
        return audio

    def _append(self, fitted: Any) -> None:
        with self._lock:
            self._chunks.append(fitted)
            self.received += len(fitted)

    @property
    def output_latency(self) -> float | None:
        """As _Playback.output_latency."""
        return None if self.stream is None else reported_output_latency(self.stream)

    def rewind(self, seconds: float) -> None:
        """As _Playback.rewind."""
        with self._lock:
            self.position = max(0, self.position - round(seconds * self.sample_rate))
            self._next, self._offset = 0, self.position
            while self._next < len(self._chunks) and self._offset >= len(self._chunks[self._next]):
                self._offset -= len(self._chunks[self._next])
                self._next += 1

    def play(self) -> None:
        from pilot.system import speech_trace

        handed = time.monotonic()
        speech_trace.emit("playback start", at=handed, rate=self.piece.rate, seconds=None, streamed=True)
        try:
            self._play()
        finally:
            speech_trace.emit(
                "first sample", handed=handed, first_block_at=self.first_block_at, dac_delay_s=self.first_dac_delay,
                fitted=None, attached=self.attached_at, streamed=True, heard_at=_heard_at(self),
            )  # fmt: skip
            speech_trace.emit(
                "stream played", at=time.monotonic(), underruns=self.underruns, samples=self.received,
                position=self.position, cut=self.fade_left is not None,
            )  # fmt: skip

    attached_at: float | None = None

    def _play(self) -> None:
        self.sample_rate = _output_line.rate_for(self.piece.rate)
        self.channels = _output_line.channels_for(1)
        chunks, ended = self.piece.take(0, 0.0)
        if not chunks:
            # The manager hands a stream over once its first chunk is in, or once it has ended: so it ended with no
            # sound at all (a text with nothing to say). The line is not touched.
            self.finished.set()
            return
        part: list[Any] = []
        part_start = 0
        for chunk in chunks:
            fitted = self._fit(chunk)
            self._append(fitted)
            part.append(fitted)
        taken = len(chunks)
        self.stream = _output_line.ensure(self.sample_rate, self.channels)
        _output_line.attach(self)
        self.attached_at = time.monotonic()
        first = True
        stalled_since: float | None = None
        last_position = -1
        watch = _WasapiWatch() if getattr(_output_line, "interface", "") == "wasapi" else None
        while True:
            if self.fade_left is not None:
                return  # cut: the line's callback finishes the fade and then plays silence
            if part and (first or ended or sum(len(p) for p in part) >= STREAM_PART_SECONDS * self.sample_rate):
                self._announce(part, part_start, first)
                part_start += sum(len(p) for p in part)
                part = []
                first = False
            if ended:
                with self._lock:
                    self.complete = True
                break
            chunks, ended = self.piece.take(taken, STREAM_TAKE_SECONDS)
            for chunk in chunks:
                fitted = self._fit(chunk)
                self._append(fitted)
                part.append(fitted)
            taken += len(chunks)
            failure = watch.failure() if watch is not None else ""
            if failure:
                _go_on_through_classic(self, failure)
                watch, stalled_since = None, None
                continue
            # The device can disappear mid-sentence: its callbacks stop while audio waits to be played.
            if self.position != last_position or self.position >= self.received:
                last_position, stalled_since = self.position, None
            elif stalled_since is None:
                stalled_since = time.monotonic()
            elif time.monotonic() - stalled_since > 2.0:
                _output_line.device_lost("no audio played for two seconds of a streamed sentence")
                return
        left = max(0, self.received - self.position) / max(1, self.sample_rate)
        if self.received and not _wait_until_played(self, left + 2.0):
            _output_line.device_lost("no audio played for longer than the sentence")
            return
        if self.fade_left is not None:
            return
        time.sleep(reported_output_latency(self.stream))
        _output_line.detach(self)

    def _announce(self, part: list[Any], start: int, first: bool) -> None:
        """Tell the window about one part of the piece: its length, its loudness (a face is shown) and how long until
        its first sample is heard (the audio still ahead of it on the line, plus the line's own latency)."""
        import numpy as np

        from pilot.system import speech_notices

        samples = np.concatenate(part)[:, 0] if len(part) > 1 else part[0][:, 0]
        rate = self.sample_rate
        mouth = None
        if speech_notices.face_on():

            def make_mouth() -> Any:
                return speech_notices.mouth_for(None, samples, rate)

            mouth = make_mouth
        hook = speech_notices.handed(mouth, len(samples) / max(1, rate))
        if hook is None:
            return

        def call(lead: float | None) -> None:
            try:
                hook(lead)
            except Exception:
                logger.debug("The piece notice failed", exc_info=True)

        if first and not _output_line.running.is_set():
            # A line that has just opened: the first block says when the sound starts (as _Playback does).
            def after_first_block() -> None:
                if self.first_block.wait(len(samples) / max(1, rate) + 2.0):
                    call(_until_heard(self.stream, self.first_dac_delay))

            threading.Thread(target=after_first_block, name="heliox-piece-notice", daemon=True).start()
            return
        ahead = max(0, start - self.position) / max(1, rate)
        call(reported_output_latency(self.stream) + ahead)

    def cut(self) -> None:
        self.fade_left = int(max(1, self.sample_rate) * FADE_SECONDS)
        self.finished.set()
        _note_cut(FADE_SECONDS)


async def _play_stream(piece: Any) -> None:
    """Play a streamed piece from its first chunk (see _StreamedPlayback). Cancelling it (barge-in) fades it out at
    once and has the worker stop making it."""
    from pilot.system import speech_notices
    from pilot.system.local_tts_worker import speech_progress

    with speech_notices.reply():
        playback = _StreamedPlayback(piece)
        progress = speech_progress.get()
        if progress is not None:
            progress.playing = playback  # its position says how much of this piece was heard if it is cut
        try:
            await asyncio.to_thread(playback.play)
        except asyncio.CancelledError:
            speech_notices.cut_now()  # the window stops the mouth as the fade starts
            piece.stop()
            await asyncio.to_thread(playback.cut)
            raise


async def _shutdown_local_tts_worker() -> None:
    from pilot.system.local_tts_worker import manager, shutdown_standby

    await shutdown_standby()
    await manager().shutdown()


async def _run_local_tts_worker(
    engine: str,
    text: str,
    voice: str,
    output_file: str | None,
    *,
    wait_for_load: bool = False,
) -> None:
    """Speak (or write) with a heavy local voice, outside the long-lived daemon process."""
    from pilot.system.local_tts_worker import manager

    await manager().speak(engine, text, voice, output_file, play=_play_local_tts_file, wait_for_load=wait_for_load)


async def _run_local_voice(engine: str, text: str, voice: str, output_file: str | None) -> None:
    """Speak with a local voice. A voice that makes no sound for a sentence (LocalTTSNoAudio) is put aside by name,
    said once in the window, and the sentence is said with the last voice of this engine that made sound; only when
    there is none does the caller fall back to the system voice. The engine is never marked failed for it."""
    from pilot.system.local_tts_worker import LocalTTSNoAudio, manager

    try:
        await _run_local_tts_worker(engine, text, voice, output_file)
    except LocalTTSNoAudio as error:
        from pilot.system.local_tts_worker import LocalTTSVoiceMissing, voice_download_bytes

        worker = manager()
        if isinstance(error, LocalTTSVoiceMissing):
            await worker.put_voice_aside(engine, voice, "missing", voice_download_bytes(engine, voice))
        else:
            await worker.put_voice_aside(engine, voice, "no sound")
        instead = worker.fallback_voice(engine, voice)
        if not instead:
            raise
        await _run_local_tts_worker(engine, getattr(error, "unspoken", "") or text, instead, output_file)


# ── Text-to-Speech ───────────────────────────────────────────────────


async def _supersede_current_speech() -> None:
    """Cancels whatever speak() call is currently in flight, if any, and
    waits for it to actually stop (including killing its OS TTS subprocess)
    before returning."""
    global _current_speech_task
    task = _current_speech_task
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.debug("Superseded speak() task raised on cancellation", exc_info=True)
    _current_speech_task = None


async def stop_speaking() -> str:
    """Stop any daemon-side speech that is currently playing."""
    await _supersede_current_speech()
    return "Speech stopped"


async def speak(
    text: str,
    voice: str | None = None,
    rate: int = 170,
    volume: float = 1.0,
    output_file: str | None = None,
) -> str:
    """Speak text aloud using system TTS.

    Supersedes any speak() call still in progress -- the new text always
    wins immediately rather than overlapping with or queuing behind the
    old one, the same "cancel-and-replace" semantics tts.ts's speakText()
    already gives the frontend via speechSynthesis.cancel().
    """
    global _current_speech_task

    await _supersede_current_speech()

    task = asyncio.ensure_future(_speak_noticed(text, voice, rate, volume, output_file))
    _current_speech_task = task
    try:
        return await task
    finally:
        if _current_speech_task is task:
            _current_speech_task = None


async def _speak_noticed(
    text: str,
    voice: str | None,
    rate: int,
    volume: float,
    output_file: str | None,
) -> str:
    """_speak_impl as one reply for the window (speech_notices): a notice per piece played, one when it ends, one
    when it is cut off."""
    from pilot.system import speech_notices

    with speech_notices.reply():
        return await _speak_impl(text, voice, rate, volume, output_file)


# The settings the daemon holds (PilotServer.config, changed in place by Settings): what every reply speaks with. None
# outside the daemon (a script, a test), where the file is read as before. Reading the file for each reply cost about
# 2.5 ms, and a file that said another engine than the running daemon moved the voice worker between engines on every
# reply (a measurement on 24 November: Pocket in the daemon, Kokoro in the file).
_daemon_config: Any = None


def use_daemon_config(config: Any) -> None:
    """Speak with ``config`` (the daemon's own settings object) from now on, never the file."""
    global _daemon_config
    _daemon_config = config


def _speech_config() -> Any:
    return _daemon_config if _daemon_config is not None else PilotConfig.load()


async def _speak_impl(
    text: str,
    voice: str | None = None,
    rate: int = 170,
    volume: float = 1.0,
    output_file: str | None = None,
) -> str:
    """The actual OS-dispatch work for a single speak() call -- split out
    from speak() so it can be tracked as its own cancellable task (see
    _current_speech_task/_supersede_current_speech above) while keeping
    speak()'s own cancellation-propagates-to-proc.kill() behavior intact:
    cancelling a task that's awaiting another task cancels that inner task
    too, so nothing about the existing barge-in kill path changes."""
    from pilot.system import speech_trace

    entered = time.monotonic()
    spoken_text = _prepare_spoken_text(text)
    try:
        from pilot.cognitive.cognitive_engine import CognitiveEngine

        engine = CognitiveEngine.get_instance()
        if engine.is_loaded:
            cog_load = (await engine.predict_cognitive_state()).cognitive_load
            if cog_load > 0.6:
                reduction = int((cog_load - 0.5) * 80)
                rate = max(100, rate - reduction)
                logger.info(f"Modulating voice rate to {rate} due to cognitive load {cog_load:.2f}")
    except Exception as e:
        logger.debug(f"Failed to modulate TTS rate by cognitive load: {e}")

    checked = time.monotonic()
    config = _speech_config()
    speech_trace.emit(
        "speak started", entered=entered, rate_checked=checked, config_read=time.monotonic(), words=len(text.split())
    )
    from pilot.system.local_tts_worker import LocalVoiceNotReady, voice_for_reply

    # While a newly chosen voice loads, the one the person was hearing speaks; the switch comes between two replies.
    tts_engine, tts_voice = voice_for_reply(str(config.voice.tts_engine), str(config.voice.tts_voice))
    loading = ""  # the local voice that was still loading when this reply was ready ("" when none)
    loading_branch = ""  # why the system voice speaks while the local one is not used (LocalVoiceNotReady.branch)
    local_unavailable = ""  # why the local voice did not speak it, when it did not
    if tts_engine == "kokoro_tts":
        try:
            await _run_local_voice("kokoro_tts", spoken_text, tts_voice, output_file)
            if output_file:
                return f"Speech saved to {output_file}"
            return f"Spoken: {text[:80]}..."
        except asyncio.CancelledError:
            raise
        except Exception as e:
            spoken_text = getattr(e, "unspoken", "") or spoken_text  # stopped partway: only what was not said yet
            if isinstance(e, LocalVoiceNotReady):
                loading = "kokoro_tts"  # the system voice speaks this reply while Heliox's own voice loads
                loading_branch = e.branch
            elif not getattr(e, "already_logged", False):
                logger.warning("Kokoro TTS failed (%s), falling back to OS-native TTS", e, exc_info=True)
            local_unavailable = str(e) or type(e).__name__

    if tts_engine == "pocket_tts":
        try:
            # Pocket TTS has no SAPI-style integer rate/volume knob to carry
            # the cognitive-load rate modulation above onto -- out of scope
            # for this pass, see docs/SECURITY_DESIGN.md.
            await _run_local_voice("pocket_tts", spoken_text, tts_voice, output_file)
            if output_file:
                return f"Speech saved to {output_file}"
            return f"Spoken: {text[:80]}..."
        except asyncio.CancelledError:
            # Barge-in -- propagate exactly like the OS-native paths do,
            # do not fall back to them mid-interruption.
            raise
        except Exception as e:
            spoken_text = getattr(e, "unspoken", "") or spoken_text  # stopped partway: only what was not said yet
            if isinstance(e, LocalVoiceNotReady):
                loading = "pocket_tts"  # the system voice speaks this reply while Heliox's own voice loads
                loading_branch = e.branch
            elif not getattr(e, "already_logged", False):
                logger.warning("Pocket TTS failed (%s), falling back to OS-native TTS", e, exc_info=True)
            local_unavailable = str(e) or type(e).__name__
            # falls through to the platform dispatch below

    # The system voice the person chose for their language (voice_by_language), unless the caller named one.
    system_voice = voice or str(getattr(config.voice, "system_voice", "") or "") or None
    from pilot.system.local_tts_worker import record_reply_voice

    if loading:
        if loading_branch == "system_same_reply":
            record_reply_voice("system", loading_branch, "the reply began in the system voice")
        else:
            record_reply_voice("system", "system_still_loading", "Heliox's own voice was still loading")
    elif local_unavailable:
        record_reply_voice("system", "system_local_unavailable", local_unavailable[:200])
    else:
        record_reply_voice("system", "system_chosen", "the system voice is the chosen voice")
    if not output_file:
        from pilot.system import speech_notices

        speech_notices.unvoiced_piece()  # it plays by itself: no samples here to move a mouth by
    if CURRENT_PLATFORM == Platform.WINDOWS:
        result = await _tts_windows(spoken_text, system_voice, rate, volume, output_file)
    elif CURRENT_PLATFORM == Platform.MACOS:
        result = await _tts_macos(spoken_text, system_voice, rate, output_file)
    else:
        result = await _tts_linux(spoken_text, system_voice, rate, output_file)
    if not output_file:
        from pilot.system.local_tts_worker import manager

        manager().note_spoken()  # the system voice has finished: a reply's next sentence keeps it (REPLY_GAP_SECONDS)
    if loading and unheard_reason(result):
        # No system voice on this computer (or it failed): the reply waits for Heliox's own voice rather than being
        # lost. The bar says "Getting my voice ready…" meanwhile.
        logger.info("No system voice to speak while the local voice loads; the reply waits for it")
        await _run_local_tts_worker(loading, spoken_text, tts_voice, output_file, wait_for_load=True)
        return f"Speech saved to {output_file}" if output_file else f"Spoken: {text[:80]}..."
    return result


class SpeechUnheard(RuntimeError):
    """The speech produced no sound: no voice on this system, or the one there failed. ``str()`` is one plain sentence
    for the person about what to check."""


def unheard_reason(result: Any) -> str:
    """The plain sentence for a speak() result that means nothing was heard, or "" when it was spoken."""
    text = str(result or "")
    if not (text.startswith(("TTS failed", "TTS save failed", "TTS unavailable"))):
        return ""
    if CURRENT_PLATFORM == Platform.MACOS:
        where = "the output device, and the voice in System Settings, Accessibility, Spoken Content"
    elif CURRENT_PLATFORM == Platform.WINDOWS:
        where = "the output device, and the speech voices in Settings, Time & language, Speech"
    else:
        where = "the output device, and that espeak-ng is installed (or a local voice in Settings, Voice)"
    return f"Heliox's voice did not work, so its replies are shown here as text. Check {where}."


def _raise_if_unheard(result: Any) -> None:
    reason = unheard_reason(result)
    if reason:
        raise SpeechUnheard(reason)


async def speak_interruptible(
    text: str,
    recorder: _ContinuousRecorder | None = None,
    **speak_kwargs: Any,
) -> bool:
    """Speaks `text` aloud via speak(), but stops immediately if the user
    starts talking mid-playback instead of finishing the sentence over
    them — the barge-in half of "listen while speaking." Detection reuses
    `recorder`'s continuous VAD stream (see pilot.system.vad), so no
    separate audio capture is needed just to watch for an interruption.

    Returns True if playback was interrupted, False if it completed
    normally. If `recorder` is None or its input stream isn't active
    (sounddevice missing, or barge-in disabled by the caller), this is
    equivalent to plain speak() — always returns False.
    """
    if recorder is None or not recorder.is_active:
        _raise_if_unheard(await speak(text, **speak_kwargs))
        return False

    speak_task = asyncio.create_task(speak(text, **speak_kwargs))
    watch_task = asyncio.create_task(recorder.wait_for_speech_start(timeout=None))
    try:
        done, _pending = await asyncio.wait({speak_task, watch_task}, return_when=asyncio.FIRST_COMPLETED)
        if watch_task in done:
            return True
        if not speak_task.cancelled() and speak_task.exception() is None:
            # A voice that failed returns at once: nothing was heard, so this is not "spoken".
            _raise_if_unheard(speak_task.result())
        return False
    finally:
        # Whatever ended this (the line finished, the person talked over it, or a more urgent line replaced
        # it), neither the voice nor the watcher may outlive it: a stray watcher would treat the person's next
        # sentence as an interruption.
        for task in (speak_task, watch_task):
            if not task.done():
                task.cancel()
        for task in (speak_task, watch_task):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


# Windows speech: the text, the voice and the output file are data ($HelioxArgs), never part of the script. The
# text can hold anything spoken aloud (a page, an email, the screen); a long text travels in an owner-only file
# (script_values). Rate and volume are integers.
_TTS_WINDOWS = (
    "Add-Type -AssemblyName System.Speech; "
    "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
    "$synth.Rate = [int]$HelioxArgs['rate']; "
    "$synth.Volume = [int]$HelioxArgs['volume']; "
    "if ($HelioxArgs['voice']) { $synth.SelectVoice($HelioxArgs['voice']) }; "
    "if ($HelioxArgs['out']) { $synth.SetOutputToWaveFile($HelioxArgs['out']) }; "
    "$synth.Speak($HelioxArgs['text']); "
    "if ($HelioxArgs['out']) { $synth.SetOutputToDefaultAudioDevice() }; "
    "$synth.Dispose()"
)


async def _tts_windows(
    text: str,
    voice: str | None,
    rate: int,
    volume: float,
    output_file: str | None,
) -> str:
    values = {
        "text": text,
        "voice": voice or "",
        "out": output_file or "",
        "rate": str((int(rate) - 170) // 20),
        "volume": str(int(float(volume) * 100)),
    }
    code, out, err = await run_powershell(_TTS_WINDOWS, values=values)
    if output_file:
        return f"TTS save failed: {err}" if code != 0 else f"Speech saved to {output_file}"
    if code != 0:
        return f"TTS failed: {err}"
    return f"Spoken: {text[:80]}..."


async def _tts_linux(
    text: str,
    voice: str | None,
    rate: int,
    output_file: str | None,
) -> str:
    from pilot.system.linux_voice import espeak_program, no_voice_message

    program = espeak_program()
    if program is None:
        # Neither espeak-ng nor espeak is installed: say so once in the log and carry on in text.
        return no_voice_message()
    cmd = [program]

    if voice:
        cmd.extend(["-v", voice])

    cmd.extend(["-s", str(rate)])

    if output_file:
        cmd.extend(["-w", output_file])

    cmd.append(text)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    try:
        await proc.communicate()
    except asyncio.CancelledError:
        # Barge-in interrupting speak() mid-playback — kill espeak rather
        # than leaving it running after this await appears cancelled.
        proc.kill()
        raise

    if proc.returncode:
        return f"TTS failed: {program} exited with code {proc.returncode}"

    if output_file:
        return f"Speech saved to {output_file}"

    return f"Spoken: {text[:80]}..."


async def _tts_macos(
    text: str,
    voice: str | None,
    rate: int,
    output_file: str | None,
) -> str:
    cmd = ["say"]

    if voice:
        cmd.extend(["-v", voice])

    cmd.extend(["-r", str(rate)])

    if output_file:
        cmd.extend(["-o", output_file])

    cmd.append(text)

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as error:  # `say` missing or not runnable
        return _say_failed(f"say could not start ({error})")

    try:
        _out, err = await proc.communicate()
    except asyncio.CancelledError:
        # Barge-in interrupting speak() mid-playback — kill `say` rather
        # than leaving it running after this await appears cancelled.
        proc.kill()
        raise

    if proc.returncode:
        detail = (err or b"").decode("utf-8", errors="replace").strip().splitlines()
        return _say_failed(f"say exited with code {proc.returncode}" + (f": {detail[-1][:200]}" if detail else ""))

    if output_file:
        return f"Speech saved to {output_file}"

    return f"Spoken: {text[:80]}..."


_SAY_WARNED = False


def _say_failed(detail: str) -> str:
    """The macOS voice failed: said once in the log in plain words (like linux_voice.no_voice_message), and
    returned as a failure, never as "Spoken: ..."."""
    global _SAY_WARNED
    if not _SAY_WARNED:
        _SAY_WARNED = True
        logger.warning(
            "macOS's own voice could not speak (%s). Heliox's replies are shown as text until a voice works: check the "
            "output device, and the voice in System Settings, Accessibility, Spoken Content.",
            detail,
        )
    return f"TTS failed: {detail}"


async def system_voices_by_language() -> list[tuple[str, str]]:
    """The system's speech voices with their languages: [(name, language code)]; [] when they cannot be listed."""
    from pilot.system import voice_by_language as vbl

    try:
        if CURRENT_PLATFORM == Platform.WINDOWS:
            code, out, _err = await run_powershell(
                "Add-Type -AssemblyName System.Speech; "
                "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                "$synth.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name + '|' + $_.VoiceInfo.Culture.Name }; "
                "$synth.Dispose()"
            )
            return vbl.windows_voices(out) if code == 0 else []
        listing = await list_voices()
        if listing.startswith("Error:"):
            return []
        return vbl.macos_voices(listing) if CURRENT_PLATFORM == Platform.MACOS else vbl.espeak_voices(listing)
    except Exception:
        logger.debug("Could not list the system voices", exc_info=True)
        return []


async def list_voices() -> str:
    """List available TTS voices."""
    if CURRENT_PLATFORM == Platform.WINDOWS:
        code, out, err = await run_powershell(
            "Add-Type -AssemblyName System.Speech; "
            "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$synth.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name }; "
            "$synth.Dispose()"
        )
        return out.strip() if code == 0 else f"Error: {err}"

    if CURRENT_PLATFORM == Platform.MACOS:
        program, args = "say", ["-v", "?"]
    else:
        from pilot.system.linux_voice import NO_VOICE, espeak_program

        found = espeak_program()  # espeak-ng first, then espeak
        if found is None:
            return f"Error: {NO_VOICE}"
        program, args = found, ["--voices"]
    try:
        proc = await asyncio.create_subprocess_exec(
            program,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as error:
        return f"Error: {program} could not start ({error})"
    out, err = await proc.communicate()
    if proc.returncode:
        detail = (err or b"").decode("utf-8", errors="replace").strip().splitlines()
        return f"Error: {program} exited with code {proc.returncode}" + (f": {detail[-1][:200]}" if detail else "")
    return out.decode("utf-8", errors="replace")


# ── Speech-to-Text ───────────────────────────────────────────────────


async def listen(
    duration: int = 5,
    language: str = "auto",
    model: str = "base",
) -> str:
    """Listen to the microphone and transcribe speech."""
    audio_path = await _record_audio(duration)

    try:
        result = await _transcribe_speech(audio_path, language, model)
        return result["text"]

    except ImportError:
        pass

    if CURRENT_PLATFORM == Platform.WINDOWS:
        return await _transcribe_windows(audio_path)

    return "ERROR: Install whisper for speech-to-text: pip install openai-whisper"


def _resolve_input_device(
    sd: Any,
    *,
    sample_rate: int,
    channels: int,
    dtype: str,
    preferred_device: str = "auto",
    allow_preferred_fallback: bool = False,
) -> int:
    """Return a usable PortAudio input device for the requested format.

    Windows can expose real microphones while leaving PortAudio's default
    input at ``-1``. Prefer a valid OS default, then a microphone/microphone
    array, and only then generic capture devices. Loopback/output-like inputs
    are kept as a last resort.
    """

    def _usable(index: int) -> bool:
        try:
            info = sd.query_devices(index)
            if int(info.get("max_input_channels", 0)) < channels:
                return False
            sd.check_input_settings(
                device=index,
                channels=channels,
                dtype=dtype,
                samplerate=sample_rate,
            )
            return True
        except Exception:
            return False

    devices = list(sd.query_devices())

    def _hostapi_name(info: Any) -> str:
        try:
            return str(sd.query_hostapis(int(info.get("hostapi", -1))).get("name", "Unknown"))
        except Exception:
            return "Unknown"

    def _device_id(info: Any) -> str:
        return f"{_hostapi_name(info)}::{str(info.get('name', '')).strip()}"

    preferred = preferred_device.strip()
    if preferred and preferred.casefold() != "auto":
        matching = [index for index, info in enumerate(devices) if _device_id(info).casefold() == preferred.casefold()]
        for index in matching:
            if _usable(index):
                return index
        if not allow_preferred_fallback:
            if matching:
                raise RuntimeError(
                    f"Configured microphone '{preferred}' does not support {sample_rate} Hz, {channels} channel, {dtype}"
                )
            raise RuntimeError(
                f"Configured microphone '{preferred}' is no longer available. Choose another input in Settings."
            )

    try:
        default_device = sd.default.device
        try:
            # sounddevice exposes this as _InputOutputPair, which is
            # indexable but is not a list/tuple.
            default_input = int(default_device[0])
        except (IndexError, TypeError):
            default_input = int(default_device)
    except (AttributeError, IndexError, TypeError, ValueError):
        default_input = -1

    if default_input >= 0 and _usable(default_input):
        return default_input

    def _priority(item: tuple[int, Any]) -> tuple[int, int, int]:
        index, info = item
        name = str(info.get("name", "")).lower()
        loopback_like = any(
            marker in name for marker in ("stereo mix", "loopback", "what u hear", "pc speaker", "output")
        )
        if "microphone array" in name:
            kind = 0
        elif "microphone" in name or "mic input" in name:
            kind = 1
        elif "input" in name:
            kind = 2
        else:
            kind = 3
        return (1 if loopback_like else 0, kind, index)

    candidates = [
        (index, info) for index, info in enumerate(devices) if int(info.get("max_input_channels", 0)) >= channels
    ]
    for index, _info in sorted(candidates, key=_priority):
        if _usable(index):
            return index

    raise RuntimeError(f"No usable microphone supports {sample_rate} Hz, {channels} channel, {dtype}")


def list_microphone_choices(sd: Any) -> list[dict[str, Any]]:
    """The microphones Settings offers. On Linux the PulseAudio/PipeWire inputs come first, by their own names:
    PortAudio sees all of them as one "pulse" device. PortAudio's entries stay, so a saved one is still listed."""
    from pilot.system.audio_health import default_microphone_key, pulse_sources

    sources = pulse_sources()
    default = f"pulse::{default_microphone_key()}" if sources else ""
    return [{**entry, "is_default": entry["id"] == default} for entry in sources] + list_audio_input_devices(sd)


def list_audio_input_devices(
    sd: Any,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    dtype: str = "int16",
) -> list[dict[str, Any]]:
    """Return usable input devices with stable, user-visible identifiers."""
    devices: list[dict[str, Any]] = []
    try:
        default_device = sd.default.device
        try:
            default_input = int(default_device[0])
        except (IndexError, TypeError):
            default_input = int(default_device)
    except (AttributeError, IndexError, TypeError, ValueError):
        default_input = -1

    for index, info in enumerate(list(sd.query_devices())):
        if int(info.get("max_input_channels", 0)) < channels:
            continue
        try:
            sd.check_input_settings(
                device=index,
                channels=channels,
                dtype=dtype,
                samplerate=sample_rate,
            )
        except Exception:
            continue
        try:
            hostapi = str(sd.query_hostapis(int(info.get("hostapi", -1))).get("name", "Unknown"))
        except Exception:
            hostapi = "Unknown"
        name = str(info.get("name", index)).strip()
        devices.append(
            {
                "id": f"{hostapi}::{name}",
                "name": name,
                "hostapi": hostapi,
                "index": index,
                "is_default": index == default_input,
            }
        )
    return devices


RECORDING_GRACE_SECONDS = 2.0  # past its own length, before a recording is given up


def _record_samples(sd: Any, duration: float, sample_rate: int) -> Any:
    """``duration`` seconds of the microphone as int16 samples. Blocking: call from a worker thread. A microphone that
    delivers nothing ends in an error RECORDING_GRACE_SECONDS after the recording should have, never in a wait."""
    import numpy as np

    _raise_if_not_released("microphone")
    device = _resolve_input_device(sd, sample_rate=sample_rate, channels=1, dtype="int16")
    wanted = int(duration * sample_rate)
    blocks: list[Any] = []
    received = 0
    done = threading.Event()

    def callback(indata: Any, frames: int, _time_info: Any, _status: Any) -> None:
        nonlocal received
        if done.is_set():
            _given_up(sd)
            return
        blocks.append(indata[:, 0].copy())
        received += frames
        if received >= wanted:
            done.set()

    _count_portaudio_inputs(+1)
    try:
        stream = sd.InputStream(samplerate=sample_rate, channels=1, dtype="int16", callback=callback, device=device)
        try:
            stream.start()
            complete = _close_clock.wait(done, duration + RECORDING_GRACE_SECONDS)
        finally:
            done.set()  # what still arrives is dropped
            _discard_stream(stream, "microphone")
    finally:
        _count_portaudio_inputs(-1)
    if not complete:
        raise RuntimeError(f"The microphone sent only {received / sample_rate:.1f} of {duration} s of sound.")
    return np.concatenate(blocks)[:wanted]


async def _record_audio(duration: int) -> str:
    """Record audio from the microphone."""
    output_path = os.path.join(
        tempfile.gettempdir(),
        f"pilot_audio_{os.getpid()}.wav",
    )

    try:
        import sounddevice as sd

        sample_rate = 16000
        data = await asyncio.to_thread(_record_samples, sd, duration, sample_rate)

        with wave.open(output_path, "w") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(data.tobytes())

        return output_path

    except ImportError:
        pass

    if CURRENT_PLATFORM == Platform.WINDOWS:
        code, out, err = await run_powershell(
            f"Add-Type -AssemblyName System.Speech; "
            f"$recognizer = New-Object System.Speech.Recognition.SpeechRecognitionEngine; "
            f"$recognizer.SetInputToDefaultAudioDevice(); "
            f"$grammar = New-Object System.Speech.Recognition.DictationGrammar; "
            f"$recognizer.LoadGrammar($grammar); "
            f"$result = $recognizer.Recognize([TimeSpan]::FromSeconds({duration})); "
            f"if ($result) {{ $result.Text }} else {{ 'No speech detected' }}; "
            f"$recognizer.Dispose()"
        )

        Path(output_path).write_text(
            out.strip() if code == 0 else "",
        )

        return output_path

    raise RuntimeError("Install sounddevice for audio recording: pip install sounddevice")


_whisper_model_cache: dict[str, Any] = {}
_faster_whisper_model_cache: dict[tuple[str, str, str], Any] = {}


def _load_pcm_wav_for_whisper(audio_path: str) -> Any | None:
    """Load an uncompressed PCM WAV without requiring the ffmpeg executable.

    Heliox records 16 kHz mono int16 WAV files itself, so routing those files
    back through Whisper's ffmpeg subprocess adds an avoidable external
    dependency. Return ``None`` for formats we do not decode locally so
    Whisper can retain its normal path-based fallback.
    """
    if Path(audio_path).suffix.casefold() != ".wav":
        return None

    import numpy as np

    try:
        with wave.open(audio_path, "rb") as wav_file:
            channels = wav_file.getnchannels()
            sample_width = wav_file.getsampwidth()
            sample_rate = wav_file.getframerate()
            compression = wav_file.getcomptype()
            frames = wav_file.readframes(wav_file.getnframes())
    except (EOFError, OSError, wave.Error):
        return None

    if compression != "NONE" or channels < 1 or sample_rate <= 0:
        return None

    if sample_width == 1:
        samples = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sample_width == 2:
        samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    elif sample_width == 4:
        samples = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        return None

    if channels > 1:
        if samples.size % channels:
            return None
        samples = samples.reshape(-1, channels).mean(axis=1)

    if sample_rate != 16000 and samples.size:
        output_size = max(1, round(samples.size * 16000 / sample_rate))
        source_positions = np.arange(samples.size, dtype=np.float64)
        target_positions = np.linspace(0, samples.size - 1, output_size)
        samples = np.interp(target_positions, source_positions, samples).astype(np.float32)

    return samples.astype(np.float32, copy=False)


def _normalize_voice_audio(samples: Any) -> Any:
    """Raise quiet microphone speech to a stable level before Whisper.

    Bluetooth hands-free capture on Windows can be valid but extremely quiet.
    VAD has already isolated an utterance by the time this runs, so bounded
    peak normalization improves recognition without changing stored audio.
    """
    import numpy as np

    audio = np.asarray(samples, dtype=np.float32)
    if not audio.size:
        return audio
    peak = float(np.max(np.abs(audio)))
    if peak < 0.002 or peak >= 0.5:
        return audio
    gain = min(12.0, 0.5 / peak)
    return np.clip(audio * gain, -1.0, 1.0).astype(np.float32, copy=False)


def _band_limit_voice_audio(samples: Any, sample_rate: int = 16000) -> Any:
    """Remove frequencies outside the useful speech band before Whisper.

    Windows Bluetooth microphone capture can contain low-frequency rumble
    and near-Nyquist noise that browser capture normally suppresses.  A
    tapered FFT mask keeps the intelligible speech band without adding a
    SciPy dependency or changing the audio duration.
    """
    import numpy as np

    audio = np.asarray(samples, dtype=np.float32)
    if audio.size < 256 or sample_rate <= 0:
        return audio

    frequencies = np.fft.rfftfreq(audio.size, d=1.0 / sample_rate)
    mask = np.ones(frequencies.shape, dtype=np.float64)

    low_stop_hz = 60.0
    low_pass_hz = 120.0
    high_pass_hz = min(7200.0, sample_rate * 0.45)
    high_stop_hz = min(7800.0, sample_rate * 0.49)

    mask[frequencies < low_stop_hz] = 0.0
    low_transition = (frequencies >= low_stop_hz) & (frequencies < low_pass_hz)
    mask[low_transition] = (frequencies[low_transition] - low_stop_hz) / (low_pass_hz - low_stop_hz)

    if high_stop_hz > high_pass_hz:
        high_transition = (frequencies > high_pass_hz) & (frequencies <= high_stop_hz)
        mask[high_transition] = (high_stop_hz - frequencies[high_transition]) / (high_stop_hz - high_pass_hz)
    mask[frequencies > high_stop_hz] = 0.0

    spectrum = np.fft.rfft(audio)
    filtered = np.fft.irfft(spectrum * mask, n=audio.size)
    return filtered.astype(np.float32, copy=False)


def _get_whisper_model(model_name: str) -> Any:
    """Loads (and caches) a Whisper model by name, in the recognisers'
    process (pilot.system.asr_process). Previously reloaded from
    disk on every single call — including every ~3s wake-word poll cycle in
    ContinuousVoiceListener's loop — which is the dominant latency cost in
    the whole listen/transcribe cycle. Cached in-process for the life of
    the daemon; different model names (e.g. switching config.voice.
    whisper_model at runtime) just add another cache entry."""
    if model_name not in _whisper_model_cache:
        from pilot.system.model_presence import SpeechModelMissing, openai_whisper_cached

        cached = openai_whisper_cached(model_name)
        if cached is None:
            raise SpeechModelMissing(f"Whisper {model_name} is not on this computer")
        if not asr_process.installed("whisper"):
            raise ImportError("openai-whisper is not installed")
        _whisper_model_cache[model_name] = asr_process.OpenAIWhisper(cached, label=f"OpenAI Whisper {model_name}")
    return _whisper_model_cache[model_name]


# Set when CUDA is visible but its libraries are not (a GPU without the CUDA 12 runtime): CPU from then on.
_faster_whisper_cuda_unusable = False


# Why Whisper runs where it does, for the voice stats and the model health panel.
_faster_whisper_device_reason = ""
# Graphics memory Whisper base/small need on the card, with room for a short utterance's activations.
WHISPER_GPU_NEEDS_MB = {"tiny": 300, "base": 400, "small": 900, "medium": 2200}


def _faster_whisper_runtime(model_name: str = "base") -> tuple[str, str]:
    """Where Faster-Whisper runs: the CPU unless an NVIDIA card is present, healthy and free.

    Whisper runs in the recognisers' process (pilot.system.asr_process), so a CUDA fault there costs a sentence and
    never the daemon. The GPU arbiter decides: a card that is hot, held by another Heliox process (Gnomon), short of
    memory, unreadable or switched off for the session after faults means the CPU. A CUDA error at run time counts as a fault
    and keeps Whisper on the CPU for the rest of the session. The wake check and the short final passes cost about
    a second on the CPU (measured on the owner's sentences), so the CPU is never a bad place to be.
    """
    global _faster_whisper_device_reason
    from pilot.system import gpu_paths

    missing = gpu_paths.not_installed("whisper")
    if missing:
        _faster_whisper_device_reason = gpu_paths.on_processor_because_missing(missing)
        return "cpu", "int8"
    if _faster_whisper_cuda_unusable:
        _faster_whisper_device_reason = "On the processor: the graphics card failed for Whisper earlier this session."
        return "cpu", "int8"
    if asr_process.recognisers().card_failed:
        _faster_whisper_device_reason = asr_process.CARD_REASON
        return "cpu", "int8"
    cards, libraries = asr_process.nvidia_cards()
    if cards <= 0:
        _faster_whisper_device_reason = "On the processor: no NVIDIA graphics card."
        return "cpu", "int8"
    # A card is there; its CUDA 12 libraries may not be. Their absence is "not installed", not a fault of the card.
    if libraries:
        gpu_paths.note_not_installed("whisper", ", ".join(libraries))
        _faster_whisper_device_reason = gpu_paths.on_processor_because_missing(", ".join(libraries))
        return "cpu", "int8"
    from pilot.system.gpu_arbiter import MIB, Needs, arbiter

    record = _driver_record_keeps_whisper_off(arbiter())
    if record:
        _faster_whisper_device_reason = record
        return "cpu", "int8"
    needs = Needs(gpu_bytes=WHISPER_GPU_NEEDS_MB.get(model_name.split(".")[0], 1500) * MIB, default_device_only=True)
    decision = arbiter().check("whisper", needs)
    if not decision.use_gpu or decision.device != "cuda":
        _faster_whisper_device_reason = f"On the processor: {decision.reason or 'the graphics card is not available.'}"
        return "cpu", "int8"
    _faster_whisper_device_reason = "On the graphics card."
    return "cuda", "float16"


def _driver_record_keeps_whisper_off(gpu: Any) -> str:
    """Why Whisper stays off this card ("" when it may use it): the driver reported gpu_driver_record.LIMIT or more
    errors this week, counting this session's GPU faults, and the [gpu] setting does not ask for the card anyway. The
    record is read in the background; the first load waits for it at most WAIT_SECONDS, and an unreadable log is a
    clean record."""
    from pilot.system import gpu_driver_record

    if getattr(gpu, "speech_despite_driver_errors", False):
        gpu_driver_record.start_reading()  # not waited for: only so Settings can show the count beside its switch
        return ""
    errors = gpu_driver_record.errors_this_week(wait=gpu_driver_record.WAIT_SECONDS) or 0
    try:
        errors += int(gpu.recent_fault_count())
    except Exception:
        pass
    if errors < gpu_driver_record.LIMIT:
        return ""
    reason = (
        f"On the processor: this graphics card reported {errors} errors this week, and a driver error during speech "
        "recognition would stop it. The [gpu] setting speech_despite_driver_errors uses the card anyway."
    )
    gpu_driver_record.note_kept_off(errors)
    if gpu_driver_record.first_time_said():
        logger.warning(
            "Speech recognition runs on the processor: the graphics card reported %d errors this week", errors
        )
    return reason


def _whisper_gpu_failed(error: BaseException) -> None:
    """A CUDA error in Whisper: the CPU for the rest of the session, and a fault for the arbiter, unless the error
    says a library or runtime is not installed: then the GPU path is "not installed", never a fault of the card."""
    global _faster_whisper_cuda_unusable
    from pilot.system import gpu_paths

    missing = gpu_paths.missing_library(str(error))
    if missing:
        gpu_paths.note_not_installed("whisper", missing)
        for key in [key for key in _faster_whisper_model_cache if key[1] == "cuda"]:
            _faster_whisper_model_cache.pop(key, None)
        return
    _faster_whisper_cuda_unusable = True
    try:
        from pilot.system.gpu_arbiter import arbiter

        arbiter().record_fault("whisper", f"Faster-Whisper: {str(error)[:200]}")
    except Exception:
        logger.debug("Could not record the GPU fault", exc_info=True)
    for key in [key for key in _faster_whisper_model_cache if key[1] == "cuda"]:
        _faster_whisper_model_cache.pop(key, None)  # free the card
    logger.warning("Faster-Whisper cannot use the GPU (%s); using the CPU", str(error)[:120])


def _get_faster_whisper_model(model_name: str) -> Any:
    if not asr_process.installed("faster_whisper"):
        raise ImportError("faster-whisper is not installed")
    from pilot.system.model_presence import SpeechModelMissing, faster_whisper_source

    # Downloaded into Heliox's data folder, or already in the Hugging Face cache: never fetched from here. Looked for
    # before anything is started, so a computer without a model starts no process for one.
    source = None
    if not any(key[0] == model_name for key in _faster_whisper_model_cache):
        source = faster_whisper_source(model_name)
        if source is None:
            raise SpeechModelMissing(f"Whisper {model_name} is not on this computer")
    device, compute_type = _faster_whisper_runtime(model_name)
    cache_key = (model_name, device, compute_type)
    if cache_key not in _faster_whisper_model_cache:
        options: dict[str, Any] = {}
        if device == "cpu":
            # Measured on the rehearsal recording: 8 threads take base from 2.2 s to 1.1 s for a 6 s sentence.
            options["cpu_threads"] = max(1, min(8, os.cpu_count() or 4))
        source = source or faster_whisper_source(model_name)
        if source is None:
            raise SpeechModelMissing(f"Whisper {model_name} is not on this computer")
        options["local_files_only"] = True
        try:
            _faster_whisper_model_cache[cache_key] = asr_process.WhisperModel(
                source,
                label=f"Whisper {model_name}",
                device=device,
                compute_type=compute_type,
                **options,
            )
        except asr_process.RecogniserStopped:
            raise  # the process ended, on either device: its own rule says what happens next
        except (RuntimeError, ValueError) as error:
            if device != "cuda":
                raise
            _whisper_gpu_failed(error)
            return _get_faster_whisper_model(model_name)
    return _faster_whisper_model_cache[cache_key]


def _speech_text(segments: Any) -> str:
    """The text of the segments Whisper heard as speech; noise read as words is dropped."""
    kept = [
        segment.text.strip()
        for segment in segments
        if segment.text.strip() and float(getattr(segment, "no_speech_prob", 0.0) or 0.0) <= NO_SPEECH_LIMIT
    ]
    text = " ".join(kept)
    return "" if looks_hallucinated(text) else text


async def _transcribe_faster_whisper(
    audio_path: str,
    language: str,
    model_name: str,
) -> dict[str, str]:
    """Transcribe locally through CTranslate2 with command-aware decoding."""

    def _do() -> dict[str, str]:
        model = _get_faster_whisper_model(model_name)
        kwargs: dict[str, Any] = {
            "beam_size": 5,
            "temperature": 0,
            "condition_on_previous_text": False,
            "initial_prompt": voice_words.transcription_prompt(language),
            # Measured on a real voice through a Bluetooth headset: without timestamps and without the prompt
            # repeated as hotwords, "Monday the 12th of November" was heard right and the pass took 0.7 to 0.8 s
            # instead of 1.0 s; with hotwords it heard "mildly the 12th".
            "without_timestamps": True,
            # Endpointing already isolated the utterance. A second VAD can
            # remove short commands such as "stop" or "close".
            "vad_filter": False,
        }
        if language != "auto":
            kwargs["language"] = language
        # Decode the WAV here and hand faster-whisper the samples. Given a path it decodes through PyAV, whose
        # 19.x release dropped an argument faster-whisper 1.2 still passes, so every local transcription failed
        # and fell back to the much slower OpenAI Whisper.
        audio = _load_pcm_wav_for_whisper(audio_path)
        if audio is not None:
            audio = _normalize_voice_audio(_band_limit_voice_audio(audio))
        try:
            segments, info = model.transcribe(audio if audio is not None else audio_path, **kwargs)
            text = _speech_text(segments)
        except RuntimeError as error:
            # A visible GPU without cuBLAS/cuDNN fails only when the first segment encodes: switch to the CPU
            # build for the rest of the session and transcribe this utterance again.
            if not any(name in str(error).lower() for name in ("cublas", "cudnn", "cuda")):
                raise
            _whisper_gpu_failed(error)
            model = _get_faster_whisper_model(model_name)
            segments, info = model.transcribe(audio if audio is not None else audio_path, **kwargs)
            text = _speech_text(segments)
        detected_language = getattr(info, "language", None)
        if language == "auto" and detected_language:
            voice_words.note_detected(detected_language)  # "auto" follows it: prompt, stop and deny words
        return {
            "text": text.strip(),
            "language": detected_language or (language if language != "auto" else "en"),
        }

    return await asyncio.to_thread(_counted, _do)


async def _transcribe_whisper(
    audio_path: str,
    language: str,
    model_name: str,
) -> dict:
    """Transcribe audio using OpenAI Whisper (local) with multilingual support."""

    def _do():
        mdl = _get_whisper_model(model_name)

        kwargs = {}

        if language != "auto":
            kwargs["language"] = language
        kwargs["temperature"] = 0
        kwargs["beam_size"] = 5
        kwargs["condition_on_previous_text"] = False
        kwargs["initial_prompt"] = voice_words.transcription_prompt(language)

        local_audio = _load_pcm_wav_for_whisper(audio_path)
        if local_audio is not None:
            local_audio = _band_limit_voice_audio(local_audio)
            local_audio = _normalize_voice_audio(local_audio)
        result = mdl.transcribe(local_audio if local_audio is not None else audio_path, **kwargs)
        if language == "auto" and result.get("language"):
            voice_words.note_detected(str(result["language"]))

        return {
            "text": result["text"].strip(),
            "language": result.get(
                "language",
                language if language != "auto" else "en",
            ),
        }

    return await asyncio.to_thread(_do)


async def _transcribe_speech(
    audio_path: str,
    language: str,
    model_name: str,
    engine: str = "auto",
) -> dict[str, str]:
    """Use the requested local ASR engine with a fail-soft auto fallback."""
    normalized_engine = engine.strip().casefold()
    if normalized_engine not in {"auto", "faster_whisper", "openai_whisper"}:
        raise ValueError(f"Unsupported transcription engine: {engine}")

    if normalized_engine in {"auto", "faster_whisper"}:
        try:
            return await _transcribe_faster_whisper(audio_path, language, model_name)
        except ImportError:
            if normalized_engine == "faster_whisper":
                raise
        except asr_process.RecogniserStopped:
            raise  # OpenAI Whisper runs in the same process
        except MemoryError:
            raise  # OpenAI Whisper would need as much memory again: the listener falls back to a smaller model
        except Exception as error:
            if normalized_engine == "faster_whisper":
                raise
            logger.warning("Faster-Whisper unavailable; using OpenAI Whisper: %s", error)

    return await _transcribe_whisper(audio_path, language, model_name)


async def _transcribe_windows(audio_path: str) -> str:
    """Transcribe using Windows Speech Recognition."""
    if Path(audio_path).suffix == ".wav":
        txt_content = Path(audio_path).read_text(errors="replace")

        if txt_content.strip() and not txt_content.startswith("RIFF"):
            return txt_content.strip()

    code, out, err = await run_powershell(
        "Add-Type -AssemblyName System.Speech; "
        "$recognizer = New-Object System.Speech.Recognition.SpeechRecognitionEngine; "
        "$recognizer.SetInputToWaveFile($HelioxArgs['audio']); "  # the file is data, never part of the script
        "$grammar = New-Object System.Speech.Recognition.DictationGrammar; "
        "$recognizer.LoadGrammar($grammar); "
        "$result = $recognizer.Recognize(); "
        "if ($result) { $result.Text } else { 'No speech detected' }; "
        "$recognizer.Dispose()",
        values={"audio": audio_path},
    )

    return out.strip() if code == 0 else f"Transcription failed: {err}"


# ── Continuous VAD-based recording ───────────────────────────────────
#
# Replaces the old approach of recording a BLIND fixed-duration window
# (sd.rec(duration) + sd.wait()) per poll cycle: opens one continuous
# sounddevice.InputStream and endpoints utterances on actual silence (see
# pilot.system.vad) instead of guessing a duration. This is also the
# mechanical basis for barge-in: the same per-frame energy check that
# detects "utterance started" while listening also detects "user started
# talking" while Heliox is mid-speech (see speak_interruptible() below).

_RECORDER_STOP = object()


class _ContinuousRecorder:
    """Wraps a single continuous `sounddevice.InputStream` and exposes
    higher-level async waits for "an utterance happened" or "speech
    started" (for barge-in), instead of callers managing raw audio
    themselves. One instance per listener; `start()`/`stop()` open and
    close the actual audio stream."""

    def __init__(
        self,
        sample_rate: int = 16000,
        frame_ms: int = 50,
        energy_threshold: float = 0.02,
        start_frames: int = 2,
        silence_frames: int = 12,
        max_utterance_seconds: float = 20.0,
        preferred_device: str = "auto",
        adaptive_threshold_enabled: bool = True,
    ) -> None:
        self.sample_rate = sample_rate
        self.frame_size = max(1, int(sample_rate * frame_ms / 1000))
        self.frame_ms = frame_ms
        self.energy_threshold = energy_threshold
        self.adaptive_threshold_enabled = adaptive_threshold_enabled
        self._adaptive_threshold = AdaptiveEnergyThreshold(energy_threshold)
        self.start_frames = start_frames
        self.silence_frames = silence_frames
        self.max_frames = max(1, int(max_utterance_seconds * 1000 / frame_ms))
        self.preferred_device = preferred_device
        # {headset name: input id} chosen by the person for a headset in call mode (VoiceConfig).
        self.headset_input_choices: dict[str, str] = {}

        self._stream: Any = None
        self._gates: list[threading.Event] = []  # one per PortAudio stream opened: cleared, its frames are dropped
        # One reopen of the capture at a time: the reopen after the output line opened (_input_after_output) and the
        # watchdog's (reopen). ``reopening`` is True while one runs and ``reopen_generation`` counts its starts and
        # ends, so the watchdog never reads a reopen's own close as "the stream closed".
        self._reopen_lock = threading.Lock()
        self.reopening = False
        self.reopen_generation = 0
        self._stopped = False  # stop() ran: a reopen still in progress closes what it opens
        self._soundcard_recorder: Any = None
        self._soundcard_thread: threading.Thread | None = None
        self._soundcard_stop: threading.Event | None = None
        self._queue: asyncio.Queue[Any] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.input_device: int | None = None
        self.input_device_name = ""
        self.using_fallback_input = False
        self.input_device_notice = ""
        self.last_error = ""
        self.frames_received = 0
        self.last_frame_rms = 0.0
        self.peak_frame_rms = 0.0
        self.last_above_threshold_at = 0.0
        # time.monotonic() when a frame above the speech threshold was last captured (the capture thread's clock,
        # not when the frame was processed): the end of the person's last word, for latency measured from there.
        self.last_voice_monotonic = 0.0
        self.last_turn_ended_at: float | None = None  # last_voice_monotonic when the last utterance ended
        self.utterances_captured = 0
        # True between the endpointer confirming speech and the utterance ending (read by the live layer).
        self.user_is_speaking = False
        # When the current or last utterance's speech was confirmed (time.monotonic()); None before any.
        self.speech_started_at: float | None = None
        # The capture clock (see _capture_stamp) and voice activity on it (barge-in reads capture_speech_since).
        self._captured_samples = 0
        self._capture_t0: float | None = None
        self._capture_run = 0
        self._capture_run_start = 0.0
        self._capture_last_voiced: float | None = None
        self.capture_speech_since: float | None = None
        self._utterance_last_voice: float | None = None
        self.capture_backend = ""
        # When the current run of exact digital zeros began (time.monotonic()); None while there is any signal.
        self._zeros_since: float | None = None
        # Semantic turn-taking (pilot.system.turn_detector): asked after a short silence whether the person is
        # done. Done ends the turn at once; not done keeps listening for up to turn_hold_frames of silence.
        self.turn_detector: Any = None
        # 400 ms: on a Bluetooth hands-free microphone the owner paused 250 to 350 ms between words (the link sends
        # digital silence), and Smart Turn, asked after 200 ms, ended the turn at every one of those pauses.
        self.turn_check_frames = 8
        self.turn_recheck_frames = 12  # ask again every 600 ms of continued silence
        # A candidate end of turn after 200 ms of quiet: the listener starts the final pass on the audio so far, so
        # the words are ready when the turn does end there; voice resuming cancels it (on_candidate_cancel).
        self.speculate_frames = 4
        self.on_candidate_end: Any = None  # callable(frames) -> None
        self.on_candidate_cancel: Any = None  # callable() -> None
        # The opening of the utterance (pre-roll included), handed over once while the person is still talking,
        # so the wake phrase can be read before they finish (see EARLY_WAKE_SECONDS).
        self.opening_frames = max(1, int(EARLY_WAKE_SECONDS * 1000 / frame_ms))
        self.on_opening: Any = None  # callable(frames) -> None
        # The frames of the utterance being captured (pre-roll included), the recorder's own list: a reading of the
        # opening that had to wait for the processor takes what has been said by then (snapshot it before use).
        self.current_frames: list[Any] = []
        # Smart Turn can also be asked at the candidate end; at or above this it ends the turn 200 ms sooner.
        # Off (1.0), measured: at 0.97 five and at 0.95 ten of 49 longer addressed sentences were cut in two at a
        # pause ("Hey Heliox, remind me to call Priya | at four"), against none at 1.0; the owner's short sentences
        # showed no split at any value, so they cannot decide it (docs/INTERACTION_MODEL.md section 6,
        # benchmarks/conversation_bench/turn_split.py).
        self.early_turn_threshold = 1.0
        self.turn_hold_frames = 50  # 2.5 s
        # 0.85, not 0.5: on the owner's headset Smart Turn gave 0.71 to 0.83 at mid-sentence pauses ("...the launch call
        # is Monday | the twelfth of November") and 0.94 to 0.98 at the real ends of their sentences.
        self.turn_threshold = 0.85
        self.on_hold: Any = None  # called once per utterance when the person pauses mid-thought
        # Callable() -> bool: the words so far are a complete short answer, so a short pause ends the turn.
        self.complete_hint: Any = None
        self.short_answer_frames = 8  # 400 ms
        # Up to how much quiet complete_hint is asked: 2 x short_answer_frames for the fast recogniser's words; the
        # listener widens it for an answer read by the speculative pass, which comes later (_short_answer_heard).
        self.complete_hint_frames = 16
        # Called when speech starts: the listener picks up a recogniser that finished loading while it waited.
        self.on_speech_start: Any = None
        # Streaming recognition (pilot.system.streaming_asr) sees each frame as it is captured.
        self.stream_sink: Any = None
        self.last_turn_probability: float | None = None
        self.last_endpoint_reason = ""
        self.last_endpoint_ms = 0.0
        # Seconds of voice in the last utterance: from the confirmed start to the end, without the pre-roll or the
        # trailing silence that ended it. None until an utterance has been captured.
        self.last_voiced_seconds: float | None = None

    def _make_endpointer(self) -> UtteranceEndpointer:
        return UtteranceEndpointer(
            energy_threshold=self.effective_energy_threshold,
            start_frames=self.start_frames,
            silence_frames=self.silence_frames,
            max_frames=self.max_frames,
        )

    def start(self) -> bool:
        """Opens the continuous input stream. Returns False (rather than
        raising) if sounddevice isn't installed or the stream can't open —
        callers fall back to the legacy fixed-duration recording path."""
        if self._stream is not None:
            return True

        self._stopped = False
        self.using_fallback_input = False
        self.input_device_notice = ""
        self._loop = asyncio.get_event_loop()
        self._queue = asyncio.Queue()
        if self.capture_backend == "file":
            self._soundcard_recorder = self._soundcard_recorder or object()  # is_active, fed by feed()
            return True
        return self._open_capture()

    def effective_preferred_device(self) -> str:
        """The configured microphone, or, with "auto" and the system default being a headset the person chose
        another microphone for, that microphone. The headset can stay the output; only the input moves."""
        configured = (self.preferred_device or "auto").strip() or "auto"
        if configured.casefold() != "auto" or not self.headset_input_choices:
            return configured
        return self.headset_input_choices.get(self.device_key(), configured)

    @property
    def chosen_device(self) -> str:
        """The identifier of the microphone the last open asked for ("auto": the system default)."""
        return str(getattr(self, "_opening_preferred", "") or self.preferred_device or "auto").strip()

    def device_key(self) -> str:
        """The stable key of the microphone in use with "auto": the system default's (pulse source name on Linux,
        device name elsewhere), else the name of the device the listener opened."""
        from pilot.system.audio_health import default_microphone_key

        return default_microphone_key() or self.input_device_name

    def _open_capture(self) -> bool:
        """Open the capture backend; frames go to the existing queue. Safe to call from a worker thread."""
        self._zeros_since = None
        self.last_error = not_released("microphone")
        if self.last_error:
            logger.warning("%s", self.last_error)
            return False
        self._opening_preferred = self.effective_preferred_device()
        if CURRENT_PLATFORM == Platform.WINDOWS:
            try:
                if self._start_windows_wasapi():
                    return True
            except Exception as error:
                logger.info(
                    "Native Windows microphone capture unavailable; trying PortAudio (%s)",
                    error,
                )

        try:
            import sounddevice as sd
        except ImportError:
            return False

        def _callback(indata, frames, time_info, status, live=None):
            # Runs on PortAudio's own thread, not the asyncio loop -- must
            # hand off via call_soon_threadsafe rather than touching the
            # queue directly.
            if live is not None and not live.is_set():
                _given_up(sd)
                return  # an attempt or a stream that was given up: its frames are not the microphone's
            block = indata[:, 0].copy()
            self._publish_audio_block(block, captured=_portaudio_capture_end(time_info, frames, self.sample_rate))

        preferred = self._opening_preferred
        self.using_fallback_input = False
        self.input_device_notice = ""
        pulse_name = ""
        from pilot.system.audio_health import opened_microphone_name

        os.environ.pop("PULSE_SOURCE", None)
        if preferred.startswith("pulse::"):
            # A PulseAudio/PipeWire source chosen by its stable name: PortAudio cannot name Pulse sources, but its
            # ALSA "pulse" device opens whatever PULSE_SOURCE names when the stream starts. A source that is not
            # there now leaves PULSE_SOURCE out, so the system default is heard until it returns.
            from pilot.system.audio_health import chosen_microphone_present, default_microphone_name, pulse_source

            if chosen_microphone_present(preferred) is False:
                self.using_fallback_input = True
                self.input_device_notice = (
                    f"Configured microphone '{preferred}' is unavailable; using the system default until it returns."
                )
                logger.warning(self.input_device_notice)
                pulse_name = default_microphone_name()
            else:
                os.environ["PULSE_SOURCE"] = preferred.split("::", 1)[1]
                pulse_name = (pulse_source(preferred) or {}).get("name", "")
            preferred = "auto"
        try:
            self.input_device = _resolve_input_device(
                sd,
                sample_rate=self.sample_rate,
                channels=1,
                dtype="int16",
                preferred_device=preferred,
                allow_preferred_fallback=True,
            )
            device_info = sd.query_devices(self.input_device)
            # PortAudio calls every PulseAudio source "default" or "pulse": the one heard is said by its own name.
            opened_name = str(device_info.get("name", self.input_device))
            self.input_device_name = pulse_name or opened_microphone_name(
                opened_name, linux=CURRENT_PLATFORM == Platform.LINUX and "PULSE_SOURCE" not in os.environ
            )
            configured = preferred.strip()
            if configured and configured.casefold() != "auto":
                try:
                    hostapi = str(sd.query_hostapis(int(device_info.get("hostapi", -1))).get("name", "Unknown"))
                except Exception:
                    hostapi = "Unknown"
                resolved_id = f"{hostapi}::{opened_name}"
                self.using_fallback_input = resolved_id.casefold() != configured.casefold()
                if self.using_fallback_input:
                    self.input_device_notice = (
                        f"Configured microphone '{configured}' is unavailable; using '{resolved_id}' until it returns."
                    )
                    logger.warning(self.input_device_notice)

            def open_input(live: threading.Event | None = None) -> Any:
                if live is None:
                    live = threading.Event()
                    live.set()
                self._gates.append(live)
                callback = functools.partial(_callback, live=live)
                stream = sd.InputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="int16",
                    blocksize=self.frame_size,
                    callback=callback,
                    device=self.input_device,
                )
                try:
                    stream.start()
                except Exception:
                    _discard_stream(stream, "microphone")  # opened but not started (err -50): do not leave it open
                    raise
                return stream

            if self._output_before_input(sd):
                self._stream = self._open_input_beside_output(open_input)
            else:
                self._stream = open_input()
            _count_portaudio_inputs(+1)
            self.capture_backend = "portaudio"
            self.last_error = ""
            if self._stopped:
                # stop() ran while this open was retrying beside the output line: it found no stream to close.
                logger.info("Listener stopped while the microphone was reopening: the new stream is closed")
                self._close_capture()
                return False
            return True
        except Exception as exc:
            self.last_error = str(exc)
            logger.warning("Failed to open continuous audio input stream", exc_info=True)
            self._stream = None
            return False

    def _output_before_input(self, sd: Any) -> bool:
        """macOS with the microphone on the default output's device: open the output line before the input and keep
        it open (pinned), and reopen the input whenever the line opens a new stream later (another rate, a new
        default output). Anywhere else: unpin and do nothing, as before."""
        line = _output_line
        if CURRENT_PLATFORM != Platform.MACOS:
            return False
        # On macOS the hook stays while the listener runs, so a default output moved onto the microphone's device
        # later is caught too; it acts only when the two are one device.
        line.on_opened = self._input_after_output
        line.microphone_index = _microphone_index(sd, self.input_device)
        if not _same_core_audio_device(sd, self.input_device):
            line.pinned = False
            line.wanted_latency = "low"
            logger.info("Microphone and output line on separate devices: today's order")
            return False
        line.pinned = True
        line.wanted_latency = MAC_SAME_DEVICE_LATENCY  # a "low" line already open is reopened below, before the input
        if MAC_SAME_DEVICE_ORDER == "output_first" and not getattr(self, "_reopening_after_output", False):
            try:
                opened = line.stream is None
                # The local voice's rate: the line keeps it while listening, other rates are resampled to it. A
                # sentence playing at this moment keeps its own format, or it would play at the wrong speed.
                playing = line.stream is not None and line.current is not None
                rate, channels = (line.rate, line.channels) if playing else (LOCAL_VOICE_RATE, 1)
                line._ensure_locked(rate, channels)  # no hook: the input opens next
                self._opened_output_line = opened or getattr(self, "_opened_output_line", False)
                logger.info("Output line opened before the microphone on its device")
            except Exception as error:
                logger.info("Output line could not open before the microphone (%s): today's order", error)
                return False
        if line.stream is None:
            logger.info("Microphone opens on the output's device with no output line open")
            return False
        if line.running.wait(OUTPUT_RUNNING_WITHIN_SECONDS):
            logger.info("Output line running before the microphone opens")
        else:
            logger.info(
                "Output line not running after %.1f s; opening the microphone anyway", OUTPUT_RUNNING_WITHIN_SECONDS
            )
        return True

    def _open_input_beside_output(self, open_input: Any) -> Any:
        """Open the microphone while the output line runs on its device: up to 1 + len(MIC_RETRY_PAUSES) attempts,
        each kept only when frames keep arriving (_sustained). When every attempt fails at the
        listener's start, the line is closed and the microphone opened first, as before the fix (it may then stop while
        Heliox speaks, until the watchdog reopens it). After a later open of the line, a last plain open is made and
        the watchdog does the rest, as before."""
        clock = _mic_clock
        attempts = (0.0, *MIC_RETRY_PAUSES)
        for number, pause in enumerate(attempts, 1):
            if pause:
                clock.sleep(pause)
            before = self.frames_received
            started = clock.monotonic()
            first_frame_by = started + MIC_FRAMES_WITHIN_SECONDS  # the open's own time counts against the first frame
            attempt = _InputAttempt(open_input)
            opened, first_frame_by = self._wait_for_open(attempt, first_frame_by)
            if not opened:
                verdict = "the open did not return"
            elif attempt.error is not None:
                verdict = f"failed ({attempt.error})"
            else:
                verdict = self._sustained(before, first_frame_by)
            took = clock.monotonic() - started
            if verdict == "sustained":
                logger.info(
                    "Microphone delivering beside the output line at attempt %d (sustained, %.1f s)", number, took
                )
                return attempt.stream
            logger.info("Microphone attempt %d beside the output line: %s after %.1f s", number, verdict, took)
            attempt.abandon()
        if getattr(self, "_reopening_after_output", False):
            logger.info("Microphone: every attempt beside the output line failed; a plain open, the watchdog follows")
            return open_input()
        logger.info("Microphone: every attempt beside the output line failed; output line closed, microphone first")
        self._release_output_line()
        return open_input()

    def _wait_for_open(self, attempt: _InputAttempt, first_frame_by: float) -> tuple[bool, float]:
        """Wait for an attempt's open to return, until ``first_frame_by``. A wait that ended late (the check was held
        up, see MIC_CHECK_LATE_SECONDS) is waited again, and the first frame's time moves with it. Returns whether
        the open returned, and the first frame's time."""
        clock = _mic_clock
        for remeasure in range(MIC_CHECK_REMEASURES + 1):
            began = clock.monotonic()
            seconds = max(0.0, first_frame_by - began)
            if clock.wait(attempt.done, seconds):
                return True, first_frame_by
            late = clock.monotonic() - began - seconds
            if late <= MIC_CHECK_LATE_SECONDS or remeasure == MIC_CHECK_REMEASURES:
                break
            logger.info("Microphone check held up %.2f s while the open ran: waiting again", late)
            first_frame_by += late
        return attempt.done.is_set(), first_frame_by

    def _frames_over(self, seconds: float) -> tuple[int, int]:
        """The frame count at the start and the end of a window of ``seconds`` on the check's clock. A window the
        check woke from late is measured again (MIC_CHECK_LATE_SECONDS): the stream was held up with it."""
        clock = _mic_clock
        for remeasure in range(MIC_CHECK_REMEASURES + 1):
            first = self.frames_received
            began = clock.monotonic()
            clock.sleep(seconds)
            late = clock.monotonic() - began - seconds
            if late <= MIC_CHECK_LATE_SECONDS or remeasure == MIC_CHECK_REMEASURES:
                break
            logger.info("Microphone check held up %.2f s: measuring the window again", late)
        return first, self.frames_received

    def _sustained(self, before: int, first_frame_by: float | None = None) -> str:
        """Whether frames keep arriving after an open: "sustained", or why not ("no audio", "stopped after a first
        burst", "too few frames: N of M"). The first frame must come by ``first_frame_by`` (on _mic_clock)."""
        clock = _mic_clock
        block_seconds = self.frame_size / float(self.sample_rate)
        expected = MIC_SUSTAIN_SECONDS / block_seconds
        if first_frame_by is None:
            first_frame_by = clock.monotonic() + MIC_FRAMES_WITHIN_SECONDS
        remeasures = 0
        while self.frames_received == before and clock.monotonic() < first_frame_by:
            began = clock.monotonic()
            clock.sleep(0.02)
            late = clock.monotonic() - began - 0.02
            if late > MIC_CHECK_LATE_SECONDS and remeasures < MIC_CHECK_REMEASURES:
                remeasures += 1
                first_frame_by += late  # the time the check was held up does not count against the microphone
        if self.frames_received == before:
            return "no audio"
        start, middle = self._frames_over(MIC_SUSTAIN_SECONDS / 2)
        second, end = self._frames_over(MIC_SUSTAIN_SECONDS / 2)
        if end == second:
            return "stopped after a first burst"
        counted = (middle - start) + (end - second)
        if counted < MIC_SUSTAIN_SHARE * expected:
            return f"too few frames: {counted} of {expected:.0f}"
        return "sustained"

    def _release_output_line(self) -> None:
        """Close the output line this recorder opened before the microphone, and unpin it: the listener is then as it
        was before the fix (the line opens again when Heliox next speaks)."""
        line = _output_line
        line.pinned = False
        line.wanted_latency = "low"
        line.microphone_index = None
        if getattr(self, "_opened_output_line", False):
            self._opened_output_line = False
            logger.info("Output line closed: it was opened for the microphone, which is no longer beside it")
            line.close()

    def _input_after_output(self) -> None:
        """The output line opened a new stream while this input ran on the same Core Audio device: reopen the input
        now (the output open stopped it), instead of waiting for the watchdog. Not when the line moved to another
        device: then the line is unpinned and the input is left as it is."""
        if self._stream is None or getattr(self, "_reopening_after_output", False):
            return
        try:
            import sounddevice as sd
        except ImportError:
            return
        if not _same_core_audio_device(sd, self.input_device):
            _output_line.pinned = False  # the line moved to another device: nothing to reopen, and it may idle out
            _output_line.wanted_latency = "low"
            return
        _output_line.pinned = True
        _output_line.wanted_latency = MAC_SAME_DEVICE_LATENCY  # from the line's next open
        if not self._reopen_lock.acquire(blocking=False):
            # The watchdog is reopening: its sustained test sees whether the line's open stopped its input.
            logger.info("Output line opened on the microphone's device while a reopen runs: that reopen carries on")
            return
        self._reopening_after_output = True
        try:
            self._begin_reopen()
            logger.info("Output line opened on the microphone's device: reopening the microphone")
            self._close_capture()
            self._open_capture()
        finally:
            self._reopening_after_output = False
            self._end_reopen()
            self._reopen_lock.release()

    def feed(self, block: Any, captured: float | None = None) -> None:
        """A supported audio source besides the microphone (the Conversation Bench's file pump): one block of
        16 kHz int16 samples, handled exactly as a captured one. Call use_file_source() first. ``captured``: when
        its last sample was captured (time.monotonic() base), for a source that knows; else the stream's sample
        count is the clock."""
        self._publish_audio_block(block, captured=captured, trusted=captured is not None)

    def use_file_source(self) -> None:
        """Take audio from feed() instead of a device: start() then opens nothing."""
        self.capture_backend = "file"

    @property
    def zero_seconds(self) -> float:
        """How long every frame has been exact digital zeros (a muted or captured device); 0 while there is signal."""
        since = self._zeros_since
        return 0.0 if since is None else max(0.0, time.monotonic() - since)

    def _capture_stamp(self, samples: int, captured: float | None) -> float:
        """When the last sample of this block reached the microphone input, on time.monotonic()'s clock.

        PortAudio gives the ADC time of the buffer (``captured``). Otherwise (Windows' native WASAPI capture, the
        file source) the stream's own sample count from its first block is the clock: start time plus samples over
        the rate, which a backlog in the listener cannot move. It is put right again if it drifts more than half a
        second from the wall (a device restart, dropped buffers)."""
        now = time.monotonic()
        if captured is not None and abs(now - captured) <= 1.0:
            self._capture_t0 = None
            return captured
        self._captured_samples += samples
        if self._capture_t0 is None:
            self._capture_t0 = now - self._captured_samples / self.sample_rate
        stamp = self._capture_t0 + self._captured_samples / self.sample_rate
        if abs(now - stamp) > 0.5:
            self._capture_t0 = now - self._captured_samples / self.sample_rate
            stamp = now
        return stamp

    def _note_capture_voice(self, stamp: float, voiced: bool, block_seconds: float) -> None:
        """Voice activity on the capture clock, for barge-in: speech is on after ``start_frames`` voiced blocks in a
        row (gaps under 0.3 s do not break it) and off after 0.3 s without a voiced block."""
        if voiced:
            if self._capture_run == 0:
                self._capture_run_start = stamp - block_seconds
            self._capture_run += 1
            self._capture_last_voiced = stamp
            if self._capture_run >= self.start_frames and self.capture_speech_since is None:
                self.capture_speech_since = self._capture_run_start
        elif self._capture_last_voiced is None or stamp - self._capture_last_voiced > 0.3:
            self._capture_run = 0
            self.capture_speech_since = None

    def _publish_audio_block(self, block: Any, captured: float | None = None, trusted: bool = False) -> None:
        stamp = captured if trusted and captured is not None else self._capture_stamp(len(block), captured)
        signal_rms = frame_rms(block)
        if signal_rms == 0.0:
            if self._zeros_since is None:
                self._zeros_since = time.monotonic()
        else:
            self._zeros_since = None
        self.frames_received += 1
        self.last_frame_rms = signal_rms
        self.peak_frame_rms = max(self.peak_frame_rms, signal_rms)
        if self.adaptive_threshold_enabled and not self.user_is_speaking:
            # Learn the room from the gaps, not from the person: a quiet headset voice that fills most of the
            # window otherwise lifts the "noise floor" above its own softer words, and the sentence is cut into
            # pieces (measured on a Bluetooth hands-free microphone).
            self._adaptive_threshold.observe(signal_rms)
        voiced = signal_rms >= self.effective_energy_threshold
        if voiced:
            self.last_above_threshold_at = time.time()
            self.last_voice_monotonic = stamp
        self._note_capture_voice(stamp, voiced, len(block) / self.sample_rate)
        loop = self._loop
        queue = self._queue
        if loop is not None and queue is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(queue.put_nowait, _Captured(block, stamp))
            except RuntimeError:
                # The native capture thread can finish its final blocking
                # read while the asyncio loop is already shutting down.
                # Dropping that late frame is the only valid outcome.
                return

    def _start_windows_wasapi(self) -> bool:
        """Capture through Windows Audio Session API instead of PortAudio."""
        import numpy as np

        from pilot.system.audio_health import soundcard_module

        sc = soundcard_module()  # COM on this thread: a reopen runs in a worker thread
        preferred_name = ""
        preferred = getattr(self, "_opening_preferred", self.preferred_device)
        if preferred.strip().casefold() != "auto":
            preferred_name = preferred.rsplit("::", 1)[-1].strip()

        microphones = list(sc.all_microphones(include_loopback=False))
        microphone = next(
            (mic for mic in microphones if preferred_name and mic.name.strip().casefold() == preferred_name.casefold()),
            None,
        )
        if microphone is None:
            microphone = sc.default_microphone()
        if microphone is None:
            return False

        self.using_fallback_input = bool(
            preferred_name and microphone.name.strip().casefold() != preferred_name.casefold()
        )
        if self.using_fallback_input:
            self.input_device_notice = (
                f"Configured microphone '{preferred.strip()}' is unavailable; "
                f"using '{microphone.name}' until it returns."
            )
            logger.warning(self.input_device_notice)

        recorder_context = microphone.recorder(
            samplerate=self.sample_rate,
            channels=1,
            blocksize=self.frame_size,
        )
        recorder = recorder_context.__enter__()
        stop_event = threading.Event()

        def _pump() -> None:
            # SoundCard warns on recoverable WASAPI buffer discontinuities. A
            # single warning is useful evidence; hundreds of identical lines
            # hide actual capture failures in the daemon log.
            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "once",
                    message=r"data discontinuity in recording",
                    category=sc.SoundcardRuntimeWarning,
                )
                try:
                    while not stop_event.is_set():
                        data = recorder.record(numframes=self.frame_size)
                        if stop_event.is_set():
                            break  # closed while it waited: this sound belongs to no open stream
                        mono = np.asarray(data[:, 0], dtype=np.float32)
                        block = (np.clip(mono, -1.0, 1.0) * 32767.0).astype(np.int16)
                        self._publish_audio_block(block)
                except Exception as error:
                    if stop_event.is_set():
                        return  # already closed: not an error of the stream that took its place
                    self.last_error = str(error)
                    logger.warning("Native Windows microphone stream failed", exc_info=True)

        self._soundcard_recorder = recorder_context
        self._soundcard_stop = stop_event
        self._soundcard_thread = threading.Thread(
            target=_pump,
            name="heliox-wasapi-microphone",
            daemon=True,
        )
        self.input_device = None
        self.input_device_name = microphone.name
        self.capture_backend = "windows_wasapi"
        self.last_error = ""
        # Publish initialized state before the native thread can report an
        # immediate failure; otherwise this assignment can erase its error.
        self._soundcard_thread.start()
        return True

    def reopen(self) -> bool:
        """Close the capture backend and open it again on the current device, keeping the frame queue, so an
        utterance being waited for carries on with the new stream. Blocking: call from a worker thread. When another
        reopen is running (after the output line opened), wait for it and take its result instead of a second one."""
        if not self._reopen_lock.acquire(blocking=False):
            logger.info("Microphone reopen already running (after the output line opened): the watchdog waits for it")
            with self._reopen_lock:
                return self.is_active
        try:
            self._begin_reopen()
            portaudio = self.capture_backend == "portaudio"
            self._close_capture()
            self.last_error = ""
            if portaudio:
                # PortAudio (macOS, Linux, and Windows when WASAPI capture is unavailable) reads the device list
                # once: without a refresh a new default microphone, or one plugged back in, is not seen.
                _refresh_audio_devices()
            return self._open_capture()
        finally:
            self._end_reopen()
            self._reopen_lock.release()

    def _begin_reopen(self) -> None:
        self.reopening = True
        self.reopen_generation += 1

    def _end_reopen(self) -> None:
        self.reopen_generation += 1
        self.reopening = False

    def reopened_since(self, generation: int) -> bool:
        """Whether a reopen ran (or is running) since ``generation`` was read: the watchdog's state from that time
        may show the reopen's own close."""
        return self.reopening or self.reopen_generation != generation

    def stop(self) -> None:
        self._stopped = True
        self._close_capture()
        if _output_line.on_opened == self._input_after_output:
            _output_line.on_opened = None
            self._release_output_line()  # a listener that gives up leaves no line it opened behind
        if self._queue is not None:
            self._queue.put_nowait(_RECORDER_STOP)
        self._queue = None

    def _close_capture(self) -> None:
        """Let go of the capture stream, waiting at most STREAM_CLOSE_WAIT_SECONDS for its driver. From here on it
        feeds nothing, also when its close is still running."""
        for gate in self._gates:
            gate.clear()
        self._gates = []
        if self._soundcard_stop is not None:
            self._soundcard_stop.set()
        pump, native = self._soundcard_thread, self._soundcard_recorder
        self._soundcard_recorder = None
        self._soundcard_stop = None
        self._soundcard_thread = None
        if native is not None:

            def close_native() -> None:
                from pilot.system.audio_health import soundcard_module

                with contextlib.suppress(Exception):
                    soundcard_module()  # COM on this thread
                if pump is not None:
                    pump.join()  # it reads through what __exit__ releases
                native.__exit__(None, None, None)

            _close_aside("microphone", close_native, STREAM_CLOSE_WAIT_SECONDS)
        stream, self._stream = self._stream, None
        if stream is not None:
            _discard_stream(stream, "microphone")
            _count_portaudio_inputs(-1)

    @property
    def is_active(self) -> bool:
        return self._stream is not None or self._soundcard_recorder is not None

    @property
    def noise_floor_rms(self) -> float | None:
        if not self.adaptive_threshold_enabled:
            return None
        return self._adaptive_threshold.noise_floor

    @property
    def effective_energy_threshold(self) -> float:
        if not self.adaptive_threshold_enabled:
            return self.energy_threshold
        return self._adaptive_threshold.threshold

    async def wait_until_receiving(self, timeout: float = 1.0) -> bool:
        """Confirm an opened backend is actually delivering audio frames.

        Windows can expose disconnected WDM-KS endpoints that accept an input
        stream but never invoke its callback. Treating those endpoints as live
        leaves the companion listening forever without hearing anything.
        """
        starting_frames = self.frames_received
        deadline = asyncio.get_running_loop().time() + max(0.0, timeout)
        while asyncio.get_running_loop().time() < deadline:
            if self.frames_received > starting_frames:
                return True
            await asyncio.sleep(0.05)
        return self.frames_received > starting_frames

    async def _drain_stale_frames(self, queue: asyncio.Queue[Any]) -> None:
        """Discards any frames queued while nobody was waiting, so a fresh
        wait starts listening from "now" instead of replaying a backlog."""
        while not queue.empty():
            queue.get_nowait()

    async def wait_for_speech_start(self, timeout: float | None = None) -> bool:
        """Waits until sustained speech is detected (used for barge-in:
        the caller cares only that the user started talking, not the full
        utterance). Returns False on timeout or if the stream isn't
        active."""
        queue = self._queue
        if queue is None:
            return False

        await self._drain_stale_frames(queue)
        endpointer = self._make_endpointer()
        deadline = None if timeout is None else asyncio.get_event_loop().time() + timeout

        while True:
            remaining = None if deadline is None else deadline - asyncio.get_event_loop().time()
            if remaining is not None and remaining <= 0:
                return False
            try:
                frame, _captured = _unwrap(await bounded(queue.get(), timeout=remaining))
            except asyncio.TimeoutError:
                return False

            if frame is _RECORDER_STOP:
                return False

            if endpointer.push(frame_rms(frame)) == EndpointEvent.STARTED:
                return True

    async def record_utterance(self, timeout: float | None = None, keep_backlog: bool = False) -> str | None:
        """Waits for a full utterance (speech start through endpoint) and
        returns the path to a WAV file containing it, or None if nothing
        was captured before `timeout`. ``keep_backlog`` keeps frames that
        arrived before the call instead of starting from now."""
        queue = self._queue
        if queue is None:
            return None

        self.speech_started_at = None
        self.last_voiced_seconds = None
        if not keep_backlog:
            await self._drain_stale_frames(queue)
        endpointer = self._make_endpointer()
        deadline = None if timeout is None else asyncio.get_event_loop().time() + timeout
        # Small pre-roll so the moment speech is CONFIRMED (after
        # start_frames) doesn't clip the first syllable that triggered it.
        preroll: list[Any] = []
        captured: list[Any] = []
        lead = 0
        held = False
        candidate = False
        opening_sent = False
        silence_frames_used = endpointer.silence_frames

        while True:
            # The deadline is for speech to begin: once the person is talking, the utterance is heard to its end
            # (a long request after "Hey Heliox" alone was lost at the eighth second).
            remaining = (
                None if deadline is None or endpointer.is_speaking else deadline - asyncio.get_event_loop().time()
            )
            if remaining is not None and remaining <= 0:
                return None
            try:
                frame, captured_at = _unwrap(await bounded(queue.get(), timeout=remaining))
            except asyncio.TimeoutError:
                self.user_is_speaking = False
                return None
            self._frame_captured_at = captured_at

            if frame is _RECORDER_STOP:
                self.user_is_speaking = False
                return None

            if not endpointer.is_speaking:
                # Follow the room while waiting. A wait that began before the threshold had learned the room kept
                # the 0.02 default, and a quiet headset voice (0.01) waited unheard behind it.
                endpointer.energy_threshold = self.effective_energy_threshold
            level = frame_rms(frame)
            event = endpointer.push(level)
            if level >= endpointer.energy_threshold:
                self._utterance_last_voice = captured_at

            # Check event states before is_speaking: push() already called
            # reset() internally on ENDED/MAX_DURATION, so is_speaking is
            # back to False by the time we get here — checking is_speaking
            # first would misroute the utterance's final frame into the
            # preroll buffer instead of appending it and returning.
            if event == EndpointEvent.STARTED:
                captured = preroll + [frame]
                self.current_frames = captured
                lead = len(preroll)
                preroll = []
                candidate = False
                opening_sent = False
                self.user_is_speaking = True
                # When the sound began, not when the recorder got to it: the confirming frames are start_frames
                # long, each frame_ms.
                self.speech_started_at = captured_at - self.start_frames * self.frame_ms / 1000.0
                if self.on_speech_start is not None and self.stream_sink is None:
                    try:
                        self.on_speech_start()
                    except Exception:
                        logger.debug("Speech-start setup failed", exc_info=True)
                held = False
                silence_frames_used = endpointer.silence_frames
                if self.stream_sink is not None:
                    self.stream_sink.begin(captured)
                continue

            if event in (EndpointEvent.ENDED, EndpointEvent.MAX_DURATION):
                captured.append(frame)
                if self.stream_sink is not None:
                    self.stream_sink.feed(frame)
                self.utterances_captured += 1
                self.user_is_speaking = False
                self.last_endpoint_reason = "silence" if event == EndpointEvent.ENDED else "max_duration"
                self.last_endpoint_ms = silence_frames_used * self.frame_ms
                self._note_voiced(len(captured) - lead)
                return _write_wav(captured, self.sample_rate)

            if not endpointer.is_speaking:
                preroll.append(frame)
                preroll_frames = max(self.start_frames + 1, int(300 / self.frame_ms))
                if len(preroll) > preroll_frames:
                    preroll.pop(0)
                continue

            captured.append(frame)
            if self.stream_sink is not None:
                self.stream_sink.feed(frame)
            if not opening_sent and len(captured) >= self.opening_frames:
                opening_sent = True
                self._notify(self.on_opening, list(captured))

            silence_now = endpointer.trailing_silence
            if candidate and silence_now == 0:
                candidate = False  # they carried on: the early pass was for half a sentence
                self._notify(self.on_candidate_cancel)
            elif not candidate and silence_now >= self.speculate_frames:
                candidate = True
                self._notify(self.on_candidate_end, list(captured))
                if self.turn_detector is not None and self.early_turn_threshold < 1.0:
                    import numpy as np

                    probability = await asyncio.to_thread(self.turn_detector.probability, np.concatenate(captured))
                    if probability is not None and probability >= self.early_turn_threshold:
                        self.last_turn_probability = probability
                        self.last_endpoint_ms = endpointer.trailing_silence * self.frame_ms
                        endpointer.reset()
                        self.utterances_captured += 1
                        self.user_is_speaking = False
                        self.last_endpoint_reason = "smart_turn_early"
                        self._note_voiced(len(captured) - lead)
                        return _write_wav(captured, self.sample_rate)

            if (
                self.complete_hint is not None
                # From 400 ms of quiet, checked each frame for another 400 ms: the recogniser's words lag the audio.
                and self.short_answer_frames <= endpointer.trailing_silence <= self.complete_hint_frames
                and self.complete_hint()
            ):
                # A one-word answer ("No.", "Stop.") sounds unfinished to Smart Turn, which would hold the turn for
                # 2 s. The words say it is complete; 400 ms of quiet shows nothing more is coming ("No problem,
                # go ahead" carries on well before that, and its full text is then judged as a whole).
                self.last_endpoint_ms = endpointer.trailing_silence * self.frame_ms
                endpointer.reset()
                self.utterances_captured += 1
                self.user_is_speaking = False
                self.last_endpoint_reason = "short_answer"
                self._note_voiced(len(captured) - lead)
                return _write_wav(captured, self.sample_rate)

            if self.turn_detector is not None and self._turn_check_due(endpointer.trailing_silence):
                import numpy as np

                silence = endpointer.trailing_silence
                probability = await asyncio.to_thread(self.turn_detector.probability, np.concatenate(captured))
                if probability is not None:
                    self.last_turn_probability = probability
                    if probability >= self.turn_threshold:
                        # The sentence sounds finished: answer now instead of waiting out the silence.
                        endpointer.reset()
                        self.utterances_captured += 1
                        self.user_is_speaking = False
                        self.last_endpoint_reason = "smart_turn"
                        self.last_endpoint_ms = silence * self.frame_ms
                        self._note_voiced(len(captured) - lead)
                        return _write_wav(captured, self.sample_rate)
                    # Mid-thought: give them time instead of cutting them off.
                    endpointer.silence_frames = max(endpointer.silence_frames, self.turn_hold_frames)
                    silence_frames_used = endpointer.silence_frames
                    if not held and self.on_hold is not None:
                        held = True
                        try:
                            self.on_hold()
                        except Exception:
                            logger.debug("Turn hold callback failed", exc_info=True)

    @staticmethod
    def _notify(callback: Any, *args: Any) -> None:
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:
            logger.debug("Candidate end-of-turn callback failed", exc_info=True)

    def _note_voiced(self, frames: int) -> None:
        # On the capture clock: the end of the turn is the frame that ended it, the last word its last voiced frame.
        captured = getattr(self, "_frame_captured_at", None)
        self.last_endpoint_at = captured if isinstance(captured, float) else time.monotonic()
        last_voice = self._utterance_last_voice
        self.last_turn_ended_at = last_voice if isinstance(last_voice, float) else (self.last_voice_monotonic or None)
        self.last_voiced_seconds = max(0.0, (frames * self.frame_ms - self.last_endpoint_ms) / 1000.0)

    def _turn_check_due(self, silence: int) -> bool:
        if silence < self.turn_check_frames:
            return False
        return (silence - self.turn_check_frames) % max(1, self.turn_recheck_frames) == 0


# How much of an utterance Whisper reads for the wake decision. The whole of it: on the owner's headset, reading
# only the first 2 s found "Heliox" in 20 of 30 tries against 30 of 30 for the whole sentence (fixed boundaries).
WAKE_OPENING_SECONDS = 30.0
# The wake phrase read from the first seconds of an utterance while the person is still speaking the rest. Used
# only when it agrees with Parakeet on the first word after the phrase; otherwise the whole utterance is checked
# as before, so this can only make the answer sooner, never accept what the whole-utterance check would not see.
EARLY_WAKE_SECONDS = 1.6
# A reading of the opening that comes due while another recogniser runs (a pass dropped at the pause after "Hey
# Heliox," keeps its thread until it ends) waits for it, up to this long, instead of being skipped: on 20 of 26 turns of
# the 24 November live run it was skipped, and the whole-utterance check then held the final words for about 0.25 s.
OPENING_WAIT_SECONDS = 3.0
# A reading that ended at the wake phrase ("Hey Heliox.") is read once more, while the person is still talking, when
# at least this much more has been said: on the run's 27 clips a reading at 2.4 s agreed with the final words on 22 of
# 22 where the 1.6 s one held only the phrase.
OPENING_REREAD_SECONDS = 0.4
# Inside a conversation, an utterance at least this long is read by Parakeet alone first: a reply needs no wake check,
# and Whisper beside it only took the processor (Parakeet ran 0.15 s alone and 0.25 s beside Whisper in the live run).
# Shorter ones keep Whisper beside Parakeet: it rates a lone word on noise as not speech (merge_wake).
ALONE_FIRST_SECONDS = 1.6
# Once an utterance is known to be addressed (the wake phrase read from its opening, or the microphone button), the
# speculative pass starts at this many 50 ms frames of quiet instead of four, so the talk model can be asked sooner
# (_begin_early_request). Nothing is said before Smart Turn ends the turn, so an early start that proves wrong is only
# a dropped call. On the 24 November run's 26 clips: at 100 ms the request's words were ready about 0.1 s sooner than at
# 200 ms, the last request of 25 turns had the settled words, and 0.16 calls were dropped per kept turn; at 50 ms, 0.05
# s sooner again for 0.96 dropped calls per kept turn and two to three passes more per turn on the processor.
REQUEST_POINT_FRAMES = 2
# Early requests a turn may start when its words change between passes ("what's the capital of" then "... of
# Australia"); each is booked, and a dropped one is closed at once. conversation.early_requests_per_turn overrides it.
EARLY_REQUESTS_PER_TURN = 3


def _to_int16(samples: Any) -> Any:
    import numpy as np

    return (np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0) * 32767).astype(np.int16)


def _write_wav(frames: list[Any], sample_rate: int) -> str:
    import numpy as np

    output_path = os.path.join(tempfile.gettempdir(), f"pilot_utterance_{os.getpid()}_{id(frames)}.wav")
    audio = np.concatenate(frames) if frames else np.zeros(0, dtype=np.int16)

    with wave.open(output_path, "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(audio.tobytes())

    return output_path


# ── Continuous Voice Listener (JARVIS Mode) ──────────────────────────


_recogniser_threads = 0
_recogniser_lock = threading.Lock()


def _recognisers_running() -> int:
    return _recogniser_threads


def _counted(function: Any, *args: Any) -> Any:
    """Run a recogniser in the calling worker thread, counted, so speculation knows when the CPU is taken."""
    global _recogniser_threads
    with _recogniser_lock:
        _recogniser_threads += 1
    try:
        return function(*args)
    finally:
        with _recogniser_lock:
            _recogniser_threads -= 1


# A speculative pass that took under this share of its audio's length is cheap to waste: then it may start at
# 100 ms of quiet instead of 200 ms (speculation_frames).
CHEAP_PASS_RTF = 0.1
# Warming the recognisers at start (ContinuousVoiceListener._warm_recognisers): each first inference is bounded, and an
# utterance captured while the models load or warm waits at most this long for them. Still not ready by then (a slow
# machine, a cold disk), it is not read and the bar asks the person to say it again (_until_warm).
WARM_STEP_SECONDS = 30.0
WHISPER_SMALLEST_FIRST = ("tiny", "base", "small", "medium", "large-v3")  # the fallback after running out of memory
WARM_WAIT_SECONDS = 20.0


class _Speculation:
    """The final pass (Parakeet and the Whisper wake check, or Whisper alone) started at a candidate end of turn.

    200 ms into a pause the recorder hands over the audio so far; the pass runs while Smart Turn and the remaining
    quiet decide whether the turn really ended. If the person carries on, the pass is cancelled and a new one starts
    at the next pause. If the turn ends at that pause, the same words are used: nothing voiced came after them.
    """

    def __init__(self, listener: ContinuousVoiceListener) -> None:
        self.listener = listener
        self.task: asyncio.Task[str] | None = None
        self.pass_id = 0  # the running pass's number in the trace (speech_trace)
        self.proof: dict[str, str] = {}  # the last pass's proof that its words are addressed (_pass_proof)

    def start(self, frames: list[Any]) -> None:
        from pilot.system import speech_trace

        self.cancel()
        # A reading of the opening does not hold the pass back: it is a single Whisper call the pass would otherwise
        # wait for at the end of the turn anyway.
        running = _recognisers_running() - int(getattr(self.listener, "_opening_threads", 0) or 0)
        if running > 0:
            # Recognisers run in threads that cannot be stopped: a pass dropped because the person carried on
            # keeps the CPU busy until it finishes. No second one starts beside it (on 4 cores two at once made
            # both several times slower); the pass then runs at the end of the turn, as without speculation.
            speech_trace.emit("speculation held back", at=time.monotonic(), recognisers=running)
            return
        rate = self.listener._recorder.sample_rate
        path = _write_wav(frames, rate)
        audio_seconds = sum(len(frame) for frame in frames) / max(1, rate)

        speculative = self.listener._transcribe_path(path, speculative=True)  # a pass that cannot start raises here
        pass_id = self.pass_id = speech_trace.next_id()
        proof: dict[str, str] = {}
        self.proof = proof

        async def timed() -> str:
            started = time.perf_counter()
            began = time.monotonic()
            speech_trace.emit("final pass started", id=pass_id, speculative=True, at=began, audio_s=audio_seconds)
            failed = True
            _pass_proof.set(proof)  # this task's own context: the pass says how its words are known to be addressed
            try:
                text = await speculative
                failed = False
            finally:
                speech_trace.emit(
                    "final pass done",
                    id=pass_id,
                    speculative=True,
                    started=began,
                    done=time.monotonic(),
                    audio_s=audio_seconds,
                    failed=failed,
                )
            self.listener.note_pass(time.perf_counter() - started, audio_seconds)
            if proof.get("addressed"):
                begin = getattr(self.listener, "_begin_early_request", None)
                if callable(begin):
                    begin(text, proof)  # the request may start now, held until the turn settles
            return text

        self.task = asyncio.ensure_future(timed())
        self.task.add_done_callback(lambda task: task.cancelled() or task.exception())

    def cancel(self) -> None:
        from pilot.system import speech_trace

        if self.task is not None:
            running = not self.task.done()
            speech_trace.emit("speculative pass dropped", id=self.pass_id, at=time.monotonic(), running=running)
            if running:
                self.task.cancel()
        self.task = None

    def take(self) -> asyncio.Task[str] | None:
        from pilot.system import speech_trace

        task, self.task = self.task, None
        if task is not None:
            speech_trace.emit("speculative pass kept", id=self.pass_id, at=time.monotonic())
        return task


class ContinuousVoiceListener:
    """Always-on microphone listener with wake word detection."""

    def __init__(
        self,
        wake_words: list[str] | None = None,
        on_command: Any | None = None,
        on_status: Any | None = None,
        workflow_control: Any | None = None,
        config: PilotConfig | None = None,
        on_partial: Any | None = None,
        on_turn_hold: Any | None = None,
        on_overheard: Any | None = None,
    ) -> None:
        self.wake_words = wake_words or [
            "hey heliox",
            "heliox",
            "hey pilot",
        ]

        self._on_command = on_command
        self._on_status = on_status
        # Async callables: a live caption of the words so far (streaming engine), and "still listening" when the
        # person pauses mid-thought (Smart Turn says the sentence isn't finished).
        self._on_partial = on_partial
        self._on_turn_hold = on_turn_hold
        # Async callable(text): something said while a conversation is open that is not addressed to Heliox as a
        # command (a promise, a date). The server lets Live check it; it never becomes a task.
        self._on_overheard = on_overheard
        # Callable() -> bool, set by the server: a task the person started is running or an approval is waiting.
        self.task_open: Any = None
        # Callable() -> float | None, set by the server: when a reply was cut off with words unsaid (the conversation
        # layer's cut_reply_at), so "what were you saying?" is taken as a follow-up shortly after.
        self.reply_cut_at: Any = None
        # Callable(addressed) -> bool, set by the server (PilotServer.warm_for_speech): open the cloud model's
        # connection now, so the reply does not pay 0.3 to 0.9 s for a new one. Called only for speech known to be
        # for Heliox ("wake", "button", "follow_up"; _warm_if_for_heliox), never awaited; it returns at once
        # (it schedules its own work) and does nothing for a local model.
        self.warm_model: Any = None
        # Set by the server (PilotServer.provisional_voice_turn / cancel_provisional_voice_turn): start the talk model
        # on the words of a candidate end of turn already known to be addressed, held until the turn settles
        # (pilot.conversation.provisional); and drop one. At most conversation.early_requests_per_turn are started per
        # utterance (_begin_early_request).
        self.early_request: Any = None  # callable(turn_id, words, addressed) -> bool
        self.cancel_early_request: Any = None  # callable(turn_id, reason) -> None
        # Set by the server (PilotServer.voice_turn_ended): callable(turn_id, words, addressed, ended) -> bool, called
        # when the turn ends on words already known to be addressed, so the hum is decided then.
        self.turn_ended: Any = None
        self._early_turn = ""  # the turn id of the early request running for the utterance being heard
        self._early_words = ""  # its words, normalised as the conversation layer compares them
        self._early_count = 0  # early requests started for this utterance (EARLY_REQUESTS_PER_TURN at most)
        self._interrupted_until = 0.0
        # When the last barge-in watcher ended, and the levels it heard of Heliox alone: the next piece of the same
        # reply starts from them (BargeInWatcher, BargeInGate.seed).
        self.barge_echo: tuple[float, list[tuple[float, float]]] | None = None
        # The microphone button addresses the next sentence whatever it says; talking over Heliox does not.
        self._button_until = 0.0
        # Heliox's last words to the person asked them something ("Which file?"): a short answer is a reply.
        self._question_until = 0.0
        # The call app the person is in a call with ("" when none), kept up to date while listening.
        self.in_call = ""
        self._call_watch_task: asyncio.Task[None] | None = None
        # Keeps the microphone open through device changes and failures (pilot.system.audio_health).
        self._capture_watch_task: asyncio.Task[None] | None = None
        self._capture_watchdog: Any = None
        self.capture_notice = ""
        self._early_wake: asyncio.Task[str] | None = None
        # The reading of the opening (_read_opening): whether it is still waiting for the processor (nothing read
        # yet), and how many of its Whisper calls are running now.
        self._opening_waiting = False
        self._opening_threads = 0
        # How long the last finished speculative passes took against their audio (CHEAP_PASS_RTF).
        self._pass_rtfs: collections.deque[float] = collections.deque(maxlen=5)
        # When speech is taken as meant for Heliox (pilot.system.addressing): the one authority.
        from pilot.system.addressing import Addressing

        self._addressing = Addressing()
        self._last_parakeet_text = ""
        self._last_wake_text = ""
        self._busy = False
        self._asr_started_at: float | None = None
        self._asr_done_at: float | None = None
        # The bench's hook: async callable(text, engine, endpoint_at, asr_started_at, asr_done_at, decision=...).
        self.on_transcript: Any = None
        # The wake phrase is read from the first 1.6 s while the person is still talking. Over 975 segments of speech
        # not addressed to Heliox it accepted 3 (all "Helix is a nice name..." read as "Heliox is a nice...") and
        # none that the whole-utterance check rejects; the vocative rule (pilot.system.addressing) turns all of them
        # down, as it does today's 7. Off, the whole utterance is checked after the turn ends, as before.
        self.early_wake_enabled = True
        # What the sound says about the microphone (pilot.system.mic_quality), judged once per device.
        from pilot.system.mic_quality import MicQuality

        self._mic_quality = MicQuality()
        self.last_wake_source = ""  # "opening" when the early reading of the opening decided, else "whole"
        self._turn_detector: Any = None
        self._streaming: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.last_transcription_engine = "whisper"
        # Optional async callable(command_text) -> bool, checked before normal
        # command dispatch — lets a paused/waiting VoiceGestureWorkflow claim
        # a "continue"/"cancel" utterance instead of it being planned as a
        # brand-new command. See VoiceGestureWorkflowEngine.handle_control_phrase.
        self._workflow_control = workflow_control
        self._running = False
        self._task: asyncio.Task[None] | None = None
        self._transcriber_warmup_task: asyncio.Task[None] | None = None
        self._turn_warmup_task: asyncio.Task[None] | None = None  # turn-taking switched on while listening
        # Set when every recogniser has run its first inference (_warm_recognisers); None before start().
        self._warmed: asyncio.Event | None = None
        # After a recogniser ran out of memory: the Whisper size used instead, and Parakeet set aside (_out_of_memory).
        self._whisper_after_memory_error = ""
        self._parakeet_out_of_memory = False
        self.warm_ms: dict[str, float] = {}
        self._command_tasks: set[asyncio.Task[None]] = set()
        self._diagnostic_waiter: asyncio.Future[dict[str, Any]] | None = None
        self._listening_for_command = False
        self._follow_up_until = 0.0
        self._wake_free_suppression_depth = 0
        self._wake_free_suppression_generation = 0
        self._heliox_quiet_since = 0.0
        self._speculation: Any = None  # the final pass started at the current utterance's candidate end
        self._heliox_started_at = 0.0  # when Heliox last began talking (monotonic)
        # (end of the last dispatched turn, its command, its dispatch number)
        self._last_turn: tuple[float, str, str] | None = None
        self._turns = 0
        # The server's withdraw_voice_turn(turn_id, joined) -> Withdrawal (status "withdrawn" | "too_late" | "unknown",
        # docs: scratchpad conv_interfaces.md (b)); None until the conversation side wires it.
        self.withdraw_turn: Any = None
        self._continuation_of: tuple[str, str, str] = ("", "", "")
        self._last_turn_word_end: float | None = None
        self._continuation_gap: float | None = None  # (command, number, own words) of the next dispatch
        self._yielded = False
        self._sample_rate = 16000

        # The daemon passes its live config instance so Settings changes take
        # effect immediately. Standalone callers retain the disk-load fallback.
        self.config = config or PilotConfig.load()
        self.last_detected_language = "en"
        self.last_transcript = ""
        self.transcripts_received = 0
        self.last_transcription_ms = 0.0
        self.last_command_pipeline_ms = 0.0
        # On-device wake-word calibration (continual-learning loop) — see
        # voice_calibration.py. Only ever a fallback tried after the fixed
        # exact-match loop below misses; the common case is untouched.
        self._wake_calibrator = WakeWordCalibrator(self.wake_words)

        # Continuous VAD-based recorder (see pilot.system.vad) — replaces
        # blind fixed-duration recording windows with natural start/stop
        # endpointing. Falls back to the legacy _record_and_transcribe()
        # fixed-duration path if sounddevice isn't installed or the input
        # stream fails to open (see start()).
        self._recorder = _ContinuousRecorder(
            sample_rate=self._sample_rate,
            energy_threshold=self.config.voice.vad_energy_threshold,
            silence_frames=max(1, int(self.config.voice.vad_silence_ms / 50)),
            max_utterance_seconds=self.config.voice.vad_max_utterance_seconds,
            preferred_device=self.config.voice.input_device,
            adaptive_threshold_enabled=self.config.voice.vad_adaptive_threshold_enabled,
        )
        self._recorder.headset_input_choices = dict(getattr(self.config.voice, "headset_input_choices", {}) or {})

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def follow_up_remaining_seconds(self) -> float:
        """Seconds left in the bounded wake-free conversation turn."""
        return max(0.0, self._follow_up_until - time.monotonic())

    def _decide_addressed(self, transcript: str, interruption: str, wake_free_allowed: bool) -> tuple[Any, Any]:
        """Ask the addressing rule (pilot.system.addressing) about one utterance. Returns (Decision, Heard)."""
        from pilot.system.addressing import Decision, Heard

        joined = self._continuation(transcript)
        if joined is not None:
            self._addressing._addressed()
            if self.withdraw_turn is not None:
                return joined, None  # the server withdraws the first half and runs the joined sentence
            # No server call to withdraw the first half, which may already have run: the new words alone, judged
            # like a follow-up right after the turn they continue (as for "unknown"). Never a cut-off "Stop".
            self._continuation_of = ("", "", "")
            self._addressing.heliox_finished()
            wake_free_allowed, interruption = True, ""

        rule = self._addressing
        try:
            rule.task_open = bool(self.task_open and self.task_open())
        except Exception:
            rule.task_open = False
        try:
            rule.language = voice_words.voice_language(str(self.config.voice.language))
        except Exception:
            rule.language = "en"
        from pilot.system.addressing import hand_about_me

        hand_about_me(rule, self.config)
        try:
            cut = self.reply_cut_at() if self.reply_cut_at else None
            rule.reply_cut_at = float(cut) if cut is not None else None
        except Exception:
            rule.reply_cut_at = None
        recorder = self._recorder
        voiced = getattr(recorder, "last_voiced_seconds", None)
        ended = getattr(recorder, "last_turn_ended_at", None)
        started = getattr(recorder, "speech_started_at", None)
        now = time.monotonic()
        text = self._canonical_wake(transcript)
        if not wake_free_allowed and not interruption and self._began_as_heliox_stopped(started, ended):
            # The person began just as Heliox fell silent (in the gap after a piece, where Heliox ends its reply when
            # it hears them) and went on well after: no next piece played for a barge-in to stop, but it is the
            # person talking over the reply, read as any interruption (addressing._interruption).
            interruption = "barge_in"
        heard = Heard(
            text=text,
            started=started if isinstance(started, float) else now,
            ended=ended if isinstance(ended, float) else now,
            voiced_seconds=voiced if isinstance(voiced, float) else 0.0,
            other_text=getattr(self, "_last_parakeet_text", ""),
            wake_text=self._canonical_wake(getattr(self, "_last_wake_text", "")),
            by_button=interruption == "button",
            heliox_was_speaking=interruption == "barge_in",
            in_call=bool(self.in_call),
        )
        if not wake_free_allowed and not interruption:
            # Heard while Heliox was talking and nobody talked over it: possibly Heliox's own voice. Only the wake
            # phrase counts, as before.
            from pilot.system.addressing import vocative_wake

            wake = vocative_wake(heard.wake_text or heard.text, heard.other_text)
            if wake is None:
                return Decision(False, why="heard while Heliox was talking"), heard
        decision = rule.decide(heard)
        if decision.act and decision.why == "wake":
            self._wake_calibrator.confirm_pending_if_followed_by_hit()
        elif not decision.act and self.config.adaptive_calibration.voice_wake_word_enabled:
            # A near-miss of the wake phrase that did not count is remembered: if a real "Hey Heliox" follows, the
            # calibrator learns how this person's voice is heard (voice_calibration.py).
            near_miss = self._wake_calibrator.check_near_miss(text.casefold())
            if isinstance(near_miss, str) and near_miss:
                self._wake_calibrator.record_pending(near_miss)
        self._wake_calibrator.tick()
        return decision, heard

    def _whisper_model(self) -> str:
        """The Whisper size to load: the configured one, or another that is on this computer
        (model_presence.usable_whisper_model)."""
        from pilot.system.model_presence import usable_whisper_model

        if self._whisper_after_memory_error:
            return self._whisper_after_memory_error
        configured = str(self.config.voice.whisper_model)
        try:
            return usable_whisper_model(configured)
        except Exception:
            return configured

    def _smallest_whisper_present(self, other_than: str) -> str:
        """The smallest Whisper size on this computer other than ``other_than``, or ""."""
        from pilot.system.model_presence import whisper_present

        for size in WHISPER_SMALLEST_FIRST:
            if size != other_than:
                try:
                    if whisper_present(size):
                        return size
                except Exception:
                    continue
        return ""

    def _out_of_memory(self, recogniser: str, fallback: str) -> None:
        """A recogniser ran out of memory: say so once on the bar and in health (capture_notice: hears is a fault with
        this sentence), naming what Heliox listens with now."""
        if fallback:
            message = (
                f"There isn't enough free memory for {recogniser}, so Heliox listens with {fallback} for now. "
                "Closing some programs frees it."
            )
        else:
            message = (
                f"There isn't enough free memory for {recogniser}, and no smaller recogniser is on this computer, so "
                "Heliox can't hear you right now. Closing some programs frees it."
            )
        logger.warning("Voice: %s ran out of memory; %s", recogniser, fallback or "nothing smaller to use")
        if message == self.capture_notice:
            return
        self.capture_notice = message
        if self._on_status:
            self._schedule(self._on_status, "recogniser_out_of_memory", {"message": message})

    def _continuation(self, transcript: str) -> Any:
        """The Decision for an utterance that finishes the last dispatched turn ("remind me to | call the bank
        tomorrow"), or None. A stop word is not a continuation: it stops Heliox as always."""
        from pilot.conversation.withheld import left_out
        from pilot.system.addressing import CONTROL, Decision, vocative_wake

        yielded, self._yielded = self._yielded, False
        started = getattr(self._recorder, "speech_started_at", None)
        if not (yielded or self.continuation_due(started)) or self._last_turn is None or self.in_call:
            return None
        text = transcript.strip()
        if not text or looks_hallucinated(text) or CONTROL.match(text.lstrip(" ,.").casefold()):
            return None
        wake = vocative_wake(text)
        if wake is not None:
            return None  # "Hey Heliox, ..." again: a new request, judged as one
        _ended, previous, number = self._last_turn
        self._last_turn = None  # one continuation per turn
        rest = text.strip(" \t,.:;!?-")
        # "my PIN is | 4471": neither half names a secret and holds it, the whole sentence does. Joined first, so
        # its value is known when the rest is read alone.
        joined = left_out(f"{previous.rstrip(' .,;:')} {rest[:1].lower() + rest[1:]}".strip())
        rest = left_out(rest)
        self._continuation_of = (previous, number, rest)
        word_end = self._last_turn_word_end
        self._continuation_gap = (
            round(started - word_end, 3) if isinstance(started, float) and isinstance(word_end, float) else None
        )
        return Decision(True, joined, "continuation")

    def _canonical_wake(self, text: str) -> str:
        """A configured wake phrase other than the name ("hey pilot") or a variant the person's own voice taught
        the calibrator, at the very start, written as "Hey Heliox" so one rule judges it."""
        if not text:
            return text
        folded = text.casefold().lstrip()
        offset = len(text) - len(text.lstrip())
        for phrase in sorted(self.wake_words, key=len, reverse=True):
            if "heliox" in phrase or not folded.startswith(phrase):
                continue
            after = folded[len(phrase) : len(phrase) + 1]
            if not after or not after.isalnum():
                return "Hey Heliox" + text[offset + len(phrase) :]
        if self.config.adaptive_calibration.voice_wake_word_enabled:
            # Compared word by word, so "Hey, Helios! Open my mail" matches the taught "hey helios".
            words = list(re.finditer(r"[A-Za-z']+", text[offset:]))
            spoken = [w.group(0).lower() for w in words]
            for variant in self._wake_calibrator.promoted():
                wanted = variant.split()
                if wanted and spoken[: len(wanted)] == wanted:
                    return "Hey Heliox" + text[offset + words[len(wanted) - 1].end() :]
        return text

    def _overheard_ok(self, decision: Any) -> bool:
        """Overheard speech goes to Live only while a conversation was open (marked not addressed there)."""
        return decision.why.startswith(("follow-up", "began while", "heard while", "talk", "too long"))

    def _began_as_heliox_stopped(self, started: Any, ended: Any) -> bool:
        """The utterance's voice began at most STRADDLE_SECONDS before Heliox's voice last stopped, Heliox is silent
        now, and the voice went on at least PAST_HELIOX_SECONDS after it stopped. Heliox's own echo ends with its
        voice; the person's words go on."""
        if self._wake_free_suppression_depth or not isinstance(started, float) or not isinstance(ended, float):
            return False
        quiet = self._heliox_quiet_since
        return 0.0 <= quiet - started <= STRADDLE_SECONDS and ended - quiet >= PAST_HELIOX_SECONDS

    @staticmethod
    def _addressed_kind(decision: Any) -> str:
        if decision.say_sorry:
            return "doubtful_follow_up"
        if decision.why in {"wake", "button", "continuation"}:
            return decision.why
        if decision.why == "live reply":
            return "live_reply"
        return "follow_up"

    async def _report_transcript(self, text: str, decision: Any) -> None:
        """The bench's on_transcript hook: every utterance turned into words, addressed or not."""
        callback = self.on_transcript
        if callback is None:
            return
        recorder = self._recorder
        try:
            await callback(
                text,
                self.last_transcription_engine,
                getattr(recorder, "last_endpoint_at", None),
                self._asr_started_at,
                self._asr_done_at,
                decision={
                    "act": bool(decision and (decision.act or decision.say_sorry)),
                    "why": getattr(decision, "why", ""),
                },
            )
        except Exception:
            logger.debug("on_transcript callback failed", exc_info=True)

    async def _final_words(self, **kwargs: Any) -> str:
        """The recogniser's final words for one utterance (``_record_and_transcribe``), with any secret said aloud
        already taken out (pilot.conversation.withheld.left_out): from here on, every log line, notice to the window,
        the bench's transcript hook, Live, the server and any model see only "[left out: a PIN]". The live captions
        before this point (on_partial) are only shown, never logged or kept."""
        from pilot.conversation.withheld import left_out

        text = await self._record_and_transcribe(**kwargs)
        return left_out(text) if isinstance(text, str) and text else text

    def note_live_spoke(self) -> None:
        """Heliox Live finished a spoken remark (pilot.personal.wiring.live_speak): for a few seconds its own replies
        ("why?", "not now", "fix it") are taken without the wake phrase, with no conversation open, and open nothing
        (pilot.system.addressing, LIVE_REPLY_SECONDS). Live is loaded by then, so its reply test is imported here."""
        rule = self._addressing
        if rule.live_reply is None:
            try:
                from pilot.live.engine import is_live_reply

                rule.live_reply = is_live_reply
            except Exception:
                logger.debug("Live's reply list is not available", exc_info=True)
                return
        rule.live_spoke()

    def note_not_understood(self) -> None:
        """The conversation layer could not understand the last turn (it said "Sorry?" or nothing): the follow-up
        window closes instead of being re-armed by that "Sorry?", and the wake phrase is needed again."""
        self._addressing.note_not_understood()

    @property
    def busy(self) -> bool:
        """An utterance is being recognised, decided or acted on (the bench waits on this instead of timers)."""
        return self._busy or bool(self._command_tasks)

    def arm_follow_up_window(self, seconds: float | None = None, *, asked: bool = False) -> bool:
        """Heliox has finished speaking: in an open conversation the next utterance may omit the wake phrase for a
        few seconds (pilot.system.addressing). Returns whether a window opened; after speech nobody asked for (a
        reminder, a Live card) none does.

        The server calls this only after Heliox has finished speaking, which
        avoids treating TTS echo as user intent.
        """
        configured = self.config.voice.follow_up_window_seconds if seconds is None else seconds
        duration = max(0.0, min(float(configured), 120.0))
        rule = self._addressing
        rule.follow_up_seconds = duration
        rule.heliox_finished(asked=asked)
        if duration and rule.conversation_open and rule.heliox_ended_at is not None:
            self._follow_up_until = rule.heliox_ended_at + duration
            self._question_until = self._follow_up_until if asked else 0.0
        else:
            self._follow_up_until = self._question_until = 0.0
        return self._follow_up_until > 0

    def clear_follow_up_window(self) -> None:
        self._follow_up_until = 0.0
        self._question_until = 0.0
        self._addressing.close("cleared")

    @property
    def addressing(self) -> Any:
        """The addressing rule this listener decides with (read-only use: its overheard_since_heliox count)."""
        return self._addressing

    @property
    def question_open(self) -> bool:
        """Heliox asked the person something and is still waiting for the answer."""
        return time.monotonic() < self._question_until

    def conversation_open(self) -> bool:
        """The person is talking with Heliox (pilot.system.addressing): they addressed it in the last 20 s and Heliox
        has just answered, or a task they started is running, or an approval is waiting."""
        try:
            self._addressing.task_open = bool(self.task_open and self.task_open())
        except Exception:
            self._addressing.task_open = False
        return self._addressing.conversation_open and (
            self._addressing.task_open or self.follow_up_remaining_seconds > 0
        )

    def note_interruption(self, seconds: float = 12.0, *, by_button: bool = False) -> None:
        """The person talked over Heliox, or pressed the microphone button. After the button the next sentence
        is for Heliox whatever it says; talking over Heliox stops its voice, and what was said counts only when
        it is a reply (see should_act_on_follow_up)."""
        self._interrupted_until = time.monotonic() + seconds
        self._button_until = self._interrupted_until if by_button else 0.0

    def continuation_due(self, started: float | None) -> bool:
        """Speech that began at ``started`` goes on with the turn just dispatched: it began within
        CONTINUATION_SECONDS of that turn's end, and Heliox, if talking, began after that end and at most
        JUST_BEGUN_SECONDS before (it came in too early). Heliox talking for longer: the cut-off rule applies."""
        last = self._last_turn
        if last is None or not isinstance(started, float):
            return False
        ended = last[0]
        if not 0.0 <= started - ended <= CONTINUATION_SECONDS:
            return False
        if self._wake_free_suppression_depth == 0:
            return True
        return ended <= self._heliox_started_at and started - self._heliox_started_at <= JUST_BEGUN_SECONDS

    def note_yield(self) -> None:
        """Heliox stopped its voice for a continuation: the next utterance is joined, never taken as "stop"."""
        self._yielded = True

    def end_interruption(self) -> None:
        self._interrupted_until = 0.0
        self._button_until = 0.0

    def _final_pass_status(self) -> dict[str, Any]:
        """Which recogniser's words are acted on, and why Parakeet is not in use when it was chosen."""
        chosen = getattr(self.config.voice, "final_pass", "whisper")
        if chosen != "parakeet":
            return {"final_pass": chosen, "final_pass_notice": ""}
        from pilot.config import DATA_DIR
        from pilot.system.parakeet_asr import missing_files, model_dir

        folder = model_dir(getattr(self.config.voice, "parakeet_model_dir", ""), DATA_DIR)
        missing = missing_files(folder)
        if missing:
            return {
                "final_pass": "whisper",
                "final_pass_notice": f"Parakeet model not found in {folder} (missing {', '.join(missing)}); "
                "using Whisper. Download it in Settings, Voice.",
            }
        loaded = getattr(self, "_parakeet_transcriber", None)
        error = getattr(loaded, "error", "") if loaded is not None else ""
        return {"final_pass": "whisper" if error else "parakeet", "final_pass_notice": error}

    def _final_pass_available(self) -> bool:
        """Whether a local Whisper is installed to check the fast recogniser's words."""
        import importlib.util

        return any(importlib.util.find_spec(name) for name in ("faster_whisper", "whisper"))

    def _addressed(self) -> bool:
        """Whether this utterance was addressed by an interruption or the microphone button: it is still inside
        the window, or it started inside it (a sentence begun at 9 s of a 10 s window ends after it)."""
        until = self._interrupted_until
        started = getattr(self._recorder, "speech_started_at", None)
        return time.monotonic() < until or (isinstance(started, float) and until > 0 and started <= until)

    def _cutting_off(self, final: bool = False) -> bool:
        """The utterance began while Heliox was talking (not after the button) and is still, or ended, short enough
        to be a cut-off: its words are not shown as what the person said."""
        if not self._addressed() or self._button_until:
            return False
        if self._yielded or self.continuation_due(getattr(self._recorder, "speech_started_at", None)):
            return False  # the words are needed: they finish the sentence Heliox answered too soon
        if final:
            return self._is_short_cut_off()
        started = getattr(self._recorder, "speech_started_at", None)
        return not isinstance(started, float) or time.monotonic() - started <= SHORT_CUT_OFF_SECONDS

    def _caption(self, text: str) -> None:
        if self._on_partial and not self._cutting_off():
            self._schedule(self._on_partial, text)

    def _is_short_cut_off(self) -> bool:
        voiced = getattr(self._recorder, "last_voiced_seconds", None)
        return isinstance(voiced, float) and voiced <= SHORT_CUT_OFF_SECONDS

    def _take_interruption(self) -> str:
        """ "button", "barge_in" or "" for the utterance just heard; the window closes either way."""
        kind = ("button" if self._button_until else "barge_in") if self._addressed() else ""
        self.end_interruption()
        return kind

    async def wait_for_floor(self, max_seconds: float = 8.0, quiet_seconds: float = 0.35) -> float:
        """Wait while the person is still talking, so Heliox does not start over them. Returns seconds waited.

        Talking means mid-utterance, or voice in the microphone in the last ``quiet_seconds``: the end of a turn
        can come at a short pause ("...the twelfth of November | at ten"), and the tail is still theirs."""
        started = time.monotonic()
        while time.monotonic() - started < max_seconds:
            recent = time.time() - float(getattr(self._recorder, "last_above_threshold_at", 0.0) or 0.0)
            if not self.user_is_speaking and recent >= quiet_seconds:
                break
            await asyncio.sleep(0.05)
        return time.monotonic() - started

    def suppress_wake_free_commands(self) -> None:
        """Block wake-free routing while Heliox is speaking.

        Wake-word barge-in remains available. Incrementing the generation also
        invalidates an utterance whose capture overlapped TTS, even if speech
        finished before transcription returned.
        """
        if self._wake_free_suppression_depth == 0:
            self._heliox_started_at = time.monotonic()
        self._wake_free_suppression_depth += 1
        self._wake_free_suppression_generation += 1

    def resume_wake_free_commands(self) -> None:
        self._wake_free_suppression_depth = max(0, self._wake_free_suppression_depth - 1)
        if self._wake_free_suppression_depth == 0:
            # A voice just cut off is still heard until the device has played what it held.
            self._heliox_quiet_since = time.monotonic() + _output_line.still_heard_for()

    def _began_after_heliox_spoke(self) -> bool:
        """The utterance's speech started once Heliox had stopped talking, so it is the person, not its echo."""
        started = getattr(self._recorder, "speech_started_at", None)
        return isinstance(started, float) and started >= self._heliox_quiet_since

    @property
    def user_is_speaking(self) -> bool:
        """Whether the person is mid-utterance right now, from the continuous VAD."""
        return bool(self._running and getattr(self._recorder, "user_is_speaking", False))

    async def start(self) -> str:
        if self._running:
            return "Voice listener is already running."

        self._running = True
        recorder_active = self._recorder.start()
        if not recorder_active:
            self._running = False
            detail = self._recorder.last_error or "No usable microphone input is available."
            logger.error("Continuous voice listener could not start: %s", detail)
            return f"Voice listener could not start: {detail}"

        if not await self._recorder.wait_until_receiving():
            self._running = False
            self._recorder.last_error = (
                f"Microphone '{self._recorder.input_device_name or 'selected input'}' opened "
                "but delivered no audio. Connect or choose an active input in Settings."
            )
            detail = self._recorder.last_error
            self._recorder.stop()
            logger.warning("Continuous voice listener could not start: %s", detail)
            return f"Voice listener could not start: {detail}"

        # The recognisers' process: whether it stopped here before is read off the loop (a file and package versions).
        hearing = asr_process.recognisers()
        stopped = (await asyncio.to_thread(hearing.status))["stopped"]
        hearing.on_stop = self._recognisers_stopped
        self._loop = asyncio.get_running_loop()  # before the first notice: _schedule sends nothing without it
        self._recogniser_missing_said = False
        self._note_recogniser_missing()  # listening starts anyway: the voice bar says what is missing
        self._warmed = asyncio.Event()
        if stopped:
            self._say_recognisers_stopped(hearing.status(), new=False)  # not tried again until the person asks
        elif self._on_status:
            # Listening has started, but the recognisers are warming: the voice bar says so until "hearing_ready".
            self._schedule(self._on_status, "hearing_loading", {"message": "Getting ready to listen…"})
        self._task = asyncio.create_task(self._listen_loop())
        self._transcriber_warmup_task = asyncio.create_task(self._warm_transcriber())
        self._call_watch_task = asyncio.create_task(self._watch_calls())
        self._capture_watch_task = asyncio.create_task(self._watch_capture())

        logger.info(
            "Continuous voice listener started (wake words: %s, vad_recorder=%s)",
            self.wake_words,
            recorder_active,
        )

        return f"Voice listener started. Say '{self.wake_words[0]}' to activate."

    def _recognisers_stopped(self, status: dict[str, Any]) -> None:
        """The recognisers' process ended by itself (asr_process, any thread)."""
        loop = self._loop
        if loop is not None and not loop.is_closed():
            with contextlib.suppress(RuntimeError):  # the loop closed meanwhile
                loop.call_soon_threadsafe(self._on_recognisers_stopped, status)

    def _on_recognisers_stopped(self, status: dict[str, Any]) -> None:
        """Started again once, with the bar saying so; stopped for good, the person is told once."""
        if not self._running:
            return
        if status["again"]:
            self._warm_again(asr_process.RESTARTING_MESSAGE)
        else:
            self._say_recognisers_stopped(status, new=True)

    def _warm_again(self, message: str) -> None:
        """Load and warm every recogniser in the new process; what is said meanwhile waits for it (_until_warm). A
        warm-up under way sees the stop itself (_warm_transcriber)."""
        if self._on_status:
            self._schedule(self._on_status, "hearing_loading", {"message": message})
        if self._transcriber_warmup_task is None or self._transcriber_warmup_task.done():
            self._warmed = asyncio.Event()
            self._transcriber_warmup_task = asyncio.create_task(self._warm_transcriber())

    def _say_recognisers_stopped(self, status: dict[str, Any], *, new: bool) -> None:
        """``new``: it stopped just now, so it may be said aloud too; else the window alone shows it."""
        logger.warning("Voice: %s %s", status["message"], status["detail"])
        if self._on_status:
            told = {key: status[key] for key in ("message", "detail", "advice")}
            self._schedule(self._on_status, "recogniser_stopped", {**told, "new": new})

    def try_recognisers_again(self) -> None:
        """The person asked: load them once more (asr_process: stopped again, they stay stopped)."""
        if self._running:
            self._warm_again("Getting ready to listen…")

    def _sentence_lost(self, stops: int) -> bool:
        """The recognisers stopped while this sentence was being read, and are starting again."""
        hearing = asr_process.recognisers()
        return hearing.stops != stops and not hearing.status()["stopped"]

    def _schedule(self, callback: Any, *args: Any) -> None:
        """Run an async callback on the listener's loop, from any thread."""
        loop = self._loop
        if callback is None or loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(lambda: asyncio.ensure_future(callback(*args)))

    def note_pass(self, seconds: float, audio_seconds: float) -> None:
        """A speculative pass finished: its time against its audio decides how early the next one may start."""
        if audio_seconds > 0.3:
            self._pass_rtfs.append(seconds / audio_seconds)

    def speculation_frames(self) -> int:
        """Frames of quiet before the speculative pass starts: 2 (100 ms) when the last passes ran well under real
        time, so one wasted when the person carries on costs little; else 4 (200 ms). Over the bench's replay corpus
        100 ms made 1652 wasted passes against 410 at 200 ms (994 utterances), about 0.2 s of CPU each plus 0.2 s
        per second of audio on this laptop's CPU, so a slow machine keeps 200 ms."""
        if len(self._pass_rtfs) >= 3 and statistics.median(self._pass_rtfs) < CHEAP_PASS_RTF:
            return 2
        return 4

    def _configure_turn_taking(self) -> Any:
        """Point the recorder at the turn detector and streaming recognizer the settings ask for.

        Returns the streaming transcriber for this utterance, or None to use Whisper."""
        voice = self.config.voice
        recorder = self._recorder
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        smart = getattr(voice, "turn_detection", "smart_turn") == "smart_turn"
        wants_streaming = voice.transcription_engine == "streaming"
        if (smart and self._turn_detector is None) or (wants_streaming and self._streaming is None):
            # Turned on while listening: load in the background and use the plain path until it is ready.
            self._schedule(self._start_turn_warmup)
        recorder.turn_detector = (
            self._turn_detector if smart and self._turn_detector is not None and self._turn_detector.ready else None
        )
        recorder.turn_hold_frames = max(1, int(getattr(voice, "turn_hold_ms", 2500.0) / recorder.frame_ms))
        recorder.speculate_frames = self.speculation_frames()
        self._request_point_if_addressed()  # after the microphone button: sooner from the start
        recorder.on_hold = (lambda: self._schedule(self._on_turn_hold)) if self._on_turn_hold else None
        streaming = self._streaming if voice.transcription_engine == "streaming" else None
        if streaming is not None and streaming.ready:
            streaming.on_partial = self._caption if self._on_partial else None
            recorder.stream_sink = streaming
            recorder.complete_hint = lambda: is_short_decision(streaming.partial())
            recorder.complete_hint_frames = 2 * recorder.short_answer_frames
            return streaming
        recorder.stream_sink = None
        # No fast recogniser: while Heliox waits on a yes or no (an approval, its own question), the speculative pass's
        # words end a short answer's turn instead of Smart Turn's 2 s hold.
        recorder.complete_hint = self._short_answer_heard
        recorder.complete_hint_frames = max(2 * recorder.short_answer_frames, recorder.turn_hold_frames)
        return None

    def _short_answer_heard(self) -> bool:
        """Heliox is waiting on a decision (an approval or a question of its own) and the speculative pass read the
        utterance so far as a whole short answer: "No.", "Yes.", "Stop.", "Cancel.". A spoken "yes" still never
        approves anything; it only ends the turn sooner."""
        try:
            due = self.question_open or bool(self.task_open and self.task_open())
        except Exception:
            due = False
        speculation = getattr(self, "_speculation", None)
        task = getattr(speculation, "task", None)
        if not due or task is None or not task.done() or task.cancelled() or task.exception() is not None:
            return False
        text = str(task.result() or "").strip()
        language = voice_words.voice_language(str(getattr(self.config.voice, "language", "en")))
        return bool(text) and (
            is_short_decision(text) or is_safe_fast_phrase(text) or voice_words.is_control_word(text, language)
        )

    async def _start_turn_warmup(self) -> None:
        if self._running and (self._turn_warmup_task is None or self._turn_warmup_task.done()):
            self._turn_warmup_task = asyncio.create_task(self._warm_turn_taking_quietly())

    async def _warm_turn_taking_quietly(self) -> None:
        try:
            await self._warm_turn_taking()
        except Exception as error:  # the plain path goes on without it
            logger.warning("Turn taking could not be loaded: %s", error)

    async def _warm_turn_taking(self) -> None:
        """Load Smart Turn and, when chosen, the streaming recognizer before the first utterance."""
        from pilot.system.streaming_asr import StreamingTranscriber

        self._loop = asyncio.get_running_loop()
        voice = self.config.voice
        if getattr(voice, "turn_detection", "smart_turn") == "smart_turn":
            if self._turn_detector is None:
                self._turn_detector = asr_process.TurnDetector()
            if not self._turn_detector.ready:
                await asyncio.to_thread(self._turn_detector.load)
        if voice.transcription_engine == "streaming":
            if self._streaming is None:
                self._streaming = StreamingTranscriber()
            if not self._streaming.ready:
                await asyncio.to_thread(self._streaming.load)

    async def _watch_calls(self, every_seconds: float = 2.0) -> None:
        """Keep ``in_call`` current and say so in the voice bar when it changes."""
        from pilot.system.call_detection import current_call

        while self._running:
            app = ""
            if getattr(self.config.voice, "quiet_in_calls", True):
                try:
                    app = await asyncio.to_thread(current_call)
                except Exception:
                    logger.debug("Call detection failed", exc_info=True)
            if app != self.in_call:
                self.in_call = app
                if app:
                    logger.info("In a call (%s): Heliox stays quiet and does not take speech as addressed to it", app)
                if self._on_status:
                    try:
                        if app:
                            await self._on_status("in_call", {"app": app, "message": "Quiet while you're in a call"})
                        else:
                            await self._on_status("call_ended", {})
                    except Exception:
                        logger.debug("Call status callback failed", exc_info=True)
            await asyncio.sleep(every_seconds)

    async def _watch_capture(self, every_seconds: float = 1.0) -> None:
        """Reopen the microphone when it fails, stalls, goes silent or the default device changes, and say so."""
        from pilot.system.audio_health import (
            CaptureState,
            CaptureWatchdog,
            chosen_microphone_present,
            default_microphone_identity,
            default_speaker_name,
            listening_on,
        )

        recorder = self._recorder
        configured = str(getattr(recorder, "preferred_device", "auto") or "auto").strip()
        auto = configured.casefold() in {"", "auto"}
        # The device probes read the system default live on all three systems (WASAPI, CoreAudio, PulseAudio or
        # PipeWire through soundcard) and answer "" when they cannot tell, which turns the default checks off.
        live_devices = True

        async def default_mic() -> tuple[str, str]:
            """(identifier, name): compared by identifier, so two microphones of one model are told apart."""
            return await asyncio.to_thread(default_microphone_identity) if live_devices else ("", "")

        watchdog = self._capture_watchdog = CaptureWatchdog()
        key, name = await default_mic()
        watchdog.opened(name, recorder.last_error, key)
        permission_checked_at = -1e9
        held = ""  # said: the driver does not let go of the microphone; the tries go on without a word until it does
        await self._check_microphone_permission()  # macOS: a refused permission is said at once, not after 30 s
        while self._running:
            await asyncio.sleep(every_seconds)
            if not self._running:
                return
            generation = int(getattr(recorder, "reopen_generation", 0))
            fallback = bool(recorder.using_fallback_input)
            key, name = await default_mic()
            # With "auto" this can still be a microphone the person chose to use instead of a headset.
            chosen = str(getattr(recorder, "chosen_device", configured) or "auto")
            chosen_pulse = chosen.startswith("pulse::")
            present: bool | None = None
            if chosen.casefold() != "auto" and (fallback or chosen_pulse):
                present = await asyncio.to_thread(chosen_microphone_present, chosen)
            state = CaptureState(
                frames=int(recorder.frames_received),
                error=str(recorder.last_error or ""),
                zero_seconds=float(recorder.zero_seconds),
                active=bool(recorder.is_active),
                default_name=name,
                default_key=key,
                auto=auto,
                configured_available=bool(fallback and present),
                using_fallback=fallback,
                # PulseAudio and PipeWire move a stream whose source is unplugged to another one without an error.
                configured_gone=chosen_pulse and not fallback and present is False,
            )
            reopened_since = getattr(recorder, "reopened_since", None)
            if callable(reopened_since) and reopened_since(generation):
                continue  # a reopen ran meanwhile: its own close is not "the stream closed"; look again next second
            if (
                state.zero_seconds >= 2.0
                and not self.capture_notice
                and time.monotonic() - permission_checked_at >= 10.0
            ):
                # Pure zeros from the start of listening is also what a refused macOS permission looks like.
                permission_checked_at = time.monotonic()
                await self._check_microphone_permission()
            recovered = watchdog.recovered(state)
            decision = watchdog.check(state)
            if recovered and decision.action != "reopen":  # not of a microphone this same look is about to leave
                self.capture_notice = ""
                logger.info("Microphone working again (%s)", recorder.input_device_name)
                await self._capture_status("microphone_recovered", "", listening_on(recorder.input_device_name))
            if decision.action == "notice":
                self.capture_notice = decision.message
                logger.warning("Microphone: %s", decision.message)
                await self._capture_status("microphone_problem", decision.reason, decision.message)
            elif decision.action == "reopen":
                if not (held and not_released("microphone")):
                    held = ""
                    self.capture_notice = decision.message
                    logger.warning("Microphone: %s", decision.message)
                    await self._capture_status("microphone_problem", decision.reason, decision.message)
                try:
                    opened = await asyncio.to_thread(recorder.reopen)
                except Exception as error:
                    recorder.last_error = str(error)
                    opened = False
                if opened:
                    key, name = await default_mic()
                    watchdog.reopen_succeeded(name, recorder.last_error, key)
                    self._mic_quality.reset()  # possibly another microphone: judge it afresh
                else:
                    watchdog.reopen_failed()
                    logger.warning("Microphone could not be reopened: %s", recorder.last_error or "no device")
                    stuck = not_released("microphone")
                    if stuck and not held:
                        held = self.capture_notice = stuck
                        await self._capture_status("microphone_problem", "not_released", stuck)
            if live_devices:
                # The speakers too: follow a new default output (headphones unplugged) while Heliox is not talking.
                speaker = await asyncio.to_thread(default_speaker_name)
                if await asyncio.to_thread(_output_line.check_device, speaker):
                    await self._capture_status("speaker_changed", "", _output_line.notice)

    async def _check_microphone_permission(self) -> bool:
        """On macOS, say at once when the microphone permission was refused or not yet granted (it never prompts).
        Returns True when it reported a problem; elsewhere the check answers "cannot tell" and nothing is said."""
        try:
            from pilot.system.macos_permissions import PermissionState, microphone_state, report

            state = await asyncio.to_thread(microphone_state)
        except Exception:
            logger.debug("Microphone permission check failed", exc_info=True)
            return False
        if state not in (PermissionState.DENIED, PermissionState.NOT_ASKED):
            return False
        message = report("microphone", state).message
        if message and message != self.capture_notice:
            self.capture_notice = message
            if self._capture_watchdog is not None:
                self._capture_watchdog.report_problem("permission")
            logger.warning("Microphone: %s", message)
            await self._capture_status("microphone_problem", "permission", message)
        return True

    async def _capture_status(self, status: str, reason: str, message: str) -> None:
        if not self._on_status:
            return
        try:
            await self._on_status(status, {"reason": reason, "message": message})
        except Exception:
            logger.debug("Microphone status callback failed", exc_info=True)

    async def _warm_transcriber(self) -> None:
        """Load and warm the recognisers before the first utterance; once more when their process ended meanwhile and
        may start again."""
        hearing = asr_process.recognisers()
        try:
            while True:
                stops = hearing.stops
                await self._load_and_warm()
                if hearing.stops == stops or hearing.status()["stopped"]:
                    break
        finally:
            self._mark_warm()

    async def _load_and_warm(self) -> None:
        started = time.perf_counter()
        try:
            await self._warm_turn_taking()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.info("Turn-taking models unavailable: %s", error)
        try:
            if self.config.voice.transcription_engine in {"auto", "faster_whisper", "streaming"}:
                await asyncio.to_thread(_get_faster_whisper_model, self._whisper_model())
            else:
                await asyncio.to_thread(_get_whisper_model, self._whisper_model())
            parakeet = self._parakeet()
            if parakeet is not None:
                await asyncio.to_thread(parakeet.load)  # about 4 s; otherwise the first sentence pays for it
            logger.info(
                "Voice recognizer warmup completed (model=%s, duration_ms=%.0f)",
                self._whisper_model(),
                (time.perf_counter() - started) * 1000,
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # Normal transcription retains its Windows fallback path.
            logger.warning("Voice recognizer warmup unavailable: %s", error)
        await self._warm_recognisers()

    def _mark_warm(self) -> None:
        if self._warmed is not None and not self._warmed.is_set():
            self._warmed.set()
            if self._on_status and not asr_process.recognisers().status()["stopped"]:
                self._schedule(self._on_status, "hearing_ready", {})

    async def _warm_recognisers(self) -> dict[str, float]:
        """One real inference on a second of near-silence in each recogniser this listener will use, off the event
        loop, each bounded by WARM_STEP_SECONDS. Loaded models are slow on their first call (measured on the
        owner's CPU, 13 November: Whisper's wake check 5.0 and 4.8 s against a later median of 0.19 s, and the
        first utterance of both runs lost; the streaming decode 0.91 s against 0.017; Parakeet 0.41 against 0.17).
        Returns each one's time in ms; a step that fails or runs out of time is logged and skipped."""
        import numpy as np

        timings: dict[str, float] = {}
        quiet = (np.random.default_rng(0).normal(0, 30, 16000)).astype(np.int16)  # a second of room hush
        path = _write_wav([quiet], 16000)

        async def step(name: str, call: Any) -> None:
            begun = time.perf_counter()
            try:
                await bounded(call(), timeout=WARM_STEP_SECONDS)
                timings[name] = round((time.perf_counter() - begun) * 1000)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.info("Warming %s failed or took too long: %s", name, error)

        try:
            if self.config.voice.transcription_engine in {"auto", "faster_whisper", "streaming"}:
                await step("whisper", lambda: _transcribe_faster_whisper(path, "en", self._whisper_model()))
            parakeet = self._parakeet()
            if parakeet is not None:
                samples = quiet.astype(np.float32) / 32768.0
                await step("parakeet", lambda: asyncio.to_thread(_counted, parakeet.transcribe, samples))
            streaming = self._streaming
            if streaming is not None and streaming.ready:
                await step("streaming", lambda: asyncio.to_thread(streaming.warm))
            detector = self._turn_detector
            if detector is not None and detector.ready:
                await step("smart_turn", lambda: asyncio.to_thread(detector.probability, np.concatenate([quiet] * 2)))
        finally:
            with contextlib.suppress(OSError):
                os.unlink(path)
        self.warm_ms = timings
        logger.info("Recognisers warmed with a first inference (ms): %s", timings)
        return timings

    async def _until_warm(self) -> bool:
        """An utterance captured while the recognisers are still loading or warming waits for them, at most
        WARM_WAIT_SECONDS. True when they are ready (it is read then); False when they are still not ready, and the
        utterance is not read: the person hears nothing acted on and the bar asks them to say it again
        (_not_heard_yet). A sentence more than WARM_WAIT_SECONDS old, read once the voice is finally ready, could act
        on something the person has since repeated, changed or given up on."""
        event = self._warmed
        if event is None or event.is_set():
            return True
        with contextlib.suppress(TimeoutError):
            await bounded(event.wait(), timeout=WARM_WAIT_SECONDS)
        return event.is_set()

    def _not_heard_yet(self) -> None:
        """Say on the bar that a sentence came before Heliox could hear, so it was not taken; the bar keeps saying
        "Getting ready to listen…" until hearing_ready."""
        logger.info("An utterance came before the recognisers were ready; not read, the person is asked to repeat it")
        if self._on_status:
            self._schedule(
                self._on_status,
                "hearing_not_ready",
                {"message": "I wasn't ready to listen yet. Say that again in a moment."},
            )

    def adopt_command_tasks(self, tasks: set[asyncio.Task[None]]) -> None:
        """Take over commands still running from a listener this one replaced."""
        for task in tasks:
            if not task.done():
                self._command_tasks.add(task)
                task.add_done_callback(self._command_tasks.discard)

    async def stop(self, *, cancel_commands: bool = True) -> str:
        """Stop listening; ``cancel_commands=False`` leaves commands it already started running.

        Replacing the listener after a microphone setting change must not kill a
        voice-started task in the middle of its work.
        """
        self._running = False
        self._recorder.stop()

        if self._diagnostic_waiter and not self._diagnostic_waiter.done():
            self._diagnostic_waiter.cancel()
        self._diagnostic_waiter = None

        if self._task:
            self._task.cancel()

            try:
                await self._task
            except asyncio.CancelledError:
                pass

        if self._call_watch_task and not self._call_watch_task.done():
            self._call_watch_task.cancel()
            await asyncio.gather(self._call_watch_task, return_exceptions=True)
        self._call_watch_task = None
        if self._capture_watch_task and not self._capture_watch_task.done():
            self._capture_watch_task.cancel()
            await asyncio.gather(self._capture_watch_task, return_exceptions=True)
        self._capture_watch_task = None

        for warming in (self._transcriber_warmup_task, self._turn_warmup_task):
            if warming and not warming.done():
                warming.cancel()
                await asyncio.gather(warming, return_exceptions=True)
        self._transcriber_warmup_task = self._turn_warmup_task = None

        current = asyncio.current_task()
        command_tasks = tuple(task for task in self._command_tasks if task is not current)
        if cancel_commands:
            for task in command_tasks:
                task.cancel()
            if command_tasks:
                await asyncio.gather(*command_tasks, return_exceptions=True)

        logger.info("Continuous voice listener stopped")

        return "Voice listener stopped."

    async def capture_diagnostic(self, timeout_seconds: float = 12.0) -> dict[str, Any]:
        """Return one recognized utterance without routing it as a command."""
        if not self._running:
            raise RuntimeError("Voice listener is not running.")
        if self._diagnostic_waiter and not self._diagnostic_waiter.done():
            raise RuntimeError("A microphone recognition test is already running.")

        waiter: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._diagnostic_waiter = waiter
        try:
            return await bounded(waiter, timeout=max(1.0, float(timeout_seconds)))
        finally:
            if self._diagnostic_waiter is waiter:
                self._diagnostic_waiter = None

    async def teach_wake(
        self, tries: int = 4, on_progress: Any = None, timeout_seconds: float = 10.0
    ) -> dict[str, Any]:
        """The teach step: the person says the wake phrase alone ``tries`` times; the spellings the wake check's
        recogniser wrote at least twice, and that are not ordinary words, become theirs (voice_calibration.teach).
        Nothing is dispatched; nothing leaves the computer. ``on_progress(n, tries, heard)`` after each try."""
        from pilot.system.voice_calibration import teach

        heard: list[str] = []
        for n in range(1, max(2, min(int(tries), 8)) + 1):
            try:
                result = await self.capture_diagnostic(timeout_seconds)
            except TimeoutError:
                result = {}
            words = str(result.get("whisper") or result.get("transcript") or "").strip()
            heard.append(words)
            if on_progress is not None:
                await on_progress(n, tries, words)
        keep, refused = teach([h for h in heard if h])
        kept = (
            self._wake_calibrator.add_taught(keep)
            if keep
            else [v.text for v in self._wake_calibrator.get_variants() if getattr(v, "taught", False)]
        )
        already = sum(1 for h in heard if vocative_wake_exact(h))
        return {"heard": heard, "added": keep, "refused": refused, "taught": kept, "already_heliox": already}

    async def _listen_loop(self) -> None:
        while self._running:
            try:
                # Ambient wake-word listening: no timeout on the VAD path —
                # it waits for the next actual utterance instead of polling
                # a blind fixed window every cycle.
                capture_generation = self._wake_free_suppression_generation
                # Keep what was said while the last utterance was being transcribed: the accurate pass takes
                # about a second, and a turn that ended at a pause ("Hey Heliox, ...") is usually still going.
                transcript = await self._final_words(duration=3, timeout=None, keep_backlog=True)

                if not transcript or transcript.strip() == "No speech detected":
                    await asyncio.sleep(0.2)
                    continue

                self.last_transcript = transcript.strip()
                self.transcripts_received += 1
                transcript_lower = transcript.lower().strip()

                if self.in_call and not (self._diagnostic_waiter and not self._diagnostic_waiter.done()):
                    # In a call, what is said is for the people in the call: not a command, not for Live, and
                    # not even a wake phrase, which nothing shows to be safe from meeting speech.
                    logger.debug("Ignored speech during a call (%s)", self.in_call)
                    self._drop_early_request("in_call")
                    self.end_interruption()
                    continue

                if self._diagnostic_waiter and not self._diagnostic_waiter.done():
                    self._diagnostic_waiter.set_result(
                        {
                            "transcript": self.last_transcript,
                            "language": self.last_detected_language,
                            "latency_ms": round(self.last_transcription_ms),
                            # Each recogniser's own words, before the wake phrase is merged in (the teach step).
                            "whisper": getattr(self, "_last_wake_text", "") or "",
                            "parakeet": getattr(self, "_last_parakeet_text", "") or "",
                        }
                    )
                    logger.info("Recognition test captured an utterance without dispatching it")
                    continue

                logger.debug("Heard: %s", transcript_lower)

                wake_free_allowed = self._wake_free_suppression_depth == 0 and (
                    capture_generation == self._wake_free_suppression_generation
                    # The wait for this utterance began before Heliox spoke, but the person only started
                    # talking after it finished: a reply, not an echo.
                    or self._began_after_heliox_spoke()
                )
                interruption = self._take_interruption()
                decision, heard = self._decide_addressed(transcript, interruption, wake_free_allowed)
                await self._report_transcript(transcript, decision)
                self._busy = False
                if decision is None or not decision.act or decision.say_sorry:
                    self._drop_early_request("not_addressed")  # nothing of it may reach a model
                if decision is None or not (decision.act or decision.say_sorry):
                    # Every utterance not taken leaves a record of why (its words only at debug level).
                    logger.info("Not taken: %s", decision.why if decision is not None else "no decision")
                    if decision is not None and decision.hint:
                        await self._capture_status("not_addressed", "no conversation", decision.hint)
                    if decision is not None and heard is not None and self._overheard_ok(decision):
                        # Said near Heliox but not to it: Live may show a silent card; nothing else hears it.
                        logger.debug("Overheard: '%s' (%s)", transcript_lower, decision.why)
                        if self._on_overheard:
                            try:
                                await self._on_overheard(transcript.strip())
                            except Exception:
                                logger.debug("Overheard-speech callback failed", exc_info=True)
                    await asyncio.sleep(0.05)
                    continue
                addressed_as = self._addressed_kind(decision)
                command_text = decision.command if decision.act else transcript.strip(" \t,.:;!?-")
                cut_off = decision.why == "cut-off"
                if cut_off:
                    logger.info("A short cut-off over Heliox (heard as %r) is taken as stop", transcript.strip())
                if addressed_as == "wake":
                    logger.info("Wake word detected! Command: '%s'", command_text)
                else:
                    logger.info("Conversational follow-up detected (%s). Command: '%s'", decision.why, command_text)

                if self._on_status:
                    try:
                        await self._on_status(
                            "wake_detected" if addressed_as in {"wake", "button"} else "follow_up_detected",
                            {
                                "transcript": "" if cut_off else transcript,
                                "wake_free": addressed_as not in {"wake", "button"},
                                "cut_off": cut_off,
                                "addressed": addressed_as,
                            },
                        )
                    except Exception:
                        pass

                if addressed_as in {"wake", "button"} and (
                    not command_text or (len(command_text) < 3 and not is_short_decision(command_text))
                ):
                    if self._on_status:
                        try:
                            await self._on_status(
                                "listening",
                                {"message": "I'm listening..."},
                            )
                        except Exception:
                            pass

                    command_text = await self._final_words(duration=8, timeout=8.0, keep_backlog=True)

                    if not command_text or command_text.strip() == "No speech detected":
                        if self._on_status:
                            try:
                                await self._on_status(
                                    "timeout",
                                    {"message": ("Didn't catch that.")},
                                )
                            except Exception:
                                pass

                        continue

                # The command with the mark the recogniser ended the utterance on: "Hey Heliox, ... during exams," loses
                # its comma in the command, and "Hey Heliox, stop," must be judged as "stop,", not by its first words.
                mark = transcript.rstrip()[-1:] if transcript.rstrip().endswith(tuple(_PAUSE_MARKS.strip())) else ""
                if transcript.rstrip().endswith(("?", "!")):
                    mark = transcript.rstrip()[-1]  # "What am I training for?" asks a whole question: it never waits
                judged = command_text.rstrip(" .") + mark if mark and mark != "." else command_text
                answer = decision.why in _ANSWER_REASONS
                if (
                    not (cut_off or answer)
                    and addressed_as != "continuation"
                    and command_text
                    and sounds_unfinished(judged)
                ):
                    command_text = await self._finish_sentence(command_text)

                if self._workflow_control:
                    try:
                        consumed = await self._workflow_control(command_text)
                    except Exception:
                        logger.warning("Workflow control-phrase check failed (non-fatal)", exc_info=True)
                        consumed = False
                    if consumed:
                        self._drop_early_request("workflow")
                        continue

                logger.info(
                    "Dispatching voice command: '%s'",
                    command_text,
                )

                if self._on_command:
                    ended = getattr(self._recorder, "last_turn_ended_at", None)
                    ended = ended if isinstance(ended, float) else None
                    continues = self._continuation_of if addressed_as == "continuation" else ("", "", "")
                    self._continuation_of = ("", "", "")
                    if addressed_as == "continuation":  # only when the server can withdraw (_decide_addressed)
                        status = await self._withdraw(continues[1], command_text, self._continuation_gap)
                        if status == "withdrawn":
                            # The server dispatched the joined sentence in place of the first half, as turn "<id>+".
                            # It is now the turn a third piece continues ("..., but my oven runs hot, | so I take
                            # it out at 35"): without this the third piece was judged alone and overheard.
                            turn_end = getattr(self._recorder, "last_endpoint_at", None)
                            if isinstance(turn_end, float):
                                self._last_turn = (turn_end, command_text, f"{continues[1]}+")
                                self._last_turn_word_end = ended
                            continue
                        command_text, addressed_as = continues[2], "follow_up"  # the rest, as a new turn
                        continues = ("", "", "")
                    self._turns += 1
                    turn_id = f"v{self._turns}"
                    turn_end = getattr(self._recorder, "last_endpoint_at", None)
                    if not cut_off and isinstance(turn_end, float):
                        self._last_turn = (turn_end, command_text, turn_id)
                        self._last_turn_word_end = ended  # the first half's last word, for the withdraw gap
                    if self._early_turn == turn_id:
                        # Handed to this dispatch: the layer keeps it if the settled words are its words, else drops it.
                        self._early_turn, self._early_words = "", ""
                    else:
                        self._drop_early_request("other_turn")
                    task = asyncio.create_task(
                        self._dispatch_command(command_text, ended, addressed_as, continues=continues, turn=turn_id)
                    )
                    self._command_tasks.add(task)
                    task.add_done_callback(self._command_tasks.discard)
                    # Give the newly scheduled command a chance to publish its
                    # acknowledgement/state before the next capture cycle.
                    # Real transcription already yields, but this also avoids
                    # starving dispatch when a local recognizer returns
                    # immediately.
                    await asyncio.sleep(0)

            except asyncio.CancelledError:
                break

            except Exception:
                logger.debug(
                    "Voice listener error",
                    exc_info=True,
                )
                await asyncio.sleep(1.0)

    async def _finish_sentence(self, first: str) -> str:
        """The words stop mid-sentence ("remind me to"): wait up to UNFINISHED_WAIT_SECONDS for the rest and return
        the whole sentence, so nothing is dispatched, acknowledged or answered for half of it. No rest: the words as
        they were. The rest is a new request ("Hey Heliox, ...") or a stop word: that, alone, since half a sentence
        is not a request."""
        from pilot.conversation.withheld import left_out
        from pilot.system.addressing import CONTROL, vocative_wake

        if self._on_turn_hold is not None:
            self._schedule(self._on_turn_hold)  # still listening, as for a pause the turn detector held
        rest = await self._final_words(duration=8, timeout=UNFINISHED_WAIT_SECONDS, keep_backlog=True)
        rest = (rest or "").strip()
        if not rest or rest == "No speech detected" or looks_hallucinated(rest):
            logger.info("Dispatching an unfinished sentence as it was: no more came (%r)", first)
            return first
        wake = vocative_wake(self._canonical_wake(rest))
        if wake is not None:
            return wake.command or first
        tail = rest.strip(" \t,.:;!?-")
        if CONTROL.match(tail.casefold()):
            return tail
        head = first.rstrip(_PAUSE_MARKS)
        if head.casefold().endswith("too") and _UNFINISHED_TOO.search(
            " ".join(re.findall(r"[a-z']+", head.casefold()))
        ):
            head = head[:-1]  # "remind me too" was "remind me to": it goes on
        joined = left_out(f"{head} {tail[:1].lower() + tail[1:]}".strip())  # "my PIN is | 4471": only whole a secret
        logger.info("Joined a sentence the person finished after a pause: %r", joined)
        return joined

    async def _withdraw(self, turn_id: str, joined: str, gap: float | None = None) -> str:
        """Ask the server to withdraw the first half's dispatch in favour of the joined sentence. "withdrawn",
        "too_late" or "unknown"; any failure counts as "unknown" (the second half then runs as a new turn).

        ``gap``: seconds on the capture clock from the first half's last word to the start of the words that continue
        it. The server counts its withdraw limit on it instead of on processing time, so a slow recogniser does not
        turn one request into two. A withdraw call that takes only two arguments (an older server, a test double) is
        called without it."""
        import inspect

        try:
            params = inspect.signature(self.withdraw_turn).parameters
            takes_gap = "gap" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        except (TypeError, ValueError):
            takes_gap = False
        try:
            if takes_gap and gap is not None:
                result = await self.withdraw_turn(turn_id, joined, gap=gap)
            else:
                result = await self.withdraw_turn(turn_id, joined)
        except Exception:
            logger.warning("Withdrawing the first half of a split sentence failed", exc_info=True)
            return "unknown"
        status = str(getattr(result, "status", "") or "unknown")
        logger.info("Split sentence: the first half's dispatch %s is %s", turn_id, status)
        return status

    async def _dispatch_command(
        self,
        command_text: str,
        turn_ended_at: float | None = None,
        addressed: str = "",
        continues: tuple[str, str, str] = ("", "", ""),
        turn: str = "",
    ) -> None:
        """Run a recognized command without pausing ambient listening."""
        started = time.perf_counter()
        voice_turn_addressed.set(addressed)  # this task's own context: how this turn was addressed
        voice_turn_id.set(turn)
        voice_turn_continues.set(continues[0])
        voice_turn_continues_id.set(continues[1])
        voice_turn_tail.set(continues[2])
        if turn_ended_at is not None:
            voice_turn_ended_at.set(turn_ended_at)  # this task's own context: one value per dispatch
            logger.info("Last word to dispatch: %.0f ms", 1000 * (time.monotonic() - turn_ended_at))
        try:
            await self._on_command(command_text)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.error("Voice command dispatch failed: %s", error)
        finally:
            self.last_command_pipeline_ms = (time.perf_counter() - started) * 1000
            logger.info(
                "Voice command pipeline completed (duration_ms=%.0f, command=%r)",
                self.last_command_pipeline_ms,
                command_text[:80],
            )

    def _parakeet(self) -> Any:
        """The Parakeet final pass when it is chosen and its files are present, else None (Whisper is used). Set aside
        for the session once it has run out of memory."""
        if getattr(self.config.voice, "final_pass", "whisper") != "parakeet" or self._parakeet_out_of_memory:
            return None
        if str(getattr(self.config.voice, "language", "auto")).casefold() not in {"auto", "en", "english"}:
            return None  # Parakeet is English-only: another language set in Settings keeps Whisper
        from pilot.config import DATA_DIR
        from pilot.system.parakeet_asr import ParakeetTranscriber, model_dir

        folder = model_dir(getattr(self.config.voice, "parakeet_model_dir", ""), DATA_DIR)
        current = getattr(self, "_parakeet_transcriber", None)
        if current is None or current.folder != folder:
            from pilot.system.parakeet_asr import choose_provider

            try:
                provider, reason = choose_provider()
            except Exception:
                provider, reason = "cpu", ""
            current = ParakeetTranscriber(folder, provider=provider, reason=reason)
            with contextlib.suppress(Exception):
                from pilot.system.gpu_arbiter import arbiter

                current.on_gpu_fault = arbiter().record_fault
            self._parakeet_transcriber = current
            if not current.available:
                logger.warning("voice.final_pass is parakeet but its model is missing; using Whisper (%s)", folder)
        return current if current.available else None

    async def _transcribe_path(self, audio_path: str, *, speculative: bool = False) -> str:
        """Transcribes an already-recorded WAV file with multilingual support. ``speculative``: started before the
        turn was known to have ended, so nothing is offered to Live yet (the person may still be talking)."""
        parakeet = self._parakeet()
        if parakeet is not None:
            samples = _load_pcm_wav_for_whisper(audio_path)
            if samples is not None:
                from pilot.system.parakeet_asr import merge_wake

                samples = _normalize_voice_audio(samples)
                self.last_transcription_engine = "parakeet"
                # Whisper reads the utterance for the wake phrase at the same moment Parakeet reads it for the
                # words: the two run side by side instead of one after the other.
                opening = _write_wav([_to_int16(samples[: int(WAKE_OPENING_SECONDS * 16000)])], 16000)
                parakeet_done: list[bool] = []  # empty while Parakeet reads (for the stamp only)

                def whole_utterance_check() -> asyncio.Task[str]:
                    # English, not detected: on the owner's desk microphone automatic detection read "Hey Heliox,
                    # what can I say?" as Dutch ("Heliox.com, nice video.") in 2 of 5 cuts, and English hit 9 of 9,
                    # twice as fast. Parakeet, whose words are used, is English-only anyway.
                    from pilot.system import speech_trace

                    speech_trace.emit("wake check started", at=time.monotonic(), beside=not parakeet_done)
                    task = asyncio.ensure_future(self._transcribe_whisper_text(opening, language="en"))
                    task.add_done_callback(lambda done: done.cancelled() or done.exception())
                    return task

                early_wake = getattr(self, "_early_wake", None)
                # With an early reading of the opening under way, the whole-utterance check waits to see whether
                # it is needed: two Whisper passes at once would slow both on a small machine. An early reading
                # that has finished and cannot confirm the phrase (none, or the phrase with nothing after it), or that
                # is still waiting for the processor, is not waited for: the whole-utterance check starts now, beside
                # Parakeet, instead of after it. One still reading starts it the moment it ends unable to confirm.
                if early_wake is not None and (self._opening_waiting or opening_cannot_confirm(early_wake)):
                    early_wake = None
                checks: list[asyncio.Task[str]] = []
                # Inside a conversation (or after the button) a longer utterance is read by Parakeet alone first: its
                # words almost always settle it without a wake check (ALONE_FIRST_SECONDS).
                alone_first = (
                    early_wake is None
                    and (self._addressed() or self.conversation_open())
                    and len(samples) >= ALONE_FIRST_SECONDS * 16000
                )
                if early_wake is None and not alone_first:
                    checks.append(whole_utterance_check())
                elif early_wake is not None:

                    def start_if_needed(done: Any) -> None:
                        if not checks and opening_cannot_confirm(done):
                            checks.append(whole_utterance_check())

                    early_wake.add_done_callback(start_if_needed)
                try:
                    said = await asyncio.to_thread(_counted, parakeet.transcribe, samples)
                    parakeet_done.append(True)
                except MemoryError:
                    _cancel(checks[0] if checks else None)
                    checks.append(asyncio.ensure_future(asyncio.sleep(0, "")))  # nothing more starts for this pass
                    self._parakeet_out_of_memory = True
                    smaller = self._whisper_model()
                    self._out_of_memory("Parakeet", f"Whisper {smaller}")
                    return await self._transcribe_path(audio_path, speculative=speculative)
                self._last_parakeet_text = said
                addressed = self._addressed()  # the microphone button, or talking over Heliox
                in_conversation = addressed or self.conversation_open()

                def stop_checks() -> None:
                    _cancel(checks[0] if checks else None)
                    if not checks:
                        checks.append(asyncio.ensure_future(asyncio.sleep(0, "")))  # the callback starts nothing now

                proof = _pass_proof.get()
                if addressed and self._button_until and len(said.split()) > 2:
                    # The button was pressed for this sentence: no wake phrase to look for, nothing to wait for.
                    stop_checks()
                    if proof is not None:
                        proof.update(addressed="button", said=said, wake_text="")
                    return said
                if addressed and self._is_short_cut_off():
                    # A word or two said over Heliox: what it does next does not depend on a wake phrase.
                    stop_checks()
                    return said
                if in_conversation and len(said.split()) > 2 and looks_like_conversation_turn(said):
                    # Mid-conversation a reply needs no wake phrase: answer from Parakeet without waiting.
                    stop_checks()
                    return said
                if early_wake is not None and not checks:
                    try:
                        heard_early = await asyncio.shield(early_wake)  # shared by every pass of this utterance
                    except Exception:
                        heard_early = ""
                    if early_wake_agrees(heard_early, said):
                        self.last_wake_source = "opening"
                        self._last_wake_text = heard_early
                        stop_checks()
                        if proof is not None:
                            proof.update(addressed="wake", said=said, wake_text=heard_early)
                        return merge_wake(heard_early, said, loose_wake_prefix)
                if not checks:
                    checks.append(whole_utterance_check())  # needed after all: Parakeet's words decided it
                wake_check = checks[0]
                self.last_wake_source = "whole"
                if in_conversation and len(said.split()) > 2 and self._on_overheard and not speculative:
                    # While Whisper decides whether this began with the wake phrase, Live can already check the
                    # words ("…Monday, the twelfth of November"): a correction does not depend on the wake phrase,
                    # and Live never acts, it only speaks up. The same sentence offered again later is not repeated.
                    self._schedule(self._on_overheard, said)
                heard = await wake_check
                if not loose_wake_prefix(heard) and self._narrowband_input():
                    # A headset in call mode: the wake check heard no wake phrase, so Whisper reads the utterance
                    # once more through a telephone-band round trip, and that reading counts only if it holds one.
                    second = await self._telephone_band_wake(samples)
                    if loose_wake_prefix(second):
                        heard = second
                        self.last_wake_source = "telephone band"
                self._last_wake_text = heard
                if not said and not heard:
                    return ""
                if proof is not None and loose_wake_prefix(heard):
                    proof.update(addressed="wake", said=said, wake_text=heard)
                return merge_wake(heard, said, loose_wake_prefix)
        return await self._transcribe_whisper_text(audio_path)

    def _narrowband_input(self) -> bool:
        """The input is a headset in call mode (nothing above about 4 kHz): the device's name says hands-free, or
        the microphone check judged it narrowband from the utterances so far. One utterance alone is not judged: a
        short "Wait, stop." on the desk microphone has no sibilants and looks narrowband too."""
        from pilot.system.mic_quality import hands_free_name

        name = str(getattr(self._recorder, "input_device_name", "") or "")
        return self._mic_quality.verdict == "narrowband" or hands_free_name(name)

    async def _telephone_band_wake(self, samples: Any) -> str:
        """The Whisper wake check on the utterance through a 16 -> 8 -> 16 kHz round trip. On the owner's call-mode
        headset this found "Hey Heliox" where the 16 kHz reading found nothing (bench replay, 12 November)."""
        try:
            from scipy.signal import resample_poly
        except ImportError:
            return ""
        narrow = await asyncio.to_thread(
            lambda: resample_poly(resample_poly(samples[: int(WAKE_OPENING_SECONDS * 16000)], 1, 2), 2, 1)
        )
        path = _write_wav([_to_int16(narrow)], 16000)
        try:
            return await self._transcribe_whisper_text(path, language="en")
        finally:
            with contextlib.suppress(OSError):
                os.unlink(path)

    async def _transcribe_whisper_text(self, audio_path: str, language: str | None = None) -> str:
        from pilot.system.model_presence import SpeechModelMissing

        try:
            result = await _transcribe_speech(
                audio_path,
                language or self.config.voice.language,
                self._whisper_model(),
                # The streaming engine falls back to the automatic Whisper path when it has no text.
                "auto"
                if self.config.voice.transcription_engine == "streaming"
                else self.config.voice.transcription_engine,
            )

            self.last_detected_language = result["language"]

            return result["text"]

        except asr_process.RecogniserStopped:
            return ""  # said by _on_recognisers_stopped
        except SpeechModelMissing:
            # No Whisper on this computer: nothing is downloaded; with Parakeet its words still count.
            self._note_recogniser_missing()
            return ""
        except MemoryError:
            failed = self._whisper_model()
            smaller = self._smallest_whisper_present(failed)
            self._out_of_memory(f"Whisper {failed}", f"Whisper {smaller}" if smaller else "")
            if not smaller:
                return ""
            self._whisper_after_memory_error = smaller
            try:
                result = await _transcribe_speech(
                    audio_path, language or self.config.voice.language, smaller, "faster_whisper"
                )
            except Exception:
                logger.warning("Whisper %s failed as well", smaller, exc_info=True)
                return ""
            self.last_detected_language = result["language"]
            return result["text"]
        except ImportError:
            pass

        if CURRENT_PLATFORM == Platform.WINDOWS:
            return await _transcribe_windows(audio_path)

        return ""

    async def _record_and_transcribe(
        self,
        duration: int = 3,
        timeout: float | None = None,
        keep_backlog: bool = False,
    ) -> str:
        """Records one utterance and transcribes it with multilingual support.

        Prefers the continuous VAD-based recorder (natural start/stop
        endpointing on actual silence — see pilot.system.vad) when its
        input stream is active; falls back to the legacy fixed-`duration`
        recording window otherwise (e.g. sounddevice missing or the stream
        failed to open). `timeout` only applies to the VAD path — `None`
        waits indefinitely for the next utterance (the ambient
        wake-word-listening case); a finite value bounds how long to wait
        for the command that follows a detected wake word.
        """
        stops = asr_process.recognisers().stops
        try:
            streaming = None
            if self._recorder.is_active:
                streaming = self._configure_turn_taking()
                # The first utterance after start is often waited for before the recognisers finish loading;
                # they are picked up when the person starts talking.
                self._recorder.on_speech_start = self._configure_turn_taking
                speculation = self._speculate_final_pass()
                self._drop_early_request("another_utterance")  # left over from one never dispatched
                self._early_count = 0
                self._early_wake = None
                self._recorder.on_opening = self._start_early_wake if self.early_wake_enabled else None
                try:
                    audio_path = await self._recorder.record_utterance(timeout=timeout, keep_backlog=keep_backlog)
                finally:
                    self._recorder.on_candidate_end = self._recorder.on_candidate_cancel = None
                    self._recorder.on_opening = None
                if not audio_path:
                    speculation.cancel()
                    return ""
                if streaming is None and self._recorder.stream_sink is not None:
                    streaming = self._recorder.stream_sink
            else:
                audio_path = await _record_audio(duration)

            if not await self._until_warm():  # said while the models load: held, then read once they are ready
                if self._recorder.is_active:
                    speculation.cancel()
                self._not_heard_yet()
                return ""
            started = time.perf_counter()
            self._busy = True
            self._asr_started_at, self._asr_done_at = time.monotonic(), None
            self._last_parakeet_text = self._last_wake_text = ""
            early = speculation.take() if self._recorder.is_active else None
            if early is not None and self.turn_ended is not None:
                self._hum_at_turn_end(early, speculation.proof)
            heard = await streaming.finish() if streaming is not None else ""
            cutting_off = self._cutting_off(final=True)
            if heard and is_safe_fast_phrase(heard):
                # "No", "Stop", "Wait": safe to act on from the fast recogniser (they only stop or deny).
                transcript = heard
                self.last_transcription_engine = "streaming"
            else:
                # Everything else is acted on only in the accurate pass's words. The fast recogniser is for the
                # live caption and turn-taking: on a real voice through a Bluetooth headset it heard "Hey Heliox,
                # remind me that the launch call is Monday..." as "Do you know my way down the lawn spot...".
                self.last_transcription_engine = "whisper"  # _transcribe_path says "parakeet" when it used it
                # Started at the candidate end, 200 ms into the quiet, when the turn ended there: most of the pass
                # has already run by the time the end of turn is decided.
                # Said over Heliox for a moment (a cut-off), the words are read too: a stop phrase stops (the fast
                # recogniser's "Stop" above, at once), and a question is an interruption Heliox answers
                # (addressing._interruption). Heliox's voice stopped at the barge-in, before any of this.
                transcript = await early if early is not None else await self._traced_final_pass(audio_path)
                if not transcript and heard and not self._final_pass_available():
                    transcript = heard
                    self.last_transcription_engine = "streaming"
                if not transcript and cutting_off:
                    transcript = "(cut off)"  # nothing readable: still the person stopping Heliox, acknowledged
                if transcript and heard and self._on_partial and not cutting_off:
                    self._schedule(self._on_partial, transcript)  # the caption shows the words acted on
            if early is not None and not early.done():
                early.cancel()
            if self._opening_waiting and self._early_wake is not None:
                self._early_wake.cancel()  # never read now: the turn has been read whole
            self._early_wake = None
            if self._recorder.is_active and not self._mic_quality.verdict:
                self._schedule_mic_quality(audio_path)
            self.last_transcription_ms = (time.perf_counter() - started) * 1000
            self._asr_done_at = time.monotonic()
            logger.info(
                "Voice transcription completed (duration_ms=%.0f, characters=%d)",
                self.last_transcription_ms,
                len(transcript.strip()),
            )
            if not transcript.strip() and self._sentence_lost(stops):
                self._not_heard_yet()
            return transcript

        except Exception as e:
            logger.debug(
                "Record/transcribe failed: %s",
                e,
            )
            if self._sentence_lost(stops):
                self._not_heard_yet()
            return ""

    async def _traced_final_pass(self, audio_path: str) -> str:
        """The final pass run after the end of the turn (no early pass to use), with its stamps (speech_trace)."""
        from pilot.system import speech_trace

        if speech_trace.sink is None:
            return await self._transcribe_path(audio_path)
        pass_id = speech_trace.next_id()
        began = time.monotonic()
        try:
            with wave.open(audio_path, "rb") as clip:
                audio_seconds = clip.getnframes() / max(1, clip.getframerate())
        except Exception:
            audio_seconds = None
        speech_trace.emit("final pass started", id=pass_id, speculative=False, at=began, audio_s=audio_seconds)
        failed = True
        try:
            text = await self._transcribe_path(audio_path)
            failed = False
            return text
        finally:
            speech_trace.emit(
                "final pass done",
                id=pass_id,
                speculative=False,
                started=began,
                done=time.monotonic(),
                audio_s=audio_seconds,
                failed=failed,
            )

    def recogniser_presence(self) -> dict[str, bool]:
        """Which recognisers can run now (nothing is downloaded to find out)."""
        from pilot.config import DATA_DIR
        from pilot.system.model_presence import recognisers
        from pilot.system.parakeet_asr import model_dir

        folder = model_dir(getattr(self.config.voice, "parakeet_model_dir", ""), DATA_DIR)
        return recognisers(
            str(self.config.voice.whisper_model), folder, str(getattr(self.config.voice, "final_pass", "whisper"))
        )

    def _note_recogniser_missing(self) -> None:
        """Say once that speech recognition needs a model, unless Parakeet can still hear the words."""
        if getattr(self, "_recogniser_missing_said", False):
            return
        present = self.recogniser_presence()
        if present["parakeet"] or present["whisper"]:
            return
        self._recogniser_missing_said = True
        from pilot.system.model_presence import MISSING_MESSAGE, missing_message

        try:
            message, offer = missing_message(str(self.config.voice.language))
        except Exception:
            logger.debug("Could not work out the recommended speech models", exc_info=True)
            message, offer = MISSING_MESSAGE, {}
        logger.warning("Voice: %s", message)
        if self._on_status and self._loop is not None:
            self._schedule(
                self._on_status,
                "recogniser_missing",
                {"message": message, "settings": "voice-models", "recommended": offer},
            )

    def _schedule_mic_quality(self, audio_path: str) -> None:
        """Judge the microphone from this utterance in a worker thread, off the path to dispatch."""

        def observe() -> str:
            samples = _load_pcm_wav_for_whisper(audio_path)
            return self._mic_quality.observe(samples) if samples is not None else ""

        async def judge() -> None:
            try:
                verdict = await asyncio.to_thread(observe)
            except Exception:
                logger.debug("Microphone quality check failed", exc_info=True)
                return
            if verdict and verdict != "ok":
                from pilot.system.mic_quality import MESSAGES

                headset = await asyncio.to_thread(self._recorder.device_key)
                logger.warning("Microphone %s: %s", headset, MESSAGES[verdict])
                offer = await asyncio.to_thread(self._other_input_for, headset) if verdict == "narrowband" else None
                if self._on_status:
                    try:
                        await self._on_status(
                            "microphone_quality",
                            {
                                "reason": verdict,
                                "message": MESSAGES[verdict],
                                "headset": headset,
                                "suggested_input": offer,
                            },
                        )
                    except Exception:
                        logger.debug("Microphone status callback failed", exc_info=True)

        asyncio.ensure_future(judge())

    def _other_input_for(self, headset: str) -> dict[str, str] | None:
        """A microphone to use instead of a headset in call mode: {"id", "name"}, or None when there is none."""
        try:
            import sounddevice as sd

            from pilot.system.audio_health import pulse_sources
            from pilot.system.mic_quality import suggest_input

            # Linux: the PulseAudio/PipeWire sources by their stable names (PortAudio only sees "pulse" there).
            devices = pulse_sources() or list_audio_input_devices(sd)
            return suggest_input(devices, headset, sys.platform)
        except Exception:
            logger.debug("Could not list other microphones", exc_info=True)
            return None

    def _start_early_wake(self, frames: list[Any]) -> None:
        """Read the opening for the wake phrase now, while the person is still speaking (Parakeet path only)."""
        if self._parakeet() is None:
            return
        task = asyncio.ensure_future(self._read_opening(list(frames)))
        task.add_done_callback(lambda done: done.cancelled() or done.exception())
        task.add_done_callback(lambda _done: self._warm_if_for_heliox(only="wake"))  # the wake phrase is known
        task.add_done_callback(lambda done: self._request_point_if_addressed(done))
        self._early_wake = task

    def _request_point_if_addressed(self, reading: Any = None) -> None:
        """The utterance is known to be addressed (the opening reading can confirm the wake phrase, or the button
        started it): its speculative pass starts at REQUEST_POINT_FRAMES of quiet, so an early request can go sooner."""
        if self.early_request is None:
            return
        if reading is not None:
            if reading.cancelled() or reading.exception() is not None or not opening_can_confirm(reading.result()):
                return
        elif not (self._button_until and self._addressed()):
            return
        recorder = self._recorder
        recorder.speculate_frames = min(int(recorder.speculate_frames), REQUEST_POINT_FRAMES)

    async def _read_opening(self, frames: list[Any]) -> str:
        """Whisper's reading of the opening, made while the person is still speaking.

        When another recogniser is running (a pass dropped at the pause after "Hey Heliox," runs on in its thread), the
        reading waits for it, up to OPENING_WAIT_SECONDS and only while the person is still talking, and then reads
        everything said by then: skipping it left the whole-utterance check to hold the final words. A reading that
        holds the wake phrase and nothing after it ("Hey Heliox.") cannot confirm anything, so it is made once more
        when the person has said OPENING_REREAD_SECONDS more and is still talking."""
        recorder = self._recorder
        rate = max(1, recorder.sample_rate)
        limit = int(WAKE_OPENING_SECONDS * rate)
        waited = 0.0
        self._opening_waiting = True
        try:
            while _recognisers_running() > self._opening_threads and waited < OPENING_WAIT_SECONDS:
                if not recorder.user_is_speaking:
                    break  # the turn is ending: the final pass reads the whole utterance beside Parakeet instead
                await asyncio.sleep(0.02)
                waited += 0.02
        finally:
            self._opening_waiting = False
        if _recognisers_running() > self._opening_threads:
            return ""  # still taken: nothing read, and the whole-utterance check decides
        if waited:
            frames = list(recorder.current_frames) or frames  # what has been said by now, longer than the opening
        from pilot.system import speech_trace

        read = sum(len(frame) for frame in frames)
        speech_trace.emit("opening read started", at=time.monotonic(), waited_s=round(waited, 2), audio_s=read / rate)
        text = await self._read_frames(frames, limit)
        reread = False
        if not opening_can_confirm(text) and loose_wake_prefix(text):
            while recorder.user_is_speaking:
                now = list(recorder.current_frames)
                if sum(len(frame) for frame in now) - read >= OPENING_REREAD_SECONDS * rate:
                    reread = True
                    text = await self._read_frames(now, limit)
                    break
                await asyncio.sleep(0.02)
        speech_trace.emit("opening read done", at=time.monotonic(), confirms=opening_can_confirm(text), reread=reread)
        return text

    async def _read_frames(self, frames: list[Any], limit: int) -> str:
        """One Whisper reading of ``frames`` (at most ``limit`` samples) for the wake phrase, counted as an opening
        reading so a speculative pass is not held back by it."""
        kept: list[Any] = []
        total = 0
        for frame in frames:
            if total >= limit:
                break
            kept.append(frame)
            total += len(frame)
        path = _write_wav(kept, self._recorder.sample_rate)
        self._opening_threads += 1
        try:
            return await self._transcribe_whisper_text(path, language="en")
        finally:
            self._opening_threads -= 1
            with contextlib.suppress(OSError):
                os.unlink(path)

    def _speculate_final_pass(self) -> _Speculation:
        """Arm the recorder to start the final pass at each candidate end of turn (see _Speculation)."""
        speculation = _Speculation(self)
        self._speculation = speculation

        from pilot.system import speech_trace

        def candidate_end(frames: list[Any]) -> None:
            rate = max(1, self._recorder.sample_rate)
            speech_trace.emit(
                "candidate end",
                at=time.monotonic(),
                captured_at=getattr(self._recorder, "_frame_captured_at", None),
                audio_s=sum(len(frame) for frame in frames) / rate,
            )
            speculation.start(frames)
            self._warm_if_for_heliox()

        def candidate_cancel() -> None:
            speech_trace.emit("candidate cancel", at=time.monotonic())
            speculation.cancel()
            self._drop_early_request("carried_on")  # the person went on: those words are not the question

        self._recorder.on_candidate_end = candidate_end
        self._recorder.on_candidate_cancel = candidate_cancel
        return speculation

    def _early_wake_heard(self) -> bool:
        """The early reading of the opening has finished and heard the wake phrase."""
        early = self._early_wake
        if early is None or not early.done() or early.cancelled() or early.exception() is not None:
            return False
        return bool(loose_wake_prefix(str(early.result() or "")))

    def _addressed_so_far(self) -> str:
        """How what is being said now is known to be for Heliox, before its words are read: "wake" (the opening
        held the wake phrase), "button" (the microphone button started it), "follow_up" (Heliox's follow-up window
        or question is open, or a task the person started is running, and Heliox is not speaking over it), or ""."""
        if self._early_wake_heard():
            return "wake"
        if self._button_until and self._addressed():
            return "button"
        if self._wake_free_suppression_depth == 0:
            task_open = bool(self.task_open and self.task_open())
            if self.follow_up_remaining_seconds > 0 or self.question_open or task_open:
                return "follow_up"
        return ""

    def _warm_if_for_heliox(self, only: str = "") -> None:
        """Have the server open the cloud model's connection, without waiting for it, when the speech is for
        Heliox (and addressed the ``only`` way, when given). Unaddressed speech never warms anything."""
        warm = self.warm_model
        if warm is None:
            return
        try:
            addressed = self._addressed_so_far()
            if not addressed or (only and addressed != only):
                return
            loop = self._loop or asyncio.get_running_loop()
            loop.call_soon_threadsafe(self._call_warm, warm, addressed)
        except Exception:
            logger.debug("Could not ask for the model connection to be warmed", exc_info=True)

    def early_request_words(self, text: str, proof: dict[str, str]) -> tuple[str, str] | None:
        """(command, addressed) an early request may be started on, or None.

        Only for words already known to be addressed: the microphone button, or the wake phrase on one of the final
        rule's own proofs (the opening reading agreeing with Parakeet, or the whole-utterance check), judged by the same
        vocative rule. Never in a call, while Heliox is talking, or for a cut-off; never for fewer than three words or
        words that stop mid-sentence (the listener would wait for the rest and dispatch other words)."""
        from pilot.system.addressing import vocative_wake

        addressed = proof.get("addressed", "")
        if addressed not in {"wake", "button"} or self.in_call or self._wake_free_suppression_depth:
            return None
        if self._diagnostic_waiter is not None and not self._diagnostic_waiter.done():
            return None
        if addressed == "button":
            if not (self._button_until and self._addressed()):
                return None
            command = text.strip(" \t,.:;!?-")
        else:
            if self._addressed() and not self._button_until:
                return None  # said over Heliox: the cut-off rule decides on the final words
            wake = vocative_wake(self._canonical_wake(proof.get("wake_text", "")), proof.get("said", ""))
            if wake is None:
                return None
            spoken = vocative_wake(self._canonical_wake(text))
            command = spoken.command if spoken is not None else wake.command
        mark = text.rstrip()[-1:] if text.rstrip().endswith(tuple(_PAUSE_MARKS.strip())) else ""
        judged = command.rstrip(" .") + mark if mark and mark != "." else command
        if len(command.split()) < 3 or sounds_unfinished(judged):
            return None
        return command, addressed

    def _early_requests_per_turn(self) -> int:
        try:
            return max(0, int(getattr(self.config.conversation, "early_requests_per_turn", EARLY_REQUESTS_PER_TURN)))
        except Exception:
            return EARLY_REQUESTS_PER_TURN

    def _begin_early_request(self, text: str, proof: dict[str, str]) -> None:
        """A speculative pass has words known to be addressed: start the talk model on them now, as turn ``v<n>``,
        the id the dispatch will carry. Everything it says is held until that dispatch takes it, and dropped if the
        person carries on, the words settle differently or nothing is dispatched. A later pass with the same words
        keeps the running one; with other words it is dropped and the model asked again, at most
        conversation.early_requests_per_turn times an utterance."""
        hook = self.early_request
        if hook is None:
            return
        found = self.early_request_words(text, proof)
        if found is None:
            return
        command, addressed = found
        from pilot.conversation.provisional import normalise

        words = normalise(command)
        if self._early_turn and words == self._early_words:
            return  # the same question: the running request goes on
        if self._early_count >= self._early_requests_per_turn():
            self._drop_early_request("words_changed")
            return
        self._drop_early_request("words_changed")
        turn_id = f"v{self._turns + 1}"
        try:
            started = bool(hook(turn_id, command, addressed))
        except Exception:
            logger.debug("Could not start an early request", exc_info=True)
            return
        if started:
            from pilot.system import speech_trace

            self._early_count += 1
            self._early_turn, self._early_words = turn_id, words
            speech_trace.emit(
                "early request started",
                turn=turn_id,
                at=time.monotonic(),
                n=self._early_count,
                words=len(words.split()),
            )

    def _hum_at_turn_end(self, kept: asyncio.Future[str], proof: dict[str, str]) -> None:
        """The turn has ended at the candidate whose pass is ``kept``: when that pass's words are known to be addressed
        (the same rule as an early request), tell the server now, so the hum is decided as the turn ends instead of
        after the hand-over. If the pass is still running, as soon as it returns."""
        hook = self.turn_ended
        turn_id = f"v{self._turns + 1}"
        ended = getattr(self._recorder, "last_turn_ended_at", None)
        if hook is None or not isinstance(ended, float):
            return

        def decide(done: asyncio.Future[str]) -> None:
            if done.cancelled() or done.exception() is not None:
                return
            found = self.early_request_words(str(done.result() or ""), proof)
            if found is None:
                return
            from pilot.system import speech_trace

            speech_trace.emit("turn end reported", turn=turn_id, at=time.monotonic())
            try:
                hook(turn_id, found[0], found[1], ended)
            except Exception:
                logger.debug("Could not report the end of the turn", exc_info=True)

        if kept.done():
            decide(kept)
        else:
            kept.add_done_callback(decide)

    def _drop_early_request(self, reason: str) -> None:
        """Drop the early request of the utterance being heard, if one is running."""
        turn_id, self._early_turn, self._early_words = self._early_turn, "", ""
        if not turn_id or self.cancel_early_request is None:
            return
        try:
            self.cancel_early_request(turn_id, reason)
        except Exception:
            logger.debug("Could not drop an early request", exc_info=True)

    @staticmethod
    def _call_warm(warm: Any, addressed: str) -> None:
        try:
            warm(addressed)
        except Exception:
            logger.debug("Warming the model connection failed", exc_info=True)

    def get_stats(self) -> dict:
        """Return listener statistics."""
        recogniser = asr_process.recognisers().status()
        return {
            # The recognisers' process: {"stopped": False}, or what the person was told and what happened.
            "recogniser": recogniser,
            "running": self._running,
            # Heliox hears: listening, and every recogniser has finished its first inference (or failed or timed out
            # at it). One half of "ready" with "answers" and "speaks" (hearing_loading / hearing_ready on the bar).
            "hears": bool(
                self._running and self._warmed is not None and self._warmed.is_set() and not recogniser["stopped"]
            ),
            "warm_ms": dict(self.warm_ms),
            "wake_words": self.wake_words,
            "listening_for_command": self._listening_for_command,
            "language": self.last_detected_language,
            "configured_language": self.config.voice.language,
            "transcription_engine": self.config.voice.transcription_engine,
            **self._final_pass_status(),
            "whisper_model": self.config.voice.whisper_model,
            # Where the loaded Whisper runs ("cpu"/"cuda"; "" before it loads) and why (the GPU arbiter's reason).
            "whisper_device": next(iter(sorted({key[1] for key in _faster_whisper_model_cache})), ""),
            "whisper_device_reason": _faster_whisper_device_reason,
            "parakeet_device": getattr(getattr(self, "_parakeet_transcriber", None), "provider", None),
            "parakeet_device_reason": getattr(getattr(self, "_parakeet_transcriber", None), "device_reason", ""),
            "turn_detection": getattr(self.config.voice, "turn_detection", "smart_turn"),
            "turn_detector_ready": bool(self._turn_detector is not None and self._turn_detector.ready),
            "turn_detector_error": self._turn_detector.error if self._turn_detector is not None else "",
            "streaming_ready": bool(self._streaming is not None and self._streaming.ready),
            "streaming_error": self._streaming.error if self._streaming is not None else "",
            "last_transcription_engine": self.last_transcription_engine,
            "last_turn_probability": self._recorder.last_turn_probability,
            "last_endpoint_reason": self._recorder.last_endpoint_reason,
            "last_endpoint_ms": self._recorder.last_endpoint_ms,
            "last_voiced_seconds": self._recorder.last_voiced_seconds,
            "vad_recorder_active": self._recorder.is_active,
            "input_device": self._recorder.input_device,
            "input_device_name": self._recorder.input_device_name,
            "configured_input_device": self._recorder.preferred_device,
            "using_fallback_input": self._recorder.using_fallback_input,
            "input_device_notice": self._recorder.input_device_notice,
            "input_error": self._recorder.last_error,
            # What is wrong with the microphone now ("" when it works), and what Heliox told the person.
            "capture_problem": getattr(self._capture_watchdog, "problem", "") if self._capture_watchdog else "",
            "capture_notice": self.capture_notice,
            # "ok", "narrowband" (Bluetooth call mode), "quiet" or "clipping"; "" until enough speech was heard.
            "mic_quality": self._mic_quality.verdict,
            "capture_backend": self._recorder.capture_backend,
            "energy_threshold": self._recorder.energy_threshold,
            "adaptive_threshold_enabled": self._recorder.adaptive_threshold_enabled,
            "effective_energy_threshold": self._recorder.effective_energy_threshold,
            "noise_floor_rms": self._recorder.noise_floor_rms,
            "frames_received": self._recorder.frames_received,
            "last_frame_rms": self._recorder.last_frame_rms,
            "peak_frame_rms": self._recorder.peak_frame_rms,
            "last_above_threshold_at": self._recorder.last_above_threshold_at,
            "utterances_captured": self._recorder.utterances_captured,
            "transcripts_received": self.transcripts_received,
            "last_transcript": self.last_transcript,
            "last_transcription_ms": round(self.last_transcription_ms),
            "last_command_pipeline_ms": round(self.last_command_pipeline_ms),
            "follow_up_active": self.follow_up_remaining_seconds > 0,
            "follow_up_remaining_seconds": round(self.follow_up_remaining_seconds, 1),
            "continuous_conversation_enabled": self.config.voice.continuous_conversation_enabled,
            "wake_free_suppressed": self._wake_free_suppression_depth > 0,
        }


# Legacy function — now delegates to ContinuousVoiceListener
async def start_wake_word_listener(
    wake_word: str = "hey heliox",
    callback_command: str = "",
) -> str:
    """Start listening for a wake word in the background."""
    return (
        f"Wake word listener configured for '{wake_word}'. "
        "Use the voice_listener_start endpoint for continuous JARVIS-mode listening."
    )
