"""The first spoken turn of the day pays for nothing the later ones do not (the bench, 13 November: the screen read
took 0.55 to 0.75 s and the code handlers 0.25 s on the first model turn after start-up, 0.00 on every later one).

The screen is read from the wake phrase on, the request never waits for it beyond SCREEN_WAIT_SECONDS, the focused
window's module is imported off the event loop, and the modules the code handlers import on first use are imported
when the listener starts."""

from __future__ import annotations

import asyncio
import json
import time

import httpx

from pilot.conversation import layer as layer_module
from pilot.conversation import trace
from pilot.conversation.context import ContextSources, Screen
from pilot.conversation.fast_model import HttpFastModel
from pilot.conversation.layer import ConversationLayer

QUESTION = "How long does pasta take to cook?"


def _model(seen: list) -> HttpFastModel:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        if not body.get("stream"):  # the warm-up at the wake phrase, not the reply
            return httpx.Response(404)
        seen.append(body)
        event = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "About ten minutes. "}}
        return httpx.Response(200, content=f"data: {json.dumps(event)}\n\n".encode(), headers={"content-type": "x"})

    async def key() -> str:
        return "k"

    return HttpFastModel(
        provider="claude",
        name="claude-haiku-5-5",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        api_key=key,
    )


async def _ear(text: str, channel: str, key: str) -> str:
    return "spoken"


def _layer(model: HttpFastModel, read) -> ConversationLayer:
    return ConversationLayer(sink=_ear, model=lambda: model, hold_after=60.0, sources=ContextSources(screen_async=read))


async def test_the_screen_read_started_at_the_wake_phrase_is_used_by_the_turn():
    reads: list[float] = []
    read_done = asyncio.Event()

    async def read(local: bool):
        reads.append(time.monotonic())
        await asyncio.sleep(0.3)  # slower than the turn may wait, but started early enough
        read_done.set()
        return Screen("Notepad", "the shopping list")

    seen: list = []
    layer = _layer(_model(seen), read)
    layer.prewarm()  # the wake phrase
    # The person is still talking while the read runs; the question comes once it has finished. Awaited on the read
    # itself: a sleep a little longer than the read could end first on a busy machine.
    await read_done.wait()
    await asyncio.sleep(0)
    await layer.take(QUESTION)
    assert len(reads) == 1  # read once, at the wake phrase
    assert "the shopping list" in json.dumps(seen[0])


async def test_a_slow_screen_never_holds_the_request_beyond_the_bound():
    """A read that never finishes: the request still goes, without it, and the read is still running when it does.
    Order of events only; the ceiling catches a hang."""
    finished = asyncio.Event()  # never set: the read does not end during the turn
    read_done: list[bool] = []

    async def read(local: bool):
        await finished.wait()
        read_done.append(True)
        return Screen("Notepad", "never in time")

    seen: list = []
    layer = _layer(_model(seen), read)
    async with asyncio.timeout(5.0):
        await layer.take(QUESTION)
    assert seen and "never in time" not in json.dumps(seen[0])  # sent, without the screen
    assert read_done == []  # the read had not finished when the request went
    finished.set()  # let the read end, so no task is left pending when the test's loop closes
    async with asyncio.timeout(5.0):
        await asyncio.gather(*layer._background, return_exceptions=True)


async def test_a_read_from_long_before_the_turn_is_not_used(monkeypatch):
    now = [1000.0]
    texts = iter(["the old window", "the window now"])

    async def read(local: bool):
        return Screen("Notepad", next(texts))

    seen: list = []
    layer = _layer(_model(seen), read)
    layer._clock = lambda: now[0]
    layer.prewarm()
    await asyncio.sleep(0)  # the prewarm's tasks get their first turn
    await asyncio.gather(*layer._background, return_exceptions=True)  # the early read, to its end
    now[0] += layer_module.SCREEN_FRESH_SECONDS + 1
    await layer.take(QUESTION)
    sent = json.dumps(seen[0])
    assert "the window now" in sent and "the old window" not in sent


async def test_the_focused_window_is_read_off_the_event_loop(monkeypatch):
    from pilot.conversation import adapters

    threads: list[str] = []

    def active() -> tuple[str, str]:
        import threading

        threads.append(threading.current_thread().name)
        return "Notepad", "notes.txt"

    monkeypatch.setattr(adapters, "_active_window", active)
    server = type("S", (), {"_live": None, "config": None})()
    focus = await adapters.FocusSource(server).focus()
    assert focus is not None and focus.app == "Notepad"
    assert threads and threads[0] != "MainThread"


async def test_the_code_handlers_modules_are_imported_when_the_listener_starts(monkeypatch):
    """Imports only, read from the handlers' source: no handler is called."""
    import importlib

    from pilot.config import PilotConfig
    from pilot.server import PilotServer

    server = PilotServer(PilotConfig())
    imported: list[str] = []
    monkeypatch.setattr(importlib, "import_module", lambda name: imported.append(name))
    await server._warm_code_handlers()
    assert "pilot.agents.screen_vision" in imported  # the screen read's
    assert "pilot.workflows.user_profile" in imported  # read from _profile_request's own source
    # A request that becomes a task: its reply's sentences, and what its steps and approvals call.
    assert {"pilot.response_contract", "pilot.system.desktop_observe"} <= set(imported)
    assert {"pilot.live.spoken", "pilot.security.autorun_places", "pilot.system.late_start"} <= set(imported)
    assert all(name.startswith("pilot.") for name in imported)
