"""Glue between the layer and the rest of Heliox, kept thin so the layer itself depends on nothing else.

Everything that may not exist on a platform or in a test (the focused-app lookup, Live, the voice listener, the
profile, the budget) is reached through ``getattr`` and a ``try``; when a piece is missing the layer gets "not
available here" and carries on without it.

What the fast model is told about the screen (``conversation.share_screen_text``):

=====================  =================================  ====================================================
setting                model on this machine (Ollama)      cloud model (Claude, Gemini, OpenAI-compatible)
=====================  =================================  ====================================================
``auto`` (default)     app name + end of the focused field  app name only
``on``                 app name + end of the focused field  app name + end of the focused field
``off``                app name only                        app name only
=====================  =================================  ====================================================

"App name" is the display name ("VS Code", "Windows Terminal"), never the window title. The text is the last
400 characters of the focused editable field as Heliox Live read it (Live must be on; never a password field),
and it is left out whole when it looks like it holds a key or password. For Heliox's own window, password
managers and apps excluded from the timeline nothing is sent at all, in every row.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pilot.conversation.context import SCREEN_CHARS, ContextSources, Screen
from pilot.conversation.planner_context import screen_text_ok_for_planner

if TYPE_CHECKING:
    from pilot.live.focused_text_policy import AppAccess

logger = logging.getLogger("pilot.conversation.adapters")

SHARE_VALUES = ("auto", "on", "off")


@dataclass(frozen=True, slots=True)
class Focus:
    """The focused window as an OS backend reports it. ``text`` is only filled from Live's gated reader."""

    app: str
    title: str = ""
    text: str = ""
    editable: bool = False
    source: str = ""


def share_setting(value: Any) -> str:
    if value is True:
        return "on"
    if value is False:
        return "off"
    text = str(value or "auto").strip().casefold()
    return text if text in SHARE_VALUES else "auto"


def _never_read(app: str, title: str, excluded: list[str] | AppAccess) -> bool:
    from pilot.live.focused_text_policy import AppAccess

    access = excluded if isinstance(excluded, AppAccess) else AppAccess(excluded=tuple(str(n) for n in excluded))
    try:
        from pilot.workflows.manual_workflow_hook import _is_heliox_window_title

        heliox = _is_heliox_window_title(title)
    except Exception:
        heliox = "heliox" in f"{app} {title}".casefold()
    return access.refuses(app, title, is_heliox=heliox)


def _holds_secret(text: str) -> bool:
    from pilot.live.detectors import _SECRETS

    return any(pattern.search(text) for _label, pattern in _SECRETS)


def screen_for_model(
    focus: Focus | None,
    *,
    setting: str,
    model_local: bool,
    excluded_apps: list[str] | AppAccess,
    label: Callable[[str], str],
) -> Screen | None:
    """What may be said about the screen to this model. Pure: tested on every OS."""
    if focus is None or not focus.app or focus.app == "Unknown":
        return None  # not available on this platform, or nothing focused
    if _never_read(focus.app, focus.title, excluded_apps):
        return None
    try:
        name = label(focus.app) or ""
    except Exception:
        name = ""
    if not name:
        return None
    share = setting == "on" or (setting == "auto" and model_local)
    excerpt = ""
    if share and focus.source == "focused_field" and focus.editable and focus.text.strip():
        tail = " ".join(focus.text.split())[-SCREEN_CHARS:]
        excerpt = "" if _holds_secret(focus.text) else tail
    return Screen(app=name, excerpt=excerpt)


