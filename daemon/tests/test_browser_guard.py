"""Heliox's automated browser reaches the network only through its filtering proxy (pilot.system.browser_guard).

Fakes only: a fake resolver (tests/fake_outbound.py) and a fake upstream, a small server on 127.0.0.1 that the
proxy's connector is pointed at whatever judged address it asks for. The proxy itself runs on 127.0.0.1. No browser
is started here and nothing leaves this computer.
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest

from pilot.system import browser, browser_guard
from pilot.timeouts import bounded
from tests import fake_outbound

# A safety net only: no test waits on time to order events; a broken proxy fails here instead of hanging.
LIMIT = 10

PUBLIC = "93.184.216.34"


class Upstream:
    """A fake site: answers a plain http request, or echoes a tunnel's bytes, and records what it was sent."""

    def __init__(self) -> None:
        self.received: list[bytes] = []
        self.server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> Upstream:
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        data = await reader.read(65536)
        self.received.append(data)
        if data.startswith((b"GET ", b"POST ")):
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: keep-alive\r\n\r\nhello")
        else:
            writer.write(b"echo:" + data)
        await writer.drain()
        writer.close()

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()


@pytest.fixture
async def site(monkeypatch):
    upstream = await Upstream().start()
    yield upstream
    await upstream.close()


async def _guard(monkeypatch, site: Upstream, answers: dict, calls: list | None = None):
    fake_outbound.install(monkeypatch, answers=answers, calls=calls)
    monkeypatch.setattr(browser_guard, "proxy_for", lambda *_a, **_k: None)
    dialled: list[tuple[str, int]] = []

    async def connector(address: str, port: int):
        dialled.append((address, port))
        return await asyncio.open_connection("127.0.0.1", site.port)

    guard = await browser_guard.BrowserGuard(connector=connector).start()
    return guard, dialled


async def _send(guard: browser_guard.BrowserGuard, data: bytes, *, then: bytes = b"") -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", guard.port)
    writer.write(data)
    await writer.drain()
    if then:
        head = await bounded(reader.readuntil(b"\r\n\r\n"), LIMIT)
        writer.write(then)
        await writer.drain()
        rest = await bounded(reader.read(65536), LIMIT)
        writer.close()
        return head + rest
    answer = await bounded(reader.read(65536), LIMIT)
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()
    return answer


async def test_a_tunnel_to_a_public_name_goes_to_the_judged_address_without_reading_it(monkeypatch, site) -> None:
    guard, dialled = await _guard(monkeypatch, site, {"shop.example": [PUBLIC]})
    try:
        answer = await _send(guard, b"CONNECT shop.example:443 HTTP/1.1\r\nHost: shop.example:443\r\n\r\n", then=b"tls")
    finally:
        await bounded(guard.close(), LIMIT)

    assert answer.startswith(b"HTTP/1.1 200")
    assert answer.endswith(b"echo:tls")  # the bytes went through untouched
    assert dialled == [(PUBLIC, 443)]


async def test_a_public_looking_name_that_resolves_to_this_computer_is_refused(monkeypatch, site) -> None:
    guard, dialled = await _guard(monkeypatch, site, {"rebind.example": ["127.0.0.1"]})
    try:
        answer = await _send(guard, b"CONNECT rebind.example:443 HTTP/1.1\r\n\r\n")
    finally:
        await bounded(guard.close(), LIMIT)

    assert answer.startswith(b"HTTP/1.1 403")
    assert dialled == []
    assert [(r.host, r.reason) for r in guard.refusals] == [("rebind.example", "on this computer")]
    assert guard.refusals[0].text.startswith("I don't fetch from addresses on this computer or your own network")


