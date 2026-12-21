"""A consent for a hosted model holds only for the address that its card showed.

The chat program sends the host and port it really calls with each call of the books, as request data
(``erpclaw/endpoint``). The books keep them with the consent, show them on the card and in the withdraw list, and
compare them on every call: another host or port asks again. A request with no readable address is refused, and a
consent kept with no address (as books did before) counts no more, though it stays in the list and can be
withdrawn.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from mcp import Client
from sqlalchemy import delete, select

from erpclaw_books_server import cards as cards_mod
from erpclaw_books_server import tools as tools_mod
from erpclaw_core import approvals, consent_withdrawal, core_contracts, db, door, hosted_consent
from erpclaw_core import models as m
from erpclaw_core.db import DEMO_MARK, EVAL_MARK
from erpclaw_core.hosted_consent import is_local_ollama, route_fields, route_for_request
from erpclaw_core.plugins import REGISTRY
from test_books_server_helpers import build_open, conv_id, meta, tool_payload
from test_books_server_route_consent import _approve_on_page, _call, _company_id, _sign_in_owner

ROUTE = "anthropic/claude-sonnet-5-5"
HERE = "api.anthropic.com:443"
PICK = {"provider": "anthropic", "model": "claude-sonnet-5-5"}
LIVE = {"kind": "consent", "consent": "live"}
REFUSED = "address_unknown"


@pytest.fixture
def real_books(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_TODAY", raising=False)
    with engine.begin() as conn:
        conn.execute(delete(db.owner).where(db.owner.c.mark.in_([DEMO_MARK, EVAL_MARK])))
    assert door.books_marked(engine) is False
    return engine


def _meta(session: str, address: object = HERE, route: str = ROUTE, **more) -> dict:
    out = {**meta(session), "erpclaw/route": route, **more}
    if address is not None:
        out["erpclaw/endpoint"] = address
    return out


async def _check(client, session, address=HERE, route=ROUTE, **more) -> dict:
    return tool_payload(await client.call_tool(tools_mod.CONSENT_CHECK_TOOL, {},
                                               meta=_meta(session, address, route, **more)))


async def _metric(client, session, address=HERE, route=ROUTE) -> dict:
    return tool_payload(await client.call_tool("get_metric", {"metric": "receivables"},
                                               meta=_meta(session, address, route)))


async def _shown(app, cookies, token) -> dict:
    status, _, payload = await _call(app, "GET", f"/api/cards/{token}", None, cookies)
    assert status == 200, payload.decode()
    return json.loads(payload)


def _card(built, session):
    card = built.store.newest_for(conv_id(session), cards_mod.utcnow())
    assert card is not None and card.state == "waits" and card.action == "consent_hosted_model"
    return card


def _details(shown: dict) -> str:
    return next(row["value"] for row in shown["rows"] if row["label"] == "Details")


def _consents(engine) -> list[dict]:
    c = m.hosted_books_consent
    with engine.connect() as conn:
        return [dict(row) for row in conn.execute(select(c).order_by(c.c.consented_at)).mappings()]


def _kept_text(engine) -> str:
    """Every stored consent, approval and audit row as one text."""
    with engine.connect() as conn:
        return "".join(str([tuple(row) for row in conn.execute(select(table))])
                       for table in (m.hosted_books_consent, m.approval, m.audit_log))


def _consent_cards(engine) -> int:
    with engine.connect() as conn:
        return len(conn.execute(select(m.approval.c.id).where(
            m.approval.c.contract == "consent_hosted_model")).all())


def _no_figures(payload: dict) -> None:
    blob = json.dumps(payload)
    assert "4870" not in blob and "data" not in payload, payload


@pytest.mark.parametrize("elsewhere", ["proxy.example.net:443", "api.anthropic.com:8443"],
                         ids=["another-host", "another-port"])
def test_a_consent_holds_only_for_the_address_on_its_card(real_books, elsewhere):
    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        cookies = await _sign_in_owner(real_books, built.app)
        async with Client(built.mcp_server, mode="legacy") as client:
            assert (await _check(client, "s-here"))["kind"] == "card_waits"
            first = _card(built, "s-here")
            assert _details(await _shown(built.app, cookies, first.page_token)) == (
                f"{HERE}, claude-sonnet-5-5, anthropic")
            await _approve_on_page(built.app, cookies, first.page_token)
            assert await _check(client, "s-here") == LIVE
            assert (await _metric(client, "s-here"))["data"]["value"] == "4870.00"

            moved = await _metric(client, "s-moved", elsewhere)
            assert moved["kind"] == "card_waits", moved
            _no_figures(moved)
            second = _card(built, "s-moved")
            assert second.page_token != first.page_token
            assert _details(await _shown(built.app, cookies, second.page_token)) == (
                f"{elsewhere}, claude-sonnet-5-5, anthropic")
            await _approve_on_page(built.app, cookies, second.page_token)
            assert await _check(client, "s-moved", elsewhere) == LIVE
            # the first yes still holds for the address it named, and no card more is made for it
            assert await _check(client, "s-back") == LIVE

    asyncio.run(scenario())
    assert sorted((row["endpoint_host"], row["status"]) for row in _consents(real_books)) == sorted(
        [(HERE, "live"), (elsewhere, "live")])
    assert _consent_cards(real_books) == 2


def _give_as_before(engine, monkeypatch) -> None:
    """A consent with an empty address, as the books kept it before the chat sent one."""
    with monkeypatch.context() as patch:
        patch.setattr(core_contracts, "_check_consent_host", lambda inp: None, raising=False)
        card = approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"],
                                 route_fields("hosted", PICK["provider"], PICK["model"], ""))
        assert approvals.approve(engine, card.approval_id, card.digest).status == "committed"


def test_a_consent_kept_with_no_address_asks_once_more_and_can_still_be_withdrawn(real_books, monkeypatch):
    _give_as_before(real_books, monkeypatch)
    old = _consents(real_books)
    assert [(row["endpoint_host"], row["status"]) for row in old] == [("", "live")]

    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        cookies = await _sign_in_owner(real_books, built.app)
        async with Client(built.mcp_server, mode="legacy") as client:
            asked = await _metric(client, "s-old")
            assert asked["kind"] == "card_waits", asked
            _no_figures(asked)
            await _approve_on_page(built.app, cookies, _card(built, "s-old").page_token)
            assert await _check(client, "s-old") == LIVE
            assert await _check(client, "s-next") == LIVE

    asyncio.run(scenario())
    rows = _consents(real_books)
    assert rows[0] == old[0]  # the old row is neither changed nor removed
    assert [(row["endpoint_host"], row["status"]) for row in rows] == [("", "live"), (HERE, "live")]

    with real_books.connect() as conn:
        listed = consent_withdrawal.live_consents(conn, _company_id(real_books))
    assert [choice["connection"] for choice in listed] == ["hosted", f"hosted at {HERE}"]
    assert listed[1]["label"] == f"Claude Sonnet 5.5 from Anthropic (hosted at {HERE})"

    owner = door.person(real_books)
    card = door.act(real_books, "withdraw_hosted_consent",
                    {**PICK, "consent_id": old[0]["approval_id"]}, owner)
    assert card["kind"] == "card", card
    words = json.dumps(card, ensure_ascii=False)
    assert consent_withdrawal.TEXT["no_address"] in words and "asks again" not in words, words
    done = door.approve(real_books, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    assert consent_withdrawal.TEXT["withdrawn_no_address"] in json.dumps(done, ensure_ascii=False)
    assert [row["status"] for row in _consents(real_books)] == ["withdrawn", "live"]


def test_a_waiting_card_shows_the_address_in_the_withdraw_list_once_approved(real_books):
    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        cookies = await _sign_in_owner(real_books, built.app)
        async with Client(built.mcp_server, mode="legacy") as client:
            await _check(client, "s-list")
            await _approve_on_page(built.app, cookies, _card(built, "s-list").page_token)

    asyncio.run(scenario())
    owner = door.person(real_books)
    card = door.act(real_books, "withdraw_hosted_consent", dict(PICK), owner)
    assert card["kind"] == "card", card
    assert ["Connection", f"hosted at {HERE}"] in [[line["label"], line["value"]] for line in card["rows"]]


BAD = {
    "missing": None,
    "empty": "",
    "no-port": "api.anthropic.com",
    "bare-loopback": "127.0.0.1",
    "a-url": "https://api.anthropic.com/v1",
    "a-path": "api.anthropic.com:443/v1",
    "a-query": "api.anthropic.com:443?key=sk-made-up-0000",
    "a-login": "someone:made-up-word@api.anthropic.com:443",
    "a-space": "api.anthropic.com :443",
    "a-newline": "api.anthropic.com:443\n",
    "ipv6-without-brackets": "::1:443",
    "not-ipv6": "[api.anthropic.com]:443",
    "port-zero": "api.anthropic.com:0",
    "port-too-high": "api.anthropic.com:70000",
    "port-written-long": "api.anthropic.com:0443",
    "not-ascii": "\u212aelvin.example:443",
    "too-long": "a" * 250 + ":443",
    "not-text": 443,
}


@pytest.mark.parametrize("address", list(BAD.values()), ids=list(BAD))
def test_a_request_with_no_readable_address_is_refused_and_nothing_is_kept(real_books, address):
    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            for out in (await _check(client, "s-bad", address), await _metric(client, "s-bad", address)):
                assert (out["kind"], out["code"]) == ("refusal", REFUSED), out
                assert out["text"] == tools_mod.ADDRESS_UNKNOWN_TEXT
                _no_figures(out)
            assert built.store.newest_for(conv_id("s-bad"), cards_mod.utcnow()) is None

    asyncio.run(scenario())
    assert _consents(real_books) == [] and _consent_cards(real_books) == 0
    kept = _kept_text(real_books)
    assert "made-up" not in kept and "/v1" not in kept


def test_a_tool_argument_never_names_the_address(real_books):
    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            out = tool_payload(await client.call_tool(
                "get_metric", {"metric": "receivables", "erpclaw/endpoint": HERE, "endpoint_host": HERE},
                meta=_meta("s-args", None)))
            assert (out["kind"], out["code"]) == ("refusal", REFUSED), out

    asyncio.run(scenario())
    assert _consent_cards(real_books) == 0


def test_one_address_in_capitals_is_the_same_address_and_ipv6_is_kept_in_brackets(real_books):
    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        cookies = await _sign_in_owner(real_books, built.app)
        async with Client(built.mcp_server, mode="legacy") as client:
            await _check(client, "s-caps", "API.Anthropic.COM:443")
            await _approve_on_page(built.app, cookies, _card(built, "s-caps").page_token)
            assert await _check(client, "s-caps") == LIVE
            await _check(client, "s-six", "[2001:DB8::1]:11434")
            await _approve_on_page(built.app, cookies, _card(built, "s-six").page_token)
            assert await _check(client, "s-six", "[2001:db8::1]:11434") == LIVE

    asyncio.run(scenario())
    assert sorted(row["endpoint_host"] for row in _consents(real_books)) == sorted(
        [HERE, "[2001:db8::1]:11434"])


def test_the_local_model_asks_without_the_keyless_mark_and_not_with_it(real_books):
    route = "ollama-local/gpt-oss:20b"

    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            marked = {"erpclaw/keyless-loopback": "127.0.0.1"}
            assert await _check(client, "s-local", "127.0.0.1:11434", route, **marked) == LIVE
            assert (await _check(client, "s-unmarked", "127.0.0.1:11434", route))["kind"] == "card_waits"
            fields = _card(built, "s-unmarked").card["fields"]
            assert fields["endpoint_host"] == "127.0.0.1:11434" and not is_local_ollama(fields)

    asyncio.run(scenario())
    assert _consents(real_books) == []


MUSE = "muse/muse-spark-1.3"
MUSE_HERE = "api.meta.ai:443"
MUSE_ELSEWHERE = {
    "another-host": "proxy.example.net:443",
    "another-port": "api.meta.ai:8443",
    "no-address": None,
    "unreadable": "https://api.meta.ai/v1",
    "no-port": "api.meta.ai",
    "a-longer-name": "api.meta.ai.example.net:443",
}


def test_a_model_with_a_fixed_address_keeps_it(real_books):
    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        cookies = await _sign_in_owner(real_books, built.app)
        async with Client(built.mcp_server, mode="legacy") as client:
            assert (await _check(client, "s-muse", MUSE_HERE, MUSE))["kind"] == "card_waits"
            card = _card(built, "s-muse")
            assert _details(await _shown(built.app, cookies, card.page_token)) == (
                "api.meta.ai, muse-spark-1.3, muse")
            await _approve_on_page(built.app, cookies, card.page_token)
            assert await _check(client, "s-muse", MUSE_HERE, MUSE) == LIVE
            assert await _check(client, "s-caps", "API.meta.ai:443", MUSE) == LIVE
            assert (await _metric(client, "s-muse", MUSE_HERE, MUSE))["data"]["value"] == "4870.00"

    asyncio.run(scenario())
    assert [(row["endpoint_host"], row["status"]) for row in _consents(real_books)] == [("api.meta.ai", "live")]
    assert _consent_cards(real_books) == 1


def test_a_muse_consent_given_before_still_counts(real_books, monkeypatch):
    # the words the earlier yes was given for, so that new words later do not decide this test
    monkeypatch.setattr(hosted_consent, "WORDING_VERSION", "10")
    route = route_fields("muse", "muse", "muse-spark-1.3", "api.meta.ai", wording_version="10")
    # the digest that the books stored before the chat program sent an address
    assert route["route_digest"] == "84d627e721982568faedf51c654ae6a031621cf959853f7700431064cdc9d85c"
    card = approvals.propose(real_books, REGISTRY.contracts["consent_hosted_model"], route)
    assert approvals.approve(real_books, card.approval_id, card.digest).status == "committed"

    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            assert await _check(client, "s-old", MUSE_HERE, MUSE) == LIVE

    asyncio.run(scenario())
    assert _consent_cards(real_books) == 1


@pytest.mark.parametrize("consented", [False, True], ids=["no-consent", "a-live-consent"])
@pytest.mark.parametrize("address", list(MUSE_ELSEWHERE.values()), ids=list(MUSE_ELSEWHERE))
def test_a_model_with_a_fixed_address_is_refused_anywhere_else(real_books, address, consented):
    if consented:
        card = approvals.propose(real_books, REGISTRY.contracts["consent_hosted_model"],
                                 route_for_request("muse", "muse-spark-1.3", endpoint=MUSE_HERE))
        assert approvals.approve(real_books, card.approval_id, card.digest).status == "committed"
    before = _consents(real_books), _consent_cards(real_books)

    async def scenario():
        built = build_open(real_books, door.person(real_books), open_page=False)
        async with Client(built.mcp_server, mode="legacy") as client:
            for out in (await _check(client, "s-away", address, MUSE),
                        await _metric(client, "s-away", address, MUSE)):
                assert (out["kind"], out["code"]) == ("refusal", "address_fixed"), out
                assert out["text"] == tools_mod.ADDRESS_FIXED_TEXT
                _no_figures(out)
            assert built.store.newest_for(conv_id("s-away"), cards_mod.utcnow()) is None

    asyncio.run(scenario())
    assert (_consents(real_books), _consent_cards(real_books)) == before


@pytest.mark.parametrize("host", ["", "localhost", "api.anthropic.com/v1", "Api.anthropic.com:443",
                                  "u@api.anthropic.com:443", "a" * 254])
def test_no_consent_card_is_made_for_an_empty_or_unreadable_address(engine, host):
    from erpclaw_core.common import Refusal

    with pytest.raises(Refusal) as refused:
        approvals.propose(engine, REGISTRY.contracts["consent_hosted_model"],
                          route_fields("hosted", PICK["provider"], PICK["model"], host))
    assert refused.value.code == "consent_unavailable"