class FocusSource:
    """The focused app and, through Live, the focused field's text. Each part answers None when unavailable.

    Live's observation is the only place text comes from, so Live's own gates (password fields, Heliox's window,
    password managers, excluded apps) apply before this layer adds its own. The app name without Live comes
    from ``pilot.agents.screen_vision._get_active_window``, which has a backend for Windows, macOS and Linux and
    reports "Unknown" where it cannot tell.
    """

    def __init__(self, server: Any, *, timeout: float = 0.4) -> None:
        self._server = server
        self._timeout = timeout

    def _live_observation(self) -> Any:
        live = getattr(self._server, "_live", None)
        config = getattr(getattr(self._server, "config", None), "live", None)
        if live is None or not getattr(config, "enabled", False):
            return None
        # Needed from Live: a public ``current_observation()``; until then its last look is read directly.
        getter = getattr(live, "current_observation", None)
        return getter() if callable(getter) else getattr(live, "_last_obs", None)

    async def focus(self) -> Focus | None:
        from pilot.live.focused_text_policy import access_of

        if not access_of(getattr(self._server, "config", None)).may_look:
            return None  # the person has not chosen which apps, or chose none: the window in front is not looked at
        obs = self._live_observation()
        if obs is not None:
            return Focus(
                app=str(getattr(obs, "app", "") or ""),
                title=str(getattr(obs, "title", "") or ""),
                text=str(getattr(obs, "text", "") or ""),
                editable=bool(getattr(obs, "editable", False)),
                source=str(getattr(obs, "source", "") or ""),
            )
        try:
            async with asyncio.timeout(self._timeout):  # not wait_for: it can lose a cancellation before 3.12
                app, title = await asyncio.to_thread(_active_window)
        except Exception:
            return None
        return Focus(app=str(app or ""), title=str(title or "")) if app else None


def _active_window() -> tuple[str, str]:
    """The focused window's app and title, in a worker thread. The import is here, not on the event loop: the first
    import of pilot.agents.screen_vision held the first turn of the day for 0.55 to 0.75 s (the bench, 13 November)."""
    from pilot.agents.screen_vision import _get_active_window

    return _get_active_window()


def _app_label(process: str) -> str:
    from pilot.system.app_names import app_label

    return app_label(process)


def _heard_of(server: Any, text: str) -> str:
    """Of a sentence the person talked over, what the voice says was heard: the speech coordinator's ``heard_of``
    (the pieces played in full and the cut piece's words in proportion to its played seconds, for Heliox's own
    voices). The whole sentence when the voice cannot tell (the system voices) or reports nothing."""
    coordinator = getattr(server, "_speech_coordinator", None)
    report = getattr(coordinator, "heard_of", None)
    if not callable(report):
        return text
    heard = report(text)
    return text if heard is None else str(heard)


def _offer_kind(request: str) -> str:
    """A stable name for an offer made in a reply, so "don't offer that" silences it: "list-biggest-folders" (the
    offers keep it as "reply:list-biggest-folders")."""
    words = re.findall(r"[a-z0-9]+", request.casefold())
    return "-".join(word for word in words if word not in {"the", "a", "an", "your", "my", "for", "you"})[:48]


def _offer_in_reply(server: Any, text: str, request: str, why: str) -> str:
    """The offer's id when a reply may offer this now, else "": the offers' own rules, through
    pilot.personal.wiring.offer_in_reply, which counts the offer when it is made. Until that function is there, no
    reply offers anything (the safe side: never an offer the person turned off)."""
    try:
        from pilot.personal.wiring import offer_in_reply
    except ImportError:
        return ""
    return str(offer_in_reply(server, _offer_kind(request), text, request, why) or "")


# The interaction a typed turn is being answered in (typed_turn sets it). The server starts the interaction and marks
# the request active before the conversation layer is asked, so without this the talk model was told "Heliox is
# working on: <the very words it was answering> (Planning the safest useful action)", and in the live run of 26
# November it answered "Heliox is already on that, it will show on screen" while no task existed.
_ANSWERING: contextvars.ContextVar[str] = contextvars.ContextVar("heliox_answering_interaction", default="")