@pytest.mark.parametrize(
    "target",
    [
        b"GET http://169.254.169.254/latest/meta-data/ HTTP/1.1\r\n\r\n",
        b"GET http://10.0.0.7/admin HTTP/1.1\r\n\r\n",
        b"GET http://[::ffff:192.168.1.1]/ HTTP/1.1\r\n\r\n",
        b"CONNECT 127.1:8443 HTTP/1.1\r\n\r\n",
        b"CONNECT [64:ff9b::7f00:1]:443 HTTP/1.1\r\n\r\n",
        b"CONNECT printer.lan:443 HTTP/1.1\r\n\r\n",
        b"GET http://localhost:8080/ HTTP/1.1\r\n\r\n",
        b"GET http://0x7f000001/ HTTP/1.1\r\n\r\n",
    ],
)
async def test_every_local_form_is_refused_in_the_browser_too(monkeypatch, site, target) -> None:
    guard, dialled = await _guard(monkeypatch, site, {})
    try:
        answer = await _send(guard, target)
    finally:
        await bounded(guard.close(), LIMIT)
    assert answer.startswith(b"HTTP/1.1 403") and dialled == []


async def test_a_plain_http_request_is_sent_in_origin_form_and_answered_with_connection_close(
    monkeypatch, site
) -> None:
    guard, dialled = await _guard(monkeypatch, site, {"news.example": [PUBLIC]})
    try:
        answer = await _send(
            guard,
            b"GET http://news.example/today?x=1 HTTP/1.1\r\nHost: news.example\r\n"
            b"Proxy-Connection: keep-alive\r\nProxy-Authorization: Basic eA==\r\n\r\n",
        )
    finally:
        await bounded(guard.close(), LIMIT)

    sent = site.received[0]
    assert sent.startswith(b"GET /today?x=1 HTTP/1.1\r\n")
    assert b"Proxy-" not in sent and b"Connection: close" in sent
    assert dialled == [(PUBLIC, 80)]
    assert b"Connection: close" in answer and b"keep-alive" not in answer.lower()
    assert answer.endswith(b"hello")


async def test_each_request_looks_the_name_up_once(monkeypatch, site) -> None:
    calls: list[str] = []
    guard, dialled = await _guard(monkeypatch, site, {"flip.example": [[PUBLIC], ["127.0.0.1"]]}, calls)
    try:
        first = await _send(guard, b"CONNECT flip.example:443 HTTP/1.1\r\n\r\n", then=b"x")
        second = await _send(guard, b"CONNECT flip.example:443 HTTP/1.1\r\n\r\n")
    finally:
        await bounded(guard.close(), LIMIT)

    assert first.startswith(b"HTTP/1.1 200") and second.startswith(b"HTTP/1.1 403")
    assert calls == ["flip.example", "flip.example"]
    assert dialled == [(PUBLIC, 443)]  # the second answer, 127.0.0.1, was never dialled


async def test_an_approved_local_host_is_reached_and_no_other(monkeypatch, site) -> None:
    guard, dialled = await _guard(monkeypatch, site, {"nas": ["192.168.1.20"]})
    guard.approve("nas", ["192.168.1.20"])
    try:
        allowed = await _send(guard, b"GET http://nas/status HTTP/1.1\r\nHost: nas\r\n\r\n")
        other = await _send(guard, b"GET http://192.168.1.21/ HTTP/1.1\r\n\r\n")
    finally:
        await bounded(guard.close(), LIMIT)

    assert allowed.startswith(b"HTTP/1.1 200") and other.startswith(b"HTTP/1.1 403")
    assert dialled == [("192.168.1.20", 80)]


async def test_an_approved_name_that_now_resolves_elsewhere_is_refused(monkeypatch, site) -> None:
    guard, dialled = await _guard(monkeypatch, site, {"nas": ["192.168.1.99"]})
    guard.approve("nas", ["192.168.1.20"])
    try:
        answer = await _send(guard, b"GET http://nas/ HTTP/1.1\r\n\r\n")
    finally:
        await bounded(guard.close(), LIMIT)

    assert answer.startswith(b"HTTP/1.1 403") and dialled == []
    assert "not to the address you approved" in guard.refusals[0].text


