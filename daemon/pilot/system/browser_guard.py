"""Heliox's automated browser reaches the network only through a filtering proxy on 127.0.0.1.

The browser is launched through ``launch`` with this proxy as its only route, no bypass list (loopback included), its
own name resolution switched off (every name it would look up itself fails, so nothing can connect around the
proxy), QUIC off and WebRTC limited to proxied connections. Every request it makes, the navigation and each
redirect hop, sub-resources, page script's fetches, WebSocket and EventSource connections, service workers,
prefetches and downloads, arrives here as a CONNECT (https, wss) or an absolute-form request (http, ws).

For each one the proxy does what pilot.system.outbound does for a plan step's request: it looks the host up once,
judges every address the name gives (pilot.security.addresses) and opens the connection to a judged address, so a
name that answers differently a moment later cannot move it. A CONNECT is tunnelled without reading the encrypted
content: the browser checks the site's certificate against the name itself. An address on this computer or the
local network is refused unless the person approved that host for this browser session (``approve``), and then
only for that host and, when they were known at approval, those addresses. A refused request gets a 403 and is
recorded (``refusals``), so a step whose top-level navigation was refused can end with the local-address sentence;
a refused sub-resource only fails to load.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import itertools
import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from pilot.security import addresses
from pilot.system import outbound
from pilot.system.http_client import proxy_for
from pilot.timeouts import bounded

logger = logging.getLogger("pilot.system.browser_guard")

_HEAD_LIMIT = 64 * 1024
_HEAD_TIMEOUT = 30.0
_HOP_HEADERS = frozenset({"connection", "keep-alive", "proxy-connection", "proxy-authorization", "proxy-authenticate"})
# Launch switches that keep every connection on the proxy. Playwright's own proxy option adds the server and a
# bypass list; these come last and win.
LOCKED_ARGS = (
    "--proxy-bypass-list=<-loopback>",
    # Every name the browser would look up itself fails; the proxy, on 127.0.0.1, stays reachable.
    "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
    "--disable-quic",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
)


def _host_key(host: str) -> str:
    return addresses.normalize_host(host)


@dataclass
class Refusal:
    seq: int
    host: str
    reason: str
    text: str


@dataclass
class BrowserGuard:
    """The filtering proxy of one browser session."""

    config: object | None = None
    # Opens a TCP connection to (judged address, port); the suite gives a fake that leads to a local fake server.
    connector: Any = asyncio.open_connection
    port: int = 0
    refusals: list[Refusal] = field(default_factory=list)
    _approved: dict[str, frozenset[str] | None] = field(default_factory=dict)
    _server: Any = None
    _tasks: set[asyncio.Task] = field(default_factory=set)
    _seq: Any = field(default_factory=lambda: itertools.count(1))
    _last: int = 0

    # ── session ──────────────────────────────────────────────────────

    async def start(self) -> BrowserGuard:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self

    async def close(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()  # no new connections
        # Every open connection is ended, tunnels included, before the server is awaited: it waits for them.
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        if server is not None:
            with contextlib.suppress(Exception):
                await bounded(server.wait_closed(), 5)

    @property
    def server(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def approve(self, host: str, found: list[str] | tuple[str, ...] | None = None) -> None:
        """Let this session reach ``host`` although it is on this computer or the local network: the person approved
        a step to it. With ``found`` (what it resolved to when approved), only those addresses."""
        self._approved[_host_key(host)] = frozenset(found) if found else None

    def mark(self) -> int:
        """A point in the refusal record; ``refused_since`` gives what was refused after it."""
        return self._last

    def refused_since(self, mark: int) -> list[Refusal]:
        return [refusal for refusal in self.refusals if refusal.seq > mark]

    # ── judging ──────────────────────────────────────────────────────

    async def judge(self, host: str, port: int, scheme: str) -> list[str]:
        """The addresses to connect to for ``host``, looked up once; raises OutboundRefused for a local address
        nobody approved, or an approved host that now resolves to an address it did not have."""
        key = _host_key(host)
        allowed = key in self._approved
        shown = f"[{key}]" if ":" in key else key
        try:
            parsed = httpx.URL(f"{scheme}://{shown}:{port}/")
        except httpx.InvalidURL:
            raise outbound.OutboundRefused(key, addresses.UNREADABLE) from None
        found = await outbound.addresses_for(parsed, allow_private_network=allowed, timeout=10, known={})
        bound = self._approved.get(key)
        if allowed and bound is not None and not set(found) <= bound:
            raise outbound.OutboundRefused(
                key,
                "an address it did not have when you approved it",
                text=f"{key} now resolves to {', '.join(found)}, not to the address you approved, so I did not open it.",
            )
        return found

    def _refuse(self, exc: outbound.OutboundRefused) -> None:
        self._last = next(self._seq)
        self.refusals.append(Refusal(self._last, exc.host, exc.reason, str(exc)))
        del self.refusals[:-200]
        logger.info("Browser request refused: %s is %s", exc.host, exc.reason)

    # ── the proxy ────────────────────────────────────────────────────

    def _spawn(self, coro: Any) -> asyncio.Task:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        try:
            await self._serve(reader, writer)
        except (ConnectionError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
            pass
        except Exception:
            logger.warning("Browser proxy request failed", exc_info=True)
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await _read_head(reader)
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, version = lines[0].split(" ", 2)
        except ValueError:
            await _answer(writer, 400, "Bad Request")
            return
        if method.upper() == "CONNECT":
            host, port = _split_authority(target, 443)
            scheme = "https"
        else:
            parts = urlsplit(target)
            if parts.scheme.lower() not in {"http", "ws"} or not parts.hostname:
                await _answer(writer, 400, "Bad Request")
                return
            host, port = parts.hostname, parts.port or 80
            scheme = "http"
        try:
            found = await self.judge(host, port, scheme)
        except outbound.OutboundRefused as exc:
            self._refuse(exc)
            await _answer(writer, 403, "Forbidden")
            return
        except ValueError:
            await _answer(writer, 502, "Bad Gateway")
            return

        upstream_proxy = proxy_for(self.config, "https" if method.upper() == "CONNECT" else "http", host)
        try:
            up_reader, up_writer = await self._open(found, port, upstream_proxy)
        except OSError:
            await _answer(writer, 502, "Bad Gateway")
            return
        try:
            if method.upper() == "CONNECT":
                if upstream_proxy:
                    up_writer.write(_connect_head(f"{host}:{port}", upstream_proxy))
                    await up_writer.drain()
                    answer = await _read_head(up_reader)
                    if answer.split(b" ", 2)[1:2] != [b"200"]:
                        await _answer(writer, 502, "Bad Gateway")
                        return
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await _relay(reader, writer, up_reader, up_writer)
                return
            request_target = target if upstream_proxy else _origin_form(target)
            headers = [line for line in lines[1:] if line and line.split(":", 1)[0].strip().lower() not in _HOP_HEADERS]
            if upstream_proxy:
                headers += _proxy_auth(upstream_proxy)
            outgoing = f"{method} {request_target} {version}\r\n" + "".join(f"{h}\r\n" for h in headers)
            up_writer.write((outgoing + "Connection: close\r\n\r\n").encode("latin-1"))
            await up_writer.drain()
            await _relay(reader, writer, up_reader, up_writer, rewrite_response=True)
        finally:
            with contextlib.suppress(Exception):
                up_writer.close()

    async def _open(
        self, found: list[str], port: int, upstream_proxy: str | None
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if upstream_proxy:
            parts = urlsplit(upstream_proxy)
            return await self.connector(parts.hostname, parts.port or 80)
        last: OSError | None = None
        for address in found:
            try:
                return await self.connector(address.partition("%")[0], port)
            except OSError as exc:
                last = exc
        raise last or OSError("no address to connect to")


async def _read_head(reader: asyncio.StreamReader) -> bytes:
    head = await bounded(reader.readuntil(b"\r\n\r\n"), _HEAD_TIMEOUT)
    if len(head) > _HEAD_LIMIT:
        raise asyncio.LimitOverrunError("head too long", len(head))
    return head[:-4]


async def _answer(writer: asyncio.StreamWriter, status: int, reason: str) -> None:
    writer.write(f"HTTP/1.1 {status} {reason}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode("ascii"))
    with contextlib.suppress(Exception):
        await writer.drain()


def _split_authority(authority: str, default: int) -> tuple[str, int]:
    if authority.startswith("["):
        host, _, rest = authority[1:].partition("]")
        port = rest.lstrip(":")
    else:
        host, _, port = authority.rpartition(":") if authority.count(":") == 1 else (authority, "", "")
    try:
        return host, int(port) if port else default
    except ValueError:
        return host, default


def _origin_form(target: str) -> str:
    parts = urlsplit(target)
    path = parts.path or "/"
    return f"{path}?{parts.query}" if parts.query else path


def _proxy_auth(proxy: str) -> list[str]:
    parts = urlsplit(proxy)
    if parts.username is None:
        return []
    token = base64.b64encode(f"{parts.username}:{parts.password or ''}".encode()).decode()
    return [f"Proxy-Authorization: Basic {token}"]


def _connect_head(authority: str, proxy: str) -> bytes:
    lines = [f"CONNECT {authority} HTTP/1.1", f"Host: {authority}", *_proxy_auth(proxy)]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        with contextlib.suppress(Exception):
            if writer.can_write_eof():
                writer.write_eof()


async def _relay(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    up_reader: asyncio.StreamReader,
    up_writer: asyncio.StreamWriter,
    *,
    rewrite_response: bool = False,
) -> None:
    async def downstream() -> None:
        if rewrite_response:
            # The answer to a forwarded http request always says Connection: close, so the browser never sends a
            # second request, for another host, on a connection already opened to this one.
            head = await _read_head(up_reader)
            lines = head.decode("latin-1").split("\r\n")
            kept = [lines[0]] + [
                line for line in lines[1:] if line and line.split(":", 1)[0].strip().lower() not in _HOP_HEADERS
            ]
            client_writer.write(("\r\n".join(kept) + "\r\nConnection: close\r\n\r\n").encode("latin-1"))
            await client_writer.drain()
        await _pipe(up_reader, client_writer)

    upstream = asyncio.ensure_future(_pipe(client_reader, up_writer))
    try:
        await downstream()
    finally:
        upstream.cancel()
        with contextlib.suppress(BaseException):
            await upstream


async def launch(playwright: Any, guard: BrowserGuard, *, headless: bool, args: list[str] | tuple[str, ...] = ()):
    """Launch Chromium with ``guard`` as its only route to the network. The only place Heliox starts a browser."""
    if not guard.port:
        raise RuntimeError("The browser's filtering proxy is not running")
    return await playwright.chromium.launch(
        headless=headless,
        proxy={"server": guard.server, "bypass": ""},
        args=[*args, f"--proxy-server={guard.server}", *LOCKED_ARGS],
    )