def _task_state(server: Any, layer: Any) -> dict[str, Any]:
    """What Heliox is really doing, for the talk model and for the check on its reply: a request being worked on
    (never the turn being answered), the requests queued behind it, an approval waiting, and the last result.
    ``"known": True`` says the lists are the truth, so their being empty means nothing runs."""
    state: dict[str, Any] = {"known": True, "queued": []}
    runtime = getattr(server, "_interaction_runtime", None)
    snapshot = runtime.status() if runtime is not None else {}
    pending = getattr(server, "_pending_confirms", None) or {}
    if pending:
        state["approval_waiting"] = True
    own = _ANSWERING.get()
    if (
        getattr(server, "_interactive_request_active", False)
        and snapshot.get("active")
        and not (own and str(snapshot.get("interaction_id") or "") == own)
    ):
        state["running"] = str(snapshot.get("user_input") or "")[:160]
        state["phase"] = str(snapshot.get("message") or "")[:80]
    reserved = str(getattr(server, "_queued_reserved_task_id", "") or "")
    for task_id, _token, params in list(getattr(server, "_queued_execute_requests", None) or ())[:5]:
        if task_id != reserved and isinstance(params, dict):
            state["queued"].append(str(params.get("input") or "")[:120])
    if layer is not None and layer.last_result:
        state["last_result"] = layer.last_result[:240]
    said = list(getattr(server, "__dict__", {}).get("_recent_work_said") or ())
    if said:
        state["said"] = said  # a trigger's fire, a late check, a review's remark: told, so done
    return state


# Words that make the person's home relevant ("near home", "around here", the weather).
_HOME_WORDS = re.compile(r"\b(?:home|near me|nearby|near here|around here|local|this city|my city|weather)\b", re.I)
_HOME_FACT = re.compile(
    r"\b(?:i live in|i'm living in|i am living in|i moved to|i'm based in|i am based in|i'm from)\b", re.I
)


def personal_in_prompt(server: Any, model: Any = None) -> bool:
    """Whether anything about the person may go to ``model``: its prompt or its history. The one place this is
    decided (conversation.share_profile). True for a model on this computer, whatever the setting; for any other
    model, True under "auto" (today's behaviour: the name, the answer style and the parts of the profile that bear on
    what is asked), False under "off". ``model`` is the model object the words go to (its ``local``), or None to
    decide from the configured model. pilot.personal.never_kept/never_sent hold on top, under every value."""
    if _is_local_model(server, model):
        return True
    conv = getattr(getattr(server, "config", None), "conversation", None)
    return str(getattr(conv, "share_profile", "auto") or "auto").casefold() != "off"


def _is_local_model(server: Any, model: Any) -> bool:
    local = getattr(model, "local", None) if model is not None else None
    if isinstance(local, bool):
        return local
    from pilot.security.guard_changes import model_destination

    try:
        settings = getattr(getattr(server, "config", None), "model", None)
        plain = settings.__dict__ if hasattr(settings, "__dict__") else dict(settings or {})
        return model_destination(dict(plain)) == ""
    except Exception:
        return False


def _conversation_model(server: Any) -> Any:
    layer = getattr(server, "_conversation", None)
    try:
        return layer._model() if layer is not None else None
    except Exception:
        return None


def _profile_lines(server: Any, text: str = "", local: bool | None = None) -> list[str]:
    """The person's profile lines for one turn.

    With a model on this computer, every line (the first PROFILE_LINES of them). With a cloud model only what the
    answer needs: the name and the answer style always (they shape every reply), stated preferences, and a person or
    fact only when the words bear on it (pilot.personal.context.relevant_lines: a name, "my manager", a shared word;
    the home when the words are about home or nearby). Never the whole profile on every turn."""
    profile = getattr(server, "_user_profile", None)
    if profile is None or not personal_in_prompt(server, _conversation_model(server)):
        return []
    lines = prioritise_profile(list(profile.context_lines()))
    if local is None:
        local = _model_local(server)
    if local or not text:
        return lines if local else [line for line in lines if line.startswith(("Call them", "Answer style"))]
    from pilot.personal.context import relevant_lines

    try:
        data = profile.get()
    except Exception:
        data = {}
    chosen = [line for line in lines if line.startswith("Call them")]
    chosen += relevant_lines(text, profile=data)
    if _HOME_WORDS.search(text):
        chosen += [line for line in lines if line.startswith("About them") and _HOME_FACT.search(line)]
    seen: set[str] = set()
    return [line for line in chosen if not (line in seen or seen.add(line))]