async def test_a_request_that_is_not_a_proxy_request_is_refused(monkeypatch, site) -> None:
    guard, dialled = await _guard(monkeypatch, site, {})
    try:
        answer = await _send(guard, b"GET /relative HTTP/1.1\r\nHost: x\r\n\r\n")
        scheme = await _send(guard, b"GET ftp://files.example/ HTTP/1.1\r\n\r\n")
    finally:
        await bounded(guard.close(), LIMIT)
    assert answer.startswith(b"HTTP/1.1 400") and scheme.startswith(b"HTTP/1.1 400") and dialled == []


async def test_closing_the_guard_ends_open_tunnels(monkeypatch, site) -> None:
    guard, _ = await _guard(monkeypatch, site, {"slow.example": [PUBLIC]})
    reader, writer = await asyncio.open_connection("127.0.0.1", guard.port)
    writer.write(b"CONNECT slow.example:443 HTTP/1.1\r\n\r\n")
    await writer.drain()
    assert (await bounded(reader.readuntil(b"\r\n\r\n"), LIMIT)).startswith(b"HTTP/1.1 200")

    await bounded(guard.close(), LIMIT)

    assert guard._tasks == set()
    writer.close()


# ── The launch ──────────────────────────────────────────────────────


class _FakeChromium:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def launch(self, **kwargs):
        self.calls.append(kwargs)
        return object()


async def test_the_browser_is_launched_with_the_proxy_as_its_only_route() -> None:
    playwright = type("PW", (), {"chromium": _FakeChromium()})()
    guard = await browser_guard.BrowserGuard().start()
    try:
        await browser_guard.launch(playwright, guard, headless=True, args=["--x"])
    finally:
        await bounded(guard.close(), LIMIT)

    call = playwright.chromium.calls[0]
    assert call["proxy"] == {"server": guard.server, "bypass": ""}
    args = call["args"]
    assert args[0] == "--x"
    assert args[-len(browser_guard.LOCKED_ARGS) :] == list(browser_guard.LOCKED_ARGS)
    assert f"--proxy-server={guard.server}" in args
    assert (
        "--proxy-bypass-list=<-loopback>" in args
        and "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1" in args
    )


async def test_the_browser_is_not_launched_without_a_running_guard() -> None:
    playwright = type("PW", (), {"chromium": _FakeChromium()})()
    with pytest.raises(RuntimeError, match="filtering proxy is not running"):
        await browser_guard.launch(playwright, browser_guard.BrowserGuard(), headless=True)
    assert playwright.chromium.calls == []


# ── What a browser step may open ────────────────────────────────────


@pytest.mark.parametrize(
    ("url", "opened"),
    [
        ("https://example.com/a", "https://example.com/a"),
        ("example.com", "https://example.com"),
        ("localhost:3000", "https://localhost:3000"),
        ("about:blank", "about:blank"),
        ("file:///C:/Users/me/page.html", "file:///C:/Users/me/page.html"),
    ],
)
def test_a_browser_step_opens_web_pages_and_local_files(url, opened) -> None:
    assert browser.browser_address(url) == opened


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,<h1>x</h1>",
        "view-source:https://example.com",
        "chrome://settings",
        "ftp://files.example/x",
        "file://fileserver/share/secret.txt",
        "file:////fileserver/share/secret.txt",
    ],
)
def test_a_browser_step_refuses_other_schemes_and_shared_files(url) -> None:
    with pytest.raises(ValueError, match="The browser opens"):
        browser.browser_address(url)


