"""A host on the person's own network that the person named is asked about once, with what it resolved to, and is
reached only at those addresses (pilot.agents.local_hosts, pilot.system.outbound). Fakes only."""

from __future__ import annotations

import httpx
import pytest

from pilot.actions import Action, ActionType, ApiRequestParams, BrowserParams, DownloadParams, OpenUrlParams
from pilot.agents.local_hosts import bind_local_hosts
from pilot.agents.planner import local_address
from pilot.system import outbound
from tests import fake_outbound


def _get(url: str) -> Action:
    return Action(action_type=ActionType.API_REQUEST, parameters=ApiRequestParams(method="GET", url=url))


@pytest.mark.parametrize(
    ("url", "where"),
    [
        ("http://nas/status", "your own network"),
        ("http://printer.lan/", "your own network"),
        ("http://hub.home.arpa/", "your own network"),
        ("http://build.internal/", "your own network"),
        ("http://100.101.102.103/", "your own network"),
        ("http://127.1/", "this computer"),
        ("https://example.com/", ""),
    ],
)
def test_names_and_addresses_on_the_persons_own_network_are_local_as_written(url, where) -> None:
    assert local_address(url) == where


@pytest.mark.parametrize("url", ["http://nas/status", "http://printer.lan/", "http://100.64.0.5/"])
async def test_a_local_name_the_person_named_is_flagged_and_bound(monkeypatch, url) -> None:
    host = url.split("/")[2]
    fake_outbound.install(monkeypatch, answers={host: ["192.168.1.20"]})
    step = _get(url)

    await bind_local_hosts([step], f"check {host} for me")

    assert step.parameters.allow_private_network is True
    assert step.parameters.local_addresses == (["192.168.1.20"] if not host[0].isdigit() else [host])


async def test_an_intranet_name_that_resolves_only_locally_is_flagged_when_named(monkeypatch) -> None:
    fake_outbound.install(monkeypatch, answers={"wiki.corp.example": ["10.20.0.4"]})
    step = _get("https://wiki.corp.example/status")

    await bind_local_hosts([step], "fetch wiki.corp.example/status")

    assert step.parameters.allow_private_network is True
    assert step.parameters.local_addresses == ["10.20.0.4"]


async def test_a_host_the_person_did_not_name_stays_off(monkeypatch) -> None:
    calls: list[str] = []
    fake_outbound.install(monkeypatch, answers={"nas": ["192.168.1.20"]}, calls=calls)
    step = _get("http://nas/admin")
    step.parameters.allow_private_network = True  # as a model might write it

    await bind_local_hosts([step], "summarize the page you just read")

    assert step.parameters.allow_private_network is False and step.parameters.local_addresses == []
    assert calls == []


async def test_an_address_from_the_persons_request_just_before_counts_when_this_one_points_back(monkeypatch) -> None:
    fake_outbound.install(monkeypatch, answers={"nas": ["192.168.1.20"]})
    step = _get("http://nas/status")

    await bind_local_hosts([step], "fetch that address again", ["what does http://nas/status say"])

    assert step.parameters.allow_private_network is True


async def test_an_address_only_in_the_turn_before_does_not_count_without_pointing_back(monkeypatch) -> None:
    fake_outbound.install(monkeypatch, answers={"nas": ["192.168.1.20"]})
    step = _get("http://nas/status")

    await bind_local_hosts([step], "fetch the status page", ["what does http://nas/status say"])

    assert step.parameters.allow_private_network is False


async def test_downloads_and_browser_steps_are_bound_too(monkeypatch) -> None:
    fake_outbound.install(monkeypatch, answers={"nas": ["192.168.1.20"], "wiki.corp.example": ["10.20.0.4"]})
    download = Action(
        action_type=ActionType.DOWNLOAD_FILE, parameters=DownloadParams(url="http://nas/backup.zip", output_path="b")
    )
    navigate = Action(
        action_type=ActionType.BROWSER_NAVIGATE, parameters=BrowserParams(url="https://wiki.corp.example/")
    )
    opened = Action(action_type=ActionType.OPEN_URL, parameters=OpenUrlParams(url="http://nas/"))

    await bind_local_hosts([download, navigate, opened], "get backup.zip from nas and open wiki.corp.example")

    assert download.parameters.allow_private_network is True
    assert download.parameters.local_addresses == ["192.168.1.20"]
    assert navigate.parameters.local_addresses == ["10.20.0.4"]
    assert navigate.local_address_reason is not None and navigate.requires_confirmation
    assert opened.parameters.local_addresses == ["192.168.1.20"]


def test_the_card_says_the_name_and_what_it_resolved_to() -> None:
    from pilot.server import _local_address_line

    step = Action(
        action_type=ActionType.API_REQUEST,
        parameters=ApiRequestParams(
            method="GET", url="http://nas/status", allow_private_network=True, local_addresses=["192.168.1.20"]
        ),
    )
    assert _local_address_line(step).startswith("Reaches nas, which is 192.168.1.20, an address on your own network.")

    navigate = Action(
        action_type=ActionType.BROWSER_NAVIGATE,
        parameters=BrowserParams(url="https://wiki.corp.example/", local_addresses=["10.20.0.4"]),
    )
    assert _local_address_line(navigate).startswith("Opens wiki.corp.example, which is 10.20.0.4, an address on")


async def test_an_approved_name_that_resolves_differently_at_run_time_is_refused(monkeypatch) -> None:
    sent: list[str] = []
    fake_outbound.install(
        monkeypatch,
        handler=lambda r: sent.append(str(r.url)) or httpx.Response(200, text="ok"),
        answers={"nas": ["192.168.1.99"]},
    )

    with pytest.raises(outbound.OutboundRefused, match="not to the address you approved"):
        await outbound.fetch("GET", "http://nas/status", allow_private_network=True, local_addresses=["192.168.1.20"])
    assert sent == []

    fake_outbound.install(
        monkeypatch,
        handler=lambda r: sent.append(str(r.url)) or httpx.Response(200, text="ok"),
        answers={"nas": ["192.168.1.20"]},
    )
    await outbound.fetch("GET", "http://nas/status", allow_private_network=True, local_addresses=["192.168.1.20"])
    assert sent == ["http://192.168.1.20/status"]


def test_the_refusal_says_what_works() -> None:
    from pilot.failure_sentences import _local_refusal

    text = _local_refusal(
        "nas", str(outbound.OutboundRefused("nas", "a name that only this computer or the local network answers"))
    )
    assert "only when your own request names them, by address or by name" in text
    assert outbound.REFUSAL.startswith("I don't fetch from addresses on this computer or your own network")
