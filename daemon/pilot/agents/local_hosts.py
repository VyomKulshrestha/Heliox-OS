"""Hosts on the person's own network that the person named: found when the plan is made, bound when it runs.

A host written as a local address or a local-only name (``nas``, ``printer.lan``, ``*.home.arpa``, ``*.internal``,
a carrier-grade NAT address) is local as written. A name that looks public but resolves only to addresses on this
computer or the local network (an intranet name, a mesh VPN name) is found here, by looking it up once while the
plan is made. Whether the person named the host is decided by pilot.agents.planner.decide_local_flags, from the
person's own words; a request that points back ("fetch that address again") also counts the person's request just
before it, the same reference rule the plan check uses (pilot.agents.request_match.resolved), and never Heliox's
reply or a page's text.

Each step that may then reach the host carries the addresses it resolved to (``local_addresses``): the approval card
says both ("nas is 192.168.1.20, on your own network") and the step reaches only those addresses when it runs.
"""

from __future__ import annotations

import contextvars
import ipaddress
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from pilot.actions import ActionType
from pilot.security import addresses

# Host -> the addresses it resolved to, for hosts found to be only on this computer or the local network while the
# current plan was made. Read by pilot.agents.planner.local_address.
RESOLVED_LOCAL: contextvars.ContextVar[dict[str, tuple[str, ...]] | None] = contextvars.ContextVar(
    "resolved_local_hosts", default=None
)

_FLAG_STEPS = frozenset({ActionType.API_REQUEST, ActionType.API_SCRAPE, ActionType.DOWNLOAD_FILE})
_BROWSER_STEPS = frozenset({ActionType.OPEN_URL, ActionType.BROWSER_NAVIGATE, ActionType.BROWSER_NEW_TAB})
LOOKUP_SECONDS = 3.0


def resolved_local(host: str) -> tuple[str, ...] | None:
    """What ``host`` resolved to, when it was found to be on this computer or the local network for this plan."""
    table = RESOLVED_LOCAL.get()
    return None if table is None else table.get(addresses.normalize_host(host))


@contextmanager
def _resolved(table: dict[str, tuple[str, ...]]) -> Iterator[None]:
    token = RESOLVED_LOCAL.set(table)
    try:
        yield
    finally:
        RESOLVED_LOCAL.reset(token)


def _steps(actions: Sequence[Any]) -> Iterator[Any]:
    for action in actions:
        if action.action_type == ActionType.TRIGGER_CREATE:
            yield from _steps(list(getattr(action.parameters, "steps", None) or []))
        elif action.action_type in _FLAG_STEPS | _BROWSER_STEPS:
            yield action


def _words(request: str, earlier_requests: Sequence[str]) -> str:
    from pilot.agents import request_match

    if earlier_requests and request_match.named_in(request).refers_back:
        return f"{request}\n{earlier_requests[-1]}"
    return request


async def _lookup(host: str) -> tuple[str, ...]:
    from pilot.system import outbound

    try:
        return tuple(await outbound._resolve(host, 443, LOOKUP_SECONDS))
    except ValueError:
        return ()


def _all_local(found: tuple[str, ...]) -> bool:
    if not found:
        return False
    for answer in found:
        try:
            if addresses.address_refusal(ipaddress.ip_address(answer.partition("%")[0])) is None:
                return False
        except ValueError:
            return False
    return True


async def bind_local_hosts(actions: Sequence[Any], request: str, earlier_requests: Sequence[str] = ()) -> None:
    """Find the named hosts that are on this computer or the person's own network, set each request, scrape and
    download step's flag from the person's words (pilot.agents.planner.decide_local_flags) knowing them, and give
    every step that may reach such a host the addresses it resolved to. ``request`` is the person's own words for
    this plan and ``earlier_requests`` their own words for the plans before it in the conversation (Planner.plan's
    person_words); a host counts as named only when those words name it whole (pilot.security.addresses.hosts_named)."""
    from pilot.agents.planner import decide_local_flags
    from pilot.security.addresses import host_key, hosts_named, url_host

    steps = list(_steps(actions))
    if not steps:
        return
    words = _words(request, earlier_requests)
    named = hosts_named(words)
    table: dict[str, tuple[str, ...]] = {}
    found_for: dict[str, tuple[str, ...]] = {}
    for step in steps:
        host = addresses.normalize_host(url_host(str(getattr(step.parameters, "url", "") or "")))
        if not host or host in found_for:
            continue
        local_as_written = addresses.host_refusal(host) is not None
        browser = step.action_type in _BROWSER_STEPS
        if host_key(host) not in named and not (browser and local_as_written):
            continue  # a host the person did not name is not looked up here; the network layer refuses it if local
        found = await _lookup(host)
        found_for[host] = found
        if not local_as_written and _all_local(found):
            table[host] = found
    with _resolved(table):
        decide_local_flags(list(actions), words)
    for step in steps:
        host = addresses.normalize_host(url_host(str(getattr(step.parameters, "url", "") or "")))
        found = found_for.get(host, ())
        params = step.parameters
        if step.action_type in _FLAG_STEPS:
            params.local_addresses = list(found) if params.allow_private_network and found else []
        elif host in table or (addresses.host_refusal(host) is not None and found):
            params.local_addresses = list(found)