def test_a_browser_step_to_a_local_file_obeys_the_file_rules(tmp_path) -> None:
    from pilot.actions import Action, ActionType, BrowserParams
    from pilot.config import PilotConfig
    from pilot.security.validator import ActionValidator, ValidationError

    protected = tmp_path / "private"
    config = PilotConfig()
    config.restrictions.protected_folders = [str(protected)]
    validator = ActionValidator(config)
    inside = (protected / "notes.html").as_uri()
    outside = (tmp_path / "page.html").as_uri()

    for kind in (ActionType.BROWSER_NAVIGATE, ActionType.BROWSER_NEW_TAB):
        with pytest.raises(ValidationError, match="protected folder"):
            validator.validate_action(Action(action_type=kind, parameters=BrowserParams(url=inside)))
        validator.validate_action(Action(action_type=kind, parameters=BrowserParams(url=outside)))
        with pytest.raises(ValidationError, match="files on this computer only"):
            validator.validate_action(Action(action_type=kind, parameters=BrowserParams(url="file://srv/share/x")))


async def test_a_step_to_an_approved_address_lets_the_session_reach_that_host(monkeypatch) -> None:
    from pilot.actions import Action, ActionType, BrowserParams
    from pilot.agents.executor import Executor

    monkeypatch.setattr(browser, "_guard", None)
    monkeypatch.setattr(browser, "_pending_approvals", {})
    local = Action(
        action_type=ActionType.BROWSER_NAVIGATE,
        parameters=BrowserParams(url="http://nas/status", local_addresses=["192.168.1.20"]),
    )
    public = Action(action_type=ActionType.BROWSER_NAVIGATE, parameters=BrowserParams(url="https://example.com"))

    Executor._approve_browser_address(local)
    Executor._approve_browser_address(public)

    assert browser._pending_approvals == {"nas": ("192.168.1.20",)}


# ── The quiet line for a page's own refused requests ────────────────


class _NoisyPage:
    """A page whose loading makes the guard refuse ``count`` of its own requests to a local address."""

    def __init__(self, guard: browser_guard.BrowserGuard, count: int, reason: str) -> None:
        self.guard, self.count, self.reason = guard, count, reason
        self.main_frame = object()

    def on(self, *_args) -> None:
        return None

    def remove_listener(self, *_args) -> None:
        return None

    async def goto(self, url: str, **_options):
        from pilot.system.outbound import OutboundRefused

        for _ in range(self.count):
            self.guard._refuse(OutboundRefused("192.168.1.1" if "network" in self.reason else "127.0.0.1", self.reason))
        return type("Response", (), {"status": 200, "request": None})()

    async def title(self) -> str:
        return "Shop"


@pytest.mark.parametrize(
    ("count", "reason", "line"),
    [
        (
            3,
            "on this computer",
            "While it loaded, the page tried to reach an address on this computer 3 times; I stopped those.",
        ),
        (
            1,
            "on this computer",
            "While it loaded, the page tried to reach an address on this computer once; I stopped it.",
        ),
        (
            2,
            "on the local network",
            "While it loaded, the page tried to reach an address on this computer or your own network 2 times; I "
            "stopped those.",
        ),
    ],
)
async def test_a_pages_refused_requests_become_one_quiet_notice(monkeypatch, count, reason, line) -> None:
    guard = browser_guard.BrowserGuard()
    page = _NoisyPage(guard, count, reason)
    monkeypatch.setattr(browser, "_guard", guard)

    async def get_page(_tab_index: int = -1):
        return page

    monkeypatch.setattr(browser, "_get_page", get_page)

    output = await browser.browser_navigate("https://shop.example/")

    assert output.notice == line
    assert line not in str(output)  # a notice is shown in the window and kept in the receipt, never spoken


async def test_a_page_with_no_refused_requests_has_no_notice(monkeypatch) -> None:
    guard = browser_guard.BrowserGuard()
    monkeypatch.setattr(browser, "_guard", guard)

    async def get_page(_tab_index: int = -1):
        return _NoisyPage(guard, 0, "on this computer")

    monkeypatch.setattr(browser, "_get_page", get_page)

    output = await browser.browser_navigate("https://shop.example/")
    assert getattr(output, "notice", "") == ""