def _things_due(server: Any, text: str) -> str:
    """The to-do and reminder line for this turn (pilot.conversation.due): asked of the stores the server has, under
    the same rule as every personal line (personal_in_prompt); "" when a store is missing or nothing bears on it."""
    model = _conversation_model(server)
    if not text or not personal_in_prompt(server, model):
        return ""
    todos = getattr(server, "_todos", None)
    reminders = getattr(server, "_reminders", None)
    if todos is None and reminders is None:
        return ""
    from datetime import datetime

    from pilot.conversation.due import due_line

    now = getattr(server, "_wall_clock", None)
    try:
        return due_line(
            text,
            todos=todos.open_items() if todos is not None else [],
            reminders=reminders.list() if reminders is not None else [],
            now=now() if callable(now) else datetime.now(),
            local=_is_local_model(server, model),
        )
    except Exception:
        logger.debug("Could not read the to-dos and reminders for the context", exc_info=True)
        return ""


def _model_local(server: Any) -> bool:
    layer = getattr(server, "_conversation", None)
    try:
        return bool(getattr(layer._model(), "local", False)) if layer is not None else False
    except Exception:
        return False


def _speaks_aloud(server: Any) -> bool:
    """The voice's "Speak aloud" setting (voice.speak_aloud); on when the server has none."""
    speaks = getattr(server, "_speaks_aloud", None)
    return bool(speaks()) if callable(speaks) else True


def _answer_length(server: Any) -> str:
    profile = getattr(server, "_user_profile", None)
    if not personal_in_prompt(server, _conversation_model(server)):
        return ""  # the answer-length line is the person's own stated style
    try:
        style = (profile.get() or {}).get("style") or {} if profile is not None else {}
    except Exception:
        return ""
    return str(style.get("length") or "")


def _people(server: Any) -> dict[str, str]:
    """The people the person named ("manager" -> "Priya"), for the planner's hand-over: the planner's model is the
    configured one, so the setting is asked about it."""
    profile = getattr(server, "_user_profile", None)
    if not personal_in_prompt(server):
        return {}
    try:
        return dict(profile.people_by_relation()) if profile is not None else {}
    except Exception:
        return {}


_PROFILE_ORDER = ("Call them", "Answer style", "Preference", "About them", "Person they know")


def prioritise_profile(lines: list[str]) -> list[str]:
    """The name, answer style and preferences first (the profile stores oldest first), newest first within each."""

    def rank(line: str) -> int:
        return next((i for i, prefix in enumerate(_PROFILE_ORDER) if line.startswith(prefix)), len(_PROFILE_ORDER))

    return [line for _i, line in sorted(enumerate(lines), key=lambda item: (rank(item[1]), -item[0]))]


def _status(server: Any) -> dict[str, Any]:
    runtime = getattr(server, "_interaction_runtime", None)
    return runtime.status() if runtime is not None else {}


def _prepare_speech(server: Any, text: str) -> None:
    """The speech worker synthesises ``text`` ahead (a no-op for the system voice or a failed local voice)."""
    from pilot.system.local_tts_worker import prepare_local_speech

    prepare_local_speech(server.config.voice, text)


def _ready_made(server: Any, text: str) -> bool:
    """The voice has ``text``'s audio made ahead (pilot.system.fixed_speech): saying it plays that audio at once. False
    with the system voice and before the local voice has made it, so a sound that must not wait is left out."""
    from pilot.system.local_tts_worker import made_ahead
    from pilot.system.voice import _prepare_spoken_text

    return made_ahead(server.config.voice, _prepare_spoken_text(text))


def _turn_ended() -> float | None:
    """When the person's last word ended (time.monotonic), set by the listener for each voice dispatch."""
    from pilot.system.voice import voice_turn_ended_at

    return voice_turn_ended_at.get()


def _turn_addressed() -> str:
    """How the person addressed this turn, as the listener reports it (see pilot.system.voice)."""
    from pilot.system.voice import voice_turn_addressed

    return str(voice_turn_addressed.get() or "")


def _not_understood(server: Any) -> None:
    """Tell the listener the last turn was not understood, so its follow-up window is not extended."""
    listener = getattr(server, "_voice_listener", None)  # None when voice is off
    if listener is not None:
        listener.note_not_understood()


async def offer_to_live(server: Any, text: str) -> Any:
    """Offer an addressed turn to Heliox Live before any road takes it (pilot.personal.wiring.live_hold). None: go on
    with the words as they are. Otherwise ``say`` is said now and ``proceed`` is the request to go on with, or None.

    A held turn runs nothing: Live's one short question ends in "?", so the follow-up window opens as for any
    question Heliox asks, and the person's answer comes back through here as the next turn. Never raises.
    """
    from pilot.personal.wiring import live_hold

    return await live_hold(server, text)


def forget_live_turn(server: Any, text: str) -> None:
    """A first half replaced by the whole sentence: Live no longer compares the joined sentence against it (it would
    read the one sentence as a correction of its first half)."""
    turns = getattr(getattr(getattr(server, "_live", None), "turns", None), "turns", None)
    if turns is None or not text:
        return
    try:
        from pilot.live import spoken

        written = {text, spoken.to_written(text)}
        for turn in reversed(list(turns)):
            if getattr(turn, "text", None) in written:
                turns.remove(turn)
                break
    except Exception:
        logger.debug("Live could not forget the withdrawn half", exc_info=True)


def drop_live_hold(server: Any) -> None:
    """A new conversation: Live forgets a question it was waiting on and the turns it compared against, and a card it
    raised before is no longer given to the model as context (pilot.live.conversation_link)."""
    link = getattr(server, "_live_link", None)
    if link is not None:
        try:
            link.new_conversation()
        except Exception:
            logger.debug("The Live link could not start a new conversation", exc_info=True)
    drop = getattr(getattr(server, "_live", None), "drop_held", None)
    if callable(drop):
        try:
            drop()
        except Exception:
            logger.debug("Live could not drop its held turn", exc_info=True)


def layer_for(server: Any) -> Any:
    """The server's conversation layer, built on first use from what the server already has."""
    existing = getattr(server, "_conversation", None)
    if existing is not None:
        return existing
    from pilot.conversation.fast_model import build_fast_model, describe_setup
    from pilot.conversation.layer import ConversationLayer

    cache: dict[str, Any] = {}

    def settings() -> Any:
        return getattr(server.config, "conversation", None)

    def model() -> Any:
        config = server.config
        model_cfg = config.model
        conv = settings()
        from pilot.models.model_place import model_on_this_computer

        signature = (
            model_cfg.provider,
            model_cfg.cloud_provider,
            model_cfg.cloud_model,
            model_cfg.ollama_model,
            getattr(model_cfg, "ollama_base_url", ""),
            model_on_this_computer(model_cfg),  # a host name's lookup came in: built again with the answer
            tuple(sorted(vars(conv).items())) if conv is not None else (),
        )
        if cache.get("signature") != signature:
            cache["signature"] = signature
            cache["model"] = build_fast_model(
                config,
                vault=getattr(server, "_vault", None),
                router=getattr(server, "_model_router", None),
                budget=getattr(server, "_budget_tracker", None),
            )
            built = cache["model"]
            logger.info(
                "Conversation model: %s (%s, %s)",
                getattr(built, "name", "none"),
                describe_setup(config),
                "streamed" if getattr(built, "streams", False) else "one piece",
            )
        return cache["model"]

    async def sink(text: str, channel: str, key: str) -> str:
        outcome = await server._speak_companion_text(text, channel=channel, dedupe_key=key)
        return str(getattr(outcome, "status", "error"))

    def user_speaking() -> bool:
        listener = getattr(server, "_voice_listener", None)
        return bool(listener is not None and getattr(listener, "user_is_speaking", False))

    focus = FocusSource(server)

    async def screen(model_local: bool) -> Screen | None:
        from pilot.live.focused_text_policy import access_of

        conv = settings()
        return screen_for_model(
            await focus.focus(),
            setting=share_setting(getattr(conv, "share_screen_text", "auto")),
            model_local=model_local,
            excluded_apps=access_of(server.config),
            label=_app_label,
        )

    async def asked_look() -> tuple[Screen | None, str]:
        """The app in front by its name, for one question the person asked about it: never its title, and nothing at all
        of an app Heliox never reads, as always here. And the line the planner reads if it is handed over."""
        from pilot.agents.screen_vision import front_line
        from pilot.live.focused_text_policy import access_of

        app, title = await server._screen_vision.front_for_request()
        line = front_line(app, title)
        if not app or access_of(server.config).never(app, title):
            return None, line
        return Screen(app=_app_label(app) or app), line

    layer: Any = None
    sources = ContextSources(
        profile_lines=lambda text="": _profile_lines(server, text),
        answer_length=lambda: _answer_length(server),
        people=lambda: _people(server),
        personal=lambda: personal_in_prompt(server, _conversation_model(server)),
        things_due=lambda text: _things_due(server, text),
        offer_in_reply=lambda text, request, why: _offer_in_reply(server, text, request, why),
        heard_of=lambda text: _heard_of(server, text),
        task_state=lambda: _task_state(server, layer),
        screen_async=screen,
        look_wanted=lambda text: server._look_wanted(text),
        asked_look=asked_look,
    )
    layer = ConversationLayer(
        sink=sink,
        model=model,
        sources=sources,
        # Active once the server's model stack is up (set in start()); a server built without it keeps the old path.
        enabled=lambda: (
            bool(getattr(settings(), "enabled", True)) and getattr(server, "_model_router", None) is not None
        ),
        user_speaking=user_speaking,
        task_status=lambda: _status(server),
        prepare=lambda text: _prepare_speech(server, text),
        turn_ended=_turn_ended,
        search_url=lambda: str(getattr(settings(), "search_url", "") or ""),
        addressed=_turn_addressed,
        not_understood=lambda: _not_understood(server),
        screen_text_ok=lambda: screen_text_ok_for_planner(server.config),
        provisional_setting=lambda: str(getattr(settings(), "provisional_answers", "auto") or "auto"),
        provisional_drops_per_day=lambda: int(getattr(settings(), "early_request_drops_per_day", 200)),
        # The short sound while an answer is on its way is speech too: none with "Speak aloud" off.
        acknowledge=lambda: bool(getattr(settings(), "acknowledge", True)) and _speaks_aloud(server),
        ready_made=lambda text: _ready_made(server, text),
        disagree=lambda: str(getattr(settings(), "disagree", "when_it_matters") or "when_it_matters"),
    )
    server._conversation = layer
    return layer


TYPED_SOURCES = frozenset({"interactive", "text", "chat"})


@dataclass
class TypedTurn:
    """What a typed message became: answered in the chat (``response``), or a request for the pipeline."""

    done: bool
    response: dict[str, Any] | None = None
    planner_input: str = ""
    quick_plan: Any = None
    context: Any = None  # the conversation before the request (planner_context.HandoverContext)
    turn: Any = None  # the layer's own turn of a handed-over request: told how the task ended (TurnResult.finish)


async def typed_turn(server: Any, text: str, ws: Any, notify: Any) -> TypedTurn | None:
    """Typed chat through the same layer as voice: router, streamed reply, hand-over and quick road.

    The reply streams into the chat view as ``token_stream`` notifications (the view already shows them as they
    arrive) and keeps its markdown; the final text comes back as the task result. ``notify`` builds a
    notification message (the server's ``_notification``). None: the layer is off and the planner road applies.
    """

    async def chat_sink(chunk: str, channel: str, key: str) -> str:
        await ws.send(notify("token_stream", {"token": chunk}))
        return "spoken"

    answering = _ANSWERING.set(str(getattr(server, "_active_interaction_id", "") or ""))
    try:
        turn = await layer_for(server).take(text, source="typed", sink=chat_sink)
    finally:
        _ANSWERING.reset(answering)
    if turn is None:
        return None
    if turn.done:
        reply = "".join(turn.spoken).strip()
        return TypedTurn(
            done=True,
            response={
                "status": "success",
                "conversational": True,
                "dry_run": False,
                "results": [],
                "message": reply,
                "explanation": reply,
            },
        )
    return TypedTurn(
        done=False,
        planner_input=turn.planner_input or text,
        quick_plan=turn.quick.plan if turn.quick is not None else None,
        context=turn.context,
        turn=turn,
    )
